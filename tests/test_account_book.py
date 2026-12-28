"""Account accounting, append-only upgrades and query contracts."""

import base64
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from app.access import TOKEN
from app.database import engine
from app.ledger import schema, store
from app.ledger.core import normalize, replay
from app.local_store import connect, initialize
from app.main import app
from config import settings

API = "/api/v2/"
BASE = dict(
    kind="gold",
    form="bank",
    side="opening",
    at="2026-01-01",
    channel="甲",
    quantity="2.5",
    unit_price="680.122",
)


@pytest.fixture
def client():
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    with TestClient(
        app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + TOKEN}
    ) as c:
        yield c


def trade(c, version, expected=200, **fields):
    r = c.post(
        API + "transactions", json=dict(version=version, entry={**BASE, **fields})
    )
    assert r.status_code == expected, r.text
    return r.json()


def test_independent_positions(client):
    c = client
    trade(c, 0)
    trade(c, 1, channel="乙", quantity="3", unit_price="690")
    state = c.get(API + "ledger").json()
    assert state["account_mode"] and state["totals"]["cost"] == "3770.31"
    assert [s["quantity"] for s in state["accounts"]] == ["2.5", "3"]
    rejected = trade(c, 2, 409, side="sell", quantity="3", at="2026-01-02")
    assert "还差 0.5 克" in rejected["detail"]
    trade(c, 2, side="sell", quantity="1", unit_price="750", at="2026-01-02")
    r = c.get(API + "ledger").json()
    assert r["totals"]["realized"] == "69.88"
    assert r["accounts"][1]["cost"] == "2070.00"
    assert r["transactions"][0]["account_id"] == r["transactions"][-1]["account_id"]
    assert c.get(API + "today").json()["performance"]["items"][0]["channels"] == {
        "甲": "1.5",
        "乙": "3",
    }
    assert c.delete(API + "transactions/1?version=3").status_code == 409
    assert (
        c.put(
            API + "transactions/1",
            json=dict(version=3, entry=dict(BASE, quantity="0.5")),
        ).status_code
        == 409
    )
    assert c.get(API + "ledger").json()["version"] == 3


def test_v9_keeps_combined_basis(tmp_path):
    path = tmp_path / "old.db"
    with patch.object(schema, "migrations", return_value=schema.migrations()[:8]):
        initialize(path)
    with connect(path, write=True) as db:
        for e in [
            BASE,
            dict(BASE, channel="乙", side="buy", at="2026-01-02", unit_price="690"),
        ]:
            store.insert(db, normalize(e))
        store.finish(db)
    initialize(path)
    with connect(path, write=True) as db:
        assert not store.account_mode(db)
        store.insert(
            db, normalize(dict(BASE, side="sell", at="2026-01-03", quantity="3"))
        )
        store.finish(db)
        assert replay(store.active(db))["gold"].quantity == 2


def test_account_import_replaces_only_its_opening(client):
    trade(client, 0)
    trade(client, 1, channel="乙", unit_price="700")
    csv = "类别,方向,成交时间,数量,单位,单价,手续费,渠道,成交编号\n银行积存金,买入,2025-01-01,2.5,克,680.122,0,甲,10\n"
    p = client.post(
        API + "imports/preview",
        json=dict(
            name="x.csv", content=base64.b64encode(csv.encode()).decode(), replace=True
        ),
    ).json()
    assert not p["errors"] and [x["id"] for x in p["replaced"]] == [1]
    assert client.post(API + "imports/confirm", json=dict(token=p["token"])).is_success
    assert client.get(API + "ledger").json()["accounts"][1]["cost"] == "1750.00"


def test_filtered_pagination_and_cache_invalidation(client):
    trade(client, 0)
    for i in range(1, 35):
        trade(client, i, channel="乙", side="buy", at="2026-01-02", external_id=str(i))
    first = client.get(API + "ledger").json()
    assert len(first["transactions"]) == 30 and first["total"] == 35
    assert first["accounts"][0]["opening_id"] == 1
    assert client.get(API + "transactions?offset=30").json()["items"][-1]["id"] == 1
    assert client.get(API + "transactions?side=opening").json()["items"][0]["id"] == 1
    assert (
        client.get(API + "transactions?side=buy&asset=gold&offset=30").json()["total"]
        == 34
    )
    assert client.delete(API + "transactions/34?version=35").is_success
    actual = client.get(API + "ledger").json()
    assert actual["assets"][0]["quantity"] == "85" and actual["total"] == 34
    assert (
        client.get(API + "today").json()["performance"]["items"][0]["quantity"] == "85"
    )


