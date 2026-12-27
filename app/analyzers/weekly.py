"""Retrospective Beijing weeks. Recompute from the corrected journal, never current balances."""

from datetime import datetime, timedelta, date
from decimal import Decimal as D, localcontext

from app.collectors.markets import DOM, CNY, SH
from app.ledger import store
from app.ledger.core import money, replay, plain
from app.ledger.valuation import grams
from app.trading_calendar import closure

ONE = timedelta(days=1)


def midnight(d):
    return int(datetime.combine(d, datetime.min.time(), SH).timestamp())


def recent_pairs(db, begin, stop):
    """Keep only the last two completed observations, grouped by receipt second."""
    from itertools import groupby
    from collections import deque
    from app.market import comparable_spread
    from app.collectors.markets import FX, SPOT, SKEW

    last = {}
    pairs = deque(maxlen=2)
    rows = db.execute(
        """SELECT * FROM quotes WHERE symbol IN (?,?,?,?)
          AND ts>=? AND ts<? AND received<? AND quality='ok' ORDER BY received,id""",
        (DOM, CNY, SPOT, FX, begin - SKEW, stop, stop),
    )
    for received, group in groupby(rows, key=lambda r: r["received"]):
        batch = {row["symbol"]: row for row in group}
        last.update(batch)
        if not (DOM in batch or CNY in batch) or len(last) != 4:
            continue
        if min(last[DOM]["ts"], last[CNY]["ts"]) < begin:
            continue
        pair = comparable_spread(last[DOM], last[SPOT], last[FX], last[CNY], received)
        if pair:
            pairs.append(
                dict(
                    pair,
                    spot=last[SPOT]["price"],
                    fx=last[FX]["price"],
                    received=received,
                )
            )
    return pairs


def paired_spread(db, start, stop):
    pairs = recent_pairs(db, midnight(start), stop)
    return dict(pairs[-1], value=round(pairs[-1]["value"], 4)) if pairs else None


def spread_change(db, markets, now):
    from app.collectors.markets import FX, SPOT

    items = markets["items"]
    anchor = items[DOM].get("ts", now)
    pairs = recent_pairs(db, anchor - 3600, min(now + 1, anchor + 121))
    current = previous = delta = None
    if (
        pairs
        and markets["spread"] is not None
        and all(
            pairs[-1][field] == items[key].get("id")
            for key, field in ((DOM, "domestic_id"), (SPOT, "spot_id"), (FX, "fx_id"))
        )
    ):
        current = pairs.pop()
    if pairs:
        previous = pairs.pop()
    if previous and current:
        delta = {
            key: current[key] - previous[key]
            for key in ("spot", "fx", "domestic", "converted")
        }
        delta["spread"] = current["value"] - previous["value"]
    return dict(current=current, previous=previous, delta=delta)


def historical_coverage(db, end):
    present = {
        date.fromisoformat(r[0])
        for r in db.execute("SELECT day FROM daily_bars WHERE day<=?", (str(end),))
    }
    if not present:
        return None
    first, last = min(present), max(present)
    expected = covered = unknown = 0
    for i in range((last - first).days + 1):
        d = first + i * ONE
        closed = closure(d)
        if closed is None:
            unknown += 1
        elif not closed:
            expected += 1
            covered += int(d in present)
    return dict(
        first=str(first),
        last=str(last),
        count=len(present),
        expected=expected,
        covered=covered,
        unknown=unknown,
        coverage=round(covered * 100 / expected, 2) if expected else None,
    )


