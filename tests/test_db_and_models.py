import sqlite3
import tempfile
import unittest
from pathlib import Path

from earcraft.config import SKILL_LINES
from earcraft.db import EarCraftDB


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent))
        self.path = Path(folder) / "earcraft.sqlite3"
        self.db = EarCraftDB(self.path)
        self.addCleanup(self.db.close)

    def test_crud_and_relationships(self):
        turns = [
            {"turn_id": "t1", "speaker_id": "alice", "speaker_name": "Alice",
             "start_ms": 101, "end_ms": 600, "text": "Hi", "text_status": "verified"},
            {"turn_id": "t2", "speaker_id": "bob", "speaker_name": "Bob",
             "start_ms": 355, "end_ms": 849, "text": "Hello", "text_status": "draft"},
        ]
        spans = [{"start_ms": 355, "end_ms": 480}]
        cases = [
            ("clip", "clips", {"id": "c", "title": "录音", "turns": turns, "end_ms": 900},
             {"pack_id": "p"}),
            ("point", "points", {"id": "p", "skill_line": SKILL_LINES[0], "examples": [
                {"clip_id": "c", "label": "例句", "note": "重叠处", "evidence_spans": spans}
            ]}, {"description": "复核"}),
            ("task", "tasks", {"id": "t", "clip_id": "c", "point_ids": ["p"]},
             {"version": 2, "is_holdout_speaker": True}),
            ("attempt", "attempts", {"id": "a", "task_id": "t", "task_version": 2},
             {"score": 1, "passed": True, "item_scores": [{"evidence_spans": spans}]}),
        ]
        for singular, plural, values, changes in cases:
            with self.subTest(table=plural):
                get = getattr(self.db, f"get_{singular}")
                create = getattr(self.db, f"create_{singular}")
                update = getattr(self.db, f"update_{singular}")
                upsert = getattr(self.db, f"upsert_{singular}")
                record_id = values["id"]
                self.assertIsNone(get(record_id))
                created = create(values)
                self.assertEqual(get(record_id), created)
                self.assertEqual(getattr(self.db, f"list_{plural}")(), [created])
                with self.assertRaises(sqlite3.IntegrityError):
                    create(values)
                updated = update(record_id, changes)
                self.assertEqual(updated["created_at"], created["created_at"])
                for key, value in changes.items():
                    self.assertEqual(updated[key], value)
                self.assertEqual(upsert({"id": record_id}), updated)
                self.assertIsNone(update("missing", changes))

        self.assertEqual(self.db.get_clip("c")["turns"], turns)
        self.assertTrue(self.db.get_task("t")["is_holdout_speaker"])
        self.assertTrue(self.db.get_attempt("a")["passed"])
        self.assertEqual(self.db.count(), dict(clips=1, listening_points=1, tasks=1, review_attempts=1))
        self.assertEqual(self.db.list_clips(pack_id="p")[0]["id"], "c")
        self.assertEqual(self.db.list_attempts(task_id="t")[0]["id"], "a")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.delete_clip("c")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.delete_task("t")
        for singular, _, values, _ in reversed(cases):
            delete = getattr(self.db, f"delete_{singular}")
            self.assertTrue(delete(values["id"]))
            self.assertFalse(delete(values["id"]))
        self.assertTrue(all(count == 0 for count in self.db.count().values()))

    def test_reset_wal_json_and_validation(self):
        with self.assertRaises(ValueError):
            self.db.create_point({"skill_line": "未知技能"})
        with self.assertRaises(ValueError):
            self.db.create_point({"skill_line": SKILL_LINES[0], "examples": [{}]})
        with self.assertRaises(ValueError):
            self.db.create_clip({"start_ms": 900, "end_ms": 899})
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.create_task({"clip_id": "missing"})
        self.db.upsert_clip({"id": "c", "source_rights_json": '{"license": "CC0"}'})
        self.db.create_task({"id": "t", "clip_id": "c"})
        self.db.create_attempt({"id": "a", "task_id": "t"})
        self.assertEqual(self.db.get_clip("c")["source_rights"], {"license": "CC0"})
        conn = sqlite3.connect(self.path)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.db.reset()
        self.assertEqual(self.db.count("review_attempts"), 0)
        self.assertTrue(all(count == 0 for count in self.db.count().values()))
