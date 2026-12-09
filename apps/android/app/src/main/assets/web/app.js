"use strict";

const $ = (selector, root = document) => root.querySelector(selector);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key === "on") {
      for (const [event, handler] of Object.entries(value)) node.addEventListener(event, handler);
    } else if (value !== false && value != null) node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((child) => child != null));
  return node;
}

function button(label, action, attrs = {}) {
  return el("button", { type: "button", ...attrs, on: { click: action } }, label);
}

async function api(path, body, method) {
  if (globalThis.EarCraftOffline) return await globalThis.EarCraftOffline.request(path, body, method);
  let options;
  if (body instanceof FormData) options = { method: method || "POST", body };
  else if (body !== undefined) {
    options = { method: method || "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  } else if (method) {
    options = { method };
  }
  const response = await fetch("/api/" + path, options);
  if (response.status === 204) return null;
  const text = await response.text();
  let data = {};
  if (text) {
    try { data = JSON.parse(text); } catch { data = { error: text }; }
  }
  if (!response.ok) throw new Error(data.error || "请求失败（" + response.status + "）");
  return data;
}

const PACKS = {
  l0_actions: "L0 入门包", core_connected: "核心连读弱读包",
  adv_meeting: "高阶多人讨论包", local_imports: "本地导入包",
  real_librispeech_core: "真人多声线 · 核心语流包",
  real_ami_meeting: "真人多人会议 · AMI 真实讨论包",
  real_tatoeba: "真人短句 · Tatoeba CC-BY 包",
};
const STAGES = [
  { key: "stage_1_warmup", title: "开场换人复测", minutes: 3 },
  { key: "stage_2_blind", title: "完整材料盲听", minutes: 5 },
  { key: "stage_3_recovery", title: "只修 1–2 个卡点", minutes: 7 },
  { key: "stage_4_holdout", title: "换人验收", minutes: 5 },
];
const MODES = {
  first_practice: "首次练习", same_clip_recovery: "原句听回来", next_day_transfer: "换人验收",
};
const STAGE_ROLES = { warmup: "开场复测", blind: "盲听", holdout: "换人验收" };
const REASONS = {
  ineligible_mode: "练习模式未纳入严格迁移",
  non_original_speed: "使用了非原速，或缺少原速记录",
  captions_exposed: "已显示字幕",
  hints_exposed: "已揭晓提示",
  incomplete_first_play: "首播未完整结束",
};
const TEXT_STATES = { verified: "已核对", draft: "草稿", missing: "缺失" };
const HINT_TYPES = ["semantic", "acoustic", "evidence_span"];
const HINT_LABELS = ["语义", "声学", "证据窗"];
const SPEEDS = [0.75, 0.85, 1, 1.15];

const state = {
  view: "session", pack: "", packs: [], plan: null, stage: 0, active: {},
  sessionId: "", sessionTask: {}, focus: [], focusCandidates: [],
  catalog: null, stats: null, attempts: [],
  dashboardFilter: "all", expandedAttempts: new Set(),
  timer: { running: true, manualPaused: false, sessionElapsedSec: 0, stageElapsedSec: 0, intervalId: null },
};

function formatClockSec(totalSeconds) {
  const abs = Math.max(0, Math.round(totalSeconds));
  const mins = String(Math.floor(abs / 60)).padStart(2, "0");
  const secs = String(abs % 60).padStart(2, "0");
  return mins + ":" + secs;
}

function speakerDisplayName(speakerId) {
  if (!speakerId) return "";
  return speakerId.replace(/[_-]+/g, " ").replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function speakerGroupKey(speakerId) {
  const norm = String(speakerId || "").toLowerCase();
  return ["alice", "ben", "claire", "david"].includes(norm) ? norm : "other";
}

function notice(message = "", error = false) {
  const node = $("#notice");
  node.textContent = message;
  node.hidden = !message;
  node.dataset.tone = error ? "error" : "";
}

function clock(ms, precise = false) {
  const total = Math.max(0, Math.round(ms || 0));
  const minutes = Math.floor(total / 60000);
  const seconds = String(Math.floor(total / 1000) % 60).padStart(2, "0");
  return minutes + ":" + seconds + (precise ? "." + String(total % 1000).padStart(3, "0") : "");
}

function bounds(span, clip) {
  const start_ms = Math.max(clip.start_ms, Math.min(clip.end_ms, span.start_ms));
  return { start_ms, end_ms: Math.max(start_ms, Math.min(clip.end_ms, span.end_ms)) };
}

function fullWindow(task, clip) {
  return bounds(task?.playback_policy?.window || clip, clip);
}

function mediaURL(ref) {
  if (globalThis.EarCraftOffline) return globalThis.EarCraftOffline.mediaURL(ref);
  return "/media/" + ref.split("/").map(encodeURIComponent).join("/");
}

function contextWindow(span, clip) {
  return bounds({ start_ms: span.start_ms - 1200, end_ms: span.end_ms + 800 }, clip);
}

function spanLabel(span) {
  return clock(span.start_ms, true) + "–" + clock(span.end_ms, true);
}

class AudioPlayer {
  constructor(clip, target, { locked = false, focused = false, markers = [], onUpdate = () => {} } = {}) {
    this.clip = clip;
    this.target = target;
    this.frame = target;
    this.locked = locked;
    this.focused = focused;
    this.onUpdate = onUpdate;
    this.loopEnabled = false;
    this.loopTimer = null;
    this.progressHooks = [];
    this.track = {
      speeds_used: [], play_count: 0, completed_full_first_play: false,
      captions_exposed: false, hints_exposed: false, hints_exposed_count: 0,
      markers_ms: [...markers],
    };
    this.audio = el("audio", { preload: "metadata", playsinline: true, "webkit-playsinline": true, "aria-hidden": "true" });
    this.audio.preservesPitch = true;
    this.audio.mozPreservesPitch = true;
    this.audio.webkitPreservesPitch = true;
    this.playButton = button("播放", () => this.toggle(), { class: "primary" });
    this.markButton = button("标记卡点 M", () => this.mark());
    this.speed = el("select", { "aria-label": "播放速度", on: { change: () => this.setSpeed(Number(this.speed.value)) } },
      SPEEDS.map((rate) => el("option", { value: rate }, rate.toFixed(rate === 1 ? 1 : 2) + "×")));
    this.speed.value = "1";
    this.time = el("span", { class: "clock" });
    this.progress = el("progress", { value: 0, max: 1, "aria-label": "播放进度" });
    this.scrub = el("input", { type: "range", min: 0, max: 1, value: 0, "aria-label": "跳转播放时间",
      on: { input: () => this.seek(Number(this.scrub.value)) } });
    this.pins = el("div", { class: "marker-layer", "aria-hidden": "true" });
    this.markerList = el("div", { class: "toolbar", "aria-label": "已标记的卡点" });
    this.status = el("p", { class: "status-line", role: "status" });
    this.skipBack = button("-3s", () => this.skip(-3000), { "aria-label": "快退 3 秒" });
    this.skipForward = button("+3s", () => this.skip(3000), { "aria-label": "快进 3 秒" });
    this.node = el("div", { class: "player" },
      this.audio, el("div", { class: "player-controls" },
        el("div", { class: "toolbar" }, this.playButton, this.markButton, this.skipBack, this.skipForward, this.speed), this.time),
      el("div", { class: "timeline" }, this.progress, this.scrub, this.pins), this.markerList, this.status);
    this.listen();
    if (clip.asset_ref) this.audio.src = mediaURL(clip.asset_ref);
    else this.say("这段素材没有关联的音频。");
    this.update();
    this.renderMarkers();
  }

  listen() {
    this.audio.addEventListener("loadedmetadata", () => {
      if (this.disposed || this.pendingPositionMs == null) return;
      const targetMs = this.pendingPositionMs;
      this.pendingPositionMs = null;
      this.allowedSeek = targetMs;
      this.audio.currentTime = targetMs / 1000;
    });
    this.audio.addEventListener("playing", () => {
      if (!this.run || this.disposed) return;
      if (!this.run.counted) {
        this.run.counted = true;
        this.track.play_count += 1;
      }
      this.recordRate();
      this.claimMediaSession();
      this.update();
      cancelAnimationFrame(this.animation);
      const tick = () => {
        this.checkEnd();
        if (!this.audio.paused && !this.disposed) this.animation = requestAnimationFrame(tick);
      };
      this.animation = requestAnimationFrame(tick);
    });
    this.audio.addEventListener("pause", () => {
      cancelAnimationFrame(this.animation);
      this.emitProgress();
      this.update();
    });
    this.audio.addEventListener("timeupdate", () => {
      this.emitProgress();
      this.checkEnd();
    });
    this.audio.addEventListener("ended", () => {
      this.emitProgress();
      if (this.run && !this.run.done) this.finish(this.now() + 25 >= this.run.window.end_ms);
    });
    this.audio.addEventListener("seeking", () => {
      if (this.run && (!Number.isFinite(this.allowedSeek) || Math.abs(this.now() - this.allowedSeek) > 40)) this.run.intact = false;
    });
    this.audio.addEventListener("seeked", () => {
      this.allowedSeek = NaN;
      this.emitProgress();
    });
    this.audio.addEventListener("ratechange", () => {
      if (!this.audio.paused && this.run) this.recordRate();
      if (this.speedLocked() && this.audio.playbackRate !== 1) {
        if (this.run) this.run.intact = false;
        this.audio.playbackRate = 1;
      }
    });
    this.audio.addEventListener("error", () => {
      if (this.disposed) return;
      this.say("媒体加载失败，或浏览器不支持此格式。");
      this.failed = true;
      this.update();
    });
  }

  claimMediaSession() {
    if (!("mediaSession" in navigator)) return;
    AudioPlayer.mediaOwner = this;
    try {
      if ("MediaMetadata" in window) navigator.mediaSession.metadata = new MediaMetadata({
        title: this.clip.title || "EarCraft 精听", artist: "EarCraft 1.0",
      });
      for (const action of ["play", "pause", "seekbackward", "seekforward", "seekto", "previoustrack", "nexttrack", "stop"]) {
        const handler = this.locked ? null : action === "play" ? () => {
          if (!this.disposed && this.audio.paused) this.toggle();
        } : action === "pause" ? () => this.audio.pause() : null;
        navigator.mediaSession.setActionHandler(action, handler);
      }
    } catch { /* 部分浏览器仅支持部分媒体动作。 */ }
  }

  skip(delta) {
    if (this.locked || this.focused) return;
    this.seek(Math.max(this.frame.start_ms, Math.min(this.frame.end_ms, this.now() + delta)));
  }

  say(message) { this.status.textContent = message; }
  usable() { return Boolean(this.clip.asset_ref) && !this.failed; }
  now() { return Math.round(this.audio.currentTime * 1000); }

  recordRate() {
    const rate = this.audio.playbackRate;
    if (!this.track.speeds_used.includes(rate)) this.track.speeds_used.push(rate);
  }

  speedLocked() { return this.locked || Boolean(this.run?.fixedRate && !this.run.done); }

  setSpeed(rate) {
    this.audio.playbackRate = this.speedLocked() ? 1 : rate;
    this.speed.value = String(this.audio.playbackRate);
  }

  position(ms) {
    this.allowedSeek = ms;
    if (this.audio.readyState >= 1) {
      this.pendingPositionMs = null;
      this.audio.currentTime = ms / 1000;
    } else {
      this.pendingPositionMs = ms > 0 ? ms : null;
    }
  }

  seek(ms) {
    if (this.locked || this.focused || this.pending) return;
    if (this.run) this.run.intact = false;
    else this.cued = true;
    this.position(ms);
    this.update();
  }

  registerProgressHook(fn) {
    this.progressHooks.push(fn);
  }

  emitProgress() {
    if (this.disposed) return;
    for (const fn of this.progressHooks) fn(this.now(), !this.audio.paused);
  }

  clearLoopTimer() {
    if (this.loopTimer !== null) {
      clearTimeout(this.loopTimer);
      this.loopTimer = null;
    }
  }

  start(span = this.target, { speed, exact = false, fixedRate = false, loop = false, onComplete } = {}) {
    if (this.disposed || this.pending || !this.usable() || (this.locked && this.run)) return;
    const window = bounds(span, this.clip);
    if (window.end_ms <= window.start_ms) return this.say("该时间窗没有可播放的音频。");
    this.clearLoopTimer();
    this.audio.pause();
    this.frame = this.focused || exact ? window : this.target;
    const canUseCue = !exact && !this.focused && !this.locked && this.cued;
    const start = canUseCue ? Math.min(this.now(), window.end_ms - 1) : window.start_ms;
    this.cued = false;
    this.pendingPositionMs = null;
    this.run = { window, onComplete, fixedRate, loop, intact: start === window.start_ms, counted: false, done: false };
    if (speed !== undefined || this.speedLocked()) this.setSpeed(speed ?? 1);
    this.position(start);
    this.renderMarkers();
    this.resume();
  }

  async resume() {
    if (this.pending || this.disposed) return;
    const run = this.run;
    this.pending = true;
    this.update();
    try {
      await this.audio.play();
      if (this.disposed) return;
      if (!run.done) this.say("正在播放");
    } catch (error) {
      if (!this.disposed && error.name !== "AbortError") this.say(error.name === "NotAllowedError" ? "请点击「播放」继续音频" : "无法播放，请检查本地媒体后重试。");
    } finally {
      this.pending = false;
      if (!this.disposed) this.update();
    }
  }

  checkEnd() {
    if (this.disposed) return;
    if (this.run && !this.run.done && this.run.counted && !this.audio.seeking &&
        this.now() >= this.run.window.end_ms) this.finish(true);
    else this.updateTime();
  }

  finish(atEnd) {
    const run = this.run;
    if (!run || run.done) return;
    run.done = true;
    this.audio.pause();
    const full = run.window.start_ms === this.target.start_ms && run.window.end_ms === this.target.end_ms;
    if (this.track.play_count === 1 && run.counted && run.intact && full && atEnd) {
      this.track.completed_full_first_play = true;
    }
    this.say(atEnd ? "已播完当前时间窗。" : "音频提前结束，未覆盖目标时间窗。");
    this.update();
    if (run.counted && atEnd && run.intact) run.onComplete?.();
    if (!this.disposed && atEnd && run.loop && this.loopEnabled && !run.fixedRate) {
      this.clearLoopTimer();
      this.loopTimer = setTimeout(() => {
        this.loopTimer = null;
        if (!this.disposed && this.loopEnabled) {
          this.start(run.window, { exact: true, loop: true, speed: this.audio.playbackRate });
        }
      }, 450);
    }
  }

  toggle() {
    if (this.pending || !this.usable()) return;
    this.clearLoopTimer();
    if (!this.audio.paused) {
      this.audio.pause();
      this.say("已暂停，可从原处继续。");
    } else if (this.run && !this.run.done) {
      this.resume();
    } else if (this.locked && this.run) {
      this.say("该阶段仅允许首播一次，完成答题后可以查看证据。");
    } else if (this.focused) {
      if (this.run) this.start(this.run.window, {
        exact: true, fixedRate: this.run.fixedRate, onComplete: this.run.onComplete,
      });
      else this.say("请先选择卡点并重播上下文。");
    } else {
      this.start();
    }
  }

  mark() {
    if (!this.run?.counted || !this.usable()) return this.say("播放后即可标记听不清的位置。");
    const ms = this.now();
    this.track.markers_ms.push(ms);
    this.renderMarkers();
    this.say("已标卡点 " + clock(ms, true));
  }

  renderMarkers() {
    const { start_ms, end_ms } = this.frame;
    const markers = this.track.markers_ms.map((ms, index) => ({ ms, index }));
    this.pins.replaceChildren(...markers.filter(({ ms }) => ms >= start_ms && ms <= end_ms).map(({ ms, index }) => {
      const pin = el("span", { class: "pin", title: clock(ms, true) }, String(index + 1));
      pin.style.left = ((ms - start_ms) / Math.max(1, end_ms - start_ms) * 100) + "%";
      return pin;
    }));
    this.markerList.replaceChildren(...markers.map(({ ms, index }) =>
      el("span", { class: "badge" }, "卡点 " + (index + 1) + " · " + clock(ms, true))));
  }

  updateTime() {
    const { start_ms, end_ms } = this.frame;
    const ms = Math.max(start_ms, Math.min(end_ms, this.now()));
    this.time.textContent = clock(ms, true) + " / " + clock(end_ms, true);
    this.progress.max = Math.max(1, end_ms - start_ms);
    this.progress.value = ms - start_ms;
    this.scrub.min = start_ms;
    this.scrub.max = end_ms;
    this.scrub.value = ms;
  }

  update() {
    if (this.disposed) return;
    this.playButton.textContent = this.audio.paused ? "播放 Space" : "暂停 Space";
    this.playButton.disabled = !this.usable() || this.pending || Boolean(this.locked && this.run?.done);
    this.markButton.disabled = !this.usable() || !this.run?.counted;
    this.speed.disabled = this.speedLocked() || !this.usable();
    this.scrub.disabled = this.locked || this.focused || !this.usable();
    for (const control of [this.skipBack, this.skipForward]) {
      control.hidden = this.locked || this.focused;
      control.disabled = !this.usable() || this.pending;
    }
    this.updateTime();
    this.onUpdate();
  }

  unlock() {
    this.locked = false;
    if (AudioPlayer.mediaOwner === this) this.claimMediaSession();
    this.update();
  }

  dispose() {
    if (AudioPlayer.mediaOwner === this && "mediaSession" in navigator) {
      for (const action of ["play", "pause"]) {
        try { navigator.mediaSession.setActionHandler(action, null); } catch { /* 可选动作 */ }
      }
      navigator.mediaSession.metadata = null;
      AudioPlayer.mediaOwner = null;
    }
    this.disposed = true;
    this.loopEnabled = false;
    this.clearLoopTimer();
    this.progressHooks = [];
    cancelAnimationFrame(this.animation);
    this.audio.pause();
    this.audio.removeAttribute("src");
    this.audio.load();
  }
}


function rightsText(clip) {
  const rights = clip.source_rights;
  if (typeof rights === "string") return rights;
  if (rights?.is_demo === false) {
    return ["真人语料", rights.corpus, rights.license, rights.attribution, rights.note].filter(Boolean).join(" · ");
  }
  return [rights?.is_demo ? "内置演示音频" : "", rights?.license, rights?.note].filter(Boolean).join(" · ");
}

function optionList(options) {
  return Array.isArray(options) ? options : Object.entries(options || {}).map(([id, label]) => ({ id, label }));
}

function questionItems(task) {
  if (task.items.length) return task.items;
  const rubric = task.rubric || {};
  const keys = ["accepted_answers", "answers", "answer", "correct_answer", "correct_option_id", "expected"];
  return keys.some((key) => key in rubric || key in task) ? [{ ...rubric, ...task }] : [];
}

function itemKey(item, index) {
  return String(item.id ?? item.item_id ?? index + 1);
}

function questions(task, onChange) {
  const form = el("form", { class: "questions" });
  const fields = questionItems(task).map((item, index) => {
    const name = "answer-" + index;
    const options = optionList(item.options);
    const field = el("fieldset", {}, el("legend", {}, item.prompt || "第 " + (index + 1) + " 题"));
    if (options.length) {
      const hasActions = options.every((option) => Object.hasOwn(window.EarCraftSVGs, option.id));
      const choices = options.map((option, optionIndex) => {
        const value = option.id ?? option.value ?? option;
        const label = el("label", { class: "choice" },
          el("input", { type: "radio", name, value: optionIndex, required: true }));
        if (hasActions) {
          const art = window.EarCraftSVGs[value];
          label.insertAdjacentHTML("beforeend", art.svg);
          label.append(art.title);
        } else {
          label.append(String(option.label ?? option.text ?? value));
        }
        return label;
      });
      field.append(el("div", { class: "choices" + (hasActions ? " actions" : "") }, choices));
    } else {
      field.append(el("input", { class: "answer", type: "text", name, required: true,
        "aria-label": item.prompt || "填写听到的内容", placeholder: "填写听到的内容",
        lang: "en", autocomplete: "off", autocapitalize: "off", spellcheck: "false" }));
    }
    form.append(field);
    return { field, name, options, key: itemKey(item, index) };
  });
  form.addEventListener("input", onChange);
  return {
    form, fields,
    response() {
      const data = new FormData(form);
      const pairs = fields.map(({ key, name, options }) => {
        const value = data.get(name);
        if (!options.length) return [key, value?.trim()];
        const option = value === null ? undefined : options[Number(value)];
        return [key, option?.id ?? option?.value ?? option];
      });
      return Object.fromEntries(pairs);
    },
  };
}

function evidenceButtons(spans, player, label = "▶") {
  return spans.map((span) => {
    const speakerTag = span.speaker_id ? speakerDisplayName(span.speaker_id) + " · " : "";
    const control = button(label + " " + speakerTag + spanLabel(span), () => {
      for (const peer of control.parentElement?.querySelectorAll("button[data-playing]") || []) {
        delete peer.dataset.playing;
      }
      control.dataset.playing = "true";
      player.start(span, { exact: true, speed: 1, onComplete: () => {
        delete control.dataset.playing;
      } });
    });
    return control;
  });
}

function attemptResult(attempt, player, showEvidence) {
  const reasons = attempt.strict_ineligible_reasons.map((key) => REASONS[key] || key);
  const status = attempt.strict_transfer_eligible ? "计入严格迁移"
    : attempt.mode === "same_clip_recovery" ? "计入原句听回来 · 与严格迁移率分开统计" : "严格迁移排除 · " + reasons.join("、");
  return el("section", { class: "result", "aria-label": "本次评分" },
    el("h3", {}, (attempt.passed ? "达标" : "待复盘") + " · " + percent(attempt.score)),
    el("p", {}, status),
    el("ol", {}, attempt.item_scores.map((item) => el("li", {},
      el("strong", {}, item.passed ? "答对" : "待修复"),
      showEvidence ? " · " + item.expected_display : null,
      showEvidence && item.explanation ? el("p", {}, item.explanation) : null,
      showEvidence ? el("div", { class: "toolbar" }, evidenceButtons(item.evidence_spans, player)) : null))));
}

function nearestTurn(span, clip) {
  const mid = (span.start_ms + span.end_ms) / 2;
  const distance = (turn) => Math.max(turn.start_ms - mid, mid - turn.end_ms, 0);
  return clip.turns.find((turn) => turn.turn_id === span.turn_id)
    || clip.turns.reduce((best, turn) => !best || distance(turn) < distance(best) ? turn : best, null)
    || span;
}

function recoveryFocus(attempt, task, clip) {
  const all = attempt.item_scores.flatMap((item) => item.evidence_spans.map((span) =>
    ({ span, itemId: item.item_id, wrong: !item.passed })));
  const markerFocus = attempt.playback.markers_ms.map((ms) => {
    const point = { start_ms: ms, end_ms: ms };
    const turn = nearestTurn(point, clip);
    const sameTurn = all.filter(({ span }) => span.turn_id === turn.turn_id && turn.turn_id);
    const match = sameTurn.sort((a, b) => {
      const distance = ({ span }) => Math.max(span.start_ms - ms, ms - span.end_ms, 0);
      return distance(a) - distance(b) || Number(b.wrong) - Number(a.wrong);
    })[0];
    return { span: point, evidence: match?.span || turn, itemId: match?.itemId, sentence: turn, ms };
  });
  const wrongFocus = all.filter(({ wrong }) => wrong).map(({ span, itemId }) =>
    ({ span, evidence: span, itemId, sentence: nearestTurn(span, clip) }));
  const unique = new Set();
  return [...markerFocus, ...wrongFocus].filter(({ sentence }) => {
    const key = sentence.turn_id || spanLabel(sentence);
    if (unique.has(key)) return false;
    unique.add(key);
    return true;
  }).map((focus) => ({ ...focus, level: 0, shown: false, clean: false, taskId: task.id }));
}

function recoveryPanel(player, task, focuses, refresh) {
  let selected = 0;
  let looping = false;
  const shown = el("div", { class: "hint-list", hidden: true });
  const guidance = el("p", { class: "status-line" }, "先听卡点上下文。需要时再逐级取提示，最后回听每个卡点所在原句。");
  const tabs = el("div", { class: "toolbar focus-tabs", "aria-label": "聚焦卡点" });
  const loopButton = button("A/B 循环：关", () => {
    looping = !looping;
    player.loopEnabled = looping;
    if (!looping) player.clearLoopTimer();
    loopButton.textContent = "A/B 循环：" + (looping ? "开" : "关");
    loopButton.setAttribute("aria-pressed", String(looping));
  }, { "aria-pressed": "false" });
  const tabButtons = focuses.map((focus, index) => button(
    "卡点 " + (index + 1) + " · " + clock(focus.ms ?? focus.span.start_ms, true), () => {
      if (player.pending) return;
      player.clearLoopTimer();
      player.audio.pause();
      player.run = null;
      selected = index;
      render();
    }));
  tabs.append(...tabButtons);
  const active = () => focuses[selected];

  function showHints() {
    const focus = active();
    shown.hidden = !focus.shown || !focus.level;
    shown.replaceChildren();
    if (shown.hidden) return;
    const fallback = [
      (task.clip_id.startsWith("l0_") ? "先听句首动作，再注意方向或对象。" :
        "先找说话人正在回应的对象，注意前后意思是否改变。"),
      "留意重音、弱读和词与词之间的连接。先听声音边界，再猜完整表达。",
      "先只听最小证据窗，再关字回听原句。",
    ];
    for (let index = 0; index < focus.level; index += 1) {
      const hint = task.hints.find((entry) => entry.item_id === focus.itemId && entry.type === HINT_TYPES[index]);
      const text = hint && (index !== 0 || !task.clip_id.startsWith("l0_")) ? hint.text : fallback[index];
      const row = el("p", {}, el("strong", {}, HINT_LABELS[index] + " · "), text || fallback[index]);
      if (index === 2 && focus.evidence?.quote) {
        row.append(el("mark", { class: "snippet" }, "核心片段：" + focus.evidence.quote));
      }
      shown.append(row);
      if (index === 2) shown.append(...evidenceButtons([focus.evidence], player, "▶ 最小证据窗"));
    }
  }

  function reveal() {
    const focus = active();
    if (player.pending) return;
    if (focus.shown && focus.level >= HINT_TYPES.length) return player.say("当前卡点的三级提示均已揭晓。");
    if (focus.level < HINT_TYPES.length) {
      focus.level += 1;
      player.track.hints_exposed_count += 1;
    }
    focus.shown = true;
    focus.clean = false;
    player.track.hints_exposed = true;
    render();
  }

  function replay(speed) {
    const focus = active();
    player.loopEnabled = looping;
    player.start(contextWindow(focus.span, player.clip), { speed, exact: true, loop: looping });
  }

  function cleanListen() {
    if (player.pending) return;
    const focus = active();
    looping = false;
    player.loopEnabled = false;
    player.clearLoopTimer();
    loopButton.textContent = "A/B 循环：关";
    loopButton.setAttribute("aria-pressed", "false");
    focus.shown = false;
    focus.clean = false;
    render();
    player.start(focus.sentence, { speed: 1, exact: true, fixedRate: true, onComplete: () => {
      if (!focus.shown) focus.clean = true;
      render();
    } });
  }

  function render() {
    guidance.textContent = "聚焦 " + spanLabel(active().sentence) + " · 已关字回听 " +
      focuses.filter((focus) => focus.clean).length + "/" + focuses.length;
    tabButtons.forEach((tab, index) => {
      tab.setAttribute("aria-pressed", String(index === selected));
      tab.textContent = (focuses[index].clean ? "✓ " : "") + "卡点 " + (index + 1) + " · " +
        clock(focuses[index].ms ?? focuses[index].span.start_ms, true);
    });
    showHints();
    refresh();
  }

  return {
    node: el("div", { class: "stack" }, tabs, guidance, el("div", { class: "toolbar" },
      button("重播上下文 R", () => replay()), loopButton, button("最小提示 H", reveal),
      button("关字并 1.0× 回听整句", cleanListen, { class: "primary" })), shown),
    reveal, replay, render,
    ready: () => focuses.every((focus) => focus.clean),
    freeze() {
      looping = false;
      player.loopEnabled = false;
      player.clearLoopTimer();
      shown.hidden = true;
      this.node.hidden = true;
    },
  };
}

function turnsPanel(clip, player) {
  const ordered = [...clip.turns].sort((a, b) => a.start_ms - b.start_ms || a.end_ms - b.end_ms);
  const total = Math.max(1, clip.end_ms - clip.start_ms);
  const reducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
  const rows = ordered.map((turn) => {
    const overlap = ordered.some((other) => other.turn_id !== turn.turn_id &&
      other.start_ms < turn.end_ms && turn.start_ms < other.end_ms);
    const bar = el("i");
    const windowBounds = bounds(turn, clip);
    bar.style.left = ((windowBounds.start_ms - clip.start_ms) / total * 100) + "%";
    bar.style.width = ((windowBounds.end_ms - windowBounds.start_ms) / total * 100) + "%";
    const control = button("", () => player.start(turn, { speed: 1, exact: true }), {
      class: "turn",
      "data-overlap": String(overlap),
      "data-speaker": speakerGroupKey(turn.speaker_id),
      "data-active": "false",
    });
    control.replaceChildren(el("span", { class: "section-row" },
      el("strong", {}, turn.speaker_name || "未知说话人"),
      overlap ? el("span", { class: "badge overlap" }, "重叠抢话") : null,
      el("span", { class: "clock" }, spanLabel(turn))),
    el("span", { class: "turn-bar", "aria-hidden": "true" }, bar),
    el("span", {}, turn.text || "无字幕", turn.text_status === "draft" ? "（草稿）" : ""));
    return { turn, control };
  });
  let lastActiveKey = "";
  player.registerProgressHook((nowMs, isPlaying) => {
    const activeRows = [];
    for (const entry of rows) {
      const active = isPlaying && nowMs >= entry.turn.start_ms && nowMs <= entry.turn.end_ms;
      entry.control.dataset.active = String(active);
      if (active) activeRows.push(entry);
    }
    const nextKey = activeRows.map((entry) => entry.turn.turn_id).join(",");
    if (nextKey && nextKey !== lastActiveKey) {
      activeRows[0].control.scrollIntoView({ block: "nearest", behavior: reducedMotion ? "auto" : "smooth" });
    }
    lastActiveKey = nextKey;
  });
  return el("section", { class: "stack" }, el("h3", {}, "逐句话轮"),
    el("div", { class: "turns" }, rows.map((entry) => entry.control)));
}

function exercise(clip, task, options) {
  const { stage, points, focuses = [], next, mode, sessionId } = options;
  const library = stage === undefined;
  const recovery = stage === 2;
  const locked = stage === 0 || stage === 1 || stage === 3 || Boolean(library && task?.is_holdout_speaker);
  const mustComplete = locked;
  let result = null;
  let sending = false;
  let reviewOnly = false;
  let captions = false;
  let repair;
  let lastSpan;
  const lock = el("span", { class: "lock", "data-locked": String(locked) },
    locked ? (stage === 1 ? "完整首播 · 盲听" : "严格锁定 · 1.0× · 单次") : recovery ? "聚焦回听" : "自由练习");
  const player = new AudioPlayer(clip, fullWindow(task, clip), {
    locked, focused: recovery, markers: options.markers,
  });
  const showGateBar = Boolean(task) && (stage === 0 || stage === 3 || Boolean(library && task?.is_holdout_speaker));
  const gateBar = showGateBar ? el("div", { class: "gate-bar", "aria-label": "严格迁移准入条件" }) : null;
  const review = el("div", { class: "stack" });
  const status = el("p", { class: "status-line" });
  const taskForm = task && questions(task, () => refresh());
  const submit = el("button", { type: "submit", class: "primary" },
    recovery ? "提交原句回听" : stage === 3 ? "提交换人验收" : "提交答案");
  const captionButton = button("显示话轮与字幕", toggleCaptions);
  const captionArea = el("div", { class: "stack turns-pane", hidden: true });
  const right = rightsText(clip);
  const taskPoints = points.filter((point) => task?.point_ids.includes(point.id));
  repair = recovery ? recoveryPanel(player, task, focuses, () => refresh()) : null;
  if (taskForm?.fields.length) taskForm.form.append(el("div", { class: "toolbar" }, submit, status));
  else if (task) status.textContent = "此任务没有可作答的题目。";

  function renderGateBar() {
    if (!gateBar) return;
    const modeOk = mode === "next_day_transfer" || (mode === "first_practice" && Boolean(task?.is_holdout_speaker));
    const speedOk = !player.track.speeds_used.length ||
      player.track.speeds_used.every((rate) => Math.abs(rate - 1.0) < 1e-6);
    const cleanOk = !player.track.captions_exposed && !player.track.hints_exposed;
    const playOk = player.track.completed_full_first_play;
    const pills = [
      [modeOk, modeOk ? "✓ 模式合格" : "× 非换人验收模式"],
      [speedOk, speedOk ? "✓ 1.0× 原速" : "× 使用过非原速"],
      [cleanOk, cleanOk ? "✓ 无字幕无提示" : "× 字幕或提示已曝光"],
      [playOk, playOk ? "✓ 完整首播完成" : (player.track.play_count > 0 ? "首播进行中…" : "待完整首播")],
    ];
    gateBar.replaceChildren(...pills.map(([ok, text]) =>
      el("span", { class: "gate-pill", "data-ok": String(ok) }, text)));
  }

  function refresh() {
    renderGateBar();
    if (!taskForm?.fields.length) return;
    const complete = recovery ? repair?.ready() : !mustComplete || player.track.completed_full_first_play;
    submit.disabled = !complete || sending || Boolean(result) || reviewOnly || !player.usable();
    if (sending) status.textContent = "正在保存成绩…";
    else if (result) status.textContent = "成绩已保存。";
    else if (reviewOnly) status.textContent = "正在逐句复盘，选回练习题可开启一次新作答。";
    else if (!player.usable()) status.textContent = "关联媒体不可播放。";
    else if (!complete) status.textContent = recovery ? "关字回听每个卡点所在原句后可提交。" : "完整首播后才能提交。";
    else status.textContent = recovery ? "重新回答原题后提交原句听回成绩。" : "可以提交。";
  }

  function toggleCaptions() {
    if (sending) return;
    if (player.locked && !result) {
      if (!library) return player.say("当前阶段锁定字幕与提示，提交后可看证据。");
      player.audio.pause();
      reviewOnly = true;
      player.unlock();
      lock.textContent = "逐句复盘";
      lock.dataset.locked = "false";
    }
    captions = !captions;
    if (captions) {
      player.track.captions_exposed = true;
      captionArea.replaceChildren(turnsPanel(clip, player));
    }
    captionButton.textContent = captions ? "隐藏话轮与字幕" : "显示话轮与字幕";
    captionArea.hidden = !captions;
    if (library) split.dataset.split = String(captions);
    refresh();
  }

  function replay() {
    if (sending) return;
    if (player.locked) return player.say(stage === 1
      ? "盲听阶段仅允许单次播放，可在下一阶段重播卡点。"
      : "当前阶段仅允许单次播放，提交后可跳听证据。");
    if (repair && !result) return repair.replay(1);
    const ms = player.track.markers_ms.at(-1);
    if (ms !== undefined) return player.start(contextWindow({ start_ms: ms, end_ms: ms }, clip), { speed: 1, exact: true });
    const span = lastSpan || nearestTurn({ start_ms: player.now(), end_ms: player.now() }, clip);
    player.start(contextWindow(span, clip), { speed: 1, exact: true });
  }

  let libraryHintLevel = 0;
  function hint() {
    if (sending) return;
    if (player.locked) return player.say("盲测锁定，提示保持隐藏。");
    if (repair && !result) return repair.reveal();
    if (result) return player.say("本题已有评分，可直接跳听证据。");
    if (!task?.hints.length) return player.say("本材料暂无提示，可在复盘中查看话轮。");
    const type = HINT_TYPES[libraryHintLevel];
    if (!type) return player.say("已到当前任务的最后一级提示。");
    const entry = task.hints.find((item) => item.type === type);
    libraryHintLevel += 1;
    if (!entry) return hint();
    player.track.hints_exposed = true;
    player.track.hints_exposed_count += 1;
    const text = clip.pack_id === "l0_actions" && type === "semantic"
      ? "先听句首动作，再注意方向或对象。" : entry.text;
    const spans = entry.evidence_spans || [];
    lastSpan = spans[0];
    review.append(el("div", { class: "hint-list" }, HINT_LABELS[libraryHintLevel - 1] + " · " + text,
      type === "evidence_span" ? evidenceButtons(spans, player) : []));
  }

  if (taskForm) taskForm.form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    const response = taskForm.response();
    if (Object.values(response).some((value) => value == null || value === "")) {
      status.textContent = "请填完所有题目后提交。";
      return;
    }
    const playback = { ...player.track, speeds_used: [...player.track.speeds_used], markers_ms: [...player.track.markers_ms] };
    player.audio.pause();
    sending = true;
    refresh();
    taskForm.fields.forEach(({ field }) => { field.disabled = true; });
    try {
      result = await api("attempts", {
        task_id: task.id, task_version: task.version, session_id: sessionId,
        mode, response, playback, markers: playback.markers_ms,
      });
      if (player.disposed) return;
      if (stage !== 1) player.unlock();
      repair?.freeze();
      lock.textContent = "本轮已评分";
      lock.dataset.locked = String(player.locked);
      review.replaceChildren(attemptResult(result, player, stage !== 1));
      if (next) review.append(button(stage === 3 ? "查看本轮总结" : "进入下一阶段", () => next(result), { class: "primary" }));
    } catch (error) {
      taskForm.fields.forEach(({ field }) => { field.disabled = false; });
      notice(error.message, true);
    } finally {
      sending = false;
      refresh();
      if (result) refreshStats().catch((error) => notice(error.message, true));
    }
  });

  const title = el("div", { class: "section-row" },
    el("div", {}, el("p", { class: "eyebrow" }, options.label), el("h2", {}, clip.title || "未命名素材")), lock);
  if (clip.source_rights?.is_demo === false && clip.source_rights?.license) {
    title.append(el("span", { class: "real-corpus-badge" }, "真人语料 · " + clip.source_rights.license));
  }
  const info = taskPoints.length ? el("div", { class: "toolbar" }, taskPoints.map((point) =>
    el("span", { class: "badge", title: library ? point.description : point.skill_line }, point.skill_line))) : null;
  const work = el("div", { class: "stack library-work" },
    player.node, gateBar, repair?.node, library ? el("div", { class: "toolbar" }, captionButton,
      button("重播上下文 R", replay), button("最小提示 H", hint)) : null,
    task?.prompt ? el("p", {}, task.prompt) : null, taskForm?.fields.length ? taskForm.form : status,
    review);
  const split = el("div", { class: library ? "library-split" : "stack", "data-split": "false" }, work, captionArea);
  const node = el("article", { class: "card stack" }, title, info,
    right ? el("p", { class: "rights" }, right) : null, split);
  if (library && !task) toggleCaptions();
  player.onUpdate = refresh;
  repair?.render();
  refresh();
  return { player, node, replay, hint };
}


