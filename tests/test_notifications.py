"""Replay native deliveries against an isolated SQLite database."""

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.access import TOKEN
from app.api import markets
from app.collectors.markets import DOM, Tick
from app.database import engine
from app.local_store import connect
from app.main import app
from app.market import ingest
from app.monitoring.events import acknowledge, claim, digest
from config import settings

NOW = int(datetime.fromisoformat("2026-06-18T14:00:00+08:00").timestamp())
OWNER = {"Authorization": "Bearer " + TOKEN}
BASE = "http://127.0.0.1"


@pytest.fixture
def client(monkeypatch):
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    monkeypatch.setattr(settings, "enable_notification", True)
    monkeypatch.setattr(markets, "time", SimpleNamespace(time=lambda: NOW + 2))
    with TestClient(app, base_url=BASE, headers=OWNER) as c:
        yield c


def tick(seconds, price):
    ingest([Tick(DOM, price, NOW + seconds, "回放")], now=NOW + seconds)


def detail(client, key=1, kind="notifications"):
    response = client.get(f"/api/v2/{kind}/{key}")
    assert response.status_code == 200, response.text[:120]
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def create_plan(client):
    result = client.post(
        "/api/v2/plans",
        json=dict(
            name="积存金",
            reference="700",
            version=0,
            batches=[dict(target=t, budget="5000") for t in ("675", "685")],
        ),
    )
    assert result.status_code == 200


def test_two_batches_replay_is_read_only_and_recross_is_independent(client):
    create_plan(client)
    tick(0, 670)
    job = client.post("/native/claim").json()
    assert "第1批" in job["body"] and "第2批" in job["body"]
    assert client.post(f"/native/ack/{job['id']}?result=submitted").json()["ok"]
    tick(1, 680)
    before = client.get("/api/v2/plans").json()
    info = detail(client, job["id"])
    (event,) = info["events"]
    assert event["quote"]["price"] == 670
    assert event["condition"]["version"] == 1
    assert [b["target"] for b in event["condition"]["batches"]] == ["675", "685"]
    assert event["current"]["quote"]["price"] == 680
    assert [b["match"] for b in event["current"]["batches"]] == [False, True]
    assert info["attempts"][0]["items"] == [dict(event_id=event["id"], batches=[1, 2])]
    assert info["attempts"][0]["status"] == "submitted"
    assert client.get("/api/v2/plans").json() == before
    tick(2, 670)
    (second,) = detail(client, 2)["events"]
    assert [b["id"] for b in second["condition"]["batches"]] == [1]
    assert detail(client)["events"][0]["quote"]["price"] == 670


def rule(client, **changes):
    data = dict(symbol=DOM, mode="below", threshold=700, minutes=60, cooldown=0)
    data.update(changes)
    return client.post("/api/v2/rules", json=data).json()["id"], data


def test_merged_notification_rebuilt_and_expired_when_every_rule_filtered(client):
    first, data = rule(client, major=690)
    second, other = rule(client)
    tick(0, 670)
    assert client.put(
        f"/api/v2/rules/{first}", json=dict(data, threshold=720)
    ).is_success
    d = detail(client)
    assert "重大" not in d["notification"]["title"]
    assert d["notification"]["body"].count(DOM) == 1
    assert d["events"][0]["condition"]["threshold"] == 700
    assert "修改" in d["filtered"][0]["reason"]
    assert client.put(
        f"/api/v2/rules/{second}", json=dict(other, enabled=False)
    ).is_success
    assert detail(client)["notification"]["status"] == "expired"
    assert client.post("/native/claim").json() == {}


