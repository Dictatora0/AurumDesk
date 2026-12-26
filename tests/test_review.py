from datetime import date, datetime, timedelta
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from app.database import engine
from app.main import app
from app.local_store import connect
from app.ledger import store
from app.ledger.core import normalize
from app.access import TOKEN
from app.collectors.markets import SH
from app.official import save_bars
from config import settings

API = "/api/v2/review"
DAY = date(2026, 6, 12)


def ts(d, clock="17:00:00"):
    return int(datetime.fromisoformat(f"{d} {clock}").replace(tzinfo=SH).timestamp())


@pytest.fixture
def c():
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    with TestClient(
        app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + TOKEN}
    ) as client:
        yield client
    engine.dispose()


def bar(db, day, close, available=None):
    save_bars(
        db,
        {str(day): (close - 1, close + 1, close - 2, close, 10)},
        "sge",
        available or ts(day),
    )


def history(db, end=DAY, late=False):
    from app.trading_calendar import closure

    for i in range(121):
        day = end - timedelta(days=120 - i)
        if closure(day) is False:
            bar(db, day, 600 + i, ts(end) if late else None)


def data(c):
    r = c.get(API + "?week=2026-06-12")
    assert r.status_code == 200, r.text[:200]
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def trade(db, side, at, quantity, amount, fee="0", **kw):
    return store.insert(
        db,
        normalize(
            dict(
                kind="gold",
                at=at,
                side=side,
                quantity=quantity,
                amount=amount,
                fee=fee,
                **kw,
            )
        ),
    )


def test_readonly_no_data_and_routes(c):
    assert c.get("/review").status_code == 200
    assert c.get(API + "?week=2099-01-01").status_code == 422
    assert c.get(API + "?week=0001-01-01").status_code == 422
    assert c.post(API + "/simulate", json={"fee": -1}).status_code == 422
    assert c.post(API + "/simulate", json={"end": "2099-01-01"}).status_code == 422
    assert c.get(API + "/runs/1").status_code == 404
    assert data(c)["market"]["change"] is None
    assert data(c)["forecast"]["live"]["coverage"] is None
    with TestClient(app, base_url="http://127.0.0.1") as anon:
        assert anon.get(API).status_code == 401
        assert anon.get("/review").status_code == 401


def test_market_spread_gaps_and_coverage(c):
    with connect(write=True) as db:
        bar(db, "2026-06-05", 600)
        bar(db, "2026-06-09", 608)
        bar(db, "2026-06-12", 630)
        bar(db, "2026-06-15", 660)
        for sym, clock, p in [
            ("Au99.99", "10:00:00", 607),
            ("XAU/CNY", "10:01:00", 600),
            ("Au99.99", "17:00:00", 625),
        ]:
            t = ts(DAY, clock)
            db.execute(
                "insert into quotes(symbol,ts,received,price,source,quality) values(?,?,?,?,'test','ok')",
                (sym, t, t, p),
            )
    m = data(c)["market"]
    assert m["expected"] == 5 and m["covered"] == 2 and m["coverage"] == 40
    assert len(m["missing"]) == 3 and m["spread"]["value"] == 7
    assert m["last"] == 630 and m["change"] == 5
    assert m["start"] == "2026-06-08" and m["end"] == "2026-06-14"


def test_personal_replay_fee_correction_plan_and_future(c):
    with connect(write=True) as db:
        bar(db, DAY, 630)
        trade(db, "opening", "2026-05-04", "2", "1000")
        buy = trade(db, "buy", "2026-06-08", "2", "1200", "4")
        trade(db, "sell", "2026-06-12", "1", "610", "1")
        trade(db, "buy", "2026-06-15", "1", "800")
        db.execute("insert into plans values(1,'gold','月度',590,1,3,0)")
        db.execute(
            "insert into plan_batches(id,plan_id,ordinal,target,budget) values(1,1,1,590,1200)"
        )
        db.execute("insert into trade_links values(?,1)", (buy,))
        store.finish(db)
    p = data(c)["personal"]
    assert (p["realized"], p["fees"], p["unrealized"], p["cost"]) == (
        "58.00",
        "5.00",
        "237.00",
        "1653.00",
    )
    assert p["buys"] == "1204.00" and p["sells"] == "609.00"
    assert p["plans"][0]["deviation"] == "20.00" and p["plans"][0]["spent"] == "1204.00"
    assert len(p["entries"]) == 2
    with connect(write=True) as db:
        store.amend(
            db,
            buy,
            normalize(
                dict(
                    kind="gold",
                    at="2026-06-08",
                    side="buy",
                    quantity="2",
                    amount="1180",
                    fee="4",
                )
            ),
        )
    p = data(c)["personal"]
    assert (
        p["cost"] == "1638.00"
        and p["realized"] == "63.00"
        and p["plans"][0]["deviation"] == "0.00"
    )


