"""Exercise the real ASGI access checks and SQLite transactions on synthetic data."""

import asyncio
import json
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import access
from app.access import TOKEN
from app.collectors.markets import SH
from app.local_store import connect, initialize, preference
from app.main import app, create_app, evaluate_alerts
from app.monitoring.events import queue
from app.monitoring.runtime_state import RuntimeState
from config import settings

A = "http://127.0.0.1:8111"
B = "http://127.0.0.1:8112"
OWNER = {"Authorization": "Bearer " + TOKEN}
PULSE = f"/native/claim?pid={os.getpid()}&permission=authorized&network=online"


def ticket(client, origin):
    return client.post(origin + "/native/ticket", headers=OWNER).json()["ticket"]


def test_two_ports_one_cookie_jar_and_single_use_tickets():
    client = TestClient(app, base_url=A)
    for url in (A, B):
        key = ticket(client, url)
        response = client.post(url + "/session", content=key)
        assert response.status_code == 200
        cookie = response.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        assert client.post(url + "/session", content=key).status_code == 403
        assert client.get(url + "/today").status_code == 200
        assert client.post(url + "/native/claim").status_code == 401
        assert client.post(url + "/native/ticket").status_code == 401
    assert len(client.cookies) == 2
    assert client.get(A + "/today").status_code == 200
    key = ticket(client, A)
    assert client.post(B + "/session", content=key).status_code == 403
    assert client.post(A + "/session", content=key).status_code == 200
    restarted = TestClient(create_app(), base_url=A, cookies=client.cookies)
    assert restarted.get("/today").status_code == 401


def test_bound_port_rejects_other_origin_wrong_host_and_legacy_cookie():
    client = TestClient(app, base_url=A)
    key = ticket(client, A)
    assert (
        client.post("/session", content=key, headers={"Origin": B}).status_code == 403
    )
    assert client.post("/session", content=key).status_code == 200
    assert client.get(B + "/today").status_code == 401
    policy = client.get("/monitor").headers["content-security-policy"]
    assert "ws://127.0.0.1:8111" in policy and "ws://127.0.0.1:*" not in policy
    for headers in (
        {"Origin": B},
        {"Host": "127.0.0.1:8112"},
        {"Host": "localhost:8111:80"},
        {"Host": "example.org"},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        assert client.get("/today", headers=headers).status_code == 403
    for path in ("/ws", "/api/v1/ws"):
        url = A.replace("http:", "ws:") + path
        for headers in ({}, {"Origin": B}, {"Origin": "https://example.org"}):
            with (
                pytest.raises(WebSocketDisconnect),
                client.websocket_connect(url, headers=headers),
            ):
                pass
        with client.websocket_connect(url, headers={"Origin": A}) as ws:
            ws.send_text("ping")
            assert ws.receive_json() == {"type": "pong"}
    value = next(iter(client.cookies.values()))
    client.cookies.clear()
    client.cookies.set("gp_session", value)
    client.cookies.set("gp_session_8112", value)
    assert client.get("/today").status_code == 401
    assert client.get(B + "/today").status_code == 401


def test_expired_ticket_and_expired_session_cannot_reconnect(monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr(access, "time", SimpleNamespace(monotonic=lambda: now))
    client = TestClient(create_app(), base_url=A)
    stale_ticket = ticket(client, A)
    now += 60
    assert client.post("/session", content=stale_ticket).status_code == 403
    assert client.post("/session", content=ticket(client, A)).status_code == 200
    now += 86400
    assert client.get("/today").status_code == 401
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(
            A.replace("http:", "ws:") + "/ws", headers={"Origin": A}
        ),
    ):
        pass


def test_preview_label_on_all_dashboards(monkeypatch):
    client = TestClient(app, base_url=A, headers=OWNER)
    for preview in ("0", "1"):
        monkeypatch.setenv("GOLDPRICE_PREVIEW", preview)
        for path in ("/today", "/monitor", "/ledger", "/review", "/static/ledger.html"):
            page = client.get(path)
            assert (
                page.status_code == 200 and "no-store" in page.headers["cache-control"]
            )
            assert ("源码预览" in page.text) == (preview == "1")


@pytest.fixture
def owner(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "runtime.db"))
    monkeypatch.setattr(settings, "enable_notification", True)
    with TestClient(app, base_url=A, headers=OWNER) as client:
        yield client


def hold_writer(ready, seconds):
    with connect(write=True):
        ready.set()
        time.sleep(seconds)


def test_short_write_lock_keeps_other_page_responsive(owner):
    ready = threading.Event()
    with ThreadPoolExecutor(max_workers=3) as workers:
        lock = workers.submit(hold_writer, ready, 0.45)
        assert ready.wait(2)
        wake = workers.submit(owner.post, "/native/wake")
        pulse = workers.submit(owner.post, PULSE, json=[])
        time.sleep(0.05)
        assert not wake.done() and not pulse.done()
        start = time.monotonic()
        assert owner.get("/today").status_code == 200
        elapsed = time.monotonic() - start
        print(f"450ms writer: /today {elapsed * 1000:.1f}ms")
        assert elapsed < 0.30 and not lock.done()
        lock.result()
        assert wake.result().status_code == 200
        assert pulse.result().status_code == 200


