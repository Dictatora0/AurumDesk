from datetime import datetime
from pathlib import Path
import sqlite3

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.access import TOKEN
from app.collectors.markets import (
    DOM,
    SPOT,
    FX,
    CNY,
    FUT,
    Tick,
    parse_sina,
    spot,
    domestic,
)
from app.collectors.sge_official import SGEOfficialCollector
from app.database import engine, init_db
from app.local_store import connect, initialize, snapshot as backup
from app.main import app
from app.market import ingest, snapshot
from app.monitoring.events import digest, claim, acknowledge
from app.official import parse, save_bars
from app.price_series import load_price_series
from config import settings

T = int(datetime.fromisoformat("2026-06-18T14:00:00+08:00").timestamp())


@pytest.fixture(autouse=True)
def clean():
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    init_db()
    with connect(write=True) as db:
        db.execute("DELETE FROM rules")


def rule(symbol, mode, threshold, major=None, minutes=15, cooldown=30):
    with connect(write=True) as db:
        return db.execute(
            "INSERT INTO rules(symbol,mode,threshold,major,minutes,cooldown) VALUES(?,?,?,?,?,?)",
            (symbol, mode, threshold, major, minutes, cooldown),
        ).lastrowid


def send(t, **prices):
    return ingest([Tick(s, p, t, "fixture") for s, p in prices.items()], now=t)


def rows(table):
    with connect() as db:
        return [dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]


def test_migration_atomic_restorable_and_repeatable(tmp_path, monkeypatch):
    source, tmp = tmp_path / "old.db", tmp_path / "new.db"
    with sqlite3.connect(source) as db:
        db.executescript(
            "CREATE TABLE price_history(id INTEGER PRIMARY KEY); INSERT INTO price_history VALUES(1);"
        )
    before = source.read_bytes()
    import app.local_store as store

    verify = store.verify

    def fail(db):
        verify(db)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='rules'").fetchone():
            raise RuntimeError("模拟切换前中断")

    with monkeypatch.context() as patch:
        patch.setattr(store, "verify", fail)
        with pytest.raises(RuntimeError):
            initialize(tmp, source)
    assert not tmp.exists() and before == source.read_bytes()
    initialize(tmp, source)
    initialize(tmp, source)
    assert before == source.read_bytes()
    restored = tmp_path / "restored.db"
    backup(next((tmp_path / "backups").glob("*.db")), restored)
    with connect(tmp) as new, connect(restored) as old:
        assert (
            new.execute("SELECT count(*) FROM domestic_price_history").fetchone()[0]
            == 0
        )
        assert (
            new.execute("SELECT count(*) FROM price_history").fetchone()[0]
            == old.execute("SELECT count(*) FROM price_history").fetchone()[0]
            == 1
        )


def test_daily_idempotent_revisions_never_notify():
    html = """<table><tr><th>日期</th><th>合约</th><th>开盘价</th><th>最高价</th><th>最低价</th><th>收盘价</th><th>成交量（kg）</th></tr>
        <tr><td>2024-01-02</td><td>iAu99.99</td><td>9</td></tr>
        <tr><td>2024-01-02</td><td>Au99.99</td><td>480.8</td><td>483.8</td><td>480</td><td>483.66</td><td>20,330.94</td></tr></table>"""
    data = parse(html)
    assert data["2024-01-02"] == (480.8, 483.8, 480, 483.66, 20330.94)
    with connect(write=True) as db:
        assert save_bars(db, data, "url", T) == 1
        assert save_bars(db, data, "url", T) == 0
        assert save_bars(db, parse(html.replace("483.66", "482.31")), "url", T) == 1
    assert len(rows("daily_bars")) == len(rows("bar_revisions")) == 1
    assert not rows("outbox") and not rows("domestic_analysis_signals")
    assert (
        SGEOfficialCollector.extract_price(
            "<table><tr><td>iAu99.99</td><td>9</td></tr><tr><td>Au99.99</td><td>8</td></tr></table>",
            DOM,
        )
        == 8
    )


def test_typed_feeds_reject_wrong_identity():
    with pytest.raises(ValueError):
        spot({"symbol": "GC", "currency": "USD"})
    with pytest.raises(ValueError):
        domestic({"data": {"f57": "AUTD"}})
    with pytest.raises(ValueError):
        parse_sina('var hq_str_hf_GC="1,2,3";', "hf_GC2702")