def test_incomplete_marks_and_unknown_cost(c):
    with connect(write=True) as db:
        trade(db, "opening", "2026-05-01", "4", "")
        trade(db, "sell", "2026-06-11", "1", "1000")
        store.insert(
            db,
            normalize(
                dict(
                    kind="fund",
                    code="000216",
                    share="A",
                    at="2026-06-05",
                    side="buy",
                    quantity="100",
                    amount="250",
                )
            ),
        )
        db.execute(
            "insert into quotes(symbol,contract,ts,received,price,source,quality) values('fund:000216:A','2026-06-12/1',?,?,2.8,'test','ok')",
            (ts("2026-06-15"), ts("2026-06-15")),
        )
        bar(db, DAY, 632)
    p = data(c)["personal"]
    assert p["cost"] is None and p["realized"] is None and p["unrealized"] is None
    assert p["marked"] == 1 and len(p["assets"]) == 2 and p["value"] is None


def test_no_cross_date_fill_or_high_flag():
    from app.analyzers.performance import calculate_forward_returns_from_series
    from app.analyzers.planning import _forecast_confidence

    d = datetime(2026, 6, 12, 10)
    result = calculate_forward_returns_from_series(
        signal_time=d,
        signal_price=100,
        horizons=[1, 3],
        price_timestamps=[d, d + timedelta(days=3)],
        price_values=[100, 101],
    )
    assert set(result) == {3}
    assert _forecast_confidence(600, basis_interval="1d")["level"] != "high"


def test_immutable_forecast_only_after_actual_receipt(c):
    from app.analyzers.review import capture, forecast

    with connect(write=True) as db:
        history(db, late=True)
        assert not capture(db, ts(DAY, "16:00:00"))
        assert capture(db, ts(DAY))
        old = tuple(db.execute("select * from forecast_snapshots").fetchone())
        assert not capture(db, ts(DAY) + 1)
        bar(db, DAY, 800, ts("2026-06-13"))
        bar(db, "2026-06-22", 601)
        assert not capture(db, ts("2026-06-13"))
        assert tuple(db.execute("select * from forecast_snapshots").fetchone()) == old
        live = forecast(db, ts("2026-06-23"))["live"]
        assert live["valid"] == 0 and live["closed"] == 1 and live["mae"] is None
        assert forecast(db, ts("2026-06-13"))["live"]["pending"] == 1
        assert forecast(db, ts("2026-06-10"))["live"]["rows"] == []


def test_exact_dates_and_baseline(c):
    from app.analyzers.review import capture, forecast

    with connect(write=True) as db:
        end = date(2026, 6, 5)
        history(db, end)
        assert capture(db, ts(end))
        bar(db, "2026-06-15", 720)
        f = forecast(db, ts("2026-06-16"))
        assert f["live"]["missing"] == 1 and f["live"]["missing_rate"] == 100
        bar(db, DAY, 724, ts("2026-06-16"))
        f = forecast(db, ts("2026-06-16"))
        assert f["live"]["valid"] == 1 and f["live"]["baseline_mae"] == 4
        assert f["live"]["coverage"] in (0, 100)
        assert f["replay"]["valid"] > 5 and f["live"]["missing"] == 0
        assert f["live"]["rows"][0]["target"] == str(DAY)
        assert f["live"]["mae"] == pytest.approx(
            abs(f["live"]["rows"][0]["point"] - 724), abs=0.001
        )


def test_strict_simulation_no_lookahead_revisions_and_costs(c):
    with connect(write=True) as db:
        history(db)
        bar(db, "2026-06-03", 200, ts("2026-06-20"))
        db.execute(
            "insert into domestic_analysis_signals(timestamp,created_at,price_cny_per_gram,signal_type) values('2026-06-04 12:00:00','2026-06-04 12:00:00',700,'buy')"
        )
    opts = dict(end="2026-06-12", window=90, horizon=7, fee=5, slippage=2)
    r = c.post(API + "/simulate", json=opts)
    assert r.status_code == 200, r.text[:200]
    first = r.json()
    assert first == c.post(API + "/simulate", json=opts).json()
    assert first["valid"] > 1 and first["signals"]["valid"] == 1
    assert first["rows"][0]["gross"] > first["rows"][0]["net"]
    with connect(write=True) as db:
        bar(db, "2026-06-15", 1000)
        assert db.execute("select count(*) from ledger_entries").fetchone()[0] == 0
        assert db.execute("select count(*) from simulation_runs").fetchone()[0] == 1
    assert c.post(API + "/simulate", json=opts).json() == first
    assert c.get(API + "/runs/" + str(first["id"])).json() == first
    assert data(c)["personal"]["entries"] == []


