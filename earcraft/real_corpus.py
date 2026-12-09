"""Standard-library corpus acquisition. Network functions are injectable at every entry point."""

from array import array
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
import struct
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import wave

from .config import MEDIA_DIR, PROJECT_ROOT, SKILL_LINES
from .seed import _atomic_write, _point, _span, _task

HF_SERVER = "https://datasets-server.huggingface.co"
AMI_RIGHTS = dict(is_demo=False, corpus="AMI Meeting Corpus", license="CC-BY-4.0",
                  attribution="University of Edinburgh / AMI Consortium (edinburghcstr/ami)",
                  url="https://huggingface.co/datasets/edinburghcstr/ami")
LIBRI_RIGHTS = dict(is_demo=False, corpus="LibriSpeech ASR", license="CC-BY-4.0",
                    attribution="Vassil Panayotov et al. (openslr/librispeech_asr)",
                    url="https://huggingface.co/datasets/openslr/librispeech_asr")


def fetch_bytes(url):
    """Fetch with bounded retries, including transient HTTP errors only."""
    for attempt in range(3):
        try:
            request = Request(url, headers={"User-Agent": "EarCraft/1.0 (open corpus importer)"})
            with urlopen(request, timeout=30) as response:
                return response.read()
        except HTTPError as error:
            if error.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise
        time.sleep(0.5 * 2 ** attempt)


def fetch_json(url):
    return json.loads(fetch_bytes(url).decode("utf-8"))


