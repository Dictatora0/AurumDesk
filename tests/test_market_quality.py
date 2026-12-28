"""Use isolated, timestamped observations. No network or application database."""

from datetime import datetime
import json
from pathlib import Path

import pytest

from app.collectors.funds import Sample
from app.collectors.markets import CNY, DOM, FX, FUT, SPOT, TTL, Tick
from app.database import engine, init_db
from app.funds import record
from app.local_store import connect
from app.market import ingest, snapshot
from app.monitoring.events import measure
from app.monitoring.notification_detail import current_quote
from config import settings

AT = int(datetime.fromisoformat("2026-06-18T10:00:00+08:00").timestamp())
NAV = "fund:000216:A"
ETF = "etf:518880:"


@pytest.fixture(autouse=True)
def empty_monitor():
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    init_db()
    with connect(write=True) as db:
        db.execute("DELETE FROM rules")


def test_source_known_expiry_and_cutover():
    ingest([Tick(DOM, 600, AT, "sample")], now=AT + 6)
    with connect(write=True) as db:

        def quote(now):
            return snapshot(db, now)["items"][DOM]

        assert quote(AT)["state"] != "live"
        q = quote(AT + TTL[DOM])
        assert q["eligible"] and q["known_at"] == AT + 6
        assert q["unit"] == "元/克" and q["source_at"] == AT
        assert q["expires_at"] == AT + TTL[DOM]
        assert quote(q["expires_at"] + 1)["reason_code"] == "expired"
        db.execute(
            "INSERT OR REPLACE INTO preferences VALUES('live_after',?)", (AT + 2,)
        )
        assert quote(AT + 12)["reason_code"] == "before_recovery"


def test_wrong_delivery_month_cannot_notify_or_seed_alert_state():
    with connect(write=True) as db:
        db.execute(
            "INSERT INTO rules(symbol,mode,threshold,minutes,cooldown) VALUES('GC','above',3000,1,1)"
        )
    ingest([Tick(FUT, 3100, AT, "sample", "GC2610")], now=AT)
    with connect() as db:
        assert not db.execute("SELECT * FROM alert_events").fetchall()
        assert not db.execute("SELECT * FROM alert_states").fetchall()
        q = snapshot(db, AT)["items"][FUT]
        assert not q["eligible"] and "GC2608" in q["reason"]


def test_unresolved_feed_failure_and_mismatched_conversion_inputs():
    ingest([Tick(SPOT, 3000, AT, "sample"), Tick(FX, 7, AT, "sample")], now=AT)
    with connect() as db:
        q = snapshot(db, AT)["items"][CNY]
        assert q["eligible"] and q["source_at"] == AT
    ingest([], {FX: "timeout"}, now=AT + 1)
    assert CNY not in ingest([Tick(SPOT, 2990, AT + 2, "sample")], now=AT + 2)
    with connect() as db:
        q = snapshot(db, AT + 2)["items"][CNY]
        assert q["state"] == "unavailable" and "汇率" in q["reason"]
    ingest([Tick(FX, 7, AT + 3, "sample")], now=AT + 3)
    with connect(write=True) as db:
        assert snapshot(db, AT + 3)["items"][CNY]["eligible"]
        db.execute("UPDATE quotes SET fx_id=NULL WHERE symbol=?", (CNY,))
        assert snapshot(db, AT + 3)["items"][CNY]["reason_code"] == "input_mismatch"


def test_etf_terminal_second_and_receipt_clock():
    record(Sample(ETF, "4", "2026-06-18", AT), AT + 3)
    with connect() as db:
        assert current_quote(db, ETF, {}, AT)["state"] != "live"
        q = current_quote(db, ETF, {}, AT + 3)
        assert q["unit"] == "元/份" and q["known_at"] == AT + 3
        assert q["eligible"] and q["source_at"] == AT
        assert current_quote(db, ETF, {}, AT + 121)["reason_code"] == "expired"
    close = AT + 5 * 3600 + 1
    record(Sample(ETF, "4", "2026-06-18", close), close)
    with connect() as db:
        q = current_quote(db, ETF, {}, close)
        assert q["quality"] == "close" and not q["eligible"]


