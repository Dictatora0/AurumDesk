import base64
from io import BytesIO
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import pytest
from app.ledger.schema import migrations

from app.access import TOKEN
from app.database import engine
from app.local_store import connect, initialize
from app.main import app
from config import settings

API = "/api/v2"
TRADE = API + "/transactions"
LEDGER = API + "/ledger"
PREVIEW = API + "/imports/preview"
CONFIRM = API + "/imports/confirm"
PRICES = API + "/ledger/quotes"
DATE = "2026-03-0"
BUY = dict(
    kind="gold",
    side="buy",
    at=DATE + "1",
    quantity="10",
    amount="6000",
    fee="10",
    channel="银行",
)
BUY2 = dict(BUY, at=DATE + "2", amount="6400", channel="金条")
SELL = dict(BUY, at=DATE + "3", side="sell", quantity="5", amount="3250", fee="5")
CSV = "类别,方向,成交时间,数量,单位,单价,手续费,渠道,成交编号\n投资金,买入,2026-03-01,10,克,600,10,银行,01\n投资金,买入,2026-03-02,10,克,640,10,金条,02\n投资金,卖出,2026-03-03,5,克,650,5,银行,03\n"


@pytest.fixture()
def c():
    engine.dispose()
    Path(settings.database_path).unlink(missing_ok=True)
    with TestClient(
        app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + TOKEN}
    ) as client:
        yield client
    engine.dispose()


@pytest.fixture()
def combined_book(c):
    """Regression cases for an upgraded pre-v10 journal with pooled cost."""
    with connect(write=True) as db:
        db.execute("UPDATE preferences SET value='0' WHERE key='account_mode'")


def get(c):
    r = c.get(LEDGER)
    assert r.status_code == 200, r.text[:150]
    return r.json()


def post(c, entry, code=200, **kwargs):
    r = c.post(TRADE, json={"version": get(c)["version"], "entry": entry, **kwargs})
    assert r.status_code == code, r.text[:200]
    return r.json()


def preview(c, text=CSV, **kw):
    data = text.encode() if isinstance(text, str) else text
    r = c.post(
        PREVIEW,
        json=dict(
            name="test.xlsx" if data.startswith(b"PK") else "test.csv",
            content=base64.b64encode(data).decode(),
            **kw,
        ),
    )
    assert r.status_code == 200, r.text[:200]
    return r.json()


def confirm(c, p, code=200):
    r = c.post(CONFIRM, json=dict(token=p["token"]))
    assert r.status_code == code, r.text[:200]
    return r.json()


def test_empty_and_unauthorized(c):
    assert get(c)["assets"] == []
    with TestClient(app, base_url="http://127.0.0.1") as outsider:
        for url in [LEDGER, TRADE, "/ledger", API + "/imports/template.xlsx"]:
            assert outsider.get(url).status_code == 401


@pytest.mark.usefixtures("combined_book")
def test_average_with_fees_and_old_routes(c):
    for entry in (BUY, BUY2, SELL):
        post(c, entry)
    a = get(c)["assets"][0]
    assert (a["quantity"], a["average"], a["cost"], a["realized"]) == (
        "15",
        "621",
        "9315.00",
        "140.00",
    )
    for prefix in ("/api", "/api/v1"):
        pos = c.get(prefix + "/analysis/position").json()["data"]
        assert pos["quantity_gram"] == 15 and pos["avg_cost_price"] == 621
        assert (
            c.put(prefix + "/analysis/position", json={"quantity_gram": 1}).status_code
            == 409
        )
    post(c, dict(SELL, at=DATE + "4", quantity="15", amount="9750"))
    assert get(c)["assets"][0]["cost"] == "0.00"


