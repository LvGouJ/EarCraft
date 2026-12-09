import unittest

from earcraft.api import EarCraftService
from earcraft.config import SKILL_LINES
from earcraft.db import EarCraftDB
from earcraft.metrics import compute_dashboard_stats, evaluate_strict_transfer, score_attempt

PLAYBACK = {
    "speeds_used": [1.0], "speed": 1.0, "captions_exposed": False,
    "hints_exposed_count": 0, "hints_exposed": False,
    "completed_full_first_play": True, "play_count": 1,
}


class StrictMetricsTests(unittest.TestCase):
    def test_mode_and_holdout_gate(self):
        for mode, holdout, expected in [
            ("next_day_transfer", False, True), ("next_day_transfer", True, True),
            ("first_practice", False, False), ("first_practice", True, True),
            ("same_clip_recovery", False, False), ("same_clip_recovery", True, False),
            ("unknown", True, False),
        ]:
            with self.subTest(mode=mode, holdout=holdout):
                self.assertEqual(evaluate_strict_transfer(mode, holdout, PLAYBACK),
                                 (expected, [] if expected else ["ineligible_mode"]))

    def test_playback_gates_independently_and_together(self):
        cases = [
            ({"speeds_used": []}, "non_original_speed"),
            ({"speeds_used": [1.0, 0.9]}, "non_original_speed"),
            ({"speeds_used": [1.000002]}, "non_original_speed"),
            ({"speed": 0.9999999}, "non_original_speed"),
            ({"captions_exposed": True}, "captions_exposed"),
            ({"captions_exposed": None}, "captions_exposed"),
            ({"hints_exposed_count": 1}, "hints_exposed"),
            ({"hints_exposed": True}, "hints_exposed"),
            ({"completed_full_first_play": False}, "incomplete_first_play"),
            ({"play_count": 0}, "incomplete_first_play"),
        ]
        for changes, reason in cases:
            with self.subTest(changes=changes):
                self.assertEqual(evaluate_strict_transfer("next_day_transfer", False, PLAYBACK | changes),
                                 (False, [reason]))
        eligible = PLAYBACK | {"speeds_used": [1.0, 1.0000001], "play_count": 2}
        del eligible["speed"]
        self.assertEqual(evaluate_strict_transfer("next_day_transfer", False, eligible), (True, []))
        self.assertEqual(evaluate_strict_transfer("same_clip_recovery", True, {}), (False, [
            "ineligible_mode", "non_original_speed", "captions_exposed",
            "hints_exposed", "incomplete_first_play",
        ]))

    def test_scoring_all_response_types(self):
        spans = [{"start_ms": 101, "end_ms": 251}]
        for response_type, answer, response in [
            ("action_choice", "repair", {"choice_id": "repair"}),
            ("single_choice", "b", "b"),
            ("minimal_pair_dictation", "ship", "  SHIP. "),
            ("transcript_gap", "can I", "CAN   I"),
            ("structured_multi_item", "A", {"a": "A"}),
        ]:
            with self.subTest(response_type=response_type):
                result = score_attempt({
                    "response_type": response_type,
                    "items": [{"id": "a", "answer": answer, "evidence_spans": spans}],
                }, response, PLAYBACK, "next_day_transfer")
                self.assertEqual(result["score"], 1)
                self.assertTrue(result["passed"])
                self.assertTrue(result["strict_transfer_eligible"])
                self.assertEqual(result["item_scores"][0]["evidence_spans"], spans)

        task = {"response_type": "structured_multi_item", "rubric": {"pass_threshold": 0.75}, "items": [
            {"id": "a", "type": "transcript_gap", "accepted_answers": ["Yes"], "weight": 3},
            {"id": "b", "answer": "b"},
        ]}
        result = score_attempt(task, {"answers": {"a": "YES"}}, PLAYBACK, "same_clip_recovery")
        self.assertEqual(result["score"], 0.75)
        self.assertTrue(result["passed"])
        self.assertEqual(result["outcome"], "passed")
        self.assertFalse(result["strict_transfer_eligible"])
        self.assertEqual(result["item_scores"][1]["score"], 0)
        self.assertFalse(score_attempt(task, {}, PLAYBACK, "first_practice")["passed"])

    def test_dashboard_buckets_are_disjoint_and_deduplicate_skills(self):
        db = EarCraftDB(":memory:")
        self.addCleanup(db.close)
        db.create_clip({"id": "c"})
        db.create_point({"id": "p1", "skill_line": SKILL_LINES[0]})
        db.create_point({"id": "p2", "skill_line": SKILL_LINES[0]})
        db.create_point({"id": "p3", "skill_line": SKILL_LINES[1]})
        db.create_task({"id": "t", "clip_id": "c", "point_ids": ["p1", "p2", "p3"]})
        for mode, holdout, passed, playback in [
            ("next_day_transfer", False, True, PLAYBACK),
            ("next_day_transfer", False, False, PLAYBACK),
            ("first_practice", True, True, PLAYBACK),
            ("first_practice", False, False, PLAYBACK),
            ("same_clip_recovery", True, True, PLAYBACK),
            ("next_day_transfer", False, True, PLAYBACK | {"captions_exposed": True}),
        ]:
            db.create_attempt({"task_id": "t", "mode": mode, "is_holdout_speaker": holdout,
                               "playback": playback, "passed": passed})
        dashboard = compute_dashboard_stats(db)
        self.assertEqual(tuple(dashboard["skill_lines"]), SKILL_LINES)
        for skill in SKILL_LINES[:2]:
            stats = dashboard["skill_lines"][skill]
            self.assertEqual(stats["strict_transfer"], {
                "numerator": 2, "denominator": 3, "rate": 2 / 3, "display": "2/3",
            })
            self.assertEqual(stats["same_clip_recovery"]["display"], "1/1")
            self.assertEqual(stats["first_practice"]["display"], "0/1")
        self.assertEqual(dashboard["strict_exclusion_reasons"], {"ineligible_mode": 2, "captions_exposed": 1})
        self.assertIsNone(dashboard["skill_lines"][SKILL_LINES[-1]]["strict_transfer"]["rate"])
        self.assertEqual(dashboard["summary"]["total_attempts"], 6)
        for bucket, display in [("strict_transfer", "2/3"), ("same_clip_recovery", "1/1"),
                                ("first_practice", "0/1")]:
            self.assertEqual(dashboard["summary"][f"overall_{bucket}"]["display"], display)

    def test_submission_uses_holdout_from_task(self):
        service = EarCraftService(":memory:", ".", ".")
        self.addCleanup(service.db.close)
        service.create_clip({"id": "c"})
        service.create_task({"id": "t", "clip_id": "c", "items": [{"answer": "a"}]})
        attempt = service.submit_attempt({
            "task_id": "t", "playback": PLAYBACK, "response": "a", "is_holdout_speaker": True,
        })
        self.assertTrue(attempt["passed"])
        self.assertFalse(attempt["strict_transfer_eligible"])
        self.assertFalse(attempt["is_holdout_speaker"])
        self.assertEqual(service.list_attempts(task_id="t"), [attempt])

    def test_pending_transfers_and_weakest_skill_line(self):
        db = EarCraftDB(":memory:")
        self.addCleanup(db.close)
        db.create_clip({"id": "c_main", "pack_id": "pack_a"})
        db.create_clip({"id": "c_hold", "pack_id": "pack_a"})
        db.create_point({"id": "p_flow", "skill_line": SKILL_LINES[0]})
        db.create_point({"id": "p_prag", "skill_line": SKILL_LINES[3]})
        db.create_task({"id": "t_main", "clip_id": "c_main", "point_ids": ["p_flow"], "stage_role": "blind"})
        db.create_task({
            "id": "t_hold", "clip_id": "c_hold", "point_ids": ["p_prag"],
            "stage_role": "holdout", "is_holdout_speaker": True,
        })

        # Initially nothing practiced -> no pending transfer, weakest falls back cleanly
        initial = compute_dashboard_stats(db)
        self.assertEqual(initial["pending_transfers"], [])
        self.assertIsNone(initial["weakest_skill_line"]["rate"])

        # Same-clip recovery on main material triggers pending transfer for pack_a
        db.create_attempt({
            "task_id": "t_main", "mode": "same_clip_recovery", "is_holdout_speaker": False,
            "playback": PLAYBACK, "passed": True,
        })
        mid = compute_dashboard_stats(db)
        self.assertEqual(len(mid["pending_transfers"]), 1)
        self.assertEqual(mid["pending_transfers"][0]["pack_id"], "pack_a")
        self.assertEqual(mid["pending_transfers"][0]["holdout_task_id"], "t_hold")
        self.assertTrue(mid["pending_transfers"][0]["has_recovery"])

        # Non-strict holdout attempt (captions exposed) does NOT clear pending transfer
        db.create_attempt({
            "task_id": "t_hold", "mode": "next_day_transfer", "is_holdout_speaker": True,
            "playback": PLAYBACK | {"captions_exposed": True}, "passed": True,
        })
        still_pending = compute_dashboard_stats(db)
        self.assertEqual(len(still_pending["pending_transfers"]), 1)

        # Strict passing holdout attempt clears pending transfer and updates weakest skill line
        db.create_attempt({
            "task_id": "t_hold", "mode": "next_day_transfer", "is_holdout_speaker": True,
            "playback": PLAYBACK, "passed": True,
        })
        cleared = compute_dashboard_stats(db)
        self.assertEqual(cleared["pending_transfers"], [])
        self.assertEqual(cleared["weakest_skill_line"]["skill_line"], SKILL_LINES[3])
        self.assertEqual(cleared["weakest_skill_line"]["display"], "1/1")
