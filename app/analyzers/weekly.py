"""Retrospective Beijing weeks. Recompute from the corrected journal, never current balances."""

import json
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


def paired_spread(db, start, stop):
    # Keep only the latest simultaneous domestic/conversion pair. Stale closes
    # must not be compared against overnight FX ticks.
    last = {}
    result = None
    for row in db.execute(
        """SELECT symbol,ts,price FROM quotes WHERE symbol IN (?,?)
          AND ts>=? AND ts<? AND received<? AND quality='ok' ORDER BY ts,id""",
        (DOM, CNY, midnight(start), stop, stop),
    ):
        last[row["symbol"]] = row
        if len(last) == 2:
            a, b = last[DOM], last[CNY]
            if abs(a["ts"] - b["ts"]) <= 120:
                result = dict(
                    domestic=a["price"],
                    converted=b["price"],
                    at=row["ts"],
                    gap=abs(a["ts"] - b["ts"]),
                    value=round(a["price"] - b["price"], 4),
                )
    return result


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
    key = h.asset["key"]
    if h.asset["kind"] in ("gold", "jewelry"):
        row = db.execute(
            "SELECT day,close FROM daily_bars WHERE day<=? ORDER BY day DESC LIMIT 1",
            (str(end),),
        ).fetchone()
        source = "上金所收盘"
    else:
        manual = db.execute(
            "SELECT data FROM ledger_quotes WHERE asset=? AND revoked IS NULL AND at<? ORDER BY at DESC,id DESC LIMIT 1",
            (key, str(end + ONE)),
        ).fetchone()
        if manual:
            q = json.loads(manual[0])
            return q["price"], q["at"][:10], "手动"
        if h.asset["kind"] == "fund":
            row = db.execute(
                """SELECT day,price FROM fund_nav_versions WHERE asset=? AND day<=?
                AND known_at<? AND received<? ORDER BY day DESC,revision DESC LIMIT 1""",
                (key, str(end), stop, stop),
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
    if row and (end - date.fromisoformat(row[0])).days <= 7:
        return str(row[1]), row[0], source
    return None, None, None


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
