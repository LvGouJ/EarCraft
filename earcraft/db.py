import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from uuid import uuid4

from .config import ATTEMPT_MODES, SKILL_LINES, TEXT_STATUSES

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clips (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, pack_id TEXT NOT NULL,
    level TEXT NOT NULL, asset_ref TEXT NOT NULL, start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL, source_rights_json TEXT NOT NULL,
    turns_json TEXT NOT NULL, visual_aid_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS listening_points (
    id TEXT PRIMARY KEY, skill_line TEXT NOT NULL, target TEXT NOT NULL,
    description TEXT NOT NULL, examples_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, version INTEGER NOT NULL, clip_id TEXT NOT NULL REFERENCES clips(id),
    point_ids_json TEXT NOT NULL, stage_role TEXT NOT NULL, speaker_group TEXT NOT NULL,
    is_holdout_speaker INTEGER NOT NULL, prompt TEXT NOT NULL, response_type TEXT NOT NULL,
    items_json TEXT NOT NULL, rubric_json TEXT NOT NULL, playback_policy_json TEXT NOT NULL,
    hints_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_attempts (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), task_version INTEGER NOT NULL,
    mode TEXT NOT NULL, session_id TEXT NOT NULL, is_holdout_speaker INTEGER NOT NULL,
    response_json TEXT NOT NULL, item_scores_json TEXT NOT NULL, score REAL NOT NULL,
    passed INTEGER NOT NULL, playback_json TEXT NOT NULL, markers_json TEXT NOT NULL,
    outcome TEXT NOT NULL, strict_transfer_eligible INTEGER NOT NULL,
    strict_ineligible_reasons_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS clips_pack_idx ON clips(pack_id);
CREATE INDEX IF NOT EXISTS tasks_clip_idx ON tasks(clip_id);
CREATE INDEX IF NOT EXISTS attempts_task_idx ON review_attempts(task_id);
"""

_DEFAULTS = {
    "clips": dict(title="", pack_id="", level="", asset_ref="", start_ms=0, end_ms=0,
                  source_rights={}, turns=[], visual_aid=None),
    "listening_points": dict(skill_line="", target="", description="", examples=[]),
    "tasks": dict(version=1, clip_id=None, point_ids=[], stage_role="", speaker_group="",
                  is_holdout_speaker=False, prompt="", response_type="single_choice",
                  items=[], rubric={}, playback_policy={}, hints=[]),
    "review_attempts": dict(task_id=None, task_version=1, mode="first_practice", session_id="",
                            is_holdout_speaker=False, response=None, item_scores=[], score=0.0,
                            passed=False, playback={}, markers=[], outcome="",
                            strict_transfer_eligible=False, strict_ineligible_reasons=[]),
}
_JSON_FIELDS = {
    "clips": ("source_rights", "turns", "visual_aid"),
    "listening_points": ("examples",),
    "tasks": ("point_ids", "items", "rubric", "playback_policy", "hints"),
    "review_attempts": ("response", "item_scores", "playback", "markers", "strict_ineligible_reasons"),
}
_BOOL_FIELDS = ("is_holdout_speaker", "passed", "strict_transfer_eligible")


def _validate_window(start, end, label):
    if type(start) is not int or type(end) is not int or not 0 <= start <= end:
        raise ValueError(f"{label} 的时间窗须为有效的非负整数毫秒坐标")


def _validate(table, record):
    if not isinstance(record["id"], str) or not record["id"]:
        raise ValueError("id 须为非空字符串")
    if table == "clips":
        _validate_window(record["start_ms"], record["end_ms"], "片段")
        if not isinstance(record["turns"], list):
            raise ValueError("turns 须为列表")
        turn_ids = set()
        for turn in record["turns"]:
            fields = {"turn_id", "speaker_id", "speaker_name", "start_ms", "end_ms", "text", "text_status"}
            if not isinstance(turn, dict) or not fields <= turn.keys():
                raise ValueError("发言缺少必要字段")
            _validate_window(turn["start_ms"], turn["end_ms"], "发言")
            if not isinstance(turn["turn_id"], str) or not turn["turn_id"] or turn["turn_id"] in turn_ids:
                raise ValueError("turn_id 须为唯一的非空字符串")
            turn_ids.add(turn["turn_id"])
            if turn["text_status"] not in TEXT_STATUSES:
                raise ValueError("无效的 text_status")
    if table == "listening_points":
        if record["skill_line"] not in SKILL_LINES:
            raise ValueError("无效的 skill_line")
        if not isinstance(record["examples"], list):
            raise ValueError("examples 须为列表")
        for example in record["examples"]:
            fields = {"clip_id", "label", "note", "evidence_spans"}
            if not isinstance(example, dict) or not fields <= example.keys() or not isinstance(example["evidence_spans"], list):
                raise ValueError("示例须包含 clip_id、label、note 和 evidence_spans 列表")
    if table == "tasks":
        if not isinstance(record["point_ids"], list) or any(not isinstance(value, str) for value in record["point_ids"]):
            raise ValueError("point_ids 须为字符串列表")
        if not isinstance(record["items"], list) or not isinstance(record["rubric"], dict):
            raise ValueError("items 须为列表，rubric 须为对象")
    if table == "review_attempts":
        if record["mode"] not in ATTEMPT_MODES:
            raise ValueError("无效的 attempt mode")
        if type(record["score"]) not in (int, float) or not 0 <= record["score"] <= 1:
            raise ValueError("score 须在 0 到 1 之间")
        if not isinstance(record["playback"], dict):
            raise ValueError("playback 须为对象")
    for field in _BOOL_FIELDS:
        if field in record and type(record[field]) is not bool:
            raise ValueError(f"{field} 须为布尔值")


class EarCraftDB:
    def __init__(self, db_path: Path | str):
        self.db_path = db_path
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(_SCHEMA)

    def close(self):
        with self._lock:
            self._conn.close()

    @contextmanager
    def transaction(self):
        with self._lock:
            if self._conn.in_transaction:
                yield
            else:
                with self._conn:
                    self._conn.execute("BEGIN IMMEDIATE")
                    yield

    @staticmethod
    def _decode(table, row):
        if row is None:
            return None
        record = dict(row)
        for field in _JSON_FIELDS[table]:
            record[field] = json.loads(record.pop(f"{field}_json"))
        for field in _BOOL_FIELDS:
            if field in record:
                record[field] = bool(record[field])
        return record

    def _save(self, table, values, *, operation="upsert", record_id=None):
        values = dict(values)
        for field in _JSON_FIELDS[table]:
            column = f"{field}_json"
            if column in values:
                raw = values.pop(column)
                values.setdefault(field, json.loads(raw) if isinstance(raw, str) else raw)
        unknown = values.keys() - (_DEFAULTS[table].keys() | {"id", "created_at"})
        if unknown:
            raise ValueError(f"未知字段：{', '.join(sorted(unknown))}")
        if record_id is not None and values.get("id", record_id) != record_id:
            raise ValueError("id 不可修改")
        if record_id is None:
            record_id = values.get("id", uuid4().hex)
        with self.transaction():
            existing = self._get(table, record_id)
            if operation == "update" and existing is None:
                return None
            record = {
                **_DEFAULTS[table],
                "created_at": datetime.now(timezone.utc).isoformat(),
                **(existing or {}),
                **values,
                "id": record_id,
            }
            _validate(table, record)
            stored = record.copy()
            for field in _JSON_FIELDS[table]:
                stored[f"{field}_json"] = json.dumps(stored.pop(field), ensure_ascii=False, allow_nan=False)
            columns = ", ".join(stored)
            binds = ", ".join("?" for _ in stored)
            sql = f"INSERT INTO {table} ({columns}) VALUES ({binds})"
            if operation != "create":
                updates = ", ".join(f"{field} = excluded.{field}" for field in stored if field != "id")
                sql += f" ON CONFLICT(id) DO UPDATE SET {updates}"
            self._conn.execute(sql, tuple(stored.values()))
            return self._get(table, record_id)

    def _get(self, table, record_id):
        with self._lock:
            row = self._conn.execute(f"SELECT * FROM {table} WHERE id = ?", (record_id,)).fetchone()
            return self._decode(table, row)

    def _list(self, table, filters):
        if filters.keys() - _DEFAULTS[table].keys() or filters.keys() & set(_JSON_FIELDS[table]):
            raise ValueError("无效筛选字段")
        where = " AND ".join(f"{field} = ?" for field in filters) or "1"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM {table} WHERE {where} ORDER BY created_at, id", tuple(filters.values())
            ).fetchall()
            return [self._decode(table, row) for row in rows]

    def _delete(self, table, record_id):
        with self.transaction():
            return bool(self._conn.execute(f"DELETE FROM {table} WHERE id = ?", (record_id,)).rowcount)

    def count(self, table=None):
        if table is None:
            with self._lock:
                return {name: self.count(name) for name in _DEFAULTS}
        if table not in _DEFAULTS:
            raise ValueError("未知数据表")
        with self._lock:
            return self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def reset(self):
        with self.transaction():
            for table in reversed(_DEFAULTS):
                self._conn.execute(f"DELETE FROM {table}")

    def upsert_clip(self, clip):
        return self._save("clips", clip)

    def create_clip(self, clip):
        return self._save("clips", clip, operation="create")

    def get_clip(self, clip_id):
        return self._get("clips", clip_id)

    def list_clips(self, **filters):
        return self._list("clips", filters)

    def update_clip(self, clip_id, changes):
        return self._save("clips", changes, operation="update", record_id=clip_id)

    def delete_clip(self, clip_id):
        return self._delete("clips", clip_id)

    def upsert_point(self, point):
        return self._save("listening_points", point)

    def create_point(self, point):
        return self._save("listening_points", point, operation="create")

    def get_point(self, point_id):
        return self._get("listening_points", point_id)

    def list_points(self, **filters):
        return self._list("listening_points", filters)

    def update_point(self, point_id, changes):
        return self._save("listening_points", changes, operation="update", record_id=point_id)

    def delete_point(self, point_id):
        return self._delete("listening_points", point_id)

    def upsert_task(self, task):
        return self._save("tasks", task)

    def create_task(self, task):
        return self._save("tasks", task, operation="create")

    def get_task(self, task_id):
        return self._get("tasks", task_id)

    def list_tasks(self, **filters):
        return self._list("tasks", filters)

    def update_task(self, task_id, changes):
        return self._save("tasks", changes, operation="update", record_id=task_id)

    def delete_task(self, task_id):
        return self._delete("tasks", task_id)

    def upsert_attempt(self, attempt):
        return self._save("review_attempts", attempt)

    def create_attempt(self, attempt):
        return self._save("review_attempts", attempt, operation="create")

    def get_attempt(self, attempt_id):
        return self._get("review_attempts", attempt_id)

    def list_attempts(self, **filters):
        return self._list("review_attempts", filters)

    def update_attempt(self, attempt_id, changes):
        return self._save("review_attempts", changes, operation="update", record_id=attempt_id)

    def delete_attempt(self, attempt_id):
        return self._delete("review_attempts", attempt_id)
