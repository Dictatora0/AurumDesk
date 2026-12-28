"""Local simulations use only information observable at each checkpoint."""

from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.access import TOKEN
from app.collectors.markets import DOM, FUT, SPOT, SH
from app.database import engine
from app.local_store import connect
from app.main import app
from config import settings


@pytest.fixture
def c():
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    with TestClient(
        app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + TOKEN}
    ) as client:
        yield client


def ts(local):
    return int(datetime.fromisoformat(local).replace(tzinfo=SH).timestamp())


def tick(db, at, price, symbol=DOM, contract="", quality="ok", received=None):
    db.execute(
        """INSERT INTO quotes(symbol,contract,ts,received,price,source,quality)
        VALUES(?,?,?,?,?,'test',?)""",
        (symbol, contract, at, received or at, price, quality),
    )


def simulate(c, monkeypatch, now, **kwargs):
    monkeypatch.setattr("app.api.markets.time.time", lambda: now)
    rule = dict(symbol=DOM, mode="below", threshold=700, major=690, cooldown=20)
    rule.update(kwargs)
    result = c.post("/api/v2/rules/simulate?days=7", json=rule)
    assert result.status_code == 200, result.text
    return result.json()


def test_preview_only_counts_crossings_and_respects_cooldown_and_escalation(
    c, monkeypatch
):
    t = ts("2026-12-24 10:00")
    with connect(write=True) as db:
        for i, px in enumerate([705, 700, 699, 701, 699, 690, 689]):
            tick(db, t + 30 * i, px)
        tick(db, t + 212, 707, quality="delayed")
        tick(db, t + 245, 704, received=t + 400)
        before = list(db.execute("SELECT * FROM rules ORDER BY id"))
    result = simulate(c, monkeypatch, t + 300)
    assert (result["samples"], result["eligible"], result["observed_days"]) == (7, 7, 1)
    assert result["counts"] == dict(send=2, quiet=0, cooldown=1, major=1)
    assert [x["value"] for x in result["recent"]] == [690, 699, 700]
    with connect() as db:
        assert before == list(db.execute("SELECT * FROM rules ORDER BY id"))
        for name in ("alert_states", "alert_events", "outbox"):
            assert db.execute(f"select count(*) from {name}").fetchone()[0] == 0


def test_preview_quiet_time_and_contracts(c, monkeypatch):
    t = ts("2026-12-24 23:05")
    with connect(write=True) as db:
        tick(db, t, 4010, FUT, "GC2702")
        tick(db, t + 10, 4010, FUT, "GC2704")
        tick(db, t + 25, 4030, FUT, "GC2704")
    r = simulate(
        c, monkeypatch, t + 45, symbol=FUT, mode="above", threshold=4010, major=4030
    )
    assert r["counts"] == dict(send=1, quiet=2, cooldown=0, major=1)
    assert r["recent"][0]["contract"] == "GC2704"


def test_preview_no_future_baseline_or_fabricated_samples(c, monkeypatch):
    t = ts("2026-12-24 10:00")
    with connect(write=True) as db:
        tick(db, t, 100, SPOT, received=t + 100)
        tick(db, t + 60, 98, SPOT)
        tick(db, t + 120, 96, SPOT)
    r = simulate(
        c,
        monkeypatch,
        t + 125,
        symbol=SPOT,
        mode="down",
        threshold=2,
        major=None,
        minutes=1,
    )
    assert r["eligible"] == 1 and r["missing_base"] == 2
    assert r["recent"][0]["at"] == t + 120
    empty = simulate(c, monkeypatch, t + 125)
    assert not empty["eligible"] and empty["first"] is None and not empty["recent"]
    assert (
        c.post(
            "/api/v2/rules/simulate?days=8",
            json=dict(symbol=DOM, mode="up", threshold=1),
        ).status_code
        == 422
    )


def test_calendar_schedules_in_beijing_with_dst_and_expiry(c, monkeypatch):
    now = ts("2026-12-27 10:00")
    monkeypatch.setattr("app.api.today.time.time", lambda: now)
    r = c.get("/api/v2/today/calendar")
    assert r.status_code == 200
    d = r.json()
    assert [e["at"] for e in d["upcoming"][:3]] == [
        ts("2027-01-08 21:30"),
        ts("2027-01-13 21:30"),
        ts("2027-01-28 03:00"),
    ]
    assert d["recent"][0]["kind"] == "CPI"
    monkeypatch.setattr("app.api.today.time.time", lambda: ts("2027-06-01 00:00"))
    d = c.get("/api/v2/today/calendar").json()
    assert [e["at"] for e in d["upcoming"][:3]] == [
        ts("2027-06-04 20:30"),
        ts("2027-06-10 02:00"),
        ts("2027-06-10 20:30"),
    ]
    monkeypatch.setattr("app.api.today.time.time", lambda: ts("2028-03-01 00:00"))
    d = c.get("/api/v2/today/calendar").json()
    assert d["expired"] and not d["upcoming"]