def test_backfill_not_passed_off_as_earlier_signals(c):
    with connect(write=True) as db:
        history(db, late=True)
    r = c.post(API + "/simulate", json={"end": str(DAY), "horizon": 7}).json()
    assert r["valid"] == 0 and r["unavailable"] > 10
    assert data(c)["forecast"]["live"]["valid"] == 0


def test_pause_captures(c):
    from app.analyzers.review import capture

    assert c.post(API + "/settings", json={"enabled": False}).status_code == 200
    with connect(write=True) as db:
        history(db)
        assert not capture(db, ts(DAY))
    assert not data(c)["enabled"]


def test_annual_coverage_exact_known_days(c):
    with connect(write=True) as db:
        bar(db, "2026-06-05", 666)
        bar(db, DAY, 700)
        bar(db, "2026-06-15", 710)
    m = data(c)["market"]
    assert m["history"]["last"] == str(DAY)
    assert m["history"]["count"] == 2 and m["history"]["expected"] == 6
    assert m["history"]["coverage"] == 33.33


def test_2027_calendar_and_year_change():
    from app.trading_calendar import closure, domestic_closed
    from app.analyzers.simulation import next_session

    for day in ["01-01", "02-12", "04-05", "05-05", "06-09", "09-15", "10-07"]:
        assert closure(date.fromisoformat("2027-" + day)) is True
    assert next_session(date(2026, 12, 31)) == date(2027, 1, 4)
    assert domestic_closed(datetime(2026, 12, 31, 21, 0))
    assert closure(date(2028, 1, 3)) is None


def test_cutoff_and_repeat_before_after_close(c):
    from app.api.review import Options
    from app.analyzers.simulation import simulate

    with connect(write=True) as db:
        history(db)
        early = simulate(db, Options(), DAY, ts(DAY, "17:30:00"))
        late = simulate(db, Options(), DAY, ts(DAY, "18:01:00"))
        assert late["count"] == early["count"] + 1
        assert not any(r["decision"] == str(DAY) for r in early["gaps"])
        assert late["gaps"][0]["decision"] == str(DAY)


def test_revision_after_decision_cannot_affect_day(c):
    from app.api.review import Options
    from app.analyzers.simulation import simulate

    with connect(write=True) as db:
        history(db)
        bar(db, DAY, 1.5, ts(DAY, "18:01:00"))
        result = simulate(db, Options(), DAY, ts(DAY, "19:00:00"))
        assert result["gaps"][0]["decision"] == str(DAY)
        assert result["gaps"][0]["fast"] > 700


def test_received_after_loader(c, monkeypatch):
    from app import official

    current = [ts(DAY, "17:59:59")]

    class Clock:
        def time(self):
            return current[0]

    monkeypatch.setattr(official, "time", Clock())

    def loader():
        current[0] += 5
        return {str(DAY): (600, 605, 598, 604, 1)}, "sge"

    official.sync_unit("delayed", loader)
    with connect() as db:
        assert (
            db.execute("SELECT available FROM daily_bars").fetchone()[0] == current[0]
        )


def test_raw_gaps_are_distinct(c):
    with connect(write=True) as db:
        history(db)
        db.execute("delete from daily_bars where day='2026-06-10'")
        for day in ["2026-06-03", "2026-06-05", "2026-06-12"]:
            db.execute(
                "insert into domestic_analysis_signals(timestamp,created_at,price_cny_per_gram,signal_type) values(?,?,700,'buy')",
                (day, day),
            )
    signals = c.post(API + "/simulate", json={"end": str(DAY)}).json()["signals"]
    assert (signals["pending"], signals["valid"], signals["missing"]) == (1, 1, 1)
    assert any(
        r["target"] == "2026-06-10" and r["status"] == "missing"
        for r in signals["gaps"]
    )


def test_no_stale_result_from_previous_clock(c):
    from app.api.review import Options
    from app.analyzers.simulation import simulate

    with connect(write=True) as db:
        history(db)
        db.execute("delete from daily_bars where day=?", (str(DAY),))
        db.execute(
            "insert into domestic_analysis_signals(timestamp,created_at,price_cny_per_gram,signal_type) values('2026-06-05','2026-06-05',700,'buy')"
        )
        morning = simulate(db, Options(), DAY, ts(DAY, "10:00:00"))
        completed = simulate(db, Options(), DAY, ts("2026-06-13"))
        assert morning["signals"]["pending"] == 1
        assert completed["signals"]["missing"] == 1


def test_no_actual_score_scheduled_for_closed_target(c):
    from app.analyzers.review import capture, forecast

    with connect(write=True) as db:
        end = date(2026, 12, 25)
        history(db, end)
        assert capture(db, ts(end))
        f = forecast(db, ts(end))["live"]
        assert f["rows"][0]["holiday"] is True
        assert f["valid"] == 0 and f["missing"] == 0