def test_domestic_halt_and_fx_failure():
    rule(DOM, "below", 700)
    rule(SPOT, "below", 3100)
    rule(CNY, "below", 700)
    send(T, **{DOM: 702, SPOT: 3120, FX: 7.0})
    send(T + 30, **{SPOT: 3090, FX: 7.0})
    messages = rows("outbox")
    assert (
        len(messages) == 1
        and SPOT in messages[0]["body"]
        and CNY in messages[0]["body"]
    )
    assert len(rows("domestic_price_history")) == 1
    ingest([Tick(SPOT, 3120, T + 60, "fixture")], {FX: "timeout"}, T + 60)
    with connect() as db:
        s = snapshot(db, T + 60)
        assert s["spread"] is None and s["items"][CNY]["state"] == "unavailable"
    send(T + 90, **{DOM: 699})
    send(T + 120, **{DOM: 702})
    assert len(rows("outbox")) == 2
    assert rows("outbox")[-1]["title"].startswith("国内")
    with connect() as db:
        assert snapshot(db, T + 600)["items"][DOM]["state"] == "stale"


def test_fx_only_trigger_and_input_ids():
    rule(CNY, "below", 700)
    send(T, **{SPOT: 3120, FX: 7.0})
    send(T + 30, **{FX: 6.9})
    assert "汇率更新" in rows("outbox")[0]["body"]
    assert len([q for q in rows("quotes") if q["symbol"] == SPOT]) == 1
    assert rows("quotes")[-1]["spot_id"] == 1
    assert rows("quotes")[-1]["fx_id"] == 4


def test_contract_roll_and_late_data():
    rule(FUT, "up", 1, minutes=15)
    send(T, **{SPOT: 3100, FX: 7})
    for t, p, c in [
        (T, 3000, "GC2608"),
        (T + 900, 3100, "GC2610"),
        (T + 920, 3250, "GC2608"),
    ]:
        ingest([Tick(FUT, p, t, "fixture", c)], now=t)
    with connect() as db:
        s = snapshot(db, T + 920)
        assert s["items"][FUT]["contract"] == "GC2610"
        assert s["items"][CNY]["state"] == "unavailable"
    assert not rows("outbox")
    assert rows("quotes")[-1]["quality"] == "expired_contract"


def test_cooldown_rearm_multi_window_and_restart():
    rule(SPOT, "up", 0.5, minutes=15, cooldown=1)
    rule(SPOT, "up", 1, minutes=60, cooldown=1)
    for when, price in [(T - 3600, 990), (T - 900, 1000), (T, 1006)]:
        send(when, **{SPOT: price})
    with connect(write=True) as db:
        job = claim(db, T)
        assert "15分钟" in job["body"] and "60分钟" in job["body"]
        assert acknowledge(db, job["id"], "submitted", "", T)
    send(T + 30, **{SPOT: 1003})
    init_db()
    send(T + 60, **{SPOT: 1006})
    send(T + 65, **{SPOT: 1006})
    assert len(rows("outbox")) == 2
    assert "60分钟" not in rows("outbox")[-1]["body"]


def test_overnight_upgrade_digest_and_denied():
    t = T + 9 * 3600
    rule(SPOT, "up", 1, 2, minutes=60)
    for when, price in [(t - 3600, 1000), (t, 1011), (t + 30, 1022), (t + 60, 1022)]:
        send(when, **{SPOT: price})
    assert [r["reason"] for r in rows("alert_events")] == ["quiet", "send"]
    with connect(write=True) as db:
        job = claim(db, t + 61)
        assert "重大" in job["title"]
        assert acknowledge(db, job["id"], "denied", "系统拒绝", t + 62)
        assert not acknowledge(db, job["id"], "submitted", "", t + 63)
        digest(db, t + 120)
    init_db()
    with connect(write=True) as db:
        digest(db, t + 8 * 3600)
        digest(db, t + 8 * 3600 + 10)
    assert len(rows("outbox")) == 2 and len(rows("digest_runs")) == 1
    assert rows("alert_states")[0]["last_sent"] is None


def test_retry_only_after_failure():
    rule(DOM, "below", 700)
    send(T, **{DOM: 699})
    with connect(write=True) as db:
        job = claim(db, T)
        acknowledge(db, job["id"], "failed", "", T)
        assert not claim(db, T + 2)
        assert claim(db, T + 11)["id"] == job["id"]
        acknowledge(db, job["id"], "submitted", "", T + 12)
    assert rows("alert_states")[0]["last_sent"] == T + 12
    assert len(rows("attempts")) == 2


