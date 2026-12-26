"""Resource regression checks use temporary stores; never touch an installed app."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import pytest
from fastapi.testclient import TestClient
from app.access import TOKEN
from app.main import app
from app.database import engine
from app.local_store import connect, preference
from app.market import ingest, snapshot
from app.monitoring.events import queue
from app.official import save_bars
from config import settings


@pytest.fixture
def owner(monkeypatch):
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    monkeypatch.setattr(settings, "enable_notification", True)
    with TestClient(
        app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + TOKEN}
    ) as client:
        yield client
    engine.dispose()


PULSE = f"/native/claim?pid={os.getpid()}&permission=authorized&network=online"


def test_lightweight_import(tmp_path):
    code = """import app.main,sys
from app.analyzers.probability_model import predict_upside_probability
from unittest.mock import patch
with patch('app.analyzers.probability_model._build_training_samples',return_value=([],[])):
    assert predict_upside_probability({},.4)[0]==.4
assert not set(sys.modules).intersection(('numpy','pandas','sklearn','scipy'))
"""
    subprocess.run(
        [sys.executable, "-c", code],
        env={
            **os.environ,
            "DATABASE_PATH": str(tmp_path / "empty.db"),
            "GOLDPRICE_HOME": str(tmp_path),
        },
        check=True,
    )


def test_identity_checked_before_claim_and_single_handoff(owner):
    with connect(write=True) as db:
        key = queue(db, int(time.time()), "test", "sample")
    assert owner.post("/native/claim?pid=999999999", json=[]).status_code == 409
    with connect() as db:
        assert (
            db.execute("select status from outbox where id=?", (key,)).fetchone()[0]
            == "pending"
        )
    response = owner.post(PULSE, json=[]).json()
    assert response["pid"] == os.getpid() and response["id"] == key
    assert response["markets"]["items"] == owner.get("/api/v2/markets").json()["items"]
    assert "id" not in owner.post(PULSE, json=[]).json()
    assert owner.post(f"/native/ack/{key}?result=submitted").json()["ok"]
    assert owner.post("/native/claim", json=[]).json() == {}


def test_idle_heartbeat_coalesces_and_preserves_15_second_timeout(owner, monkeypatch):
    import app.api.markets as markets

    stamp = int(time.time())

    class Clock:
        def time(self):
            return stamp

    monkeypatch.setattr(markets, "time", Clock())
    owner.post(PULSE, json=[])
    with connect() as db:
        original = preference(db, "native")
    for _ in range(18):
        stamp += 3
        assert owner.post(PULSE, json=[]).status_code == 200
    with connect() as db:
        assert original == preference(db, "native")
        assert snapshot(db, stamp + 15)["native"]["at"] == stamp
        assert snapshot(db, stamp + 16)["native"] is None
    ingest([], now=stamp)
    with connect() as db:
        cycle = json.loads(
            db.execute("SELECT status FROM cycles ORDER BY id DESC").fetchone()[0]
        )
        assert json.loads(cycle["native"])["at"] == stamp
    stamp += 6
    owner.post(PULSE, json=[])
    with connect() as db:
        assert json.loads(preference(db, "native"))["at"] == stamp
    stamp += 1
    owner.post(
        PULSE + "&power=battery", json=[dict(id="battery1", kind="battery", at=stamp)]
    )
    with connect() as db:
        assert json.loads(preference(db, "native"))["power"] == "battery"
        assert json.loads(preference(db, "mac_events"))[-1]["id"] == "battery1"


def test_native_offline_state_stays_fresh_and_reconnects(owner, monkeypatch):
    import app.api.markets as markets
    from app.monitoring.recovery import disconnected

    stamp = int(time.time())

    class Clock:
        def time(self):
            return stamp

    monkeypatch.setattr(markets, "time", Clock())
    owner.post(PULSE.replace("online", "offline"), json=[])
    stamp += 12
    owner.post(PULSE.replace("online", "offline"), json=[])
    with connect() as db:
        assert disconnected(db, stamp + 14)
    stamp += 3
    owner.post(PULSE, json=[dict(id="up", kind="reconnected", at=stamp)])
    with connect() as db:
        assert not disconnected(db, stamp)
        assert int(preference(db, "live_after")) == stamp


def test_idle_heartbeat_does_not_dirty_sqlite(owner):
    from app.api.markets import next_message

    args = dict(network="online", permission="authorized", events=[])
    next_message(**args)
    with connect() as db:
        version = db.execute("pragma data_version").fetchone()[0]
        db.commit()
        for _ in range(5):
            next_message(**args)
        assert version == db.execute("pragma data_version").fetchone()[0]


def test_resource_sample_is_nonblocking(monkeypatch):
    from app.monitoring.metrics import metrics_collector
    import psutil

    calls = []

    def cpu(interval=None):
        calls.append(interval)
        return 12

    monkeypatch.setattr(psutil, "cpu_percent", cpu)
    metrics_collector.update_system_metrics()
    assert calls == [None]


def test_monitor_bar_revision_changes_only_on_real_edits(owner):
    def signature():
        return owner.get("/api/v2/monitor").json()["bars_version"]

    initial = signature()

    def add(c):
        with connect(write=True) as db:
            save_bars(db, {"2026-06-10": (700, 710, 691, c, 2)}, "sge", 10)

    add(700)
    after = signature()
    assert initial != after
    add(700)
    assert signature() == after
    add(703)
    assert signature() != after


def test_cache_caps_total_history_and_evicts_expired(monkeypatch):
    from app.api.price import HistoryLocalCache

    cache = HistoryLocalCache(max_items=4, max_points=6)
    small = {"items": [1, 2]}
    cache.set("short", small, 60)
    cache.set("long", {"items": [1] * 5}, 60)
    assert cache.get("short") is None
    cache.set("oversized", {"items": [1] * 7}, 60)
    assert cache.get("oversized") is None
    assert cache.get("long") is not None
    cache.set("long", small, 0)
    cache.set("new", small, 60)
    assert len(cache._store) == 1
    cache.clear()
    assert not cache._store


def test_disabled_cache_does_not_serialize(monkeypatch):
    from app import cache

    called = []
    monkeypatch.setattr(cache.cache_manager, "enabled", False)
    monkeypatch.setattr(cache.json, "dumps", lambda *a, **kw: called.append(True))
    assert not cache.set_json_cache("x", [{}], 60)
    assert not called


def test_daily_backup_is_independent_and_never_overwrites(tmp_path):
    import sqlite3
    from app.local_store import daily_snapshot

    source = tmp_path / "db"
    dest = tmp_path / "backups" / "day.db"
    with sqlite3.connect(source) as db:
        db.execute("create table t(x)")
        db.execute("insert into t values(1)")
        db.commit()
        daily_snapshot(source, dest)
        db.execute("insert into t values(2)")
    with sqlite3.connect(dest) as copy:
        assert copy.execute("select * from t").fetchall() == [(1,)]
    assert dest.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        daily_snapshot(source, dest)


def test_daily_backup_respects_wal_and_fallback(tmp_path, monkeypatch):
    import sqlite3
    from app.local_store import daily_snapshot

    source = tmp_path / "db"
    calls = []

    def unavailable(*args, **kwargs):
        calls.append(1)
        raise OSError("no clone")

    monkeypatch.setattr(subprocess, "run", unavailable)
    with sqlite3.connect(source) as db:
        db.execute("create table t(x)")
        daily_snapshot(source, tmp_path / "copy.db")
        assert len(calls) == int(sys.platform == "darwin")
        db.execute("pragma journal_mode=wal")
        db.execute("insert into t values(3)")
        db.commit()
        daily_snapshot(source, tmp_path / "wal.db")
        assert len(calls) == int(sys.platform == "darwin")
        with sqlite3.connect(tmp_path / "wal.db") as copy:
            assert copy.execute("select * from t").fetchall() == [(3,)]


def test_lazy_training_and_unchanged_inference(monkeypatch):
    from app.analyzers import probability_model as model

    X = [[float(i % 2)] * 10 for i in range(60)]
    labels = [i % 2 for i in range(60)]
    monkeypatch.setattr(model, "_build_training_samples", lambda **kwargs: (X, labels))
    fit, n = model._train_logistic_model()
    assert n == 60
    assert fit.predict(X).tolist() == labels


def test_unchanged_poll_skips_full_forecast_walk(owner, monkeypatch):
    from app.analyzers import review
    from app.collectors.markets import SH
    from datetime import datetime

    now = int(time.time())
    day = str(datetime.fromtimestamp(now - 86400, SH).date())
    with connect(write=True) as db:
        save_bars(db, {day: (600, 605, 596, 603, 10)}, "sge", now)
        db.execute(
            "insert into forecast_snapshots(issued,model,origin,target,data_version,reference,point,lower,upper,samples) values(?,?,?,date(?,'+7 day'),'v',600,600,590,610,60)",
            (now, review.MODEL, day, day),
        )
    monkeypatch.setattr(
        review, "versions", lambda *args: pytest.fail("read all bars again")
    )
    review.capture_latest()


def test_no_metrics_label_growth_for_distinct_not_found_paths():
    from app.monitoring.metrics import MetricsMiddleware

    m = MetricsMiddleware(None)
    labels = {
        m._simplify_path("/api/v2/imports/" + ("a" + str(i)) * 24) for i in range(1, 10)
    }
    assert len(labels) == 1


def test_routine_scheduler_logs_quiet_warnings_retained():
    import logging

    log = logging.getLogger("apscheduler.executors.default")
    assert not log.isEnabledFor(logging.INFO)
    assert log.isEnabledFor(logging.WARNING)
