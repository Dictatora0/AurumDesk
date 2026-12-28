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
            ("USD/CNY", "10:01:00", 7),
            ("XAU/USD", "10:01:00", 2666),
            ("XAU/CNY", "10:01:00", 600),
            ("Au99.99", "17:00:00", 625),
        ]:
            t = ts(DAY, clock)
            db.execute(
                "insert into quotes(symbol,ts,received,price,source,quality) values(?,?,?,?,'test','ok')",
                (sym, t, t, p),
            )
        db.execute("""UPDATE quotes SET spot_id=(SELECT id FROM quotes WHERE symbol='XAU/USD'),
                    fx_id=(SELECT id FROM quotes WHERE symbol='USD/CNY') WHERE symbol='XAU/CNY'""")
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
        db.execute(
            "insert into plans(id,asset,name,reference,created,version,paused) values(1,'gold','月度',590,1,3,0)"
        )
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


@pytest.mark.parametrize("gap,ok", [(120, True), (121, False), (200, False)])
def test_spread_compares_all_three_feeds_as_of_receipt(c, gap, ok):
    from app.analyzers.weekly import paired_spread
    from app.market import snapshot
    from app.collectors.markets import SPOT, DOM, FX, CNY

    start = ts(DAY, "10:00:00")
    with connect(write=True) as db:

        def quote(symbol, offset, value, spot=None, fx=None):
            qt = start + offset
            key = db.execute(
                "insert into quotes(symbol,ts,received,price,source,quality,spot_id,fx_id) values(?,?,?,?,'test','ok',?,?)",
                (symbol, qt, qt, value, spot, fx),
            ).lastrowid
            db.execute("insert into market_state values(?,?)", (symbol, key))
            return key

        fx = quote(FX, 0, 7)
        spot = quote(SPOT, 100, 2700)
        quote(CNY, 100, 608, spot, fx)
        quote(DOM, gap, 609)
        now = start + gap
        assert (snapshot(db, now)["spread"] is not None) is ok
        row = paired_spread(db, DAY, now + 1)
        assert bool(row) is ok
        if ok:
            assert row["gap"] == gap
            db.execute("update quotes set received=? where id=?", (now + 30, fx))
            assert not paired_spread(db, DAY, now + 1)
            db.execute("update quotes set received=ts,fx_id=null")
            assert not paired_spread(db, DAY, now + 1)


def saved_case(db, at, **updates):
    import json

    inp = dict(
        channel="银行", fee="1", step="1", quantity="2", side="buy", asset="gold"
    )
    case = dict(
        as_of=at,
        side="buy",
        asset="gold",
        title="加仓试算",
        quantity="10",
        unit="克",
        target="610",
        balances=dict(total="1500", plan="1500", batch="1500", available="1500"),
        inputs=inp,
        executable_quantity="2",
        scenario=dict(quantity="2", price="600", gross="1200", cash="-1201"),
        channel_quote=dict(ask="600", bid="599", at="2026-06-10 10:00:00"),
    )
    case.update(updates)
    return db.execute(
        """INSERT INTO decision_snapshots(trigger_key,digest,visible_at,ledger_version,
        asset,side,inputs,result,automatic) VALUES('manual',?,?,0,'gold','buy',?,?,0)""",
        (str(at), at, json.dumps(inp), json.dumps(case)),
    ).lastrowid


def test_decision_week_tracks_deferrals_and_only_valid_fills(c):
    t = ts("2026-06-10", "10:00:00")
    with connect(write=True) as db:
        key = saved_case(db, t)
        db.execute(
            "INSERT INTO decision_outcomes(decision_id,created,reason) VALUES(?,?,?)",
            (key, t, "等待价格"),
        )
        buy = trade(db, "buy", "2026-06-10 11:00", "1", "601", "1")
        store.finish(db)
        db.execute(
            "INSERT INTO decision_outcomes(decision_id,created,trade_id,sequence) VALUES(?,?,?,1)",
            (key, t + 3600, buy),
        )
    result = data(c)["decisions"]
    assert result["reviewed"] == 1 and result["rows"][0]["status"] == "部分成交"
    assert result["rows"][0]["actual"] == "602.00"
    with connect(write=True) as db:
        store.amend(db, buy)
    row = data(c)["decisions"]["rows"][0]
    assert (
        row["status"] == "成交待核对"
        and row["reasons"] == ["等待价格"]
        and row["actual"] is None
    )


