"""Explicit, offline entry point. No application default database or legacy fallback."""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys


def main():
    parser = argparse.ArgumentParser(
        description="停服后备份并重新建账，或从本工具的完整备份恢复。",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--database", required=True, type=Path, help="现有工作库的绝对路径"
    )
    parser.add_argument("--restore", type=Path, help="本工具生成的完整备份绝对路径")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--confirm-rebuild", action="store_true", help="确认备份并清空个人账本"
    )
    action.add_argument(
        "--confirm-restore", action="store_true", help="确认先备份当前库后整体恢复"
    )
    args = parser.parse_args()
    if args.confirm_restore != bool(args.restore):
        parser.error("--restore 与 --confirm-restore 必须一起使用")

    # Do this before importing config or the application's storage modules.
    os.environ.update(
        GOLDPRICE_ENV_FILE="",
        GOLDPRICE_LEGACY="",
        GOLDPRICE_OFFLINE="1",
        GOLDPRICE_HOME=str(args.database.parent),
        DATABASE_PATH=str(args.database),
        ENABLE_NOTIFICATION="false",
        LOG_TO_POSTGRES="false",
        REDIS_ENABLED="false",
    )
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.ledger.rebuild import rebuild_book, restore_book

    try:
        if args.restore:
            result = restore_book(
                args.database, args.restore, confirm=args.confirm_restore
            )
        else:
            result = rebuild_book(args.database, confirm=args.confirm_rebuild)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        parser.exit(1, f"操作未完成。{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
