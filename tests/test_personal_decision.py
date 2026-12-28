"""Offline personal decision API, using only the disposable test ledger."""

import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.access import TOKEN
from app.api import decisions, today
from app.collectors.markets import DOM, Tick
from app.database import engine
from app.local_store import connect
from app.main import app
from app.market import ingest
from config import settings

BASE = "/api/v2/decisions"


@pytest.fixture()
def c(monkeypatch):
    clock = SimpleNamespace(time=lambda: NOW + 5)
    monkeypatch.setattr(decisions, "time", clock, raising=False)
    monkeypatch.setattr(today, "time", clock)
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    with TestClient(
        app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + TOKEN}
    ) as client:
        yield client
    engine.dispose()


def test_empty_state_has_no_defaults_or_writes(c):
    assert c.get(BASE + "/goals").json() == {"goals": [], "version": 0}
    assert c.post(BASE + "/discover").json() == {"items": []}
    assert c.get(BASE + "/history").json() == {"items": []}


NOW = int(datetime.fromisoformat("2026-06-18T10:00:00+08:00").timestamp())
AT = "2026-06-18 10:00:00"
ETF = "etf:518880:"
FUND = "fund:000216:A"
BUY = dict(
    side="buy",
    asset="gold",
    batch_id=1,
    channel="银行",
    quantity="2",
    step="1",
    fee="5",
)
SELL = dict(
    side="sell",
    asset="gold",
    goal_id=1,
    channel="银行",
    quantity="2",
    step="1",
    fee="5",
    sellable="3",
)


def post(c, path="/preview", expected=200, **data):
    if path.startswith("/api/v2"):
        data["version"] = c.get("/api/v2/budgets").json()["version"]
        if "/budgets" in path:
            data["request_id"] = str(uuid4())
    else:
        path = BASE + path
    r = c.post(path, json=data)
    assert r.status_code == expected, r.text[:240]
    return r.json()


def setup(c, asset="gold", target="695", total="1500"):
    post(c, "/api/v2/budgets/periods", amount=total, at="2026-01-01")
    post(
        c,
        "/api/v2/plans",
        name="分批",
        reference=target,
        asset=asset,
        batches=[dict(budget="4000", target=target)],
    )
    post(c, "/api/v2/budgets/limits", amount="4000", plan_id=1)


def market(price=694, offset=0):
    ingest([Tick(DOM, price, NOW + offset, "隔离回放")], now=NOW + offset)


def quote(c, asset="gold", ask="697", bid="690", at=AT, channel="银行"):
    post(
        c,
        "/api/v2/today/quotes",
        asset=asset,
        channel=channel,
        at=at,
        source="手填",
        ask=ask,
        bid=bid,
    )


def trade(c, **data):
    payload = dict(
        kind="gold", side="opening", at="2025-11-01", quantity="4", channel="银行"
    )
    return post(c, "/api/v2/transactions", entry={**payload, **data})["id"]


def goal(c, kind="price", value="680", asset="gold", channel="银行"):
    return post(
        c, BASE + "/goals", asset=asset, channel=channel, kind=kind, value=value
    )["id"]


def history(c):
    return c.get(BASE + "/history").json()["items"]


def test_price_capped_hypothetical_and_next_lot(c):
    setup(c)
    market()
    r = post(c, **BUY, price="697", limit="695")
    assert r["hypothetical_max"] == "2"
    assert r["executable_quantity"] is r["max_quantity"] is None
    assert "渠道未到价" in r["blockers"] and "仅为假设报价" in r["blockers"]
    assert r["scenario"]["cash"] == "-1399.00"
    assert r["scenario"]["remaining"] == dict(
        total="101.00", plan="2601.00", batch="2601.00"
    )
    assert r["scenario"]["average_after"] == "699.5"
    assert any(
        a["quantity"] == "3" and a["over_budget"] and a["cash"] == "-2096.00"
        for a in r["alternatives"]
    )
    assert not history(c)
    assert not c.get("/api/v2/transactions").json()["items"]