function replaceExercise(view, work) {
  state.active[view]?.player.dispose();
  state.active[view] = work;
}

function sessionNumber() {
  return globalThis.crypto?.randomUUID?.() || "session-" + Date.now() + "-" + Math.random().toString(36).slice(2);
}

function currentStageBudgetSec() {
  const entry = STAGES[Math.min(state.stage, STAGES.length - 1)];
  const stagePlan = state.plan?.stages?.[entry.key];
  return (stagePlan?.duration_minutes ?? entry.minutes) * 60;
}

function syncTimerDom() {
  const box = $("#timer-box");
  if (!box) return;
  const completed = state.stage >= STAGES.length;
  const budget = currentStageBudgetSec();
  const diff = budget - state.timer.stageElapsedSec;
  const overtime = !completed && diff < 0;
  box.dataset.overtime = String(overtime);
  const remEl = $("#timer-remaining");
  if (remEl) {
    remEl.textContent = completed ? "本轮结束" : (overtime ? "+" + formatClockSec(-diff) + " 超时提醒" : formatClockSec(diff));
  }
  const totalEl = $("#timer-total");
  if (totalEl) totalEl.textContent = "总用时 " + formatClockSec(state.timer.sessionElapsedSec) + " / 20:00";
  const progEl = $("#timer-progress");
  if (progEl) progEl.value = Math.min(1200, state.timer.sessionElapsedSec);
  const btnEl = $("#timer-toggle");
  if (btnEl) btnEl.textContent = state.timer.manualPaused ? "继续计时" : "暂停计时";
}

