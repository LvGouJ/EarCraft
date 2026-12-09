import base64
import io
import json
import tempfile
import unittest
import wave
from array import array
from pathlib import Path
from unittest.mock import patch

from earcraft.api import EarCraftService
from earcraft.audio_synth import SAMPLE_RATE, mix_timeline
from earcraft.config import MEDIA_DIR, PROJECT_ROOT, SKILL_LINES
from earcraft.seed import seed_db
from earcraft.web_app import dispatch_request


def _request(service, method, path, payload=None):
    response = dispatch_request(service, method, path, {},
                                json.dumps(payload).encode() if payload is not None else b"")
    return response.status, json.loads(response.body)


class DemoPackTests(unittest.TestCase):
    def test_generate_and_reuse_sample_aligned_demo_audio(self):
        media = self.enterContext(tempfile.TemporaryDirectory(dir=PROJECT_ROOT))
        service = EarCraftService(":memory:", media, PROJECT_ROOT)
        self.addCleanup(service.db.close)
        with patch("earcraft.audio_synth._sapi_sentences", return_value=None):
            seed_db(service.db, media)
        counts = service.db.count()
        self.assertEqual(counts, {"clips": 6, "listening_points": 8, "tasks": 9, "review_attempts": 1})
        wav_times = {}
        for clip in service.list_clips():
            path = service.resolve_media_path(clip["asset_ref"])
            wav_times[path] = path.stat().st_mtime_ns
            with wave.open(str(path), "rb") as wav:
                self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1, 2, SAMPLE_RATE))
                self.assertEqual(clip["end_ms"], round(wav.getnframes() * 1000 / SAMPLE_RATE))
                self.assertTrue(any(wav.readframes(wav.getnframes())))
            self.assertTrue(clip["source_rights"]["is_demo"])
            self.assertEqual(clip["source_rights"]["synthesis_engine"], "python_formant")
            self.assertTrue((MEDIA_DIR / clip["asset_ref"]).is_file())
        with patch("earcraft.seed.synthesize_segments", side_effect=AssertionError("unexpected re-render")):
            seed_db(service.db, media)
        self.assertEqual(service.db.count(), counts)
        self.assertEqual({path: path.stat().st_mtime_ns for path in wav_times}, wav_times)

        packs = service.list_packs()
        self.assertEqual({pack["id"] for pack in packs}, {"l0_actions", "core_connected", "adv_meeting"})
        covered = set()
        for pack in packs:
            self.assertTrue(pack["title"] and pack["description"] and pack["level"] and pack["is_demo"])
            self.assertEqual((pack["clip_count"], pack["task_count"]), (2, 3))
            status, plan = _request(service, "GET", f'/api/session-plan/{pack["id"]}')
            self.assertEqual(status, 200)
            stages = plan["stages"]
            self.assertEqual(list(stages), [
                "stage_1_warmup", "stage_2_blind", "stage_3_recovery", "stage_4_holdout",
            ])
            self.assertEqual([stage["duration_minutes"] for stage in stages.values()], [3, 5, 7, 5])
            self.assertTrue(all(stage["task_ids"] and stage["clip_ids"] for stage in stages.values()))
            self.assertEqual(stages["stage_2_blind"]["task_ids"], stages["stage_3_recovery"]["task_ids"])
            covered.update(point["skill_line"] for point in plan["points"])
        self.assertEqual(covered, set(SKILL_LINES))

        core = service.get_task("core_primary_blind")
        core_turns = {turn["turn_id"]: turn for turn in service.get_clip("core_primary")["turns"]}
        for item in core["items"]:
            span = item["evidence_spans"][0]
            turn = core_turns[span["turn_id"]]
            self.assertEqual(span["quote"].lower(), item["answer"])
            self.assertTrue(turn["start_ms"] <= span["start_ms"] < span["end_ms"] <= turn["end_ms"])
            self.assertLess(span["end_ms"] - span["start_ms"], turn["end_ms"] - turn["start_ms"])

        meeting = service.get_clip("adv_meeting_3m")
        self.assertGreaterEqual(meeting["end_ms"], 150_000)
        self.assertLessEqual(meeting["end_ms"], 185_000)
        self.assertGreaterEqual(len(meeting["turns"]), 20)
        self.assertIn(650, [prev["end_ms"] - turn["start_ms"]
                            for prev, turn in zip(meeting["turns"], meeting["turns"][1:])])
        phone = service.get_clip("adv_holdout_call")
        self.assertTrue(20_000 <= phone["end_ms"] <= 30_000)
        task = service.get_task("adv_meeting_3m_blind")
        self.assertEqual(len(task["items"]), 4)
        turns = {turn["turn_id"]: turn for turn in meeting["turns"]}
        for item, rubric in zip(task["items"], task["rubric"]["items"]):
            self.assertTrue(item["evidence_spans"])
            self.assertEqual(item["evidence_spans"], rubric["evidence_spans"])
            for span in rubric["evidence_spans"]:
                turn = turns[span["turn_id"]]
                self.assertEqual(span["quote"], turn["text"])
                for field in ("start_ms", "end_ms", "speaker_id"):
                    self.assertEqual(span[field], turn[field])

    def test_overlap_is_mixed_into_pcm(self):
        wav_bytes, turns = mix_timeline([
            {"turn_id": "a", "samples": array("f", [0.25]) * SAMPLE_RATE},
            {"turn_id": "b", "samples": array("f", [0.25]) * SAMPLE_RATE},
        ], [0, -750])
        self.assertEqual([(turn["start_ms"], turn["end_ms"]) for turn in turns], [(0, 1000), (250, 1250)])
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
            self.assertEqual(wav.getnframes(), round(1.25 * SAMPLE_RATE))
            for second, expected in [(0.1, 8192), (0.5, 16384), (1.1, 8192)]:
                wav.setpos(round(second * SAMPLE_RATE))
                self.assertEqual(int.from_bytes(wav.readframes(1), "little", signed=True), expected)


