"""Isolated tests for the real native API, including authorization and reconnects."""

from datetime import datetime, date
from pathlib import Path
import json
import pytest
from fastapi.testclient import TestClient
from app.access import TOKEN
from app.database import engine, init_db
from app.collectors.markets import DOM, SPOT, FX, CNY, Tick
from app.local_store import connect
from app.main import app
from app.market import ingest, snapshot
from app.monitoring.events import queue
from config import settings

T = int(datetime.fromisoformat("2026-06-18T14:00:00+08:00").timestamp())
OWNER = {"Authorization": "Bearer " + TOKEN}


@pytest.fixture
def dbfile(monkeypatch):
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    init_db()
    monkeypatch.setattr(settings, "enable_notification", True)
    with connect(write=True) as db:
        db.execute("DELETE FROM rules")
        db.execute(
            "INSERT INTO rules(symbol,mode,threshold,minutes,cooldown) VALUES('Au99.99','below',700,15,0)"
        )
    yield


def test_real_wake_suppresses_prior_prices_and_pending_alerts(dbfile):
    ingest(
        [
            Tick(DOM, 699, T, "sample"),
            Tick(SPOT, 3000, T, "sample"),
            Tick(FX, 7, T, "sample"),
        ],
        now=T,
    )
    with connect(write=True) as db:
        assert db.execute("SELECT status FROM outbox").fetchone()[0] == "pending"
        queue(db, T, "本机测试", "测试")
    from app.monitoring.recovery import heartbeat

    with connect(write=True) as db:
        heartbeat(
            db,
            dict(at=T + 60, network="online"),
            [dict(id="wake1", kind="wake", at=T + 60)],
        )
        assert (
            db.execute("SELECT status FROM outbox ORDER BY id").fetchall()[0][0]
            == "expired"
        )
        assert (
            db.execute("SELECT status FROM outbox ORDER BY id").fetchall()[1][0]
            == "pending"
        )
        data = snapshot(db, T + 60)
        assert data["items"][DOM]["state"] == "stale" and data["spread"] is None
    assert not ingest([Tick(DOM, 698, T + 20, "old")], now=T + 62)
    assert CNY not in ingest([Tick(SPOT, 3020, T + 63, "sample")], now=T + 63)
    assert CNY in ingest([Tick(FX, 7.01, T + 64, "sample")], now=T + 64)
    ingest([Tick(DOM, 702, T + 65, "sample")], now=T + 65)
    ingest([Tick(DOM, 699, T + 66, "sample")], now=T + 66)
    with connect() as db:
        assert db.execute("SELECT count(*) FROM alert_events").fetchone()[0] == 2
        assert snapshot(db, T + 66)["spread"] is not None


def test_native_evidence_is_private_bounded_and_replay_safe(dbfile):
    import time

    now = int(time.time())
    events = [
        dict(id=str(i), at=now - 5 + i, kind=k)
        for i, k in enumerate(["sleep", "wake", "screen_on", "offline", "reconnected"])
    ]
    with TestClient(app, base_url="http://127.0.0.1") as client:
        endpoint = "/native/claim?network=online&overnight=true&power=idle&permission=authorized&login=true"
        assert client.post(endpoint, json=events).status_code == 401
        for _ in range(2):
            assert client.post(endpoint, headers=OWNER, json=events).status_code == 200
        assert (
            client.post(
                endpoint,
                headers=OWNER,
                json=[dict(at=now, kind="private_text", id="bad")],
            ).status_code
            == 422
        )
        assert client.post(endpoint, headers=OWNER, json=events * 80).status_code == 422
        s = client.get("/api/v2/monitor", headers=OWNER).json()
        assert s["native"]["overnight"] and s["native"]["network"] == "online"
        assert len(s["runtime"]["events"]) == 5
        assert s["runtime"]["after"] == now - 1
        assert "等待有效外盘报价" in s["runtime"]["checks"]
        assert client.post("/native/claim", headers=OWNER).status_code == 200