def test_failed_handoff_keeps_original_submission_and_revalidates_each_batch(client):
    create_plan(client)
    tick(0, 670)
    job = client.post("/native/claim").json()
    assert client.post(
        "/api/v2/plans/batches/1/manual", json=dict(version=1, enabled=True)
    ).is_success
    with connect(write=True) as db:
        assert acknowledge(db, job["id"], "failed", "", NOW + 3)
        retry = claim(db, NOW + 14)
        assert "第1批" not in retry["body"] and "第2批" in retry["body"]
        assert acknowledge(db, job["id"], "submitted", "", NOW + 15)
    d = detail(client)
    assert [a["items"][0]["batches"] for a in d["attempts"]] == [[1, 2], [2]]
    assert [a["body"] for a in d["attempts"]] == [job["body"], retry["body"]]
    assert d["filtered"][0]["batch_id"] == 1
    assert "完成" in d["filtered"][0]["reason"]


def test_rule_deleted_in_flight_then_ack_lost_on_retry(client):
    first, _ = rule(client)
    second, _ = rule(client)
    tick(0, 670)
    job = client.post("/native/claim").json()
    assert client.delete(f"/api/v2/rules/{first}").is_success
    with connect(write=True) as db:
        assert acknowledge(db, job["id"], "failed", "", NOW + 3)
        assert claim(db, NOW + 14)["body"].count(DOM) == 1
        assert not claim(db, NOW + 110)
        assert not acknowledge(db, job["id"], "failed", "", NOW + 120)
    assert client.delete(f"/api/v2/rules/{second}").is_success
    d = detail(client)
    assert [a["status"] for a in d["attempts"]] == ["failed", "unknown"]
    assert d["notification"]["status"] == "unknown"
    assert "删除" in d["filtered"][0]["reason"]


def test_new_version_not_cooled_by_submission_for_old_version(client):
    key, data = rule(client, cooldown=60)
    tick(0, 670)
    job = client.post("/native/claim").json()
    assert client.put(f"/api/v2/rules/{key}", json=dict(data, threshold=690)).is_success
    tick(1, 701)
    client.post(f"/native/ack/{job['id']}?result=submitted")
    tick(2, 680)
    old = detail(client)
    assert old["notification"]["status"] == "submitted" and not old["filtered"]
    assert old["events"][0]["condition"]["version"] == 1
    assert detail(client, 2)["events"][0]["condition"]["version"] == 2


def test_muted_event_and_denial_survive_list_truncation_and_have_no_public_route(
    client,
):
    rule(client)
    tick(0, 670)
    job = client.post("/native/claim?permission=denied").json()
    client.post(f"/native/ack/{job['id']}?result=denied")
    tick(1, 701)
    client.put("/api/v2/quiet", json=dict(start="13:00", end="15:00"))
    tick(2, 670)
    with connect(write=True) as db:
        for _ in range(81):
            db.execute("INSERT INTO alert_events(at,message) VALUES(?,?)", (NOW, "旧"))
            db.execute(
                "INSERT INTO outbox(created,title,body) VALUES(?,?,?)",
                (NOW, "旧", "内容"),
            )
    assert detail(client)["notification"]["status"] == "denied"
    muted = detail(client, 2, "events")
    assert muted["notification"] is None and muted["events"][0]["reason"] == "quiet"
    assert muted["events"][0]["current"]["match"] is True
    assert client.get("/api/v2/notifications/0").status_code == 422
    assert client.get("/api/v2/notifications/999999999999999999999").status_code == 422
    with TestClient(app, base_url=BASE) as guest:
        assert guest.get("/api/v2/events/2").status_code == 401
        token = guest.post("/native/ticket", headers=OWNER).json()["ticket"]
        assert guest.post("/session", content=token).is_success
        assert guest.post("/session", content=token).status_code == 403
        assert (
            guest.get(
                "/api/v2/events/2", headers={"Origin": "https://example.org"}
            ).status_code
            == 403
        )
        assert guest.get("/api/v2/events/2").is_success


