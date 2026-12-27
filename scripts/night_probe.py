"""Manual, isolated rule exercise. Only one clearly labelled test notice may leave it."""

import argparse
from contextlib import closing
from datetime import datetime
from pathlib import Path
import json
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.collectors.markets import SPOT, SH
from app.local_store import SCHEMA
from app.ledger.schema import install_after
from app.monitoring.events import quiet_period, evaluate, dispatch
from scripts.check_local import client


def exercise(call, clock=time.time, wait=time.sleep):
    state = call("/api/v2/markets")
    if not state["notify"] or state["permission"] != "authorized":
        raise RuntimeError("请先验证本机通知权限")
    if state["items"][SPOT]["state"] != "live":
        raise RuntimeError("等待正常交易时段内的有效外盘采样")
    if (state.get("native") or {}).get("power") != "awake":
        raise RuntimeError("等待夜间持续监控生效")
    evidence = {"type": "独立测试样本", "events": []}
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript(SCHEMA)
        install_after(db, 1)
        db.executemany(
            "INSERT INTO preferences VALUES(?,?)",
            [(key, state[key]) for key in ("start", "end")],
        )
        db.execute(
            """INSERT INTO rules(symbol,mode,threshold,major,minutes,cooldown)
            VALUES(?, 'above', 100, 110, 15, 30)""",
            (SPOT,),
        )
        for i, price in enumerate((101, 111, 112)):
            if i:
                wait(1)
            now = int(clock())
            if not quiet_period(db, now):
                raise RuntimeError("本次测试须在静默时段内运行")
            db.execute(
                """INSERT INTO quotes(symbol,ts,received,price,source,quality)
                VALUES(?,?,?,?, 'isolated-test','ok')""",
                (SPOT, now, now, price),
            )
            sample = db.execute(
                "SELECT * FROM quotes ORDER BY id DESC LIMIT 1"
            ).fetchone()
            dispatch(db, now, SPOT, evaluate(db, sample, now))
        transitions = db.execute(
            "SELECT at,level,reason FROM alert_events ORDER BY id"
        ).fetchall()
        if [(r["level"], r["reason"]) for r in transitions] != [
            (1, "quiet"),
            (2, "send"),
        ] or db.execute("SELECT count(*) FROM outbox").fetchone()[0] != 1:
            raise RuntimeError("隔离规则行为与预期不符，未请求通知")
        evidence["events"] = [dict(r) for r in transitions]
    # No synthetic price, rule or event is sent to the actual application.
    number = call("/api/v2/test", "POST")["id"]
    evidence.update(test_notification=number, result="unknown")
    for _ in range(12):
        wait(1)
        state = call("/api/v2/monitor")
        result = next((r for r in state["messages"] if r["id"] == number), None)
        if result and result["status"] not in ("pending", "sending"):
            evidence.update(
                result=result["status"],
                attempts=result["attempts"],
                receipt=datetime.fromtimestamp(result["updated"], SH).isoformat(),
            )
            break
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="跨夜实测时在内存中验证三笔测试样本，只向本机提交一条测试通知。"
    )
    parser.add_argument(
        "--send-test", action="store_true", required=True, help="请求一次本机测试通知"
    )
    parser.parse_args()
    try:
        result = exercise(client())
    except RuntimeError as error:
        raise SystemExit(str(error)) from error
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["result"] != "submitted":
        raise SystemExit(1)
