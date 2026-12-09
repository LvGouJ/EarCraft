"""Build the Python-free Windows desktop distribution, or stage its resources."""

import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from earcraft.api import _resolve_path
from earcraft.db import _SCHEMA

TABLES = ("clips", "listening_points", "tasks")
AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".webm", ".mp4"}


def stage_bundle(destination):
    destination = Path(destination).resolve()
    if not destination.is_relative_to(ROOT) or destination == ROOT:
        raise ValueError("输出目录须位于项目内的独立目录")
    for protected in ("earcraft", "scripts", "tests", "static", "media", "data", "apps", ".git", ".github"):
        source = ROOT / protected
        if destination.is_relative_to(source) or source.is_relative_to(destination):
            raise ValueError(f"输出目录不能覆盖 {protected}")
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("资源暂存目录须为空，避免覆盖已有文件")
    destination.mkdir(parents=True, exist_ok=True)
    db_path = destination / "data" / "earcraft.sqlite3"
    db_path.parent.mkdir()
    source_path = ROOT / "data" / "earcraft.sqlite3"
    uri = source_path.as_uri() + "?mode=ro"
    if not source_path.with_name(source_path.name + "-wal").exists():
        uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(db_path)) as target:
        source.execute("BEGIN")
        target.executescript(_SCHEMA)
        with target:
            for table in TABLES:
                rows = source.execute(f"SELECT * FROM {table}")
                placeholders = ",".join("?" for _ in rows.description)
                target.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)
        refs = [row[0] for row in source.execute("SELECT asset_ref FROM clips") if row[0]]
        target.execute("PRAGMA journal_mode=DELETE")
    shutil.copytree(ROOT / "static", destination / "static")
    media_root = (ROOT / "media").resolve()
    files = set()
    for directory in ("demo", "real"):
        files.update(path for path in (media_root / directory).rglob("*")
                     if path.is_file() and path.suffix.lower() in AUDIO_SUFFIXES)
    for ref in refs:
        source = _resolve_path(media_root, ref)
        if not source.is_file():
            raise FileNotFoundError(f"素材库引用的音频不存在：{ref}")
        files.add(source)
    (destination / "media").mkdir()
    for source in sorted(files):
        relative = source.resolve().relative_to(media_root)
        target = destination / "media" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    shutil.copyfile(ROOT / "README.md", destination / "README.md")
    (destination / "启动局域网扫码版.bat").write_bytes(
        '@echo off\r\nchcp 65001 >nul\r\n"%~dp0EarCraft.exe" --lan\r\n'.encode("utf-8"))
    (destination / "使用说明.txt").write_text(
        "双击 EarCraft.exe，免装 Python，自动打开浏览器即可使用。\n"
        "默认端口被占用时会自动换空闲端口，访问地址以窗口显示为准。\n"
        "双击「启动局域网扫码版.bat」，在页面的「跨端连接」给同一 Wi-Fi 的手机/平板扫码。\n"
        "关闭窗口即停止服务并释放端口。\n"
        "解压目录可写时，素材和成绩保存在程序旁的 media/ 和 data/。\n"
        "目录只读时，自动复制初始素材到 %LOCALAPPDATA%\\EarCraft（无此变量时用用户主目录下 EarCraft）。\n",
        encoding="utf-8")
    return destination


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage-only", type=Path, metavar="DIR")
    args = parser.parse_args(argv)
    if args.stage_only is not None:
        destination = stage_bundle(args.stage_only)
        print(f"资源暂存完成：{destination}")
        return
    dist_root = (ROOT / "dist" / "windows").resolve()
    if not dist_root.is_relative_to(ROOT):
        parser.error("构建目录须位于项目内")
    dist_root.mkdir(parents=True, exist_ok=True)
    output = dist_root / "EarCraft"
    if output.resolve() != output:
        parser.error("构建输出不能是符号链接")
    archive = dist_root / "EarCraft-1.0.0-windows-x64.zip"
    # These fixed, resolved paths are confined to this project's distribution directory.
    if output.exists():
        shutil.rmtree(output)
    archive.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="windows-build-", dir=dist_root) as temporary:
        work = Path(temporary)
        staged = stage_bundle(work / "stage")
        command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
                   "--console", "--name", "EarCraft", "--distpath", str(dist_root),
                   "--workpath", str(work / "build"), "--specpath", str(work)]
        for module in ("tkinter", "unittest", "starlette", "uvicorn", "numpy", "scipy", "matplotlib", "PIL"):
            command.extend(("--exclude-module", module))
        command.append(str(ROOT / "server.py"))
        environment = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(work / "cache"),
                           TMP=str(work), TEMP=str(work), PYTHONDONTWRITEBYTECODE="1")
        subprocess.run(command, cwd=ROOT, env=environment, check=True)
        shutil.copytree(staged, output, dirs_exist_ok=True)
        files = sorted(path for path in output.rglob("*") if path.is_file())
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for path in files:
                bundle.write(path, path.relative_to(dist_root))
    print(f"{archive} | {len(files)} files | {archive.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