def test_legacy_text_retained_without_reconstructing_missing_fields(client):
    with connect(write=True) as db:
        db.execute(
            "INSERT INTO outbox(created,title,body,status,attempts) VALUES(?,?,?,'submitted',1)",
            (NOW, "老通知", "提醒原文"),
        )
        db.execute(
            "INSERT INTO alert_events(at,rule,message,notification) VALUES(?,?,?,1)",
            (NOW, "rule:1", "旧事件原文"),
        )
        db.execute("INSERT INTO attempts VALUES(1,?,'submitted','')", (NOW,))
    d = detail(client)
    assert d["notification"]["body"] == "提醒原文"
    assert d["events"][0]["message"] == "旧事件原文"
    assert d["events"][0]["current"]["match"] is None
    assert "原始规则" in d["events"][0]["missing"]
    assert d["attempts"][0]["items"] is None


def test_test_and_morning_summary_dont_require_active_rules(client):
    key, _ = rule(client)
    client.put("/api/v2/quiet", json=dict(start="13:00", end="15:00"))
    tick(0, 670)
    client.delete(f"/api/v2/rules/{key}")
    client.post("/api/v2/test")
    with connect(write=True) as db:
        assert "测试" in claim(db, NOW + 5)["title"]
        digest(db, NOW + 3601)
        assert "晨间摘要" in claim(db, NOW + 3602)["title"]
    assert detail(client)["kind"] == "test"
    assert detail(client, 2)["kind"] == "digest"


def test_paused_then_resumed_in_flight_not_retried(client):
    create_plan(client)
    tick(0, 670)
    job = client.post("/native/claim").json()
    for v, enabled in enumerate([True, False], 1):
        assert client.post(
            "/api/v2/plans/1/pause", json=dict(version=v, enabled=enabled)
        ).is_success
    assert client.post(f"/native/ack/{job['id']}?result=failed").is_success
    assert detail(client)["notification"]["status"] == "expired"
    assert len(detail(client)["filtered"]) == 2


def test_ticket_opens_notification_in_monitor_with_explicit_readonly_controls(client):
    with TestClient(app, base_url=BASE) as guest:
        bootstrap = guest.get("/?open=menu&view=notification&id=12")
        assert "const target='/monitor?notification=12'" in bootstrap.text
        assert "history.replaceState" in bootstrap.text
        ticket = guest.post("/native/ticket", headers=OWNER).json()["ticket"]
        assert guest.post("/session", content=ticket).is_success
        page = guest.get("/monitor?notification=12")
        assert 'id="notification-detail"' in page.text
        assert 'href="/today"' in page.text and 'id="attempt-details"' in page.text
        assert 'id="sleep-gaps"' in page.text
        assert "no-store" in page.headers["cache-control"]


@pytest.mark.parametrize("wake", [True, False])
def test_expired_queue_preserves_reason_per_batch(client, wake):
    from app.monitoring.recovery import cutover

    create_plan(client)
    tick(0, 670)
    with connect(write=True) as db:
        if wake:
            cutover(db, NOW + 20)
        assert not claim(db, NOW + 400)
    removed = detail(client)["filtered"]
    assert [r["batch_id"] for r in removed] == [1, 2]
    assert all(("恢复前" if wake else "五分钟") in r["reason"] for r in removed)


def test_menu_omits_completed_and_superseded_notifications_and_banner_hides_plan_name(
    client,
):
    import os

    key, data = rule(client)
    assert client.post(
        "/api/v2/plans",
        json=dict(
            name="我的持仓 12000 元",
            reference="700",
            version=0,
            batches=[dict(target="675", budget="5000")],
        ),
    ).is_success
    tick(0, 670)
    path = f"/native/claim?pid={os.getpid()}"
    plan = client.post(path).json()
    assert "12000" not in plan["title"] and "5000" not in plan["body"]
    assert len(plan["markets"]["tasks"]) == 2
    client.post(f"/native/ack/{plan['id']}?result=submitted")
    market = client.post(path).json()
    client.post(f"/native/ack/{market['id']}?result=submitted")
    assert client.put(f"/api/v2/rules/{key}", json=dict(data, threshold=640)).is_success
    assert client.post(
        "/api/v2/plans/batches/1/manual", json=dict(version=1, enabled=True)
    ).is_success
    assert client.post(path).json()["markets"]["tasks"] == []