function startSessionClock() {
  if (state.timer.intervalId !== null) return;
  state.timer.intervalId = setInterval(() => {
    if (!state.timer.running || state.timer.manualPaused || state.view !== "session" || !state.plan || state.stage >= STAGES.length) {
      return;
    }
    state.timer.sessionElapsedSec += 1;
    state.timer.stageElapsedSec += 1;
    syncTimerDom();
  }, 1000);
}

function toggleSessionTimer() {
  state.timer.manualPaused = !state.timer.manualPaused;
  state.timer.running = !state.timer.manualPaused && state.view === "session";
  syncTimerDom();
}

function timerWidget() {
  return el("div", { id: "timer-box", class: "timer-box", "data-overtime": "false" },
    el("div", { class: "section-row" },
      el("span", { class: "muted" }, "本段倒计时"),
      button("暂停计时", toggleSessionTimer, { id: "timer-toggle" })),
    el("strong", { id: "timer-remaining", class: "timer-clock" }, "03:00"),
    el("small", { id: "timer-total", class: "muted" }, "总用时 00:00 / 20:00"),
    el("progress", { id: "timer-progress", max: 1200, value: 0, "aria-label": "20分钟总进度" }));
}

function renderSession(markers = []) {
  const { stage, plan, focus, focusCandidates } = state;
  replaceExercise("session", null);
  const work = $("#session-work");
  work.replaceChildren();
  const stages = STAGES.map((entry, index) => {
    const stagePlan = plan?.stages[entry.key];
    const empty = !stagePlan?.task_ids.length;
    const caption = index < stage ? "已结束" : index === stage ? "当前阶段" : empty ? "暂无任务" : "待完成";
    return el("li", { "aria-current": index === stage ? "step" : null },
      el("span", { class: "stage-index" }, String(index + 1)),
      el("div", {}, el("strong", {}, entry.title), el("small", {}, (stagePlan?.duration_minutes ?? entry.minutes) + " 分钟 · " + caption)));
  });
  $("#stage-guide").replaceChildren(el("h2", {}, "训练进度"), timerWidget(), el("ol", {}, stages));
  syncTimerDom();
  if (!plan) {
    work.append(el("div", { class: "card" }, state.pack ? "正在加载训练计划…" : "当前没有素材包，可从本地导入器添加素材。"));
    return;
  }
  if (stage >= STAGES.length) {
    work.append(el("article", { class: "card stack" }, el("h2", {}, "本轮闭环完成"),
      el("p", {}, "本次提交已保存。查看严格迁移和原句听回成绩，或开始新一轮。"),
      el("div", { class: "toolbar" },
        button("查看严格迁移看板", () => switchView("dashboard"), { class: "primary" }),
        button("开始新一轮", () => selectPack(state.pack)))));
    return;
  }

  const entry = STAGES[stage];
  const stagePlan = plan.stages[entry.key];
  const tasks = stagePlan.task_ids.map((id) => plan.tasks.find((task) => task.id === id)).filter(Boolean);
  const task = (stage === 2 ? tasks.find((task) => task.id === focus[0]?.taskId)
    : tasks.find((task) => task.id === state.sessionTask[stage])) || (stage === 2 ? undefined : tasks[0]);
  const clip = plan.clips.find((clip) => clip.id === task?.clip_id);
  const advance = (attempt) => {
    if (stage === 1 && attempt) {
      state.focusCandidates = recoveryFocus(attempt, task, clip);
      state.focus = state.focusCandidates.slice(0, 2);
    }
    state.stage += 1;
    state.timer.stageElapsedSec = 0;
    renderSession(stage === 1 ? attempt?.playback.markers_ms || [] : []);
    $("#session-work h2")?.focus({ preventScroll: true });
  };
  if (!task || !clip) {
    const explanation = stage === 2 && tasks.length
      ? "盲听中没有标记卡点，也没有带证据窗的错题，可以继续换人验收。"
      : "这个素材包在此阶段暂无任务。";
    work.append(el("article", { class: "card stack" },
      el("h2", { tabindex: "-1" }, entry.title), el("p", {}, explanation),
      button(stage === 3 ? "结束本轮" : "继续下一阶段", () => advance(), { class: "primary" })));
    return;
  }

  if (stage === 2 && focusCandidates.length > 2) {
    const selectedSet = new Set(focus);
    const picker = el("div", { class: "focus-picker" },
      el("strong", {}, "从本次盲听卡点中选择 1–2 个聚焦精修（" + focusCandidates.length + " 处候选）"),
      el("div", { class: "toolbar" }, focusCandidates.map((candidate, index) => {
        const box = el("input", { type: "checkbox" });
        box.checked = selectedSet.has(candidate);
        box.addEventListener("change", () => {
          if (box.checked) {
            if (selectedSet.size >= 2) {
              box.checked = false;
              return notice("20 分钟原则：本轮最多聚焦 2 个卡点，请先取消一个再选。", true);
            }
            selectedSet.add(candidate);
          } else {
            if (selectedSet.size <= 1) {
              box.checked = true;
              return notice("至少保留 1 个聚焦卡点。", true);
            }
            selectedSet.delete(candidate);
          }
          notice();
          state.focus = focusCandidates.filter((item) => selectedSet.has(item));
          renderSession(markers);
        });
        const tag = candidate.ms != null ? "标点 " + clock(candidate.ms, true) : "错题 " + spanLabel(candidate.sentence);
        return el("label", { class: "choice" }, box, "候选 " + (index + 1) + " · " + tag);
      })));
    work.append(picker);
  }

  if (tasks.length > 1 && stage !== 2) {
    const select = el("select", { "aria-label": "本阶段练习题" }, tasks.map((entry) =>
      el("option", { value: entry.id }, plan.clips.find((clip) => clip.id === entry.clip_id)?.title || entry.prompt)));
    select.value = task.id;
    select.addEventListener("change", () => {
      state.sessionTask[stage] = select.value;
      renderSession();
    });
    work.append(el("label", { class: "card" }, "本阶段练习题", select));
  }
  const exerciseWork = exercise(clip, task, {
    stage, points: plan.points, focuses: focus, markers,
    next: advance, mode: stagePlan.mode, sessionId: state.sessionId,
    label: "第 " + (stage + 1) + " 阶段 · " + entry.title + " · " + stagePlan.duration_minutes + " 分钟",
  });
  replaceExercise("session", exerciseWork);
  work.append(exerciseWork.node);
  $("h2", exerciseWork.node).tabIndex = -1;
}

