import json
import math
import unicodedata
from collections import Counter

from .config import SKILL_LINES


def _is_number(value):
    return type(value) in (int, float)


def evaluate_strict_transfer(mode, is_holdout_speaker, playback):
    reasons = []
    if mode != "next_day_transfer" and not (mode == "first_practice" and is_holdout_speaker is True):
        reasons.append("ineligible_mode")
    speeds = playback.get("speeds_used")
    if (
        not isinstance(speeds, (list, tuple))
        or not speeds
        or not all(_is_number(speed) and abs(speed - 1.0) < 1e-6 for speed in speeds)
        or not _is_number(playback.get("speed", 1.0))
        or playback.get("speed", 1.0) != 1.0
    ):
        reasons.append("non_original_speed")
    if playback.get("captions_exposed") is not False:
        reasons.append("captions_exposed")
    hint_count = playback.get("hints_exposed_count")
    if type(hint_count) is not int or hint_count != 0 or playback.get("hints_exposed") is not False:
        reasons.append("hints_exposed")
    play_count = playback.get("play_count")
    if playback.get("completed_full_first_play") is not True or type(play_count) is not int or play_count < 1:
        reasons.append("incomplete_first_play")
    return not reasons, reasons


_RESPONSE_TYPES = {
    "action_choice", "single_choice", "minimal_pair_dictation", "transcript_gap", "structured_multi_item",
}
_ANSWER_FIELDS = (
    "accepted_answers", "answers", "answer", "correct_answer", "correct_option_id", "expected",
)


def _normalized(value, text_answer):
    if text_answer and isinstance(value, str):
        value = unicodedata.normalize("NFKC", value).casefold()
        return " ".join(value.split()).strip(".,!?;:，。！？；：")
    return value


def _item_answer(response, item_id, index, item_count):
    if isinstance(response, dict):
        if item_id in response:
            return response[item_id]
        if "answers" in response:
            answers = response["answers"]
            if isinstance(answers, list):
                return answers[index] if index < len(answers) else None
            return _item_answer(answers, item_id, index, item_count)
        if item_count == 1:
            for key in ("answer", "value", "choice", "choice_id", "selected_option_id", "text"):
                if key in response:
                    return response[key]
            return response
        return None
    if isinstance(response, list) and item_count > 1:
        return response[index] if index < len(response) else None
    return response if item_count == 1 else None


def _expected_display(item, accepted):
    if isinstance(item.get("expected_display"), str):
        return item["expected_display"]
    options = item.get("options", [])
    if isinstance(options, dict):
        options = [{"id": key, "label": label} for key, label in options.items()]
    if not isinstance(options, list):
        options = []
    labels = [
        next((option.get("label", option.get("text", answer)) for option in options
              if isinstance(option, dict) and option.get("id", option.get("value")) == answer), answer)
        for answer in accepted
    ]
    return " / ".join(label if isinstance(label, str) else json.dumps(label, ensure_ascii=False)
                      for label in labels)


def score_attempt(task, response, playback, mode, is_holdout_speaker=False):
    response_type = task.get("response_type", "single_choice")
    if response_type not in _RESPONSE_TYPES:
        raise ValueError("不支持的 response_type")
    rubric = task.get("rubric") or {}
    items = task.get("items") or []
    if not isinstance(rubric, dict) or not isinstance(items, list):
        raise ValueError("rubric 须为对象，items 须为列表")
    if not items and any(key in task or key in rubric for key in _ANSWER_FIELDS):
        items = [{**rubric, **task}]
    threshold = rubric.get("pass_threshold", 1.0)
    if not _is_number(threshold) or not 0 <= threshold <= 1:
        raise ValueError("pass_threshold 须在 0 到 1 之间")
    item_scores = []
    weights = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError("每道题须为对象")
        item_id = str(item.get("id", item.get("item_id", index + 1)))
        actual = _item_answer(response, item_id, index, len(items))
        item_type = item.get("response_type", item.get("type", response_type))
        text_answer = item_type in {"minimal_pair_dictation", "transcript_gap"}
        accepted = []
        for key in _ANSWER_FIELDS:
            if key in item:
                value = item[key]
                accepted = value if key in ("accepted_answers", "answers") and isinstance(value, list) else [value]
                break
        correct = actual is not None and any(
            _normalized(actual, text_answer) == _normalized(expected, text_answer)
            for expected in accepted
        )
        weight = item.get("weight", 1)
        if not _is_number(weight) or not math.isfinite(weight) or weight <= 0:
            raise ValueError("题目权重须为正数")
        weights.append(weight)
        item_scores.append({
            "item_id": item_id, "score": float(correct), "passed": correct,
            "expected_display": _expected_display(item, accepted),
            "explanation": item.get("explanation", ""),
            "evidence_spans": item.get("evidence_spans", []),
        })
    scale = max(weights, default=1)
    normalized_weights = [weight / scale for weight in weights]
    score = (
        sum(entry["score"] * weight for entry, weight in zip(item_scores, normalized_weights))
        / sum(normalized_weights) if items else 0.0
    )
    passed = bool(items) and score >= threshold
    eligible, reasons = evaluate_strict_transfer(mode, is_holdout_speaker, playback)
    return {
        "score": score, "passed": passed, "item_scores": item_scores,
        "outcome": "passed" if passed else "failed",
        "strict_transfer_eligible": eligible, "strict_ineligible_reasons": reasons,
    }