def test_full_legacy_notice_without_evidence_reports_missing_fields(client):
    with connect(write=True) as db:
        db.execute(
            "INSERT INTO outbox(created,title,body,status,attempts) VALUES(?,?,?,'submitted',1)",
            (
                NOW,
                "老通知",
                "原文",
            ),
        )
    record = detail(client)
    assert record["missing"] == ["原始事件", "提交明细"]


def test_claim_detects_changed_threshold_even_if_writer_did_not_increment_version(
    client,
):
    key, _ = rule(client)
    tick(0, 670)
    with connect(write=True) as db:
        db.execute("UPDATE rules SET threshold=600 WHERE id=?", (key,))
        assert claim(db, NOW + 1) is None
    assert detail(client)["filtered"][0]["reason"] == "规则已修改"


def test_detail_paths_require_canonical_positive_ids(client):
    rule(client)
    tick(0, 670)
    for key in ("+1", "1.0", "01", "0", "-1", "9223372036854775808"):
        assert client.get(f"/api/v2/events/{key}").status_code == 422


def test_nav_revision_remains_comparable_and_uses_original_known_quote(client):
    from app.collectors.funds import Sample
    from app.funds import record

    asset = "fund:000216:A"
    response = client.post(
        "/api/v2/funds/rules",
        json=dict(version=0, asset=asset, threshold="2.7000", direction="below"),
    )
    assert response.is_success
    record(Sample(asset, "2.6900", "2026-06-17"), NOW)
    record(Sample(asset, "2.7400", "2026-06-17"), NOW + 1)
    (event,) = detail(client)["events"]
    assert event["quote"]["price"] == 2.69
    assert event["condition"]["threshold"] == "2.7000"
    assert event["current"]["quote"]["price"] == 2.74
    assert event["current"]["match"] is False


@pytest.mark.parametrize("phase", ["cutover", "claim", "retry"])
def test_late_wake_removes_only_cross_boundary_conversion(client, phase):
    from app.collectors.markets import CNY, FX, SPOT
    from app.monitoring.recovery import cutover

    rule(client, symbol=SPOT, threshold=3100)
    rule(client, symbol=CNY, threshold=700)
    ingest([Tick(FX, 7, NOW - 1, "睡前汇率")], now=NOW - 1)
    ingest([Tick(SPOT, 3000, NOW + 1, "唤醒后现货")], now=NOW + 1)
    with connect(write=True) as db:
        if phase == "retry":
            original = claim(db, NOW + 2)
            assert SPOT in original["body"] and CNY in original["body"]
        if phase == "claim":
            db.execute(
                "INSERT OR REPLACE INTO preferences VALUES('live_after',?)", (str(NOW),)
            )
        else:
            cutover(db, NOW)
        if phase == "retry":
            assert acknowledge(db, original["id"], "failed", "", NOW + 3)
        if phase != "claim":
            assert CNY not in db.execute("SELECT body FROM outbox").fetchone()[0]
        job = claim(db, NOW + 14)
        assert SPOT in job["body"] and CNY not in job["body"]
        assert acknowledge(db, job["id"], "submitted", "", NOW + 15)
    record = detail(client)
    assert record["attempts"][-1]["items"] == [{"event_id": 1, "batches": []}]
    (removed,) = record["filtered"]
    assert removed["event_id"] == 2 and "汇率" in removed["reason"]
    import os

    menu = client.post(f"/native/claim?pid={os.getpid()}").json()["markets"]
    assert [task["symbol"] for task in menu["tasks"]] == [SPOT]
    ingest([Tick(FX, 7.01, NOW + 16, "有效汇率")], now=NOW + 16)
    with connect(write=True) as db:
        next_job = claim(db, NOW + 17)
        assert next_job and CNY in next_job["body"] and SPOT not in next_job["body"]