async function selectPack(pack, initialStage = 0) {
  state.pack = pack;
  state.stage = initialStage;
  state.focus = [];
  state.focusCandidates = [];
  state.sessionTask = {};
  state.plan = null;
  state.timer.sessionElapsedSec = 0;
  state.timer.stageElapsedSec = 0;
  state.timer.manualPaused = false;
  state.timer.running = state.view === "session";
  const sessionId = sessionNumber();
  state.sessionId = sessionId;
  $("#pack").value = pack;
  $("#hero-pack").textContent = PACKS[pack] || state.packs.find((entry) => entry.id === pack)?.title || "";
  $("#hero-detail").textContent = state.packs.find((entry) => entry.id === pack)?.description ||
    (pack === "local_imports" ? "使用本地媒体和校准后的字幕练习。" : "依次完成盲听、聚焦修复和换人验收。");
  if (state.view === "library") openLibrary().catch((error) => notice(error.message, true));
  renderSession();
  if (!pack) return;
  try {
    const plan = await api("session-plan?pack_id=" + encodeURIComponent(pack));
    if (state.sessionId !== sessionId) return;
    state.plan = plan;
    renderSession();
  } catch (error) {
    if (state.sessionId !== sessionId) return;
    $("#session-work").replaceChildren(el("div", { class: "card stack" },
      el("h2", {}, "训练计划加载失败"), el("p", {}, error.message),
      button("重试", () => selectPack(pack, initialStage))));
  }
}

