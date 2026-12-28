"""Offline migration rehearsal and timing of the actual /today HTTP handler."""

import argparse
import json
import os
from decimal import Decimal
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def run(root, packaged=False):
    path = root / "synthetic.db"
    os.environ.update(
        DATABASE_PATH=str(path),
        GOLDPRICE_HOME=str(root),
        GOLDPRICE_LEGACY="",
        GOLDPRICE_ENV_FILE="",
        GOLDPRICE_OFFLINE="1",
        ENABLE_NOTIFICATION="false",
    )
    from fastapi.testclient import TestClient
    from app.access import TOKEN
    from app.collectors.funds import CATALOG
    from app.ledger import schema, store, plans, budgets
    from app.ledger.core import normalize, replay
    from app.local_store import initialize, connect, verify, snapshot
    from app.main import app

    with patch.object(schema, "migrations", return_value=schema.migrations()[:4]):
        initialize(path)
    with connect(write=True) as db:
        sample = normalize(
            dict(
                kind="gold",
                quantity="2",
                amount="1220",
                fee="2",
                side="buy",
                external_id="synthetic-0",
                at="2026-06-10",
                channel="合成样本",
            )
        )
        store.activate(db, [sample])
        key = store.insert(db, sample)
        plans.create(
            db, "合成计划", "650", [SimpleNamespace(target="620", budget="2000")]
        )
        plans.link(db, 1, key)
        fund = next(k for k in CATALOG if k.startswith("fund:"))
        db.execute(
            """INSERT INTO fund_orders(asset,amount,channel,at,status,updated)
              VALUES(?,'500.00','测试','2026-06-10 10:00:00','pending',1)""",
            (fund,),
        )
        store.finish(db)

    def audit(source, version):
        with connect(source) as db:
            verify(db)
            assert (
                db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
                == version
            )
            entries = store.active(db)
            pos = replay(entries)["gold"]
            assert (
                len(entries) == 1
                and pos.quantity == 2
                and pos.cost == 1222
                and entries[0]["fee"] == "2.00"
            )
            assert (
                db.execute("SELECT spent FROM plan_batches").fetchone()[0] == "1222.00"
            )
            assert (
                db.execute(
                    "SELECT amount FROM fund_orders WHERE status='pending'"
                ).fetchone()[0]
                == "500.00"
            )
            if version == 10:
                assert budgets.summary(db)["period"] is None
                assert (
                    db.execute("SELECT count(*) FROM decision_displays").fetchone()[0]
                    == 0
                )
                assert [
                    r[0]
                    for r in db.execute(
                        "SELECT checksum FROM schema_migrations WHERE version>1 ORDER BY version"
                    )
                ] == [schema.checksum(ddl) for _, ddl in schema.migrations()]

    audit(path, 5)
    cmd = (
        [
            str(
                ROOT
                / "tmp/mac/AurumDesk.app/Contents/Resources/service/AurumDeskService"
            )
        ]
        if packaged
        else [sys.executable, "run.py"]
    )
    for _ in range(2):
        subprocess.run([*cmd, "--init-db"], cwd=ROOT, check=True, timeout=60)
        audit(path, 10)
    (backup,) = (root / "backups").glob("before-notifications-*.db")
    restored = root / "restored.db"
    snapshot(backup, restored)
    audit(restored, 5)
    print(
        "v5 -> v10 twice, restored v5: OK; 1 trade, 2g, cost / spent 1222, fee 2, pending 500"
    )
    with connect(write=True) as db:
        count = 3000
        for i in range(1, count):
            store.insert(db, dict(sample, external_id=f"synthetic-{i}"))
        store.finish(db)
        budgets.start_period(db, "2026-06-01", Decimal(4000000))
        assert len(store.active(db)) == count
    client = TestClient(
        app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + TOKEN}
    )
    times = []
    for _ in range(105):
        t0 = time.perf_counter()
        r = client.get("/api/v2/today")
        times.append((time.perf_counter() - t0) * 1000)
        r.raise_for_status()
        d = r.json()
        assert d["budget"]["balance"] == "333500.00"
        assert d["performance"]["items"][0]["quantity"] == "6000"
    client.close()
    samples = sorted(times[5:])
    print(
        json.dumps(
            dict(
                rows=count,
                runs=len(samples),
                p50_ms=round(samples[49], 2),
                p95_ms=round(samples[94], 2),
                max_ms=round(samples[-1], 2),
            )
        )
    )
    if samples[94] > 500:
        raise SystemExit("p95 exceeded 500 ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--packaged",
        action="store_true",
        help="用构建目录下的随包服务执行两次升级，接口计时仍使用源码",
    )
    parser.add_argument(
        "--scale",
        action="store_true",
        help="另测 1 万笔混合交易，含 HTTP 与 Chrome 浏览器验收",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aurumdesk-rehearsal-") as temp:
        run(Path(temp), args.packaged)
    if args.scale:
        subprocess.run(
            [sys.executable, str(ROOT / "scripts/check_scale.py")]
            + (["--packaged"] if args.packaged else []),
            check=True,
        )