def test_network_path_loss_stops_alerts_without_freezing_the_dashboard(dbfile):
    from app.monitoring.recovery import heartbeat

    ingest([Tick(DOM, 702, T, "sample")], now=T)
    with connect(write=True) as db:
        heartbeat(
            db,
            dict(at=T + 5, network="offline"),
            [dict(id="1", kind="offline", at=T + 5)],
        )
        assert snapshot(db, T + 6)["items"][DOM]["state"] == "error"
    assert not ingest([Tick(DOM, 697, T + 8, "sample")], now=T + 8)
    with connect(write=True) as db:
        heartbeat(
            db,
            dict(at=T + 10, network="online"),
            [dict(id="2", kind="reconnected", at=T + 10)],
        )
        assert snapshot(db, T + 10)["items"][DOM]["state"] == "stale"
    assert not ingest([Tick(DOM, 698, T + 9, "sample")], now=T + 11)
    assert DOM in ingest([Tick(DOM, 699, T + 12, "sample")], now=T + 12)
    with connect() as db:
        assert db.execute("SELECT count(*) FROM alert_events").fetchone()[0] == 1


def test_overnight_report_flags_closed_night_no_start_or_activity(dbfile):
    from scripts.night_report import report

    with connect() as db:
        r = report(db, date(2026, 12, 26))
    assert not r["ready_for_review"]
    assert "外盘在整个窗口休市" in r["blockers"]
    assert "无连续采集证据" in r["blockers"]
    assert "缺少夜间防睡眠记录" in r["blockers"]


def test_overnight_report_separates_real_gap_permission_and_test_delivery(dbfile):
    from scripts.night_report import report

    begin = T + 9 * 3600
    with connect(write=True) as db:
        db.execute("INSERT INTO preferences VALUES('end','23:03')")
        for offset in [0, 30, 60, 90, 120, 150, 180, 210]:
            t = begin + offset
            meta = dict(
                at=t,
                power="awake" if offset < 180 else "idle",
                permission="authorized",
                network="online",
                overnight=True,
                login=True,
            )
            cycle = dict(
                pid=30,
                native=json.dumps(meta),
                interval=30,
                updated=[SPOT],
                attempted=[SPOT],
                errors={},
            )
            db.execute(
                "INSERT INTO cycles(at,status) VALUES(?,?)", (t, json.dumps(cycle))
            )
            db.execute(
                "INSERT INTO quotes(symbol,ts,received,price,source,quality) VALUES(?,?,?,?,?,?)",
                (SPOT, t, t, 3000, "fixture", "ok"),
            )
        queue(db, begin + 1, "GoldPrice · 测试通知", "测试")
        queue(db, begin + 2, "AurumDesk · 测试通知", "测试")
        data = report(db, date(2026, 6, 18))
        assert data["ready_for_review"] and data["blockers"] == []
        assert len(data["test_deliveries"]) == 2 and data["deliveries"] == []
        db.execute(
            "DELETE FROM cycles WHERE at BETWEEN ? AND ?", (begin + 30, begin + 90)
        )
        data = report(db, date(2026, 6, 18))
        assert (
            not data["ready_for_review"] and "采集存在未解释的中断" in data["blockers"]
        )


def test_timeout_persists_across_skipped_rounds_until_that_source_recovers(dbfile):
    from app.monitoring.recovery import runtime

    ingest([Tick(DOM, 701, T, "sample")], {SPOT: "ReadTimeout"}, now=T)
    ingest([], {}, now=T + 30)
    with connect() as db:
        info = runtime(db, snapshot(db, T + 30), T + 30)
        spot = info["feeds"][SPOT]
        assert spot["error"] == "ReadTimeout" and spot["since"] == T
        assert info["feeds"][DOM]["last_valid"] == T
    ingest([], {SPOT: "ConnectionError"}, now=T + 60)
    ingest([Tick(SPOT, 3000, T + 90, "sample")], now=T + 90)
    with connect() as db:
        spot = runtime(db, snapshot(db, T + 90), T + 90)["feeds"][SPOT]
        assert spot["last_poll"] == T + 90 and spot["last_valid"] == T + 90
        assert not spot.get("error") and spot["last_outage"] == dict(
            start=T, end=T + 90, reason="ConnectionError"
        )