def test_late_wake_removes_pre_wake_spot_when_fx_is_new(client):
    from app.collectors.markets import CNY, FX, SPOT
    from app.monitoring.recovery import cutover

    rule(client, symbol=CNY, threshold=700)
    ingest([Tick(SPOT, 3000, NOW - 1, "睡前现货")], now=NOW - 1)
    ingest([Tick(FX, 7, NOW + 1, "唤醒后汇率")], now=NOW + 1)
    with connect(write=True) as db:
        cutover(db, NOW)
        assert claim(db, NOW + 2) is None
    assert "现货" in detail(client)["filtered"][0]["reason"]


def test_activity_distinguishes_filtered_from_accepted_in_same_envelope(client):
    first, _ = rule(client)
    rule(client)
    tick(0, 670)
    client.delete(f"/api/v2/rules/{first}")
    job = client.post("/native/claim").json()
    client.post(f"/native/ack/{job['id']}?result=submitted")
    data = client.get("/api/v2/monitor").json()
    assert data["messages"][0]["status"] == "submitted"
    assert [e["status"] for e in data["events"]] == ["submitted", "filtered"]
    assert detail(client, 1, "events")["events"][0]["status"] == "filtered"
    assert detail(client, 2, "events")["events"][0]["status"] == "submitted"


def test_activity_discloses_subset_of_batches_submitted(client):
    create_plan(client)
    tick(0, 670)
    job = client.post("/native/claim").json()
    assert client.post(
        "/api/v2/plans/batches/1/manual", json=dict(version=1, enabled=True)
    ).is_success
    with connect(write=True) as db:
        assert acknowledge(db, job["id"], "failed", "", NOW + 3)
        assert claim(db, NOW + 14)
        assert acknowledge(db, job["id"], "submitted", "", NOW + 15)
    (event,) = client.get("/api/v2/monitor").json()["events"]
    assert event["status"] == "partial"
    assert event["submitted_batches"] == [2]
    assert detail(client)["events"][0]["status"] == "partial"


def test_timeout_visible_during_native_disconnect_and_late_failure_cannot_retry(
    client, monkeypatch
):
    rule(client)
    tick(0, 670)
    job = client.post("/native/claim").json()
    monkeypatch.setattr(settings, "enable_notification", False)
    monkeypatch.setattr(markets, "time", SimpleNamespace(time=lambda: NOW + 95))
    d = detail(client)
    assert d["notification"]["status"] == "unknown"
    assert d["attempts"][0]["status"] == "unknown"
    data = client.get("/api/v2/monitor").json()
    assert data["events"][0]["status"] == data["messages"][0]["status"] == "unknown"
    assert not client.post(f"/native/ack/{job['id']}?result=failed").json()["ok"]
    with connect(write=True) as db:
        assert claim(db, NOW + 120) is None


@pytest.mark.parametrize("result", ["submitted", "denied"])
@pytest.mark.parametrize("expired_by_claim", [False, True])
def test_definitive_receipt_after_sleep_settles_once(client, result, expired_by_claim):
    rule(client, cooldown=5)
    tick(0, 670)
    with connect(write=True) as db:
        job = claim(db, NOW + 1)
        if expired_by_claim:
            assert not claim(db, NOW + 92)
        assert acknowledge(db, job["id"], result, "", NOW + 93)
        assert not acknowledge(db, job["id"], "submitted", "", NOW + 94)
        assert not claim(db, NOW + 95)
        assert db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 1
        sent = db.execute("SELECT last_sent FROM alert_states").fetchone()[0]
        assert sent == (NOW + 93 if result == "submitted" else None)
    summary = detail(client)
    assert (
        summary["notification"]["status"] == summary["attempts"][0]["status"] == result
    )