def flac_duration_ms(data: bytes) -> int:
    if (len(data) < 42 or data[:4] != b"fLaC" or data[4] & 127 != 0
            or int.from_bytes(data[5:8], "big") != 34):
        raise ValueError("无效 FLAC：首个元数据块必须是完整 STREAMINFO")
    packed = int.from_bytes(data[18:26], "big")
    rate, samples = packed >> 44, packed & ((1 << 36) - 1)
    if not rate or not samples:
        raise ValueError("FLAC 采样率或总帧数为零")
    return (samples * 1000 + rate // 2) // rate


def wav_info_and_pcm(data: bytes) -> tuple[int, array]:
    """Decode little-endian PCM16/Float32 RIFF, including extensible formats."""
    invalid = "无效 PCM/Float WAV"
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError(invalid)
    limit = 8 + struct.unpack_from("<I", data, 4)[0]
    if limit < 12 or limit > len(data):
        raise ValueError(invalid)
    fmt, raw = None, None
    offset = 12
    while offset < limit:
        if offset + 8 > limit:
            raise ValueError(invalid)
        tag, size = struct.unpack_from("<4sI", data, offset)
        start = offset + 8
        end = start + size
        offset = end + (size & 1)
        if offset > limit:
            raise ValueError(invalid)
        if tag == b"fmt " and fmt is None:
            fmt = data[start:end]
        elif tag == b"data" and raw is None:
            raw = data[start:end]
    if fmt is None or len(fmt) < 16 or not raw:
        raise ValueError(invalid)
    fmt_tag, channels, rate, _, block_align, bits = struct.unpack_from("<HHIIHH", fmt)
    if fmt_tag == 0xFFFE:
        if len(fmt) < 40:
            raise ValueError(invalid)
        extension_size = struct.unpack_from("<H", fmt, 16)[0]
        if extension_size < 22 or 18 + extension_size > len(fmt):
            raise ValueError(invalid)
        fmt_tag = struct.unpack_from("<H", fmt, 24)[0]
    if (channels not in (1, 2) or rate <= 0
            or (fmt_tag, bits) not in ((1, 16), (3, 32))
            or block_align != channels * (bits // 8) or len(raw) % block_align):
        raise ValueError(invalid)

    pcm = array("f")
    code = "h" if fmt_tag == 1 else "f"
    for frame in struct.iter_unpack("<" + code * channels, raw):
        if fmt_tag == 1:
            value = sum(frame) / (32768 * channels)
        else:
            # Silence NaN; clip infinities and out-of-range samples before downmixing.
            value = sum(0.0 if math.isnan(v) else max(-1.0, min(1.0, v))
                        for v in frame) / channels
        pcm.append(value)
    return rate, pcm


def mix_real_meeting_wav(utterances, sample_rate=16000) -> tuple[bytes, list[dict]]:
    if sample_rate <= 0 or not utterances:
        raise ValueError("混音需要话轮和正采样率")
    ordered = sorted(utterances, key=lambda u: (u["begin_time"], u["end_time"]))
    t0 = min(u["begin_time"] for u in ordered)
    segments, turns = [], []
    for index, utterance in enumerate(ordered):
        begin, end = utterance["begin_time"], utterance["end_time"]
        if not math.isfinite(begin) or not math.isfinite(end) or end <= begin:
            raise ValueError("话轮时间须有限且结束晚于开始")
        rate, pcm = wav_info_and_pcm(utterance["wav_bytes"])
        # Linear sample-rate conversion preserves speaking speed; never time-stretch text.
        count = round(len(pcm) * sample_rate / rate)
        if rate != sample_rate:
            converted = array("f")
            for i in range(count):
                position = i * rate / sample_rate
                left = min(int(position), len(pcm) - 1)
                fraction = position - left
                converted.append(pcm[left] * (1 - fraction) + pcm[min(left + 1, len(pcm) - 1)] * fraction)
            pcm = converted
        start = round((begin - t0) * sample_rate)
        # Corpus segment audio is authoritative for the precise sample end.
        stop = start + len(pcm)
        if stop <= start:
            raise ValueError("话轮音频为空")
        segments.append((start, pcm))
        turns.append({"turn_id": f"turn_{index + 1:03d}",
                      "speaker_id": str(utterance["speaker_id"]),
                      "speaker_name": str(utterance["speaker_name"]),
                      "start_ms": round(start * 1000 / sample_rate),
                      "end_ms": round(stop * 1000 / sample_rate),
                      "text": utterance["text"], "text_status": "verified"})
    mixed = array("f", [0]) * max(start + len(pcm) for start, pcm in segments)
    for start, pcm in segments:
        for i, value in enumerate(pcm, start):
            mixed[i] += value
    peak = max(abs(value) for value in mixed)
    gain = 0.92 / peak if peak > 0.92 else 1.0
    encoded = array("h", (round(value * gain * 32767) for value in mixed))
    if sys.byteorder != "little":
        encoded.byteswap()
    output = io.BytesIO()
    with wave.open(output, "wb") as target:
        target.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        target.writeframes(encoded.tobytes())
    return output.getvalue(), turns


def normalize_librispeech_text(text: str) -> str:
    text = " ".join(text.split())
    if not text.isupper():
        return text
    text = text.lower()
    text = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m[1] + m[2].upper(), text)
    return re.sub(r"\bi(?:['’](?:m|d|ll|ve))?\b", lambda m: "I" + m[0][1:], text)


def is_open_tatoeba_license(license_str: str | None) -> bool:
    if not isinstance(license_str, str):
        return False
    value = license_str.upper()
    if "NC" in value or "ND" in value:
        return False
    return bool(re.search(r"\bCC(?:[- ]BY|0)\b", value))


def _rows(dataset, config, split, *, fetch_json, max_pages=8, where=None, query=None):
    endpoint = "filter" if where else "search" if query else "rows"
    result, seen = [], set()
    for page in range(max_pages):
        params = dict(dataset=dataset, config=config, split=split, offset=page * 100, length=100)
        if where:
            params.update(where=where, orderby='"begin_time"')
        if query:
            params["query"] = query
        payload = fetch_json(HF_SERVER + "/" + endpoint + "?" + urlencode(params))
        entries = payload.get("rows", [])
        if not entries:
            break
        for entry in entries:
            row = entry.get("row", entry)
            identity = str(row.get("audio_id", row.get("id", json.dumps(row, sort_keys=True))))
            if identity not in seen:
                seen.add(identity)
                result.append(row)
        total = payload.get("num_rows_total")
        if len(entries) < 100 or (total is not None and (page + 1) * 100 >= total):
            break
    return result


def fetch_ami_rows(config="ihm", split="test", meeting_id=None, max_pages=8, *, fetch_json=fetch_json):
    meeting_id = meeting_id or "EN2002a"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", meeting_id):
        raise ValueError("meeting 须为字母、数字、下划线或短横线")
    rows = _rows("edinburghcstr/ami", config, split, fetch_json=fetch_json,
                 max_pages=max_pages, where=f'"meeting_id"=\'{meeting_id}\'')
    return sorted((row for row in rows if row.get("meeting_id") == meeting_id
                   and re.search(r"[A-Za-z]", row.get("text", ""))
                   and float(row["end_time"]) > float(row["begin_time"])),
                  key=lambda row: (float(row["begin_time"]), float(row["end_time"])))


def _audio_url(row):
    audio = row.get("audio")
    if isinstance(audio, list):
        audio = next((item for item in audio if item.get("src", "").split("?")[0].endswith(".wav")), audio[0] if audio else {})
    if isinstance(audio, dict):
        audio = audio.get("src") or audio.get("url")
    if not isinstance(audio, str) or not audio.startswith(("https://", "http://")):
        raise ValueError("数据集没有可下载的音频 URL")
    return audio


def _compact(rows):
    """Remove only unoccupied long silence; preserve every overlap, including nested turns."""
    result, shift, frontier = [], 0.0, None
    for row in rows:
        begin, end = float(row["begin_time"]), float(row["end_time"])
        if frontier is not None and begin - frontier > 4:
            shift += begin - frontier - 0.9
        result.append({**row, "begin_time": begin - shift, "end_time": end - shift})
        frontier = max(frontier or end, end)
    return result


def _meeting_window(rows, minimum, maximum, low, high, *, avoid=None):
    if not rows:
        raise ValueError("指定会议没有可用英文话轮")
    candidates = []
    for start in range(len(rows)):
        for size in range(minimum, min(maximum, len(rows) - start) + 1):
            original = rows[start:start + size]
            window = _compact(original)
            duration = max(r["end_time"] for r in window) - window[0]["begin_time"]
            voices = len({r["speaker_id"] for r in window})
            frontier, overlaps = float(original[0]["end_time"]), 0
            for row in original[1:]:
                overlaps += float(row["begin_time"]) < frontier
                frontier = max(frontier, float(row["end_time"]))
            outside = avoid is None or (float(original[0]["begin_time"]) >= avoid[1]
                                        or max(float(r["end_time"]) for r in original) <= avoid[0])
            score = (low <= duration <= high, outside, min(voices, 4) >= 3,
                     overlaps > 0, size / max(duration, 1), min(voices, 4), size)
            candidates.append((score, original))
    if not candidates:
        raise ValueError(f"话轮不足：至少需要 {minimum} 条，实际 {len(rows)} 条")
    return max(candidates, key=lambda candidate: candidate[0])[1]


def _safe_root(media_dir):
    root = Path(media_dir).resolve()
    if not root.is_relative_to(PROJECT_ROOT.resolve()):
        raise ValueError("媒体目录必须位于 EarCraft 工作目录内")
    return root


def _clip(key, pack, title, turns, asset, rights):
    return dict(id=key, pack_id=pack, title=title,
                level="advanced" if pack == "real_ami_meeting" else "core",
                asset_ref=asset, start_ms=0, end_ms=max(t["end_ms"] for t in turns),
                turns=turns, source_rights=dict(rights))


def _gap_items(turns):
    items = []
    for i, turn in enumerate(turns):
        words = list(re.finditer(r"[A-Za-z]+(?:['’][A-Za-z]+)*", turn["text"]))
        if not words:
            continue
        word = max(words, key=lambda m: len(m[0]))
        items.append(dict(id=f"gap_{i + 1}", response_type="transcript_gap",
                          prompt=turn["text"][:word.start()] + "____" + turn["text"][word.end():],
                          answer=word[0], explanation="结合前后文听清缺失词，回听原句核对。",
                          evidence_spans=[_span(turn)]))
    return items


def _install(db, media_dir, pack, materials, skills, *, dry_run=False, meeting=False):
    """Prepare before mutating. Never manufacture learner attempts during ingestion."""
    root = _safe_root(media_dir)
    clips = [material[0] for material in materials]
    roles = {role for _, _, role in materials}
    if not {"blind", "warmup", "holdout"} <= roles:
        raise ValueError("完整语料包需要独立的主材料、热身和留出材料")
    holdout_window = None
    if meeting:
        warm = next(c for c, _, r in materials if r == "warmup")
        hold = next(c for c, _, r in materials if r == "holdout")
        holdout_window = [t for t in hold["turns"] if t["start_ms"] >= warm["end_ms"]]
        if not holdout_window:
            raise ValueError("远场片段缺少未在热身曝光的独立验收话轮")
    report = dict(pack_id=pack, clips=len(clips),
                  speakers=len({t["speaker_id"] for c in clips for t in c["turns"]}),
                  duration_ms=sum(c["end_ms"] for c in clips),
                  licenses=sorted({c["source_rights"]["license"] for c in clips}),
                  dry_run=dry_run, records=dict(clips=len(clips), listening_points=len(skills),
                                              tasks=len(materials), review_attempts=0))
    if dry_run:
        return report
    with db.transaction():
        for clip, content, _ in materials:
            path = root / clip["asset_ref"]
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(path, content)
            db.upsert_clip(clip)
        points = [_point(db, f"{pack}_skill_{skill}", skill, SKILL_LINES[skill],
                         "从真人原声辨听文本、衔接与声场变化。",
                         *((c["id"], c["turns"]) for c in clips)) for skill in skills]
        for clip, _, role in materials:
            window = holdout_window if meeting and role == "holdout" else None
            items = _gap_items(window or clip["turns"])
            kind = "transcript_gap"
            if meeting and role in ("blind", "warmup"):
                names = dict.fromkeys(t["speaker_id"] for c in clips for t in c["turns"])
                items = [dict(id=f"speaker_{i + 1}", prompt=f"第 {i + 1} 条发言来自谁？",
                              response_type="single_choice",
                              answer=t["speaker_id"],
                              options=[dict(id=s, label=s) for s in names],
                              explanation="对照声线及相邻发言，核对发言者。",
                              evidence_spans=[_span(t)]) for i, t in enumerate(clip["turns"][:4 if role == "blind" else 1])]
                kind = "structured_multi_item" if role == "blind" else "single_choice"
                if role == "blind":
                    items.extend(_gap_items(clip["turns"][:2]))
                    repair = next((t for t in clip["turns"] if re.search(
                        r"\b(sorry|pardon|mean|clarify|actually|but|right)\b|\?", t["text"], re.I)), None)
                    if repair:
                        marker = re.search(r"\b(sorry|pardon|mean|clarify|actually|but|right)\b|\?", repair["text"], re.I)[0]
                        items.append(dict(id="interaction", response_type="single_choice",
                                          prompt=f"哪条发言中出现了互动线索「{marker}」？",
                                          answer=repair["turn_id"],
                                          options=[dict(id=t["turn_id"], label=t["text"]) for t in
                                                   [repair, *[t for t in clip["turns"] if t is not repair][:2]]],
                                          explanation="回听该话轮及相邻发言，核对语气、转折或澄清线索。",
                                          evidence_spans=[_span(repair)]))
            hints = [dict(item_id=item["id"], type=kind, text=cue, evidence_spans=item["evidence_spans"])
                     for item in items for kind, cue in (
                         ("semantic", "先根据句子上下文判断缺词或说话人的衔接。"),
                         ("acoustic", "注意词重音、弱读和相邻词边界，区分重叠声线。"),
                         ("evidence_span", "回听证据话轮，再关字回听整句。"))]
            task = _task(db, clip, points, kind,
                         items, role=role, prompt="完整听真人原声，再完成辨听。", hints=hints, window=window)
            if window:
                # Nested turns can end later than the final turn in begin-time order.
                task["playback_policy"]["window"] = {
                    "start_ms": min(t["start_ms"] for t in window),
                    "end_ms": max(t["end_ms"] for t in window),
                }
                db.upsert_task(task)
    return report


def ingest_ami_meeting_pack(db, media_dir=MEDIA_DIR, *, meeting_id="EN2002a", limit=22,
                            max_pages=4, fetch_json=fetch_json, fetch_bytes=fetch_bytes, dry_run=False):
    root = _safe_root(media_dir)
    main = fetch_ami_rows(meeting_id=meeting_id, max_pages=max_pages, fetch_json=fetch_json)
    chosen = _meeting_window(main, 10, min(22, max(10, limit)), 35, 140)
    interval = (float(chosen[0]["begin_time"]), max(float(r["end_time"]) for r in chosen))
    far = fetch_ami_rows("sdm", meeting_id=meeting_id, max_pages=max_pages, fetch_json=fetch_json)
    far = _meeting_window(far, 4, 8, 15, 35, avoid=interval)
    if len(far) < 4:
        raise ValueError("远场材料不足以拆分热身与留出验收")
    materials = []
    for config, rows in (("ihm", chosen), ("sdm_holdout", far)):
        compacted = _compact(rows)
        with ThreadPoolExecutor(max_workers=6) as executor:
            audio = list(executor.map(fetch_bytes, (_audio_url(row) for row in compacted)))
        utterances = [{**row, "speaker_name": str(row["speaker_id"]),
                       "text": normalize_librispeech_text(row["text"]),
                       "wav_bytes": raw} for row, raw in zip(compacted, audio)]
        wav, turns = mix_real_meeting_wav(utterances)
        asset = f"real/ami/{meeting_id}_{config}.wav"
        key = f"real_ami_{meeting_id}_{config}"
        clip = _clip(key, "real_ami_meeting", f"AMI {meeting_id} · {config}", turns, asset, AMI_RIGHTS)
        if config == "ihm":
            materials.append((clip, wav, "blind"))
        else:
            # Only the prefix is exposed during warmup; holdout playback starts in the latter half.
            split = len(rows) // 2
            warm_wav, warm_turns = mix_real_meeting_wav(utterances[:split])
            warm = _clip(key + "_warmup", clip["pack_id"], clip["title"] + " · 热身", warm_turns,
                         f"real/ami/{meeting_id}_sdm_warmup.wav", AMI_RIGHTS)
            materials.append((warm, warm_wav, "warmup"))
            # Retain the required full far-field asset, with task playback restricted to its latter turns.
            materials.append((clip, wav, "holdout"))
    report = _install(db, root, "real_ami_meeting", materials, (1, 2, 3), dry_run=dry_run, meeting=True)
    report["transfer_basis"] = "真实远场单麦声场；可能包含主材料中的同一说话人"
    return report


def ingest_librispeech_pack(db, media_dir=MEDIA_DIR, *, query=None, limit=3, max_pages=8,
                            fetch_json=fetch_json, fetch_bytes=fetch_bytes, dry_run=False):
    _safe_root(media_dir)
    clean = _rows("openslr/librispeech_asr", "all", "test.clean", fetch_json=fetch_json,
                  max_pages=max_pages, query=query)
    clean = [r for r in clean if re.search(r"[A-Za-z]", r.get("text", ""))]
    clean = sorted(clean, key=lambda r: (not 5 <= len(r["text"].split()) <= 25,
                                         len(r["text"].split()), str(r.get("id", ""))))
    diverse, seen = [], set()
    for row in clean:
        if str(row["speaker_id"]) not in seen:
            diverse.append(row)
            seen.add(str(row["speaker_id"]))
    chosen_ids = {str(r.get("id", _audio_url(r))) for r in diverse}
    clean = (diverse + [r for r in clean if str(r.get("id", _audio_url(r))) not in chosen_ids])[:max(2, min(4, limit))]
    if len(clean) < 2:
        raise ValueError("test.clean 未找到至少两条真实英文句子，请调整 query")
    speakers = {str(r["speaker_id"]) for r in clean}
    other = _rows("openslr/librispeech_asr", "all", "test.other", fetch_json=fetch_json, max_pages=max_pages)
    other = [r for r in other if str(r["speaker_id"]) not in speakers and re.search(r"[A-Za-z]", r.get("text", ""))]
    if len(other) < 2:
        raise ValueError("test.other 缺少独立于主材料说话人的两条留出录音")
    # Prefer another voice for final transfer, and always use another utterance.
    warm = other[0]
    hold = next((r for r in other[1:] if r["speaker_id"] != warm["speaker_id"]), other[1])
    materials = []
    for row, role, split in ([(r, "blind", "test.clean") for r in clean]
                             + [(warm, "warmup", "test.other"), (hold, "holdout", "test.other")]):
        raw = fetch_bytes(_audio_url(row))
        duration = flac_duration_ms(raw)
        key = "real_libri_" + hashlib.sha256(str(row.get("id", _audio_url(row))).encode()).hexdigest()[:20]
        turn = dict(turn_id=key + "_1", speaker_id=str(row["speaker_id"]),
                    speaker_name="LibriSpeech " + str(row["speaker_id"]), start_ms=0, end_ms=duration,
                    text=normalize_librispeech_text(row["text"]), text_status="verified")
        clip = _clip(key, "real_librispeech_core", "LibriSpeech · " + turn["text"][:65], [turn],
                     f"real/librispeech/{key}.flac", {**LIBRI_RIGHTS, "split": split})
        materials.append((clip, raw, role))
    report = _install(db, media_dir, "real_librispeech_core", materials, (0, 2), dry_run=dry_run)
    report["records"]["tasks"] = len(clean) + 2
    return report


def _license_lookup(path):
    if not path:
        return {}
    result = {}
    with Path(path).open(encoding="utf-8-sig", newline="") as source:
        # Official export is tab-separated: sentence id, audio id, user, license, attribution URL.
        for row in csv.reader(source, delimiter="\t"):
            if len(row) >= 4 and row[0].isdigit() and row[1].isdigit():
                result[(row[0], row[1])] = (row[3], row[2], row[4] if len(row) > 4 else "")
    return result


def _mp3_duration_ms(data):
    """Sum MPEG Layer III frame durations, including VBR, without decoding audio."""
    offset, seconds, frames = 0, 0.0, 0
    if data[:3] == b"ID3" and len(data) >= 10:
        size = 0
        for byte in data[6:10]:
            size = (size << 7) | (byte & 127)
        offset = 10 + size + (10 if data[5] & 16 else 0)
    while offset + 4 <= len(data):
        header = int.from_bytes(data[offset:offset + 4], "big")
        version, layer = (header >> 19) & 3, (header >> 17) & 3
        rate_index, bitrate_index = (header >> 10) & 3, (header >> 12) & 15
        if header >> 21 != 2047 or version == 1 or layer != 1 or rate_index == 3 or bitrate_index in (0, 15):
            if frames:
                break
            offset += 1
            continue
        rate = (44100, 48000, 32000)[rate_index] // (1 if version == 3 else 2 if version == 2 else 4)
        bitrates = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320) if version == 3 else (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
        length = (144 if version == 3 else 72) * bitrates[bitrate_index] * 1000 // rate + ((header >> 9) & 1)
        if offset + length > len(data):
            raise ValueError("MP3 音频帧不完整")
        seconds += (1152 if version == 3 else 576) / rate
        frames += 1
        offset += length
    if not frames:
        raise ValueError("未找到有效 MP3 Layer III 音频帧")
    return round(seconds * 1000)


def ingest_tatoeba_pack(db, media_dir=MEDIA_DIR, *, query=None, limit=4, license_csv=None,
                        fetch_json=fetch_json, fetch_bytes=fetch_bytes, dry_run=False):
    root = _safe_root(media_dir)
    lookup = _license_lookup(license_csv)
    payload = fetch_json("https://tatoeba.org/en/api_v0/search?" + urlencode(
        dict(from_="eng", query=query or "", has_audio="yes", to="none")).replace("from_=", "from="))
    candidates = payload.get("results", [])
    materials, skipped = [], 0
    for sentence in candidates:
        if sentence.get("lang", "eng") != "eng":
            continue
        for audio in sentence.get("audios", []):
            sid, aid = str(sentence["id"]), str(audio["id"])
            if not sid.isdigit() or not aid.isdigit():
                continue
            license_value, user, attribution_url = lookup.get((sid, aid),
                (audio.get("license"), audio.get("author") or audio.get("user", ""), ""))
            if not is_open_tatoeba_license(license_value):
                skipped += 1
                continue
            url = audio.get("download_url") or f"https://tatoeba.org/en/audio/download/{aid}"
            raw = fetch_bytes(url)
            duration = _mp3_duration_ms(raw)
            key = f"real_tatoeba_{sid}_{aid}"
            user = user.get("username", "") if isinstance(user, dict) else str(user)
            turn = dict(turn_id=key + "_1", speaker_id=user or "unknown_" + aid,
                        speaker_name=user or "未标注说话人", start_ms=0, end_ms=duration,
                        text=sentence["text"], text_status="verified")
            rights = dict(is_demo=False, corpus="Tatoeba", license=license_value,
                          attribution=user or "Tatoeba audio contributor", url=url,
                          attribution_url=attribution_url)
            clip = _clip(key, "real_tatoeba", sentence["text"], [turn], f"real/tatoeba/{key}.mp3", rights)
            materials.append((clip, raw))
            break
        if len(materials) >= max(1, limit):
            break
    if not materials:
        return dict(pack_id="real_tatoeba", clips=0, speakers=0, duration_ms=0, licenses=[],
                    records=dict(clips=0, listening_points=0, tasks=0, review_attempts=0),
                    skipped=skipped, dry_run=dry_run,
                    message="全部候选项均无明确开放音频授权或无可用音频，未下载、未入库；可提供官方 license CSV。")
    if not dry_run:
        with db.transaction():
            for clip, raw in materials:
                path = root / clip["asset_ref"]
                path.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write(path, raw)
                db.upsert_clip(clip)
                point = _point(db, clip["id"] + "_flow", 0, "真人短句关键词", "根据真人原声辨听关键词。",
                               (clip["id"], clip["turns"]))
                _task(db, clip, [point], "transcript_gap", _gap_items(clip["turns"]), prompt="听真人短句，补全关键词。")
    return dict(pack_id="real_tatoeba", clips=len(materials),
                speakers=len({c["turns"][0]["speaker_id"] for c, _ in materials}),
                duration_ms=sum(c["end_ms"] for c, _ in materials),
                licenses=sorted({c["source_rights"]["license"] for c, _ in materials}),
                records=dict(clips=len(materials), listening_points=len(materials), tasks=len(materials), review_attempts=0),
                skipped=skipped, dry_run=dry_run)


def ingest_starter_preset(db, media_dir=MEDIA_DIR, *, fetch_json=fetch_json, fetch_bytes=fetch_bytes,
                          dry_run=False, meeting_id="EN2002a", limit=None, query=None):
    common = dict(fetch_json=fetch_json, fetch_bytes=fetch_bytes, dry_run=dry_run)
    return [ingest_librispeech_pack(db, media_dir, query=query, limit=limit or 3, **common),
            ingest_ami_meeting_pack(db, media_dir, meeting_id=meeting_id, limit=limit or 22, **common)]