def test_dense_prices_use_latest_after_resample():
    with connect(write=True) as db:
        db.executemany(
            """INSERT INTO domestic_price_history(timestamp,price_cny_per_gram,source_count)
                VALUES(?,?,1)""",
            [
                (
                    datetime.fromtimestamp(
                        datetime.now().timestamp() - i * 300
                    ).isoformat(" "),
                    600 + i / 10000,
                )
                for i in range(9500, -1, -1)
            ],
        )
    series = load_price_series(lookback_days=30, interval="1d", limit=30)
    assert series.sample_count == 30 and series.points[-1].price == 600
    assert (series.end_time - series.start_time).days == 29


def test_http_and_websocket_capability():
    with TestClient(app, base_url="http://127.0.0.1") as client:
        for url in (
            "/api/analysis/position",
            "/api/v1/analysis/position",
            "/api/v2/monitor",
        ):
            assert client.get(url).status_code == 401
        for path in ("/ws", "/api/v1/ws"):
            with (
                pytest.raises(WebSocketDisconnect),
                client.websocket_connect("ws://127.0.0.1" + path),
            ):
                pass
        headers = {"Authorization": "Bearer " + TOKEN}
        ticket = client.post("/native/ticket", headers=headers).json()["ticket"]
        assert client.post("/session", content=ticket).status_code == 200
        assert client.post("/session", content=ticket).status_code == 403
        assert client.get("/api/v2/monitor").status_code == 200
        assert (
            client.get(
                "/api/v2/monitor", headers={"origin": "https://example.org"}
            ).status_code
            == 403
        )
        assert client.post("/native/claim").status_code == 401
        with client.websocket_connect(
            "ws://127.0.0.1/ws", headers={"origin": "http://127.0.0.1"}
        ) as ws:
            ws.send_text("ping")
            assert ws.receive_json() == {"type": "pong"}


def test_non_trading_day_never_creates_live_event():
    saturday = int(datetime.fromisoformat("2026-12-26T14:00:00+08:00").timestamp())
    rule(SPOT, "above", 3000)
    send(saturday, **{SPOT: 3500, DOM: 700, FX: 7})
    with connect() as db:
        data = snapshot(db, saturday)
    assert data["items"][SPOT]["state"] == "closed"
    assert data["items"][DOM]["price"] == 700
    assert data["spread"] is None
    assert not rows("outbox") and not rows("domestic_price_history")


def test_backup_parser_checks_explicit_symbol_and_date():
    text = 'var hq_str_SGE_AU9999="AU9999,沪金99,Au99.99,700,0,0,0,0,0,0,0,0,0,0,0,0,2026-06-18 14:00:00,0.1%";'
    tick = parse_sina(text, "SGE_AU9999")
    assert (tick.symbol, tick.price, tick.ts) == (DOM, 700, T)
    with pytest.raises(ValueError):
        parse_sina(text.replace("Au99.99", "iAu99.99"), "SGE_AU9999")


def test_archived_date_and_holiday_verification():
    from app.official import coverage

    html = """<h1>上海黄金交易所2023年12月8日交易行情</h1>
       <table><tr><th>合约</th><th>开盘价</th><th>最高价</th><th>最低价</th><th>收盘价</th><th>成交量</th></tr>
       <tr><td>Au99.99</td><td>470</td><td>480</td><td>460</td><td>471</td><td>1</td></tr></table>"""
    bar = parse(html, "2023-12-08")["2023-12-08"]
    with pytest.raises(ValueError):
        parse(html, "2023-12-07")
    with connect(write=True) as db:
        save_bars(db, {"2026-06-17": bar, "2026-06-22": bar}, "sample", T)
        item = coverage(db)[0]
    assert item["holidays"] == ["2026-06-19"]
    assert item["missing"] == ["2026-06-18"]


def test_morning_report_does_not_invent_samples_or_delivery():
    from scripts.night_report import report
    from datetime import date

    with connect() as db:
        summary = report(db, date(2026, 6, 18))
    assert summary["observed"] == 0 and not summary["released"]
    assert summary["max_gap_seconds"] == 8 * 3600
    assert summary["summary_count"] == 0