def test_device_report_does_not_pair_different_launches_or_infer_login(dbfile):
    from scripts.recovery_report import report

    events = [
        ("start", 0),
        ("ac", 1),
        ("battery", 2),
        ("start", 9),
        ("ac", 10),
        ("screen_off", 20),
        ("screen_on", 30),
    ]
    with connect(write=True) as db:
        db.execute(
            "INSERT INTO preferences VALUES('mac_events',?)",
            (json.dumps([dict(kind=k, at=T + d) for k, d in events]),),
        )
        audit = report(db)
        assert audit["launches"] == 2
        assert audit["power"] is None and audit["sleep"] is None
        assert audit["display"]["seconds"] == 10 and not audit["network"]


def test_recovery_report_checks_quote_time_and_live_power_release(dbfile):
    from scripts.recovery_report import report

    events = [
        ("start", 0),
        ("ac", 1),
        ("assert_on", 2),
        ("battery", 10),
        ("assert_off", 10),
        ("ac", 20),
        ("offline", 30),
        ("reconnected", 45),
    ]
    with connect(write=True) as db:
        db.execute(
            "INSERT INTO preferences VALUES('mac_events',?)",
            (json.dumps([dict(kind=k, at=T + d) for k, d in events]),),
        )
    ingest([Tick(DOM, 699, T + 40, "stale")], now=T + 48)
    ingest([Tick(DOM, 701, T + 51, "new")], now=T + 53)
    with connect() as db:
        audit = report(db)
    assert audit["power"]["release_observed"]
    assert audit["network"]["seconds"] == 15
    assert audit["network"]["first_valid"][DOM]["lag_seconds"] == 8
    assert audit["network"]["old_quote_events"] == 1


def test_sleep_interval_is_explicitly_unknown_before_and_after_first_valid_quote(
    dbfile,
):
    from app.monitoring.recovery import heartbeat, runtime

    ingest([Tick(DOM, 702, T, "预备")], now=T)
    with connect(write=True) as db:
        heartbeat(
            db,
            dict(at=T + 300, network="online"),
            [
                dict(id="s", kind="sleep", at=T + 3),
                dict(id="w", kind="wake", at=T + 300),
            ],
        )
        (gap,) = runtime(db, snapshot(db, T + 301), T + 301)["sleep_gaps"]
        assert gap == dict(start=T + 3, end=T + 300, crossed=None)
        assert not db.execute("SELECT 1 FROM alert_events").fetchone()
    ingest([Tick(DOM, 698, T + 304, "恢复")], now=T + 304)
    with connect() as db:
        assert runtime(db, snapshot(db, T + 304), T + 304)["sleep_gaps"] == [gap]
        assert db.execute("SELECT at FROM alert_events").fetchone()[0] == T + 304


def test_native_menu_includes_stable_event_and_notification_ids_without_balances(
    dbfile, monkeypatch
):
    import os
    from types import SimpleNamespace
    from app.api import markets

    monkeypatch.setattr(markets, "time", SimpleNamespace(time=lambda: T + 1))
    ingest([Tick(DOM, 699, T, "样本")], now=T)
    with TestClient(app, base_url="http://127.0.0.1", headers=OWNER) as c:
        pulse = c.post(f"/native/claim?pid={os.getpid()}&permission=denied").json()
        assert pulse["markets"]["latest_notice"]["id"] == pulse["id"]
        (item,) = pulse["markets"]["tasks"]
        assert item == dict(id=1, at=T, notification=pulse["id"], symbol=DOM)
        assert pulse["markets"]["collection"] == "采集正常"


@pytest.mark.parametrize(
    ("query", "target"),
    [
        ("view=notification&id=15", "/monitor?notification=15"),
        ("view=event&id=7", "/monitor?event=7"),
        ("view=legacy&plan=3", "/monitor?legacy=1&plan=3"),
        ("view=today", "/today"),
        ("view=ledger&plan=1", "/ledger#plan-1"),
        ("view=notification&id=-7", "/monitor"),
        ("view=event&id=12345678901234567890000", "/monitor"),
        ("view=event&id=1&id=2", "/monitor"),
        ("view=event&id=%2B1", "/monitor"),
        ("view=https://evil.test", "/monitor"),
    ],
)
def test_ticket_bootstrap_only_routes_to_predefined_local_views(query, target):
    from starlette.datastructures import QueryParams
    from app import access

    assert hasattr(access, "ticket_target")
    assert access.ticket_target(QueryParams(query)) == target
