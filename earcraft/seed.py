"""Built-in practice packs and their sample-aligned audio cache."""

import hashlib
import json
from pathlib import Path
from uuid import uuid4

from .audio_synth import SAMPLE_RATE, mix_timeline, stretch_duration, synthesize_segments
from .config import MEDIA_DIR, SKILL_LINES
from .metrics import score_attempt

PACK_METADATA = {
    "real_librispeech_core": {
        "title": "真人多声线 · 核心语流包", "level": "core",
        "description": "CC-BY-4.0 真人朗读句，主练连读弱读，并用 test.other 异声线与声场验收。",
    },
    "real_ami_meeting": {
        "title": "真人多人会议 · AMI 真实讨论包", "level": "advanced",
        "description": "CC-BY-4.0 真实多人英文会议录音（含重叠抢话）与远场单麦跨声场验收。",
    },
    "real_tatoeba": {
        "title": "真人短句 · Tatoeba CC-BY 包", "level": "core",
        "description": "经逐条 CC-BY / CC0 授权核验的 Tatoeba 真人短句材料。",
    },
    "l0_actions": {
        "title": "L0 入门包：高频动作指令", "level": "L0",
        "description": "看动作选指令，换一位说话人复测四组常见动作。",
    },
    "core_connected": {
        "title": "核心连读弱读包", "level": "core",
        "description": "辨听 could / couldn't、gonna / going to 和 did you，练习从近讲迁移到咖啡馆声场。",
    },
    "adv_meeting": {
        "title": "高阶多人讨论包", "level": "advanced",
        "description": "跟住三人会议中的抢话、委婉反对和立场反转，再用电话材料验收。",
    },
}
_RIGHTS = {
    "is_demo": True,
    "license": "Built-in Demo Audio (Windows SAPI + DSP)",
    "note": "内置可运行演示音频；真实语料请按 README 指引导入 Tatoeba / Open Yap 1K / AMI Meeting Corpus 并核对授权。",
}
_ACTIONS = {
    "sit_down": ("坐下", "Sit down, please."),
    "stand_up": ("站起来", "Stand up quickly."),
    "open_window": ("打开窗户", "Open the window."),
    "close_door": ("关门", "Close the door."),
}
_HOLDOUT_ACTIONS = ("close_door", "stand_up", "sit_down", "open_window")
_CORE_ANCHORS = {
    "core_primary": {
        0: {"could": "could", "couldnt": "couldn't"},
        1: {"gonna": "gonna", "going_to": "going to"},
        2: {"did_you": "Did you"},
    },
}

# The last number, when present, is the gap from the end of the prior turn.
_SCRIPTS = {
    "l0_primary": [("alice", value[1]) for value in _ACTIONS.values()],
    "l0_holdout": [("ben", _ACTIONS[action][1]) for action in _HOLDOUT_ACTIONS],
    "core_primary": [
        ("alice", "I could finish the draft by noon, actually I couldn't reach the client."),
        ("ben", "Are you gonna send the notes today, or are we going to review them tomorrow?"),
        ("alice", "Did you check the server logs before you left?"),
        ("ben", "I checked them before lunch. The server looks fine now."),
    ],
    "core_holdout": [
        ("claire", "I could take the early train, but I couldn't find my ticket."),
        ("claire", "I couldn't hear the name over the music."),
        ("claire", "I'm gonna leave a note before I go."),
        ("claire", "Did you save a copy of the receipt?"),
    ],
    "adv_meeting_3m": [
        ("alice", "Thanks for joining. We need a launch decision today, and I'd like to leave with a clear owner for each next step."),
        ("ben", "I still think we should launch on Friday. The support team has people ready, and our customers already expect an update."),
        ("claire", "I see your point, though I'm slightly hesitant to sign off before we see how the latest mobile build holds up on older phones."),
        ("ben", "Can I jump in? The last test passed on my phone. Is the older phone test really enough to change our date?", -650),
        ("alice", "It could be. Claire, can you share the crash numbers and tell us which group you tested?"),
        ("claire", "The old build was at one percent. The new build hit six percent on older phones using a slow connection."),
        ("ben", "Six percent? Just to check, is that six percent of all sessions or just the test group on older phones?"),
        ("claire", "Just that group. The app crashes when a user opens the home screen after losing the network."),
        ("alice", "That group includes some of our biggest customers. If they can't open the app, support can't solve it on the phone."),
        ("ben", "All right. With that crash rate, I take back what I said. Let's move the launch from Friday to Tuesday."),
        ("alice", "Tuesday works if we keep the fix small. When you say freeze the build, do you mean the web build too?"),
        ("ben", "No. Freeze the mobile build only. The web build can keep moving because it doesn't share that code."),
        ("claire", "I'll verify the hotfix at four this afternoon. I'll test the older phones with a slow connection, then report back here."),
        ("alice", "I'll send the customer notice at six this evening. I'll give them the Tuesday date and a short reason for the delay."),
        ("ben", "Good. I'll freeze the mobile build as soon as we end this call, and I'll tell the support team about the change."),
        ("claire", "What should we do if the crash rate is still high after the fix? I'd like us to agree on that now."),
        ("alice", "If it stays above one percent, we'll keep the mobile build frozen and meet again tomorrow morning."),
        ("ben", "That sounds fair. We can still prepare the release notes today, then update them after Claire posts her results."),
        ("claire", "I'll put the device list and the crash numbers in the same note so support can answer questions from customers."),
        ("alice", "To recap, Tuesday is the plan. Ben freezes mobile, Claire verifies the hotfix at four, and I send the notice at six."),
        ("ben", "Agreed. I'll post when the freeze is in place so nobody starts a new mobile build by mistake."),
        ("claire", "Great. I'll run the network test first and write down the results before I leave for the day."),
    ],
    "adv_holdout_call": [
        ("david", "Hi, a quick update from support. We have enough people for the Tuesday launch."),
        ("david", "Please hold the mobile build until the network test passes. The web build can go ahead."),
        ("david", "Maya will check the fix at three this afternoon. I'll send the customer notice at five if Maya gives the all clear."),
        ("david", "If the test fails, call me first so support can update the message before it goes out."),
    ],
}


