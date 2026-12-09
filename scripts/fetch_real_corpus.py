"""Run from any working directory with the Python standard library only."""

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from earcraft.db import EarCraftDB
from earcraft.real_corpus import (ingest_ami_meeting_pack, ingest_librispeech_pack,
                                 ingest_starter_preset, ingest_tatoeba_pack)


def local_path(value):
    path = (ROOT / value).resolve()
    if not path.is_relative_to(ROOT):
        raise argparse.ArgumentTypeError("路径必须位于 EarCraft 工作目录内")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description="EarCraft 真实开源真人音频拉取工具（零第三方依赖）")
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--preset", choices=["starter"])
    choice.add_argument("--corpus", choices=["ami", "librispeech", "tatoeba"])
    parser.add_argument("--query")
    parser.add_argument("--meeting", default="EN2002a")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--db", type=local_path, default=ROOT / "data/earcraft.sqlite3")
    parser.add_argument("--media-dir", type=local_path, default=ROOT / "media")
    parser.add_argument("--license-csv", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="联网解析与验证音频，预览统计，不写文件和数据库")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit 必须大于零")
    db = None
    try:
        if not args.dry_run:
            db = EarCraftDB(args.db)
        common = dict(dry_run=args.dry_run)
        if args.preset:
            reports = ingest_starter_preset(db, args.media_dir, meeting_id=args.meeting,
                                            limit=args.limit, query=args.query, **common)
        elif args.corpus == "ami":
            reports = [ingest_ami_meeting_pack(db, args.media_dir, meeting_id=args.meeting,
                                              limit=args.limit or 22, **common)]
        elif args.corpus == "librispeech":
            reports = [ingest_librispeech_pack(db, args.media_dir, query=args.query, limit=args.limit or 3, **common)]
        else:
            reports = [ingest_tatoeba_pack(db, args.media_dir, query=args.query, limit=args.limit or 4,
                                          license_csv=args.license_csv, **common)]
        print("真实语料解析预览（未写入）" if args.dry_run else "真实语料拉取与入库完成")
        for report in reports:
            print(f"{report['pack_id']}：{report['clips']} 个素材，{report['speakers']} 位说话人，"
                  f"总时长 {report['duration_ms'] / 1000:.3f} 秒；授权：{' / '.join(report['licenses']) or '无'}")
            print("  本次 upsert 记录：" + "，".join(f"{key}={value}" for key, value in report["records"].items()))
            for field in ("message", "transfer_basis"):
                if report.get(field):
                    print("  " + report[field])
        return 0
    except (OSError, ValueError, KeyError) as error:
        print("拉取失败：" + str(error), file=sys.stderr)
        return 1
    finally:
        if db is not None:
            db.close()


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
