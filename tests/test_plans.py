import sqlite3
import hashlib
from datetime import datetime
from pathlib import Path

import pytest
from app.ledger.schema import migrations
from fastapi.testclient import TestClient

from app.access import TOKEN
from app.collectors.markets import DOM, SPOT, Tick
from app.database import engine
from app.local_store import connect, initialize, SCHEMA, verify
from app.main import app
from app.market import ingest
from app.monitoring.events import claim, acknowledge
from config import settings

P = "/api/v2/plans"
L = "/api/v2/ledger"
T = "/api/v2/transactions"
NOW = int(datetime.fromisoformat("2026-06-18T14:00:00+08:00").timestamp())
BUY = dict(
    kind="gold",
    side="buy",
    quantity="3",
    amount="1996",
    fee="4",
    at="2026-01-02",
    channel="银行",
)


@pytest.fixture
def c():
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    with TestClient(
        app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + TOKEN}
    ) as client:
        yield client
    engine.dispose()


def state(c):
    return c.get(L).json()


def change(c, path=P, method="POST", code=200, **values):
    v = values.pop("version", state(c)["version"])
    resp = c.request(
        method,
        path + ("?version=" + str(v) if method == "DELETE" else ""),
        json=None if method == "DELETE" else dict(version=v, **values),
    )
    assert resp.status_code == code, resp.text[:180]
    return resp.json()


def create(c, targets=("700", "686", "672.28"), budget="2000", **kwargs):
    return change(
        c,
        name="积存金",
        reference="700",
        batches=[dict(target=t, budget=budget) for t in targets],
        **kwargs,
    )


def plan(c):
    r = c.get(P)
    assert r.status_code == 200
    return r.json()["plans"][0]


def batch(c, i=0):
    return plan(c)["batches"][i]


def tick(sec, price, symbol=DOM, delay=0):
    return ingest([Tick(symbol, price, NOW + sec, "回放")], now=NOW + sec + delay)


def messages():
    with connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM outbox ORDER BY id")]


def test_saved_average_is_cash_divided_by_weight(c, monkeypatch):
    create(c, ("600", "540"), "5400")
    row = plan(c)
    assert row["average"] == "568.42" and row["budget"] == "10800.00"
    assert row["reference"] == "700" and row["remaining"] == "10800.00"
    assert state(c)["plans"] == [row]
    tick(0, 600)
    from app.analyzers import planning

    monkeypatch.setattr(planning, "_build_execution_gate", lambda: {"status": "watch"})
    monkeypatch.setattr(planning, "calculate_support_resistance", lambda **k: {})
    calc = planning.calculate_entry_plan(budget_cny=10800, batches=2, step_pct=10)
    assert round(calc["summary"]["avg_entry_price"], 2) == 568.42
    small = planning.calculate_entry_plan(budget_cny=100, batches=3)
    assert sum(r["budget_cny"] for r in small["plan"]) == pytest.approx(100)


def test_trial_without_saved_plan(c, monkeypatch):
    tick(0, 600)
    from app.analyzers import planning

    monkeypatch.setattr(planning, "_build_execution_gate", lambda: {"status": "watch"})
    monkeypatch.setattr(planning, "calculate_support_resistance", lambda **k: {})
    data = planning.calculate_entry_plan(budget_cny=10800, batches=2, step_pct=10)
    assert data["summary"]["avg_entry_price"] == pytest.approx(568.421)


def test_merge_recross_partial_no_phantom_purchase(c):
    create(c)
    tick(0, 690)
    assert "第1批" in messages()[0]["body"]
    tick(1, 670)
    first = messages()[1]["body"]
    assert "第2批" in first and "第3批" in first and "第1批" not in first
    assert state(c)["transactions"] == [] and plan(c)["remaining"] == "6000.00"
    change(c, T, entry=dict(BUY, amount="50"), batch_id=1)
    initialize(settings.database_path)
    tick(1, 670)
    tick(2, 670)
    tick(3, 680)
    tick(4, 670)
    assert len(messages()) == 3
    last = messages()[-1]["body"]
    assert "第3批" in last and "第2批" not in last and "第1批" not in last
    assert batch(c)["spent"] == "54.00" and batch(c)["hit"]
    assert plan(c)["reference"] == "700"
    with connect(write=True) as db:
        n = claim(db, NOW + 6)
        assert n["view"] == "ledger" and n["plan_id"] == 1
        acknowledge(db, n["id"], "submitted", "", NOW + 6)
    tick(7, 667)
    assert len(messages()) == 3