def test_snapshot_simulation_uses_subsequent_channel_quote_only(c):
    t = ts("2026-06-10", "10:00:00")
    path = API + "/decisions/simulate"
    with connect(write=True) as db:
        key = saved_case(db, t)

        def quote(created, at, ask, bid):
            db.execute(
                """INSERT INTO channel_quotes(asset,channel,created,at,ask,bid,source)
                      VALUES('gold','银行',?,?,?,?,'test')""",
                (created, at, ask, bid),
            )

        quote(t, "2026-06-10 10:00:00", "600", "599")
        quote(t + 864000, "2026-06-10 10:00:05", "450", "449")
        quote(t + 60, "2026-06-10 10:01:00", "605", "604")
    request = dict(decision_id=key, horizon=7, slippage=0)
    r = c.post(path, json=request)
    assert r.status_code == 200 and r.json()["state"] == "missing"
    with connect(write=True) as db:
        quote(t + 86400, "2026-06-11 10:00:00", "580", "579")
        quote(t + 604800, "2026-06-17 10:00:00", "621", "620")
    result = c.post(path, json=request).json()
    assert result["state"] == "valid" and result["entry"] == "605"
    assert result["decision"]["delta"] == "29.00" and result["hold"]["delta"] == "0.00"
    assert result["decision"]["drawdown_pct"] > 0
    assert c.post(path, json=request).json() == result
    assert not c.get("/api/v2/transactions").json()["items"]


def test_today_compares_only_complete_observation_groups(c, monkeypatch):
    from app.collectors.markets import DOM, SPOT, FX, Tick
    from app.market import ingest

    at = ts(DAY, "10:00:00")

    def collect(t, gold, spot, fx):
        ingest(
            [
                Tick(symbol, price, t, "test")
                for symbol, price in [(DOM, gold), (SPOT, spot), (FX, fx)]
            ],
            now=t,
        )

    collect(at, 615, 2700, 7)
    collect(at + 60, 620, 2710, 7.01)
    monkeypatch.setattr("app.api.today.time.time", lambda: at + 60)
    d = c.get("/api/v2/today").json()["spread_change"]
    assert d["previous"]["at"] == at and d["current"]["at"] == at + 60
    assert d["delta"]["spot"] == 10 and d["delta"]["fx"] == pytest.approx(0.01)
    assert d["delta"]["domestic"] == 5
    assert d["delta"]["spread"] + d["delta"]["converted"] == pytest.approx(5)
    with connect(write=True) as db:
        db.execute("UPDATE quotes SET fx_id=NULL WHERE received=?", (at + 60,))
    d = c.get("/api/v2/today").json()["spread_change"]
    assert d["current"] is None and d["previous"]["at"] == at and d["delta"] is None


def test_journal_marks_missing_evidence_and_counts_actual_resubmissions(c):
    t = ts("2026-06-10", "10:00:00")
    with connect(write=True) as db:
        saved_case(db, t)
        db.execute(
            """INSERT INTO outbox(id,created,title,body,status,updated)
                    VALUES(1,?,'a','b','sending',?)""",
            (t, t),
        )
        db.execute(
            "INSERT INTO alert_events(id,at,rule,message,notification) VALUES(1,?,'plan:1','购买条件',1)",
            (t,),
        )
        for n, status in enumerate(["failed", "submitted", "submitted"], 1):
            db.execute(
                """INSERT INTO notification_attempts(notification,attempt,at,title,body,items,status)
             VALUES(1,?,?,'a','b','[{"event_id":1,"batches":[1]}]',?)""",
                (n, t + n, status),
            )
    d = data(c)["decisions"]
    assert d["duplicates"] == 1 and d["triggers"] == 1
    assert d["events"][0]["submissions"] == 2
    assert d["rows"][0]["status"] == "条件失效" and d["reviewed"] == 0
    assert c.get("/api/v2/markets").json()["latest_notice"]["status"] == "unknown"


def test_forward_model_observations_split_rules_and_refuse_late_data(c):
    import json
    from app.analyzers.probability_model import forward_results

    t = ts("2026-06-12", "10:00:00")
    stop = t + 7 * 86400
    with connect(write=True) as db:
        for source in ("logistic_regression", "heuristic", "legacy"):
            meta = dict(
                probability_source=source,
                probability_samples=72,
                probability_version="v1",
                probability_span=["2025-09-05", "2026-06-02"],
                upside_probability=0.8,
                probability_horizon_days=7,
            )
            db.execute(
                """INSERT INTO domestic_analysis_signals(timestamp,signal_type,
                    price_cny_per_gram,indicators,created_at) VALUES(?,'buy',620,?,?)""",
                ("2026-06-12 10:00:00", json.dumps(meta), "2026-06-12 10:00:00"),
            )
        assert forward_results(db, t + 10)["models"][0]["pending"] == 1
        db.execute(
            """INSERT INTO quotes(symbol,ts,received,price,source,quality)
            VALUES('Au99.99',?,?,600,'test','ok')""",
            (stop, stop + 3600),
        )
        assert forward_results(db, stop + 4800)["models"][0]["missing"] == 1
        db.execute(
            """INSERT INTO quotes(symbol,ts,received,price,source,quality)
            VALUES('Au99.99',?,?,650,'test','ok')""",
            (stop + 1, stop + 1),
        )
        r = forward_results(db, stop + 600)
        assert r["unverified"] == 1 and len(r["models"]) == 2
        for m in r["models"]:
            assert m["valid"] == 1 and m["brier"] == pytest.approx(0.04)
            assert m["span"] == ["2025-09-05", "2026-06-02"] and m["samples"] == 72


