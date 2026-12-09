"""Export the desktop catalog and media as a self-contained WebView bundle."""

import argparse
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from earcraft.api import _resolve_path
from earcraft.db import EarCraftDB
from earcraft.seed import PACK_METADATA, seed_db

TARGETS = {
    "harmonyos": ROOT / "apps/harmonyos/entry/src/main/resources/rawfile/web",
    "android": ROOT / "apps/android/app/src/main/assets/web",
}
TABLES = ("clips", "listening_points", "tasks")
STATIC_FILES = ("favicon.svg", "styles.css", "l0_svgs.js", "app.js", "manifest.webmanifest", "sw.js")


def read_catalog(path):
    if not path.is_file() or path.stat().st_size == 0:
        return None
    # A closed catalog needs no WAL sidecars. An active writer's WAL must be read.
    uri = path.as_uri() + "?mode=ro"
    if not path.with_name(path.name + "-wal").exists():
        uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='clips'").fetchone():
            return None
        return {
            table: [EarCraftDB._decode(table, row) for row in
                    db.execute(f"SELECT * FROM {table} ORDER BY created_at, id")]
            for table in TABLES
        }


def export_catalog():
    db_path = ROOT / "data/earcraft.sqlite3"
    seed = read_catalog(db_path)
    if seed is None or not seed["clips"]:
        with closing(EarCraftDB(db_path)) as db:
            with db.transaction():
                if not db.count("clips"):
                    seed_db(db, ROOT / "media")
        seed = read_catalog(db_path)
    return {**seed, "pack_metadata": PACK_METADATA}


def offline_index():
    source = (ROOT / "static/index.html").read_text(encoding="utf-8")
    source = source.replace('  <link rel="manifest" href="/manifest.webmanifest">\n',
                            '  <meta http-equiv="Content-Security-Policy" content="default-src \'self\'; '
                            "style-src 'self' 'unsafe-inline'; media-src 'self' blob:; "
                            'frame-src \'none\'; object-src \'none\'; base-uri \'none\'; form-action \'none\'">\n')
    source = source.replace('<script defer src="/app.js"></script>',
                            '<script defer src="./offline_engine.js"></script>\n'
                            '  <script defer src="/app.js"></script>')
    for name in STATIC_FILES:
        source = source.replace(f'="/{name}"', f'="./{name}"')
    return source


def media_files(seed):
    media = (ROOT / "media").resolve()
    files = {}
    for clip in seed["clips"]:
        ref = clip["asset_ref"]
        if not ref:
            continue
        source = _resolve_path(media, ref)
        if not source.is_file() or source.stat().st_size == 0:
            raise FileNotFoundError(f"片段 {clip['id']} 缺少音频文件：{ref}")
        files[source.relative_to(media)] = source
    return files


def write_bundle(destination, seed, index, media):
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    seed_path = destination / "bundle_seed.json"
    if seed_path.is_file():
        previous = json.loads(seed_path.read_text(encoding="utf-8"))
        media_root = (destination / "media").resolve()
        for old in {_resolve_path(media_root, clip["asset_ref"])
                    for clip in previous["clips"] if clip["asset_ref"]}:
            if old.relative_to(media_root) not in media and old.is_file():
                old.unlink()
    outputs = []
    for name in STATIC_FILES:
        outputs.append(Path(shutil.copyfile(ROOT / "static" / name, destination / name)))
    outputs.append(Path(shutil.copyfile(ROOT / "apps/shared/offline_engine.js", destination / "offline_engine.js")))
    (destination / "index.html").write_text(index, encoding="utf-8")
    seed_path.write_text(json.dumps(seed, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    outputs.extend((destination / "index.html", seed_path))
    for relative, source in media.items():
        target = destination / "media" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        outputs.append(Path(shutil.copyfile(source, target)))
    print(f"{destination} | {len(outputs)} files | {sum(path.stat().st_size for path in outputs):,} bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("all", *TARGETS), default="all")
    parser.add_argument("--output", type=Path, help="输出一份独立 WebView 资源包到指定目录")
    args = parser.parse_args()
    if args.output is None:
        targets = TARGETS.values() if args.target == "all" else (TARGETS[args.target],)
    else:
        output = args.output.resolve()
        if output.is_relative_to(ROOT / "static") or (ROOT / "static").is_relative_to(output):
            parser.error("--output 须指向独立目录，不能覆盖 static 或项目根目录")
        targets = (output,)
    seed = export_catalog()
    index = offline_index()
    media = media_files(seed)
    for target in targets:
        write_bundle(target, seed, index, media)


if __name__ == "__main__":
    main()