def test_old_receipt_cannot_settle_a_different_attempt(client):
    rule(client)
    tick(0, 670)
    first = client.post("/native/claim").json()
    assert first.get("attempt") == 1
    with connect(write=True) as db:
        acknowledge(db, first["id"], "failed", "", NOW + 3)
        assert claim(db, NOW + 14)["attempt"] == 2
    assert not client.post("/native/ack/1?attempt=1&result=submitted").json()["ok"]
    assert client.post("/native/ack/1?attempt=2&result=denied").json()["ok"]
    assert detail(client)["notification"]["status"] == "denied"


@pytest.mark.parametrize(
    "old_spot, sleep_spot", [(3000, 3150), (3100, 3000), (3150, 3000)]
)
def test_recover_conversion_preserves_prior_level_quote_and_cooldown(
    client, old_spot, sleep_spot
):
    from app.collectors.markets import CNY, FX, SPOT
    from app.monitoring.recovery import cutover

    key, _ = rule(client, symbol=CNY, threshold=700, cooldown=30)
    changes = ingest(
        [Tick(SPOT, old_spot, NOW - 1, "醒前现货"), Tick(FX, 7, NOW - 1, "醒前汇率")],
        now=NOW - 1,
    )
    with connect(write=True) as db:
        first = claim(db, NOW - 1)
        if first:
            acknowledge(db, first["id"], "submitted", "", NOW - 1)
        before = dict(
            db.execute(
                "SELECT * FROM alert_states WHERE rule=?", (f"rule:{key}",)
            ).fetchone()
        )
        assert before["last_quote"] == changes[CNY]["id"]
    for dt in (1, 2):
        ingest([Tick(SPOT, sleep_spot, NOW + dt, "恢复中")], now=NOW + dt)
    with connect(write=True) as db:
        cutover(db, NOW)
        assert (
            dict(
                db.execute(
                    "SELECT * FROM alert_states WHERE rule=?", (f"rule:{key}",)
                ).fetchone()
            )
            == before
        )
    ingest(
        [Tick(SPOT, 3000, NOW + 16, "新现货"), Tick(FX, 7.01, NOW + 16, "新汇率")],
        now=NOW + 16,
    )
    with connect(write=True) as db:
        latest = claim(db, NOW + 17)
        assert bool(latest) == (not before["level"])
        if before["level"]:
            assert db.execute("SELECT COUNT(*) FROM alert_events").fetchone()[0] == 1


def test_submitted_cross_boundary_conversion_retains_receipt_and_cooldown(client):
    from app.collectors.markets import CNY, FX, SPOT
    from app.monitoring.recovery import cutover

    rule(client, symbol=CNY, threshold=700, cooldown=15)
    ingest([Tick(FX, 7, NOW - 1, "旧汇率")], now=NOW - 1)
    ingest([Tick(SPOT, 3000, NOW + 1, "新现货")], now=NOW + 1)
    with connect(write=True) as db:
        job = claim(db, NOW + 2)
        acknowledge(db, job["id"], "submitted", "", NOW + 3)
        cutover(db, NOW)
    ingest([Tick(FX, 7.01, NOW + 16, "新汇率")], now=NOW + 16)
    assert detail(client)["notification"]["status"] == "submitted"
    followup = detail(client, 2, "events")["events"][0]
    assert followup["reason"] == "cooldown"