def test_event_window_checks_quote_availability_and_gaps(c, monkeypatch):
    t = ts("2026-12-10 21:30")
    with connect(write=True) as db:
        tick(db, t - 60, 4000, SPOT)
        tick(db, t - 30, 3000, SPOT, received=t + 1)
        tick(db, t + 1801, 4040, SPOT)
        tick(db, t + 1830, 4050, SPOT)
        tick(db, t - 360, 700)
        tick(db, t + 1800, 704)
    monkeypatch.setattr("app.api.today.time.time", lambda: t + 1799)
    r = c.get("/api/v2/today/calendar")
    assert r.status_code == 200
    assert r.json()["recent"][0]["status"] == "pending"
    monkeypatch.setattr("app.api.today.time.time", lambda: t + 2101)
    event = c.get("/api/v2/today/calendar").json()["recent"][0]
    assert event["changes"][SPOT]["pct"] == 1
    assert event["changes"][DOM] is None


def test_public_bank_parsers_preserve_dates_and_direction(c):
    from app.collectors import bank_gold as bank

    now = ts("2026-12-27 10:30:31")
    ccb = b"""<ReferencePriceSettlements><ReferencePriceSettlement>
    <PM_Txn_Vrty_Cd>23</PM_Txn_Vrty_Cd><CcyCd>156</CcyCd>
    <Cst_Buy_Prc>784.94</Cst_Buy_Prc><Cst_Sell_Prc>778.94</Cst_Sell_Prc>
    <Tms>2026-12-27 10:30:00.000</Tms></ReferencePriceSettlement></ReferencePriceSettlements>"""
    q = bank.parse_ccb(ccb, now)
    assert (q["ask"], q["bid"], q["at"], q["fresh"]) == (
        "784.94",
        "778.94",
        now - 31,
        True,
    )
    assert not bank.parse_ccb(ccb, now + 300)["fresh"]
    for bad in (
        ccb.replace(b"156", b"840"),
        ccb.replace(b"778.94", b"800"),
        ccb.replace(b"784.94", b"NaN"),
    ):
        with pytest.raises(ValueError):
            bank.parse_ccb(bad, now)
    with pytest.raises(ValueError):
        bank.parse_ccb(ccb, now - 40)
    icbc = {
        "sysdate": "2026-12-27 10:30:30",
        "TranErrorCode": "",
        "rf": [
            dict(
                ProductName="积存金",
                proCode="080020000521",
                ActivePrice="782.33",
                RegPrice="780.11",
                SellPrice="782.33",
                ActiveDate="2026-12-26",
            )
        ],
    }
    q = bank.parse_icbc(icbc, now)
    assert q["ask"] == q["bid"] == "782.33"
    assert not q["fresh"] and q["at"] is None and q["day"] == "2026-12-26"
    icbc["rf"][0]["proCode"] = "wrong"
    with pytest.raises(ValueError):
        bank.parse_icbc(icbc, now)


def test_bank_sources_offline_and_isolated_failures(c, monkeypatch):
    url = "/api/v2/today/banks"
    r = c.get(url)
    assert r.status_code == 200
    assert r.json()["offline"] and not r.json()["items"]
    from app.collectors import bank_gold as bank

    t = ts("2026-12-25 10:00")

    def fetch(source):
        if source == "icbc":
            raise TimeoutError()
        return dict(ask="700", bid="697", at=t, day="2026-12-25", fresh=True)

    monkeypatch.setattr(bank, "OFFLINE", False)
    monkeypatch.setattr(bank, "fetch", fetch)
    monkeypatch.setattr(bank.time, "time", lambda: t)
    items = c.get(url).json()["items"]
    assert any(q["code"] == "icbc" and q["error"] for q in items)
    assert any(q["code"] == "ccb" and q["ask"] == "700" for q in items)
    with connect() as db:
        assert not db.execute("SELECT 1 FROM channel_quotes").fetchone()