def test_backdate_reversal_protection_and_audit(c):
    post(c, BUY)
    post(c, SELL)
    v = get(c)["version"]
    assert c.request("DELETE", TRADE + "/1", params={"version": v}).status_code == 409
    assert (
        c.put(
            TRADE + "/1", json=dict(version=v, entry=dict(BUY, amount="6200"))
        ).status_code
        == 200
    )
    assert c.post(TRADE, json={"version": v, "entry": BUY2}).status_code == 409
    assert get(c)["assets"][0]["realized"] == "140.00"
    assert (
        c.request("DELETE", TRADE + "/2", params={"version": v + 1}).status_code == 200
    )
    assert get(c)["assets"][0]["quantity"] == "10"
    assert len(get(c)["audit"]) == 2
    assert c.get(TRADE).status_code == 200


@pytest.mark.usefixtures("combined_book")
def test_unknown_basis_and_new_position_after_flat(c):
    post(c, dict(kind="gold", side="opening", at="2026-02-01", quantity="5"))
    post(c, SELL)
    post(c, dict(BUY, at=DATE + "5"))
    a = get(c)["assets"][0]
    assert a["realized"] is None and a["cost"] == "6010.00"


def test_suspicious_or_inconsistent_entries(c):
    post(c, SELL, 409)
    for kw in [
        dict(quantity="0"),
        dict(amount="NaN"),
        dict(fee="-1"),
        dict(kind="etf"),
        dict(unit="份"),
        dict(at="2099-01-01"),
        dict(kind="jewelry", item="戒指"),
        dict(unit_price="500"),
    ]:
        post(c, dict(BUY, **kw), 422)
    assert get(c)["version"] == 0
    post(c, dict(BUY, basis="net"))
    assert get(c)["assets"][0]["cost"] == "6000.00"
    post(c, dict(BUY, basis="net"), 409)


def test_dual_values_and_fund_separation(c):
    with connect(write=True) as db:
        db.execute(
            "INSERT INTO daily_bars VALUES('2026-03-04',690,710,680,700,20,'sample',1,1)"
        )
    post(c, BUY)
    post(
        c,
        dict(
            kind="jewelry",
            side="buy",
            at=DATE + "1",
            quantity="1",
            amount="3800",
            item="手链",
            weight="6.25",
            purity="80",
            craft="300",
        ),
    )
    for kind, code, share in [
        ("fund", "000001", "A"),
        ("fund", "000001", "C"),
        ("etf", "518880", ""),
    ]:
        post(
            c,
            dict(
                BUY, kind=kind, code=code, share=share, quantity="1000", amount="1200"
            ),
        )
    s = get(c)
    assert len(s["assets"]) == 5 and s["totals"]["unpriced"] == 3
    for a in s["assets"]:
        if a["kind"] == "gold":
            continue
        mode, price, fee = (
            ("gram", "660", "20")
            if a["kind"] == "jewelry"
            else ("share", "5" if a["kind"] == "etf" else "1.20", "0")
        )
        r = c.post(
            PRICES,
            json=dict(
                version=get(c)["version"],
                asset=a["key"],
                mode=mode,
                price=price,
                fee=fee,
                source="人工",
                at=DATE + "6",
            ),
        )
        assert r.status_code == 200, r.text[:200]
    s = get(c)
    j = next(a for a in s["assets"] if a["kind"] == "jewelry")
    assert (j["reference"], j["liquidation"], j["unrealized"], j["net_gain"]) == (
        "3500.00",
        "3280.00",
        "-300.00",
        "-520.00",
    )
    assert s["totals"]["reference"] == "17900.00"
    assert s["totals"]["unpriced"] == 0 and s["totals"]["no_buyback"] == 1
    assert (
        c.post(
            PRICES,
            json=dict(
                version=s["version"],
                asset=j["key"],
                mode="piece",
                price="3280",
                fee="20",
                included=True,
                source="人工",
                at=DATE + "6",
            ),
        ).status_code
        == 422
    )


