"""Individual reference values and alternate liquidation scenarios. Amounts in CNY."""

import json
import time
from datetime import datetime
from decimal import Decimal as D, localcontext
from app.collectors.markets import DOM, SH
from app.market import snapshot
from .core import number, when, check, text, money, plain, unit_cost, replay
from . import store, projection


def benchmark(db):
    q = snapshot(db)["items"][DOM]
    if q["state"] == "live":
        return dict(
            price=str(q["price"]),
            at=datetime.fromtimestamp(q["ts"], SH).strftime("%Y-%m-%d %H:%M:%S"),
            source=q["source"],
            live=True,
        )
    row = db.execute(
        "SELECT day,close FROM daily_bars WHERE day<=? ORDER BY day DESC LIMIT 1",
        (str(datetime.now(SH).date()),),
    ).fetchone()
    if row:
        return dict(
            price=str(row["close"]),
            at=row["day"],
            source="上金所 Au99.99 收盘价",
            live=False,
        )
    return None


def set_quote(db, key, mode, price, at, source, fee, included):
    h = replay(store.active(db)).get(key)
    check(h and h.quantity, "请先登记持仓", 409)
    kind = h.asset["kind"]
    allowed = {
        "jewelry": ("gram", "piece"),
        "gold": ("gram",),
        "etf": ("share",),
        "fund": ("share",),
    }
    check(mode in allowed[kind], "报价口径与持仓不符")
    p = number(price, "报价")
    f = number(fee, "扣费", 2, True)
    check(
        not f or (not included and mode != "share"), "含费报价和基金参考价不能另扣费用"
    )
    check(text(source), "请填写报价来源")
    moment = when(at)
    latest = db.execute(
        "SELECT max(at) FROM ledger_quotes WHERE asset=? AND revoked IS NULL", (key,)
    ).fetchone()[0]
    check(
        not latest or moment >= latest, "已有更新的报价，请检查时间或先清除旧报价", 409
    )
    if mode != "share":
        check(moment >= h.last_trade, "回收报价时间不能早于最近一笔交易")
        check(p * (D(1) if mode == "piece" else grams(h)) >= f, "费用超过预计回收总额")
    record = dict(
        price=plain(p),
        mode=mode,
        fee=money(f),
        included=included,
        at=moment,
        source=text(source),
        last_id=h.last_id,
        quantity=plain(h.quantity),
    )
    db.execute(
        "INSERT INTO ledger_quotes(asset,at,data,created) VALUES(?,?,?,?)",
        (key, moment, json.dumps(record, ensure_ascii=False), int(time.time())),
    )
    return {"version": store.bump(db)}


def grams(h):
    if h.asset["kind"] == "jewelry":
        return h.quantity * D(h.asset["weight"]) * D(h.asset["purity"]) / 100
    return h.quantity


def asset(h, quote, reference):
    row = h.asset
    fund = row["kind"] in ("etf", "fund")
    units = h.quantity if fund else grams(h)
    ref = quote if fund else reference
    mark = D(ref["price"]) * units if ref else None
    cash = None
    valid = bool(
        quote
        and (
            fund
            or (quote["last_id"] == h.last_id and D(quote["quantity"]) == h.quantity)
        )
    )
    if not fund and valid:
        cash = D(quote["price"]) * (D(1) if quote["mode"] == "piece" else units) - D(
            quote["fee"]
        )

    def gain(value):
        return (
            money(value - h.cost) if value is not None and h.cost is not None else None
        )

    return dict(
        key=row["key"],
        kind=row["kind"],
        name=row["name"],
        unit=row["unit"],
        fine_grams=plain(units) if not fund else None,
        quantity=plain(h.quantity),
        cost=money(h.cost),
        average=unit_cost(h.cost, h.quantity),
        realized=money(h.realized),
        fees=money(h.fees),
        reference=money(mark),
        liquidation=money(cash),
        unrealized=gain(mark),
        net_gain=gain(cash),
        quote=quote,
        quote_valid=valid,
        last_trade=h.last_trade,
        details={
            k: row[k]
            for k in ("code", "share", "weight", "purity", "item", "craft")
            if k in row
        },
    )


def portfolio(
    db, *, book=None, asset_key=None, side=None, offset=0, limit=30, channel=None
):
    book = book or projection.read(db)
    holdings = book.holdings
    page = projection.transaction_page(book, asset_key, side, offset, limit, channel)
    ref = benchmark(db)
    quotes = {}
    for r in db.execute(
        "SELECT * FROM ledger_quotes WHERE revoked IS NULL ORDER BY at,id"
    ):
        quotes[r["asset"]] = {**json.loads(r["data"]), "id": r["id"]}
    from app.funds import overview

    funds = overview(db)
    for row in funds["items"]:
        if row["enabled"] and row["quote"] and not row["stale"]:
            quotes.setdefault(row["key"], row["quote"])
    with localcontext() as ctx:
        ctx.prec = 54
        assets = [asset(h, quotes.get(key), ref) for key, h in holdings.items()]
        if not store.account_mode(db):
            for a in assets:
                if a["kind"] == "gold":
                    products = {
                        (e.get("form"), e["channel"])
                        for e in book.entries
                        if e["kind"] == "gold"
                    }
                    if len(products) == 1:
                        form, channel = products.pop()
                        if form in ("bank", "online"):
                            a["single_channel"] = dict(form=form, channel=channel)
        held = [a for a in assets if D(a["quantity"]) > 0]
        physical = [a for a in held if a["kind"] in ("gold", "jewelry")]

        def total(items, field):
            values = [D(a[field]) for a in items if a[field] is not None]
            return money(sum(values, D(0))) if values or not items else None

        def missing(items, field):
            return sum(a[field] is None for a in items)

        totals = dict(
            reference=total(held, "reference"),
            unpriced=missing(held, "reference"),
            count=len(held),
            unrealized=total(held, "unrealized"),
            no_profit=missing(held, "unrealized"),
            cost=total(held, "cost"),
            unknown_cost=missing(held, "cost"),
            realized=total(assets, "realized"),
            unknown_realized=missing(assets, "realized"),
            liquidation=total(physical, "liquidation"),
            no_buyback=missing(physical, "liquidation"),
            fees=total(assets, "fees"),
        )
    return dict(
        version=store.version(db),
        assets=assets,
        funds=funds,
        totals=totals,
        benchmark=ref,
        transactions=page["items"],
        total=page["total"],
        offset=page["offset"],
        accounts=book.accounts(),
        account_mode=store.account_mode(db),
        openings={key: h.opening_id for key, h in holdings.items() if h.opening_id},
        audit_total=db.execute(
            "SELECT count(*) FROM ledger_entries WHERE state!='active'"
        ).fetchone()[0],
        audit=store.audit(db),
        legacy=None if store.gold_enabled(db) else store.previous_position(db),
        imports=[
            dict(r)
            for r in db.execute(
                "SELECT token,filename,confirmed FROM ledger_imports WHERE confirmed IS NOT NULL ORDER BY confirmed DESC"
            )
        ],
    )