def test_live_inputs_pending_capacity_and_nonmonotone_fee_bands(c):
    setup(c)
    market()
    quote(c)
    assert post(c, **BUY)["executable_quantity"] == "2"
    assert post(c, **BUY, limit="695")["max_quantity"] is None
    assert post(c, **BUY, price="697")["max_quantity"] is None
    q = dict(BUY, quantity="2.1")
    assert "交易单位" in str(post(c, **q)["blockers"])
    r = post(
        c,
        **BUY,
        rate="1",
        minimum_fee="20",
        tiers=[dict(from_amount="1000", fee="100")],
    )
    assert r["scenario"]["fee"] == "120.00"
    assert r["executable_quantity"] is None and r["hypothetical_max"] == "1"
    r = post(c, **dict(BUY, fee="900"), tiers=[dict(from_amount="1300", fee="1")])
    assert r["executable_quantity"] == r["max_quantity"] == "2"
    post(
        c,
        "/api/v2/funds/orders",
        asset=FUND,
        amount="200",
        at="2026-05-01",
        channel="银行",
    )
    r = post(c, **BUY)
    assert r["balances"]["available"] == "1300.00"
    assert r["hypothetical_max"] == "1" and r["executable_quantity"] is None


def test_missing_data_pause_not_target_and_expiry(c, monkeypatch):
    setup(c)
    r = post(c, **BUY)
    assert r["scenario"] is None and r["max_quantity"] is None
    assert "渠道" in str(r["blockers"]) and "参考" in str(r["blockers"])
    market(700)
    quote(c)
    assert "参考价未到价" in post(c, **BUY)["blockers"]
    market(693, 2)
    assert post(c, **dict(BUY, fee=None))["scenario"] is None
    assert post(c, **dict(BUY, channel="其他"))["executable_quantity"] is None
    post(c, "/api/v2/plans/1/pause", enabled=True)
    assert "计划已暂停" in post(c, **BUY)["blockers"]
    post(c, "/api/v2/plans/1/pause", enabled=False)
    monkeypatch.setattr(decisions, "time", SimpleNamespace(time=lambda: NOW + 310))
    r = post(c, **BUY)
    assert "过期" in str(r["blockers"]) and r["reference"]["state"] == "stale"
    assert r["scenario"]["cash"] == "-1399.00" and r["executable_quantity"] is None


def test_sell_does_not_need_budget_or_cost_and_never_sells_unknown_units(c):
    goal(c)
    market()
    quote(c)
    assert "无持仓" in str(post(c, **SELL)["blockers"])
    trade(c)
    r = post(c, **SELL)
    assert r["executable_quantity"] == "2" and r["max_quantity"] == "3"
    assert r["scenario"]["profit"] is None and r["scenario"]["cash"] == "1375.00"
    assert r["balances"]["total"] is None
    assert post(c, **dict(SELL, sellable=None))["scenario"] is None
    r = post(c, **dict(SELL, quantity="4"))
    assert "可卖" in str(r["blockers"]) and r["executable_quantity"] is None
    post(c, BASE + "/goals/1/disable")
    assert post(c, **SELL)["executable_quantity"] is None


def test_conflicting_goals_and_drawdown(c):
    setup(c)
    market()
    trade(c, amount="2400")
    goal(c, "drawdown", "10")
    quote(c, bid="750")
    assert all(item["side"] != "sell" for item in post(c, "/discover")["items"])
    quote(c, bid="750", at=AT[:-1] + "5")
    assert post(c, **SELL)["executable_quantity"] is None
    quote(c, bid="675", at=AT[:-1] + "5")
    r = post(c, **SELL)
    assert r["scenario"]["profit"] == "145.00"
    assert "冲突" in str(r["blockers"]) and "冲突" in str(post(c, **BUY)["blockers"])
    post(c, "/api/v2/plans/1/pause", enabled=True)
    assert post(c, **SELL)["executable_quantity"] == "2"
    assert post(c, **dict(SELL, limit="690"))["executable_quantity"] is None
    goal(c, "cap", "3")
    assert post(c, **dict(SELL, goal_id=2))["executable_quantity"] == "2"


