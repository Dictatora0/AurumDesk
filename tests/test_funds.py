import asyncio
from datetime import datetime
import hashlib
import sqlite3
from pathlib import Path

import pytest
from app.ledger.schema import migrations
from fastapi.testclient import TestClient

from app.access import TOKEN
from app.database import engine
from app.local_store import SCHEMA, connect, initialize, verify
from app.main import app
from app.monitoring.events import claim
from config import settings

API = "/api/v2"
F = API + "/funds"
P = API + "/plans"
L = API + "/ledger"
T = API + "/transactions"
E = "etf:518880:"
G = "etf:518800:"
A = "fund:000216:A"
C = "fund:000217:C"
D = "2026-06-18"
NOW = int(datetime.fromisoformat(D + "T10:00:00+08:00").timestamp())


@pytest.fixture
def c():
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    with TestClient(
        app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + TOKEN}
    ) as client:
        yield client
    engine.dispose()


def read(c):
    return c.get(L).json()


def post(c, path, expected=200, **kw):
    v = kw.pop("version", read(c)["version"])
    r = c.post(path, json=dict(version=v, **kw))
    assert r.status_code == expected, r.text[:200]
    return r.json()


def rule(c, key, threshold="4.900", direction="below"):
    return post(c, F + "/rules", asset=key, threshold=threshold, direction=direction)


def plan(c, key):
    return post(
        c,
        P,
        asset=key,
        name="月度",
        reference="5",
        batches=[
            {"target": "4.9", "budget": "500"},
            {"target": "4.899", "budget": "200"},
        ],
    )


def tick(key, price, sec=0, delay=0, **kw):
    from app.collectors.funds import Sample
    from app.funds import record

    return record(Sample(key, str(price), D, NOW + sec), NOW + sec + delay, **kw)


def nav(key, price, day="2026-06-17", sec=0, **kw):
    from app.collectors.funds import Sample
    from app.funds import record

    return record(Sample(key, str(price), day), NOW + sec, **kw)


def fund(c, key):
    return next(x for x in c.get(F).json()["items"] if x["key"] == key)


def rows(table):
    with connect() as db:
        return [
            dict(r) for r in db.execute("select * from " + table + " order by rowid")
        ]


def test_parsers_match_market_name_date_precision():
    from app.collectors.funds import parse
    import json

    def sse(*args):
        return json.dumps(
            dict(code="518880", date=20260618, time=100000, snap=list(args))
        ).encode()

    s = parse(E, sse("518880", "黄金ETF", 100000, 5.0, 30, 5.0))
    assert s.price == "5.000" and s.ts == NOW
    html = """<h1>华安黄金ETF联接A<strong>000216</strong></h1>
    <div class="fund_infos_bx_t"><ul><li class="li1"><span>日期</span><br><span>2026-06-17</span></li>
    <li class="li2"><span>单位净值</span><br><span>2.6803</span></li>
    <li class="li3"><span>累计净值</span><br><span>3.8012</span></li></ul></div>""".encode()
    s = parse(A, html)
    assert (s.day, s.price, s.ts) == ("2026-06-17", "2.6803", None)
    for key, bad in [
        (G, sse("518880", "黄金ETF", 100000, 5, 20, 5)),
        (E, sse("518800", "黄金ETF", 100000, 5, 20, 5)),
        (E, sse("518880", "其他", 100000, 5, 20, 5)),
        (E, sse("518880", "黄金ETF", 100000, 5.0001, 20, 5)),
        (E, sse("518880", "黄金ETF", 100000, 5, 0, 5)),
        (C, html),
        (A, html.replace(b"000216", b"000217")),
        (A, html.replace(b"2.6803", b"NaN")),
        (A, html.replace("单位净值".encode(), "估算净值".encode())),
    ]:
        with pytest.raises(ValueError):
            parse(key, bad)