def test_notification_ack_lost_is_not_retried_blindly():
    rule(DOM, "below", 700)
    send(T, **{DOM: 699})
    with connect(write=True) as db:
        assert claim(db, T)
        assert not claim(db, T + 95)
    assert rows("outbox")[0]["status"] == "unknown"
    assert rows("alert_states")[0]["last_sent"] is None


def test_closed_market_throttle_counts_requests_not_unique_prices(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    import app.collectors.markets as source

    t = int(datetime.fromisoformat("2026-06-20T14:00:00+08:00").timestamp())
    calls = []

    def fake_fetch(symbol, month):
        calls.append(symbol)
        if symbol == FX:
            raise TimeoutError
        return Tick(symbol, 700, t - 7200, "fixture", month if symbol == FUT else "")

    monkeypatch.setattr(source, "fetch", fake_fetch)
    monkeypatch.setattr(source, "OFFLINE", False)
    for when in [t, t + 30, t + 3600, t + 3630]:
        monkeypatch.setattr(source, "time", SimpleNamespace(time=lambda: when))
        ticks, errors = asyncio.run(source.fetch_markets())
        ingest(ticks, errors, when)
    assert len(calls) == 8
    assert len(rows("quotes")) == 3 and not rows("outbox")
    assert not rows("market_state")


def test_rule_watch_explains_unavailable_baseline(monkeypatch):
    import app.api.markets as api

    rule(SPOT, "up", 1)
    rule(DOM, "below", 700)
    monkeypatch.setattr(api, "snapshot", lambda db: snapshot(db, T))
    send(T, **{SPOT: 3000})
    first = api.monitor()["rules"]
    assert "基准" in first[0]["waiting"]
    assert "有效报价" in first[1]["waiting"]
    send(T, **{DOM: 699})
    state = api.monitor()
    assert "waiting" not in state["rules"][1]
    assert state["latest_notice"]["status"] == "pending"


def test_night_evidence_separates_attempts_quotes_and_power():
    from scripts.night_report import report
    from datetime import date
    import json

    t = T + 9 * 3600
    rule(SPOT, "above", 3000, 3100)
    for offset, power in [(0, "awake"), (30, "awake"), (28830, "idle")]:
        with connect(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO preferences VALUES('native',?)",
                (json.dumps(dict(at=t + offset, power=power)),),
            )
        ingest([Tick(SPOT, 3200, t, "fixture")], {FX: "TimeoutError"}, now=t + offset)
    with connect(write=True) as db:
        job = claim(db, t + 5)
        acknowledge(db, job["id"], "denied", "", t + 7)
    with connect() as db:
        evidence = report(db, date(2026, 6, 18))
    assert evidence["observed"] == 2 and evidence["released"]
    assert evidence["quotes"][SPOT]["polled"] == 2
    assert evidence["quotes"][SPOT]["updates"] == 1
    assert evidence["quotes"][FX]["errors"] == {"TimeoutError": 2}
    assert evidence["quotes"][CNY]["polled"] is None
    assert evidence["events"][0]["level"] == 2
    assert evidence["deliveries"][0]["result"] == "denied"
    assert evidence["gaps"][0]["seconds"] == 28770


def test_night_probe_uses_only_memory_and_one_labelled_test():
    from scripts.night_probe import exercise

    calls = []

    def fake_call(path, method="GET"):
        calls.append((path, method))
        if path == "/api/v2/markets":
            return dict(
                notify=True,
                permission="authorized",
                items={SPOT: {"state": "live"}},
                native=dict(power="awake"),
                start="23:00",
                end="07:00",
            )
        if path == "/api/v2/test":
            return {"id": 42}
        return dict(
            messages=[
                dict(id=42, status="submitted", attempts=1, updated=T + 9 * 3600 + 4)
            ]
        )

    with pytest.raises(RuntimeError, match="静默"):
        exercise(fake_call, clock=lambda: T, wait=lambda _: None)
    timestamps = iter(T + 9 * 3600 + i for i in range(3))
    result = exercise(fake_call, clock=lambda: next(timestamps), wait=lambda _: None)
    assert [r["reason"] for r in result["events"]] == ["quiet", "send"]
    assert [path for path, method in calls if method == "POST"] == ["/api/v2/test"]
    assert result["result"] == "submitted" and result["test_notification"] == 42
    assert all(
        not rows(table) for table in ["quotes", "rules", "alert_events", "outbox"]
    )