def test_etf_uses_own_market_and_pending_fund_not_an_opening_position(c):
    from app.collectors.funds import Sample
    from app.funds import record

    trade(c, kind="etf", code="518880", quantity="300", amount="900")
    post(
        c,
        "/api/v2/funds/orders",
        asset=FUND,
        amount="200",
        at="2026-05-01",
        channel="银行",
    )
    market()
    quote(c, ETF, ask="4", bid="3.9")
    goal(c, asset=ETF, value="3")
    q = dict(SELL, asset=ETF, quantity="100", step="100", sellable="200")
    assert post(c, **q)["executable_quantity"] is None
    record(Sample(ETF, "3.800", AT[:10], NOW), NOW)
    r = post(c, **q)
    assert r["quantity"] == "300" and r["executable_quantity"] == "100"
    assert r["unit"] == "份" and r["scenario"]["profit"] == "85.00"
    assert r["reference"]["symbol"] == ETF
    assert post(c, **dict(q, asset=FUND, goal_id=None))["quantity"] == "0"
    assert post(c, **dict(SELL, goal_id=None))["quantity"] == "0"


def test_jewelry_and_physical_lots_require_whole_units(c):
    trade(
        c,
        kind="jewelry",
        item="戒指",
        quantity="1",
        weight="2",
        purity="99",
        amount="1450",
    )
    trade(c, form="bar", pieces="2", purity="99.99", quantity="10", amount="5000")
    market()
    jewelry = "jewelry:戒指"
    goal(c, asset=jewelry, value="1000")
    quote(c, jewelry, bid="1200", ask="")
    q = dict(SELL, asset=jewelry, quantity="1", sellable="1")
    assert post(c, **q)["scenario"]["profit"] == "-255.00"
    assert post(c, **dict(q, step="0.5", quantity="0.5"))["executable_quantity"] is None
    goal(c)
    quote(c)
    assert post(c, **dict(SELL, goal_id=2))["executable_quantity"] is None
    assert (
        post(c, **dict(SELL, goal_id=2, step="5", quantity="5", sellable="10"))[
            "max_quantity"
        ]
        == "10"
    )


def test_deduplicated_discovery_versioned_saves_and_read_only_recheck(c):
    setup(c)
    market()
    quote(c)
    (initial,) = post(c, "/discover")["items"]
    market(692, 1)
    (again,) = post(c, "/discover")["items"]
    assert again["id"] == initial["id"]
    assert len(history(c)) == 1
    r = post(c, **BUY)
    assert r == post(c, **BUY)
    saved = post(c, "/save", **BUY, digest=r["digest"])
    assert saved == post(c, "/save", **BUY)
    assert len(history(c)) == 2
    post(c, "/api/v2/budgets/limits", amount="1150", plan_id=1)
    post(c, "/save", 409, **BUY, digest=r["digest"])
    new = post(c, "/save", **BUY)
    assert new["id"] != saved["id"]
    post(c, "/api/v2/plans/batches/1/manual", enabled=True)
    d = c.get(BASE + f"/{saved['id']}").json()
    assert d["original"] == saved and d["expired"] and d["changes"]
    assert d["current"]["executable_quantity"] is None
    assert not post(c, "/discover")["items"] and len(history(c)) == 3
    with connect(write=True) as db, pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM decision_snapshots")


def test_outcomes_support_partial_fills_and_require_current_version(c, monkeypatch):
    setup(c)
    market()
    quote(c)
    key = post(c, "/save", **BUY)["id"]
    other = post(c, "/save", **dict(BUY, quantity="1"))["id"]
    path = f"/{key}/outcomes"
    post(c, path, reason="等待")
    old = trade(c, side="buy", amount="600", at="2026-02-01")
    post(c, path, 409, trade_id=old)
    monkeypatch.setattr(decisions, "time", SimpleNamespace(time=lambda: NOW + 9))
    first = trade(c, side="buy", amount="693", at=AT[:-1] + "6", quantity="1")
    second = trade(c, side="buy", amount="694", at=AT[:-1] + "7", quantity="1")
    post(c, path, trade_id=first)
    post(c, f"/{other}/outcomes", 409, trade_id=first)
    post(c, path, trade_id=second)
    version = c.get("/api/v2/budgets").json()["version"]
    assert c.delete(
        f"/api/v2/transactions/{first}", params={"version": version}
    ).is_success
    d = c.get(BASE + f"/{key}").json()
    assert len(d["outcomes"]) == 3
    assert not d["outcomes"][1]["valid"] and d["outcomes"][2]["valid"]
    with connect(write=True) as db, pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE decision_outcomes SET reason='更改' WHERE trade_id IS NULL")