def test_only_valid_domestic_ticks_and_quiet(c):
    create(c, ("686",))
    tick(0, 678, SPOT)
    tick(1, 680, delay=301)
    assert not messages() and not batch(c)["hit"]
    with connect(write=True) as db:
        db.execute("INSERT OR REPLACE INTO preferences VALUES('start','13:00')")
        db.execute("INSERT OR REPLACE INTO preferences VALUES('end','16:00')")
    tick(320, 686)
    assert not messages() and batch(c)["hit"]
    with connect(write=True) as db:
        assert (
            db.execute(
                "select reason from alert_events where rule like 'plan:%'"
            ).fetchone()[0]
            == "quiet"
        )
        db.execute("DELETE FROM preferences WHERE key IN ('start','end')")
    tick(321, 685)
    tick(319, 689, delay=3)
    tick(323, 685)
    assert not messages()
    tick(324, 687)
    tick(325, 686)
    assert len(messages()) == 1


def test_fee_completion_correction_reversal_and_pending(c):
    create(c)
    tick(0, 690)
    trade = change(c, T, entry=BUY, batch_id=1)
    b = batch(c)
    assert (b["spent"], b["completion"], b["remaining"]) == (
        "2000.00",
        "budget",
        "0.00",
    )
    with connect(write=True) as db:
        assert claim(db, NOW + 1) is None
    tick(2, 701)
    tick(3, 690)
    assert len(messages()) == 1
    change(c, T + "/" + str(trade["id"]), "PUT", entry=dict(BUY, fee="1"))
    b = batch(c)
    assert b["remaining"] == "3.00" and not b["completion"]
    corrected = state(c)["transactions"][0]
    assert b["trades"] == [corrected["id"]]
    tick(4, 690)
    assert len(messages()) == 1
    tick(5, 701)
    tick(6, 700)
    assert len(messages()) == 2
    change(
        c,
        T,
        entry=dict(BUY, at="2026-01-03", basis="net", amount="8", fee="3"),
        batch_id=1,
    )
    assert batch(c)["overrun"] == "5.00"
    change(c, T + "/" + str(corrected["id"]), "DELETE")
    assert batch(c)["remaining"] == "1992.00"
    assert not batch(c)["completion"]


def test_one_link_only_manual_and_unlink_keep_trade(c):
    create(c, ("702", "688"), None)
    trade = change(c, T, entry=BUY)
    change(c, P + "/batches/1/links", trade_id=trade["id"])
    change(c, P + "/batches/2/links", trade_id=trade["id"], code=409)
    assert batch(c)["remaining"] is None and not batch(c)["completion"]
    change(c, P + "/batches/1/manual", enabled=True)
    change(c, T + "/1", "PUT", entry=dict(BUY, fee="0"))
    assert batch(c)["completion"] == "manual" and batch(c)["spent"] == "1996.00"
    change(c, P + "/batches/1/links/2", "DELETE")
    assert batch(c)["completion"] == "manual" and batch(c)["spent"] == "0.00"
    assert len(state(c)["transactions"]) == 1
    change(c, P + "/batches/1/manual", enabled=False)
    assert not batch(c)["completion"]


def test_stale_version_atomic_rejection_and_other_assets(c):
    create(c)
    create(c, version=0, code=409)
    change(c, T, entry=BUY, batch_id=404, code=404)
    change(c, T, entry=dict(BUY, kind="etf", code="123456"), batch_id=1, code=409)
    assert state(c)["transactions"] == []
    for entry in [
        dict(BUY, side="opening", fee="0"),
        dict(BUY, kind="etf", code="123456"),
        dict(BUY, side="sell", at="2026-01-03"),
    ]:
        t = change(c, T, entry=entry)
        change(c, P + "/batches/1/links", trade_id=t["id"], code=409)
    assert batch(c)["spent"] == "0.00"
    with TestClient(app, base_url="http://127.0.0.1") as outsider:
        assert outsider.get(P).status_code == 401
    assert "no-store" in c.get(P).headers["cache-control"]