async function loadPacks() {
  state.packs = await api("packs");
  const entries = [...state.packs];
  if (!entries.some((pack) => pack.id === "local_imports")) {
    entries.push({ id: "local_imports", title: "本地导入包" });
  }
  const order = Object.keys(PACKS);
  const rank = (id) => order.includes(id) ? order.indexOf(id) : order.length;
  entries.sort((a, b) => rank(a.id) - rank(b.id));
  $("#pack").replaceChildren(...entries.map((pack) => el("option", { value: pack.id }, PACKS[pack.id] || pack.title)));
  $("#pack").disabled = false;
  $("#pack").value = state.pack || entries[0].id;
  return $("#pack").value;
}

function percent(rate) {
  return rate == null ? "—" : new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 }).format(rate);
}

function rateMeter(label, counts, recovery = false) {
  return el("div", { class: recovery ? "rate recovery" : "rate" },
    el("span", {}, label), el("strong", {}, counts.display + " · " + percent(counts.rate)),
    el("progress", { max: 1, value: counts.rate ?? 0, "aria-label": label + " " + counts.display }));
}

function downloadLocalFile(filename, content, mimeType) {
  if (globalThis.EarCraftOffline && globalThis.EarCraftFiles) {
    globalThis.EarCraftFiles.save(filename, content, mimeType);
    return;
  }
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const link = el("a", { href: url, download: filename });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function exportLearningReport() {
  if (!state.stats) return;
  const now = new Date();
  const stamp = now.getFullYear() + String(now.getMonth() + 1).padStart(2, "0") + String(now.getDate()).padStart(2, "0");
  const payload = {
    exported_at: now.toISOString(),
    stats: state.stats,
    attempts: state.attempts,
  };
  downloadLocalFile("earcraft-report-" + stamp + ".json", JSON.stringify(payload, null, 2), "application/json;charset=utf-8");
}

function renderDashboard() {
  const { stats, attempts, dashboardFilter, expandedAttempts } = state;
  if (!stats) return;
  const skills = Object.entries(stats.skill_lines).map(([name, record]) =>
    el("article", { class: "card" }, el("h2", {}, name),
      rateMeter("严格迁移", record.strict_transfer),
      rateMeter("原句听回来", record.same_clip_recovery, true)));
  const pending = stats.pending_transfers || [];
  const weakest = stats.weakest_skill_line;
  const pendingCard = el("article", { class: "card stack" },
    el("div", { class: "section-row" },
      el("h2", {}, "待迁移验收队列"),
      weakest ? el("span", { class: "badge" }, "最薄弱能力线：" + weakest.skill_line + "（" + weakest.display + "）") : null),
    pending.length
      ? el("div", { class: "pending-list" }, pending.map((item) =>
          el("div", { class: "pending-item" },
            el("div", {},
              el("strong", {}, PACKS[item.pack_id] || item.pack_id),
              el("p", { class: "muted" }, (item.skill_lines.join(" · ") || "综合") + " · " + item.reason)),
            button("立即去换人验收", () => {
              switchView("session");
              selectPack(item.pack_id, 3);
            }, { class: "primary" }))))
      : el("p", { class: "muted" }, "当前没有待验收的留出素材；练完原句回听后，记得顺手用新说话人盲测验收。"));

  const exclusion = Object.entries(stats.strict_exclusion_reasons)
    .map(([reason, count]) => (REASONS[reason] || reason) + " " + count + " 次");
  const filters = [
    ["all", "全部"],
    ["strict_transfer", "严格迁移"],
    ["same_clip_recovery", "原句听回来"],
    ["first_practice", "首次练习"],
  ];
  const filteredAttempts = [...attempts].reverse().filter((entry) => {
    if (dashboardFilter === "strict_transfer") return entry.strict_transfer_eligible;
    if (dashboardFilter === "same_clip_recovery") return entry.mode === "same_clip_recovery";
    if (dashboardFilter === "first_practice") return entry.mode === "first_practice";
    return true;
  }).slice(0, 20);
  const rows = [];
  for (const entry of filteredAttempts) {
    const expanded = expandedAttempts.has(entry.id);
    rows.push(el("tr", {},
      el("td", {}, formatDate(entry.created_at)),
      el("td", {}, entry.task_id === "l0_primary_blind" && entry.session_id === "demo_example" ? "L0 演示成绩" : entry.task_id),
      el("td", {}, MODES[entry.mode] || entry.mode),
      el("td", {}, percent(entry.score)),
      el("td", {}, entry.strict_transfer_eligible
        ? el("span", { class: "badge" }, "计入严格迁移")
        : entry.strict_ineligible_reasons.map((reason) => REASONS[reason] || reason).join("、") || "待判定"),
      el("td", {}, button(expanded ? "收起" : "详情", () => {
        if (expandedAttempts.has(entry.id)) expandedAttempts.delete(entry.id);
        else expandedAttempts.add(entry.id);
        renderDashboard();
      }))));
    if (expanded) {
      rows.push(el("tr", { class: "attempt-detail" },
        el("td", { colspan: 6 },
          el("div", { class: "stack" },
            entry.item_scores.length
              ? el("ol", {}, entry.item_scores.map((item) =>
                  el("li", {}, (item.passed ? "✓ 答对" : "× 待修复") + " · " + item.item_id +
                    (item.expected_display ? "（参考：" + item.expected_display + "）" : ""))))
              : el("p", { class: "muted" }, "无分项明细"),
            entry.playback?.markers_ms?.length
              ? el("p", { class: "muted" }, "标记卡点：" + entry.playback.markers_ms.map((ms) => clock(ms, true)).join(" · "))
              : null))));
    }
  }
  $("#dashboard").replaceChildren(
    el("div", { class: "hero" }, el("div", {}, el("p", { class: "eyebrow" }, "训练成绩"),
      el("h1", {}, "严格迁移看板"), el("p", {}, "查看换人验收与原句回听在四条能力线上的成绩。")),
      el("div", { class: "hero-metric" }, el("span", {}, "北极星 · 严格迁移率"),
        el("strong", {}, percent(stats.summary.overall_strict_transfer.rate)),
        el("small", {}, stats.summary.overall_strict_transfer.display))),
    el("div", { class: "rate-grid" }, skills),
    pendingCard,
    el("article", { class: "card stack" },
      el("div", { class: "section-row" },
        el("h2", {}, "最近提交"),
        el("div", { class: "toolbar filter-pills" },
          ...filters.map(([key, label]) => button(label, () => {
            state.dashboardFilter = key;
            renderDashboard();
          }, { "aria-pressed": String(dashboardFilter === key) })),
          button("导出学习记录 JSON", exportLearningReport))),
      exclusion.length ? el("p", { class: "muted" }, "累计排除原因 · " + exclusion.join(" · ")) : null,
      rows.length ? el("div", { class: "table-scroll" }, el("table", {},
        el("thead", {}, el("tr", {}, ["提交时间", "练习任务", "模式", "得分", "严格迁移判定", "明细"]
          .map((name) => el("th", { scope: "col" }, name)))), el("tbody", {}, rows)))
        : el("p", { class: "muted" }, "当前筛选下暂无提交记录。")));
}

function formatDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : date.toLocaleString("zh-CN", { hour12: false });
}