def test_collect_once_after_threshold_recross_and_ignore_same_reason_after_defer(c):
    trade(c)
    goal(c)
    market()
    quote(c)
    (initial,) = post(c, "/discover")["items"]
    post(c, f"/{initial['id']}/outcomes", reason="等一天")
    quote(c, bid="691", at=AT[:-1] + "1")
    assert not post(c, "/discover")["items"]
    quote(c, bid="660", at=AT[:-1] + "2")
    assert not post(c, "/discover")["items"]
    quote(c, bid="700", at=AT[:-1] + "3")
    (current,) = post(c, "/discover")["items"]
    assert current["id"] != initial["id"] and len(history(c)) == 2


def test_cap_never_rounds_into_an_unaffordable_fee_band(c):
    setup(c)
    market()
    quote(c)
    goal(c, "cap", "1")
    r = post(
        c,
        **dict(BUY, quantity="1", fee="900"),
        tiers=[dict(from_amount="1300", fee="1")],
    )
    assert r["hypothetical_max"] == "0" and r["executable_quantity"] is None


def test_stale_actual_quote_and_no_fee_do_not_imply_sell_limit(c):
    trade(c)
    goal(c)
    market()
    quote(c)
    q = dict(SELL, fee="0", tiers=[dict(from_amount="2000", fee="2100")])
    r = post(c, **q)
    assert r["max_quantity"] == "2"
    assert post(c, **dict(SELL, fee=None))["max_quantity"] is None
    quote(c, ask="600", bid="", at=AT[:-1] + "2")
    r = post(c, **q)
    assert r["scenario"] is None and r["executable_quantity"] is None


def test_reject_unrelated_event_and_unconfirmed_legacy_trigger(c):
    setup(c)
    market()
    quote(c)
    with connect(write=True) as db:
        db.execute("UPDATE alert_events SET condition=NULL")
    r = post(c, **BUY, event_id=1)
    assert r["executable_quantity"] is None and "无法核验" in str(r["blockers"])
    post(c, **dict(BUY, asset=ETF, batch_id=None), event_id=1, expected=409)
    post(c, **BUY, event_id=99, expected=404)


def test_unknown_asset_legacy_positions_and_missing_context(c):
    post(c, asset="gold:unknown", side="buy", expected=422)
    post(c, side="buy", asset="gold", quantity="1e12", expected=422)
    post(c, side="buy", asset="gold", step="0", expected=422)
    post(c, side="buy", asset="gold", change_pct="100", expected=422)
    post(c, side="buy", asset="gold", rate="-1", expected=422)
    post(
        c,
        side="buy",
        asset="gold",
        tiers=[dict(from_amount="2", fee="5"), dict(from_amount="1", fee="2")],
        expected=422,
    )
    post(c, side="buy", asset="gold", batch_id=2**63, expected=422)
    assert c.get(BASE + "/0").status_code == 422
    assert c.get(BASE + "/100").status_code == 404
    manual = post(c, **dict(BUY, batch_id=None, price="700"))
    assert manual["scenario"]["cash"] == "-1405.00"
    assert manual["executable_quantity"] is None and manual["balances"]["total"] is None


def test_fee_band_maximum_against_cent_rounded_exhaustive_search():
    from decimal import Decimal as D

    from app.analyzers.personal_decision import Fees
    from app.ledger.core import money

    fees = Fees(
        dict(
            fee="2",
            rate="2.9",
            minimum_fee="0.35",
            tiers=[
                dict(from_amount="3.20", fee="4"),
                dict(from_amount="6.25", fee="0"),
            ],
        )
    )
    for price, step in [
        (D("1.19"), D("1")),
        (D("3.175"), D(".10")),
        (D("61.25"), D(".01")),
    ]:
        candidates = []
        for n in range(1, 52):
            gross = D(money(n * price * step))
            candidates.append((n * step, gross + fees.cost(gross)))
        for cents in range(200, 1401, 3):
            amount = D(cents) / 100
            expected = max(
                [q for q, cost in candidates if cost <= amount], default=D(0)
            )
            assert fees.maximum(price, step, amount) == expected


