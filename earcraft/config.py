import os
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path


def _directory_writable(directory):
    try:
        with tempfile.TemporaryFile(dir=directory):
            pass
        return True
    except OSError:
        return False


def _copy_initial_resources(exe_dir, bundle_dir, writable_root):
    """Populate fallback storage without replacing the user's existing files."""
    source_media = exe_dir / "media"
    if not source_media.is_dir():
        source_media = bundle_dir / "media"
    if source_media.is_dir():
        for source in source_media.rglob("*"):
            if not source.is_file() or source.is_symlink():
                continue
            target = writable_root / "media" / source.relative_to(source_media)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with target.open("xb") as output, source.open("rb") as input_file:
                    try:
                        shutil.copyfileobj(input_file, output)
                    except BaseException:
                        output.close()
                        target.unlink()
                        raise
            except FileExistsError:
                pass
    target_db = writable_root / "data" / "earcraft.sqlite3"
    source_db = exe_dir / "data" / "earcraft.sqlite3"
    if not source_db.is_file():
        source_db = bundle_dir / "data" / "earcraft.sqlite3"
    if source_db.is_file() and not target_db.exists():
        target_db.parent.mkdir(parents=True, exist_ok=True)
        # Back up SQLite rather than copying a possibly active WAL database.
        with tempfile.TemporaryDirectory(dir=target_db.parent) as temporary:
            snapshot = Path(temporary) / "initial.sqlite3"
            with closing(sqlite3.connect(source_db.as_uri() + "?mode=ro", uri=True)) as source:
                with closing(sqlite3.connect(snapshot)) as destination:
                    source.backup(destination)
            try:
                # Hard-link publishes the complete snapshot atomically, without overwrite;
                # fall back to replace when hard links are disallowed (e.g. sandbox or exFAT).
                os.link(snapshot, target_db)
            except FileExistsError:
                pass
            except OSError:
                if not target_db.exists():
                    snapshot.replace(target_db)


def resolve_runtime_paths(*, frozen=None, executable=None, meipass=None, localappdata=None) -> dict:
    if frozen is None:
        frozen = getattr(sys, "frozen", False)
    if not frozen:
        root = Path(__file__).resolve().parent.parent
        return dict(project_root=root, data_dir=root / "data", media_dir=root / "media",
                    static_dir=root / "static")
    exe_dir = Path(executable or sys.executable).resolve().parent
    bundle_dir = Path(meipass or getattr(sys, "_MEIPASS", exe_dir)).resolve()
    static_dir = exe_dir / "static"
    if not static_dir.is_dir():
        static_dir = bundle_dir / "static"
    root = exe_dir
    if not _directory_writable(exe_dir):
        appdata = localappdata if localappdata is not None else os.environ.get("LOCALAPPDATA")
        root = (Path(appdata) if appdata else Path.home()) / "EarCraft"
        root.mkdir(parents=True, exist_ok=True)
        _copy_initial_resources(exe_dir, bundle_dir, root)
    return dict(project_root=root, data_dir=root / "data", media_dir=root / "media",
                static_dir=static_dir)


_PATHS = resolve_runtime_paths()
PROJECT_ROOT = _PATHS["project_root"]
DATA_DIR = _PATHS["data_dir"]
MEDIA_DIR = _PATHS["media_dir"]
STATIC_DIR = _PATHS["static_dir"]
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