def test_relinked_correction_keeps_original_and_counts_current_once(c):
    t = ts("2026-06-10", "10:00:00")
    with connect(write=True) as db:
        key = saved_case(db, t)
        buy = trade(db, "buy", "2026-06-10 11:00", "2", "1200", "1")
        store.finish(db)
        db.execute(
            "INSERT INTO decision_outcomes(decision_id,created,trade_id,sequence) VALUES(?,?,?,1)",
            (key, t + 3600, buy),
        )
        store.amend(
            db,
            buy,
            normalize(
                dict(
                    kind="gold",
                    side="buy",
                    at="2026-06-10 11:00",
                    quantity="2",
                    amount="1190",
                    fee="1",
                )
            ),
        )
        replacement = store.active(db)[0]["id"]
        db.execute(
            "INSERT INTO decision_outcomes(decision_id,created,trade_id,sequence) VALUES(?,?,?,1)",
            (key, t + 3700, replacement),
        )
    d = data(c)["decisions"]
    assert d["fills"] == 1
    row = d["rows"][0]
    assert row["status"] == "已成交" and row["actual"] == "1191.00"
    assert row["trades"] == [replacement] and row["invalid"] == [buy]


def test_track_record_separates_simulations_actual_fills_and_unavailable(
    c, monkeypatch
):
    t = ts("2026-06-10", "10:00")
    end = t + 604800
    monkeypatch.setattr("app.api.review.time.time", lambda: end + 600)
    with connect(write=True) as db:
        key = saved_case(db, t)
        saved_case(db, t - 3, executable_quantity="0")
        saved_case(db, t + 90000)
        saved_case(db, t - 2 * 86400)
        for at, stamp, ask, bid in [
            (t + 60, "2026-06-10 10:01:00", "605", "604"),
            (end, "2026-06-17 10:00:00", "621", "620"),
            (end + 1, "2026-06-17 09:59:59", "901", "900"),
        ]:
            db.execute(
                """INSERT INTO channel_quotes(asset,channel,created,at,ask,bid,source)
            VALUES('gold','银行',?,?,?,?,'test')""",
                (at, stamp, ask, bid),
            )
        buy = trade(db, "buy", "2026-06-10 11:00", "1", "610", "2", channel="银行")
        db.execute("UPDATE ledger_entries SET created=? WHERE id=?", (t + 3600, buy))
        db.execute(
            "INSERT INTO decision_outcomes(decision_id,created,trade_id,sequence) VALUES(?,?,?,1)",
            (key, t + 3600, buy),
        )
    path = API + "/decisions/performance"
    res = c.post(path, json={"days": 90, "horizon": 7})
    assert res.status_code == 200
    d = res.json()
    assert d["total"] == 4 and d["pending"] == 1 and d["missing"] == 2
    assert d["vs_hold"] == dict(count=1, better=1, equal=0, worse=0, median="29.00")
    assert d["vs_plan"]["count"] == 0 and d["vs_plan"]["median"] is None
    assert d["actual"]["median"] == "8.00" and d["actual"]["count"] == 1
    assert next(r for r in d["rows"] if r["id"] == key)["actual"] == "8.00"
    with connect(write=True) as db:
        db.execute(
            "UPDATE ledger_entries SET changed=?,state='void' WHERE id=?",
            (end + 5, buy),
        )
    assert c.post(path, json={}).json()["actual"]["count"] == 0
    assert c.post(path, json={"days": 9999}).status_code == 422


def test_performance_counts_ties_and_separate_plan_denominator(c, monkeypatch):
    t = ts("2026-06-10", "10:00")
    end = t + 604800
    monkeypatch.setattr("app.api.review.time.time", lambda: end + 600)
    with connect(write=True) as db:
        saved_case(db, t, batch=1, executable_quantity="0")
        saved_case(db, t + 1)
        db.execute(
            """INSERT INTO quotes(symbol,ts,received,price,source,quality)
                      VALUES('Au99.99',?,?,600,'test','ok')""",
            (t + 30, t + 30),
        )
        for at, stamp, ask, bid in [
            (t + 60, "2026-06-10 10:01:00", "605", "604"),
            (end, "2026-06-17 10:00:00", "601", "600"),
        ]:
            db.execute(
                """INSERT INTO channel_quotes(asset,channel,created,at,ask,bid,source)
               VALUES('gold','银行',?,?,?,?,'test')""",
                (at, stamp, ask, bid),
            )
    r = c.post(API + "/decisions/performance", json={})
    assert r.status_code == 200
    d = r.json()
    assert d["vs_hold"] == dict(count=2, better=0, equal=1, worse=1, median="-5.50")
    assert d["vs_plan"] == dict(count=1, better=1, equal=0, worse=0, median="11.00")