let statsRequest = 0;
async function refreshStats() {
  const request = ++statsRequest;
  const [stats, attempts] = await Promise.all([api("stats"), api("attempts")]);
  if (request !== statsRequest) return;
  state.stats = stats;
  state.attempts = attempts;
  const overall = stats.summary.overall_strict_transfer;
  $("#hero-rate").textContent = percent(overall.rate);
  $("#hero-fraction").textContent = "达标 / 有效提交 · " + overall.display;
  if (state.view === "dashboard") renderDashboard();
}

let catalogRequest = 0;
async function openLibrary(clipId, taskId) {
  const request = ++catalogRequest;
  const pack = state.pack;
  state.libraryPack = pack;
  const library = $("#library");
  replaceExercise("library", null);
  library.replaceChildren(el("p", { class: "card" }, "正在读取题库…"));
  const catalog = state.catalog || await Promise.all([api("clips"), api("tasks"), api("points")]);
  if (request !== catalogRequest) return;
  state.catalog = catalog;
  const [allClips, allTasks, points] = catalog;
  if (pack !== state.pack) return;
  const clips = allClips.filter((clip) => clip.pack_id === pack);
  const clipSelect = el("select", { "aria-label": "题库素材" },
    clips.map((clip) => el("option", { value: clip.id }, clip.title || "未命名素材")));
  if (clips.some((clip) => clip.id === clipId)) clipSelect.value = clipId;
  const taskSelect = el("select", { "aria-label": "题库任务" });
  const panel = el("div", { class: "workbench" });
  const deleteButton = button("删除此素材", async () => {
    const clip = clips.find((entry) => entry.id === clipSelect.value);
    if (!clip) return;
    if (!window.confirm("确定删除素材「" + (clip.title || clip.id) + "」及其关联题目与练习记录吗？")) return;
    try {
      await api("clips/" + encodeURIComponent(clip.id) + "?cascade=true", undefined, "DELETE");
      state.catalog = null;
      state.libraryPack = null;
      notice("已删除素材：" + (clip.title || clip.id));
      await loadPacks();
      await Promise.all([refreshStats(), openLibrary()]);
    } catch (error) {
      notice(error.message, true);
    }
  }, { class: "danger" });
  library.replaceChildren(
    el("div", { class: "hero" }, el("div", {}, el("p", { class: "eyebrow" }, "自由练习"),
      el("h1", {}, "精听题库与复盘"), el("p", {}, "用顶栏选择素材包，练习后可按证据窗或话轮跳听。"))),
    clips.length ? el("div", { class: "card toolbar library-selects" },
      el("label", {}, "素材", clipSelect), el("label", {}, "任务", taskSelect), deleteButton) : null, panel);

  function renderClip() {
    const clip = clips.find((entry) => entry.id === clipSelect.value);
    deleteButton.hidden = !(clip && (clip.pack_id === "local_imports" || clip.pack_id.startsWith("real_")) && clip.source_rights?.is_demo !== true);
    const tasks = allTasks.filter((task) => task.clip_id === clipSelect.value);
    taskSelect.replaceChildren(...tasks.map((task) => el("option", { value: task.id },
      (STAGE_ROLES[task.stage_role] || "练习") + " · " + (task.prompt || task.id))),
    el("option", { value: "" }, "逐句复盘"));
    if (tasks.some((task) => task.id === taskId)) taskSelect.value = taskId;
    renderTask();
  }

  function renderTask() {
    const clip = clips.find((entry) => entry.id === clipSelect.value);
    const task = allTasks.find((entry) => entry.id === taskSelect.value);
    const work = clip ? exercise(clip, task, { points, sessionId: sessionNumber(), mode: "first_practice",
      label: task ? "题库练习" : "逐句复盘" }) : null;
    replaceExercise("library", work);
    panel.replaceChildren(work?.node || el("p", { class: "card" }, "这个素材包还没有片段，可在本地导入器添加。"));
  }

  clipSelect.addEventListener("change", renderClip);
  taskSelect.addEventListener("change", renderTask);
  renderClip();
}