def test_channel_price_and_signal_must_have_been_known_at_preview(c):
    import json

    setup(c)
    market()
    quote(c)
    with connect(write=True) as db:
        db.execute("UPDATE channel_quotes SET created=?", (NOW + 20,))
        db.execute(
            """INSERT INTO domestic_analysis_signals(timestamp, signal_type,
            price_cny_per_gram, indicators) VALUES(?,'buy',694,?)""",
            (
                datetime.fromtimestamp(NOW + 1).isoformat(" ", timespec="microseconds"),
                json.dumps(
                    dict(
                        entry_ready=True,
                        probability_source="test",
                        regime="test",
                        probability_span="7天",
                        probability_version="r3",
                    )
                ),
            ),
        )
    r = post(c, **BUY)
    assert not r["channel_quote"] and not r["executable_quantity"]
    assert r["signal"]["probability_source"] == "test"
    assert r["signal"]["probability_span"] == "7天"
    assert r["signal"]["probability_version"] == "r3"
    assert post(c, **dict(SELL, goal_id=None))["signal"] is None
    market(693, 4)
    assert post(c, **BUY)["signal"] is None


def test_discovery_observes_real_reentries_and_preserves_notification_state(c):
    setup(c)
    market()
    with connect() as db:
        jobs = list(db.execute("SELECT * FROM outbox"))
    (first,) = post(c, "/discover")["items"]
    assert first["event"]["condition"]["batches"][0]["target"] == "695"
    with connect() as db:
        assert jobs == list(db.execute("SELECT * FROM outbox"))
    market(698, 1)
    assert not post(c, "/discover")["items"]
    d = c.get(BASE + f"/{first['id']}").json()
    assert (
        d["expired"]
        and d["original"] == first
        and "参考价未到价" in d["current"]["blockers"]
    )
    market(693, 2)
    (second,) = post(c, "/discover")["items"]
    assert first["id"] != second["id"] and first["event"]["id"] != second["event"]["id"]


def test_partial_fill_correction_requires_explicit_relink(c, monkeypatch):
    setup(c)
    market()
    quote(c)
    key = post(c, "/save", **BUY)["id"]
    path = f"/{key}/outcomes"
    monkeypatch.setattr(decisions, "time", SimpleNamespace(time=lambda: NOW + 9))
    fill = dict(side="buy", amount="693", at=AT[:-1] + "7", quantity="1")
    trade_id = trade(c, **fill)
    post(c, path, trade_id=trade_id)
    corrected = dict(fill, kind="gold", amount="699", channel="银行")
    version = c.get("/api/v2/budgets").json()["version"]
    r = c.put(
        "/api/v2/transactions/" + str(trade_id),
        json=dict(version=version, entry=corrected),
    )
    assert r.status_code == 200
    (replacement,) = c.get("/api/v2/transactions").json()["items"]
    post(c, path, 409, trade_id=trade_id)
    post(c, path, trade_id=replacement["id"])
    old, new = c.get(BASE + f"/{key}").json()["outcomes"]
    assert not old["valid"] and old["state"] == "corrected" and new["valid"]
    assert old["sequence"] == new["sequence"]


def test_does_not_treat_an_implicit_entire_holding_as_a_sell_choice(c):
    trade(c)
    goal(c)
    market()
    quote(c)
    result = post(c, **dict(SELL, quantity=None))
    assert result["max_quantity"] == "3"
    assert result["executable_quantity"] is None and result["scenario"] is None


def test_fund_nav_revision_and_waiting_for_shares(c):
    from app.collectors.funds import Sample
    from app.funds import record

    setup(c, asset=FUND, target="4")
    market()
    quote(c, FUND, ask="3", bid="2.9")
    post(
        c,
        "/api/v2/funds/orders",
        asset=FUND,
        amount="200",
        at="2026-05-01",
        channel="银行",
        batch_id=1,
    )
    record(Sample(FUND, "3.5000", AT[:10]), NOW)
    result = post(c, "/save", **dict(BUY, asset=FUND))
    assert result["pending_count"] == 1 and result["quantity"] == "0"
    assert (
        result["balances"]["plan"] == "3800.00" and result["reference"]["revision"] == 1
    )
    record(Sample(FUND, "4.5000", AT[:10]), NOW + 2)
    d = c.get(BASE + f"/{result['id']}").json()
    assert d["expired"] and d["current"]["executable_quantity"] is None
    assert (
        d["original"]["reference"]["revision"] == 1
        and d["current"]["reference"]["revision"] == 2
    )