def market(db, start, end, now):
    stop = min(now + 1, midnight(end + ONE))
    bars = [
        dict(r)
        for r in db.execute(
            "SELECT day,open,high,low,close FROM daily_bars WHERE day BETWEEN ? AND ? ORDER BY day",
            (str(start), str(end)),
        )
    ]
    days = [start + i * ONE for i in range((end - start).days + 1)]
    present = {b["day"] for b in bars}
    expected = [str(d) for d in days if closure(d) is False]
    missing = [d for d in expected if d not in present]
    covered = len(expected) - len(missing)
    prior = start - ONE
    while closure(prior):
        prior -= ONE
    base = db.execute(
        "SELECT day,close FROM daily_bars WHERE day=?", (str(prior),)
    ).fetchone()
    last = bars[-1]["close"] if bars else None
    return dict(
        start=str(start),
        end=str(end),
        bars=bars,
        last=last,
        previous=base["close"] if base else None,
        previous_day=str(prior),
        change=round((last / base["close"] - 1) * 100, 3) if last and base else None,
        expected=len(expected),
        covered=covered,
        missing=missing,
        coverage=round(100 * covered / len(expected), 1) if expected else None,
        unknown=[str(d) for d in days if closure(d) is None],
        spread=paired_spread(db, start, stop),
        history=historical_coverage(db, end),
    )


def mark(db, h, end, stop):
    from app.ledger.performance import historical_price

    return historical_price(db, h.asset["key"], end, stop)


def plans(db, entries, start):
    links = {
        r["trade_id"]: r
        for r in db.execute("""SELECT l.trade_id,b.id,b.ordinal,b.target,b.budget,p.name,p.version
        FROM trade_links l JOIN plan_batches b ON b.id=l.batch_id JOIN plans p ON p.id=b.plan_id""")
    }
    batches = {}
    for e in entries:
        b = links.get(e["id"])
        if not b:
            continue
        item = batches.setdefault(
            b["id"],
            dict(
                name=b["name"],
                ordinal=b["ordinal"],
                version=b["version"],
                target=b["target"],
                budget=b["budget"],
                spent=D(0),
                week=D(0),
                deviation=D(0),
                unit=e["unit"],
                qty=D(0),
            ),
        )
        paid = D(e["cash"])
        item["spent"] += paid
        if e["at"][:10] >= str(start):
            q = D(e["quantity"])
            item["week"] += paid
            item["qty"] += q
            item["deviation"] += paid - D(e["fee"]) - q * D(b["target"])
    result = []
    for item in batches.values():
        q = item.pop("qty")
        if not q:
            continue
        item["average"] = plain(
            (D(item["target"]) + item["deviation"] / q).quantize(D("0.0001"))
        )
        for k in ("spent", "week", "deviation"):
            item[k] = money(item[k])
        result.append(item)
    return result


def total(rows, key):
    vals = [e[key] for e in rows]
    return money(sum(map(D, vals), D(0))) if None not in vals else None


def personal(db, start, end, now):
    entries = [e for e in store.active(db) if e["at"][:10] <= str(end)]
    positions = replay(entries)
    week = [e for e in entries if e["at"][:10] >= str(start)]
    assets = []
    with localcontext() as ctx:
        ctx.prec = 54
        for h in positions.values():
            if not h.quantity:
                continue
            price, at, source = mark(db, h, end, min(now + 1, midnight(end + ONE)))
            n = h.quantity if h.asset["kind"] in ("fund", "etf") else grams(h)
            value = D(price) * n if price else None
            gain = value - h.cost if value is not None and h.cost is not None else None
            assets.append(
                dict(
                    name=h.asset["name"],
                    quantity=plain(h.quantity),
                    unit=h.asset["unit"],
                    value=money(value),
                    cost=money(h.cost),
                    unrealized=money(gain),
                    price=price,
                    at=at,
                    source=source,
                )
            )
        return dict(
            assets=assets,
            marked=sum(a["price"] is not None for a in assets),
            cost=total(assets, "cost"),
            value=total(assets, "value"),
            unrealized=total(assets, "unrealized"),
            realized=total([e for e in week if e["side"] == "sell"], "profit"),
            fees=total(week, "fee"),
            buys=total([e for e in week if e["side"] == "buy"], "cash"),
            sells=total([e for e in week if e["side"] == "sell"], "cash"),
            plans=plans(db, entries, start),
            version=store.version(db),
            entries=[
                {
                    k: e[k]
                    for k in (
                        "id",
                        "at",
                        "name",
                        "side",
                        "quantity",
                        "unit",
                        "cash",
                        "fee",
                        "profit",
                        "transferred",
                        "remaining_cost",
                    )
                }
                for e in week
            ],
        )