def test_performance_excludes_blocked_orders_and_uses_latest_observed_time(
    c, monkeypatch
):
    t = ts("2026-06-10", "10:00")
    end = t + 604800
    monkeypatch.setattr("app.api.review.time.time", lambda: end + 600)
    with connect(write=True) as db:
        saved_case(db, t, executable_quantity=None, blockers=["缺可售证明"])
        key = saved_case(db, t + 1)
        for at, stamp, ask, bid in [
            (t + 60, "2026-06-10 10:01:00", "605", "604"),
            (end - 1, "2026-06-17 09:59:59", "621", "620"),
            (end, "2026-06-17 09:59:43", "701", "700"),
        ]:
            db.execute(
                """INSERT INTO channel_quotes(asset,channel,created,at,ask,bid,source)
               VALUES('gold','银行',?,?,?,?,'test')""",
                (at, stamp, ask, bid),
            )
    d = c.post(API + "/decisions/performance", json={}).json()
    assert d["missing"] == 1 and d["vs_hold"]["count"] == 1
    assert d["vs_hold"]["median"] == "29.00"
    assert (
        c.post(API + "/decisions/simulate", json={"decision_id": key}).json()[
            "end_price"
        ]
        == "620"
    )


def test_sell_observed_performance_excludes_late_associations(c, monkeypatch):
    import json

    t = ts("2026-06-10", "10:00")
    end = t + 604800
    monkeypatch.setattr("app.api.review.time.time", lambda: end + 600)
    with connect(write=True) as db:
        key = db.execute(
            """INSERT INTO decision_snapshots(trigger_key,digest,visible_at,ledger_version,
        asset,side,inputs,result,automatic) VALUES('sell','sell',?,0,'gold','sell',?,'{}',0)""",
            (t, json.dumps(dict(channel="银行"))),
        ).lastrowid
        db.execute(
            """INSERT INTO channel_quotes(asset,channel,created,at,bid,source)
            VALUES('gold','银行',?,'2026-06-17 10:00:00','600','test')""",
            (end,),
        )
        for i, (amount, linked) in enumerate(
            [("610", t + 20), ("620", t + 30), ("680", end + 1)], 1
        ):
            sid = trade(
                db, "sell", "2026-06-10 10:00:10", "1", amount, "1", channel="银行"
            )
            db.execute("UPDATE ledger_entries SET created=? WHERE id=?", (t + 10, sid))
            db.execute(
                "INSERT INTO decision_outcomes(decision_id,trade_id,created,sequence) VALUES(?,?,?,?)",
                (key, sid, linked, i),
            )
    d = c.post(API + "/decisions/performance", json={}).json()
    assert d["actual"] == dict(count=1, better=1, equal=0, worse=0, median="28.00")


def test_performance_counts_relinked_correction_once_before_horizon(c, monkeypatch):
    t = ts("2026-06-10", "10:00")
    end = t + 604800
    clock = [t + 3600]
    monkeypatch.setattr("app.api.review.time.time", lambda: clock[0])
    with connect(write=True) as db:
        key = saved_case(db, t)
        buy = trade(db, "buy", "2026-06-10 10:05", "1", "604", "1", channel="银行")
        store.finish(db)
        db.execute(
            "INSERT INTO decision_outcomes(decision_id,trade_id,created,sequence) VALUES(?,?,?,1)",
            (key, buy, t + 3600),
        )
        clock[0] += 60
        store.amend(
            db,
            buy,
            normalize(
                dict(
                    kind="gold",
                    side="buy",
                    at="2026-06-10 10:05",
                    quantity="1",
                    amount="606",
                    fee="1",
                    channel="银行",
                )
            ),
        )
        db.execute(
            "INSERT INTO decision_outcomes(decision_id,trade_id,created,sequence) VALUES(?,?,?,1)",
            (key, store.active(db)[0]["id"], clock[0]),
        )
        db.execute(
            """INSERT INTO channel_quotes(asset,channel,created,at,bid,source)
            VALUES('gold','银行',?,'2026-06-17 10:00:00','600','test')""",
            (end,),
        )
    clock[0] = end + 100
    d = c.post(API + "/decisions/performance", json={}).json()
    assert d["actual"] == dict(count=1, better=0, equal=0, worse=1, median="-7.00")
