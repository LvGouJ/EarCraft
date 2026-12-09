import base64
import binascii
import re
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from urllib.parse import unquote
from uuid import uuid4

from .config import ATTEMPT_MODES, SKILL_LINES, DEFAULT_HOST, DEFAULT_PORT
from .network import detect_lan_ipv4_addresses, render_qr_svg, _lan_ipv4
from .db import EarCraftDB
from .importer import apply_offset_and_edits, generate_draft_transcript, parse_subtitles, probe_local_media_tools
from .metrics import compute_dashboard_stats, score_attempt

MEDIA_EXTENSIONS = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".webm", ".mp4"}
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
_RANGE = re.compile(r"bytes=([0-9]*)-([0-9]*)", re.IGNORECASE | re.ASCII)


class APIError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _bounded_decimal(digits, limit):
    digits = digits.lstrip("0") or "0"
    max_digits = str(limit)
    if (len(digits), digits) > (len(max_digits), max_digits):
        return limit
    return int(digits)


def parse_byte_range(range_header, total_size):
    if type(total_size) is not int or total_size < 0:
        raise ValueError("文件长度须为非负整数")
    if range_header is None:
        return {"status": 200, "start": 0, "end": total_size - 1, "length": total_size}
    invalid = {
        "status": 416, "start": None, "end": None, "length": 0,
        "content_range": f"bytes */{total_size}",
    }
    match = _RANGE.fullmatch(range_header.strip())
    if not match or total_size == 0:
        return invalid
    first, last = match.groups()
    if first:
        start = _bounded_decimal(first, total_size)
        end = _bounded_decimal(last, total_size - 1) if last else total_size - 1
        if start >= total_size or end < start:
            return invalid
    elif last:
        suffix_size = _bounded_decimal(last, total_size)
        if suffix_size == 0:
            return invalid
        start, end = total_size - suffix_size, total_size - 1
    else:
        return invalid
    return {
        "status": 206, "start": start, "end": end, "length": end - start + 1,
        "content_range": f"bytes {start}-{end}/{total_size}",
    }


def _safe_parts(subpath):
    decoded = unquote(subpath)
    parts = decoded.split("/")
    for part in parts:
        if (
            not part or part in (".", "..") or part.endswith((" ", "."))
            or any(char in part for char in '\\:<>"|?*')
            or any(ord(char) < 32 for char in part)
            or PureWindowsPath(part).is_reserved()
        ):
            raise APIError(400, "路径包含无效或越界的部分")
    return parts


def _resolve_path(root, subpath):
    try:
        resolved = root.joinpath(*_safe_parts(subpath)).resolve()
    except (OSError, RuntimeError) as error:
        raise APIError(400, "无法解析本地路径") from error
    if not resolved.is_relative_to(root):
        raise APIError(400, "路径超出允许的目录")
    return resolved


