from datetime import datetime
from pathlib import Path
from fastapi.testclient import TestClient
import pytest
from app.access import TOKEN
from app.collectors.markets import SH
from app.database import engine
from app.local_store import connect
from app.ledger import store
from app.ledger.core import normalize
from app.main import app
from app.official import save_bars
from config import settings

TODAY = "/api/v2/today"
NOW = datetime(2026, 6, 12, 10, tzinfo=SH)


@pytest.fixture
def c():
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    with TestClient(
        app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + TOKEN}
    ) as client:
        yield client
    engine.dispose()


def entry(db, side, quantity, amount, at="2026-06-12 09:31", kind="gold", **kw):
    return store.insert(
        db,
        normalize(
            dict(
                kind=kind, at=at, side=side, quantity=str(quantity), amount=amount, **kw
            )
        ),
    )


def fixture(db):
    t = int(NOW.timestamp())
    save_bars(db, {"2026-06-11": (590, 610, 580, 600, 10)}, "sge", t - 60000)
    q = db.execute(
        "INSERT INTO quotes(symbol,ts,received,price,source,quality) VALUES('Au99.99',?,?,620,'sge','ok')",
        (t, t),
    ).lastrowid
    db.execute("INSERT INTO market_state VALUES('Au99.99',?)", (q,))
    entry(db, "opening", 10, None, at="2026-06-10", channel="A")
    return t


def test_today_route_and_readonly(c):
    r = c.get(TODAY)
    assert r.status_code == 200 and r.json()["ledger_version"] == 0
    assert c.get("/today").status_code == 200
    assert r.json()["performance"]["coverage"] == {"count": 0, "total": 0}
    with TestClient(app, base_url="http://127.0.0.1") as anon:
        assert anon.get(TODAY).status_code == 401
        assert anon.get("/today").status_code == 401


def test_cashflow_missing_quote_and_unknown_basis(c):
    from app.ledger.performance import report

    with connect(write=True) as db:
        t = fixture(db)
        entry(db, "buy", 2, "1220", fee="2", channel="B")
        entry(db, "buy", 100, "112", kind="fund", code="123456", share="A")
        p = report(db, t)
        assert p["coverage"] == dict(count=1, total=2)
        assert p["total"] == "218.00"
        a = p["items"][0]
        assert (
            a["cost"] is None
            and a["previous"] == "6000.00"
            and a["current"] == "7440.00"
        )
        assert a["channels"] == {"A": "10", "B": "2"}
        assert p["items"][1]["reason"]
        save_bars(db, {"2026-06-11": (590, 610, 580, 601, 10)}, "rev", t + 300)
        assert report(db, t)["total"] == "218.00"


def test_sale_to_zero_and_same_day_roundtrip(c):
    from app.ledger.performance import report

    with connect(write=True) as db:
        t = fixture(db)
        entry(db, "sell", 10, "6200", fee="2", channel="A")
        entry(db, "buy", 3, "9", kind="etf", code="518880")
        entry(
            db,
            "sell",
            3,
            "12",
            kind="etf",
            code="518880",
            fee="1",
            at="2026-06-12 09:35",
        )
        p = report(db, t)
        assert p["total"] == "200.00" and p["coverage"]["count"] == 2
        assert report(db, t + 86400)["coverage"]["total"] == 0


def test_physical_and_channel_quotes(c):
    payload = dict(
        version=0,
        entry=dict(
            kind="gold",
            side="buy",
            quantity="10",
            amount="6200",
            at="2026-06-10",
            channel="店A",
            form="coin",
            pieces="2",
            purity="99.9",
            premium="50",
        ),
    )
    assert c.post("/api/v2/transactions", json=payload).status_code == 200
    quote = dict(
        version=1,
        asset="gold",
        channel="店A",
        at="2026-06-11",
        ask="624",
        bid="600",
        source="柜台",
    )
    assert c.post(TODAY + "/quotes", json=quote).status_code == 200
    assert c.post(TODAY + "/quotes", json=quote).status_code == 409
    r = c.get(TODAY).json()
    assert r["channel_quotes"][0]["ask"] == "624"
    assert r["performance"]["items"][0]["lots"][0]["pieces"] == "2"
    assert r["ledger_version"] == 2


def test_today_chart_samples_and_monitor_gap(c):
    import time

    t = int(time.time())
    with connect(write=True) as db:
        for d in [400, 10]:
            db.execute("INSERT INTO cycles(at,status) VALUES(?,'{}')", (t - d,))
            db.execute(
                "INSERT INTO quotes(symbol,ts,received,price,source,quality) VALUES('Au99.99',?,?,620,'sge','ok')",
                (t - d, t - d),
            )
    r = c.get(TODAY).json()
    assert r["gaps"][0] == {"previous": t - 400, "at": t - 10}
    assert r["traces"]["Au99.99"][-1] == [t - 10, 620]


def test_disabled_fund_does_not_imply_portfolio_value(c):
    from app.ledger.performance import report

    with connect(write=True) as db:
        t = int(NOW.timestamp())
        entry(db, "buy", 100, "112", kind="etf", code="518880")
        db.execute(
            "INSERT INTO quotes(symbol,ts,received,price,source,quality) VALUES('etf:518880:',?,?,1.13,'sse','ok')",
            (t, t),
        )
        db.execute("INSERT INTO fund_feeds(asset,enabled) VALUES('etf:518880:',0)")
        p = report(db, t)
        assert p["total"] is None
        assert "暂停" in p["items"][0]["reason"]