def test_channel_totals_compare_like_times_and_require_explicit_fees(c, monkeypatch):
    t = ts("2026-12-25 10:00")
    with connect(write=True) as db:
        for channel, at, ask, bid in [
            ("甲", "10:00:00", "700", "699"),
            ("乙", "09:59:00", "701", "698"),
            ("丙", "09:57:00", "680", "670"),
            ("丁", "09:54:00", "670", "669"),
        ]:
            db.execute(
                """INSERT INTO channel_quotes(asset,channel,at,ask,bid,source,created)
               VALUES('gold',?,?,?,?,'test',?)""",
                (channel, "2026-12-25 " + at, ask, bid, t),
            )
    monkeypatch.setattr("app.api.today.time.time", lambda: t)
    body = dict(
        quantity="2",
        channels=[
            dict(id=1, buy_fee="3", sell_fee="4"),
            dict(id=2, buy_fee="0", sell_fee="0"),
            dict(id=3),
            dict(id=4),
        ],
    )
    url = "/api/v2/today/compare"
    r = c.post(url, json=body)
    assert r.status_code == 200
    d = r.json()
    assert d["best_buy"] == [2] and d["best_sell"] == [2]
    assert (d["items"][0]["paid"], d["items"][0]["net"], d["items"][0]["spread"]) == (
        "1403.00",
        "1394.00",
        "9.00",
    )
    assert [q["state"] for q in d["items"]] == ["ok", "ok", "skew", "stale"]
    body["channels"][0]["buy_fee"] = ""
    assert c.post(url, json=body).json()["best_buy"] == []
    with connect(write=True) as db:
        db.execute("UPDATE channel_quotes SET revoked=? WHERE id=1", (t,))
    assert c.post(url, json=body).status_code == 409


def test_revised_fomc_calendar_excludes_october_strategy_session(c, monkeypatch):
    monkeypatch.setattr("app.api.today.time.time", lambda: ts("2027-10-20 11:00"))
    d = c.get("/api/v2/today/calendar").json()
    assert [e["at"] for e in d["upcoming"] if e["kind"] == "FOMC"] == [
        ts("2027-11-18 03:00")
    ]


def test_public_feed_uses_system_transport_without_credentials(monkeypatch):
    import subprocess
    import json
    from app.collectors import bank_gold as bank

    def read(args, **opts):
        assert args[:2] == ["/usr/bin/curl", "-q"]
        assert (
            "--insecure" not in args and "-k" not in args and "--location" not in args
        )
        assert args[-1].endswith("goldCode=CMBC-JCJ")
        return json.dumps(
            dict(
                success=True,
                resultData=dict(
                    success=True,
                    data=dict(
                        uniqueCode="CMBC-JCJ",
                        name="民生银行积存金",
                        lastPrice=701,
                        tradeDateTime=dict(
                            year=2026,
                            monthValue=12,
                            dayOfMonth=25,
                            hour=10,
                            minute=12,
                            second=22,
                        ),
                    ),
                ),
            )
        ).encode()

    monkeypatch.setattr(subprocess, "check_output", read)
    r = bank.fetch("cmbc")
    assert r["last"] == "701" and not r.get("bid") and not r.get("ask")


def test_interactive_tools_are_reachable_from_the_existing_pages(c):
    for route, ids in {
        "/today": [
            "bank-open",
            "bank-board",
            "calendar-next",
            "calendar-body",
            "compare-channels",
            "channel-form",
        ],
        "/monitor": ["test-rule", "test-days", "rule-results"],
        "/review": ["track-form", "track-results"],
    }.items():
        html = c.get(route).text
        for identity in ids:
            assert f'id="{identity}"' in html


def test_comparison_blocks_inverted_manual_spreads(c, monkeypatch):
    t = ts("2026-12-25 10:00")
    with connect(write=True) as db:
        for channel, bid in [("甲", "710"), ("乙", "699")]:
            db.execute(
                """INSERT INTO channel_quotes(asset,channel,at,ask,bid,source,created)
                  VALUES('gold',?,'2026-12-25 10:00:00','700',?,'test',?)""",
                (channel, bid, t),
            )
    monkeypatch.setattr("app.api.today.time.time", lambda: t)
    d = c.post(
        "/api/v2/today/compare",
        json=dict(
            quantity="1",
            channels=[dict(id=i, buy_fee="0", sell_fee="0") for i in [1, 2]],
        ),
    ).json()
    assert d["items"][0]["state"] == "inverted"
    assert not d["best_sell"] and not d["best_buy"]
