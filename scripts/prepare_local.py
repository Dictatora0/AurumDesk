"""Create a fresh work DB from the original DB and an optional already verified daily archive."""

import argparse
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.local_store import initialize, connect, verify
from config import settings, LEGACY
from app.official import coverage


def prepare(path, legacy, history=None):
    path = Path(path)
    if path.exists():
        raise FileExistsError("工作库已存在，拒绝覆盖。请使用 sync_history.py 增量补录")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        stage = Path(folder) / "initial.db"
        initialize(stage, legacy)
        with connect(stage, write=True) as new:
            if history:
                # Copy public bar data only, never copy another installation's alert or position state.
                with connect(history) as old:
                    for name in ("daily_bars", "bar_revisions", "sync_runs"):
                        cursor = old.execute("SELECT * FROM " + name)
                        values = ",".join(["?"] * len(cursor.description))
                        new.executemany(f"INSERT INTO {name} VALUES({values})", cursor)
            verify(new)
            spans = coverage(new)
            print(
                "日线覆盖", [(s["year"], s["count"], len(s["missing"])) for s in spans]
            )
            if legacy:
                with connect(legacy) as source:
                    for table in (
                        "price_history",
                        "price_sources",
                        "position_state",
                        "custom_alert_rules",
                        "notification_delivery_logs",
                        "analysis_signals",
                        "advice_snapshots",
                    ):
                        if source.execute(
                            "SELECT 1 FROM sqlite_master WHERE name=?", (table,)
                        ).fetchone():
                            query = f"SELECT count(*) FROM {table}"
                            if (
                                source.execute(query).fetchone()[0]
                                != new.execute(query).fetchone()[0]
                            ):
                                raise ValueError("原库发生变化，暂停切换")
                print("旧表数量逐项相符")
        for backup in (stage.parent / "backups").glob("*.db"):
            dest = path.parent / "backups" / backup.name
            dest.parent.mkdir(exist_ok=True, mode=0o700)
            os.link(backup, dest)
        os.link(stage, path)
    print("已创建", path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", type=Path)
    args = parser.parse_args()
    prepare(settings.database_path, LEGACY, args.history)
