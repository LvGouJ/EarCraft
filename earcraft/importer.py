import html
import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

from .config import TEXT_STATUSES

_TIMESTAMP = r"(?:\d{2,}:)?\d{2}:\d{2}[.,]\d{3}"
_CUE = re.compile(rf"^\s*({_TIMESTAMP})\s*-->\s*({_TIMESTAMP})(?:\s+.*)?$")
_VOICE = re.compile(r"<v(?:\.[^\s>]+)*\s+([^>]+)>", re.IGNORECASE)
_LABEL = re.compile(r"^\s*(?:[-–]\s+)?([^\s:：][^:：]{0,39})[:：]\s*(?!/)(\S.*)$")
_TAGS = re.compile(r"<[^>]+>")
_WHISPER_LINE = re.compile(rf"^\[({_TIMESTAMP})\s*-->\s*({_TIMESTAMP})\]\s*(.*)$")


def _milliseconds(timestamp):
    whole, fraction = re.split(r"[.,]", timestamp)
    parts = list(map(int, whole.split(":")))
    if any(part >= 60 for part in parts[-2:]):
        raise ValueError(f"无效的字幕时间戳：{timestamp}")
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds * 1000 + int(fraction)


def _window(start, end):
    if type(start) is not int or type(end) is not int or not 0 <= start <= end:
        raise ValueError("字幕时间窗须为有效的非负整数毫秒坐标")


def _speaker_id(name):
    return re.sub(r"\s+", "_", name.casefold().strip()) or "unknown"


def _turn(turn_id, speaker, start, end, text, status="verified"):
    return {
        "turn_id": turn_id, "speaker_id": _speaker_id(speaker), "speaker_name": speaker,
        "start_ms": start, "end_ms": end, "text": text, "text_status": status,
    }


def _cue_text(lines):
    speaker = ""
    content = []
    parts = []
    for line in lines:
        segments = _VOICE.split(line)
        if len(segments) == 1:
            plain = html.unescape(_TAGS.sub("", line)).strip()
            match = _LABEL.fullmatch(plain)
            if match:
                if content:
                    parts.append((speaker, "\n".join(content)))
                speaker, plain = match.groups()
                speaker = speaker.strip()
                content = []
            if plain:
                content.append(plain)
            continue
        prefix = html.unescape(_TAGS.sub("", segments[0])).strip()
        if prefix:
            content.append(prefix)
        for voice, segment in zip(segments[1::2], segments[2::2]):
            if content:
                parts.append((speaker, "\n".join(content)))
            speaker = html.unescape(voice).strip()
            plain = html.unescape(_TAGS.sub("", segment)).strip()
            content = [plain] if plain else []
    if content:
        parts.append((speaker, "\n".join(content)))
    return parts or [(speaker, "")]


def _parse_cues(text, *, vtt=False):
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if vtt and text.startswith("WEBVTT"):
        _, _, text = text.partition("\n")
    turns = []
    for block in re.split(r"\n[ \t]*\n", text):
        lines = block.splitlines()
        if not lines:
            continue
        if vtt and re.match(r"^(?:NOTE(?:\s|$)|STYLE\s*$|REGION\s*$)", lines[0]):
            continue
        for index, line in enumerate(lines[:2]):
            timing = _CUE.fullmatch(line)
            if timing:
                start, end = map(_milliseconds, timing.groups())
                _window(start, end)
                for speaker, content in _cue_text(lines[index + 1:]):
                    turns.append(_turn(f"turn-{len(turns) + 1}", speaker, start, end, content,
                                       "verified" if content else "missing"))
                break
        else:
            if any("-->" in line for line in lines[:2]):
                raise ValueError(f"无效的字幕时间窗：{lines[0]}")
    return turns


def parse_srt(text):
    return _parse_cues(text)


def parse_vtt(text):
    return _parse_cues(text, vtt=True)


def parse_subtitles(text, filename=""):
    if not isinstance(text, str) or not isinstance(filename, str):
        raise ValueError("字幕内容与文件名须为字符串")
    if filename.lower().endswith(".vtt") or text.lstrip("\ufeff \t\r\n").startswith("WEBVTT"):
        return parse_vtt(text)
    return parse_srt(text)