def test_preview_atomic_import_and_repeat(c):
    p = preview(c)
    assert not p["errors"] and p["added"] == 3
    assert get(c)["transactions"] == []
    assert confirm(c, p)["added"] == 3
    assert confirm(c, p)["added"] == 0
    assert preview(c)["added"] == 0
    assert get(c)["assets"][0]["realized"] == "240.00"
    assert list(
        (Path(settings.database_path).parent / "backups").glob("before-import-*.db")
    )
    conflict = preview(c, CSV.replace(",640,", ",650,"))
    assert conflict["errors"] and not conflict.get("token")
    assert len(get(c)["transactions"]) == 3


@pytest.mark.usefixtures("combined_book")
def test_replace_matched_opening_keeps_later_trades(c):
    post(
        c,
        dict(kind="gold", side="opening", at=DATE + "4", quantity="15", amount="9315"),
    )
    post(c, dict(BUY, at=DATE + "5", quantity="2", amount="1400", fee="2"))
    assert preview(c)["errors"]
    bad = preview(c, CSV.replace(",640,10", ",640,0"), replace=True)
    assert "7.50" in str(bad["errors"])
    assert get(c)["assets"][0]["realized"] == "0.00"
    p = preview(c, replace=True)
    assert not p["errors"] and len(p["replaced"]) == 1
    confirm(c, p)
    a = get(c)["assets"][0]
    assert (a["quantity"], a["cost"], a["realized"]) == ("17", "10717.00", "140.00")


def test_mapping_stale_preview_and_bad_line(c):
    assert "第 3 行" in str(preview(c, CSV.replace(",640,", ",abc,"))["errors"])
    assert not get(c)["transactions"]
    p = preview(c, CSV.replace("数量", "实际克数"), mapping={"quantity": "实际克数"})
    assert p["token"]
    post(c, dict(BUY, at="2026-01-01"))
    confirm(c, p, 409)
    assert len(get(c)["transactions"]) == 1


def test_xlsx_template_and_import(c):
    from openpyxl import load_workbook

    template = c.get(API + "/imports/template.xlsx")
    assert template.status_code == 200
    wb = load_workbook(BytesIO(template.content))
    sheet = wb.active
    row = dict(zip(CSV.splitlines()[0].split(","), CSV.splitlines()[1].split(",")))
    sheet.append([row.get(cell.value) for cell in sheet[1]])
    buf = BytesIO()
    wb.save(buf)
    p = preview(c, buf.getvalue())
    assert not p["errors"], p
    confirm(c, p)
    assert get(c)["assets"][0]["cost"] == "6010.00"


def test_v1_transactional_upgrade_and_restore(tmp_path):
    import hashlib
    from app.local_store import SCHEMA

    work = tmp_path / "v1.db"
    with sqlite3.connect(work) as db:
        db.executescript(SCHEMA)
        db.execute(
            "INSERT INTO schema_migrations VALUES(1,?,1)",
            (hashlib.sha256(SCHEMA.encode()).hexdigest(),),
        )
    initialize(work)
    initialize(work)
    with connect(work) as db:
        assert [
            r[0]
            for r in db.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            )
        ] == list(range(1, len(migrations()) + 2))
    backup = next((tmp_path / "backups").glob("before-ledger-*.db"))
    with connect(backup) as db:
        assert (
            db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 1
        )


def test_legacy_requires_explicit_handover_and_compatible_timestamps(c):
    path = "/api/v1/analysis/position"
    assert (
        c.put(path, json={"quantity_gram": 10, "avg_cost_price": 600}).status_code
        == 200
    )
    state = get(c)
    assert state["legacy"]["quantity"] == "10" and not state["assets"]
    assert state["legacy"]["unit_price"] == "600"
    post(c, BUY, 409)
    post(
        c,
        dict(kind="gold", side="opening", at=DATE + "1", quantity="10", amount="6000"),
        approve_legacy=True,
    )
    assert not get(c)["legacy"]
    from datetime import datetime

    pos = c.get(path).json()["data"]
    assert datetime.fromisoformat(pos["updated_at"]) and pos["source"] == "ledger"
    assert pos["quantity_gram"] == 10


