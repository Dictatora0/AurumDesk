import base64
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from app.access import TOKEN
from app.database import engine
from app.main import app
from config import settings

B = "/api/v2/budgets"
F = "/api/v2/funds/orders"
P = "/api/v2/plans"
T = "/api/v2/transactions"
A = "fund:000216:A"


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
    r = c.get(B)
    assert r.status_code == 200, r.text
    return r.json()


def post(c, path, expected=200, **kw):
    payload = {"version": read(c)["version"], **kw}
    if path.startswith(B):
        payload.setdefault("request_id", str(uuid4()))
    r = c.post(path, json=payload)
    assert r.status_code == expected, r.text[:220]
    return r.json()


def setup(c, asset="gold"):
    post(c, B + "/periods", at="2026-01-01", amount="1000")
    pid = post(
        c,
        P,
        asset=asset,
        name="买入",
        reference="6",
        batches=[dict(target="5", budget="600"), dict(target="4", budget="600")],
    )["id"]
    post(c, B + "/limits", plan_id=pid, amount="700")


def trade(side="buy", amount="500", at="2026-02-01", quantity="2", **kw):
    return dict(kind="gold", side=side, at=at, quantity=quantity, amount=amount, **kw)


def test_opening_at_average_cost_does_not_spend_the_active_budget(c):
    setup(c)
    post(
        c, T, entry=trade("opening", None, "2026-01-05", form="bank", unit_price="620")
    )
    assert read(c)["balance"] == "1000.00"
    post(
        c,
        T,
        entry=trade(
            amount=None, quantity="0.5", unit_price="640.01", fee="2", form="bank"
        ),
        batch_id=1,
    )
    current = read(c)
    assert current["balance"] == "677.99"
    assert current["batches"][0]["available"] == "277.99"


def test_plan_and_global_scope(c):
    setup(c)
    post(c, T, entry=trade("opening", "200", "2025-12-01"))
    key = post(c, T, entry=trade(fee="5"), batch_id=1)["id"]
    post(c, T, entry=trade(amount="150", at="2026-02-02"))
    b = read(c)
    assert b["balance"] == "345.00"
    assert [r["available"] for r in b["batches"]] == ["95.00", "195.00"]
    r = c.delete(P + f"/batches/1/links/{key}", params={"version": b["version"]})
    assert r.status_code == 200 and read(c)["balance"] == "345.00"
    post(c, T, entry=trade(amount="400", at="2026-02-03"))
    assert read(c)["balance"] == "-55.00"
    assert all(r["available"] == "0.00" for r in read(c)["batches"])


def test_partial_correction_reverse_and_retry(c):
    setup(c)
    post(c, T, entry=trade(), batch_id=1)
    sale = trade("sell", "3005", "2026-02-03", fee="5")
    key = post(c, T, entry=sale)["id"]
    v = read(c)["version"]
    assert read(c)["balance"] == "500.00"
    payload = dict(version=v, trade_id=key, amount="1200", request_id="request-12345")
    path = B + "/replenishments"
    first = post(c, path, **payload)
    assert post(c, path, **payload) == first
    post(c, path, 409, **dict(payload, amount="1500"))
    b = read(c)
    assert b["balance"] == "1700.00" and b["sales"][0]["remaining"] == "1800.00"
    assert b["batches"][0]["available"] == "100.00"
    assert (
        c.put(
            T + f"/{key}",
            json=dict(version=b["version"], entry=dict(sale, amount="905")),
        ).status_code
        == 200
    )
    b = read(c)
    assert b["balance"] == "1400.00" and b["history"][0]["amount"] == "-300.00"
    assert (
        c.delete(
            T + "/" + str(b["sales"][0]["id"]), params={"version": b["version"]}
        ).status_code
        == 200
    )
    assert read(c)["balance"] == "500.00"


