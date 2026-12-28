"""Beijing-day returns with explicit prices, cash flows and coverage."""

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal as D, localcontext
import json

from app.collectors.markets import DOM, SH
from app.market import snapshot
from . import store
from .core import money, plain, replay
from .valuation import grams


def historical_price(db, key, day, stop):
    """Latest price observable strictly before stop. Preserve replaced values."""
    if key == "gold" or key.startswith("jewelry:"):
        row = db.execute(
            """SELECT day,close FROM (
                SELECT day,close,available,revision FROM daily_bars UNION ALL
                SELECT day,close,available,revision FROM bar_revisions
            ) WHERE day<=? AND available<? ORDER BY day DESC,revision DESC LIMIT 1""",
            (str(day), stop),
        ).fetchone()
        source = "上金所收盘"
    else:
        manual = db.execute(
            """SELECT data FROM ledger_quotes WHERE asset=? AND at<?
            AND created<? AND (revoked IS NULL OR revoked>=?) ORDER BY at DESC,id DESC LIMIT 1""",
            (key, datetime.fromtimestamp(stop, SH).isoformat(" "), stop, stop),
        ).fetchone()
        if manual:
            q = json.loads(manual[0])
            return q["price"], q["at"][:10], "手动"
        if key.startswith("fund:"):
            row = db.execute(
                """SELECT day,price FROM fund_nav_versions WHERE asset=? AND day<=?
                AND known_at<? AND received<? ORDER BY day DESC,revision DESC LIMIT 1""",
                (key, str(day), stop, stop),
            ).fetchone()
            source = "单位净值"
        else:
            row = db.execute(
                """SELECT ts,price FROM quotes WHERE symbol=? AND ts<? AND received<?
                AND quality IN ('ok','close') ORDER BY ts DESC,id DESC LIMIT 1""",
                (key, stop, stop),
            ).fetchone()
            source = "场内价"
            if row:
                row = (str(datetime.fromtimestamp(row[0], SH).date()), row[1])
    if row and (day - datetime.fromisoformat(row[0]).date()).days <= 7:
        return str(row[1]), row[0], source
    return None, None, None


def channel_balances(entries, key):
    balances = defaultdict(D)
    valid = True
    quantity = D(0)
    for e in entries:
        if e["key"] != key:
            continue
        channel = e["channel"] or "未分配"
        delta = D(e["quantity"]) * (-1 if e["side"] == "sell" else 1)
        quantity += delta
        balances[channel] += delta
        valid &= balances[channel] >= 0
        if not quantity:
            balances.clear()
            valid = True
    return {name: plain(q) for name, q in balances.items() if q} if valid else None


def gold_details(entries, *, limit=None):
    balances = channel_balances(entries, "gold")
    lots = []
    for e in reversed(entries):
        if e["key"] == "gold" and e.get("form"):
            lots.append(
                {
                    k: e[k]
                    for k in (
                        "id",
                        "at",
                        "channel",
                        "form",
                        "pieces",
                        "purity",
                        "quantity",
                        "premium",
                        "side",
                    )
                    if k in e
                }
            )
            if limit and len(lots) >= limit:
                break
    lots.reverse()
    return dict(
        channels=balances or {},
        unallocated=balances is None or bool(balances.get("未分配")),
        lots=lots,
    )


def report(db, at, *, markets=None, entries=None, book=None):
    with localcontext() as ctx:
        ctx.prec = 54
        return _report(db, at, markets or snapshot(db, at), entries, book)


def _report(db, at, markets, entries, book):
    clock = datetime.fromtimestamp(at, SH)
    day = clock.date()
    start = clock.replace(hour=0, minute=0, second=0)
    at_str = clock.isoformat(" ", timespec="seconds")
    if book is not None and (not book.entries or book.entries[-1]["at"] <= at_str):
        data, holdings = book.entries, book.holdings
        prior = book.before_day(str(day))
    else:
        data = [
            e
            for e in (store.active(db) if entries is None else entries)
            if e["at"] <= at_str
        ]
        prior = replay([e for e in data if e["at"][:10] < str(day)])
        holdings = replay(data)
    flows = defaultdict(list)
    for e in reversed(data):
        if e["at"][:10] != str(day):
            break
        flows[e["key"]].append(e)
    for group in flows.values():
        group.reverse()
    spot = markets["items"][DOM]
    items = []
    changes = []
    for key, h in holdings.items():
        if not h.quantity and not flows[key]:
            continue
        old = grams(prior[key]) if key in prior else D(0)
        qty = grams(h)
        base, base_day, _ = historical_price(
            db, key, day - timedelta(days=1), int(start.timestamp())
        )
        if h.asset["kind"] in ("gold", "jewelry") and spot["state"] == "live":
            price, date, source = str(spot["price"]), str(day), spot["source"]
        else:
            price, date, source = historical_price(db, key, day, at + 1)
        paused = (
            h.asset["kind"] in ("etf", "fund")
            and source != "手动"
            and db.execute(
                "SELECT 1 FROM fund_feeds WHERE asset=? AND enabled=0", (key,)
            ).fetchone()
        )
        if paused:
            price = date = source = None
        previous = D(0) if not old else D(base) * old if base else None
        current = D(0) if not qty else D(price) * qty if price else None
        buys = sum((D(e["cash"]) for e in flows[key] if e["side"] == "buy"), D(0))
        sells = sum((D(e["cash"]) for e in flows[key] if e["side"] == "sell"), D(0))
        reason = None
        if any(e["side"] == "opening" for e in flows[key]):
            reason = "今日录入期初，未计收益"
        elif current is None:
            reason = "自动采集已暂停" if paused else "缺少当前报价"
        elif previous is None:
            reason = "缺少前日基准"
        elif qty and date != str(day):
            reason = "等待今日净值" if h.asset["kind"] == "fund" else "仅有往日参考价"
        if not reason:
            changes.append(D(money(current - previous + sells - buys)))
        items.append(
            dict(
                key=key,
                name=h.asset["name"],
                unit=h.asset["unit"],
                kind=h.asset["kind"],
                quantity=plain(h.quantity),
                cost=money(h.cost),
                base_day=base_day,
                base_price=base,
                price=price,
                price_day=date,
                source=source,
                previous=money(previous),
                current=money(current),
                buys=money(buys),
                sells=money(sells),
                change=money(changes[-1]) if not reason else None,
                reason=reason,
                flows=[e["id"] for e in flows[key][-30:]],
                flow_count=len(flows[key]),
                **(gold_details(data, limit=30) if key == "gold" else {}),
            )
        )
    valued = [D(a["current"]) for a in items if a["current"] is not None]
    return dict(
        day=str(day),
        items=items,
        value=money(sum(valued)) if valued else None,
        unpriced=len(items) - len(valued),
        total=money(sum(changes)) if changes else None,
        coverage=dict(count=len(changes), total=len(items)),
    )