def test_atomic_rollback_on_late_write_failure(c):
    p = preview(c)
    with connect(write=True) as db:
        db.execute("""CREATE TRIGGER fail_second BEFORE INSERT ON ledger_entries
            WHEN NEW.line=3 BEGIN SELECT RAISE(ABORT,'sample rollback'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        confirm(c, p)
    s = get(c)
    assert s["version"] == 0 and not s["transactions"] and not s["imports"]
    with connect(write=True) as db:
        db.execute("DROP TRIGGER fail_second")
    assert confirm(c, p)["added"] == 3


def test_holding_quote_guard_and_fee_already_included(c):
    post(c, BUY)

    def offer(at):
        return c.post(
            PRICES,
            json=dict(
                version=get(c)["version"],
                asset="gold",
                mode="gram",
                price="650",
                at=at,
                source="银行",
                fee="0",
                included=True,
            ),
        )

    assert offer(DATE + "3").status_code == 200
    assert get(c)["assets"][0]["liquidation"] == "6500.00"
    assert offer(DATE + "2").status_code == 409
    post(c, BUY2)
    assert get(c)["assets"][0]["liquidation"] is None
    assert offer(DATE + "3").status_code == 200
    current = get(c)
    assert current["assets"][0]["liquidation"] == "13000.00"
    key = current["assets"][0]["quote"]["id"]
    assert (
        c.delete(
            PRICES + "/" + str(key), params=dict(version=current["version"])
        ).status_code
        == 200
    )
    assert get(c)["assets"][0]["quote"] is None


@pytest.mark.usefixtures("combined_book")
def test_known_and_unknown_cost_reconciliation_and_quantity_precision(c):
    post(c, dict(kind="gold", side="opening", at=DATE + "4", quantity="15"))
    p = preview(c, replace=True)
    assert p["replaced"][0]["old_cost"] is None
    confirm(c, p)
    post(c, dict(BUY, at=DATE + "5", quantity="0.001", amount="0.70", fee="0"))
    assert get(c)["assets"][0]["quantity"] == "15.001"
    assert get(c)["assets"][0]["cost"] == "9315.70"


def test_ambiguous_currency_and_spreadsheet_formulas_rejected(c):
    from openpyxl import Workbook

    out = BytesIO()
    wb = Workbook()
    wb.active.append(
        ["类别", "成交时间", "方向", "单位", "数量", "金额", "手续费", "渠道"]
    )
    wb.active.append(["投资金", "2026-03-03", "买入", "克", 1, "=5*120", 0, "银行"])
    wb.save(out)
    assert (
        c.post(
            PREVIEW,
            json=dict(name="t.xlsx", content=base64.b64encode(out.getvalue()).decode()),
        ).status_code
        == 422
    )
    fx = CSV.replace("成交编号", "成交编号,币种").replace(",01\n", ",01,USD\n")
    assert "币种" in str(preview(c, fx)["errors"])
    assert not get(c)["transactions"]


def test_reconcile_jewelry_identical_cost_different_metal_content(c):
    post(
        c,
        dict(
            kind="jewelry",
            side="opening",
            at=DATE + "4",
            item="手链",
            weight="5",
            purity="99",
            quantity="1",
            amount="3800",
        ),
    )
    sheet = "类别,方向,成交时间,数量,单位,金额,金额口径,手续费,渠道,首饰编号,毛重,纯度百分比\n首饰,买入,2026-03-02,1,件,3800,未含手续费,0,金店,手链,5,95\n"
    mismatch = preview(c, sheet, replace=True)
    assert "纯度" in str(mismatch["errors"]) and not mismatch.get("token")
    match = preview(c, sheet.replace(",95", ",99"), replace=True)
    assert not match["errors"] and match["token"]


def test_audit_keeps_batch_and_line_when_editing_imports(c):
    p = preview(c)
    confirm(c, p)
    last = get(c)["transactions"][0]
    assert (
        c.put(
            TRADE + "/" + str(last["id"]),
            json=dict(version=1, entry=dict(SELL, fee="6", external_id="03")),
        ).status_code
        == 200
    )
    state = get(c)
    assert state["audit"][0]["batch"] == p["token"]
    assert state["audit"][0]["line"] == 4
    assert state["transactions"][0]["previous"] == last["id"]
    assert state["assets"][0]["realized"] == "239.00"


def test_verified_upgrade_from_review_database(tmp_path, monkeypatch):
    import hashlib
    from app.local_store import SCHEMA
    from app.ledger import schema, plan_schema, fund_schema, review_schema

    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute(
            "INSERT INTO schema_migrations VALUES(1,?,1)",
            (hashlib.sha256(SCHEMA.encode()).hexdigest(),),
        )
        for m in (schema, plan_schema, fund_schema, review_schema):
            m.install(db)
        db.execute("INSERT INTO preferences VALUES('keep','unchanged')")
    with monkeypatch.context() as patch:

        def fail(db):
            if (
                db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
                > 5
            ):
                raise RuntimeError("interrupted")

        patch.setattr("app.local_store.verify", fail)
        with pytest.raises(RuntimeError, match="interrupted"):
            initialize(path)
    with connect(path) as db:
        assert (
            db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 5
        )
    initialize(path)
    initialize(path)
    with connect(path) as db:
        assert (
            db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] > 5
        )
        assert (
            db.execute("SELECT value FROM preferences WHERE key='keep'").fetchone()[0]
            == "unchanged"
        )
    with connect(path, write=True) as db:
        db.execute("UPDATE schema_migrations SET checksum='unknown' WHERE version=5")
    with pytest.raises(ValueError, match="校验"):
        initialize(path)


@pytest.mark.parametrize("version", range(1, 10))
def test_each_historical_schema_upgrades_with_verified_snapshot(
    tmp_path, monkeypatch, version
):
    from app.ledger import schema

    path = tmp_path / "upgrade.db"
    with monkeypatch.context() as patch:
        patch.setattr(
            schema, "migrations", lambda steps=schema.migrations()[: version - 1]: steps
        )
        initialize(path)
    initialize(path)
    initialize(path)
    (saved,) = list((tmp_path / "backups").glob("before-*.db"))
    for dbpath, expected in [(path, 10), (saved, version)]:
        with connect(dbpath) as db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert (
                db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
                == expected
            )


def test_migration_backup_disk_error_preserves_source(tmp_path, monkeypatch):
    from app.ledger import schema

    path = tmp_path / "disk.db"
    with monkeypatch.context() as patch:
        patch.setattr(schema, "migrations", lambda steps=schema.migrations()[:4]: steps)
        initialize(path)

    def full(*args):
        raise OSError(28, "disk full")

    monkeypatch.setattr("app.local_store.snapshot", full)
    with pytest.raises(OSError, match="disk full"):
        initialize(path)
    with connect(path) as db:
        assert (
            db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 5
        )
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.parametrize(
    ("asset", "quantity", "unit_price", "total"),
    [
        (dict(kind="gold", form="bank"), "2.5", "680.122", "1700.31"),
        (dict(kind="gold", form="online"), "0.001", "635", "0.64"),
        (dict(kind="etf", code="518880"), "100", "7.12345", "712.35"),
        (dict(kind="fund", code="000216", share="A"), "123.456", "1.25", "154.32"),
    ],
)
def test_opening_price_rounds_once_and_survives_correction(
    c, asset, quantity, unit_price, total
):
    row = dict(
        **asset, side="opening", at=DATE + "1", quantity=quantity, unit_price=unit_price
    )
    result = post(c, row)
    state = get(c)
    assert state["assets"][0]["cost"] == total
    entry = state["transactions"][0]
    assert (entry["amount"], entry["unit_price"], entry["fee"]) == (
        total,
        unit_price,
        "0.00",
    )
    changed = c.put(
        TRADE + "/" + str(result["id"]),
        json={"entry": dict(row, quantity="2"), "version": state["version"]},
    )
    assert changed.status_code == 200
    updated = get(c)
    assert updated["transactions"][0]["unit_price"] == unit_price
    assert updated["audit"][0]["amount"] == total
    assert updated["audit"][0]["unit_price"] == unit_price


@pytest.mark.parametrize(("price", "expected"), [("", None), ("0", "0.00")])
def test_empty_opening_cost_is_distinct_from_zero(c, price, expected):
    post(
        c,
        dict(
            kind="gold",
            form="bank",
            side="opening",
            at=DATE + "1",
            quantity="10",
            unit_price=price,
        ),
    )
    state = get(c)
    assert state["assets"][0]["cost"] == expected
    assert state["transactions"][0].get("unit_price") == (price or None)
    assert state["totals"]["unknown_cost"] == int(price == "")


def test_price_validation_and_fees_in_both_directions(c):
    row = dict(
        kind="gold",
        form="bank",
        side="opening",
        at=DATE + "1",
        quantity="10",
        unit_price="600",
    )
    for bad in [
        dict(fee="1"),
        dict(unit_price="-1"),
        dict(amount="6010"),
        dict(unit_price="0.00001"),
        dict(unit_price="700.123456789"),
    ]:
        post(c, dict(row, **bad), 422)
    assert get(c)["version"] == 0
    post(c, dict(row, amount="6000", basis="net"))
    buy = dict(
        row, side="buy", at=DATE + "2", quantity="1", unit_price="610.005", fee="1"
    )
    post(c, dict(buy, basis="net"), 422)
    post(c, buy)
    post(c, dict(buy, side="sell", at=DATE + "3", unit_price="650.005"))
    state = get(c)
    assert [r["cash"] for r in state["transactions"]] == ["649.01", "611.01", "6000.00"]
    assert state["assets"][0]["cost"] == "6010.01"


def test_bank_opening_csv_uses_average_column_and_preserves_product(c):
    raw = "类别,方向,成交时间,数量,单位,均克价,渠道,成交编号\n银行积存金,期初,2026-03-01,2.5,克,680.122,银行,001\n"
    plan = preview(c, raw)
    assert not plan["errors"]
    entry = plan["rows"][0]["entry"]
    assert entry["unit_price"] == "680.122" and entry["amount"] == "1700.31"
    assert entry["form"] == "bank"
    template = raw.replace("均克价", "单价,均克价").replace("克,680.122", "克,,680.122")
    assert preview(c, template)["rows"][0]["entry"] == entry
    assert preview(c, template.replace("克,,", "克,600,"))["errors"]
    confirm(c, plan)
    assert get(c)["transactions"][0]["unit_price"] == "680.122"
    other = preview(c, raw.replace("均克价", "单价"))
    assert other["skipped"] == [2] and not other["errors"]
    assert preview(c, raw.replace("期初", "买入"))["errors"]
    assert preview(c, raw.replace("均克价", "每份成本"))["errors"]


def test_import_reconciles_old_rows_without_stored_price(c):
    post(c, dict(BUY, external_id="01"))
    plan = preview(c, CSV)
    assert plan["skipped"] == [2] and not plan["errors"]
    bad = preview(c, CSV.replace(",600,", ",601,"))
    assert bad["errors"] and "成交编号" in bad["errors"][0]


def test_etf_and_linked_fund_quantity_rules_apply_to_openings_and_trades(c):
    row = dict(
        kind="etf", code="518880", at=DATE + "1", quantity="1.25", unit_price="7"
    )
    for side in ("opening", "buy", "sell"):
        assert "整份" in post(c, dict(row, side=side), 422)["detail"]
    post(c, dict(row, side="opening", quantity="10.0"))
    post(c, dict(row, side="opening", kind="fund", code="000216", share="A"))
    assert {a["quantity"] for a in get(c)["assets"]} == {"10", "1.25"}