def test_partial_notification_and_separate_plans(c):
    create(c)
    create(c, ("680",), None)
    tick(0, 670)
    assert len(messages()) == 2
    change(c, P + "/batches/1/manual", enabled=True)
    change(c, P + "/2/pause", enabled=True)
    with connect(write=True) as db:
        n = claim(db, NOW + 1)
        assert (
            "第1批" not in n["body"] and "第2批" in n["body"] and "第3批" in n["body"]
        )
        assert claim(db, NOW + 2) is None
    tick(3, 685)
    change(c, P + "/2/pause", enabled=False)
    tick(4, 670)
    assert len(messages()) == 3


def test_bad_plan_input_and_chart(c):
    for v in ["", "0", "NaN", "-1", "1e6"]:
        create(c, (v,), code=422)
    create(c, ("690",), "0.001", code=422)
    create(c, (), code=422)
    create(c)
    change(c, T, entry=BUY, batch_id=1)
    change(
        c,
        T,
        entry=dict(
            BUY, quantity="1", at="2026-01-03", side="sell", basis="net", amount="690"
        ),
    )
    change(c, T, entry=dict(BUY, kind="etf", code="123456"))
    r = c.get(P + "/markers").json()
    assert [t["side"] for t in r["trades"]] == ["buy", "sell"]
    assert float(r["trades"][1]["price"]) == 694
    assert float(r["average"]) == pytest.approx(2000 / 3)
    assert [t["target"] for t in r["targets"]] == ["686", "672.28"]


def test_v2_upgrade_is_idempotent_and_backed_up(tmp_path):
    from app.ledger.schema import install

    path = tmp_path / "monitor.db"
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute(
            "INSERT INTO schema_migrations VALUES(1,?,1)",
            (hashlib.sha256(SCHEMA.encode()).hexdigest(),),
        )
        install(db)
        db.execute(
            "INSERT INTO ledger_entries(sequence,asset,at,side,data,created) VALUES(1,'gold','2026-01-01','buy','{}',0)"
        )
    initialize(path)
    initialize(path)
    with connect(path) as db:
        verify(db)
        assert (
            db.execute("select max(version) from schema_migrations").fetchone()[0] == len(migrations()) + 1
        )
        assert db.execute("select count(*) from ledger_entries").fetchone()[0] == 1
        assert not db.execute("select * from plans").fetchall()
    backups = list((tmp_path / "backups").glob("before-plans-*.db"))
    assert len(backups) == 1
    with connect(backups[0]) as old:
        assert (
            old.execute("select max(version) from schema_migrations").fetchone()[0] == 2
        )


def test_failed_delivery_does_not_retry_completed_batch(c):
    create(c)
    tick(0, 690)
    with connect(write=True) as db:
        job = claim(db, NOW + 1)
    change(c, T, entry=BUY, batch_id=1)
    with connect(write=True) as db:
        acknowledge(db, job["id"], "failed", "fixture", NOW + 2)
        assert claim(db, NOW + 20) is None


def test_failed_purchase_reverts_link_then_sale_correction_unlinks(c):
    create(c)
    change(c, T, entry=dict(BUY, at="2026-01-01"))
    t = change(c, T, entry=BUY, batch_id=1)
    change(c, T, entry=BUY, batch_id=2, code=409)
    assert batch(c, 1)["trades"] == []
    assert len(state(c)["transactions"]) == 2
    change(c, T + "/" + str(t["id"]), "PUT", entry=dict(BUY, side="sell"))
    assert not batch(c)["trades"] and batch(c)["remaining"] == "2000.00"
    assert state(c)["assets"][0]["quantity"] == "0"


def test_new_plan_only_acts_on_new_accepted_prices(c):
    tick(0, 670)
    create(c)
    tick(0, 670)
    tick(1, 100)
    assert not messages()
    tick(2, 670)
    assert len(messages()) == 1
    assert all(f"第{i}批" in messages()[0]["body"] for i in [1, 2, 3])
    tick(3, 672.28)
    assert len(messages()) == 1