def test_hypothetical_limit_never_overrides_the_actual_channel_check(c):
    setup(c)
    market()
    quote(c)
    r = post(c, **BUY, price="690", limit="695")
    assert "渠道未到价" in r["blockers"] and r["executable_quantity"] is None
    assert r["scenario"]["price"] == "690"


def test_third_party_origin_and_unauthenticated_decision_are_rejected(c):
    response = c.post(
        BASE + "/save", json=BUY, headers={"origin": "https://example.invalid"}
    )
    assert response.status_code in (401, 403)
    response = c.post(
        BASE + "/save", json=BUY, headers={"authorization": "Bearer wrong"}
    )
    assert response.status_code in (401, 403)
    assert not history(c)


def test_prior_period_delta_blocks_new_purchases(c):
    setup(c)
    market()
    quote(c)
    post(c, "/api/v2/budgets/periods", amount="1400", at="2026-06-01")
    trade(c, side="buy", quantity="1", amount="500", at="2026-05-03")
    r = post(c, **BUY)
    assert r["executable_quantity"] is None and "上期差额待核对" in r["blockers"]
    assert r["balances"]["available"] == "0.00"


@pytest.mark.parametrize("asset", [ETF, FUND])
def test_fund_positions_cannot_be_borrowed_from_another_channel(c, asset):
    from app.collectors.funds import Sample
    from app.funds import record

    kind, code, share = asset.split(":")
    trade(
        c, kind=kind, code=code, share=share, quantity="300", amount="900", channel="甲"
    )
    record(Sample(asset, "3.800", AT[:10], NOW if asset == ETF else None), NOW)
    quote(c, asset, ask="4", bid="3.9", channel="乙")
    goal(c, asset=asset, value="3", channel="乙")
    q = dict(
        SELL, asset=asset, channel="乙", step="100", quantity="100", sellable="200"
    )
    r = post(c, **q)
    assert r["executable_quantity"] is r["max_quantity"] is None
    assert "渠道" in str(r["blockers"]) and r["scenario"]["cash"] == "385.00"
    trade(
        c,
        kind=kind,
        code=code,
        share=share,
        quantity="200",
        amount="750",
        side="buy",
        at="2026-04-02",
        channel="乙",
    )
    assert post(c, **q)["executable_quantity"] == "100"


def test_unassigned_gold_never_disables_channel_ceiling(c):
    trade(c, quantity="10", channel="甲")
    trade(c, side="buy", at="2026-01-02", quantity="1", amount="600", channel="")
    market()
    for i, channel in enumerate(("甲", "乙"), 1):
        quote(c, channel=channel)
        goal(c, channel=channel)
        r = post(c, **dict(SELL, channel=channel, sellable="10", goal_id=i))
        assert r["executable_quantity"] == ("2" if channel == "甲" else None)
    r = post(c, **dict(SELL, channel="乙", goal_id=2, sellable="1", quantity="1"))
    assert r["executable_quantity"] is r["max_quantity"] is None
    assert r["scenario"]["cash"] == "685.00"


def test_voided_only_outcome_reopens_same_notification(c, monkeypatch):
    setup(c)
    market()
    quote(c)
    (first,) = post(c, "/discover")["items"]
    monkeypatch.setattr(decisions, "time", SimpleNamespace(time=lambda: NOW + 9))
    trade_id = trade(c, side="buy", at=AT[:-1] + "6", quantity="1", amount="700")
    post(c, f"/{first['id']}/outcomes", trade_id=trade_id)
    version = c.get("/api/v2/budgets").json()["version"]
    assert c.delete(
        f"/api/v2/transactions/{trade_id}", params={"version": version}
    ).is_success
    (result,) = post(c, "/discover")["items"]
    assert result["id"] == first["id"] and len(history(c)) == 1


