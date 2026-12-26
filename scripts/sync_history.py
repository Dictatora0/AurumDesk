"""Explicit operator entry point. Dates are Shanghai exchange dates."""

from argparse import ArgumentParser
from datetime import date
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.database import init_db
from app.official import sync, coverage
from app.local_store import connect

if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("start", type=date.fromisoformat)
    parser.add_argument("end", type=date.fromisoformat)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    init_db()
    print("新增或修订", sync(args.start, args.end, args.refresh))
    with connect() as db:
        print(coverage(db))