function switchView(view, clipId, taskId) {
  state.active[state.view]?.player.audio.pause();
  $("#import-preview").pause();
  state.view = view;
  state.timer.running = view === "session" && !state.timer.manualPaused;
  syncTimerDom();
  notice();
  for (const nav of document.querySelectorAll("[data-view]")) {
    const current = nav.dataset.view === view;
    $("#" + nav.dataset.view).hidden = !current;
    if (current) nav.setAttribute("aria-current", "page");
    else nav.removeAttribute("aria-current");
  }
  if (view === "dashboard") {
    if (state.stats) renderDashboard();
    else $("#dashboard").replaceChildren(el("p", { class: "card" }, "正在加载成绩…"));
    refreshStats().catch((error) => notice(error.message, true));
  }
  if (view === "library" && (!$("#library").children.length || state.libraryPack !== state.pack || clipId)) {
    openLibrary(clipId, taskId).catch((error) => {
      $("#library").replaceChildren();
      notice(error.message, true);
    });
  }
  if (view === "importer") probeTools();
}


let probing = false;
async function probeTools() {
  if (probing) return;
  const panel = $("#tool-status");
  probing = true;
  panel.textContent = "正在检测本机工具…";
  try {
    const data = await api("tools/probe");
    const labels = { ffmpeg: "ffmpeg", whisper_cpp: "whisper.cpp", system_speech: "System.Speech" };
    panel.replaceChildren(el("ul", {}, Object.entries(labels).map(([key, label]) =>
      el("li", {}, el("div", { class: "section-row" }, el("strong", {}, label),
        el("span", { class: "badge" }, data[key].available ? "可用" : "不可用")),
      data[key].reason ? el("p", { class: "muted" }, data[key].reason) : null))),
    el("p", { class: "muted" }, data.fallback));
  } catch (error) {
    panel.textContent = "检测失败：" + error.message;
  } finally {
    probing = false;
  }
}

const importer = {
  file: null, blob: null, filename: "", base: [], turns: [], offset: 0, source: "", busy: false,
};

function importStatus(message) {
  $("#import-status").textContent = message;
}

function mediaDuration() {
  const duration = $("#import-preview").duration;
  return Number.isFinite(duration) ? Math.round(duration * 1000) : 0;
}

function setMedia(file) {
  if (!/\.(wav|mp3|m4a|ogg|flac|webm|mp4)$/i.test(file.name)) throw new Error("请选择受支持的媒体格式。");
  if (!file.size || file.size > 64 * 1024 * 1024) throw new Error("媒体须为非空文件，大小上限为 64 MiB。");
  if (importer.blob) URL.revokeObjectURL(importer.blob);
  importer.file = file;
  importer.blob = URL.createObjectURL(file);
  const preview = $("#import-preview");
  previewUntil = 0;
  preview.src = importer.blob;
  preview.hidden = false;
  $("#file-name").textContent = file.name;
  $("#import-result").hidden = true;
}

function importOffset() {
  const value = $("#offset").valueAsNumber;
  if (!Number.isSafeInteger(value)) throw new Error("全局偏移须为整数毫秒。");
  return value;
}

function shifted(turns, offset) {
  return turns.map((turn) => ({ ...turn,
    start_ms: Math.max(0, turn.start_ms + offset), end_ms: Math.max(0, turn.end_ms + offset),
  }));
}

function adjustedTurns(base, turns, offset, previousOffset) {
  return base.map((original) => {
    const turn = turns.find((row) => row.turn_id === original.turn_id);
    if (!turn) return original;
    const oldBase = importer.base.find((row) => row.turn_id === original.turn_id);
    if (!oldBase) return shifted([turn], offset - previousOffset)[0];
    const delta = (key) => turn[key] - oldBase[key];
    return { ...turn, start_ms: Math.max(0, original.start_ms + delta("start_ms")),
      end_ms: Math.max(0, original.end_ms + delta("end_ms")) };
  });
}

async function parseImport() {
  const offset = importOffset();
  const text = $("#subtitle-text").value;
  const dirty = text !== importer.source;
  if (text.trim() && (dirty || importer.hasSubtitles)) {
    const { turns } = await api("import/parse-subtitles", { text, filename: importer.filename, global_offset_ms: offset });
    if (!turns.length) throw new Error("没有找到有效字幕，请检查 SRT / VTT 时间戳。");
    const manual = dirty ? [] : importer.turns.filter((turn) => turn.turn_id.startsWith("manual-"));
    importer.turns = dirty ? structuredClone(turns)
      : [...adjustedTurns(turns, importer.turns, offset, importer.offset), ...shifted(manual, offset - importer.offset)];
    importer.base = turns;
    importer.hasSubtitles = true;
    importer.draft = null;
  } else if (dirty) {
    importer.base = [];
    importer.turns = [];
    importer.hasSubtitles = false;
    importer.draft = null;
  } else {
    const base = shifted(importer.draft || [], offset);
    const manual = importer.turns.filter((turn) => turn.turn_id.startsWith("manual-"));
    importer.turns = [...adjustedTurns(base, importer.turns, offset, importer.offset), ...shifted(manual, offset - importer.offset)];
    importer.base = base;
  }
  importer.offset = offset;
  importer.source = text;
  renderEditor();
  importStatus(importer.turns.length + " 条话轮 · 全局偏移 " + offset + " ms");
}

async function acceptFiles(files) {
  const selected = Array.from(files);
  const media = selected.find((file) => /\.(wav|mp3|m4a|ogg|flac|webm|mp4)$/i.test(file.name));
  const subtitles = selected.find((file) => /\.(srt|vtt)$/i.test(file.name));
  if (!media && !subtitles) throw new Error("请选择受支持的媒体或 SRT / VTT 文件。");
  if (media) setMedia(media);
  if (subtitles) {
    const text = await subtitles.text();
    importer.filename = subtitles.name;
    importer.hasSubtitles = true;
    $("#subtitle-text").value = text;
    await parseImport();
  }
}

let previewUntil = 0;
function previewTurn(turn) {
  const audio = $("#import-preview");
  if (!importer.file) return importStatus("请先选择媒体文件。");
  if (!validTurn(turn)) return importStatus("请先修正该行起止时间。");
  if (audio.readyState < 1) return importStatus("请等待浏览器读取媒体时长。");
  audio.currentTime = turn.start_ms / 1000;
  previewUntil = turn.end_ms / 1000;
  audio.play().catch(() => importStatus("浏览器无法预听此媒体。"));
}

function renderEditor() {
  const rows = importer.turns.map((turn, index) => {
    const label = (name) => "第 " + (index + 1) + " 条 · " + name;
    const timeField = (key, name) => el("input", { type: "number", min: 0, step: 1, required: true,
      value: turn[key], "aria-label": label(name),
      on: { input: (event) => { turn[key] = event.target.valueAsNumber; } } });
    const name = el("input", { type: "text", value: turn.speaker_name, "aria-label": label("说话人"),
      on: { input: (event) => { turn.speaker_name = event.target.value; turn.speaker_id = speakerId(turn.speaker_name); } } });
    const subtitle = el("textarea", { rows: 2, "aria-label": label("字幕"),
      on: { input: (event) => { turn.text = event.target.value; } } }, turn.text);
    const status = el("select", { "aria-label": label("状态"),
      on: { change: (event) => { turn.text_status = event.target.value; } } },
    Object.entries(TEXT_STATES).map(([key, value]) => el("option", { value: key }, value)));
    status.value = turn.text_status;
    return el("tr", {}, el("td", {}, timeField("start_ms", "开始")), el("td", {}, timeField("end_ms", "结束")),
      el("td", {}, name), el("td", {}, subtitle), el("td", {}, status),
      el("td", {}, button("试听", () => previewTurn(turn))));
  });
  $("#turn-editor").replaceChildren(...(rows.length ? rows : [
    el("tr", {}, el("td", { colspan: 6, class: "muted" }, "预览字幕、生成草稿或手动新增话轮后可微调时间。")),
  ]));
}

const speakerId = (name) => name.trim().toLowerCase().replace(/\s+/g, "_") || "unknown";
const validTurn = (turn) => Number.isSafeInteger(turn.start_ms) && Number.isSafeInteger(turn.end_ms) &&
  turn.start_ms >= 0 && turn.end_ms >= turn.start_ms;

function addTurn() {
  const start_ms = importer.turns.at(-1)?.end_ms || 0;
  const duration = mediaDuration();
  const end_ms = duration > start_ms ? Math.min(duration, start_ms + 2000) : start_ms + 2000;
  importer.turns.push({
    turn_id: "manual-" + sessionNumber(), speaker_name: "", speaker_id: "unknown", start_ms, end_ms,
    text: "", text_status: "draft",
  });
  renderEditor();
  $("#turn-editor tr:last-child textarea")?.focus();
}

function toBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("load", () => resolve(String(reader.result).split(",", 2)[1]));
    reader.addEventListener("error", () => reject(new Error("读取本地媒体失败。")));
    reader.readAsDataURL(file);
  });
}

async function draftTranscript() {
  if (!importer.file) throw new Error("请先选择需要转写的媒体。");
  importStatus("正在尝试生成本地转写草稿…");
  const response = await api("import/draft-transcript", {
    media: { filename: importer.file.name, base64: await toBase64(importer.file) },
  });
  if (!response.available) return importStatus(response.reason);
  const offset = importOffset();
  importer.draft = response.turns;
  importer.base = shifted(response.turns, offset);
  importer.turns = structuredClone(importer.base);
  importer.offset = offset;
  importer.source = "";
  importer.filename = "";
  importer.hasSubtitles = false;
  $("#subtitle-text").value = "";
  renderEditor();
  importStatus("已生成 " + importer.turns.length + " 条转写草稿，可校正时间和文字。");
}