def test_manual_first_discovery_honors_deferral_across_ticks(c):
    setup(c)
    market()
    quote(c)
    saved = post(c, "/save", side="buy", asset="gold", batch_id=1, event_id=1)
    (first,) = post(c, "/discover")["items"]
    assert first["id"] == saved["id"]
    post(c, f"/{first['id']}/outcomes", reason="暂缓")
    assert not post(c, "/discover")["items"]
    market(693, 1)
    assert not post(c, "/discover")["items"] and len(history(c)) == 1
    assert not history(c)[0]["automatic"]


@pytest.mark.parametrize("remaining", ["bank", "coin"])
def test_fully_closed_physical_spec_no_longer_constrains_sale(c, remaining):
    bar = dict(form="bar", pieces="2", purity="99.99", quantity="10")
    trade(c, amount="6000", **bar)
    trade(c, side="sell", at="2026-01-01", amount="6100", **bar)
    extra = dict(pieces="1", purity="99.9") if remaining == "coin" else {}
    trade(
        c,
        side="buy",
        at="2026-01-05",
        quantity="3",
        amount="1800",
        form=remaining,
        **extra,
    )
    market()
    goal(c)
    quote(c)
    valid = "3" if remaining == "coin" else "1"
    assert (
        post(c, **dict(SELL, step=valid, quantity=valid))["executable_quantity"]
        == valid
    )
    if remaining == "coin":
        assert post(c, **SELL)["executable_quantity"] is None


def test_plan_event_requires_purchase_and_specific_triggered_batch(c):
    post(
        c,
        "/api/v2/plans",
        name="两批",
        reference="700",
        batches=[
            dict(target="695", budget="4000"),
            dict(target="696", budget="4000"),
            dict(target="690", budget="4000"),
        ],
    )
    market()
    quote(c)
    trade(c)
    goal(c)
    post(c, "/save", 409, **SELL, event_id=1)
    post(c, "/save", 409, **dict(BUY, batch_id=None), event_id=1)
    post(c, "/save", 409, **dict(BUY, batch_id=3), event_id=1)
    assert not history(c)
    for batch in (1, 2):
        r = post(c, "/save", **dict(BUY, batch_id=batch), event_id=1)
        assert r["inputs"]["batch_id"] == batch and r["event"]["id"] == 1


@pytest.mark.parametrize("manual_first", [False, True])
def test_later_manual_snapshot_never_revives_deferred_same_reason(c, manual_first):
    setup(c)
    market(694)
    quote(c)
    inputs = dict(side="buy", asset="gold", batch_id=1, event_id=1)
    if manual_first:
        post(c, "/save", **inputs)
    (first,) = post(c, "/discover")["items"]
    post(c, f"/{first['id']}/outcomes", reason="暂缓")
    market(693, 1)
    latest = post(c, "/save", **inputs)
    assert latest["id"] != first["id"]
    assert not post(c, "/discover")["items"]
    assert len(history(c)) == 2
    market(699, 2)
    market(693, 3)
    (again,) = post(c, "/discover")["items"]
    assert again["event"]["id"] != first["event"]["id"]


def test_new_reason_reuses_manual_snapshot_and_honors_its_deferral(c):
    setup(c)
    market(694)
    (missing,) = post(c, "/discover")["items"]
    assert missing["channel_quote"] is None
    quote(c)
    saved = post(c, "/save", **missing["inputs"])
    assert saved["id"] != missing["id"]
    (shown,) = post(c, "/discover")["items"]
    assert shown["id"] == saved["id"]
    post(c, f"/{shown['id']}/outcomes", reason="暂缓")
    assert not post(c, "/discover")["items"]
    market(693, 1)
    assert not post(c, "/discover")["items"] and len(history(c)) == 2
    market(698, 2)
    market(694, 3)
    (next_hit,) = post(c, "/discover")["items"]
    assert next_hit["event"]["id"] != shown["event"]["id"]