def test_busy_rolls_back_before_mac_timeout_and_retries_exactly_once(owner):
    now = int(time.time())
    events = [{"at": now, "id": "wake-fixture", "kind": "wake"}]
    with connect(write=True) as db:
        job = queue(db, now, "测试通知", "合成数据")
    ready = threading.Event()
    with ThreadPoolExecutor(max_workers=3) as workers:
        lock = workers.submit(hold_writer, ready, 4.2)
        assert ready.wait(2)
        start = time.monotonic()
        pulse = workers.submit(owner.post, PULSE, json=events)
        wake = workers.submit(owner.post, "/native/wake")
        responses = [pulse.result(), wake.result()]
        elapsed = time.monotonic() - start
        print(f"4200ms writer: /native/claim and /native/wake {elapsed * 1000:.1f}ms")
        assert elapsed < 4 and not lock.done()
        assert all(
            r.status_code == 503 and "retry-after" in r.headers for r in responses
        )
        with connect() as db:
            for key in ("native", "mac_events", "live_after"):
                assert not preference(db, key)
            assert db.execute("SELECT status FROM outbox").fetchone()[0] == "pending"
            assert not db.execute("SELECT 1 FROM notification_attempts").fetchone()
        lock.result()
    with ThreadPoolExecutor(max_workers=2) as workers:
        attempts = [workers.submit(owner.post, PULSE, json=events) for _ in range(2)]
        recovered = [attempt.result().json() for attempt in attempts]
    (first,) = [response for response in recovered if "id" in response]
    assert first["id"] == job and first["attempt"] == 1
    assert "id" not in owner.post(PULSE, json=events).json()
    with connect() as db:
        assert json.loads(preference(db, "mac_events")) == events
        assert int(preference(db, "live_after")) == now
        assert (
            db.execute("SELECT count(*) FROM notification_attempts").fetchone()[0] == 1
        )
    ack = f"/native/ack/{job}?result=submitted&attempt=1"
    with connect(write=True) as db:
        assert owner.post(ack).status_code == 503
        assert db.execute("SELECT status FROM outbox").fetchone()[0] == "sending"
    assert owner.post(ack).json() == {"ok": True}
    assert owner.post(ack).json() == {"ok": False}
    with connect() as db:
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1


def test_commit_busy_rolls_back_transition_and_attempt(owner):
    now = int(time.time())
    events = [{"at": now, "id": "wake-before-commit", "kind": "wake"}]
    with connect(write=True) as db:
        job = queue(db, now, "测试通知", "合成数据")
    # A shared reader in the default rollback journal lets BEGIN IMMEDIATE
    # and all writes succeed, but prevents the final exclusive commit.
    with connect() as reader:
        assert reader.execute("SELECT count(*) FROM outbox").fetchone()[0] == 1
        response = owner.post(PULSE, json=events)
        assert response.status_code == 503
    with connect() as db:
        assert not preference(db, "mac_events") and not preference(db, "native")
        assert not preference(db, "live_after")
        assert not db.execute("SELECT 1 FROM notification_attempts").fetchone()
    assert owner.post(PULSE, json=events).json()["id"] == job


def test_other_sqlite_errors_are_not_busy(owner, monkeypatch):
    from app.api import markets

    def broken_menu(db):
        return db.execute("SELECT * FROM missing_fixture").fetchall()

    monkeypatch.setattr(markets, "menu_tasks", broken_menu)
    with connect(write=True) as db:
        queue(db, int(time.time()), "测试通知", "合成数据")
    with pytest.raises(sqlite3.OperationalError, match="missing_fixture"):
        owner.post(PULSE, json=[])
    with connect() as db:
        assert not preference(db, "native")
        assert db.execute("SELECT status FROM outbox").fetchone()[0] == "pending"


def test_digest_avoids_idle_reservation_and_waits_off_event_loop(tmp_path, monkeypatch):
    runtime_state = RuntimeState()
    monkeypatch.setattr("app.main.runtime_state", runtime_state)
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "digest.db"))
    initialize(settings.database_path)

    async def run_round(*, idle):
        initial = runtime_state.snapshot()["alerts_loop"]["last_success_at"]
        task = asyncio.create_task(evaluate_alerts())
        try:
            start = time.monotonic()
            await asyncio.sleep(0.10)
            assert time.monotonic() - start < 0.30
            current = runtime_state.snapshot()["alerts_loop"]["last_success_at"]
            assert (initial != current) == idle
            if not idle:
                for _ in range(100):
                    if (
                        runtime_state.snapshot()["alerts_loop"]["last_success_at"]
                        != initial
                    ):
                        break
                    await asyncio.sleep(0.02)
                else:
                    pytest.fail(
                        "digest did not finish after the writer released its lock"
                    )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    for idle in (True, False):
        if not idle:
            with connect(write=True) as db:
                db.executemany(
                    "INSERT OR REPLACE INTO preferences VALUES(?,?)",
                    [("start", "00:00"), ("end", "00:00")],
                )
                db.execute(
                    "INSERT INTO alert_events(at,night,level) VALUES(?,?,1)",
                    (int(time.time()), str(datetime.now(SH).date())),
                )
        ready = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as workers:
            lock = workers.submit(hold_writer, ready, 0.45)
            assert ready.wait(2)
            asyncio.run(run_round(idle=idle))
            lock.result()
    with connect() as db:
        assert db.execute("SELECT count(*) FROM digest_runs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 1