def _script(clip_id):
    turns = [
        {"turn_id": f"{clip_id}-{index + 1}", "speaker_id": speaker,
         "speaker_name": speaker.title(), "text": text, "text_status": "verified",
         "offset_ms": offset[0] if offset else (0 if index == 0 else 350)}
        for index, (speaker, text, *offset) in enumerate(_SCRIPTS[clip_id])
    ]
    for index, anchors in _CORE_ANCHORS.get(clip_id, {}).items():
        turn = turns[index]
        remaining = turn["text"]
        parts = []
        for key, phrase in anchors.items():
            before, _, remaining = remaining.partition(phrase)
            if before.strip():
                parts.append((None, before.strip()))
            parts.append((key, phrase))
        if remaining.strip():
            parts.append((None, remaining.strip()))
        turn["parts"] = parts
    return turns


def _atomic_write(path, content):
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_bytes(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _sha256(content):
    return hashlib.sha256(content).hexdigest()


def _audio_cache(directory, regenerate):
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / "timeline.json"
    try:
        cached = json.loads(manifest.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        cached = {}
    scripts = {clip_id: _script(clip_id) for clip_id in _SCRIPTS}
    result = {}
    pending = []
    for clip_id, script in scripts.items():
        entry = cached.get(clip_id, {})
        path = directory / f"{clip_id}.wav"
        signature = _sha256(json.dumps(script, sort_keys=True).encode())
        if (not regenerate and entry.get("script_sha256") == signature and path.is_file()
                and entry.get("wav_sha256") == _sha256(path.read_bytes())):
            result[clip_id] = entry
        else:
            pending.append((clip_id, script, signature))
    if not pending:
        return result

    rendered, engine = synthesize_segments([turn for _, script, _ in pending for turn in script], directory)
    cursor = 0
    for clip_id, script, signature in pending:
        segments = rendered[cursor:cursor + len(script)]
        cursor += len(script)
        bounds = {"adv_meeting_3m": (150, 185, 165), "adv_holdout_call": (20, 30, 25)}
        if clip_id in bounds:
            low, high, target = bounds[clip_id]
            speech_frames = sum(len(segment["samples"]) for segment in segments)
            gap_frames = sum(round(segment["offset_ms"] * SAMPLE_RATE / 1000) for segment in segments)
            if not low * SAMPLE_RATE <= speech_frames + gap_frames <= high * SAMPLE_RATE:
                scale = (target * SAMPLE_RATE - gap_frames) / speech_frames
                for segment in segments:
                    pcm = segment["samples"]
                    segment["samples"] = stretch_duration(pcm, round(len(pcm) * scale))
        wav, turns = mix_timeline(segments)
        _atomic_write(directory / f"{clip_id}.wav", wav)
        result[clip_id] = {"script_sha256": signature, "wav_sha256": _sha256(wav),
                           "engine": engine, "turns": turns}
    _atomic_write(manifest, (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return result


def _span(turn, anchor=None):
    window = turn.get("audio_spans", {}).get(anchor, {
        "start_ms": turn["start_ms"], "end_ms": turn["end_ms"], "quote": turn["text"],
    })
    return {"turn_id": turn["turn_id"], "speaker_id": turn["speaker_id"], **window}


def _choice(key, prompt, answer, choices, explanation, *turns):
    return {"id": key, "prompt": prompt, "answer": answer,
            "options": [{"id": value, "label": label} for value, label in choices],
            "explanation": explanation, "evidence_spans": [_span(turn) for turn in turns]}


def _gap(key, prompt, answer, explanation, turn):
    return {"id": key, "response_type": "minimal_pair_dictation", "prompt": prompt,
            "answer": answer, "explanation": explanation, "evidence_spans": [_span(turn, key)]}


def _point(db, key, skill, target, description, *examples):
    db.upsert_point({
        "id": key, "skill_line": SKILL_LINES[skill], "target": target, "description": description,
        "examples": [{"clip_id": clip_id, "label": target, "note": description,
                      "evidence_spans": [_span(turn) for turn in turns]} for clip_id, turns in examples],
    })
    return key


def _task(db, clip, points, kind, items, *, role="blind", prompt, window=None, hints=None):
    holdout = role in ("warmup", "holdout")
    turns = clip["turns"]
    playback = {
        "initial_speed": 1.0, "captions_default": False, "hints_default": False,
        "require_full_first_play": True, "markers_enabled": True,
        "recovery_steps": ["marker_review", "semantic", "acoustic", "evidence_span", "relisten_without_text"],
    }
    if window:
        playback["window"] = {"start_ms": window[0]["start_ms"], "end_ms": window[-1]["end_ms"]}
    return db.upsert_task({
        "id": f'{clip["id"]}_{role}', "clip_id": clip["id"], "point_ids": points,
        "stage_role": role, "is_holdout_speaker": holdout,
        "speaker_group": "+".join(dict.fromkeys(turn["speaker_id"] for turn in turns)),
        "prompt": prompt, "response_type": kind, "items": items, "playback_policy": playback,
        "rubric": {"pass_threshold": 1.0, "items": [
            {field: item[field] for field in ("id", "answer", "explanation", "evidence_spans")}
            for item in items
        ]},
        "hints": hints if hints is not None else [
            {"item_id": item["id"], "type": "semantic", "text": item["explanation"],
             "evidence_spans": item["evidence_spans"]} for item in items
        ],
    })


def _seed_actions(db, clips):
    primary, holdout = (clips[key] for key in ("l0_primary", "l0_holdout"))
    a, b = primary["turns"], holdout["turns"]
    choices = [(action, label) for action, (label, _) in _ACTIONS.items()]
    action = _point(db, "l0_action_words", 0, "动词短语与动作",
                    "听句首动词和末尾对象，区分四个高频动作。", (primary["id"], a))
    transfer = _point(db, "l0_new_voice", 2, "换声线后识别动作",
                      "换成较低声线后仍能识别相同的动作短语。", (holdout["id"], b))

    def questions(order, turns, first=1):
        return [
            _choice(f"action_{index}", f"第 {index} 句指令对应哪个动作？", key, choices,
                    f"注意动词和方向或对象，整句是 {turn['text']}", turn)
            for index, (key, turn) in enumerate(zip(order, turns), first)
        ]

    _task(db, primary, [action], "action_choice", questions(_ACTIONS, a), prompt="听完整段，再为每句指令选动作。")
    _task(db, holdout, [action, transfer], "single_choice", questions(_HOLDOUT_ACTIONS[:1], b[:1]),
          role="warmup", prompt="换成 Ben 的声线，听一条指令热身。", window=b[:1])
    _task(db, holdout, [action, transfer], "action_choice", questions(_HOLDOUT_ACTIONS[1:], b[1:]),
          role="holdout", prompt="按听到的顺序选出三个动作。", window=b[1:])


def _seed_connected(db, clips):
    primary, holdout = (clips[key] for key in ("core_primary", "core_holdout"))
    a, b = primary["turns"], holdout["turns"]
    flow = _point(db, "core_reductions", 0, "弱读、缩约与连读",
                  "辨别情态动词的肯否、going to 的缩约和 did you 的连接。", (primary["id"], a[:3]))
    follow = _point(db, "core_context", 1, "用上下文补全语义",
                    "跟住能力、计划和核对信息三个话题。", (primary["id"], a))
    noise = _point(db, "core_cafe_voice", 2, "咖啡馆场景弱读",
                   "在较亮声线和轻混响中识别同类短语。", (holdout["id"], b[1:]))
    items = [
        _gap("could", "I ____ finish the draft by noon.", "could", "第一小句在说能完成草稿。", a[0]),
        _gap("couldnt", "Actually I ____ reach the client.", "couldn't", "actually 之后转折，联系客户这件事没成功。", a[0]),
        _gap("gonna", "Are you ____ send the notes today?", "gonna", "第一种安排是今天发送笔记。", a[1]),
        _gap("going_to", "Or are we ____ review them tomorrow?", "going to", "第二种安排是明天一起看。", a[1]),
        _gap("did_you", "____ check the server logs before you left?", "did you", "问的是离开前是否检查过日志。", a[2]),
    ]
    acoustic = (
        "注意 could 的短元音和轻收尾。", "注意 /d/ 后紧跟的鼻音，词尾 /t/ 可能很轻。",
        "听两个紧邻的音节，第二个是弱读元音。", "听 going 的两拍与后面较弱的 to。",
        "注意 did 词尾与 you 开头相接，可能听到近似 /dʒ/ 的音。",
    )
    hints = [
        {"item_id": item["id"], "type": kind, "text": text, "evidence_spans": item["evidence_spans"]}
        for item, cue in zip(items, acoustic)
        for kind, text in (("semantic", item["explanation"]), ("acoustic", cue),
                           ("evidence_span", "先听目标词的最小片段，再关字回听整句。"))
    ]
    _task(db, primary, [flow, follow], "minimal_pair_dictation", items,
          prompt="先完整盲听并标记卡住的位置，再填写听到的形式。", hints=hints)
    polar = [("could", "could"), ("couldn't", "couldn't")]
    _task(db, holdout, [flow, noise], "single_choice", [
        _choice("ticket", "Claire 用哪个形式说找不到车票？", "couldn't", polar,
                "她找不到车票，所以后半句用 couldn't。", b[0]),
    ], role="warmup", prompt="听咖啡馆声线的第一句，辨认肯定和否定。", window=b[:1])
    _task(db, holdout, [flow, follow, noise], "single_choice", [
        _choice("name", "她听清名字了吗？", "couldn't", polar, "音乐盖住了名字。", b[1]),
        _choice("leave_note", "她用了哪个形式说要留张纸条？", "gonna",
                [("going to", "going to"), ("gonna", "gonna")], "这里用了缩约 gonna。", b[2]),
        _choice("receipt", "关于收据，她怎样起问？", "did you",
                [("did you", "Did you"), ("do you", "Do you")], "她问的是是否已经保留收据。", b[3]),
    ], role="holdout", prompt="隔天换到咖啡馆声线，完整听验收片段后作答。", window=b[1:])


def _seed_meeting(db, clips):
    primary, holdout = (clips[key] for key in ("adv_meeting_3m", "adv_holdout_call"))
    a, b = primary["turns"], holdout["turns"]
    follow = _point(db, "adv_track_decisions", 1, "跟踪立场和决定",
                    "把最初主张、后来出现的数据和最终决定串起来。", (primary["id"], [a[1], a[5], a[9]]))
    repair = _point(db, "adv_meeting_repair", 3, "抢话、委婉反对与澄清",
                    "识别缓和表达和澄清问题，区分建议与承诺。", (primary["id"], [a[2], a[3], a[10], a[11]]))
    phone = _point(db, "adv_phone_transfer", 2, "电话声场下的行动承诺",
                   "跟住电话中变更的时间、责任人和条件。", (holdout["id"], b[1:]))
    days = [("fri", "周五"), ("tue", "周二"), ("wed", "周三")]
    _task(db, primary, [follow, repair], "structured_multi_item", [
        _choice("reversal", "Ben 最终改为哪一天上线？", "tue", days,
                "他原来坚持周五，听到旧手机测试组的崩溃率达到 6% 后改成周二。", a[1], a[5], a[9]),
        _choice("hedging", "Claire 如何回应最初的上线主张？", "hesitate",
                [("agree", "直接同意"), ("hesitate", "委婉表示暂不签字"), ("cancel", "要求取消上线")],
                "她先认同对方的出发点，再用 slightly hesitant 缓和反对意见。", a[2]),
        _choice("freeze", "澄清后，哪个构建要冻结？", "mobile",
                [("all", "全部构建"), ("mobile", "仅移动端"), ("web", "仅 Web 端")],
                "Alice 问 Web 是否也冻结，Ben 明确仅限移动端。", a[10], a[11]),
        _choice("commitments", "最后确认的验证和通知安排是什么？", "four_six",
                [("four_six", "Claire 下午 4 点验证热修，Alice 下午 6 点发客户通知"),
                 ("six_four", "Claire 下午 6 点验证热修，Alice 下午 4 点发客户通知"),
                 ("ben_four", "Ben 下午 4 点验证热修，Claire 下午 6 点发客户通知")],
                "Claire 负责 4 点验证，Alice 负责 6 点通知。", a[12], a[13]),
    ], prompt="完整听完三人会议，再回答有关立场、措辞、范围和承诺的四道题。")
    _task(db, holdout, [phone], "single_choice", [
        _choice("day", "电话里提到哪天上线？", "tue", days, "支持团队已为周二上线备好人手。", b[0]),
    ], role="warmup", prompt="用 David 的电话开场做换人热身。", window=b[:1])
    _task(db, holdout, [follow, repair, phone], "structured_multi_item", [
        _choice("phone_freeze", "要暂缓哪个构建？", "mobile",
                [("mobile", "移动端"), ("web", "Web 端")], "电话里说 Web 可以继续。", b[1]),
        _choice("phone_fix", "谁在几点验证热修？", "maya_three",
                [("maya_three", "Maya 下午 3 点"), ("claire_four", "Claire 下午 4 点")],
                "电话后来更新了验证人和时间。", b[2]),
        _choice("phone_notice", "满足什么条件才发通知？", "all_clear",
                [("all_clear", "Maya 确认通过"), ("anyway", "到点直接发送")],
                "David 说要等 Maya 确认通过，否则先打电话。", b[2], b[3]),
        _choice("phone_time", "如果通过，几点发通知？", "five",
                [("five", "下午 5 点"), ("six", "下午 6 点")], "David 在电话里改为下午 5 点。", b[2]),
    ], role="holdout", prompt="听完电话更新，区分会议原计划和电话里的新安排。", window=b[1:])


def _seed_sample_attempt(db):
    # Keep a single identifiable sample row for the fourth table and the dashboard.
    key = "demo_example_first_practice"
    if db.get_attempt(key) is not None:
        return
    task = db.get_task("l0_primary_blind")
    playback = {"speeds_used": [1.0], "captions_exposed": False, "hints_exposed": False,
                "hints_exposed_count": 0, "completed_full_first_play": True, "play_count": 1}
    response = {item["id"]: item["answer"] for item in task["items"]}
    mode = "first_practice"
    db.create_attempt({"id": key, "task_id": task["id"], "task_version": task["version"], "mode": mode,
                       "session_id": "demo_example", "response": response, "playback": playback,
                       **score_attempt(task, response, playback, mode)})


def seed_db(db, media_dir=None, regenerate_audio=False):
    """Install all built-in packs using stable IDs and matching pre-rendered timelines."""
    media = Path(media_dir) if media_dir is not None else MEDIA_DIR
    audio = _audio_cache(media / "demo", regenerate_audio)
    definitions = {
        "l0_primary": ("l0_actions", "高频动作指令 · Alice"),
        "l0_holdout": ("l0_actions", "换声线动作指令 · Ben"),
        "core_primary": ("core_connected", "连读和弱读 · Alice 与 Ben"),
        "core_holdout": ("core_connected", "咖啡馆新例句 · Claire"),
        "adv_meeting_3m": ("adv_meeting", "上线决策会议 · Alice、Ben、Claire"),
        "adv_holdout_call": ("adv_meeting", "支持团队电话更新 · David"),
    }
    clips = {}
    with db.transaction():
        for clip_id, (pack_id, title) in definitions.items():
            turns = audio[clip_id]["turns"]
            order = list(_ACTIONS) if clip_id == "l0_primary" else _HOLDOUT_ACTIONS
            visual = {turn["turn_id"]: action for turn, action in zip(turns, order)} if pack_id == "l0_actions" else None
            clips[clip_id] = db.upsert_clip({
                "id": clip_id, "title": title, "pack_id": pack_id, "level": PACK_METADATA[pack_id]["level"],
                "asset_ref": f"demo/{clip_id}.wav", "start_ms": 0, "end_ms": max(turn["end_ms"] for turn in turns),
                "source_rights": {**_RIGHTS, "synthesis_engine": audio[clip_id]["engine"]},
                "turns": turns, "visual_aid": visual,
            })
        _seed_actions(db, clips)
        _seed_connected(db, clips)
        _seed_meeting(db, clips)
        _seed_sample_attempt(db)