@pytest.mark.parametrize("tick_before_discovery", [False, True])
def test_first_discovery_checks_existing_manual_deferral(c, tick_before_discovery):
    setup(c)
    market(694)
    quote(c)
    saved = post(c, "/save", side="buy", asset="gold", batch_id=1, event_id=1)
    post(c, f"/{saved['id']}/outcomes", reason="先观察")
    if not tick_before_discovery:
        assert not post(c, "/discover")["items"]
    market(693, 1)
    assert not post(c, "/discover")["items"] and len(history(c)) == 1
    with connect() as db:
        assert (
            db.execute("SELECT snapshot_id FROM decision_displays").fetchone()[0]
            == saved["id"]
        )


def test_first_discovery_reuses_active_manual_fill_until_voided(c, monkeypatch):
    setup(c)
    trade(c)
    market(694)
    quote(c)
    saved = post(c, "/save", side="buy", asset="gold", batch_id=1, event_id=1)
    monkeypatch.setattr(decisions, "time", SimpleNamespace(time=lambda: NOW + 9))
    trade_id = trade(c, side="buy", at=AT[:-1] + "6", quantity="1", amount="693")
    post(c, f"/{saved['id']}/outcomes", trade_id=trade_id)
    market(693, 7)
    assert not post(c, "/discover")["items"] and len(history(c)) == 1
    version = c.get("/api/v2/budgets").json()["version"]
    assert c.delete(
        f"/api/v2/transactions/{trade_id}", params={"version": version}
    ).is_success
    (reopened,) = post(c, "/discover")["items"]
    assert reopened["id"] == saved["id"]


@pytest.mark.parametrize("difference", ["outcome", "inputs", "reason"])
def test_first_discovery_ignores_unresolved_or_different_manual_snapshot(c, difference):
    setup(c)
    market(694)
    quote(c)
    inputs = dict(side="buy", asset="gold", batch_id=1, event_id=1)
    if difference == "inputs":
        inputs["change_pct"] = "10"
    saved = post(c, "/save", **inputs)
    if difference != "outcome":
        post(c, f"/{saved['id']}/outcomes", reason="先观察")
    if difference == "reason":
        trade(c)  # 首次买入变为加仓
    market(693, 1)
    (current,) = post(c, "/discover")["items"]
    assert current["id"] != saved["id"] and len(history(c)) == 2


def test_account_profit_uses_only_selected_bank(c):
    trade(c, amount="2400")
    trade(c, amount="2800", channel="乙")
    market()
    quote(c)
    goal(c)
    result = post(c, **SELL)
    assert result["quantity"] == "4"
    assert result["average"] == "600"
    assert result["scenario"]["profit"] == "175.00"
    assert result["scenario"]["quantity_after"] == "2"


def test_backfilled_signal_not_yet_known(c):
    setup(c)
    market()
    quote(c)
    with connect(write=True) as db:
        db.execute(
            """INSERT INTO domestic_analysis_signals(timestamp,created_at,signal_type,
            price_cny_per_gram,indicators) VALUES(?,?,'buy',694,?)""",
            (
                datetime.fromtimestamp(NOW).isoformat(" "),
                datetime.fromtimestamp(NOW + 300).isoformat(" "),
                '{"entry_ready":true}',
            ),
        )
    assert post(c, **BUY)["signal"] is None


@pytest.mark.parametrize("net", [False, True])
def test_decision_matches_recorded_cost_and_all_three_balances(c, net):
    setup(c, total="1000")
    market(640)
    quote(c, ask="640.01", bid="639")
    preview = post(c, **dict(BUY, quantity="0.5", step="0.1", fee="2"))
    scenario = preview["scenario"]
    assert (scenario["gross"], scenario["cash"]) == ("320.01", "-322.01")
    pricing = dict(amount="322.01", basis="net") if net else dict(unit_price="640.01")
    post(
        c,
        "/api/v2/transactions",
        batch_id=1,
        entry=dict(
            kind="gold",
            form="bank",
            side="buy",
            at=AT,
            channel="银行",
            quantity="0.5",
            fee="2",
            **pricing,
        ),
    )
    b = c.get("/api/v2/budgets").json()
    assert scenario["remaining"] == dict(
        total=b["balance"],
        plan=b["plans"][0]["balance"],
        batch=b["batches"][0]["balance"],
    )
    state = c.get("/api/v2/ledger").json()
    assert (
        state["accounts"][0]["cost"]
        == state["plans"][0]["batches"][0]["spent"]
        == "322.01"
    )
