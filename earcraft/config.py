from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
MEDIA_DIR = PROJECT_ROOT / "media"
STATIC_DIR = PROJECT_ROOT / "static"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

SKILL_LINES = ("语流识别", "连续理解", "跨口音与声场适应", "语用与互动修复")
ATTEMPT_MODES = ("first_practice", "same_clip_recovery", "next_day_transfer")
TEXT_STATUSES = ("verified", "draft", "missing")

MIME_TYPES = {
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".webm": "video/webm",
    ".mp4": "video/mp4",
}
