"""Offline fixtures only: no corpus test may reach the network."""

from array import array
import io
import math
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
import wave
import xml.etree.ElementTree as ET

from earcraft.api import EarCraftService
from earcraft.config import PROJECT_ROOT, STATIC_DIR
from earcraft.real_corpus import (AMI_RIGHTS, LIBRI_RIGHTS, _compact, fetch_ami_rows,
                                 flac_duration_ms, ingest_ami_meeting_pack,
                                 ingest_librispeech_pack, ingest_starter_preset,
                                 ingest_tatoeba_pack, is_open_tatoeba_license,
                                 mix_real_meeting_wav, normalize_librispeech_text,
                                 wav_info_and_pcm)


def flac(rate=16000, samples=32000):
    info = bytearray(34)
    info[10:18] = ((rate << 44) | (15 << 36) | samples).to_bytes(8, "big")
    return b"fLaC\x80\x00\x00\x22" + info


def wav(seconds=1, value=8192, rate=16000, stereo=False):
    output = io.BytesIO()
    with wave.open(output, "wb") as target:
        target.setparams((2 if stereo else 1, 2, rate, 0, "NONE", "not compressed"))
        # Fixtures encode little endian explicitly, independent of host endianness.
        frame = value.to_bytes(2, "little", signed=True)
        if stereo:
            frame += (value // 2).to_bytes(2, "little", signed=True)
        target.writeframes(frame * round(rate * seconds))
    return output.getvalue()


def riff_chunk(tag, payload):
    return tag + struct.pack("<I", len(payload)) + payload + b"\0" * (len(payload) % 2)


def sample_wav(samples, *, channels=1, rate=16000, fmt_tag=3, extensible=False):
    bits, code = (16, "h") if fmt_tag == 1 else (32, "f")
    align = channels * bits // 8
    fmt = struct.pack("<HHIIHH", 0xFFFE if extensible else fmt_tag,
                      channels, rate, rate * align, align, bits)
    if extensible:
        guid = struct.pack("<IHH8s", fmt_tag, 0, 0x10, b"\x80\0\0\xaa\0\x38\x9b\x71")
        fmt += struct.pack("<HHI", 22, bits, 0) + guid
    body = (b"WAVE" + riff_chunk(b"JUNK", b"odd") + riff_chunk(b"fmt ", fmt)
            + riff_chunk(b"fact", struct.pack("<I", len(samples) // channels))
            + riff_chunk(b"LIST", b"metadata")
            + riff_chunk(b"data", struct.pack("<" + code * len(samples), *samples)))
    return b"RIFF" + struct.pack("<I", len(body)) + body


def libri_json(url):
    params = parse_qs(urlparse(url).query)
    other = params["split"] == ["test.other"]
    voices = [90, 91, 92] if other else [10, 11, 12]
    return {"rows": [{"row": dict(id=f"{'other' if other else 'clean'}-{i}", speaker_id=voice,
                                  text="I THINK I'LL WALK HOME TODAY.",
                                  audio=[dict(src=f"https://fixture/{voice}.flac")])}
                     for i, voice in enumerate(voices)]}


def ami_json(url):
    params = parse_qs(urlparse(url).query)
    far = params["config"] == ["sdm"]
    count, base = (8, 200) if far else (22, 10)
    # 22 five-second turns, starts four seconds apart: actual one-second overlaps.
    return {"rows": [{"row": dict(audio_id=f"{'sdm' if far else 'ihm'}-{i}", meeting_id="EN2002a",
                                  speaker_id=f"MEE{i % 4}", begin_time=base + i * 4,
                                  end_time=base + i * 4 + 5, text="WE SHOULD CHECK THE DESIGN AGAIN.",
                                  audio=[dict(src=f"https://fixture/{i}.wav")])}
                     for i in reversed(range(count))]}


class RealCorpusTests(unittest.TestCase):
    def setUp(self):
        self.network = patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("离线测试禁止联网"))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(dir=PROJECT_ROOT)))
        self.service = EarCraftService(self.tmp / "test.sqlite3", self.tmp / "media", STATIC_DIR)
        self.addCleanup(self.service.db.close)
        self.db = self.service.db

    def test_flac_streaminfo_duration_and_invalid_headers(self):
        self.assertEqual(flac_duration_ms(flac()), 2000)
        self.assertEqual(flac_duration_ms(flac(44100, 441441)), 10010)
        self.assertEqual(flac_duration_ms(flac(48000, (1 << 32) + 48000)), 89479485)
        for invalid in (b"bad", flac(0), flac(samples=0), flac()[:-1], b"RIFF" + flac()[4:],
                        flac()[:4] + b"\x81" + flac()[5:]):
            with self.subTest(data=invalid[:8]), self.assertRaises(ValueError):
                flac_duration_ms(invalid)

    def test_stereo_average_and_resampling(self):
        rate, pcm = wav_info_and_pcm(wav(stereo=True))
        self.assertEqual(rate, 16000)
        self.assertIsInstance(pcm, array)
        self.assertAlmostEqual(pcm[0], 0.1875)
        data, turns = mix_real_meeting_wav([dict(speaker_id="a", speaker_name="A", begin_time=4,
                                               end_time=5, text="Hello.", wav_bytes=wav(rate=8000))])
        self.assertEqual(len(wav_info_and_pcm(data)[1]), 16000)
        self.assertEqual(turns[0]["end_ms"], 1000)
        with self.assertRaises(ValueError):
            wav_info_and_pcm(b"not wav")

    def test_overlap_mixing_coordinates_and_peak_limit(self):
        utterances = [dict(speaker_id="a", speaker_name="A", begin_time=10, end_time=11,
                           text="First voice", wav_bytes=wav()),
                      dict(speaker_id="b", speaker_name="B", begin_time=10.5, end_time=11.5,
                           text="Second voice", wav_bytes=wav())]
        raw, turns = mix_real_meeting_wav(utterances[::-1])
        rate, pcm = wav_info_and_pcm(raw)
        self.assertEqual(rate, 16000)
        self.assertEqual(len(pcm), 24000)
        self.assertEqual([(t["start_ms"], t["end_ms"]) for t in turns], [(0, 1000), (500, 1500)])
        self.assertAlmostEqual(pcm[10000], pcm[1000] * 2, places=4)
        for utterance in utterances:
            utterance["wav_bytes"] = wav(value=30000)
        raw, _ = mix_real_meeting_wav(utterances)
        self.assertLessEqual(max(wav_info_and_pcm(raw)[1]), 0.92001)

    def test_float_wav_with_fact_padding_and_safe_clamping(self):
        rate, pcm = wav_info_and_pcm(sample_wav([0.25, -0.5, 2, -2,
                                                float("nan"), float("inf"), -float("inf")]))
        self.assertEqual(rate, 16000)
        self.assertEqual(list(pcm), [0.25, -0.5, 1, -1, 0, 1, -1])
        self.assertTrue(all(math.isfinite(value) for value in pcm))
        _, stereo = wav_info_and_pcm(sample_wav([0.75, -0.25, 0.5, 0.25], channels=2))
        self.assertEqual(list(stereo), [0.25, 0.375])

    def test_extensible_pcm_and_float_wav(self):
        for tag, samples, expected in ((1, [8192, -4096], [0.25, -0.125]),
                                        (3, [0.25, -0.125], [0.25, -0.125])):
            for channels in (1, 2):
                with self.subTest(tag=tag, channels=channels):
                    rate, pcm = wav_info_and_pcm(sample_wav(
                        samples, fmt_tag=tag, channels=channels, extensible=True))
                    self.assertEqual(rate, 16000)
                    self.assertEqual(list(pcm), expected if channels == 1 else [sum(expected) / 2])

    def test_invalid_riff_chunks_and_formats(self):
        valid = sample_wav([0.25])
        bodies = [b"WAVE", b"WAVE" + riff_chunk(b"data", b"\0" * 4),
                  b"WAVE" + riff_chunk(b"fmt ", struct.pack("<HHIIHH", 3, 1, 16000, 64000, 4, 32)),
                  b"WAVE" + b"JUNK" + struct.pack("<I", 100) + b"x"]
        invalid = [b"bad", b"RIFX" + valid[4:], valid[:8] + b"NOPE" + valid[12:],
                   valid[:-1], sample_wav([]), sample_wav([0, 0, 0], channels=3),
                   sample_wav([0], rate=0), sample_wav([0], fmt_tag=2),
                   sample_wav([0], channels=2)]
        invalid += [b"RIFF" + struct.pack("<I", len(body)) + body for body in bodies]
        for index, data in enumerate(invalid):
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "WAV"):
                wav_info_and_pcm(data)

    def test_mix_float_wav(self):
        utterances = [dict(speaker_id=str(i), speaker_name=str(i), begin_time=10 + i * 0.5,
                           end_time=11 + i * 0.5, text="Float voice",
                           wav_bytes=sample_wav([0.25] * 16000, extensible=bool(i)))
                      for i in range(2)]
        raw, turns = mix_real_meeting_wav(utterances[::-1])
        rate, pcm = wav_info_and_pcm(raw)
        self.assertEqual(rate, 16000)
        self.assertEqual(len(pcm), 24000)
        self.assertAlmostEqual(pcm[1000], 0.25, places=4)
        self.assertAlmostEqual(pcm[10000], 0.5, places=4)
        self.assertEqual([t["speaker_id"] for t in turns], ["0", "1"])
        self.assertEqual([(t["start_ms"], t["end_ms"]) for t in turns], [(0, 1000), (500, 1500)])

    def test_compaction_preserves_nested_and_negative_gaps(self):
        rows = [dict(begin_time=0, end_time=10), dict(begin_time=2, end_time=3),
                dict(begin_time=8, end_time=11), dict(begin_time=20, end_time=21),
                dict(begin_time=20.5, end_time=22)]
        result = _compact(rows)
        self.assertEqual(result[2]["begin_time"], 8)
        self.assertAlmostEqual(result[3]["begin_time"] - result[2]["end_time"], 0.9)
        self.assertAlmostEqual(result[4]["begin_time"] - result[3]["end_time"], -0.5)

    def test_tatoeba_license_guard(self):
        for license_value, expected in ((None, False), ("", False), ("unknown", False),
                                        ("CC-BY-NC", False), ("CC-BY-ND", False),
                                        ("CC-BY 4.0", True), ("CC BY 2.0 FR", True),
                                        ("CC0", True), ("CC-BY-NC-SA 4.0", False)):
            with self.subTest(license=license_value):
                self.assertEqual(is_open_tatoeba_license(license_value), expected)

    def test_sentence_case(self):
        self.assertEqual(normalize_librispeech_text("I'M SURE I'D GO. I'LL SAY I'VE SEEN IT!"),
                         "I'm sure I'd go. I'll say I've seen it!")
        self.assertEqual(normalize_librispeech_text("WHEN I GO HOME"), "When I go home")
        self.assertEqual(normalize_librispeech_text("Keep London intact."), "Keep London intact.")

    def assert_pack(self, report, rights):
        pack = report["pack_id"]
        plan = self.service.session_plan(pack)
        self.assertTrue(all(stage["task_ids"] for stage in plan["stages"].values()))
        self.assertFalse(next(p for p in self.service.list_packs() if p["id"] == pack)["is_demo"])
        for clip in plan["clips"]:
            for key, value in rights.items():
                self.assertEqual(clip["source_rights"][key], value)
            self.assertTrue((self.service.media_dir / clip["asset_ref"]).is_file())
        by_clip = {c["id"]: c for c in plan["clips"]}
        for task in plan["tasks"]:
            self.assertEqual(task["is_holdout_speaker"], task["stage_role"] in ("warmup", "holdout"))
            turns = {t["turn_id"]: t for t in by_clip[task["clip_id"]]["turns"]}
            for item in task["items"]:
                for span in item["evidence_spans"]:
                    turn = turns[span["turn_id"]]
                    self.assertEqual((span["start_ms"], span["end_ms"]), (turn["start_ms"], turn["end_ms"]))
        # Exercise the fourth table through a real learner submission, never synthetic seed attempts.
        task = plan["tasks"][0]
        self.service.submit_attempt(dict(task_id=task["id"], mode="first_practice",
                                         response={i["id"]: i["answer"] for i in task["items"]}))
        self.assertTrue(all(value > 0 for value in self.db.count().values()))

    def test_librispeech_end_to_end_idempotent(self):
        kwargs = dict(fetch_json=libri_json, fetch_bytes=lambda url: flac(), limit=3)
        report = ingest_librispeech_pack(self.db, self.service.media_dir, **kwargs)
        self.assertEqual(report["clips"], 5)
        self.assert_pack(report, LIBRI_RIGHTS)
        counts = self.db.count()
        before = self.db.list_attempts()
        ingest_librispeech_pack(self.db, self.service.media_dir, **kwargs)
        self.assertEqual(self.db.count(), counts)
        self.assertEqual(self.db.list_attempts(), before)
        clips = {c["id"]: c for c in self.db.list_clips()}
        speakers = {clips[t["clip_id"]]["turns"][0]["speaker_id"] for t in self.db.list_tasks(stage_role="blind")}
        for task in self.db.list_tasks():
            if task["is_holdout_speaker"]:
                self.assertNotIn(clips[task["clip_id"]]["turns"][0]["speaker_id"], speakers)

    def test_ami_end_to_end_idempotent(self):
        kwargs = dict(fetch_json=ami_json, fetch_bytes=lambda url: wav(5))
        report = ingest_ami_meeting_pack(self.db, self.service.media_dir, **kwargs)
        self.assertEqual(report["records"]["tasks"], 3)
        self.assert_pack(report, AMI_RIGHTS)
        counts = self.db.count()
        ingest_ami_meeting_pack(self.db, self.service.media_dir, **kwargs)
        self.assertEqual(self.db.count(), counts)
        main = self.db.list_tasks(stage_role="blind")[0]
        clip = self.db.get_clip(main["clip_id"])
        self.assertTrue(10 <= len(clip["turns"]) <= 22)
        self.assertTrue(35000 <= clip["end_ms"] <= 140000)
        self.assertEqual(len({t["speaker_id"] for t in clip["turns"]}), 4)
        self.assertTrue(any(b["start_ms"] < a["end_ms"] for a, b in zip(clip["turns"], clip["turns"][1:])))
        self.assertTrue((self.service.media_dir / "real/ami/EN2002a_sdm_holdout.wav").exists())

    def test_ami_filtered_pagination_and_sort(self):
        calls = []
        def pages(url):
            calls.append(parse_qs(urlparse(url).query))
            offset = int(calls[-1]["offset"][0])
            return {"rows": [{"row": dict(audio_id=str(i), meeting_id="EN2002a", speaker_id="A",
                                           begin_time=i, end_time=i + 1, text="HELLO")}
                              for i in reversed(range(offset, offset + (100 if offset == 0 else 2)))]}
        rows = fetch_ami_rows(fetch_json=pages)
        self.assertEqual(len(rows), 102)
        self.assertEqual([row["begin_time"] for row in rows], list(range(102)))
        self.assertIn("meeting_id", calls[0]["where"][0])

    def test_ami_parallel_downloads_preserve_order_and_page_limit(self):
        barrier = threading.Barrier(6)
        lock = threading.Lock()
        calls = []
        audio = {f"https://fixture/{i}.wav": wav(5, value=1000 + i) for i in range(22)}

        def fetch(url):
            with lock:
                calls.append(url)
                first_batch = len(calls) <= 6
            if first_batch:
                # A serial downloader cannot get all six requests to this barrier.
                barrier.wait(timeout=5)
            return audio[url]

        for page_limit in (None, 2):
            kwargs = {} if page_limit is None else dict(max_pages=page_limit)
            with (patch("earcraft.real_corpus.fetch_ami_rows", wraps=fetch_ami_rows) as rows,
                  patch("earcraft.real_corpus.mix_real_meeting_wav", wraps=mix_real_meeting_wav) as mix):
                ingest_ami_meeting_pack(self.db, self.service.media_dir, dry_run=True,
                                        fetch_json=ami_json, fetch_bytes=fetch, **kwargs)
            self.assertEqual([call.kwargs["max_pages"] for call in rows.call_args_list],
                             [4 if page_limit is None else page_limit] * 2)
            for call in mix.call_args_list:
                utterances = call.args[0]
                self.assertEqual([u["begin_time"] for u in utterances],
                                 sorted(u["begin_time"] for u in utterances))
                for utterance in utterances:
                    self.assertEqual(utterance["wav_bytes"], audio[utterance["audio"][0]["src"]])

    def test_dry_run_and_starter_use_injected_network(self):
        before = self.db.count()
        def fake_json(url):
            return ami_json(url) if "edinburghcstr" in url else libri_json(url)
        reports = ingest_starter_preset(self.db, self.tmp / "preview", dry_run=True,
                                        fetch_json=fake_json,
                                        fetch_bytes=lambda url: flac() if url.endswith(".flac") else wav(5))
        self.assertEqual(len(reports), 2)
        self.assertFalse((self.tmp / "preview").exists())
        self.assertEqual(self.db.count(), before)

    def test_tatoeba_rejects_without_downloading(self):
        result = ingest_tatoeba_pack(self.db, self.service.media_dir,
            fetch_json=lambda url: {"results": [dict(id=1, text="Hello", audios=[dict(id=2, license=None)])]},
            fetch_bytes=lambda url: self.fail("不得下载未授权音频"))
        self.assertEqual(result["clips"], 0)
        self.assertIn("未下载", result["message"])
        self.assertEqual(self.db.count("clips"), 0)

    def test_tatoeba_official_tsv_and_idempotence(self):
        path = self.tmp / "licenses.csv"
        path.write_text("1\t2\tReader\tCC BY 4.0\t\n", encoding="utf-8")
        # MPEG1 Layer III, 128 kbps, 44.1 kHz, two frames.
        mp3 = (b"\xff\xfb\x90\x00" + bytes(413)) * 2
        kwargs = dict(license_csv=path,
                      fetch_json=lambda url: {"results": [dict(id=1, text="Hello there", audios=[dict(id=2)])]},
                      fetch_bytes=lambda url: mp3)
        result = ingest_tatoeba_pack(self.db, self.service.media_dir, **kwargs)
        self.assertEqual(result["clips"], 1)
        self.assertEqual(self.db.list_clips()[0]["end_ms"], 52)
        counts = self.db.count()
        ingest_tatoeba_pack(self.db, self.service.media_dir, **kwargs)
        self.assertEqual(self.db.count(), counts)

    def test_pack_mixed_rights_and_demo_protection(self):
        self.db.upsert_clip(dict(id="demo", pack_id="mixed", source_rights={"is_demo": True}))
        self.assertTrue(self.service.list_packs()[0]["is_demo"])
        self.db.upsert_clip(dict(id="real", pack_id="mixed", source_rights=LIBRI_RIGHTS))
        self.assertFalse(self.service.list_packs()[0]["is_demo"])
        with self.assertRaises(ValueError):
            ingest_librispeech_pack(self.db, PROJECT_ROOT.parent / "outside", fetch_json=libri_json)

    def test_static_literal_url_guard_and_svg_namespace(self):
        for path in STATIC_DIR.iterdir():
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("http://", text)
            self.assertNotIn("https://", text)
        svg = ET.parse(STATIC_DIR / "favicon.svg")
        self.assertEqual(svg.getroot().tag, "{http://www.w3.org/2000/svg}svg")


if __name__ == "__main__":
    unittest.main()