def test_independent_etf_crossing_and_guard(c):
    rule(c, E)
    rule(c, G)
    tick(E, "5")
    tick(G, "5")
    tick(E, "4.89", 1, delay=240)
    tick(E, "4.89", 2, delay=-1)
    tick(E, "4.89", 7200)
    tick(E, "2.1", 3)
    assert not rows("outbox")
    tick(E, "4.89", 4)
    tick(E, "4.89", 4)
    tick(E, "4.89", 5)
    tick(E, "5.0", 2, delay=6)
    tick(E, "4.89", 8)
    assert len(rows("outbox")) == 1
    assert (
        "518880" in rows("outbox")[0]["body"] and "元/份" in rows("outbox")[0]["body"]
    )
    assert fund(c, G)["quote"]["price"] == "5.000"
    assert not rows("market_state") and not rows("domestic_price_history")
    tick(E, "5", 9)
    tick(E, "4.90", 10)
    assert len(rows("alert_events")) == 2
    with connect(write=True) as db:
        assert claim(db, NOW + 12)["view"] == "funds"


def test_nav_knowledge_revisions_and_no_lookahead(c):
    rule(c, A, "2.7")
    rule(c, C, "2.7")
    nav(C, "2.8200")
    nav(A, "2.6912")
    nav(A, "2.6912", sec=1)
    nav(A, "2.7300", sec=2)
    nav(A, "2.6650", "2026-06-16", sec=3)
    nav(A, "2.6100", "2026-06-19", sec=4)
    nav(A, "2.6000", sec=5)
    events = rows("alert_events")
    assert (
        len(events) == 1 and events[0]["at"] == NOW and "000216" in events[0]["message"]
    )
    versions = [v for v in rows("fund_nav_versions") if v["asset"] == A]
    assert [r["revision"] for r in versions] == [1, 2, 1, 3]
    assert versions[0]["known_at"] == NOW and versions[0]["received"] == NOW
    assert (
        fund(c, A)["quote"]["price"] == "2.6000"
        and fund(c, C)["quote"]["price"] == "2.8200"
    )
    assert len(fund(c, A)["history"]) == 4
    assert not rows("market_state")
    nav(A, "2.8000", D, sec=36000)
    nav(A, "2.6500", "2026-06-22", sec=4 * 86400 + 36000)
    assert len(rows("alert_events")) == 2


def test_backfill_silent_and_feed_pause(c):
    rule(c, A, "3")
    nav(A, "2.5", backfill=True)
    assert not rows("alert_events")
    post(c, F + "/watch", asset=A, enabled=False)
    nav(A, "2.4", D, sec=36000)
    assert not rows("alert_events")
    post(c, F + "/watch", asset=A, enabled=True)
    nav(A, "2.4", D, sec=36001)
    assert len(rows("alert_events")) == 1
    assert "000216" in rows("alert_events")[0]["message"]
    assert not read(c)["transactions"]


def test_close_only_for_estimate_no_afterhours_alert(c):
    rule(c, E)
    tick(E, "4.870", 6 * 3600)
    assert fund(c, E)["quote"]["price"] == "4.870"
    assert not rows("outbox")
    assert not fund(c, E)["live"]


def test_plan_scoped_and_not_on_gold_chart(c):
    plan(c, E)
    plan(c, A)
    tick(G, "4.89")
    nav(C, "2.6")
    assert not rows("outbox")
    tick(E, "5")
    tick(E, "4.89", 1)
    msgs = rows("outbox")
    assert len(msgs) == 1 and "第1批" in msgs[0]["body"] and "第2批" in msgs[0]["body"]
    assert "518880" in msgs[0]["body"] and "元/克" not in msgs[0]["body"]
    nav(A, "2.65")
    nav(A, "2.66", sec=5)
    assert len(rows("outbox")) == 2
    assert not c.get(P + "/markers").json()["targets"]
    post(
        c,
        T,
        batch_id=1,
        entry=dict(
            kind="etf",
            code="518880",
            side="buy",
            at=D,
            quantity="100",
            amount="499",
            fee="1",
        ),
    )
    assert read(c)["plans"][1]["batches"][0]["completion"] == "budget"
    assert (
        "第1批" not in rows("outbox")[0]["body"]
        and "元/份" in rows("outbox")[0]["body"]
    )