@pytest.mark.parametrize("renew", [False, True])
def test_sale_moved_before_first_period_loses_all_credits(c, renew):
    post(c, T, entry=trade("opening", "500", "2026-01-01"))
    post(c, B + "/periods", at="2026-02-01", amount="500")
    sale = trade("sell", "1000", "2026-02-03")
    key = post(c, T, entry=sale)["id"]
    path = B + "/replenishments"
    post(c, path, trade_id=key, amount="200")
    if renew:
        post(c, B + "/periods", at="2026-03-01", amount="500")
        assert read(c)["sales"][0]["remaining"] == "800.00"
        post(c, path, trade_id=key, amount="50")

    def move(trade_id, at):
        r = c.put(
            T + f"/{trade_id}",
            json=dict(version=read(c)["version"], entry=dict(sale, at=at)),
        )
        assert r.status_code == 200, r.text
        return next(t["id"] for t in c.get(T).json()["items"] if t["side"] == "sell")

    early = move(key, "2026-01-31")
    state = read(c)
    assert state["sales"] == []
    assert state["balance"] == "500.00" and state["replenished"] == "0.00"
    assert state["prior_delta"] == ("-200.00" if renew else "0.00")
    reversals = [r for r in state["history"] if r["trade_id"] == early]
    assert sorted(r["amount"] for r in reversals) == (
        ["-200.00", "-50.00"] if renew else ["-200.00"]
    )
    assert all(r["reason"] for r in reversals)
    post(c, path, 409, trade_id=early, amount="800")

    restored = move(early, "2026-02-01")
    restored_state = read(c)
    assert restored_state["sales"][0]["remaining"] == "1000.00"
    assert restored_state["history"] == state["history"]
    post(c, path, trade_id=restored, amount="100")
    assert read(c)["balance"] == "600.00"


def test_competing_windows_never_overfill(c):
    setup(c)
    post(c, T, entry=trade())
    sale = post(c, T, entry=trade("sell", "300", "2026-03-02"))["id"]
    version = read(c)["version"]

    def do(_):
        return c.post(
            B + "/replenishments",
            json=dict(
                version=version, trade_id=sale, amount="200", request_id=str(uuid4())
            ),
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(do, range(2))) == [200, 409]
    assert read(c)["balance"] == "700.00"
    post(c, B + "/replenishments", 409, trade_id=sale, amount="101")
    post(c, B + "/replenishments", trade_id=sale, amount="200", reverse=True)
    assert read(c)["balance"] == "500.00"


def test_receipt_from_transaction_and_atomic_import(c):
    setup(c, A)

    def order(day):
        return post(c, F, asset=A, channel="银行", at=day, amount="500", batch_id=1)[
            "id"
        ]

    o = order("2026-02-01")
    assert read(c)["batches"][0]["available"] == "100.00"
    entry = dict(
        kind="fund",
        code="000216",
        share="A",
        channel="银行",
        quantity="100",
        at="2026-02-02",
        side="buy",
        amount="495",
        fee="3",
    )
    key = post(c, T, entry=entry)["id"]
    assert read(c)["conflicts"]
    path = F + f"/{o}/match"
    post(c, path, 409, trade_id=key)
    post(c, path, trade_id=key, accept_difference=True)
    post(c, path, 409, trade_id=key, accept_difference=True)
    b = read(c)
    assert (b["balance"], b["batches"][0]["available"]) == ("502.00", "102.00")
    o = order("2026-02-03")
    csv = "类别,方向,成交时间,数量,金额,手续费,渠道,基金代码,份额类别,单位,金额口径\n联接基金,买入,2026-02-04,100,498,2,银行,000216,A,份,未含费\n"
    preview = c.post(
        "/api/v2/imports/preview",
        json=dict(name="a.csv", content=base64.b64encode(csv.encode()).decode()),
    ).json()
    assert preview["matches"][0]["order_id"] == o
    r = c.post(
        "/api/v2/imports/confirm",
        json=dict(token=preview["token"], matches=[dict(line=2, order_id=o)]),
    )
    assert r.status_code == 200, r.text
    assert read(c)["balance"] == "2.00"
    assert len(c.get(T).json()["items"]) == 2


def test_preview_and_cross_period_review(c):
    setup(c)
    t = post(c, T, entry=trade())["id"]
    v = read(c)["version"]
    preview = post(c, B + "/periods", at="2026-03-01", amount="800", preview=True)
    assert read(c)["version"] == v and preview["balance"] == "800.00"
    post(c, B + "/periods", at="2026-03-01", amount="800")
    c.put(T + f"/{t}", json=dict(version=read(c)["version"], entry=trade(amount="550")))
    b = read(c)
    assert b["prior_delta"] == "-50.00" and b["batches"][0]["available"] == "0.00"
    post(
        c,
        B + "/adjustments",
        amount="50",
        subtract=True,
        note="核对上期",
        acknowledge=True,
    )
    assert read(c)["balance"] == "750.00" and read(c)["prior_delta"] == "0.00"


