"use strict";

(() => {
  const skills = ["语流识别", "连续理解", "跨口音与声场适应", "语用与互动修复"];
  const modes = ["first_practice", "same_clip_recovery", "next_day_transfer"];
  const statuses = ["verified", "draft", "missing"];
  const stores = ["clips", "listening_points", "tasks", "review_attempts", "imported_media", "meta"];
  const catalog = stores.filter((name) => name !== "imported_media");
  const memory = Object.fromEntries(stores.map((name) => [name, new Map()]));
  const urls = new Map();
  let database;
  let initialization;

  const own = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
  const get = (obj, key, fallback) => own(obj, key) ? obj[key] : fallback;
  const object = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  const validate = (ok, message, status = 400) => {
    if (!ok) throw Object.assign(new Error(message), { status });
  };
  const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
  const ordered = (rows) => [...rows].sort((a, b) =>
    compare(a.created_at, b.created_at) || compare(a.id, b.id));
  const crypto = globalThis.crypto || (typeof module !== "undefined" && module.require("node:crypto").webcrypto);
  const id = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    (byte) => byte.toString(16).padStart(2, "0")).join("");
  const jsonClone = (value) => value === undefined ? undefined : JSON.parse(JSON.stringify(value));

  function openDatabase() {
    if (!globalThis.indexedDB) return Promise.resolve(null);
    return new Promise((resolve, reject) => {
      const opening = globalThis.indexedDB.open("earcraft_offline_v1", 1);
      opening.onupgradeneeded = () => {
        for (const store of stores) opening.result.createObjectStore(store, { keyPath: "id" });
      };
      opening.onsuccess = () => resolve(opening.result);
      opening.onerror = () => reject(opening.error);
    });
  }

  // Snapshot reads and synchronous writes share a single transaction.
  function transact(read, write, action) {
    if (!database) {
      const next = Object.fromEntries(write.map((name) => [name, new Map(memory[name])]));
      const result = action(
        Object.fromEntries(read.map((name) => [name, [...memory[name].values()]])),
        (name, row) => next[name].set(row.id, row),
        (name, key) => next[name].delete(key)
      );
      Object.assign(memory, next);
      return Promise.resolve(result);
    }
    return new Promise((resolve, reject) => {
      const transaction = database.transaction([...new Set([...read, ...write])], write.length ? "readwrite" : "readonly");
      const rows = {};
      let remaining = read.length;
      let result;
      let failure;
      transaction.oncomplete = () => resolve(result);
      transaction.onabort = () => reject(failure || transaction.error);
      const run = () => {
        try {
          result = action(rows,
            (name, row) => transaction.objectStore(name).put(row),
            (name, key) => transaction.objectStore(name).delete(key));
        } catch (error) {
          failure = error;
          transaction.abort();
        }
      };
      for (const name of read) {
        const query = transaction.objectStore(name).getAll();
        query.onsuccess = () => {
          rows[name] = query.result;
          if (--remaining === 0) run();
        };
      }
      if (!remaining) run();
    });
  }

  function cacheMedia({ id: key, blob }) {
    if (!urls.has(key)) urls.set(key, URL.createObjectURL(blob));
  }

  function ready(seedDataOverride) {
    if (!initialization) initialization = (async () => {
      database = await openDatabase();
      const seeded = await transact(["clips"], [], (rows) => rows.clips.length > 0);
      if (!seeded) {
        let seed = seedDataOverride;
        if (seed === undefined) {
          const response = await fetch("./bundle_seed.json");
          validate(response.ok, "离线素材包读取失败");
          seed = await response.json();
        }
        const seedStores = catalog.filter((name) => name !== "review_attempts");
        await transact(["clips"], seedStores, (rows, put) => {
          if (rows.clips.length) return;
          for (const name of ["clips", "listening_points", "tasks"]) {
            for (const record of seed[name]) put(name, jsonClone(record));
          }
          put("meta", { id: "pack_metadata", value: jsonClone(seed.pack_metadata || {}) });
        });
      }
      const media = await transact(["imported_media"], [], (rows) => rows.imported_media);
      for (const entry of media) cacheMedia(entry);
    })().catch((error) => {
      if (database) database.close();
      initialization = undefined;
      throw error;
    });
    return initialization;
  }

  function mediaURL(ref) {
    if (ref.startsWith("idb://")) return urls.get(ref.slice(6)) || "";
    return "./media/" + ref.split("/").map(encodeURIComponent).join("/");
  }

  const answerKeys = ["accepted_answers", "answers", "answer", "correct_answer", "correct_option_id", "expected"];
  const responseTypes = ["action_choice", "single_choice", "minimal_pair_dictation", "transcript_gap", "structured_multi_item"];
  // Uppercase expansions give the multi-letter folds (such as ß). Dotless i stays distinct.
  function casefold(text) {
    return Array.from(text, (char) => {
      const code = char.codePointAt(0);
      if ((code >= 0x13A0 && code <= 0x13FF) || (code >= 0xAB70 && code <= 0xABBF)) return char.toUpperCase();
      if (char === "ı") return char;
      if (char === "ẞ") return "ss";
      return char.toUpperCase().toLowerCase();
    }).join("");
  }
  const whitespace = /[\t-\r\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/g;
  const normalized = (value, text) => text && typeof value === "string"
    ? casefold(value.normalize("NFKC")).replace(whitespace, " ").replace(/^ | $/g, "").replace(/^[.,!?;:，。！？；：]+|[.,!?;:，。！？；：]+$/g, "")
    : value;

  function equal(a, b) {
    if (a === b) return true;
    if (typeof a === "boolean" && typeof b === "number") return Number(a) === b;
    if (typeof b === "boolean" && typeof a === "number") return a === Number(b);
    if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((item, index) => equal(item, b[index]));
    if (object(a) && object(b)) {
      const keys = Object.keys(a);
      return keys.length === Object.keys(b).length && keys.every((key) => own(b, key) && equal(a[key], b[key]));
    }
    return false;
  }

  function evaluateStrictTransfer(mode, holdout, playback) {
    const reasons = [];
    if (mode !== "next_day_transfer" && !(mode === "first_practice" && holdout === true)) reasons.push("ineligible_mode");
    const speeds = playback.speeds_used;
    if (!Array.isArray(speeds) || !speeds.length ||
        !speeds.every((speed) => typeof speed === "number" && Math.abs(speed - 1) < 1e-6) ||
        get(playback, "speed", 1) !== 1) reasons.push("non_original_speed");
    if (playback.captions_exposed !== false) reasons.push("captions_exposed");
    if (playback.hints_exposed_count !== 0 || playback.hints_exposed !== false) reasons.push("hints_exposed");
    if (playback.completed_full_first_play !== true || !Number.isInteger(playback.play_count) ||
        playback.play_count < 1) reasons.push("incomplete_first_play");
    return [!reasons.length, reasons];
  }

  function itemAnswer(response, key, index, count) {
    if (object(response)) {
      if (own(response, key)) return response[key];
      if (own(response, "answers")) {
        return Array.isArray(response.answers) ? response.answers[index] : itemAnswer(response.answers, key, index, count);
      }
      if (count !== 1) return null;
      for (const alias of ["answer", "value", "choice", "choice_id", "selected_option_id", "text"]) {
        if (own(response, alias)) return response[alias];
      }
      return response;
    }
    return count === 1 ? response : Array.isArray(response) ? response[index] : null;
  }

  function expectedDisplay(item, accepted) {
    if (typeof item.expected_display === "string") return item.expected_display;
    let options = item.options;
    if (object(options)) options = Object.entries(options).map(([id, label]) => ({ id, label }));
    if (!Array.isArray(options)) options = [];
    const display = (value) => {
      if (Array.isArray(value)) return "[" + value.map(display).join(", ") + "]";
      if (object(value)) return "{" + Object.entries(value).map(([key, val]) => JSON.stringify(key) + ": " + display(val)).join(", ") + "}";
      return JSON.stringify(value);
    };
    return accepted.map((answer) => {
      const option = options.find((choice) => object(choice) && equal(get(choice, "id", get(choice, "value", null)), answer));
      const label = option ? get(option, "label", get(option, "text", answer)) : answer;
      return typeof label === "string" ? label : display(label);
    }).join(" / ");
  }

  function scoreAttempt(task, response, playback, mode, holdout) {
    const type = get(task, "response_type", "single_choice");
    validate(responseTypes.includes(type), "不支持的 response_type");
    const rubric = task.rubric || {};
    let items = task.items || [];
    validate(object(rubric) && Array.isArray(items), "rubric 须为对象，items 须为列表");
    if (!items.length && answerKeys.some((key) => own(task, key) || own(rubric, key))) items = [{ ...rubric, ...task }];
    const threshold = get(rubric, "pass_threshold", 1);
    validate(typeof threshold === "number" && threshold >= 0 && threshold <= 1, "pass_threshold 须在 0 到 1 之间");
    const weights = [];
    const scores = items.map((item, index) => {
      validate(object(item), "每道题须为对象");
      const key = String(get(item, "id", get(item, "item_id", index + 1)));
      const actual = itemAnswer(response, key, index, items.length);
      const text = ["minimal_pair_dictation", "transcript_gap"].includes(get(item, "response_type", get(item, "type", type)));
      const field = answerKeys.find((name) => own(item, name));
      const value = item[field];
      const accepted = !field ? [] : (field === "accepted_answers" || field === "answers") && Array.isArray(value) ? value : [value];
      const correct = actual != null && accepted.some((expected) => equal(normalized(actual, text), normalized(expected, text)));
      const weight = get(item, "weight", 1);
      validate(Number.isFinite(weight) && weight > 0, "题目权重须为正数");
      weights.push(weight);
      return { item_id: key, score: Number(correct), passed: correct, expected_display: expectedDisplay(item, accepted),
        explanation: get(item, "explanation", ""), evidence_spans: get(item, "evidence_spans", []) };
    });
    const scale = weights.reduce((max, weight) => Math.max(max, weight), weights[0] || 1);
    const totalWeight = weights.reduce((sum, weight) => sum + weight / scale, 0);
    const score = items.length ? scores.reduce((sum, item, i) => sum + item.score * (weights[i] / scale), 0) / totalWeight : 0;
    const passed = items.length > 0 && score >= threshold;
    const [eligible, reasons] = evaluateStrictTransfer(mode, holdout, playback);
    return { score, passed, item_scores: scores, outcome: passed ? "passed" : "failed",
      strict_transfer_eligible: eligible, strict_ineligible_reasons: reasons };
  }

  function dashboard(clips, points, tasks, attempts) {
    const clipPacks = new Map(clips.map((clip) => [clip.id, clip.pack_id]));
    const pointSkills = new Map(points.map((point) => [point.id, point.skill_line]));
    const taskById = new Map(tasks.map((task) => [task.id, task]));
    const taskSkills = new Map(tasks.map((task) => [task.id,
      [...new Set(task.point_ids.filter((key) => pointSkills.has(key)).map((key) => pointSkills.get(key)))]]));
    const buckets = ["strict_transfer", "same_clip_recovery", "first_practice"];
    const counters = () => Object.fromEntries(buckets.map((bucket) => [bucket, [0, 0]]));
    const overall = counters();
    const totals = Object.fromEntries(skills.map((skill) => [skill, counters()]));
    const exclusions = {};
    const skillExclusions = Object.fromEntries(skills.map((skill) => [skill, {}]));
    const packTasks = new Map();
    const packAttempts = new Map();
    function append(map, key, entry) {
      if (!key) return;
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(entry);
    }
    for (const task of tasks) append(packTasks, clipPacks.get(task.clip_id), task);
    for (const attempt of attempts) {
      const lines = taskSkills.get(attempt.task_id) || [];
      const [eligible, reasons] = evaluateStrictTransfer(attempt.mode, attempt.is_holdout_speaker, attempt.playback);
      append(packAttempts, clipPacks.get(taskById.get(attempt.task_id)?.clip_id), { attempt, eligible });
      for (const reason of reasons) {
        for (const counts of [exclusions, ...lines.map((line) => skillExclusions[line])]) {
          counts[reason] = (counts[reason] || 0) + 1;
        }
      }
      const bucket = eligible ? "strict_transfer" : attempt.mode;
      if (buckets.includes(bucket)) {
        for (const counts of [overall, ...lines.map((line) => totals[line])]) {
          counts[bucket][0] += Number(attempt.passed);
          counts[bucket][1]++;
        }
      }
    }
    const pending = [];
    for (const pack of [...packTasks.keys()].sort()) {
      const holdouts = packTasks.get(pack).filter((task) => task.is_holdout_speaker);
      const finalTasks = holdouts.filter((task) => task.stage_role !== "warmup");
      const candidates = finalTasks.length ? finalTasks : holdouts;
      if (!candidates.length) continue;
      const ids = new Set(candidates.map((task) => task.id));
      const entries = packAttempts.get(pack) || [];
      if (entries.some(({ attempt, eligible }) => eligible && attempt.passed && ids.has(attempt.task_id))) continue;
      const recovery = entries.some(({ attempt }) => attempt.mode === "same_clip_recovery");
      if (!recovery && !entries.some(({ attempt }) => ids.has(attempt.task_id) ||
          (attempt.mode === "first_practice" && !attempt.passed))) continue;
      const task = candidates[0];
      pending.push({ pack_id: pack, holdout_task_id: task.id, holdout_clip_id: task.clip_id,
        skill_lines: [...taskSkills.get(task.id)].sort(), has_recovery: recovery,
        reason: recovery ? "已完成原句听回，待通过换人严格盲测验收" : "待完成换人严格盲测验收" });
    }
    const rate = ([numerator, denominator]) => ({ numerator, denominator,
      rate: denominator ? numerator / denominator : null, display: numerator + "/" + denominator });
    const skillStats = Object.fromEntries(skills.map((skill) => [skill, {
      ...Object.fromEntries(buckets.map((bucket) => [bucket, rate(totals[skill][bucket])])),
      strict_exclusion_reasons: skillExclusions[skill],
    }]));
    const weakest = skills.filter((skill) => totals[skill].strict_transfer[1])
      .map((skill) => ({ skill, ...skillStats[skill].strict_transfer }))
      .sort((a, b) => a.rate - b.rate || b.denominator - a.denominator)[0];
    return {
      skill_lines: skillStats, strict_exclusion_reasons: exclusions, pending_transfers: pending,
      summary: { ...Object.fromEntries(buckets.map((bucket) => ["overall_" + bucket, rate(overall[bucket])])),
        total_attempts: attempts.length },
      weakest_skill_line: weakest ? { skill_line: weakest.skill, rate: weakest.rate, display: weakest.display,
        reason: "当前严格迁移率为 " + weakest.display } :
        { skill_line: skills[0], rate: null, display: "0/0", reason: "尚未完成严格迁移盲测" },
    };
  }

  function windowValid(start, end, label) {
    validate(Number.isInteger(start) && Number.isInteger(end) && start >= 0 && start <= end,
      label + "时间窗须为有效的非负整数毫秒坐标");
  }

  function speakerID(name) {
    return trimText(casefold(name)).replace(whitespace, "_") || "unknown";
  }

  function unescapeHTML(text) {
    return text.replace(/&(#(?:[0-9]+|[xX][0-9a-fA-F]+);?|[^\t\n\f <&#;]{1,32};?)/g, (reference, name) => {
      if (name.startsWith("#")) {
        const hex = name[1]?.toLowerCase() === "x";
        const code = parseInt(name.slice(hex ? 2 : 1), hex ? 16 : 10);
        if (own(numericReferences, code)) return numericReferences[code];
        if (code > 0x10ffff || (code >= 0xd800 && code <= 0xdfff)) return "\ufffd";
        if (invalidCodepoints.has(code)) return "";
        return String.fromCodePoint(code);
      }
      for (let length = name.length; length > 0; length--) {
        const key = name.slice(0, length);
        if (own(htmlEntities, key)) return htmlEntities[key] + name.slice(length);
      }
      return reference;
    });
  }

  const trimText = (value) => value.replace(/^[\t-\r\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\t-\r\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/g, "");
  const plainText = (text) => trimText(unescapeHTML(text.replace(/<[^>]+>/g, "")));

  function cueText(lines) {
    let speaker = "";
    let content = [];
    const pieces = [];
    function finish() {
      if (content.length) pieces.push([speaker, content.join("\n")]);
      content = [];
    }
    for (const line of lines) {
      const parts = line.split(/<v(?:\.[^\s>]+)*\s+([^>]+)>/gi);
      if (parts.length === 1) {
        let plain = plainText(line);
        const label = /^\s*(?:[-–]\s+)?([^\s:：][^:：]{0,39})[:：]\s*(?!\/)(\S.*)$/.exec(plain);
        if (label) {
          finish();
          speaker = trimText(label[1]);
          plain = label[2];
        }
        if (plain) content.push(plain);
      } else {
        const prefix = plainText(parts[0]);
        if (prefix) content.push(prefix);
        for (let i = 1; i < parts.length; i += 2) {
          finish();
          speaker = trimText(unescapeHTML(parts[i]));
          const plain = plainText(parts[i + 1]);
          if (plain) content.push(plain);
        }
      }
    }
    finish();
    return pieces.length ? pieces : [[speaker, ""]];
  }

  const timestamp = "((?:\\d{2,}:)?\\d{2}:\\d{2}[.,]\\d{3})";
  const cue = new RegExp("^\\s*" + timestamp + "\\s*-->\\s*" + timestamp + "(?:\\s+.*)?$");
  function milliseconds(stamp) {
    const [whole, fraction] = stamp.split(/[.,]/);
    const parts = whole.split(":").map(Number);
    validate(parts.slice(-2).every((part) => part < 60), "无效的字幕时间戳：" + stamp);
    return parts.reduce((seconds, part) => seconds * 60 + part, 0) * 1000 + Number(fraction);
  }

  function subtitleCues(text, filename) {
    validate(typeof text === "string" && typeof filename === "string", "字幕内容与文件名须为字符串");
    const vtt = filename.toLowerCase().endsWith(".vtt") || text.replace(/^[\ufeff \t\r\n]+/, "").startsWith("WEBVTT");
    let source = trimText(text.replace(/^\ufeff/, "").replace(/\r\n?/g, "\n"));
    if (vtt && source.startsWith("WEBVTT")) source = source.slice((source.indexOf("\n") + 1) || source.length);
    const turns = [];
    for (const block of source.split(/\n[ \t]*\n/)) {
      const lines = block.split(/[\n\v\f\u001c-\u001e\u0085\u2028\u2029]/);
      if (vtt && /^(?:NOTE(?:\s|$)|STYLE\s*$|REGION\s*$)/.test(lines[0])) continue;
      const timing = lines.slice(0, 2).map((line) => cue.exec(line));
      const index = timing.findIndex(Boolean);
      if (index === -1) {
        validate(!lines.slice(0, 2).some((line) => line.includes("-->")), "无效的字幕时间窗：" + lines[0]);
        continue;
      }
      const start = milliseconds(timing[index][1]);
      const end = milliseconds(timing[index][2]);
      windowValid(start, end, "字幕");
      for (const [speaker, content] of cueText(lines.slice(index + 1))) {
        turns.push({ turn_id: "turn-" + (turns.length + 1), speaker_id: speakerID(speaker), speaker_name: speaker,
          start_ms: start, end_ms: end, text: content, text_status: content ? "verified" : "missing" });
      }
    }
    return turns;
  }

  function offsetTurns(turns, offset = 0, edits = null) {
    validate(Number.isInteger(offset), "全局偏移须为整数毫秒");
    if (Array.isArray(edits)) {
      validate(edits.every((edit) => object(edit) && own(edit, "turn_id")), "每条微调须包含 turn_id");
      edits = Object.fromEntries(edits.map((edit) => [edit.turn_id, edit]));
    }
    if (edits === null) edits = {};
    validate(object(edits), "edits 须为列表或按 turn_id 索引的对象");
    validate(Object.keys(edits).every((key) => turns.some((turn) => turn.turn_id === key)), "微调引用了未知的 turn_id");
    const allowed = ["turn_id", "start_ms", "end_ms", "text", "speaker", "speaker_id", "speaker_name", "text_status"];
    return turns.map((original) => {
      const turn = { ...original };
      const changes = get(edits, turn.turn_id, {});
      validate(object(changes) && Object.keys(changes).every((key) => allowed.includes(key)), "未知字幕微调字段");
      for (const key of ["start_ms", "end_ms"]) {
        validate(Number.isInteger(turn[key]), "字幕时间窗须为有效的非负整数毫秒坐标");
        turn[key] = get(changes, key, Math.max(0, turn[key] + offset));
      }
      for (const key of ["text", "text_status"]) turn[key] = get(changes, key, turn[key]);
      let speaker = get(changes, "speaker", get(changes, "speaker_name", turn.speaker_name));
      let key = changes.speaker_id;
      if (object(speaker)) {
        key = get(speaker, "speaker_id", get(speaker, "id", key));
        speaker = get(speaker, "speaker_name", get(speaker, "name", turn.speaker_name));
      }
      validate(typeof speaker === "string" && typeof turn.text === "string", "说话人名称与字幕内容须为字符串");
      if (key == null) key = speaker === turn.speaker_name ? turn.speaker_id : speakerID(speaker);
      validate(typeof key === "string" && key, "speaker_id 须为非空字符串");
      windowValid(turn.start_ms, turn.end_ms, "字幕");
      validate(statuses.includes(turn.text_status), "无效的 text_status");
      return { ...turn, speaker_id: key, speaker_name: speaker };
    });
  }

  function parseSubtitles(payload) {
    validate(object(payload), "JSON 请求体须为对象");
    const turns = subtitleCues(get(payload, "text", ""), get(payload, "filename", ""));
    return { turns: offsetTurns(turns, payload.global_offset_ms, payload.edits) };
  }

  const defaults = {
    clips: { title: "", pack_id: "", level: "", asset_ref: "", start_ms: 0, end_ms: 0,
      source_rights: {}, turns: [], visual_aid: null },
    listening_points: { skill_line: "", target: "", description: "", examples: [] },
    tasks: { version: 1, clip_id: null, point_ids: [], stage_role: "", speaker_group: "",
      is_holdout_speaker: false, prompt: "", response_type: "single_choice", items: [], rubric: {}, playback_policy: {}, hints: [] },
    review_attempts: { task_id: null, task_version: 1, mode: "first_practice", session_id: "",
      is_holdout_speaker: false, response: null, item_scores: [], score: 0, passed: false, playback: {},
      markers: [], outcome: "", strict_transfer_eligible: false, strict_ineligible_reasons: [] },
  };
  const jsonFields = {
    clips: ["source_rights", "turns", "visual_aid"], listening_points: ["examples"],
    tasks: ["point_ids", "items", "rubric", "playback_policy", "hints"],
    review_attempts: ["response", "item_scores", "playback", "markers", "strict_ineligible_reasons"],
  };

  function record(table, values, existing) {
    validate(object(values), "JSON 请求体须为对象");
    const fields = { ...values };
    for (const field of jsonFields[table]) {
      const column = field + "_json";
      if (own(fields, column)) {
        const raw = fields[column];
        fields[field] = get(fields, field, typeof raw === "string" ? JSON.parse(raw) : raw);
        delete fields[column];
      }
    }
    const unknown = Object.keys(fields).filter((key) => !own(defaults[table], key) && !["id", "created_at"].includes(key));
    validate(!unknown.length, "未知字段：" + unknown.sort().join(", "));
    if (existing) validate(get(fields, "id", existing.id) === existing.id, "id 不可修改");
    const row = { ...defaults[table], id: existing?.id || (own(fields, "id") ? fields.id : id()),
      created_at: new Date().toISOString().replace("Z", "000+00:00"), ...existing, ...fields };
    validate(typeof row.id === "string" && row.id, "id 须为非空字符串");
    if (table === "clips") {
      windowValid(row.start_ms, row.end_ms, "片段 的");
      validate(Array.isArray(row.turns), "turns 须为列表");
      const keys = new Set();
      for (const turn of row.turns) {
        validate(object(turn) && ["turn_id", "speaker_id", "speaker_name", "start_ms", "end_ms", "text", "text_status"]
          .every((key) => own(turn, key)), "发言缺少必要字段");
        windowValid(turn.start_ms, turn.end_ms, "发言 的");
        validate(typeof turn.turn_id === "string" && turn.turn_id && !keys.has(turn.turn_id), "turn_id 须为唯一的非空字符串");
        keys.add(turn.turn_id);
        validate(statuses.includes(turn.text_status), "无效的 text_status");
      }
    }
    if (table === "listening_points") {
      validate(skills.includes(row.skill_line), "无效的 skill_line");
      validate(Array.isArray(row.examples), "examples 须为列表");
      for (const entry of row.examples) {
        validate(object(entry) && ["clip_id", "label", "note"].every((key) => own(entry, key)) &&
          Array.isArray(entry.evidence_spans), "示例须包含 clip_id、label、note 和 evidence_spans 列表");
      }
    }
    if (table === "tasks") {
      validate(Array.isArray(row.point_ids) && row.point_ids.every((key) => typeof key === "string"), "point_ids 须为字符串列表");
      validate(Array.isArray(row.items) && object(row.rubric), "items 须为列表，rubric 须为对象");
    }
    for (const key of ["is_holdout_speaker", "passed", "strict_transfer_eligible"]) {
      if (own(row, key)) validate(typeof row[key] === "boolean", key + " 须为布尔值");
    }
    return row;
  }

  const mediaTypes = { wav: "audio/wav", mp3: "audio/mpeg", m4a: "audio/mp4", ogg: "audio/ogg",
    flac: "audio/flac", webm: "video/webm", mp4: "video/mp4" };
  const maxUpload = 64 * 1024 * 1024;
  function safePath(path) {
    return typeof path === "string" && path.split("/").every((part) => part && !/[ .]$/.test(part) &&
      !/[\\:<>"|?*\u0000-\u001f]/.test(part) &&
      !/^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:[ .]|$)/i.test(part));
  }

  function unpackImport(body) {
    let payload = body;
    let blob;
    let filename;
    if (typeof FormData !== "undefined" && body instanceof FormData) {
      payload = JSON.parse(body.get("payload"));
      blob = body.get("media");
      filename = blob?.name;
      validate(blob instanceof Blob, "媒体文件为空或无效");
    }
    validate(object(payload), "JSON 请求体须为对象");
    const auto = get(payload, "auto_create_task", false);
    validate(typeof auto === "boolean", "auto_create_task 须为布尔值");
    const config = get(payload, "task", {});
    validate(object(config), "task 须为对象");
    if (!blob) {
      const media = get(payload, "media", {});
      validate(object(media), "media 须为对象");
      filename = get(media, "filename", payload.media_filename);
      const base64 = get(media, "base64", payload.media_base64);
      if (base64 != null) {
        validate(typeof base64 === "string", "媒体须为 Base64 字符串");
        validate(base64.length <= Math.ceil(maxUpload / 3) * 4, "媒体文件超过大小上限", 413);
        validate(/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(base64),
          "媒体的 Base64 编码无效");
        blob = new Blob([Uint8Array.from(atob(base64), (byte) => byte.charCodeAt(0))]);
      }
    }
    if (blob || filename != null) {
      validate(safePath(filename) && !filename.includes("/"), "媒体文件名须为单一文件名");
      const extension = /\.([^.]+)$/.exec(filename)?.[1].toLowerCase();
      validate(own(mediaTypes, extension), "不支持的媒体文件格式");
      validate(blob?.size > 0, "媒体文件为空或无效");
      validate(blob.size <= maxUpload, "媒体文件超过大小上限", 413);
      if (!blob.type) blob = blob.slice(0, blob.size, mediaTypes[extension]);
    }
    const ignored = ["media", "media_filename", "media_base64", "subtitles", "global_offset_ms", "edits", "auto_create_task", "task"];
    const source = payload.clip ?? Object.fromEntries(Object.entries(payload).filter(([key]) => !ignored.includes(key)));
    validate(object(source), "clip 须为对象");
    const clip = { ...source };
    if (own(payload, "subtitles") && !own(clip, "turns") && !own(clip, "turns_json")) {
      validate(object(payload.subtitles), "subtitles 须为对象");
      clip.turns = parseSubtitles(payload.subtitles).turns;
    }
    if (own(clip, "turns")) {
      validate(Array.isArray(clip.turns), "turns 须为列表");
      if (own(payload, "edits") || own(payload, "global_offset_ms")) {
        clip.turns = offsetTurns(clip.turns, payload.global_offset_ms, payload.edits);
      }
      if (!own(clip, "end_ms")) clip.end_ms = clip.turns.reduce((end, turn) => Math.max(end, turn.end_ms), 0);
    }
    const media = blob ? { id: id(), blob } : null;
    if (media) clip.asset_ref = "idb://" + media.id;
    else if (clip.asset_ref && (typeof clip.asset_ref !== "string" || !clip.asset_ref.startsWith("idb://"))) {
      validate(safePath(typeof clip.asset_ref === "string" && decodeURIComponent(clip.asset_ref)), "路径包含无效或越界的部分");
    }
    return { clip, media, config, createTask: auto || own(payload, "task") };
  }

  function importExercise(clip, settings, points) {
    const { point: pointConfig, ...config } = settings;
    validate(pointConfig == null || object(pointConfig), "task.point 须为对象");
    const ids = get(config, "point_ids", []);
    validate(Array.isArray(ids) && ids.every((key) => typeof key === "string"), "point_ids 须为字符串列表");
    const existing = ids.map((key) => points.find((point) => point.id === key));
    validate(existing.every(Boolean), "task.point_ids 引用了不存在的听力点");
    const items = [];
    const examples = [];
    for (const turn of clip.turns) {
      const words = [...turn.text.matchAll(/[A-Za-z]+(?:['’][A-Za-z]+)*/g)];
      if (!words.length) continue;
      const word = words[words.length - 1];
      const { turn_id, speaker_id, start_ms, end_ms } = turn;
      const span = { turn_id, speaker_id, start_ms, end_ms, quote: turn.text };
      items.push({ id: "gap", prompt: turn.text.slice(0, word.index) + "____" + turn.text.slice(word.index + word[0].length),
        answer: word[0], evidence_spans: [span] });
      examples.push({ clip_id: clip.id, label: "导入字幕", note: "", evidence_spans: [span] });
      break;
    }
    validate(items.length || config.items?.length, "自动出题需要带英文文本的字幕，或在 task.items 中提供题目");
    const point = !ids.length || pointConfig != null ? record("listening_points", {
      skill_line: skills[0], target: clip.title || "导入材料听辨", description: "根据导入材料辨认句中关键词。",
      examples, ...pointConfig,
    }) : null;
    const assigned = point ? [...existing, point] : existing;
    const task = record("tasks", { stage_role: "blind", speaker_group: "imported", prompt: "听材料，填写句中缺失的词。",
      response_type: "transcript_gap", items, playback_policy: { initial_speed: 1, captions_default: false },
      ...config, point_ids: assigned.map((entry) => entry.id), clip_id: clip.id });
    return { task, point, assigned };
  }

  function sessionPlan(pack, clips, tasks, points) {
    clips = clips.filter((clip) => clip.pack_id === pack);
    const clipIDs = new Set(clips.map((clip) => clip.id));
    tasks = tasks.filter((task) => clipIDs.has(task.clip_id));
    const pointIDs = new Set(tasks.flatMap((task) => task.point_ids));
    points = points.filter((point) => pointIDs.has(point.id));
    const primary = tasks.filter((task) => !task.is_holdout_speaker);
    const stages = Object.fromEntries([
      ["stage_1_warmup", "换人复测", 3, modes[0], tasks.filter((task) => task.stage_role === "warmup")],
      ["stage_2_blind", "完整材料盲听", 5, modes[0], primary],
      ["stage_3_recovery", "聚焦修复", 7, modes[1], primary],
      ["stage_4_holdout", "换人验收", 5, modes[2], tasks.filter((task) => task.is_holdout_speaker && task.stage_role !== "warmup")],
    ].map(([key, title, duration_minutes, mode, list]) => [key, {
      title, duration_minutes, mode, task_ids: list.map((task) => task.id), clip_ids: [...new Set(list.map((task) => task.clip_id))],
    }]));
    return { pack_id: pack, clips, tasks, points, stages };
  }

  function listPacks(clips, tasks, metadata) {
    const packs = new Map();
    const clipPacks = new Map();
    for (const clip of clips) {
      const key = clip.pack_id;
      clipPacks.set(clip.id, key);
      if (!packs.has(key)) packs.set(key, { id: key, title: key || "未分组", level: clip.level, description: "",
        ...get(metadata, key, {}), clip_count: 0, task_count: 0, is_demo: true });
      const pack = packs.get(key);
      pack.clip_count++;
      pack.is_demo &&= clip.source_rights?.is_demo === true;
    }
    for (const task of tasks) if (clipPacks.has(task.clip_id)) packs.get(clipPacks.get(task.clip_id)).task_count++;
    return [...packs.keys()].sort().map((key) => packs.get(key));
  }

  function submitAttempt(body, rows, put) {
    validate(object(body), "JSON 请求体须为对象");
    const mode = get(body, "mode", modes[0]);
    validate(modes.includes(mode), "无效的 attempt mode");
    const task = rows.tasks.find((task) => task.id === body.task_id);
    validate(task, "找不到练习任务", 404);
    validate(equal(get(body, "task_version", task.version), task.version), "练习任务已更新，请重新加载", 409);
    const playback = get(body, "playback", {});
    validate(object(playback), "playback 须为对象");
    const response = get(body, "response", null);
    const attempt = record("review_attempts", { ...(own(body, "id") ? { id: body.id } : {}),
      task_id: task.id, task_version: task.version, mode, is_holdout_speaker: task.is_holdout_speaker, response, playback,
      markers: get(body, "markers", []), session_id: get(body, "session_id", ""),
      ...scoreAttempt(task, response, playback, mode, task.is_holdout_speaker) });
    create(rows, put, "review_attempts", attempt);
    return attempt;
  }

  function create(rows, put, table, row) {
    validate(!rows[table].some((entry) => entry.id === row.id), "记录已存在", 409);
    put(table, row);
  }

  function listRows(rows, table, query) {
    const fields = [...query];
    validate(fields.every(([key]) => own(defaults[table], key) && !jsonFields[table].includes(key)), "无效筛选字段");
    return ordered(rows[table]).filter((row) => fields.every(([key, value]) => {
      const field = row[key];
      if (field == null) return false;
      if (typeof field === "number" || typeof field === "boolean") return value.trim() !== "" && Number(field) === Number(value);
      return field === value;
    }));
  }

  const resourceTables = { clips: "clips", points: "listening_points", tasks: "tasks", attempts: "review_attempts" };
  function routeResource(table, key, method, query, body) {
    if (method === "GET") {
      return transact([table], [], (rows) => {
        if (!key) return listRows(rows, table, query);
        const row = rows[table].find((entry) => entry.id === key);
        validate(row, "找不到记录", 404);
        return row;
      });
    }
    const writes = method === "DELETE" && table === "clips" ? ["clips", "tasks", "review_attempts", "imported_media"] : [table];
    return transact(catalog, writes, (rows, put, remove) => {
      if (table === "review_attempts" && !key && method === "POST") return submitAttempt(body, rows, put);
      const existing = key && rows[table].find((entry) => entry.id === key);
      if ((!key && method === "POST") || (key && ["PUT", "PATCH"].includes(method))) {
        if (key) validate(existing, "找不到记录", 404);
        const row = record(table, body, existing);
        if (table === "tasks") validate(rows.clips.some((clip) => clip.id === row.clip_id), "找不到记录", 404);
        if (existing) put(table, row);
        else create(rows, put, table, row);
        return row;
      }
      validate(method === "DELETE" && key, "该资源不支持此请求方法", 405);
      validate(existing, "找不到记录", 404);
      let removedMedia;
      if (table === "clips") {
        const cascade = ["1", "true", "yes"].includes((query.get("cascade") || "").toLowerCase());
        validate(existing.source_rights?.is_demo !== true && existing.is_demo !== true, "内置演示素材不可删除");
        const taskIDs = new Set(rows.tasks.filter((task) => task.clip_id === key).map((task) => task.id));
        validate(cascade || !taskIDs.size, "片段仍关联练习任务", 409);
        if (cascade) {
          for (const attempt of rows.review_attempts) if (taskIDs.has(attempt.task_id)) remove("review_attempts", attempt.id);
          for (const taskID of taskIDs) remove("tasks", taskID);
        }
        if (existing.asset_ref.startsWith("idb://") &&
            !rows.clips.some((clip) => clip.id !== key && clip.asset_ref === existing.asset_ref)) {
          removedMedia = existing.asset_ref.slice(6);
          remove("imported_media", removedMedia);
        }
      }
      if (table === "tasks") validate(!rows.review_attempts.some((attempt) => attempt.task_id === key), "任务仍关联练习记录", 409);
      remove(table, key);
      return { removedMedia };
    }).then((result) => {
      if (method !== "DELETE") return result;
      if (urls.has(result.removedMedia)) {
        URL.revokeObjectURL(urls.get(result.removedMedia));
        urls.delete(result.removedMedia);
      }
      return null;
    });
  }

  async function importCommit(body) {
    const { clip, media, config, createTask } = unpackImport(body);
    const read = ["clips", "tasks", "listening_points"];
    const write = [...read, "imported_media"];
    const result = await transact(read, write, (rows, put) => {
      const saved = record("clips", clip);
      create(rows, put, "clips", saved);
      if (media) put("imported_media", media);
      if (!createTask) return saved;
      const { task, point, assigned } = importExercise(saved, config, rows.listening_points);
      if (point) create(rows, put, "listening_points", point);
      create(rows, put, "tasks", task);
      return { ...saved, task, points: assigned };
    });
    if (media) cacheMedia(media);
    return result;
  }

  const draft = {
    available: false, reason: "离线 App 模式暂未内置 whisper.cpp，请直接导入 SRT/VTT 字幕或手动新增话轮。", turns: [],
  };
  async function request(path, body, method = body === undefined ? "GET" : "POST") {
    await ready();
    if (method === "HEAD") method = "GET";
    if (!(typeof FormData !== "undefined" && body instanceof FormData)) body = jsonClone(body);
    const [pathname, search] = path.split(/\?(.*)/s, 2);
    const route = pathname.replace(/^\/?(?:api\/)?/, "");
    const query = new Map(new URLSearchParams(search));
    if (method === "GET") {
      if (route === "health") return { status: "ok", mode: "offline" };
      if (route === "network-info") return { lan_enabled: false, offline_app: true, urls: [], primary_url: "", qr_svg: "",
        enable_hint: "当前为离线独立 App 模式，无需连接电脑即可完整训练与本地导入。" };
      if (route === "tools/probe") return { offline_app: true,
        ffmpeg: { available: false, path: null, reason: "移动离线 App 未内置桌面 ffmpeg。" },
        whisper_cpp: { available: false, path: null, reason: draft.reason },
        system_speech: { available: false, tts_available: false, reason: "移动离线 App 未内置桌面 System.Speech。" },
        fallback: "支持设备本地音频与 SRT/VTT 字幕导入，也可手动新增话轮。" };
      if (route === "packs" || route === "stats" || route === "session-plan" || route.startsWith("session-plan/")) {
        const data = await transact(catalog, [], (rows) => {
          const [clips, points, tasks, attempts] = catalog.slice(0, 4).map((name) => ordered(rows[name]));
          if (route === "packs") return listPacks(clips, tasks, rows.meta.find((row) => row.id === "pack_metadata")?.value || {});
          if (route === "stats") return dashboard(clips, points, tasks, attempts);
          const pack = route === "session-plan" ? query.get("pack_id") : decodeURIComponent(route.slice(13));
          validate(pack, "缺少 pack_id");
          return sessionPlan(pack, clips, tasks, points);
        });
        return jsonClone(data);
      }
    }
    if (method === "POST") {
      if (route === "import/parse-subtitles") return parseSubtitles(body);
      if (route === "import/draft-transcript") return jsonClone(draft);
      if (route === "import/commit") return jsonClone(await importCommit(body));
    }
    const [resource, key, extra] = route.split("/");
    if (own(resourceTables, resource) &&
        (resource !== "attempts" || (!key && ["GET", "POST"].includes(method)))) {
      validate(extra === undefined, "该资源不支持此请求方法", 405);
      return jsonClone(await routeResource(resourceTables[resource], key && decodeURIComponent(key), method, query, body));
    }
    validate(false, "找不到 API", 404);
  }


  // HTML5 character-reference data from the Python standard library.
  const htmlEntities = {
    "AElig": "\u00c6", "AElig;": "\u00c6", "AMP": "&", "AMP;": "&",
    "Aacute": "\u00c1", "Aacute;": "\u00c1", "Abreve;": "\u0102", "Acirc": "\u00c2",
    "Acirc;": "\u00c2", "Acy;": "\u0410", "Afr;": "\ud835\udd04", "Agrave": "\u00c0",
    "Agrave;": "\u00c0", "Alpha;": "\u0391", "Amacr;": "\u0100", "And;": "\u2a53",
    "Aogon;": "\u0104", "Aopf;": "\ud835\udd38", "ApplyFunction;": "\u2061", "Aring": "\u00c5",
    "Aring;": "\u00c5", "Ascr;": "\ud835\udc9c", "Assign;": "\u2254", "Atilde": "\u00c3",
    "Atilde;": "\u00c3", "Auml": "\u00c4", "Auml;": "\u00c4", "Backslash;": "\u2216",
    "Barv;": "\u2ae7", "Barwed;": "\u2306", "Bcy;": "\u0411", "Because;": "\u2235",
    "Bernoullis;": "\u212c", "Beta;": "\u0392", "Bfr;": "\ud835\udd05", "Bopf;": "\ud835\udd39",
    "Breve;": "\u02d8", "Bscr;": "\u212c", "Bumpeq;": "\u224e", "CHcy;": "\u0427",
    "COPY": "\u00a9", "COPY;": "\u00a9", "Cacute;": "\u0106", "Cap;": "\u22d2",
    "CapitalDifferentialD;": "\u2145", "Cayleys;": "\u212d", "Ccaron;": "\u010c", "Ccedil": "\u00c7",
    "Ccedil;": "\u00c7", "Ccirc;": "\u0108", "Cconint;": "\u2230", "Cdot;": "\u010a",
    "Cedilla;": "\u00b8", "CenterDot;": "\u00b7", "Cfr;": "\u212d", "Chi;": "\u03a7",
    "CircleDot;": "\u2299", "CircleMinus;": "\u2296", "CirclePlus;": "\u2295", "CircleTimes;": "\u2297",
    "ClockwiseContourIntegral;": "\u2232", "CloseCurlyDoubleQuote;": "\u201d", "CloseCurlyQuote;": "\u2019", "Colon;": "\u2237",
    "Colone;": "\u2a74", "Congruent;": "\u2261", "Conint;": "\u222f", "ContourIntegral;": "\u222e",
    "Copf;": "\u2102", "Coproduct;": "\u2210", "CounterClockwiseContourIntegral;": "\u2233", "Cross;": "\u2a2f",
    "Cscr;": "\ud835\udc9e", "Cup;": "\u22d3", "CupCap;": "\u224d", "DD;": "\u2145",
    "DDotrahd;": "\u2911", "DJcy;": "\u0402", "DScy;": "\u0405", "DZcy;": "\u040f",
    "Dagger;": "\u2021", "Darr;": "\u21a1", "Dashv;": "\u2ae4", "Dcaron;": "\u010e",
    "Dcy;": "\u0414", "Del;": "\u2207", "Delta;": "\u0394", "Dfr;": "\ud835\udd07",
    "DiacriticalAcute;": "\u00b4", "DiacriticalDot;": "\u02d9", "DiacriticalDoubleAcute;": "\u02dd", "DiacriticalGrave;": "`",
    "DiacriticalTilde;": "\u02dc", "Diamond;": "\u22c4", "DifferentialD;": "\u2146", "Dopf;": "\ud835\udd3b",
    "Dot;": "\u00a8", "DotDot;": "\u20dc", "DotEqual;": "\u2250", "DoubleContourIntegral;": "\u222f",
    "DoubleDot;": "\u00a8", "DoubleDownArrow;": "\u21d3", "DoubleLeftArrow;": "\u21d0", "DoubleLeftRightArrow;": "\u21d4",
    "DoubleLeftTee;": "\u2ae4", "DoubleLongLeftArrow;": "\u27f8", "DoubleLongLeftRightArrow;": "\u27fa", "DoubleLongRightArrow;": "\u27f9",
    "DoubleRightArrow;": "\u21d2", "DoubleRightTee;": "\u22a8", "DoubleUpArrow;": "\u21d1", "DoubleUpDownArrow;": "\u21d5",
    "DoubleVerticalBar;": "\u2225", "DownArrow;": "\u2193", "DownArrowBar;": "\u2913", "DownArrowUpArrow;": "\u21f5",
    "DownBreve;": "\u0311", "DownLeftRightVector;": "\u2950", "DownLeftTeeVector;": "\u295e", "DownLeftVector;": "\u21bd",
    "DownLeftVectorBar;": "\u2956", "DownRightTeeVector;": "\u295f", "DownRightVector;": "\u21c1", "DownRightVectorBar;": "\u2957",
    "DownTee;": "\u22a4", "DownTeeArrow;": "\u21a7", "Downarrow;": "\u21d3", "Dscr;": "\ud835\udc9f",
    "Dstrok;": "\u0110", "ENG;": "\u014a", "ETH": "\u00d0", "ETH;": "\u00d0",
    "Eacute": "\u00c9", "Eacute;": "\u00c9", "Ecaron;": "\u011a", "Ecirc": "\u00ca",
    "Ecirc;": "\u00ca", "Ecy;": "\u042d", "Edot;": "\u0116", "Efr;": "\ud835\udd08",
    "Egrave": "\u00c8", "Egrave;": "\u00c8", "Element;": "\u2208", "Emacr;": "\u0112",
    "EmptySmallSquare;": "\u25fb", "EmptyVerySmallSquare;": "\u25ab", "Eogon;": "\u0118", "Eopf;": "\ud835\udd3c",
    "Epsilon;": "\u0395", "Equal;": "\u2a75", "EqualTilde;": "\u2242", "Equilibrium;": "\u21cc",
    "Escr;": "\u2130", "Esim;": "\u2a73", "Eta;": "\u0397", "Euml": "\u00cb",
    "Euml;": "\u00cb", "Exists;": "\u2203", "ExponentialE;": "\u2147", "Fcy;": "\u0424",
    "Ffr;": "\ud835\udd09", "FilledSmallSquare;": "\u25fc", "FilledVerySmallSquare;": "\u25aa", "Fopf;": "\ud835\udd3d",
    "ForAll;": "\u2200", "Fouriertrf;": "\u2131", "Fscr;": "\u2131", "GJcy;": "\u0403",
    "GT": ">", "GT;": ">", "Gamma;": "\u0393", "Gammad;": "\u03dc",
    "Gbreve;": "\u011e", "Gcedil;": "\u0122", "Gcirc;": "\u011c", "Gcy;": "\u0413",
    "Gdot;": "\u0120", "Gfr;": "\ud835\udd0a", "Gg;": "\u22d9", "Gopf;": "\ud835\udd3e",
    "GreaterEqual;": "\u2265", "GreaterEqualLess;": "\u22db", "GreaterFullEqual;": "\u2267", "GreaterGreater;": "\u2aa2",
    "GreaterLess;": "\u2277", "GreaterSlantEqual;": "\u2a7e", "GreaterTilde;": "\u2273", "Gscr;": "\ud835\udca2",
    "Gt;": "\u226b", "HARDcy;": "\u042a", "Hacek;": "\u02c7", "Hat;": "^",
    "Hcirc;": "\u0124", "Hfr;": "\u210c", "HilbertSpace;": "\u210b", "Hopf;": "\u210d",
    "HorizontalLine;": "\u2500", "Hscr;": "\u210b", "Hstrok;": "\u0126", "HumpDownHump;": "\u224e",
    "HumpEqual;": "\u224f", "IEcy;": "\u0415", "IJlig;": "\u0132", "IOcy;": "\u0401",
    "Iacute": "\u00cd", "Iacute;": "\u00cd", "Icirc": "\u00ce", "Icirc;": "\u00ce",
    "Icy;": "\u0418", "Idot;": "\u0130", "Ifr;": "\u2111", "Igrave": "\u00cc",
    "Igrave;": "\u00cc", "Im;": "\u2111", "Imacr;": "\u012a", "ImaginaryI;": "\u2148",
    "Implies;": "\u21d2", "Int;": "\u222c", "Integral;": "\u222b", "Intersection;": "\u22c2",
    "InvisibleComma;": "\u2063", "InvisibleTimes;": "\u2062", "Iogon;": "\u012e", "Iopf;": "\ud835\udd40",
    "Iota;": "\u0399", "Iscr;": "\u2110", "Itilde;": "\u0128", "Iukcy;": "\u0406",
    "Iuml": "\u00cf", "Iuml;": "\u00cf", "Jcirc;": "\u0134", "Jcy;": "\u0419",
    "Jfr;": "\ud835\udd0d", "Jopf;": "\ud835\udd41", "Jscr;": "\ud835\udca5", "Jsercy;": "\u0408",
    "Jukcy;": "\u0404", "KHcy;": "\u0425", "KJcy;": "\u040c", "Kappa;": "\u039a",
    "Kcedil;": "\u0136", "Kcy;": "\u041a", "Kfr;": "\ud835\udd0e", "Kopf;": "\ud835\udd42",
    "Kscr;": "\ud835\udca6", "LJcy;": "\u0409", "LT": "<", "LT;": "<",
    "Lacute;": "\u0139", "Lambda;": "\u039b", "Lang;": "\u27ea", "Laplacetrf;": "\u2112",
    "Larr;": "\u219e", "Lcaron;": "\u013d", "Lcedil;": "\u013b", "Lcy;": "\u041b",
    "LeftAngleBracket;": "\u27e8", "LeftArrow;": "\u2190", "LeftArrowBar;": "\u21e4", "LeftArrowRightArrow;": "\u21c6",
    "LeftCeiling;": "\u2308", "LeftDoubleBracket;": "\u27e6", "LeftDownTeeVector;": "\u2961", "LeftDownVector;": "\u21c3",
    "LeftDownVectorBar;": "\u2959", "LeftFloor;": "\u230a", "LeftRightArrow;": "\u2194", "LeftRightVector;": "\u294e",
    "LeftTee;": "\u22a3", "LeftTeeArrow;": "\u21a4", "LeftTeeVector;": "\u295a", "LeftTriangle;": "\u22b2",
    "LeftTriangleBar;": "\u29cf", "LeftTriangleEqual;": "\u22b4", "LeftUpDownVector;": "\u2951", "LeftUpTeeVector;": "\u2960",
    "LeftUpVector;": "\u21bf", "LeftUpVectorBar;": "\u2958", "LeftVector;": "\u21bc", "LeftVectorBar;": "\u2952",
    "Leftarrow;": "\u21d0", "Leftrightarrow;": "\u21d4", "LessEqualGreater;": "\u22da", "LessFullEqual;": "\u2266",
    "LessGreater;": "\u2276", "LessLess;": "\u2aa1", "LessSlantEqual;": "\u2a7d", "LessTilde;": "\u2272",
    "Lfr;": "\ud835\udd0f", "Ll;": "\u22d8", "Lleftarrow;": "\u21da", "Lmidot;": "\u013f",
    "LongLeftArrow;": "\u27f5", "LongLeftRightArrow;": "\u27f7", "LongRightArrow;": "\u27f6", "Longleftarrow;": "\u27f8",
    "Longleftrightarrow;": "\u27fa", "Longrightarrow;": "\u27f9", "Lopf;": "\ud835\udd43", "LowerLeftArrow;": "\u2199",
    "LowerRightArrow;": "\u2198", "Lscr;": "\u2112", "Lsh;": "\u21b0", "Lstrok;": "\u0141",
    "Lt;": "\u226a", "Map;": "\u2905", "Mcy;": "\u041c", "MediumSpace;": "\u205f",
    "Mellintrf;": "\u2133", "Mfr;": "\ud835\udd10", "MinusPlus;": "\u2213", "Mopf;": "\ud835\udd44",
    "Mscr;": "\u2133", "Mu;": "\u039c", "NJcy;": "\u040a", "Nacute;": "\u0143",
    "Ncaron;": "\u0147", "Ncedil;": "\u0145", "Ncy;": "\u041d", "NegativeMediumSpace;": "\u200b",
    "NegativeThickSpace;": "\u200b", "NegativeThinSpace;": "\u200b", "NegativeVeryThinSpace;": "\u200b", "NestedGreaterGreater;": "\u226b",
    "NestedLessLess;": "\u226a", "NewLine;": "\n", "Nfr;": "\ud835\udd11", "NoBreak;": "\u2060",
    "NonBreakingSpace;": "\u00a0", "Nopf;": "\u2115", "Not;": "\u2aec", "NotCongruent;": "\u2262",
    "NotCupCap;": "\u226d", "NotDoubleVerticalBar;": "\u2226", "NotElement;": "\u2209", "NotEqual;": "\u2260",
    "NotEqualTilde;": "\u2242\u0338", "NotExists;": "\u2204", "NotGreater;": "\u226f", "NotGreaterEqual;": "\u2271",
    "NotGreaterFullEqual;": "\u2267\u0338", "NotGreaterGreater;": "\u226b\u0338", "NotGreaterLess;": "\u2279", "NotGreaterSlantEqual;": "\u2a7e\u0338",
    "NotGreaterTilde;": "\u2275", "NotHumpDownHump;": "\u224e\u0338", "NotHumpEqual;": "\u224f\u0338", "NotLeftTriangle;": "\u22ea",
    "NotLeftTriangleBar;": "\u29cf\u0338", "NotLeftTriangleEqual;": "\u22ec", "NotLess;": "\u226e", "NotLessEqual;": "\u2270",
    "NotLessGreater;": "\u2278", "NotLessLess;": "\u226a\u0338", "NotLessSlantEqual;": "\u2a7d\u0338", "NotLessTilde;": "\u2274",
    "NotNestedGreaterGreater;": "\u2aa2\u0338", "NotNestedLessLess;": "\u2aa1\u0338", "NotPrecedes;": "\u2280", "NotPrecedesEqual;": "\u2aaf\u0338",
    "NotPrecedesSlantEqual;": "\u22e0", "NotReverseElement;": "\u220c", "NotRightTriangle;": "\u22eb", "NotRightTriangleBar;": "\u29d0\u0338",
    "NotRightTriangleEqual;": "\u22ed", "NotSquareSubset;": "\u228f\u0338", "NotSquareSubsetEqual;": "\u22e2", "NotSquareSuperset;": "\u2290\u0338",
    "NotSquareSupersetEqual;": "\u22e3", "NotSubset;": "\u2282\u20d2", "NotSubsetEqual;": "\u2288", "NotSucceeds;": "\u2281",
    "NotSucceedsEqual;": "\u2ab0\u0338", "NotSucceedsSlantEqual;": "\u22e1", "NotSucceedsTilde;": "\u227f\u0338", "NotSuperset;": "\u2283\u20d2",
    "NotSupersetEqual;": "\u2289", "NotTilde;": "\u2241", "NotTildeEqual;": "\u2244", "NotTildeFullEqual;": "\u2247",
    "NotTildeTilde;": "\u2249", "NotVerticalBar;": "\u2224", "Nscr;": "\ud835\udca9", "Ntilde": "\u00d1",
    "Ntilde;": "\u00d1", "Nu;": "\u039d", "OElig;": "\u0152", "Oacute": "\u00d3",
    "Oacute;": "\u00d3", "Ocirc": "\u00d4", "Ocirc;": "\u00d4", "Ocy;": "\u041e",
    "Odblac;": "\u0150", "Ofr;": "\ud835\udd12", "Ograve": "\u00d2", "Ograve;": "\u00d2",
    "Omacr;": "\u014c", "Omega;": "\u03a9", "Omicron;": "\u039f", "Oopf;": "\ud835\udd46",
    "OpenCurlyDoubleQuote;": "\u201c", "OpenCurlyQuote;": "\u2018", "Or;": "\u2a54", "Oscr;": "\ud835\udcaa",
    "Oslash": "\u00d8", "Oslash;": "\u00d8", "Otilde": "\u00d5", "Otilde;": "\u00d5",
    "Otimes;": "\u2a37", "Ouml": "\u00d6", "Ouml;": "\u00d6", "OverBar;": "\u203e",
    "OverBrace;": "\u23de", "OverBracket;": "\u23b4", "OverParenthesis;": "\u23dc", "PartialD;": "\u2202",
    "Pcy;": "\u041f", "Pfr;": "\ud835\udd13", "Phi;": "\u03a6", "Pi;": "\u03a0",
    "PlusMinus;": "\u00b1", "Poincareplane;": "\u210c", "Popf;": "\u2119", "Pr;": "\u2abb",
    "Precedes;": "\u227a", "PrecedesEqual;": "\u2aaf", "PrecedesSlantEqual;": "\u227c", "PrecedesTilde;": "\u227e",
    "Prime;": "\u2033", "Product;": "\u220f", "Proportion;": "\u2237", "Proportional;": "\u221d",
    "Pscr;": "\ud835\udcab", "Psi;": "\u03a8", "QUOT": "\"", "QUOT;": "\"",
    "Qfr;": "\ud835\udd14", "Qopf;": "\u211a", "Qscr;": "\ud835\udcac", "RBarr;": "\u2910",
    "REG": "\u00ae", "REG;": "\u00ae", "Racute;": "\u0154", "Rang;": "\u27eb",
    "Rarr;": "\u21a0", "Rarrtl;": "\u2916", "Rcaron;": "\u0158", "Rcedil;": "\u0156",
    "Rcy;": "\u0420", "Re;": "\u211c", "ReverseElement;": "\u220b", "ReverseEquilibrium;": "\u21cb",
    "ReverseUpEquilibrium;": "\u296f", "Rfr;": "\u211c", "Rho;": "\u03a1", "RightAngleBracket;": "\u27e9",
    "RightArrow;": "\u2192", "RightArrowBar;": "\u21e5", "RightArrowLeftArrow;": "\u21c4", "RightCeiling;": "\u2309",
    "RightDoubleBracket;": "\u27e7", "RightDownTeeVector;": "\u295d", "RightDownVector;": "\u21c2", "RightDownVectorBar;": "\u2955",
    "RightFloor;": "\u230b", "RightTee;": "\u22a2", "RightTeeArrow;": "\u21a6", "RightTeeVector;": "\u295b",
    "RightTriangle;": "\u22b3", "RightTriangleBar;": "\u29d0", "RightTriangleEqual;": "\u22b5", "RightUpDownVector;": "\u294f",
    "RightUpTeeVector;": "\u295c", "RightUpVector;": "\u21be", "RightUpVectorBar;": "\u2954", "RightVector;": "\u21c0",
    "RightVectorBar;": "\u2953", "Rightarrow;": "\u21d2", "Ropf;": "\u211d", "RoundImplies;": "\u2970",
    "Rrightarrow;": "\u21db", "Rscr;": "\u211b", "Rsh;": "\u21b1", "RuleDelayed;": "\u29f4",
    "SHCHcy;": "\u0429", "SHcy;": "\u0428", "SOFTcy;": "\u042c", "Sacute;": "\u015a",
    "Sc;": "\u2abc", "Scaron;": "\u0160", "Scedil;": "\u015e", "Scirc;": "\u015c",
    "Scy;": "\u0421", "Sfr;": "\ud835\udd16", "ShortDownArrow;": "\u2193", "ShortLeftArrow;": "\u2190",
    "ShortRightArrow;": "\u2192", "ShortUpArrow;": "\u2191", "Sigma;": "\u03a3", "SmallCircle;": "\u2218",
    "Sopf;": "\ud835\udd4a", "Sqrt;": "\u221a", "Square;": "\u25a1", "SquareIntersection;": "\u2293",
    "SquareSubset;": "\u228f", "SquareSubsetEqual;": "\u2291", "SquareSuperset;": "\u2290", "SquareSupersetEqual;": "\u2292",
    "SquareUnion;": "\u2294", "Sscr;": "\ud835\udcae", "Star;": "\u22c6", "Sub;": "\u22d0",
    "Subset;": "\u22d0", "SubsetEqual;": "\u2286", "Succeeds;": "\u227b", "SucceedsEqual;": "\u2ab0",
    "SucceedsSlantEqual;": "\u227d", "SucceedsTilde;": "\u227f", "SuchThat;": "\u220b", "Sum;": "\u2211",
    "Sup;": "\u22d1", "Superset;": "\u2283", "SupersetEqual;": "\u2287", "Supset;": "\u22d1",
    "THORN": "\u00de", "THORN;": "\u00de", "TRADE;": "\u2122", "TSHcy;": "\u040b",
    "TScy;": "\u0426", "Tab;": "\t", "Tau;": "\u03a4", "Tcaron;": "\u0164",
    "Tcedil;": "\u0162", "Tcy;": "\u0422", "Tfr;": "\ud835\udd17", "Therefore;": "\u2234",
    "Theta;": "\u0398", "ThickSpace;": "\u205f\u200a", "ThinSpace;": "\u2009", "Tilde;": "\u223c",
    "TildeEqual;": "\u2243", "TildeFullEqual;": "\u2245", "TildeTilde;": "\u2248", "Topf;": "\ud835\udd4b",
    "TripleDot;": "\u20db", "Tscr;": "\ud835\udcaf", "Tstrok;": "\u0166", "Uacute": "\u00da",
    "Uacute;": "\u00da", "Uarr;": "\u219f", "Uarrocir;": "\u2949", "Ubrcy;": "\u040e",
    "Ubreve;": "\u016c", "Ucirc": "\u00db", "Ucirc;": "\u00db", "Ucy;": "\u0423",
    "Udblac;": "\u0170", "Ufr;": "\ud835\udd18", "Ugrave": "\u00d9", "Ugrave;": "\u00d9",
    "Umacr;": "\u016a", "UnderBar;": "_", "UnderBrace;": "\u23df", "UnderBracket;": "\u23b5",
    "UnderParenthesis;": "\u23dd", "Union;": "\u22c3", "UnionPlus;": "\u228e", "Uogon;": "\u0172",
    "Uopf;": "\ud835\udd4c", "UpArrow;": "\u2191", "UpArrowBar;": "\u2912", "UpArrowDownArrow;": "\u21c5",
    "UpDownArrow;": "\u2195", "UpEquilibrium;": "\u296e", "UpTee;": "\u22a5", "UpTeeArrow;": "\u21a5",
    "Uparrow;": "\u21d1", "Updownarrow;": "\u21d5", "UpperLeftArrow;": "\u2196", "UpperRightArrow;": "\u2197",
    "Upsi;": "\u03d2", "Upsilon;": "\u03a5", "Uring;": "\u016e", "Uscr;": "\ud835\udcb0",
    "Utilde;": "\u0168", "Uuml": "\u00dc", "Uuml;": "\u00dc", "VDash;": "\u22ab",
    "Vbar;": "\u2aeb", "Vcy;": "\u0412", "Vdash;": "\u22a9", "Vdashl;": "\u2ae6",
    "Vee;": "\u22c1", "Verbar;": "\u2016", "Vert;": "\u2016", "VerticalBar;": "\u2223",
    "VerticalLine;": "|", "VerticalSeparator;": "\u2758", "VerticalTilde;": "\u2240", "VeryThinSpace;": "\u200a",
    "Vfr;": "\ud835\udd19", "Vopf;": "\ud835\udd4d", "Vscr;": "\ud835\udcb1", "Vvdash;": "\u22aa",
    "Wcirc;": "\u0174", "Wedge;": "\u22c0", "Wfr;": "\ud835\udd1a", "Wopf;": "\ud835\udd4e",
    "Wscr;": "\ud835\udcb2", "Xfr;": "\ud835\udd1b", "Xi;": "\u039e", "Xopf;": "\ud835\udd4f",
    "Xscr;": "\ud835\udcb3", "YAcy;": "\u042f", "YIcy;": "\u0407", "YUcy;": "\u042e",
    "Yacute": "\u00dd", "Yacute;": "\u00dd", "Ycirc;": "\u0176", "Ycy;": "\u042b",
    "Yfr;": "\ud835\udd1c", "Yopf;": "\ud835\udd50", "Yscr;": "\ud835\udcb4", "Yuml;": "\u0178",
    "ZHcy;": "\u0416", "Zacute;": "\u0179", "Zcaron;": "\u017d", "Zcy;": "\u0417",
    "Zdot;": "\u017b", "ZeroWidthSpace;": "\u200b", "Zeta;": "\u0396", "Zfr;": "\u2128",
    "Zopf;": "\u2124", "Zscr;": "\ud835\udcb5", "aacute": "\u00e1", "aacute;": "\u00e1",
    "abreve;": "\u0103", "ac;": "\u223e", "acE;": "\u223e\u0333", "acd;": "\u223f",
    "acirc": "\u00e2", "acirc;": "\u00e2", "acute": "\u00b4", "acute;": "\u00b4",
    "acy;": "\u0430", "aelig": "\u00e6", "aelig;": "\u00e6", "af;": "\u2061",
    "afr;": "\ud835\udd1e", "agrave": "\u00e0", "agrave;": "\u00e0", "alefsym;": "\u2135",
    "aleph;": "\u2135", "alpha;": "\u03b1", "amacr;": "\u0101", "amalg;": "\u2a3f",
    "amp": "&", "amp;": "&", "and;": "\u2227", "andand;": "\u2a55",
    "andd;": "\u2a5c", "andslope;": "\u2a58", "andv;": "\u2a5a", "ang;": "\u2220",
    "ange;": "\u29a4", "angle;": "\u2220", "angmsd;": "\u2221", "angmsdaa;": "\u29a8",
    "angmsdab;": "\u29a9", "angmsdac;": "\u29aa", "angmsdad;": "\u29ab", "angmsdae;": "\u29ac",
    "angmsdaf;": "\u29ad", "angmsdag;": "\u29ae", "angmsdah;": "\u29af", "angrt;": "\u221f",
    "angrtvb;": "\u22be", "angrtvbd;": "\u299d", "angsph;": "\u2222", "angst;": "\u00c5",
    "angzarr;": "\u237c", "aogon;": "\u0105", "aopf;": "\ud835\udd52", "ap;": "\u2248",
    "apE;": "\u2a70", "apacir;": "\u2a6f", "ape;": "\u224a", "apid;": "\u224b",
    "apos;": "'", "approx;": "\u2248", "approxeq;": "\u224a", "aring": "\u00e5",
    "aring;": "\u00e5", "ascr;": "\ud835\udcb6", "ast;": "*", "asymp;": "\u2248",
    "asympeq;": "\u224d", "atilde": "\u00e3", "atilde;": "\u00e3", "auml": "\u00e4",
    "auml;": "\u00e4", "awconint;": "\u2233", "awint;": "\u2a11", "bNot;": "\u2aed",
    "backcong;": "\u224c", "backepsilon;": "\u03f6", "backprime;": "\u2035", "backsim;": "\u223d",
    "backsimeq;": "\u22cd", "barvee;": "\u22bd", "barwed;": "\u2305", "barwedge;": "\u2305",
    "bbrk;": "\u23b5", "bbrktbrk;": "\u23b6", "bcong;": "\u224c", "bcy;": "\u0431",
    "bdquo;": "\u201e", "becaus;": "\u2235", "because;": "\u2235", "bemptyv;": "\u29b0",
    "bepsi;": "\u03f6", "bernou;": "\u212c", "beta;": "\u03b2", "beth;": "\u2136",
    "between;": "\u226c", "bfr;": "\ud835\udd1f", "bigcap;": "\u22c2", "bigcirc;": "\u25ef",
    "bigcup;": "\u22c3", "bigodot;": "\u2a00", "bigoplus;": "\u2a01", "bigotimes;": "\u2a02",
    "bigsqcup;": "\u2a06", "bigstar;": "\u2605", "bigtriangledown;": "\u25bd", "bigtriangleup;": "\u25b3",
    "biguplus;": "\u2a04", "bigvee;": "\u22c1", "bigwedge;": "\u22c0", "bkarow;": "\u290d",
    "blacklozenge;": "\u29eb", "blacksquare;": "\u25aa", "blacktriangle;": "\u25b4", "blacktriangledown;": "\u25be",
    "blacktriangleleft;": "\u25c2", "blacktriangleright;": "\u25b8", "blank;": "\u2423", "blk12;": "\u2592",
    "blk14;": "\u2591", "blk34;": "\u2593", "block;": "\u2588", "bne;": "=\u20e5",
    "bnequiv;": "\u2261\u20e5", "bnot;": "\u2310", "bopf;": "\ud835\udd53", "bot;": "\u22a5",
    "bottom;": "\u22a5", "bowtie;": "\u22c8", "boxDL;": "\u2557", "boxDR;": "\u2554",
    "boxDl;": "\u2556", "boxDr;": "\u2553", "boxH;": "\u2550", "boxHD;": "\u2566",
    "boxHU;": "\u2569", "boxHd;": "\u2564", "boxHu;": "\u2567", "boxUL;": "\u255d",
    "boxUR;": "\u255a", "boxUl;": "\u255c", "boxUr;": "\u2559", "boxV;": "\u2551",
    "boxVH;": "\u256c", "boxVL;": "\u2563", "boxVR;": "\u2560", "boxVh;": "\u256b",
    "boxVl;": "\u2562", "boxVr;": "\u255f", "boxbox;": "\u29c9", "boxdL;": "\u2555",
    "boxdR;": "\u2552", "boxdl;": "\u2510", "boxdr;": "\u250c", "boxh;": "\u2500",
    "boxhD;": "\u2565", "boxhU;": "\u2568", "boxhd;": "\u252c", "boxhu;": "\u2534",
    "boxminus;": "\u229f", "boxplus;": "\u229e", "boxtimes;": "\u22a0", "boxuL;": "\u255b",
    "boxuR;": "\u2558", "boxul;": "\u2518", "boxur;": "\u2514", "boxv;": "\u2502",
    "boxvH;": "\u256a", "boxvL;": "\u2561", "boxvR;": "\u255e", "boxvh;": "\u253c",
    "boxvl;": "\u2524", "boxvr;": "\u251c", "bprime;": "\u2035", "breve;": "\u02d8",
    "brvbar": "\u00a6", "brvbar;": "\u00a6", "bscr;": "\ud835\udcb7", "bsemi;": "\u204f",
    "bsim;": "\u223d", "bsime;": "\u22cd", "bsol;": "\\", "bsolb;": "\u29c5",
    "bsolhsub;": "\u27c8", "bull;": "\u2022", "bullet;": "\u2022", "bump;": "\u224e",
    "bumpE;": "\u2aae", "bumpe;": "\u224f", "bumpeq;": "\u224f", "cacute;": "\u0107",
    "cap;": "\u2229", "capand;": "\u2a44", "capbrcup;": "\u2a49", "capcap;": "\u2a4b",
    "capcup;": "\u2a47", "capdot;": "\u2a40", "caps;": "\u2229\ufe00", "caret;": "\u2041",
    "caron;": "\u02c7", "ccaps;": "\u2a4d", "ccaron;": "\u010d", "ccedil": "\u00e7",
    "ccedil;": "\u00e7", "ccirc;": "\u0109", "ccups;": "\u2a4c", "ccupssm;": "\u2a50",
    "cdot;": "\u010b", "cedil": "\u00b8", "cedil;": "\u00b8", "cemptyv;": "\u29b2",
    "cent": "\u00a2", "cent;": "\u00a2", "centerdot;": "\u00b7", "cfr;": "\ud835\udd20",
    "chcy;": "\u0447", "check;": "\u2713", "checkmark;": "\u2713", "chi;": "\u03c7",
    "cir;": "\u25cb", "cirE;": "\u29c3", "circ;": "\u02c6", "circeq;": "\u2257",
    "circlearrowleft;": "\u21ba", "circlearrowright;": "\u21bb", "circledR;": "\u00ae", "circledS;": "\u24c8",
    "circledast;": "\u229b", "circledcirc;": "\u229a", "circleddash;": "\u229d", "cire;": "\u2257",
    "cirfnint;": "\u2a10", "cirmid;": "\u2aef", "cirscir;": "\u29c2", "clubs;": "\u2663",
    "clubsuit;": "\u2663", "colon;": ":", "colone;": "\u2254", "coloneq;": "\u2254",
    "comma;": ",", "commat;": "@", "comp;": "\u2201", "compfn;": "\u2218",
    "complement;": "\u2201", "complexes;": "\u2102", "cong;": "\u2245", "congdot;": "\u2a6d",
    "conint;": "\u222e", "copf;": "\ud835\udd54", "coprod;": "\u2210", "copy": "\u00a9",
    "copy;": "\u00a9", "copysr;": "\u2117", "crarr;": "\u21b5", "cross;": "\u2717",
    "cscr;": "\ud835\udcb8", "csub;": "\u2acf", "csube;": "\u2ad1", "csup;": "\u2ad0",
    "csupe;": "\u2ad2", "ctdot;": "\u22ef", "cudarrl;": "\u2938", "cudarrr;": "\u2935",
    "cuepr;": "\u22de", "cuesc;": "\u22df", "cularr;": "\u21b6", "cularrp;": "\u293d",
    "cup;": "\u222a", "cupbrcap;": "\u2a48", "cupcap;": "\u2a46", "cupcup;": "\u2a4a",
    "cupdot;": "\u228d", "cupor;": "\u2a45", "cups;": "\u222a\ufe00", "curarr;": "\u21b7",
    "curarrm;": "\u293c", "curlyeqprec;": "\u22de", "curlyeqsucc;": "\u22df", "curlyvee;": "\u22ce",
    "curlywedge;": "\u22cf", "curren": "\u00a4", "curren;": "\u00a4", "curvearrowleft;": "\u21b6",
    "curvearrowright;": "\u21b7", "cuvee;": "\u22ce", "cuwed;": "\u22cf", "cwconint;": "\u2232",
    "cwint;": "\u2231", "cylcty;": "\u232d", "dArr;": "\u21d3", "dHar;": "\u2965",
    "dagger;": "\u2020", "daleth;": "\u2138", "darr;": "\u2193", "dash;": "\u2010",
    "dashv;": "\u22a3", "dbkarow;": "\u290f", "dblac;": "\u02dd", "dcaron;": "\u010f",
    "dcy;": "\u0434", "dd;": "\u2146", "ddagger;": "\u2021", "ddarr;": "\u21ca",
    "ddotseq;": "\u2a77", "deg": "\u00b0", "deg;": "\u00b0", "delta;": "\u03b4",
    "demptyv;": "\u29b1", "dfisht;": "\u297f", "dfr;": "\ud835\udd21", "dharl;": "\u21c3",
    "dharr;": "\u21c2", "diam;": "\u22c4", "diamond;": "\u22c4", "diamondsuit;": "\u2666",
    "diams;": "\u2666", "die;": "\u00a8", "digamma;": "\u03dd", "disin;": "\u22f2",
    "div;": "\u00f7", "divide": "\u00f7", "divide;": "\u00f7", "divideontimes;": "\u22c7",
    "divonx;": "\u22c7", "djcy;": "\u0452", "dlcorn;": "\u231e", "dlcrop;": "\u230d",
    "dollar;": "$", "dopf;": "\ud835\udd55", "dot;": "\u02d9", "doteq;": "\u2250",
    "doteqdot;": "\u2251", "dotminus;": "\u2238", "dotplus;": "\u2214", "dotsquare;": "\u22a1",
    "doublebarwedge;": "\u2306", "downarrow;": "\u2193", "downdownarrows;": "\u21ca", "downharpoonleft;": "\u21c3",
    "downharpoonright;": "\u21c2", "drbkarow;": "\u2910", "drcorn;": "\u231f", "drcrop;": "\u230c",
    "dscr;": "\ud835\udcb9", "dscy;": "\u0455", "dsol;": "\u29f6", "dstrok;": "\u0111",
    "dtdot;": "\u22f1", "dtri;": "\u25bf", "dtrif;": "\u25be", "duarr;": "\u21f5",
    "duhar;": "\u296f", "dwangle;": "\u29a6", "dzcy;": "\u045f", "dzigrarr;": "\u27ff",
    "eDDot;": "\u2a77", "eDot;": "\u2251", "eacute": "\u00e9", "eacute;": "\u00e9",
    "easter;": "\u2a6e", "ecaron;": "\u011b", "ecir;": "\u2256", "ecirc": "\u00ea",
    "ecirc;": "\u00ea", "ecolon;": "\u2255", "ecy;": "\u044d", "edot;": "\u0117",
    "ee;": "\u2147", "efDot;": "\u2252", "efr;": "\ud835\udd22", "eg;": "\u2a9a",
    "egrave": "\u00e8", "egrave;": "\u00e8", "egs;": "\u2a96", "egsdot;": "\u2a98",
    "el;": "\u2a99", "elinters;": "\u23e7", "ell;": "\u2113", "els;": "\u2a95",
    "elsdot;": "\u2a97", "emacr;": "\u0113", "empty;": "\u2205", "emptyset;": "\u2205",
    "emptyv;": "\u2205", "emsp13;": "\u2004", "emsp14;": "\u2005", "emsp;": "\u2003",
    "eng;": "\u014b", "ensp;": "\u2002", "eogon;": "\u0119", "eopf;": "\ud835\udd56",
    "epar;": "\u22d5", "eparsl;": "\u29e3", "eplus;": "\u2a71", "epsi;": "\u03b5",
    "epsilon;": "\u03b5", "epsiv;": "\u03f5", "eqcirc;": "\u2256", "eqcolon;": "\u2255",
    "eqsim;": "\u2242", "eqslantgtr;": "\u2a96", "eqslantless;": "\u2a95", "equals;": "=",
    "equest;": "\u225f", "equiv;": "\u2261", "equivDD;": "\u2a78", "eqvparsl;": "\u29e5",
    "erDot;": "\u2253", "erarr;": "\u2971", "escr;": "\u212f", "esdot;": "\u2250",
    "esim;": "\u2242", "eta;": "\u03b7", "eth": "\u00f0", "eth;": "\u00f0",
    "euml": "\u00eb", "euml;": "\u00eb", "euro;": "\u20ac", "excl;": "!",
    "exist;": "\u2203", "expectation;": "\u2130", "exponentiale;": "\u2147", "fallingdotseq;": "\u2252",
    "fcy;": "\u0444", "female;": "\u2640", "ffilig;": "\ufb03", "fflig;": "\ufb00",
    "ffllig;": "\ufb04", "ffr;": "\ud835\udd23", "filig;": "\ufb01", "fjlig;": "fj",
    "flat;": "\u266d", "fllig;": "\ufb02", "fltns;": "\u25b1", "fnof;": "\u0192",
    "fopf;": "\ud835\udd57", "forall;": "\u2200", "fork;": "\u22d4", "forkv;": "\u2ad9",
    "fpartint;": "\u2a0d", "frac12": "\u00bd", "frac12;": "\u00bd", "frac13;": "\u2153",
    "frac14": "\u00bc", "frac14;": "\u00bc", "frac15;": "\u2155", "frac16;": "\u2159",
    "frac18;": "\u215b", "frac23;": "\u2154", "frac25;": "\u2156", "frac34": "\u00be",
    "frac34;": "\u00be", "frac35;": "\u2157", "frac38;": "\u215c", "frac45;": "\u2158",
    "frac56;": "\u215a", "frac58;": "\u215d", "frac78;": "\u215e", "frasl;": "\u2044",
    "frown;": "\u2322", "fscr;": "\ud835\udcbb", "gE;": "\u2267", "gEl;": "\u2a8c",
    "gacute;": "\u01f5", "gamma;": "\u03b3", "gammad;": "\u03dd", "gap;": "\u2a86",
    "gbreve;": "\u011f", "gcirc;": "\u011d", "gcy;": "\u0433", "gdot;": "\u0121",
    "ge;": "\u2265", "gel;": "\u22db", "geq;": "\u2265", "geqq;": "\u2267",
    "geqslant;": "\u2a7e", "ges;": "\u2a7e", "gescc;": "\u2aa9", "gesdot;": "\u2a80",
    "gesdoto;": "\u2a82", "gesdotol;": "\u2a84", "gesl;": "\u22db\ufe00", "gesles;": "\u2a94",
    "gfr;": "\ud835\udd24", "gg;": "\u226b", "ggg;": "\u22d9", "gimel;": "\u2137",
    "gjcy;": "\u0453", "gl;": "\u2277", "glE;": "\u2a92", "gla;": "\u2aa5",
    "glj;": "\u2aa4", "gnE;": "\u2269", "gnap;": "\u2a8a", "gnapprox;": "\u2a8a",
    "gne;": "\u2a88", "gneq;": "\u2a88", "gneqq;": "\u2269", "gnsim;": "\u22e7",
    "gopf;": "\ud835\udd58", "grave;": "`", "gscr;": "\u210a", "gsim;": "\u2273",
    "gsime;": "\u2a8e", "gsiml;": "\u2a90", "gt": ">", "gt;": ">",
    "gtcc;": "\u2aa7", "gtcir;": "\u2a7a", "gtdot;": "\u22d7", "gtlPar;": "\u2995",
    "gtquest;": "\u2a7c", "gtrapprox;": "\u2a86", "gtrarr;": "\u2978", "gtrdot;": "\u22d7",
    "gtreqless;": "\u22db", "gtreqqless;": "\u2a8c", "gtrless;": "\u2277", "gtrsim;": "\u2273",
    "gvertneqq;": "\u2269\ufe00", "gvnE;": "\u2269\ufe00", "hArr;": "\u21d4", "hairsp;": "\u200a",
    "half;": "\u00bd", "hamilt;": "\u210b", "hardcy;": "\u044a", "harr;": "\u2194",
    "harrcir;": "\u2948", "harrw;": "\u21ad", "hbar;": "\u210f", "hcirc;": "\u0125",
    "hearts;": "\u2665", "heartsuit;": "\u2665", "hellip;": "\u2026", "hercon;": "\u22b9",
    "hfr;": "\ud835\udd25", "hksearow;": "\u2925", "hkswarow;": "\u2926", "hoarr;": "\u21ff",
    "homtht;": "\u223b", "hookleftarrow;": "\u21a9", "hookrightarrow;": "\u21aa", "hopf;": "\ud835\udd59",
    "horbar;": "\u2015", "hscr;": "\ud835\udcbd", "hslash;": "\u210f", "hstrok;": "\u0127",
    "hybull;": "\u2043", "hyphen;": "\u2010", "iacute": "\u00ed", "iacute;": "\u00ed",
    "ic;": "\u2063", "icirc": "\u00ee", "icirc;": "\u00ee", "icy;": "\u0438",
    "iecy;": "\u0435", "iexcl": "\u00a1", "iexcl;": "\u00a1", "iff;": "\u21d4",
    "ifr;": "\ud835\udd26", "igrave": "\u00ec", "igrave;": "\u00ec", "ii;": "\u2148",
    "iiiint;": "\u2a0c", "iiint;": "\u222d", "iinfin;": "\u29dc", "iiota;": "\u2129",
    "ijlig;": "\u0133", "imacr;": "\u012b", "image;": "\u2111", "imagline;": "\u2110",
    "imagpart;": "\u2111", "imath;": "\u0131", "imof;": "\u22b7", "imped;": "\u01b5",
    "in;": "\u2208", "incare;": "\u2105", "infin;": "\u221e", "infintie;": "\u29dd",
    "inodot;": "\u0131", "int;": "\u222b", "intcal;": "\u22ba", "integers;": "\u2124",
    "intercal;": "\u22ba", "intlarhk;": "\u2a17", "intprod;": "\u2a3c", "iocy;": "\u0451",
    "iogon;": "\u012f", "iopf;": "\ud835\udd5a", "iota;": "\u03b9", "iprod;": "\u2a3c",
    "iquest": "\u00bf", "iquest;": "\u00bf", "iscr;": "\ud835\udcbe", "isin;": "\u2208",
    "isinE;": "\u22f9", "isindot;": "\u22f5", "isins;": "\u22f4", "isinsv;": "\u22f3",
    "isinv;": "\u2208", "it;": "\u2062", "itilde;": "\u0129", "iukcy;": "\u0456",
    "iuml": "\u00ef", "iuml;": "\u00ef", "jcirc;": "\u0135", "jcy;": "\u0439",
    "jfr;": "\ud835\udd27", "jmath;": "\u0237", "jopf;": "\ud835\udd5b", "jscr;": "\ud835\udcbf",
    "jsercy;": "\u0458", "jukcy;": "\u0454", "kappa;": "\u03ba", "kappav;": "\u03f0",
    "kcedil;": "\u0137", "kcy;": "\u043a", "kfr;": "\ud835\udd28", "kgreen;": "\u0138",
    "khcy;": "\u0445", "kjcy;": "\u045c", "kopf;": "\ud835\udd5c", "kscr;": "\ud835\udcc0",
    "lAarr;": "\u21da", "lArr;": "\u21d0", "lAtail;": "\u291b", "lBarr;": "\u290e",
    "lE;": "\u2266", "lEg;": "\u2a8b", "lHar;": "\u2962", "lacute;": "\u013a",
    "laemptyv;": "\u29b4", "lagran;": "\u2112", "lambda;": "\u03bb", "lang;": "\u27e8",
    "langd;": "\u2991", "langle;": "\u27e8", "lap;": "\u2a85", "laquo": "\u00ab",
    "laquo;": "\u00ab", "larr;": "\u2190", "larrb;": "\u21e4", "larrbfs;": "\u291f",
    "larrfs;": "\u291d", "larrhk;": "\u21a9", "larrlp;": "\u21ab", "larrpl;": "\u2939",
    "larrsim;": "\u2973", "larrtl;": "\u21a2", "lat;": "\u2aab", "latail;": "\u2919",
    "late;": "\u2aad", "lates;": "\u2aad\ufe00", "lbarr;": "\u290c", "lbbrk;": "\u2772",
    "lbrace;": "{", "lbrack;": "[", "lbrke;": "\u298b", "lbrksld;": "\u298f",
    "lbrkslu;": "\u298d", "lcaron;": "\u013e", "lcedil;": "\u013c", "lceil;": "\u2308",
    "lcub;": "{", "lcy;": "\u043b", "ldca;": "\u2936", "ldquo;": "\u201c",
    "ldquor;": "\u201e", "ldrdhar;": "\u2967", "ldrushar;": "\u294b", "ldsh;": "\u21b2",
    "le;": "\u2264", "leftarrow;": "\u2190", "leftarrowtail;": "\u21a2", "leftharpoondown;": "\u21bd",
    "leftharpoonup;": "\u21bc", "leftleftarrows;": "\u21c7", "leftrightarrow;": "\u2194", "leftrightarrows;": "\u21c6",
    "leftrightharpoons;": "\u21cb", "leftrightsquigarrow;": "\u21ad", "leftthreetimes;": "\u22cb", "leg;": "\u22da",
    "leq;": "\u2264", "leqq;": "\u2266", "leqslant;": "\u2a7d", "les;": "\u2a7d",
    "lescc;": "\u2aa8", "lesdot;": "\u2a7f", "lesdoto;": "\u2a81", "lesdotor;": "\u2a83",
    "lesg;": "\u22da\ufe00", "lesges;": "\u2a93", "lessapprox;": "\u2a85", "lessdot;": "\u22d6",
    "lesseqgtr;": "\u22da", "lesseqqgtr;": "\u2a8b", "lessgtr;": "\u2276", "lesssim;": "\u2272",
    "lfisht;": "\u297c", "lfloor;": "\u230a", "lfr;": "\ud835\udd29", "lg;": "\u2276",
    "lgE;": "\u2a91", "lhard;": "\u21bd", "lharu;": "\u21bc", "lharul;": "\u296a",
    "lhblk;": "\u2584", "ljcy;": "\u0459", "ll;": "\u226a", "llarr;": "\u21c7",
    "llcorner;": "\u231e", "llhard;": "\u296b", "lltri;": "\u25fa", "lmidot;": "\u0140",
    "lmoust;": "\u23b0", "lmoustache;": "\u23b0", "lnE;": "\u2268", "lnap;": "\u2a89",
    "lnapprox;": "\u2a89", "lne;": "\u2a87", "lneq;": "\u2a87", "lneqq;": "\u2268",
    "lnsim;": "\u22e6", "loang;": "\u27ec", "loarr;": "\u21fd", "lobrk;": "\u27e6",
    "longleftarrow;": "\u27f5", "longleftrightarrow;": "\u27f7", "longmapsto;": "\u27fc", "longrightarrow;": "\u27f6",
    "looparrowleft;": "\u21ab", "looparrowright;": "\u21ac", "lopar;": "\u2985", "lopf;": "\ud835\udd5d",
    "loplus;": "\u2a2d", "lotimes;": "\u2a34", "lowast;": "\u2217", "lowbar;": "_",
    "loz;": "\u25ca", "lozenge;": "\u25ca", "lozf;": "\u29eb", "lpar;": "(",
    "lparlt;": "\u2993", "lrarr;": "\u21c6", "lrcorner;": "\u231f", "lrhar;": "\u21cb",
    "lrhard;": "\u296d", "lrm;": "\u200e", "lrtri;": "\u22bf", "lsaquo;": "\u2039",
    "lscr;": "\ud835\udcc1", "lsh;": "\u21b0", "lsim;": "\u2272", "lsime;": "\u2a8d",
    "lsimg;": "\u2a8f", "lsqb;": "[", "lsquo;": "\u2018", "lsquor;": "\u201a",
    "lstrok;": "\u0142", "lt": "<", "lt;": "<", "ltcc;": "\u2aa6",
    "ltcir;": "\u2a79", "ltdot;": "\u22d6", "lthree;": "\u22cb", "ltimes;": "\u22c9",
    "ltlarr;": "\u2976", "ltquest;": "\u2a7b", "ltrPar;": "\u2996", "ltri;": "\u25c3",
    "ltrie;": "\u22b4", "ltrif;": "\u25c2", "lurdshar;": "\u294a", "luruhar;": "\u2966",
    "lvertneqq;": "\u2268\ufe00", "lvnE;": "\u2268\ufe00", "mDDot;": "\u223a", "macr": "\u00af",
    "macr;": "\u00af", "male;": "\u2642", "malt;": "\u2720", "maltese;": "\u2720",
    "map;": "\u21a6", "mapsto;": "\u21a6", "mapstodown;": "\u21a7", "mapstoleft;": "\u21a4",
    "mapstoup;": "\u21a5", "marker;": "\u25ae", "mcomma;": "\u2a29", "mcy;": "\u043c",
    "mdash;": "\u2014", "measuredangle;": "\u2221", "mfr;": "\ud835\udd2a", "mho;": "\u2127",
    "micro": "\u00b5", "micro;": "\u00b5", "mid;": "\u2223", "midast;": "*",
    "midcir;": "\u2af0", "middot": "\u00b7", "middot;": "\u00b7", "minus;": "\u2212",
    "minusb;": "\u229f", "minusd;": "\u2238", "minusdu;": "\u2a2a", "mlcp;": "\u2adb",
    "mldr;": "\u2026", "mnplus;": "\u2213", "models;": "\u22a7", "mopf;": "\ud835\udd5e",
    "mp;": "\u2213", "mscr;": "\ud835\udcc2", "mstpos;": "\u223e", "mu;": "\u03bc",
    "multimap;": "\u22b8", "mumap;": "\u22b8", "nGg;": "\u22d9\u0338", "nGt;": "\u226b\u20d2",
    "nGtv;": "\u226b\u0338", "nLeftarrow;": "\u21cd", "nLeftrightarrow;": "\u21ce", "nLl;": "\u22d8\u0338",
    "nLt;": "\u226a\u20d2", "nLtv;": "\u226a\u0338", "nRightarrow;": "\u21cf", "nVDash;": "\u22af",
    "nVdash;": "\u22ae", "nabla;": "\u2207", "nacute;": "\u0144", "nang;": "\u2220\u20d2",
    "nap;": "\u2249", "napE;": "\u2a70\u0338", "napid;": "\u224b\u0338", "napos;": "\u0149",
    "napprox;": "\u2249", "natur;": "\u266e", "natural;": "\u266e", "naturals;": "\u2115",
    "nbsp": "\u00a0", "nbsp;": "\u00a0", "nbump;": "\u224e\u0338", "nbumpe;": "\u224f\u0338",
    "ncap;": "\u2a43", "ncaron;": "\u0148", "ncedil;": "\u0146", "ncong;": "\u2247",
    "ncongdot;": "\u2a6d\u0338", "ncup;": "\u2a42", "ncy;": "\u043d", "ndash;": "\u2013",
    "ne;": "\u2260", "neArr;": "\u21d7", "nearhk;": "\u2924", "nearr;": "\u2197",
    "nearrow;": "\u2197", "nedot;": "\u2250\u0338", "nequiv;": "\u2262", "nesear;": "\u2928",
    "nesim;": "\u2242\u0338", "nexist;": "\u2204", "nexists;": "\u2204", "nfr;": "\ud835\udd2b",
    "ngE;": "\u2267\u0338", "nge;": "\u2271", "ngeq;": "\u2271", "ngeqq;": "\u2267\u0338",
    "ngeqslant;": "\u2a7e\u0338", "nges;": "\u2a7e\u0338", "ngsim;": "\u2275", "ngt;": "\u226f",
    "ngtr;": "\u226f", "nhArr;": "\u21ce", "nharr;": "\u21ae", "nhpar;": "\u2af2",
    "ni;": "\u220b", "nis;": "\u22fc", "nisd;": "\u22fa", "niv;": "\u220b",
    "njcy;": "\u045a", "nlArr;": "\u21cd", "nlE;": "\u2266\u0338", "nlarr;": "\u219a",
    "nldr;": "\u2025", "nle;": "\u2270", "nleftarrow;": "\u219a", "nleftrightarrow;": "\u21ae",
    "nleq;": "\u2270", "nleqq;": "\u2266\u0338", "nleqslant;": "\u2a7d\u0338", "nles;": "\u2a7d\u0338",
    "nless;": "\u226e", "nlsim;": "\u2274", "nlt;": "\u226e", "nltri;": "\u22ea",
    "nltrie;": "\u22ec", "nmid;": "\u2224", "nopf;": "\ud835\udd5f", "not": "\u00ac",
    "not;": "\u00ac", "notin;": "\u2209", "notinE;": "\u22f9\u0338", "notindot;": "\u22f5\u0338",
    "notinva;": "\u2209", "notinvb;": "\u22f7", "notinvc;": "\u22f6", "notni;": "\u220c",
    "notniva;": "\u220c", "notnivb;": "\u22fe", "notnivc;": "\u22fd", "npar;": "\u2226",
    "nparallel;": "\u2226", "nparsl;": "\u2afd\u20e5", "npart;": "\u2202\u0338", "npolint;": "\u2a14",
    "npr;": "\u2280", "nprcue;": "\u22e0", "npre;": "\u2aaf\u0338", "nprec;": "\u2280",
    "npreceq;": "\u2aaf\u0338", "nrArr;": "\u21cf", "nrarr;": "\u219b", "nrarrc;": "\u2933\u0338",
    "nrarrw;": "\u219d\u0338", "nrightarrow;": "\u219b", "nrtri;": "\u22eb", "nrtrie;": "\u22ed",
    "nsc;": "\u2281", "nsccue;": "\u22e1", "nsce;": "\u2ab0\u0338", "nscr;": "\ud835\udcc3",
    "nshortmid;": "\u2224", "nshortparallel;": "\u2226", "nsim;": "\u2241", "nsime;": "\u2244",
    "nsimeq;": "\u2244", "nsmid;": "\u2224", "nspar;": "\u2226", "nsqsube;": "\u22e2",
    "nsqsupe;": "\u22e3", "nsub;": "\u2284", "nsubE;": "\u2ac5\u0338", "nsube;": "\u2288",
    "nsubset;": "\u2282\u20d2", "nsubseteq;": "\u2288", "nsubseteqq;": "\u2ac5\u0338", "nsucc;": "\u2281",
    "nsucceq;": "\u2ab0\u0338", "nsup;": "\u2285", "nsupE;": "\u2ac6\u0338", "nsupe;": "\u2289",
    "nsupset;": "\u2283\u20d2", "nsupseteq;": "\u2289", "nsupseteqq;": "\u2ac6\u0338", "ntgl;": "\u2279",
    "ntilde": "\u00f1", "ntilde;": "\u00f1", "ntlg;": "\u2278", "ntriangleleft;": "\u22ea",
    "ntrianglelefteq;": "\u22ec", "ntriangleright;": "\u22eb", "ntrianglerighteq;": "\u22ed", "nu;": "\u03bd",
    "num;": "#", "numero;": "\u2116", "numsp;": "\u2007", "nvDash;": "\u22ad",
    "nvHarr;": "\u2904", "nvap;": "\u224d\u20d2", "nvdash;": "\u22ac", "nvge;": "\u2265\u20d2",
    "nvgt;": ">\u20d2", "nvinfin;": "\u29de", "nvlArr;": "\u2902", "nvle;": "\u2264\u20d2",
    "nvlt;": "<\u20d2", "nvltrie;": "\u22b4\u20d2", "nvrArr;": "\u2903", "nvrtrie;": "\u22b5\u20d2",
    "nvsim;": "\u223c\u20d2", "nwArr;": "\u21d6", "nwarhk;": "\u2923", "nwarr;": "\u2196",
    "nwarrow;": "\u2196", "nwnear;": "\u2927", "oS;": "\u24c8", "oacute": "\u00f3",
    "oacute;": "\u00f3", "oast;": "\u229b", "ocir;": "\u229a", "ocirc": "\u00f4",
    "ocirc;": "\u00f4", "ocy;": "\u043e", "odash;": "\u229d", "odblac;": "\u0151",
    "odiv;": "\u2a38", "odot;": "\u2299", "odsold;": "\u29bc", "oelig;": "\u0153",
    "ofcir;": "\u29bf", "ofr;": "\ud835\udd2c", "ogon;": "\u02db", "ograve": "\u00f2",
    "ograve;": "\u00f2", "ogt;": "\u29c1", "ohbar;": "\u29b5", "ohm;": "\u03a9",
    "oint;": "\u222e", "olarr;": "\u21ba", "olcir;": "\u29be", "olcross;": "\u29bb",
    "oline;": "\u203e", "olt;": "\u29c0", "omacr;": "\u014d", "omega;": "\u03c9",
    "omicron;": "\u03bf", "omid;": "\u29b6", "ominus;": "\u2296", "oopf;": "\ud835\udd60",
    "opar;": "\u29b7", "operp;": "\u29b9", "oplus;": "\u2295", "or;": "\u2228",
    "orarr;": "\u21bb", "ord;": "\u2a5d", "order;": "\u2134", "orderof;": "\u2134",
    "ordf": "\u00aa", "ordf;": "\u00aa", "ordm": "\u00ba", "ordm;": "\u00ba",
    "origof;": "\u22b6", "oror;": "\u2a56", "orslope;": "\u2a57", "orv;": "\u2a5b",
    "oscr;": "\u2134", "oslash": "\u00f8", "oslash;": "\u00f8", "osol;": "\u2298",
    "otilde": "\u00f5", "otilde;": "\u00f5", "otimes;": "\u2297", "otimesas;": "\u2a36",
    "ouml": "\u00f6", "ouml;": "\u00f6", "ovbar;": "\u233d", "par;": "\u2225",
    "para": "\u00b6", "para;": "\u00b6", "parallel;": "\u2225", "parsim;": "\u2af3",
    "parsl;": "\u2afd", "part;": "\u2202", "pcy;": "\u043f", "percnt;": "%",
    "period;": ".", "permil;": "\u2030", "perp;": "\u22a5", "pertenk;": "\u2031",
    "pfr;": "\ud835\udd2d", "phi;": "\u03c6", "phiv;": "\u03d5", "phmmat;": "\u2133",
    "phone;": "\u260e", "pi;": "\u03c0", "pitchfork;": "\u22d4", "piv;": "\u03d6",
    "planck;": "\u210f", "planckh;": "\u210e", "plankv;": "\u210f", "plus;": "+",
    "plusacir;": "\u2a23", "plusb;": "\u229e", "pluscir;": "\u2a22", "plusdo;": "\u2214",
    "plusdu;": "\u2a25", "pluse;": "\u2a72", "plusmn": "\u00b1", "plusmn;": "\u00b1",
    "plussim;": "\u2a26", "plustwo;": "\u2a27", "pm;": "\u00b1", "pointint;": "\u2a15",
    "popf;": "\ud835\udd61", "pound": "\u00a3", "pound;": "\u00a3", "pr;": "\u227a",
    "prE;": "\u2ab3", "prap;": "\u2ab7", "prcue;": "\u227c", "pre;": "\u2aaf",
    "prec;": "\u227a", "precapprox;": "\u2ab7", "preccurlyeq;": "\u227c", "preceq;": "\u2aaf",
    "precnapprox;": "\u2ab9", "precneqq;": "\u2ab5", "precnsim;": "\u22e8", "precsim;": "\u227e",
    "prime;": "\u2032", "primes;": "\u2119", "prnE;": "\u2ab5", "prnap;": "\u2ab9",
    "prnsim;": "\u22e8", "prod;": "\u220f", "profalar;": "\u232e", "profline;": "\u2312",
    "profsurf;": "\u2313", "prop;": "\u221d", "propto;": "\u221d", "prsim;": "\u227e",
    "prurel;": "\u22b0", "pscr;": "\ud835\udcc5", "psi;": "\u03c8", "puncsp;": "\u2008",
    "qfr;": "\ud835\udd2e", "qint;": "\u2a0c", "qopf;": "\ud835\udd62", "qprime;": "\u2057",
    "qscr;": "\ud835\udcc6", "quaternions;": "\u210d", "quatint;": "\u2a16", "quest;": "?",
    "questeq;": "\u225f", "quot": "\"", "quot;": "\"", "rAarr;": "\u21db",
    "rArr;": "\u21d2", "rAtail;": "\u291c", "rBarr;": "\u290f", "rHar;": "\u2964",
    "race;": "\u223d\u0331", "racute;": "\u0155", "radic;": "\u221a", "raemptyv;": "\u29b3",
    "rang;": "\u27e9", "rangd;": "\u2992", "range;": "\u29a5", "rangle;": "\u27e9",
    "raquo": "\u00bb", "raquo;": "\u00bb", "rarr;": "\u2192", "rarrap;": "\u2975",
    "rarrb;": "\u21e5", "rarrbfs;": "\u2920", "rarrc;": "\u2933", "rarrfs;": "\u291e",
    "rarrhk;": "\u21aa", "rarrlp;": "\u21ac", "rarrpl;": "\u2945", "rarrsim;": "\u2974",
    "rarrtl;": "\u21a3", "rarrw;": "\u219d", "ratail;": "\u291a", "ratio;": "\u2236",
    "rationals;": "\u211a", "rbarr;": "\u290d", "rbbrk;": "\u2773", "rbrace;": "}",
    "rbrack;": "]", "rbrke;": "\u298c", "rbrksld;": "\u298e", "rbrkslu;": "\u2990",
    "rcaron;": "\u0159", "rcedil;": "\u0157", "rceil;": "\u2309", "rcub;": "}",
    "rcy;": "\u0440", "rdca;": "\u2937", "rdldhar;": "\u2969", "rdquo;": "\u201d",
    "rdquor;": "\u201d", "rdsh;": "\u21b3", "real;": "\u211c", "realine;": "\u211b",
    "realpart;": "\u211c", "reals;": "\u211d", "rect;": "\u25ad", "reg": "\u00ae",
    "reg;": "\u00ae", "rfisht;": "\u297d", "rfloor;": "\u230b", "rfr;": "\ud835\udd2f",
    "rhard;": "\u21c1", "rharu;": "\u21c0", "rharul;": "\u296c", "rho;": "\u03c1",
    "rhov;": "\u03f1", "rightarrow;": "\u2192", "rightarrowtail;": "\u21a3", "rightharpoondown;": "\u21c1",
    "rightharpoonup;": "\u21c0", "rightleftarrows;": "\u21c4", "rightleftharpoons;": "\u21cc", "rightrightarrows;": "\u21c9",
    "rightsquigarrow;": "\u219d", "rightthreetimes;": "\u22cc", "ring;": "\u02da", "risingdotseq;": "\u2253",
    "rlarr;": "\u21c4", "rlhar;": "\u21cc", "rlm;": "\u200f", "rmoust;": "\u23b1",
    "rmoustache;": "\u23b1", "rnmid;": "\u2aee", "roang;": "\u27ed", "roarr;": "\u21fe",
    "robrk;": "\u27e7", "ropar;": "\u2986", "ropf;": "\ud835\udd63", "roplus;": "\u2a2e",
    "rotimes;": "\u2a35", "rpar;": ")", "rpargt;": "\u2994", "rppolint;": "\u2a12",
    "rrarr;": "\u21c9", "rsaquo;": "\u203a", "rscr;": "\ud835\udcc7", "rsh;": "\u21b1",
    "rsqb;": "]", "rsquo;": "\u2019", "rsquor;": "\u2019", "rthree;": "\u22cc",
    "rtimes;": "\u22ca", "rtri;": "\u25b9", "rtrie;": "\u22b5", "rtrif;": "\u25b8",
    "rtriltri;": "\u29ce", "ruluhar;": "\u2968", "rx;": "\u211e", "sacute;": "\u015b",
    "sbquo;": "\u201a", "sc;": "\u227b", "scE;": "\u2ab4", "scap;": "\u2ab8",
    "scaron;": "\u0161", "sccue;": "\u227d", "sce;": "\u2ab0", "scedil;": "\u015f",
    "scirc;": "\u015d", "scnE;": "\u2ab6", "scnap;": "\u2aba", "scnsim;": "\u22e9",
    "scpolint;": "\u2a13", "scsim;": "\u227f", "scy;": "\u0441", "sdot;": "\u22c5",
    "sdotb;": "\u22a1", "sdote;": "\u2a66", "seArr;": "\u21d8", "searhk;": "\u2925",
    "searr;": "\u2198", "searrow;": "\u2198", "sect": "\u00a7", "sect;": "\u00a7",
    "semi;": ";", "seswar;": "\u2929", "setminus;": "\u2216", "setmn;": "\u2216",
    "sext;": "\u2736", "sfr;": "\ud835\udd30", "sfrown;": "\u2322", "sharp;": "\u266f",
    "shchcy;": "\u0449", "shcy;": "\u0448", "shortmid;": "\u2223", "shortparallel;": "\u2225",
    "shy": "\u00ad", "shy;": "\u00ad", "sigma;": "\u03c3", "sigmaf;": "\u03c2",
    "sigmav;": "\u03c2", "sim;": "\u223c", "simdot;": "\u2a6a", "sime;": "\u2243",
    "simeq;": "\u2243", "simg;": "\u2a9e", "simgE;": "\u2aa0", "siml;": "\u2a9d",
    "simlE;": "\u2a9f", "simne;": "\u2246", "simplus;": "\u2a24", "simrarr;": "\u2972",
    "slarr;": "\u2190", "smallsetminus;": "\u2216", "smashp;": "\u2a33", "smeparsl;": "\u29e4",
    "smid;": "\u2223", "smile;": "\u2323", "smt;": "\u2aaa", "smte;": "\u2aac",
    "smtes;": "\u2aac\ufe00", "softcy;": "\u044c", "sol;": "/", "solb;": "\u29c4",
    "solbar;": "\u233f", "sopf;": "\ud835\udd64", "spades;": "\u2660", "spadesuit;": "\u2660",
    "spar;": "\u2225", "sqcap;": "\u2293", "sqcaps;": "\u2293\ufe00", "sqcup;": "\u2294",
    "sqcups;": "\u2294\ufe00", "sqsub;": "\u228f", "sqsube;": "\u2291", "sqsubset;": "\u228f",
    "sqsubseteq;": "\u2291", "sqsup;": "\u2290", "sqsupe;": "\u2292", "sqsupset;": "\u2290",
    "sqsupseteq;": "\u2292", "squ;": "\u25a1", "square;": "\u25a1", "squarf;": "\u25aa",
    "squf;": "\u25aa", "srarr;": "\u2192", "sscr;": "\ud835\udcc8", "ssetmn;": "\u2216",
    "ssmile;": "\u2323", "sstarf;": "\u22c6", "star;": "\u2606", "starf;": "\u2605",
    "straightepsilon;": "\u03f5", "straightphi;": "\u03d5", "strns;": "\u00af", "sub;": "\u2282",
    "subE;": "\u2ac5", "subdot;": "\u2abd", "sube;": "\u2286", "subedot;": "\u2ac3",
    "submult;": "\u2ac1", "subnE;": "\u2acb", "subne;": "\u228a", "subplus;": "\u2abf",
    "subrarr;": "\u2979", "subset;": "\u2282", "subseteq;": "\u2286", "subseteqq;": "\u2ac5",
    "subsetneq;": "\u228a", "subsetneqq;": "\u2acb", "subsim;": "\u2ac7", "subsub;": "\u2ad5",
    "subsup;": "\u2ad3", "succ;": "\u227b", "succapprox;": "\u2ab8", "succcurlyeq;": "\u227d",
    "succeq;": "\u2ab0", "succnapprox;": "\u2aba", "succneqq;": "\u2ab6", "succnsim;": "\u22e9",
    "succsim;": "\u227f", "sum;": "\u2211", "sung;": "\u266a", "sup1": "\u00b9",
    "sup1;": "\u00b9", "sup2": "\u00b2", "sup2;": "\u00b2", "sup3": "\u00b3",
    "sup3;": "\u00b3", "sup;": "\u2283", "supE;": "\u2ac6", "supdot;": "\u2abe",
    "supdsub;": "\u2ad8", "supe;": "\u2287", "supedot;": "\u2ac4", "suphsol;": "\u27c9",
    "suphsub;": "\u2ad7", "suplarr;": "\u297b", "supmult;": "\u2ac2", "supnE;": "\u2acc",
    "supne;": "\u228b", "supplus;": "\u2ac0", "supset;": "\u2283", "supseteq;": "\u2287",
    "supseteqq;": "\u2ac6", "supsetneq;": "\u228b", "supsetneqq;": "\u2acc", "supsim;": "\u2ac8",
    "supsub;": "\u2ad4", "supsup;": "\u2ad6", "swArr;": "\u21d9", "swarhk;": "\u2926",
    "swarr;": "\u2199", "swarrow;": "\u2199", "swnwar;": "\u292a", "szlig": "\u00df",
    "szlig;": "\u00df", "target;": "\u2316", "tau;": "\u03c4", "tbrk;": "\u23b4",
    "tcaron;": "\u0165", "tcedil;": "\u0163", "tcy;": "\u0442", "tdot;": "\u20db",
    "telrec;": "\u2315", "tfr;": "\ud835\udd31", "there4;": "\u2234", "therefore;": "\u2234",
    "theta;": "\u03b8", "thetasym;": "\u03d1", "thetav;": "\u03d1", "thickapprox;": "\u2248",
    "thicksim;": "\u223c", "thinsp;": "\u2009", "thkap;": "\u2248", "thksim;": "\u223c",
    "thorn": "\u00fe", "thorn;": "\u00fe", "tilde;": "\u02dc", "times": "\u00d7",
    "times;": "\u00d7", "timesb;": "\u22a0", "timesbar;": "\u2a31", "timesd;": "\u2a30",
    "tint;": "\u222d", "toea;": "\u2928", "top;": "\u22a4", "topbot;": "\u2336",
    "topcir;": "\u2af1", "topf;": "\ud835\udd65", "topfork;": "\u2ada", "tosa;": "\u2929",
    "tprime;": "\u2034", "trade;": "\u2122", "triangle;": "\u25b5", "triangledown;": "\u25bf",
    "triangleleft;": "\u25c3", "trianglelefteq;": "\u22b4", "triangleq;": "\u225c", "triangleright;": "\u25b9",
    "trianglerighteq;": "\u22b5", "tridot;": "\u25ec", "trie;": "\u225c", "triminus;": "\u2a3a",
    "triplus;": "\u2a39", "trisb;": "\u29cd", "tritime;": "\u2a3b", "trpezium;": "\u23e2",
    "tscr;": "\ud835\udcc9", "tscy;": "\u0446", "tshcy;": "\u045b", "tstrok;": "\u0167",
    "twixt;": "\u226c", "twoheadleftarrow;": "\u219e", "twoheadrightarrow;": "\u21a0", "uArr;": "\u21d1",
    "uHar;": "\u2963", "uacute": "\u00fa", "uacute;": "\u00fa", "uarr;": "\u2191",
    "ubrcy;": "\u045e", "ubreve;": "\u016d", "ucirc": "\u00fb", "ucirc;": "\u00fb",
    "ucy;": "\u0443", "udarr;": "\u21c5", "udblac;": "\u0171", "udhar;": "\u296e",
    "ufisht;": "\u297e", "ufr;": "\ud835\udd32", "ugrave": "\u00f9", "ugrave;": "\u00f9",
    "uharl;": "\u21bf", "uharr;": "\u21be", "uhblk;": "\u2580", "ulcorn;": "\u231c",
    "ulcorner;": "\u231c", "ulcrop;": "\u230f", "ultri;": "\u25f8", "umacr;": "\u016b",
    "uml": "\u00a8", "uml;": "\u00a8", "uogon;": "\u0173", "uopf;": "\ud835\udd66",
    "uparrow;": "\u2191", "updownarrow;": "\u2195", "upharpoonleft;": "\u21bf", "upharpoonright;": "\u21be",
    "uplus;": "\u228e", "upsi;": "\u03c5", "upsih;": "\u03d2", "upsilon;": "\u03c5",
    "upuparrows;": "\u21c8", "urcorn;": "\u231d", "urcorner;": "\u231d", "urcrop;": "\u230e",
    "uring;": "\u016f", "urtri;": "\u25f9", "uscr;": "\ud835\udcca", "utdot;": "\u22f0",
    "utilde;": "\u0169", "utri;": "\u25b5", "utrif;": "\u25b4", "uuarr;": "\u21c8",
    "uuml": "\u00fc", "uuml;": "\u00fc", "uwangle;": "\u29a7", "vArr;": "\u21d5",
    "vBar;": "\u2ae8", "vBarv;": "\u2ae9", "vDash;": "\u22a8", "vangrt;": "\u299c",
    "varepsilon;": "\u03f5", "varkappa;": "\u03f0", "varnothing;": "\u2205", "varphi;": "\u03d5",
    "varpi;": "\u03d6", "varpropto;": "\u221d", "varr;": "\u2195", "varrho;": "\u03f1",
    "varsigma;": "\u03c2", "varsubsetneq;": "\u228a\ufe00", "varsubsetneqq;": "\u2acb\ufe00", "varsupsetneq;": "\u228b\ufe00",
    "varsupsetneqq;": "\u2acc\ufe00", "vartheta;": "\u03d1", "vartriangleleft;": "\u22b2", "vartriangleright;": "\u22b3",
    "vcy;": "\u0432", "vdash;": "\u22a2", "vee;": "\u2228", "veebar;": "\u22bb",
    "veeeq;": "\u225a", "vellip;": "\u22ee", "verbar;": "|", "vert;": "|",
    "vfr;": "\ud835\udd33", "vltri;": "\u22b2", "vnsub;": "\u2282\u20d2", "vnsup;": "\u2283\u20d2",
    "vopf;": "\ud835\udd67", "vprop;": "\u221d", "vrtri;": "\u22b3", "vscr;": "\ud835\udccb",
    "vsubnE;": "\u2acb\ufe00", "vsubne;": "\u228a\ufe00", "vsupnE;": "\u2acc\ufe00", "vsupne;": "\u228b\ufe00",
    "vzigzag;": "\u299a", "wcirc;": "\u0175", "wedbar;": "\u2a5f", "wedge;": "\u2227",
    "wedgeq;": "\u2259", "weierp;": "\u2118", "wfr;": "\ud835\udd34", "wopf;": "\ud835\udd68",
    "wp;": "\u2118", "wr;": "\u2240", "wreath;": "\u2240", "wscr;": "\ud835\udccc",
    "xcap;": "\u22c2", "xcirc;": "\u25ef", "xcup;": "\u22c3", "xdtri;": "\u25bd",
    "xfr;": "\ud835\udd35", "xhArr;": "\u27fa", "xharr;": "\u27f7", "xi;": "\u03be",
    "xlArr;": "\u27f8", "xlarr;": "\u27f5", "xmap;": "\u27fc", "xnis;": "\u22fb",
    "xodot;": "\u2a00", "xopf;": "\ud835\udd69", "xoplus;": "\u2a01", "xotime;": "\u2a02",
    "xrArr;": "\u27f9", "xrarr;": "\u27f6", "xscr;": "\ud835\udccd", "xsqcup;": "\u2a06",
    "xuplus;": "\u2a04", "xutri;": "\u25b3", "xvee;": "\u22c1", "xwedge;": "\u22c0",
    "yacute": "\u00fd", "yacute;": "\u00fd", "yacy;": "\u044f", "ycirc;": "\u0177",
    "ycy;": "\u044b", "yen": "\u00a5", "yen;": "\u00a5", "yfr;": "\ud835\udd36",
    "yicy;": "\u0457", "yopf;": "\ud835\udd6a", "yscr;": "\ud835\udcce", "yucy;": "\u044e",
    "yuml": "\u00ff", "yuml;": "\u00ff", "zacute;": "\u017a", "zcaron;": "\u017e",
    "zcy;": "\u0437", "zdot;": "\u017c", "zeetrf;": "\u2128", "zeta;": "\u03b6",
    "zfr;": "\ud835\udd37", "zhcy;": "\u0436", "zigrarr;": "\u21dd", "zopf;": "\ud835\udd6b",
    "zscr;": "\ud835\udccf", "zwj;": "\u200d", "zwnj;": "\u200c",
  };
  const numericReferences = {
    "0": "\ufffd", "13": "\r", "128": "\u20ac", "129": "\u0081",
    "130": "\u201a", "131": "\u0192", "132": "\u201e", "133": "\u2026",
    "134": "\u2020", "135": "\u2021", "136": "\u02c6", "137": "\u2030",
    "138": "\u0160", "139": "\u2039", "140": "\u0152", "141": "\u008d",
    "142": "\u017d", "143": "\u008f", "144": "\u0090", "145": "\u2018",
    "146": "\u2019", "147": "\u201c", "148": "\u201d", "149": "\u2022",
    "150": "\u2013", "151": "\u2014", "152": "\u02dc", "153": "\u2122",
    "154": "\u0161", "155": "\u203a", "156": "\u0153", "157": "\u009d",
    "158": "\u017e", "159": "\u0178",
  };
  const invalidCodepoints = new Set([1, 2, 3, 4, 5, 6, 7, 8, 11, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 127, 128, 129, 130, 131, 132, 133, 134, 135, 136, 137, 138, 139, 140, 141, 142, 143, 144, 145, 146, 147, 148, 149, 150, 151, 152, 153, 154, 155, 156, 157, 158, 159, 64976, 64977, 64978, 64979, 64980, 64981, 64982, 64983, 64984, 64985, 64986, 64987, 64988, 64989, 64990, 64991, 64992, 64993, 64994, 64995, 64996, 64997, 64998, 64999, 65000, 65001, 65002, 65003, 65004, 65005, 65006, 65007, 65534, 65535, 131070, 131071, 196606, 196607, 262142, 262143, 327678, 327679, 393214, 393215, 458750, 458751, 524286, 524287, 589822, 589823, 655358, 655359, 720894, 720895, 786430, 786431, 851966, 851967, 917502, 917503, 983038, 983039, 1048574, 1048575, 1114110, 1114111]);

  const engine = { ready, request, mediaURL };
  globalThis.EarCraftOffline = engine;
  if (typeof module !== "undefined" && module.exports) module.exports = engine;
})();