def subscribe(c, asset=A, batch_id=1, expected=200):
    return post(
        c,
        F + "/orders",
        expected,
        asset=asset,
        batch_id=batch_id,
        amount="500",
        at=D,
        channel="银行",
    )


def test_pending_cancel_and_confirm_actuals(c, monkeypatch):
    import app.funds as funds

    monkeypatch.setattr(funds.time, "time", lambda: NOW + 15)
    plan(c, A)
    nav(A, "2.7000")
    pending = subscribe(c)
    assert read(c)["totals"]["count"] == 0
    assert read(c)["plans"][0]["remaining"] == "700.00"
    path = F + "/orders/" + str(pending["id"])
    post(c, path + "/cancel")
    details = dict(at=D + " 09:50", quantity="190", fee="2", amount="500")
    post(c, path + "/confirm", 409, **details)
    assert not read(c)["transactions"]
    key = subscribe(c)["id"]
    url = F + f"/orders/{key}/confirm"
    post(c, url, 422, **dict(details, fee="501"))
    assert not read(c)["transactions"]
    post(c, url, **details)
    post(c, url, 409, **details)
    data = read(c)
    assert data["totals"]["reference"] == "513.00"
    assert data["totals"]["cost"] == "500.00"
    assert data["totals"]["fees"] == "2.00"
    assert data["plans"][0]["batches"][0]["completion"] == "budget"
    assert len(data["transactions"]) == 1
    assert data["transactions"][0]["key"] == A
    assert not [o for o in data["funds"]["orders"] if o["status"] == "pending"]


def test_same_class_links_and_no_cross_asset_spending(c):
    plan(c, A)
    subscribe(c, C, 1, 409)
    subscribe(c, E, None, 422)
    other = dict(
        kind="fund",
        code="000217",
        share="C",
        side="buy",
        at=D,
        quantity="20",
        amount="45",
    )
    post(c, T, 409, batch_id=1, entry=other)
    post(c, T, 422, entry=dict(other, share="A"))
    post(c, T, entry=other)
    assert read(c)["plans"][0]["remaining"] == "700.00"
    assert read(c)["totals"]["unpriced"] == 1
    assert not c.get(P + "/markers").json()["trades"]


def test_only_verified_assets_and_sessions(c):
    for k in ["gold", "fund:000216:C", "etf:999999:", "../evil"]:
        post(c, F + "/rules", 422, asset=k, direction="below", threshold="5")
    post(c, F + "/rules", 422, asset=E, direction="below", threshold="5.0001")
    post(
        c,
        P,
        422,
        asset="fund:000216:C",
        name="错误",
        reference="5",
        batches=[{"target": "4.8"}],
    )
    post(c, P, 422, asset=E, name="错误", reference="5", batches=[{"target": "4.8001"}])
    with TestClient(app, base_url="http://127.0.0.1") as anon:
        assert anon.get(F).status_code == 401
    assert "no-store" in c.get(F).headers["cache-control"]


def test_schedule_failure_isolated_and_offline(c, monkeypatch):
    from app import funds
    from app.collectors.funds import Sample

    calls = []

    def fetch(key):
        calls.append(key)
        if key != A:
            raise ValueError("private details")
        return Sample(A, "2.7000", "2026-06-17")

    monkeypatch.setattr(funds, "fetch", fetch)
    asyncio.run(funds.collect())
    assert not calls
    monkeypatch.setattr(funds, "OFFLINE", False)
    monkeypatch.setattr(funds.time, "time", lambda: NOW)
    asyncio.run(funds.collect())
    assert set(calls) == set(funds.CATALOG)
    assert fund(c, A)["quote"]["price"] == "2.7000"
    assert fund(c, C)["error"] and "private" not in fund(c, C)["error"]
    calls.clear()
    asyncio.run(funds.collect())
    assert not calls


