"""Offline mono PCM synthesis and sample-aligned turn mixing."""

import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import wave
from array import array
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

SAMPLE_RATE = 22050
_RATES = {"alice": 0, "ben": 0, "claire": 1, "david": 0}
_PITCH = {"alice": 1.0, "ben": 0.76, "claire": 1.09, "david": 0.80}

# The output paths are generated locally. Text is data passed over stdin.
_SAPI_BATCH = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
$jobs = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $english = $voice.GetInstalledVoices() | Where-Object {
        $_.Enabled -and $_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq 'en'
    }
    $base = $english | Where-Object { $_.VoiceInfo.Gender -eq 'Female' } | Select-Object -First 1
    if (-not $base) { $base = $english | Select-Object -First 1 }
    if (-not $base) { throw 'No English voice installed' }
    $voice.SelectVoice($base.VoiceInfo.Name)
    $format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
        22050, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
        [System.Speech.AudioFormat.AudioChannel]::Mono
    )
    foreach ($job in $jobs) {
        $voice.Rate = $job.rate
        $voice.SetOutputToWaveFile($job.path, $format)
        $voice.Speak($job.text)
        $voice.SetOutputToNull()
    }
} finally {
    $voice.Dispose()
}
"""


def _sapi_sentences(segments, work_dir):
    executable = (
        (shutil.which("pwsh") or shutil.which("pwsh.exe") or shutil.which("powershell.exe"))
        if os.name == "nt"
        else None
    )
    if not executable or not segments:
        return None
    try:
        with TemporaryDirectory(prefix=".sapi-", dir=work_dir) as temporary:
            paths = [Path(temporary).resolve() / f"{index}.wav" for index in range(len(segments))]
            jobs = [{"text": turn["text"], "rate": _RATES[turn["speaker_id"]], "path": str(path)}
                    for turn, path in zip(segments, paths)]
            result = subprocess.run(
                [executable, "-NoProfile", "-NonInteractive", "-Command", _SAPI_BATCH],
                input=json.dumps(jobs).encode("ascii"), capture_output=True, timeout=90, check=False,
            )
            if result.returncode:
                return None
            sentences = []
            for path in paths:
                with wave.open(str(path), "rb") as wav:
                    if (wav.getnchannels(), wav.getsampwidth()) != (1, 2) or not wav.getnframes():
                        return None
                    pcm = array("h", wav.readframes(wav.getnframes()))
                    if sys.byteorder == "big":
                        pcm.byteswap()
                    samples = array("f", (value / 32768 for value in pcm))
                    samples = _resample(samples, round(len(samples) * SAMPLE_RATE / wav.getframerate()))
                    sentences.append(_trim_silence(samples))
            return sentences
    except (OSError, EOFError, wave.Error, subprocess.TimeoutExpired):
        return None


# Formants in Hz and typical phone durations in milliseconds. Diphthongs use
# two targets, with the second held briefly as in connected speech.
_VOWELS = {
    "AA": (730, 1090, 2440, 102), "AE": (660, 1720, 2410, 108),
    "AH": (580, 1330, 2400, 75), "AX": (470, 1470, 2450, 48),
    "AO": (570, 840, 2410, 106), "EH": (530, 1850, 2480, 94),
    "ER": (490, 1340, 1690, 104), "IH": (390, 1990, 2550, 76),
    "IY": (270, 2290, 3010, 104), "UH": (440, 1020, 2240, 73),
    "UW": (300, 870, 2240, 104), "M": (280, 1120, 2200, 62),
    "N": (285, 1640, 2560, 53), "NG": (300, 1950, 2290, 62),
    "L": (390, 1350, 2760, 52), "R": (355, 1260, 1610, 57),
    "W": (290, 790, 2190, 42), "Y": (295, 2150, 2800, 42),
}
_GLIDES = {"AY": ("AA", "IH"), "AW": ("AA", "UH"), "EY": ("EH", "IY"),
           "OW": ("AO", "UW"), "OY": ("AO", "IH")}
_CONSONANTS = {
    "B": 48, "D": 45, "G": 48, "P": 63, "T": 60, "K": 65,
    "F": 73, "V": 62, "TH": 68, "DH": 46, "S": 78, "Z": 68, "SH": 79,
    "ZH": 72, "CH": 76, "JH": 67, "HH": 50,
}
_LEXICON = {
    key: value.split() for key, value in (
        ("a", "AX"), ("an", "AX N"), ("the", "DH AX"), ("to", "T AX"),
        ("of", "AX V"), ("and", "AX N D"), ("i", "AY"), ("you", "Y UW"),
        ("your", "Y AO R"), ("we", "W IY"), ("our", "AW R"), ("where", "W EH R"),
        ("is", "IH Z"), ("are", "AA R"), ("were", "W ER"), ("was", "W AX Z"),
        ("has", "HH AE Z"), ("as", "AE Z"), ("his", "HH IH Z"), ("does", "D AH Z"),
        ("do", "D UW"), ("done", "D AH N"), ("been", "B IH N"), ("being", "B IY IH NG"),
        ("one", "W AH N"), ("two", "T UW"), ("four", "F AO R"), ("new", "N UW"),
        ("could", "K UH D"), ("couldn't", "K UH D AX N T"), ("would", "W UH D"),
        ("wouldn't", "W UH D AX N T"), ("should", "SH UH D"), ("can't", "K AE N T"),
        ("don't", "D OW N T"), ("won't", "W OW N T"), ("didn't", "D IH D AX N T"),
        ("gonna", "G AH N AX"), ("going", "G OW IH NG"), ("you'll", "Y UW L"),
        ("i'm", "AY M"), ("i've", "AY V"), ("i'll", "AY L"), ("we'll", "W IY L"),
        ("we're", "W IH R"), ("we've", "W IY V"), ("that's", "DH AE T S"),
        ("it's", "IH T S"), ("let's", "L EH T S"), ("there", "DH EH R"),
        ("their", "DH EH R"), ("they", "DH EY"), ("them", "DH EH M"),
        ("some", "S AH M"), ("come", "K AH M"), ("comes", "K AH M Z"),
        ("said", "S EH D"), ("says", "S EH Z"), ("any", "EH N IY"), ("many", "M EH N IY"),
        ("close", "K L OW Z"), ("please", "P L IY Z"), ("window", "W IH N D OW"),
        ("door", "D AO R"), ("open", "OW P AX N"), ("stand", "S T AE N D"),
        ("draft", "D R AE F T"), ("actually", "AE K CH UW AX L IY"),
        ("client", "K L AY AX N T"), ("today", "T AX D EY"), ("tomorrow", "T AX M AA R OW"),
        ("before", "B IH F AO R"), ("left", "L EH F T"), ("read", "R IY D"),
        ("friday", "F R AY D EY"), ("tuesday", "T UW Z D EY"), ("launch", "L AO N CH"),
        ("mobile", "M OW B AX L"), ("build", "B IH L D"), ("builds", "B IH L D Z"),
        ("data", "D EY T AX"), ("rate", "R EY T"), ("percent", "P ER S EH N T"),
        ("notice", "N OW T AX S"), ("customer", "K AH S T AX M ER"),
        ("customers", "K AH S T AX M ER Z"), ("minute", "M IH N AX T"),
        ("hour", "AW ER"), ("hours", "AW ER Z"), ("freeze", "F R IY Z"),
        ("hotfix", "HH AA T F IH K S"), ("verify", "V EH R AX F AY"),
        ("review", "R IH V Y UW"), ("sign", "S AY N"), ("slightly", "S L AY T L IY"),
        ("though", "DH OW"), ("through", "TH R UW"), ("enough", "IH N AH F"),
        ("hesitant", "HH EH Z AX T AX N T"), ("meeting", "M IY T IH NG"),
        ("because", "B IH K AO Z"), ("really", "R IH L IY"), ("over", "OW V ER"),
        ("keep", "K IY P"), ("give", "G IH V"), ("live", "L AY V"),
        ("first", "F ER S T"), ("second", "S EH K AX N D"), ("only", "OW N L IY"),
        ("very", "V EH R IY"), ("people", "P IY P AX L"), ("another", "AX N AH DH ER"),
        ("together", "T AX G EH DH ER"), ("wrong", "R AO NG"), ("right", "R AY T"),
        ("write", "R AY T"), ("once", "W AH N S"), ("again", "AX G EH N"),
        ("section", "S EH K SH AX N"), ("question", "K W EH S CH AX N"),
    )
}
_GRAPHEMES = {
    "tion": "SH AX N", "sion": "ZH AX N", "tch": "CH", "dge": "JH", "igh": "AY",
    "sh": "SH", "ch": "CH", "th": "TH", "ph": "F", "ng": "NG", "ck": "K",
    "qu": "K W", "wr": "R", "kn": "N", "wh": "W", "ee": "IY", "ea": "IY",
    "oo": "UW", "ai": "EY", "ay": "EY", "oa": "OW", "ow": "OW", "ou": "AW",
    "oi": "OY", "oy": "OY", "au": "AO", "aw": "AO", "er": "ER", "ir": "ER",
    "ur": "ER", "ar": "AA R", "or": "AO R", "ly": "L IY",
    "a": "AE", "b": "B", "c": "K", "d": "D", "e": "EH", "f": "F", "g": "G",
    "h": "HH", "i": "IH", "j": "JH", "k": "K", "l": "L", "m": "M", "n": "N",
    "o": "AA", "p": "P", "q": "K", "r": "R", "s": "S", "t": "T", "u": "AH",
    "v": "V", "w": "W", "x": "K S", "y": "Y", "z": "Z",
}
_LONG_VOWELS = dict(a="EY", e="IY", i="AY", o="OW", u="UW")
_SONORANTS = frozenset(("M", "N", "NG", "L", "R", "W", "Y"))


@lru_cache(maxsize=2048)
def _phones(word):
    if word in _LEXICON:
        return _LEXICON[word]
    word = word.replace("'", "")
    result = []
    index = 0
    while index < len(word):
        remaining = word[index:]
        char = remaining[0]
        if remaining == "e" and len(word) > 2:
            break
        if len(remaining) > 1 and remaining[1] in "eiy" and char in "cg":
            result.append("S" if char == "c" else "JH")
            index += 1
            continue
        if char in _LONG_VOWELS and re.fullmatch(r"[aeiou][^aeiou]e", remaining):
            result.append(_LONG_VOWELS[char])
            index += 1
            continue
        if remaining == "y":
            result.append("IY")
            break
        for size in (4, 3, 2, 1):
            key = remaining[:size]
            if len(key) == size and key in _GRAPHEMES:
                result.extend(_GRAPHEMES[key].split())
                index += size + int(size == 1 and char not in "aeiou" and remaining[1:2] == char)
                break
    return result


@lru_cache(maxsize=128)
def _formant_cycle(phone):
    *formants, _ = _VOWELS[phone]
    amplitudes = []
    for harmonic in range(1, 25):
        frequency = 175 * harmonic
        resonance = sum(gain / (1 + ((frequency - center) / width) ** 2)
                        for center, gain, width in zip(formants, (1, 0.65, 0.35), (90, 125, 180)))
        amplitudes.append(resonance / math.sqrt(harmonic))
    norm = sum(amplitudes)
    return [sum(amp * math.sin(math.tau * phase * harmonic / 256)
                for harmonic, amp in enumerate(amplitudes, 1)) / norm for phase in range(256)]


def _fallback_sentence(text, rate):
    rng = random.Random(text)
    samples = array("f")
    phase = 0.0
    noise_history = 0.0
    tokens = re.findall(r"[a-z]+(?:'[a-z]+)*|[,.?!;:]", text.lower().replace("’", "'"))
    follows_question = text.rstrip().endswith("?")
    for index, token in enumerate(tokens):
        if len(token) == 1 and token in ",.?!;:":
            samples.extend(array("f", [0]) * round(SAMPLE_RATE * (0.09 if token in ",;:" else 0.10)))
            continue
        pitch = 177 + 13 * math.cos(math.pi * index / max(1, len(tokens))) + rng.uniform(-8, 8)
        if follows_question and index > len(tokens) * 0.65:
            pitch += 30 * index / len(tokens)
        for phone in _phones(token):
            parts = _GLIDES.get(phone, (phone,))
            for part in parts:
                formant = _VOWELS.get(part)
                duration = formant[-1] if formant else _CONSONANTS[part]
                if len(parts) > 1:
                    duration *= 0.62
                count = round(SAMPLE_RATE * duration / (1000 + 95 * rate))
                cycle = _formant_cycle(part) if formant else None
                voiced = part in ("B", "D", "G", "V", "DH", "Z", "ZH", "JH")
                stop = part in ("B", "D", "G", "P", "T", "K")
                for sample in range(count):
                    progress = sample / count
                    phase = (phase + pitch * (1.035 - 0.07 * progress) / SAMPLE_RATE) % 1
                    envelope = min(1.0, progress * 8, (1 - progress) * 9)
                    if cycle:
                        value = cycle[int(phase * 256)] * (0.56 if part in _SONORANTS else 0.78)
                    else:
                        noise = rng.uniform(-1, 1)
                        if part in ("S", "Z", "T", "F"):
                            noise = (noise - noise_history) * 0.65
                        noise_history = noise_history * 0.55 + noise * 0.45
                        burst = max(0, 1 - abs(progress - 0.75) * 4) if stop else 1.0
                        value = noise * burst * 0.27
                        if voiced:
                            value += 0.13 * math.sin(math.tau * phase)
                    samples.append(value * envelope)
        samples.extend(array("f", [0]) * (SAMPLE_RATE // 140))
    return samples


def _trim_silence(samples):
    threshold = max(map(abs, samples), default=0) * 0.007
    first = next((index for index, value in enumerate(samples) if abs(value) > threshold), None)
    if first is None:
        return samples
    trailing = next(index for index, value in enumerate(reversed(samples)) if abs(value) > threshold)
    margin = SAMPLE_RATE // 100
    return samples[max(0, first - margin):len(samples) - max(0, trailing - margin)]


def _resample(samples, length):
    if length == len(samples):
        return samples
    if not samples or length <= 0:
        return array("f")
    result = array("f")
    step = len(samples) / length
    last = len(samples) - 1
    for index in range(length):
        position = index * step
        left = int(position)
        result.append(samples[left] + (samples[min(left + 1, last)] - samples[left]) * (position - left))
    return result


def stretch_duration(samples, length):
    """Change duration with waveform-similarity overlap-add, preserving pitch."""
    if length == len(samples):
        return samples
    hop = SAMPLE_RATE * 20 // 1000
    if min(length, len(samples)) < 3 * hop:
        return _resample(samples, length)
    window = 2 * hop
    search = SAMPLE_RATE * 7 // 1000
    output = array("f", samples[:window])
    last_start = len(samples) - window
    ratio = last_start / (length - window)
    for start in range(hop, length - hop, hop):
        center = min(last_start, round(start * ratio))
        reference = output[start:start + hop:8]

        def similarity(candidate):
            portion = samples[candidate:candidate + hop:8]
            dot = sum(a * b for a, b in zip(reference, portion))
            return dot / math.sqrt(sum(value * value for value in portion) + 1e-8)

        search_range = range(max(0, center - search), min(last_start, center + search) + 1, 9)
        best = max((*search_range, center), key=similarity) if any(reference) else center
        for index in range(hop):
            fraction = index / hop
            output[start + index] = output[start + index] * (1 - fraction) + samples[best + index] * fraction
        output.extend(samples[best + hop:best + window])
    return output[:length]


def _voice(samples, speaker, seed):
    pitch = _PITCH[speaker]
    if pitch != 1.0:
        samples = stretch_duration(_resample(samples, round(len(samples) / pitch)), len(samples))
    rng = random.Random(seed)
    low = high = bass = room = 0.0
    delay = round(SAMPLE_RATE * 0.026)
    hp = 1 - math.exp(-math.tau * 320 / SAMPLE_RATE)
    lp = 1 - math.exp(-math.tau * 3400 / SAMPLE_RATE)
    result = array("f")
    for index, sample in enumerate(samples):
        if speaker == "ben":
            bass += 0.045 * (sample - bass)
            sample += 0.22 * bass
        elif speaker == "claire":
            room = 0.95 * room + 0.05 * rng.uniform(-1, 1)
            sample += (0.13 * samples[index - delay] if index >= delay else 0) + 0.026 * room
        elif speaker == "david":
            low += hp * (sample - low)
            high += lp * (sample - low - high)
            sample = 1.45 * high + 0.011 * rng.uniform(-1, 1)
        result.append(sample)
    peak = max(map(abs, result), default=0.0)
    gain = min(3.0, 0.63 / peak) if peak else 1.0
    fade = min(round(SAMPLE_RATE * 0.005), len(result) // 2)
    for index in range(fade):
        factor = index / fade
        result[index] *= factor
        result[-index - 1] *= factor
    return array("f", (value * gain for value in result))


def synthesize_segments(segments, work_dir):
    """Render one batch, returning segment dicts with 22050 Hz float PCM and engine name."""
    jobs = []
    for turn in segments:
        parts = turn.get("parts")
        if parts:
            jobs.extend({"text": text, "speaker_id": turn["speaker_id"]} for _, text in parts)
        else:
            jobs.append(turn)
    base = _sapi_sentences(jobs, work_dir)
    engine = "windows_sapi" if base is not None else "python_formant"
    if base is None:
        base = [_fallback_sentence(job["text"], _RATES[job["speaker_id"]]) for job in jobs]
    tracks = iter(base)
    rendered = []
    for original in segments:
        turn = dict(original)
        parts = turn.pop("parts", None)
        if parts:
            pcm = array("f")
            anchors = {}
            for key, text in parts:
                start = len(pcm)
                pcm.extend(_voice(_trim_silence(next(tracks)), turn["speaker_id"], text))
                if key:
                    anchors[key] = (start, len(pcm), text)
                pause_ms = 100 if text.strip().endswith(",") else 16
                pcm.extend(array("f", [0]) * round(SAMPLE_RATE * pause_ms / 1000))
            turn["anchors"] = anchors
        else:
            pcm = _voice(next(tracks), turn["speaker_id"], turn["text"])
        rendered.append({**turn, "samples": pcm})
    return rendered, engine


def mix_timeline(segments, gap_and_overlap_spec=None):
    """Mix 22050 Hz mono float PCM. Each integer offset is relative to the prior turn's end.

    Pass a sequence of offsets or a mapping keyed by turn_id. A segment may also set
    offset_ms directly. Returns WAV bytes and turn records rounded from sample positions.
    """
    spec = gap_and_overlap_spec
    if spec is not None and not isinstance(spec, dict) and len(spec) != len(segments):
        raise ValueError("每个片段须对应一个偏移量")
    mix = array("f")
    turns = []
    last_start = last_end = 0
    for index, segment in enumerate(segments):
        default = segment.get("offset_ms", 0)
        if isinstance(spec, dict):
            offset = spec.get(segment["turn_id"], default)
        else:
            offset = default if spec is None else spec[index]
        if type(offset) is not int:
            raise ValueError("offset_ms 须为整数")
        samples = segment["samples"]
        if not samples:
            raise ValueError("片段音频不能为空")
        start = last_end + round(offset * SAMPLE_RATE / 1000)
        if start < last_start:
            raise ValueError("片段的开始时间不可早于上一句的开始时间")
        end = start + len(samples)
        overlap_end = min(len(mix), end)
        for position in range(start, overlap_end):
            mix[position] += samples[position - start]
        if start > len(mix):
            mix.extend(array("f", [0]) * (start - len(mix)))
        mix.extend(samples[max(0, overlap_end - start):])
        last_start, last_end = start, end
        turn = {key: value for key, value in segment.items() if key not in ("samples", "offset_ms", "anchors")}
        turn.update(start_ms=round(start * 1000 / SAMPLE_RATE), end_ms=round(end * 1000 / SAMPLE_RATE))
        if segment.get("anchors"):
            turn["audio_spans"] = {
                key: {"start_ms": round((start + first) * 1000 / SAMPLE_RATE),
                      "end_ms": round((start + last) * 1000 / SAMPLE_RATE), "quote": quote}
                for key, (first, last, quote) in segment["anchors"].items()
            }
        turns.append(turn)
    # Leave headroom during interruptions while retaining the signal from both tracks.
    pcm = array("h", (round(32767 * max(-1.0, min(1.0, value))) for value in mix))
    if sys.byteorder == "big":
        pcm.byteswap()
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        wav.writeframes(pcm.tobytes())
    return output.getvalue(), turns