async function commitImport() {
  if (!importer.file) throw new Error("请先选择要保存的媒体文件。");
  if ($("#subtitle-text").value !== importer.source || importOffset() !== importer.offset) await parseImport();
  if (importer.turns.some((turn) => !validTurn(turn))) throw new Error("请检查话轮，起止时间须为有效的非负整数毫秒。");
  const auto = $("#auto-task").checked;
  if (auto && !importer.turns.some((turn) => /[A-Za-z]/.test(turn.text))) {
    throw new Error("自动出题需要带英文文本的字幕。可填写文本或取消自动生成练习题。");
  }
  const mediaEnd = mediaDuration();
  const cueEnd = Math.max(0, ...importer.turns.map((turn) => turn.end_ms));
  if (mediaEnd && cueEnd > mediaEnd + 20) throw new Error("有字幕超出媒体时长，请缩短时间窗后再保存。");
  if (!mediaEnd && !cueEnd) throw new Error("无法读取媒体时长，请添加一个起止时间有效的话轮，或换用浏览器支持的媒体格式。");
  const form = new FormData();
  form.append("media", importer.file, importer.file.name);
  form.append("payload", JSON.stringify({
    clip: {
      title: $("#import-title").value.trim() || importer.file.name.replace(/\.[^.]+$/, ""),
      pack_id: "local_imports", level: "local", start_ms: 0, end_ms: mediaEnd || cueEnd,
      turns: importer.turns, source_rights: { is_demo: false, note: "本地导入媒体 · 用户提供" },
    },
    auto_create_task: auto,
  }));
  importStatus("正在保存本地媒体与话轮…");
  const clip = await api("import/commit", form);
  state.catalog = null;
  state.libraryPack = null;
  const result = $("#import-result");
  result.hidden = false;
  result.replaceChildren(el("p", {}, "已保存 · " + clip.title),
    button(clip.task ? "开始练习" : "打开逐句复盘", async () => {
      try {
        if (![...$("#pack").options].some((entry) => entry.value === "local_imports")) await loadPacks();
        const loading = selectPack("local_imports");
        switchView("library", clip.id, clip.task?.id);
        await loading;
      } catch (error) {
        notice(error.message, true);
      }
    }, { class: "primary" }));
  importStatus("已导入 " + clip.turns.length + " 条话轮" + (clip.task ? "，练习题已生成。" : "。"));
  loadPacks().catch((error) => importStatus("已保存媒体。刷新素材包列表失败：" + error.message));
}

async function importJob(action) {
  if (importer.busy) return;
  importer.busy = true;
  const controls = [...$("#import-form").querySelectorAll("input, button, select, textarea")];
  controls.forEach((node) => { node.disabled = true; });
  try {
    await action();
  } catch (error) {
    importStatus(error.message);
  } finally {
    controls.forEach((node) => { node.disabled = false; });
    importer.busy = false;
  }
}

function formatSrtTimestamp(ms) {
  const safe = Math.max(0, Math.round(ms || 0));
  const hours = String(Math.floor(safe / 3600000)).padStart(2, "0");
  const mins = String(Math.floor((safe % 3600000) / 60000)).padStart(2, "0");
  const secs = String(Math.floor((safe % 60000) / 1000)).padStart(2, "0");
  const millis = String(safe % 1000).padStart(3, "0");
  return hours + ":" + mins + ":" + secs + "," + millis;
}

function exportCalibratedSrt() {
  if (!importer.turns.length) return importStatus("当前没有可导出的话轮。");
  if (importer.turns.some((turn) => !validTurn(turn))) {
    return importStatus("请先修正起止时间后再导出 SRT。");
  }
  const blocks = importer.turns.map((turn, index) => {
    const line = turn.speaker_name ? turn.speaker_name + ": " + turn.text : turn.text;
    return (index + 1) + "\r\n" + formatSrtTimestamp(turn.start_ms) + " --> " + formatSrtTimestamp(turn.end_ms) + "\r\n" + line;
  });
  const baseName = ($("#import-title").value.trim() || importer.file?.name || "earcraft-subtitles").replace(/\.[^.]+$/, "");
  downloadLocalFile(baseName + "-calibrated.srt", blocks.join("\r\n\r\n") + "\r\n", "application/x-subrip;charset=utf-8");
  importStatus("已导出校准后的 SRT 文件（" + importer.turns.length + " 条话轮）。");
}

function bindImport() {
  renderEditor();
  $("#parse-subtitles").addEventListener("click", () => importJob(parseImport));
  $("#draft-transcript").addEventListener("click", () => importJob(draftTranscript));
  $("#export-srt").addEventListener("click", exportCalibratedSrt);
  $("#add-turn").addEventListener("click", () => {
    if ($("#subtitle-text").value !== importer.source) {
      importJob(async () => { await parseImport(); addTurn(); });
    } else addTurn();
  });
  $("#import-form").addEventListener("submit", (event) => {
    event.preventDefault();
    importJob(commitImport);
  });
  for (const id of ["#media-file", "#subtitle-file"]) $(id).addEventListener("change", (event) => {
    if (event.target.files.length) importJob(() => acceptFiles(event.target.files));
  });
  const audio = $("#import-preview");
  audio.addEventListener("timeupdate", () => {
    if (previewUntil && audio.currentTime >= previewUntil) { audio.pause(); previewUntil = 0; }
  });
  audio.addEventListener("emptied", () => { previewUntil = 0; });
  const zone = $("#drop-zone");
  zone.addEventListener("dragover", (event) => {
    event.preventDefault();
    zone.dataset.drag = "true";
  });
  zone.addEventListener("dragleave", (event) => {
    if (!zone.contains(event.relatedTarget)) delete zone.dataset.drag;
  });
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    delete zone.dataset.drag;
    importJob(() => acceptFiles(event.dataTransfer.files));
  });
}

function bindShortcuts() {
  document.addEventListener("keydown", (event) => {
    const target = event.target;
    if (event.defaultPrevented || event.repeat || event.ctrlKey || event.altKey || event.metaKey ||
        target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
    if (event.key === " " && target.closest("button, a, summary")) return;
    const work = state.active[state.view];
    if (!work) return;
    const actions = { " ": () => work.player.toggle(), m: () => work.player.mark(), r: work.replay, h: work.hint };
    const action = actions[event.key.toLowerCase()];
    if (!action) return;
    event.preventDefault();
    action();
  });
}

function safeQr(svgText) {
  const doc = new DOMParser().parseFromString(svgText, "image/svg+xml");
  const root = doc.documentElement;
  if (root.localName !== "svg" || doc.querySelector("parsererror") ||
      !/^0 0 \d+ \d+$/.test(root.getAttribute("viewBox") || "")) return null;
  // Rebuild from a strict allowlist; never insert server-provided markup directly.
  const clean = root.cloneNode(false);
  for (const attr of [...clean.attributes]) {
    if (!["xmlns", "viewBox", "role", "aria-label", "shape-rendering"].includes(attr.name)) clean.removeAttribute(attr.name);
  }
  for (const child of root.children) {
    if (child.localName !== "path") return null;
    const path = child.cloneNode(false);
    for (const attr of [...path.attributes]) {
      if (!["fill", "d"].includes(attr.name)) path.removeAttribute(attr.name);
    }
    if (!["#fff", "#000"].includes(path.getAttribute("fill")) ||
        !/^[MmHhVvZz0-9, .-]+$/.test(path.getAttribute("d") || "")) return null;
    clean.append(path);
  }
  return document.importNode(clean, true);
}

function bindConnect() {
  $("#connect-open").addEventListener("click", async () => {
    const dialog = $("#connect-dialog");
    const content = $("#connect-content");
    content.textContent = "正在检测局域网连接…";
    if (!dialog.open) dialog.showModal();
    try {
      const info = await api("network-info");
      if (info.offline_app) {
        content.replaceChildren(el("p", {}, info.enable_hint),
          el("p", {}, "训练记录保存在当前设备，可在看板导出 JSON 备份。"));
        return;
      }
      content.replaceChildren(el("p", {}, info.lan_enabled ? "局域网访问已开启 · 设备请连接同一 Wi-Fi" : "当前仅限本机访问"));
      if (info.enable_hint) content.append(el("p", {}, info.enable_hint));
      for (const url of info.urls) {
        const field = el("input", { type: "text", readonly: true, value: url, "aria-label": "局域网访问链接" });
        content.append(el("div", { class: "stack" }, field, button("复制链接", async () => {
          try {
            if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(url);
            else { field.focus(); field.select(); if (!document.execCommand("copy")) throw new Error(); }
            notice("已复制局域网链接");
          } catch { field.focus(); field.select(); notice("请长按已选链接并复制"); }
        })));
      }
      if (info.urls.length && info.qr_svg) {
        const qr = safeQr(info.qr_svg);
        if (qr) content.append(el("div", { class: "connect-qr" }, qr), el("p", {}, "用安卓手机或鸿蒙平板相机扫码打开。"));
      }
      content.append(el("p", {}, "USB 连接安卓设备并授权调试后，在电脑运行："), el("code", {}, info.adb_reverse_hint),
        el("p", {}, "然后在手机浏览器打开与电脑相同端口的本机地址。安卓也可在 Termux 安装 Python，将整个 EarCraft 目录复制到本机后运行 python server.py --engine stdlib，离线使用已有素材。"),
        el("p", { class: "muted" }, "浏览器支持且处于安全上下文时，可安装 PWA。普通 Wi-Fi 地址可添加桌面快捷方式；离线外壳不缓存音频和成绩，训练仍需连接运行中的服务。"));
    } catch (error) { content.textContent = "连接信息读取失败：" + error.message; }
  });
}

async function init() {
  if (globalThis.EarCraftOffline) {
    try {
      await globalThis.EarCraftOffline.ready();
    } catch (error) {
      $("#health").textContent = "离线初始化失败";
      $("#health").dataset.state = "error";
      notice(error.message, true);
      return;
    }
  }
  bindConnect();
  if (!globalThis.EarCraftOffline && "serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
  startSessionClock();
  bindImport();
  bindShortcuts();
  for (const nav of document.querySelectorAll("[data-view]")) nav.addEventListener("click", () => switchView(nav.dataset.view));
  $("#pack").addEventListener("change", (event) => selectPack(event.target.value));
  api("health").then((health) => {
    $("#health").textContent = health.mode === "offline" ? "离线独立运行" :
      health.status === "ok" ? "本机已连接" : "本机服务状态异常";
    $("#health").dataset.state = health.status === "ok" ? "ok" : "error";
  }).catch(() => {
    $("#health").textContent = "本机未连接";
    $("#health").dataset.state = "error";
  });
  refreshStats().catch((error) => notice(error.message, true));
  try {
    await selectPack(await loadPacks());
  } catch (error) {
    $("#hero-detail").textContent = "素材包读取失败，请确认本机 EarCraft 服务已启动。";
    notice(error.message, true);
  }
}

init();