def test_wake_cannot_roll_back_a_newer_valid_conversion(client):
    from app.collectors.markets import CNY, FX, SPOT
    from app.monitoring.recovery import cutover

    key, _ = rule(client, symbol=CNY, threshold=700)
    ingest([Tick(FX, 7, NOW - 1, "旧汇率")], now=NOW - 1)
    ingest([Tick(SPOT, 3000, NOW + 1, "新现货")], now=NOW + 1)
    valid = ingest([Tick(FX, 7.01, NOW + 2, "新汇率")], now=NOW + 2)[CNY]
    with connect(write=True) as db:
        cutover(db, NOW)
        state = db.execute(
            "SELECT * FROM alert_states WHERE rule=?", (f"rule:{key}",)
        ).fetchone()
        assert (state["level"], state["last_quote"]) == (1, valid["id"])
        job = claim(db, NOW + 3)
        assert job and CNY in job["body"]
        assert (
            db.execute(
                "SELECT quote_id FROM alert_events WHERE notification=?", (job["id"],)
            ).fetchone()[0]
            == valid["id"]
        )
        assert acknowledge(db, job["id"], "submitted", "", NOW + 3)
        assert claim(db, NOW + 4) is None
    ingest(
        [Tick(FX, 7.02, NOW + 3, "更新汇率"), Tick(SPOT, 3001, NOW + 3, "更新现货")],
        now=NOW + 3,
    )
    with connect(write=True) as db:
        assert claim(db, NOW + 5) is None
        assert (
            db.execute(
                "SELECT COUNT(*) FROM alert_events WHERE quote_id=?", (valid["id"],)
            ).fetchone()[0]
            == 1
        )
    # Only discard checkpoints after the replay horizon, not on the first
    # newer valid input that can arrive before a delayed heartbeat.
    ingest(
        [Tick(FX, 7.02, NOW + 304, "新汇率"), Tick(SPOT, 3000, NOW + 304, "新现货")],
        now=NOW + 304,
    )
    with connect() as db:
        assert (
            db.execute("SELECT COUNT(*) FROM conversion_checkpoints").fetchone()[0] == 0
        )


@pytest.mark.parametrize("change", ["cooldown", "reenable"])
def test_delayed_wake_cannot_replay_an_earlier_rule_version(client, change):
    from app.collectors.markets import CNY, FX, SPOT
    from app.monitoring.recovery import heartbeat

    key, data = rule(client, symbol=CNY, threshold=700)
    ingest([Tick(FX, 7, NOW - 1, "旧汇率")], now=NOW - 1)
    ingest([Tick(SPOT, 3000, NOW + 1, "新现货")], now=NOW + 1)
    valid = ingest([Tick(FX, 7.01, NOW + 2, "新汇率")], now=NOW + 2)[CNY]
    url = f"/api/v2/rules/{key}"
    if change == "cooldown":
        assert client.put(url, json=dict(data, cooldown=10)).is_success
    else:
        assert client.put(url, json=dict(data, enabled=False)).is_success
        assert client.put(url, json=data).is_success
    assert detail(client)["notification"]["status"] == "expired"

    with connect(write=True) as db:
        heartbeat(
            db,
            dict(at=NOW + 3, network="online"),
            [dict(kind="wake", at=NOW, id="awake")],
        )
        assert claim(db, NOW + 3) is None
        assert not db.execute(
            "SELECT 1 FROM alert_events WHERE rule=? AND quote_id=?",
            (f"rule:{key}", valid["id"]),
        ).fetchone()
        state = db.execute(
            "SELECT level,last_quote FROM alert_states WHERE rule=?", (f"rule:{key}",)
        ).fetchone()
        assert tuple(state) == (1, valid["id"])