class ImportAndStatsTests(unittest.TestCase):
    def setUp(self):
        path = self.enterContext(tempfile.TemporaryDirectory(dir=PROJECT_ROOT))
        self.service = EarCraftService(":memory:", path, path)
        self.addCleanup(self.service.db.close)
        self.audio = {"filename": "test.wav", "base64": base64.b64encode(b"RIFF").decode()}
        self.subtitles = {"text": "1\n00:00:00,000 --> 00:00:01,000\nOpen the window.\n"}

    @patch("earcraft.importer._whisper_path", return_value=None)
    def test_draft_transcript_fallback_and_safe_clip_resolution(self, _):
        clip = self.service.import_commit({"media": self.audio, "subtitles": self.subtitles})
        for payload in (self.audio, {"clip_id": clip["id"]}):
            status, body = _request(self.service, "POST", "/api/import/draft-transcript", payload)
            self.assertEqual(status, 200)
            self.assertFalse(body["available"])
            self.assertIn("whisper.cpp", body["reason"])
            self.assertEqual(body["turns"], [])
        self.assertEqual(list(self.service.media_dir.glob(".draft-*")), [])
        self.service.create_clip({"id": "unsafe", "asset_ref": "../outside.wav"})
        self.assertEqual(_request(self.service, "POST", "/api/import/draft-transcript",
                                  {"clip_id": "unsafe"})[0], 400)

    def test_import_exercise_defaults_customization_and_rollback(self):
        payload = {"media": self.audio, "subtitles": self.subtitles}
        clip = self.service.import_commit({**payload, "auto_create_task": True})
        self.assertEqual(clip["task"]["items"][0]["answer"], "window")
        self.assertEqual(clip["task"]["clip_id"], clip["id"])
        self.assertEqual(clip["task"]["point_ids"], [clip["points"][0]["id"]])
        custom = self.service.import_commit({**payload, "task": {
            "id": "custom", "response_type": "single_choice", "items": [{
                "answer": "a", "options": [{"id": "a", "label": "打开窗户"}], "explanation": "听句末。",
            }], "point": {"target": "动作", "skill_line": SKILL_LINES[1]},
        }})
        counts = self.service.db.count()
        self.assertEqual(custom["points"][0]["target"], "动作")
        status, _ = _request(self.service, "POST", "/api/import/commit", {**payload, "task": {"id": "custom"}})
        self.assertEqual(status, 409)
        self.assertEqual(self.service.db.count(), counts)
        self.assertEqual(len(list((self.service.media_dir / "imports").iterdir())), 2)
        attempt = self.service.submit_attempt({"task_id": "custom", "response": "a"})
        self.assertEqual(attempt["item_scores"][0]["expected_display"], "打开窗户")
        self.assertEqual(attempt["item_scores"][0]["explanation"], "听句末。")
        status, stats = _request(self.service, "GET", "/api/stats")
        self.assertEqual(status, 200)
        self.assertEqual(set(stats["summary"]), {
            "overall_strict_transfer", "overall_same_clip_recovery", "overall_first_practice", "total_attempts",
        })
        self.assertEqual(stats["summary"]["total_attempts"], 1)
        self.assertEqual(stats["summary"]["overall_first_practice"]["display"], "1/1")