def test_shared_envelope_allocation_has_no_side_effect(c):
    setup(c)
    post(c, P, name="另一计划", reference="7", batches=[dict(target="6", budget="850")])
    post(c, B + "/limits", plan_id=2, amount="850")
    v = read(c)["version"]
    r = c.post(
        B + "/allocate",
        json=dict(
            version=v,
            items=[
                dict(batch_id=1, price="5", step="1", fee="1"),
                dict(batch_id=2, price="5", step="1", fee="1"),
                dict(batch_id=3, price="5", step="1", fee="1"),
            ],
        ),
    )
    assert r.status_code == 200
    assert [item["cash"] for item in r.json()["items"]] == [
        "596.00",
        "101.00",
        "301.00",
    ]
    assert r.json()["remaining"] == "2.00"
    assert read(c)["version"] == v


@pytest.mark.parametrize(
    "asset,step,quantity",
    [
        ("etf:518880:", "0.1", None),
        ("etf:518880:", "1.0", "16"),
        ("gold", "0.1", "16.6"),
    ],
)
def test_basket_enforces_whole_shares_only_for_etf(c, asset, step, quantity):
    post(c, B + "/periods", at="2026-01-01", amount="100")
    pid = post(
        c,
        P,
        asset=asset,
        name="买入",
        reference="7",
        batches=[dict(target="6", budget="100")],
    )["id"]
    post(c, B + "/limits", plan_id=pid, amount="100")
    state = read(c)
    line = dict(batch_id=state["batches"][0]["id"], price="6", step=step, fee="0")
    r = c.post(B + "/allocate", json=dict(version=state["version"], items=[line]))
    if quantity is None:
        assert r.status_code == 422, r.text
        assert "整份" in r.json()["detail"]
    else:
        assert r.status_code == 200, r.text
        assert r.json()["items"][0]["quantity"] == quantity
    assert read(c) == state


def test_basket_uses_commission_floor_and_band_same_as_single_preview(c):
    setup(c)
    v = read(c)["version"]
    r = c.post(
        B + "/allocate",
        json=dict(
            version=v,
            items=[
                dict(
                    batch_id=1,
                    price="5",
                    step="1",
                    fee="0",
                    rate="0.1",
                    minimum_fee="5",
                    tiers=[dict(from_amount="590", fee="30")],
                ),
                dict(batch_id=2, price="5", step="1", fee="0", minimum_fee="10"),
            ],
        ),
    )
    assert r.status_code == 200
    first, second = r.json()["items"]
    assert (
        first["quantity"] == "117"
        and first["fee"] == "5.00"
        and first["cash"] == "590.00"
    )
    assert second["quantity"] == "20" and second["cash"] == "110.00"
    assert read(c)["version"] == v


def test_order_confirmation_does_not_silently_follow_other_channel(c):
    setup(c, A)
    order = post(
        c, F, asset=A, channel="银行", at="2026-02-01", amount="500", batch_id=1
    )["id"]
    entry = dict(
        kind="fund",
        code="000216",
        share="A",
        channel="银行",
        quantity="100",
        at="2026-02-02",
        side="buy",
        amount="500",
    )
    trade_id = post(c, T, entry=entry)["id"]
    post(c, F + f"/{order}/match", trade_id=trade_id)
    changed = c.put(
        T + f"/{trade_id}",
        json=dict(version=read(c)["version"], entry=dict(entry, channel="其他平台")),
    )
    assert changed.status_code == 200
    recorded = c.get("/api/v2/funds").json()["orders"][0]
    assert recorded["status"] == "reversed" and recorded["trade_id"] == trade_id
    assert read(c)["reserved"] == "0.00" and read(c)["balance"] == "500.00"


def test_fresh_period_recreates_pending_order_without_charging_twice(c):
    post(c, B + "/periods", at="2026-01-01", amount="6000")
    key = post(c, F, asset=A, channel="基金账户", at="2026-01-02", amount="500")["id"]
    before = read(c)
    assert (before["balance"], before["reserved"], before["spent"]) == (
        "5500.00",
        "500.00",
        "0.00",
    )
    url = F + f"/{key}/confirm"
    receipt = dict(at="2026-01-03", quantity="200", amount="500", fee="2")
    post(c, url, **receipt)
    post(c, url, 409, **receipt)
    after = read(c)
    assert (after["balance"], after["reserved"], after["spent"]) == (
        "5500.00",
        "0.00",
        "500.00",
    )
    trades = c.get(T).json()
    assert trades["total"] == 1 and trades["items"][0]["cash"] == "500.00"