def test_nav_source_day_is_not_a_fabricated_publication_time():
    record(Sample(NAV, "2.5", "2026-06-17"), AT)
    with connect() as db:
        q = current_quote(db, NAV, {}, AT)
        assert q["eligible"] and q["revision"] == 1
        assert q["source_day"] == "2026-06-17" and q["source_at"] is None
        assert q["known_at"] == AT and q["unit"] == "元/份"
    record(Sample(NAV, "2.6", "2026-06-17"), AT + 20)
    with connect() as db:
        q = current_quote(db, NAV, {}, AT + 20)
        assert not q["eligible"] and q["reason_code"] == "revision"
        assert q["revision"] == 2 and q["known_at"] == AT + 20


@pytest.mark.parametrize("kind", ["revision", "history", "future", "new"])
def test_plan_requires_observable_original_nav(kind):
    from app.analyzers.decision_review import compare

    record(Sample(NAV, "2.5", "2026-06-17"), AT + 10, backfill=kind == "history")
    if kind == "revision":
        record(Sample(NAV, "2.6", "2026-06-17"), AT + 20)
    with connect(write=True) as db:
        if kind == "future":
            db.execute("UPDATE fund_nav_versions SET known_at=?", (AT + 90,))
        inputs = dict(channel="银行", fee="1", step="1")
        case = dict(
            target="3",
            batch=1,
            balances=dict(total="20", available="20"),
            executable_quantity="1",
            quantity="0",
        )
        key = db.execute(
            """INSERT INTO decision_snapshots(trigger_key,digest,visible_at,ledger_version,
               asset,side,inputs,result,automatic) VALUES('manual','test',?,0,?,'buy',?,?,0)""",
            (AT, NAV, json.dumps(inputs), json.dumps(case)),
        ).lastrowid
        for created, stamp in [
            (AT + 60, "2026-06-18 10:01:00"),
            (AT + 604800, "2026-06-25 10:00:00"),
        ]:
            db.execute(
                """INSERT INTO channel_quotes(asset,channel,created,at,ask,bid,source)
                          VALUES(?,'银行',?,?,'2.7','2.6','test')""",
                (NAV, created, stamp),
            )
        result = compare(db, key, 7, 0, AT + 604801)
        assert result["state"] == "valid"
        assert (result["plan"] is not None) == (kind == "new")
        if kind != "new":
            assert result["plan_note"]


def test_later_received_baseline_never_qualifies_for_live_alert():
    with connect(write=True) as db:
        for ts, known in [(AT - 60, AT + 2), (AT, AT)]:
            db.execute(
                """INSERT INTO quotes(symbol,ts,received,price,source,quality)
                       VALUES('Au99.99',?,?,600,'test','ok')""",
                (ts, known),
            )
        q = db.execute("SELECT * FROM quotes ORDER BY id DESC").fetchone()
        assert measure(db, q, dict(minutes=1, mode="up")) == (None, None)


def test_sync_with_future_fx_cannot_reuse_an_old_leg():
    ingest([Tick(SPOT, 3010, AT, "sample"), Tick(FX, 7, AT, "sample")], now=AT)
    changes = ingest(
        [Tick(SPOT, 3000, AT + 10, "sample"), Tick(FX, 7, AT + 20, "sample")],
        now=AT + 10,
    )
    assert CNY not in changes
    with connect() as db:
        assert snapshot(db, AT + 10)["items"][CNY]["state"] == "unavailable"


def test_conversion_expires_at_earliest_leg_and_explains_domestic_skew():
    ingest(
        [Tick(SPOT, 3010, AT, "sample"), Tick(FX, 7, AT + 100, "sample")], now=AT + 100
    )
    ingest([Tick(DOM, 620, AT + 121, "sample")], now=AT + 121)
    with connect() as db:
        book = snapshot(db, AT + 121)
        assert book["items"][CNY]["expires_at"] == AT + TTL[SPOT]
        assert book["spread"] is None and "120" in book["spread_reason"]
        assert snapshot(db, AT + 181)["items"][CNY]["state"] == "unavailable"


@pytest.mark.parametrize(
    "stamp,source,contract",
    [(-1, "sample", ""), (AT, "", ""), (AT, "sample", "GC2608")],
)
def test_raw_tick_identity_guard(stamp, source, contract):
    with pytest.raises(ValueError):
        Tick(DOM, 610, stamp, source, contract)


def test_official_daily_series_hides_later_revisions_and_future_days(monkeypatch):
    from app import official

    day = "2026-06-17"
    with connect(write=True) as db:
        original = (600, 630, 590, 620, 11)
        official.save_bars(
            db, {day: original, "2026-06-19": original}, "first", AT - 10
        )
        official.save_bars(db, {day: (600, 630, 590, 625, 11)}, "revised", AT + 10)
    monkeypatch.setattr(official.time, "time", lambda: AT)
    (bar,) = official.series(5)
    assert bar["day"] == day and bar["revision"] == 1 and bar["close"] == 620
    assert bar["unit"] == "元/克" and bar["known_at"] == AT - 10
    assert bar["source_at"] is None and not bar["eligible"]