def _rate(numerator, denominator):
    return {
        "numerator": numerator, "denominator": denominator,
        "rate": numerator / denominator if denominator else None,
        "display": f"{numerator}/{denominator}",
    }


def compute_dashboard_stats(db):
    clips = db.list_clips()
    clip_packs = {clip["id"]: clip["pack_id"] for clip in clips}
    points = {point["id"]: point["skill_line"] for point in db.list_points()}
    tasks = db.list_tasks()
    task_by_id = {task["id"]: task for task in tasks}
    task_skills = {
        task["id"]: {points[point_id] for point_id in task["point_ids"] if point_id in points}
        for task in tasks
    }
    buckets = ("strict_transfer", "same_clip_recovery", "first_practice")
    totals = {skill: {bucket: [0, 0] for bucket in buckets} for skill in SKILL_LINES}
    overall = {bucket: [0, 0] for bucket in buckets}
    exclusions = Counter()
    skill_exclusions = {skill: Counter() for skill in SKILL_LINES}
    attempts = db.list_attempts()
    evaluated_attempts = []
    for attempt in attempts:
        skills = task_skills.get(attempt["task_id"], set())
        mode = attempt["mode"]
        eligible, reasons = evaluate_strict_transfer(
            mode, attempt["is_holdout_speaker"], attempt["playback"]
        )
        evaluated_attempts.append((attempt, eligible))
        if not eligible:
            exclusions.update(reasons)
            for skill in skills:
                skill_exclusions[skill].update(reasons)
        if eligible:
            bucket = "strict_transfer"
        elif mode in ("same_clip_recovery", "first_practice"):
            bucket = mode
        else:
            continue
        overall[bucket][0] += int(attempt["passed"])
        overall[bucket][1] += 1
        for skill in skills:
            totals[skill][bucket][0] += int(attempt["passed"])
            totals[skill][bucket][1] += 1

    pack_tasks = {}
    for task in tasks:
        pack_id = clip_packs.get(task["clip_id"])
        if pack_id:
            pack_tasks.setdefault(pack_id, []).append(task)
    pack_attempts = {}
    for attempt, eligible in evaluated_attempts:
        task = task_by_id.get(attempt["task_id"])
        if not task:
            continue
        pack_id = clip_packs.get(task["clip_id"])
        if pack_id:
            pack_attempts.setdefault(pack_id, []).append((attempt, eligible))

    pending_transfers = []
    for pack_id in sorted(pack_tasks):
        candidates = [
            task for task in pack_tasks[pack_id]
            if task["is_holdout_speaker"] and task["stage_role"] != "warmup"
        ]
        if not candidates:
            candidates = [task for task in pack_tasks[pack_id] if task["is_holdout_speaker"]]
        if not candidates:
            continue
        holdout_task = candidates[0]
        holdout_ids = {task["id"] for task in candidates}
        entries = pack_attempts.get(pack_id, [])
        if any(eligible and attempt["passed"] and attempt["task_id"] in holdout_ids
               for attempt, eligible in entries):
            continue
        has_recovery = any(attempt["mode"] == "same_clip_recovery" for attempt, _ in entries)
        needs_transfer = has_recovery or any(
            (attempt["mode"] == "first_practice" and not attempt["passed"])
            or (attempt["task_id"] in holdout_ids and not (eligible and attempt["passed"]))
            for attempt, eligible in entries
        )
        if needs_transfer:
            pending_transfers.append({
                "pack_id": pack_id,
                "holdout_task_id": holdout_task["id"],
                "holdout_clip_id": holdout_task["clip_id"],
                "skill_lines": sorted(task_skills.get(holdout_task["id"], set())),
                "reason": "已完成原句听回，待通过换人严格盲测验收" if has_recovery else "待完成换人严格盲测验收",
                "has_recovery": has_recovery,
            })

    skill_stats = {
        skill: {
            **{bucket: _rate(*counts) for bucket, counts in totals[skill].items()},
            "strict_exclusion_reasons": dict(skill_exclusions[skill]),
        }
        for skill in SKILL_LINES
    }
    tested = [
        (skill, skill_stats[skill]["strict_transfer"])
        for skill in SKILL_LINES
        if skill_stats[skill]["strict_transfer"]["denominator"] > 0
    ]
    if tested:
        weak_skill, weak_rate = min(
            tested, key=lambda pair: (pair[1]["rate"], -pair[1]["denominator"])
        )
        weakest_skill_line = {
            "skill_line": weak_skill,
            "rate": weak_rate["rate"],
            "display": weak_rate["display"],
            "reason": f"当前严格迁移率为 {weak_rate['display']}",
        }
    else:
        weakest_skill_line = {
            "skill_line": SKILL_LINES[0],
            "rate": None,
            "display": "0/0",
            "reason": "尚未完成严格迁移盲测",
        }

    return {
        "skill_lines": skill_stats,
        "strict_exclusion_reasons": dict(exclusions),
        "summary": {
            **{f"overall_{bucket}": _rate(*counts) for bucket, counts in overall.items()},
            "total_attempts": len(attempts),
        },
        "pending_transfers": pending_transfers,
        "weakest_skill_line": weakest_skill_line,
    }