@pytest.mark.parametrize("change", ["cooldown", "reenable"])
@pytest.mark.parametrize("fx_at", [2, 4], ids=["before_heartbeat", "after_heartbeat"])
def test_delayed_wake_keeps_first_valid_hit_after_rule_change(client, change, fx_at):
    from app.collectors.markets import CNY, FX, SPOT
    from app.monitoring.recovery import heartbeat

    key, data = rule(client, symbol=CNY, threshold=700)
    ingest([Tick(FX, 7, NOW - 1, "旧汇率")], now=NOW - 1)
    ingest([Tick(SPOT, 3000, NOW + 1, "新现货")], now=NOW + 1)
    url = f"/api/v2/rules/{key}"
    if change == "cooldown":
        assert client.put(url, json=dict(data, cooldown=10)).is_success
    else:
        assert client.put(url, json=dict(data, enabled=False)).is_success
        assert client.put(url, json=data).is_success
    assert detail(client)["notification"]["status"] == "expired"

    def new_fx():
        at = NOW + fx_at
        return ingest([Tick(FX, 7.01, at, "新汇率")], now=at)[CNY]

    if fx_at < 3:
        valid = new_fx()
    with connect(write=True) as db:
        heartbeat(
            db,
            dict(at=NOW + 3, network="online"),
            [dict(kind="wake", at=NOW, id="awake")],
        )
        if fx_at > 3:
            assert claim(db, NOW + 3) is None
    if fx_at > 3:
        valid = new_fx()
    with connect(write=True) as db:
        job = claim(db, NOW + 5)
        assert job and CNY in job["body"]
        (event,) = db.execute(
            "SELECT quote_id FROM alert_events WHERE notification=?", (job["id"],)
        ).fetchall()
        assert event["quote_id"] == valid["id"]
        assert acknowledge(db, job["id"], "submitted", "", NOW + 5)
        assert claim(db, NOW + 6) is None
    (event,) = detail(client, job["id"])["events"]
    assert event["condition"]["version"] == (2 if change == "cooldown" else 3)


def test_explicit_unknown_is_not_an_unresolved_timeout(client):
    rule(client)
    tick(0, 670)
    with connect(write=True) as db:
        job = claim(db, NOW + 1)
        assert acknowledge(db, job["id"], "unknown", "", NOW + 2)
        assert not acknowledge(db, job["id"], "submitted", "", NOW + 100)
        assert not claim(db, NOW + 101)


@pytest.mark.parametrize(
    "scenario", ["new", "cooldown", "already", "stale", "no_longer_hit", "earlier_hit"]
)
def test_delayed_wake_before_claim_only_rechecks_fresh_unreported_crossings(
    client, scenario
):
    from app.collectors.markets import CNY, FX, SPOT
    from app.monitoring.recovery import heartbeat

    rule(client, symbol=CNY, threshold=700, cooldown=5 if scenario == "cooldown" else 0)
    if scenario == "earlier_hit":
        ingest(
            [Tick(SPOT, 3000, NOW - 1, "旧现货"), Tick(FX, 7, NOW - 1, "旧汇率")],
            now=NOW - 1,
        )
        with connect(write=True) as db:
            job = claim(db, NOW - 1)
            assert acknowledge(db, job["id"], "submitted", "", NOW - 1)
    else:
        ingest([Tick(FX, 7, NOW - 1, "旧汇率")], now=NOW - 1)
    ingest([Tick(SPOT, 3000, NOW + 1, "新现货")], now=NOW + 1)
    if scenario == "cooldown":
        with connect(write=True) as db:
            job = claim(db, NOW + 1)
            assert acknowledge(db, job["id"], "submitted", "", NOW + 1)
    ingest(
        [Tick(FX, 7.4 if scenario == "already" else 7.01, NOW + 2, "新汇率")],
        now=NOW + 2,
    )
    current = ingest(
        [
            Tick(FX, 7.4 if scenario == "no_longer_hit" else 7.02, NOW + 3, "新汇率"),
            Tick(SPOT, 3001, NOW + 3, "新现货"),
        ],
        now=NOW + 3,
    )[CNY]
    now = NOW + (210 if scenario == "stale" else 4)
    with connect(write=True) as db:
        heartbeat(
            db, dict(at=now, network="online"), [dict(kind="wake", at=NOW, id="awake")]
        )
        job = claim(db, now)
        assert bool(job) == (scenario in ("already", "new"))
        if job:
            assert (
                db.execute(
                    "SELECT quote_id FROM alert_events WHERE notification=?",
                    (job["id"],),
                ).fetchone()[0]
                == current["id"]
            )
        if scenario == "cooldown":
            assert (
                db.execute(
                    "SELECT reason FROM alert_events WHERE quote_id=?", (current["id"],)
                ).fetchone()[0]
                == "cooldown"
            )
        assert claim(db, now + 1) is None