def apply_offset_and_edits(turns, global_offset_ms=0, edits=None):
    if type(global_offset_ms) is not int:
        raise ValueError("全局偏移须为整数毫秒")
    if isinstance(edits, list):
        if any(not isinstance(edit, Mapping) or "turn_id" not in edit for edit in edits):
            raise ValueError("每条微调须包含 turn_id")
        edits = {edit["turn_id"]: edit for edit in edits}
    if edits is None:
        edits = {}
    if not isinstance(edits, Mapping):
        raise ValueError("edits 须为列表或按 turn_id 索引的对象")
    if edits.keys() - {turn["turn_id"] for turn in turns}:
        raise ValueError("微调引用了未知的 turn_id")
    result = []
    for original in turns:
        turn = dict(original)
        changes = edits.get(turn["turn_id"], {})
        allowed = {"turn_id", "start_ms", "end_ms", "text", "speaker", "speaker_id", "speaker_name", "text_status"}
        if not isinstance(changes, Mapping) or changes.keys() - allowed:
            raise ValueError("未知字幕微调字段")
        for field in ("start_ms", "end_ms"):
            turn[field] = changes.get(field, max(0, turn[field] + global_offset_ms))
        for field in ("text", "text_status"):
            if field in changes:
                turn[field] = changes[field]
        speaker = changes.get("speaker", changes.get("speaker_name", turn["speaker_name"]))
        speaker_id = changes.get("speaker_id")
        if isinstance(speaker, Mapping):
            speaker_id = speaker.get("speaker_id", speaker.get("id", speaker_id))
            speaker = speaker.get("speaker_name", speaker.get("name", turn["speaker_name"]))
        if not isinstance(speaker, str) or not isinstance(turn["text"], str):
            raise ValueError("说话人名称与字幕内容须为字符串")
        if speaker_id is None:
            speaker_id = _speaker_id(speaker) if speaker != turn["speaker_name"] else turn["speaker_id"]
        if not isinstance(speaker_id, str) or not speaker_id:
            raise ValueError("speaker_id 须为非空字符串")
        turn["speaker_id"] = speaker_id
        turn["speaker_name"] = speaker
        _window(turn["start_ms"], turn["end_ms"])
        if turn["text_status"] not in TEXT_STATUSES:
            raise ValueError("无效的 text_status")
        result.append(turn)
    return result


def _whisper_path():
    for name in ("whisper-cli", "whisper-cpp", "whisper.cpp", "whisper-cli.exe", "whisper-cpp.exe"):
        path = shutil.which(name)
        if path:
            return path
    return None


def _system_speech():
    powershell = (
        (shutil.which("pwsh") or shutil.which("pwsh.exe") or shutil.which("powershell.exe"))
        if os.name == "nt"
        else None
    )
    if not powershell:
        return {"available": False, "tts_available": False,
                "reason": "当前环境没有 PowerShell，无法调用 System.Speech。"}
    command = (
        "$ErrorActionPreference = 'Stop'; Add-Type -AssemblyName System.Speech; "
        "$recognition = 0; $tts = 0; "
        "try { if ([System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers().Count) "
        "{ $recognition = 1 } } catch {}; "
        "try { $voice = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "try { $stream = New-Object System.IO.MemoryStream; "
        "try { $voice.SetOutputToWaveStream($stream); $voice.Speak('Test'); "
        "if ($stream.Length -gt 44) { $tts = 1 } } finally { $stream.Dispose() } "
        "} finally { $voice.Dispose() } } catch {}; "
        "Write-Output \"$recognition,$tts\""
    )
    try:
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, timeout=8, check=False,
        )
        if result.returncode == 0:
            recognition, _, tts = result.stdout.strip().partition(b",")
            rec_ok = recognition == b"1"
            tts_ok = tts == b"1"
            if rec_ok:
                return {"available": True, "tts_available": tts_ok}
            reason = (
                "System.Speech 离线语音合成可用；本机未安装英语识别引擎，自动转写请改用 whisper.cpp 或导入 SRT/VTT。"
                if tts_ok
                else "本机没有可用的 System.Speech 语音识别器。"
            )
            return {"available": False, "tts_available": tts_ok, "reason": reason}
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {"available": False, "tts_available": False,
            "reason": "无法加载 System.Speech 或本机未安装语音识别器。"}


def probe_local_media_tools():
    ffmpeg = shutil.which("ffmpeg")
    whisper = _whisper_path()
    speech = _system_speech()
    return {
        "ffmpeg": {"available": bool(ffmpeg), "path": ffmpeg,
                   "reason": None if ffmpeg else "未找到 ffmpeg，可直接导入浏览器支持的媒体格式。"},
        "whisper_cpp": {"available": bool(whisper), "path": whisper,
                        "reason": None if whisper else "未找到 whisper.cpp，可导入 SRT/VTT 或手动录入。"},
        "system_speech": speech,
        "fallback": "可导入现有 SRT/VTT 字幕或手动录入并校正时间轴。",
    }


def generate_draft_transcript(audio_path):
    whisper = _whisper_path()
    if not whisper:
        return {"available": False, "reason": "未找到 whisper.cpp，可导入 SRT/VTT 或手动录入。", "turns": []}
    model = os.environ.get("EARCRAFT_WHISPER_MODEL")
    if not model or not Path(model).is_file():
        return {"available": False, "reason": "请通过 EARCRAFT_WHISPER_MODEL 指定本地模型文件。", "turns": []}
    audio = Path(audio_path)
    if not audio.is_file():
        return {"available": False, "reason": "找不到音频文件。", "turns": []}
    try:
        result = subprocess.run(
            [whisper, "-m", str(Path(model).resolve()), "-f", str(audio.resolve())],
            capture_output=True, encoding="utf-8", errors="replace", timeout=300, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"available": False, "reason": "无法启动 whisper.cpp 或转录超时。", "turns": []}
    turns = []
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            match = _WHISPER_LINE.fullmatch(line.strip())
            if match:
                start, end = map(_milliseconds, match.groups()[:2])
                turns.append(_turn(f"turn-{len(turns) + 1}", "", start, end, match[3].strip(), "draft"))
    if not turns:
        return {"available": False, "reason": "whisper.cpp 未生成带时间戳的字幕，可检查音频和模型。", "turns": []}
    return {"available": True, "turns": turns}