def test_candidates_past_first_page_can_be_linked_and_corrected(client):
    from app.ledger import projection

    trade(client, 0, side="buy", at="2026-01-03")
    for i in range(1, 33):
        trade(client, i, channel="乙", side="buy", at="2026-01-04", external_id=str(i))

    def compare_full():
        with connect() as db:
            snap = projection.read(db)
            rows = store.active(db)
            assert snap.holdings == replay(rows)
            assert snap.entries == tuple(rows)
            assert snap.before_day("2026-01-04") == replay(
                [r.copy() for r in rows if r["at"][:10] < "2026-01-04"]
            )
            return snap

    first = compare_full()
    assert client.post(
        API + "plans",
        json=dict(
            version=33, name="计划", reference="690", batches=[dict(target="680")]
        ),
    ).is_success
    url = API + "transactions/candidates?asset=gold&side=buy&batch_id=1&limit=30"
    assert client.get(url + "&offset=30").json()["items"][-1]["id"] == 1
    assert client.post(
        API + "plans/batches/1/links", json=dict(version=34, trade_id=1)
    ).is_success
    fills = client.get(url).json()
    assert fills["total"] == 32 and [r["id"] for r in fills["linked"]] == [1]
    trade(client, 35, side="buy", at="2026-01-02", unit_price="681")
    later = compare_full()
    assert (
        later.holdings["gold"].accounts["乙"] is first.holdings["gold"].accounts["乙"]
    )
    assert client.put(
        API + "transactions/34",
        json=dict(
            version=36, entry=dict(BASE, side="buy", at="2026-01-02", quantity="4")
        ),
    ).is_success
    compare_full()
    assert client.delete(API + "transactions/35?version=37").is_success
    compare_full()


def test_physical_sales_match_product_weight_and_purity(client):
    bar = dict(form="bar", quantity="20", pieces="2", purity="99.99")
    trade(client, 0, **bar)
    sale = dict(bar, side="sell", at="2026-01-02", quantity="10", pieces="1")
    for changes in (
        dict(purity="99.9"),
        dict(pieces="2"),
        dict(form="coin"),
        dict(quantity="5"),
        dict(channel="乙"),
    ):
        trade(client, 1, 409, **(sale | changes))
    trade(client, 1, **sale)
    assert client.get(API + "ledger").json()["accounts"][0]["quantity"] == "10"


def test_fund_class_and_account_have_independent_quantity(client):
    fund = dict(kind="fund", code="999999", form="", quantity="5.5")
    for i, (share, channel) in enumerate([("A", "甲"), ("C", "甲"), ("A", "乙")]):
        trade(client, i, **fund, share=share, channel=channel)
    trade(
        client,
        3,
        409,
        **dict(fund, quantity="6", share="A", side="sell", at="2026-01-02"),
    )
    assert len(client.get(API + "ledger").json()["accounts"]) == 3


def test_unpriced_opening_does_not_hide_known_bank_profit(client):
    trade(client, 0, unit_price="")
    trade(client, 1, channel="乙", unit_price="650")
    trade(
        client,
        2,
        channel="乙",
        side="sell",
        at="2026-01-02",
        quantity="1",
        unit_price="675",
    )
    state = client.get(API + "ledger").json()
    assert state["accounts"][0]["cost"] is None
    assert state["accounts"][1]["realized"] == "25.00"
    assert state["totals"]["realized"] == "25.00"


def test_browser_and_backend_settle_same_fills():
    import json
    import shutil
    import subprocess
    from app.ledger.settlement import receipt
    from app.ledger.core import money

    if not shutil.which("node"):
        pytest.skip("Install Node for the separate JS parity check")
    quotes = [
        dict(BASE, side="buy", quantity="0.5", unit_price="640.01", fee="2"),
        dict(
            BASE,
            side="buy",
            quantity="0.5",
            unit_price="",
            amount="322.01",
            basis="net",
            fee="2",
        ),
        dict(BASE, side="sell", amount="3005", unit_price="", fee="5"),
        dict(BASE, side="sell", amount="3000", unit_price="", fee="5", basis="net"),
        BASE,
    ]
    js = (
        Path(__file__).resolve().parents[1] / "static/js/ledger-pricing.js"
    ).read_text()
    out = subprocess.check_output(
        [
            "node",
            "-e",
            js
            + "\nconsole.log(JSON.stringify("
            + json.dumps(quotes)
            + ".map(ledgerPricing.calculate)))",
        ],
        text=True,
    )
    for preview, entry, expected in zip(
        json.loads(out),
        quotes,
        ["-322.01", "-322.01", "3000.00", "3000.00", "0.00"],
        strict=True,
    ):
        actual = receipt(normalize(entry))
        assert money(actual.flow) == expected
        assert preview["net"] == money(actual.cash)
        assert preview["gross"] == money(actual.gross)