def test_daily_rsi_uses_revision_available_at_observation():
    from app import official

    with connect(write=True) as db:
        for i in range(15):
            official.save_bars(
                db,
                {f"2026-06-{i + 1:02}": (600, 630, 590, 600 + i, 10)},
                "first",
                AT - 10,
            )
        official.save_bars(
            db, {"2026-06-15": (600, 630, 590, 592, 10)}, "revision", AT + 1
        )
        assert measure(db, {"received": AT}, {"mode": "rsi_high"}) == (100, None)


def test_bank_board_is_reference_only_and_discloses_missing_clock(monkeypatch):
    from app.collectors import bank_gold as bank

    monkeypatch.setattr(bank, "OFFLINE", False)
    monkeypatch.setattr(bank, "_cache", None)
    monkeypatch.setattr(bank.time, "time", lambda: AT)
    monkeypatch.setattr(
        bank, "fetch", lambda _: dict(day="2026-06-18", at=None, fresh=False)
    )
    for q in bank.board()["items"]:
        assert q["reason_code"] == "day_only" and q["known_at"] == AT
        assert q["source_at"] is None and not q["eligible"] and q["unit"] == "元/克"


def test_bad_roll_does_not_poison_futures_feed_or_replace_verified_state():
    from app.market import current

    ingest([Tick(FUT, 3020, AT, "verified", "GC2608")], now=AT)
    ingest([Tick(FUT, 3530, AT + 400, "invalid", "GC2610")], now=AT + 400)
    with connect() as db:
        assert current(db, FUT)["quality"] == "ok"
        assert not snapshot(db, AT + 400)["items"][FUT]["eligible"]
    changes = ingest([Tick(FUT, 3030, AT + 710, "verified", "GC2608")], now=AT + 710)
    assert changes[FUT]["contract"] == "GC2608"


def test_same_second_composite_uses_latest_base_known_at_trigger():
    with connect(write=True) as db:
        for ts, received, price in [
            (AT - 60, AT - 60, 600),
            (AT - 60, AT - 59, 604),
            (AT, AT, 610),
        ]:
            db.execute(
                """INSERT INTO quotes(symbol,ts,received,price,source,quality)
                   VALUES('XAU/CNY',?,?,?,'test','ok')""",
                (ts, received, price),
            )
        q = db.execute("SELECT * FROM quotes ORDER BY id DESC").fetchone()
        assert measure(db, q, dict(mode="up", minutes=1))[1] == 2


def test_replay_excludes_reference_observed_after_the_decision():
    from app.analyzers.decision_review import compare

    with connect(write=True) as db:
        inputs = dict(channel="银行", fee="1", step="1")
        case = dict(
            reference=dict(ts=AT - 10, known_at=AT + 1),
            balances=dict(total="800", available="800"),
            executable_quantity="1",
            quantity="0",
        )
        key = db.execute(
            """INSERT INTO decision_snapshots(trigger_key,digest,visible_at,ledger_version,
               asset,side,inputs,result,automatic) VALUES('manual','test',?,0,'gold','buy',?,?,0)""",
            (AT, json.dumps(inputs), json.dumps(case)),
        ).lastrowid
        for created, stamp in [
            (AT + 60, "2026-06-18 10:01:00"),
            (AT + 604800, "2026-06-25 10:00:00"),
        ]:
            db.execute(
                """INSERT INTO channel_quotes(asset,channel,created,at,ask,bid,source)
                          VALUES('gold','银行',?,?,'610','609','test')""",
                (created, stamp),
            )
        result = compare(db, key, 7, 0, AT + 604801)
        assert result["state"] == "missing" and "获知" in result["reason"]


def test_oversize_receipt_delay_is_not_a_valid_alert_baseline():
    with connect(write=True) as db:
        for ts, received in [(AT - 600, AT - 1), (AT, AT)]:
            db.execute(
                """INSERT INTO quotes(symbol,ts,received,price,source,quality)
                   VALUES('Au99.99',?,?,610,'test','ok')""",
                (ts, received),
            )
        q = db.execute("SELECT * FROM quotes ORDER BY id DESC").fetchone()
        assert measure(db, q, dict(mode="up", minutes=10)) == (None, None)