def test_v3_snapshot_and_plans_retained(tmp_path):
    from app.ledger import schema, plan_schema

    path = tmp_path / "v3.db"
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute(
            "INSERT INTO schema_migrations VALUES(1,?,1)",
            (hashlib.sha256(SCHEMA.encode()).hexdigest(),),
        )
        schema.install(db)
        plan_schema.install(db)
        db.execute(
            "INSERT INTO plans(asset,name,reference,created,version) VALUES('gold','保留','700',1,1)"
        )
    initialize(path)
    initialize(path)
    with connect(path) as db:
        verify(db)
        assert (
            db.execute("select max(version) from schema_migrations").fetchone()[0] == len(migrations()) + 1
        )
        assert db.execute("select name from plans").fetchone()[0] == "保留"
    files = list((tmp_path / "backups").glob("before-funds-*.db"))
    assert len(files) == 1
    with connect(files[0]) as old:
        assert (
            old.execute("select max(version) from schema_migrations").fetchone()[0] == 3
        )


def test_disable_between_native_claim_and_failed_ack(c):
    from app.monitoring.events import acknowledge

    rule(c, E)
    plan(c, E)
    tick(E, "4.89")
    with connect(write=True) as db:
        ids = [claim(db, NOW + i)["id"] for i in [1, 2]]
    post(c, F + "/watch", asset=E, enabled=False)
    with connect(write=True) as db:
        for key in ids:
            acknowledge(db, key, "failed", "", NOW + 3)
        assert claim(db, NOW + 20) is None


def test_rule_direction_resume_and_delete(c):
    key = rule(c, A, "2.6000", "above")["id"]
    nav(A, "2.5000")
    nav(A, "2.6100", D, sec=36000)
    url = F + f"/rules/{key}"
    assert len(rows("outbox")) == 1
    post(c, url, enabled=False)
    assert rows("outbox")[0]["status"] == "expired"
    post(c, url, enabled=True)
    assert c.delete(url + f"?version={read(c)['version']}").status_code == 200
    assert not read(c)["funds"]["rules"]


def test_new_nav_not_replaced_by_history_and_manual_price_does_not_alert(
    c, monkeypatch
):
    from app import funds

    monkeypatch.setattr(funds.time, "time", lambda: NOW + 100)
    rule(c, A, "2.0000")
    nav(A, "2.7004")
    nav(A, "1.9000", "2026-06-16", sec=1, backfill=True)
    post(
        c,
        T,
        entry=dict(
            kind="fund",
            code="000216",
            share="A",
            side="buy",
            at="2026-01-01",
            quantity="100",
            amount="250",
        ),
    )
    assert read(c)["totals"]["reference"] == "270.04"
    post(c, L + "/quotes", asset=A, mode="share", at=D, price="1.80", source="手填")
    data = read(c)
    assert data["totals"]["reference"] == "180.00"
    assert not rows("outbox")
    q = data["assets"][0]["quote"]["id"]
    assert c.delete(f"{L}/quotes/{q}?version={data['version']}").status_code == 200
    assert read(c)["totals"]["reference"] == "270.04"
    monkeypatch.setattr(funds.time, "time", lambda: NOW + 8 * 86400)
    assert read(c)["totals"]["unpriced"] == 1


def test_confirm_conflicting_batch_only_on_explicit_unlink(c):
    plan(c, A)
    oid = subscribe(c)["id"]
    post(
        c,
        T,
        entry=dict(
            kind="fund",
            code="000216",
            share="A",
            side="buy",
            at="2026-05-15",
            quantity="200",
            amount="500",
        ),
        batch_id=1,
    )
    args = dict(at=D, amount="489.80", fee="0.20", quantity="182")
    url = F + f"/orders/{oid}/confirm"
    post(c, url, 409, **args)
    assert read(c)["funds"]["orders"][0]["status"] == "pending"
    assert len(read(c)["transactions"]) == 1
    post(c, url, link=False, **args)
    data = read(c)
    assert data["totals"]["cost"] == "989.80"
    assert data["plans"][0]["spent"] == "500.00"
    assert data["assets"][0]["quantity"] == "382"