def _decode_media(encoded):
    if encoded is None:
        return None
    if not isinstance(encoded, str):
        raise APIError(400, "媒体须为 Base64 字符串")
    if len(encoded) > ((MAX_UPLOAD_BYTES + 2) // 3) * 4:
        raise APIError(413, "媒体文件超过大小上限")
    try:
        return base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as error:
        raise APIError(400, "媒体的 Base64 编码无效") from error


def _media_extension(filename, content):
    if not isinstance(filename, str) or len(_safe_parts(filename)) != 1:
        raise APIError(400, "媒体文件名须为单一文件名")
    extension = Path(filename).suffix.lower()
    if extension not in MEDIA_EXTENSIONS:
        raise APIError(400, "不支持的媒体文件格式")
    if not isinstance(content, bytes) or not content:
        raise APIError(400, "媒体文件为空或无效")
    if len(content) > MAX_UPLOAD_BYTES:
        raise APIError(413, "媒体文件超过大小上限")
    return extension


def _import_exercise(db, clip, config):
    config = dict(config)
    point_config = config.pop("point", None)
    if point_config is not None and not isinstance(point_config, dict):
        raise APIError(400, "task.point 须为对象")
    point_ids = config.get("point_ids", [])
    if not isinstance(point_ids, list) or any(not isinstance(value, str) for value in point_ids):
        raise APIError(400, "point_ids 须为字符串列表")
    if any(db.get_point(point_id) is None for point_id in point_ids):
        raise APIError(400, "task.point_ids 引用了不存在的听力点")

    items = []
    examples = []
    for turn in clip["turns"]:
        words = list(re.finditer(r"[A-Za-z]+(?:['’][A-Za-z]+)*", turn["text"]))
        if not words:
            continue
        word = words[-1]
        span = {key: turn[key] for key in ("turn_id", "speaker_id", "start_ms", "end_ms")}
        span["quote"] = turn["text"]
        items.append({
            "id": "gap", "prompt": turn["text"][:word.start()] + "____" + turn["text"][word.end():],
            "answer": word.group(), "evidence_spans": [span],
        })
        examples.append({"clip_id": clip["id"], "label": "导入字幕", "note": "",
                         "evidence_spans": [span]})
        break
    if not items and not config.get("items"):
        raise APIError(400, "自动出题需要带英文文本的字幕，或在 task.items 中提供题目")
    if not point_ids or point_config is not None:
        point = db.create_point({
            "skill_line": SKILL_LINES[0], "target": clip["title"] or "导入材料听辨",
            "description": "根据导入材料辨认句中关键词。", "examples": examples,
            **(point_config or {}),
        })
        point_ids = [*point_ids, point["id"]]
    return db.create_task({
        "stage_role": "blind", "speaker_group": "imported",
        "prompt": "听材料，填写句中缺失的词。", "response_type": "transcript_gap", "items": items,
        "playback_policy": {"initial_speed": 1.0, "captions_default": False},
        **config, "point_ids": point_ids, "clip_id": clip["id"],
    })


class EarCraftService:
    def __init__(self, db_path, media_dir, static_dir):
        self.allow_lan = False
        self.bind_host = DEFAULT_HOST
        self.port = DEFAULT_PORT
        self.db = EarCraftDB(db_path)
        self.media_dir = Path(media_dir).resolve()
        self.static_dir = Path(static_dir).resolve()

    def configure_network(self, *, allow_lan=False, bind_host=DEFAULT_HOST, port=DEFAULT_PORT):
        self.allow_lan = allow_lan
        self.bind_host = bind_host
        self.port = port

    def network_info(self) -> dict:
        local = f"http://{DEFAULT_HOST}:{self.port}/"
        info = {"lan_enabled": self.allow_lan, "bind_host": self.bind_host if self.allow_lan else DEFAULT_HOST,
                "port": self.port, "primary_url": local, "urls": [], "qr_svg": "",
                "adb_reverse_hint": f"adb reverse tcp:{self.port} tcp:{self.port}"}
        if not self.allow_lan:
            info["enable_hint"] = ".\\start.ps1 -Lan 或 python server.py --lan"
            return info
        addresses = detect_lan_ipv4_addresses()
        if _lan_ipv4(self.bind_host):
            addresses = list(dict.fromkeys([self.bind_host, *addresses]))
        info["urls"] = [f"http://{ip}:{self.port}/" for ip in addresses]
        info["primary_url"] = info["urls"][0] if addresses else local
        info["qr_svg"] = render_qr_svg(info["primary_url"])
        if not addresses:
            info["enable_hint"] = "未检测到局域网 IPv4，请连接 Wi-Fi 后重试，或使用 USB 转发。"
        return info

    def health(self):
        self.db.count("clips")
        return {"status": "ok"}

    def stats(self):
        return compute_dashboard_stats(self.db)

    def list_packs(self):
        from .seed import PACK_METADATA

        packs = {}
        clip_packs = {}
        for clip in self.db.list_clips():
            pack_id = clip["pack_id"]
            clip_packs[clip["id"]] = pack_id
            pack = packs.setdefault(pack_id, {
                "id": pack_id, "title": pack_id or "未分组", "level": clip["level"],
                "description": "", **PACK_METADATA.get(pack_id, {}),
                "clip_count": 0, "task_count": 0, "is_demo": True,
            })
            pack["clip_count"] += 1
            rights = clip["source_rights"]
            pack["is_demo"] &= isinstance(rights, dict) and rights.get("is_demo") is True
        for task in self.db.list_tasks():
            if task["clip_id"] in clip_packs:
                packs[clip_packs[task["clip_id"]]]["task_count"] += 1
        return [packs[pack_id] for pack_id in sorted(packs)]

    def list_clips(self, **filters):
        return self.db.list_clips(**filters)

    def create_clip(self, clip):
        return self.db.create_clip(clip)

    def get_clip(self, clip_id):
        return self.db.get_clip(clip_id)

    def update_clip(self, clip_id, changes):
        return self.db.update_clip(clip_id, changes)

    def delete_clip(self, clip_id, *, cascade=False):
        if not cascade:
            return self.db.delete_clip(clip_id)
        clip = self.db.get_clip(clip_id)
        if clip is None:
            return False
        rights = clip.get("source_rights")
        if isinstance(rights, dict) and rights.get("is_demo") is True:
            raise APIError(400, "内置演示素材不可删除")
        asset_ref = clip.get("asset_ref", "")
        unlink_asset = False
        with self.db.transaction():
            for task in self.db.list_tasks(clip_id=clip_id):
                for attempt in self.db.list_attempts(task_id=task["id"]):
                    self.db.delete_attempt(attempt["id"])
                self.db.delete_task(task["id"])
            deleted = self.db.delete_clip(clip_id)
            if deleted and asset_ref.startswith("imports/"):
                still_used = any(item.get("asset_ref") == asset_ref for item in self.db.list_clips())
                unlink_asset = not still_used
        if unlink_asset:
            self.resolve_media_path(asset_ref).unlink(missing_ok=True)
        return deleted

    def list_points(self, **filters):
        return self.db.list_points(**filters)

    def create_point(self, point):
        return self.db.create_point(point)

    def get_point(self, point_id):
        return self.db.get_point(point_id)

    def update_point(self, point_id, changes):
        return self.db.update_point(point_id, changes)

    def delete_point(self, point_id):
        return self.db.delete_point(point_id)

    def list_tasks(self, **filters):
        return self.db.list_tasks(**filters)

    def create_task(self, task):
        return self.db.create_task(task)

    def get_task(self, task_id):
        return self.db.get_task(task_id)

    def update_task(self, task_id, changes):
        return self.db.update_task(task_id, changes)

    def delete_task(self, task_id):
        return self.db.delete_task(task_id)

    def list_attempts(self, **filters):
        return self.db.list_attempts(**filters)

    def submit_attempt(self, attempt):
        mode = attempt.get("mode", "first_practice")
        if mode not in ATTEMPT_MODES:
            raise APIError(400, "无效的 attempt mode")
        task = self.db.get_task(attempt.get("task_id"))
        if task is None:
            raise APIError(404, "找不到练习任务")
        if attempt.get("task_version", task["version"]) != task["version"]:
            raise APIError(409, "练习任务已更新，请重新加载")
        playback = attempt.get("playback", {})
        if not isinstance(playback, dict):
            raise APIError(400, "playback 须为对象")
        response = attempt.get("response")
        holdout = task["is_holdout_speaker"]
        scores = score_attempt(task, response, playback, mode, holdout)
        record = {
            "task_id": task["id"], "task_version": task["version"],
            "is_holdout_speaker": holdout, "mode": mode, "response": response,
            "playback": playback, "markers": attempt.get("markers", []),
            "session_id": attempt.get("session_id", ""), **scores,
        }
        if "id" in attempt:
            record["id"] = attempt["id"]
        return self.db.create_attempt(record)

    def session_plan(self, pack_id):
        clips = self.db.list_clips(pack_id=pack_id)
        clip_ids = {clip["id"] for clip in clips}
        tasks = [task for task in self.db.list_tasks() if task["clip_id"] in clip_ids]
        point_ids = {point_id for task in tasks for point_id in task["point_ids"]}
        points = [point for point in self.db.list_points() if point["id"] in point_ids]
        primary = [task for task in tasks if not task["is_holdout_speaker"]]
        warmup = [task for task in tasks if task["stage_role"] == "warmup"]
        holdout = [task for task in tasks if task["is_holdout_speaker"] and task["stage_role"] != "warmup"]
        stages = {}
        for key, title, minutes, mode, selected in (
            ("stage_1_warmup", "换人复测", 3, "first_practice", warmup),
            ("stage_2_blind", "完整材料盲听", 5, "first_practice", primary),
            ("stage_3_recovery", "聚焦修复", 7, "same_clip_recovery", primary),
            ("stage_4_holdout", "换人验收", 5, "next_day_transfer", holdout),
        ):
            stages[key] = {
                "title": title, "duration_minutes": minutes, "mode": mode,
                "task_ids": [task["id"] for task in selected],
                "clip_ids": list(dict.fromkeys(task["clip_id"] for task in selected)),
            }
        return {"pack_id": pack_id, "clips": clips, "tasks": tasks, "points": points, "stages": stages}

    def tools_probe(self):
        return probe_local_media_tools()

    def import_parse_subtitles(self, payload):
        turns = parse_subtitles(payload.get("text", ""), payload.get("filename", ""))
        return {"turns": apply_offset_and_edits(turns, payload.get("global_offset_ms", 0), payload.get("edits"))}

    def draft_transcript(self, payload):
        if "clip_id" in payload:
            clip_id = payload["clip_id"]
            if not isinstance(clip_id, str) or not clip_id:
                raise APIError(400, "clip_id 须为非空字符串")
            clip = self.db.get_clip(clip_id)
            if clip is None:
                raise APIError(404, "找不到片段")
            if not clip["asset_ref"]:
                raise APIError(400, "该片段没有关联媒体")
            path = self.resolve_media_path(clip["asset_ref"])
            if path.suffix.lower() not in MEDIA_EXTENSIONS:
                raise APIError(400, "不支持的媒体文件格式")
            return generate_draft_transcript(path)

        media = payload.get("media", {})
        if not isinstance(media, dict):
            raise APIError(400, "media 须为对象")
        filename = media.get("filename", payload.get("filename", payload.get("media_filename")))
        encoded = media.get("base64", payload.get("base64", payload.get("media_base64")))
        content = _decode_media(encoded)
        extension = _media_extension(filename, content)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".draft-", dir=self.media_dir) as temporary:
            path = Path(temporary) / f"audio{extension}"
            path.write_bytes(content)
            return generate_draft_transcript(path)

    def import_commit(self, payload, *, media_filename=None, media_bytes=None):
        auto = payload.get("auto_create_task", False)
        if type(auto) is not bool:
            raise APIError(400, "auto_create_task 须为布尔值")
        config = payload.get("task", {})
        if not isinstance(config, dict):
            raise APIError(400, "task 须为对象")

        def save_clip(clip):
            with self.db.transaction():
                record = self.db.create_clip(clip)
                if auto or "task" in payload:
                    task = _import_exercise(self.db, record, config)
                    return {**record, "task": task, "points": [self.db.get_point(key) for key in task["point_ids"]]}
                return record

        clip = payload.get("clip")
        if clip is None:
            import_fields = {"media", "media_filename", "media_base64", "subtitles", "global_offset_ms", "edits",
                             "auto_create_task", "task"}
            clip = {key: value for key, value in payload.items() if key not in import_fields}
        if not isinstance(clip, dict):
            raise APIError(400, "clip 须为对象")
        clip = dict(clip)
        if "subtitles" in payload and "turns" not in clip and "turns_json" not in clip:
            subtitles = payload["subtitles"]
            if not isinstance(subtitles, dict):
                raise APIError(400, "subtitles 须为对象")
            clip["turns"] = self.import_parse_subtitles(subtitles)["turns"]
        if "turns" in clip:
            if not isinstance(clip["turns"], list):
                raise APIError(400, "turns 须为列表")
            if "global_offset_ms" in payload or "edits" in payload:
                clip["turns"] = apply_offset_and_edits(
                    clip["turns"], payload.get("global_offset_ms", 0), payload.get("edits")
                )
            clip.setdefault("end_ms", max((turn["end_ms"] for turn in clip["turns"]), default=0))

        if media_bytes is None:
            media = payload.get("media", {})
            if not isinstance(media, dict):
                raise APIError(400, "media 须为对象")
            media_filename = media.get("filename", payload.get("media_filename"))
            media_bytes = _decode_media(media.get("base64", payload.get("media_base64")))
        if media_bytes is None and media_filename is None:
            if clip.get("asset_ref"):
                self.resolve_media_path(clip["asset_ref"])
            return save_clip(clip)
        extension = _media_extension(media_filename, media_bytes)

        relative = f"imports/{uuid4().hex}{extension}"
        path = self.resolve_media_path(relative)
        if path.parent != self.media_dir / "imports":
            raise APIError(400, "媒体导入目录无效")
        path.parent.mkdir(parents=True, exist_ok=True)
        clip["asset_ref"] = relative
        created = False
        try:
            with path.open("xb") as target:
                created = True
                target.write(media_bytes)
            return save_clip(clip)
        except BaseException:
            if created:
                path.unlink(missing_ok=True)
            raise

    def resolve_media_path(self, subpath):
        return _resolve_path(self.media_dir, subpath)

    def resolve_static_path(self, subpath):
        return _resolve_path(self.static_dir, subpath)
