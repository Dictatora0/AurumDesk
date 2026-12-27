"""One projection for the dashboard, the planner and manual allocations."""

from collections import defaultdict
from decimal import Decimal as D
import json
import time

from . import plans, store
from .core import check, money, replay, when

ZERO = D(0)


def cash(entry):
    if entry["basis"] == "net":
        return D(entry["amount"])
    sign = 1 if entry["side"] == "buy" else -1
    return D(entry["amount"]) + sign * D(entry["fee"])


def candidates(order, entries, used):
    return [
        e
        for e in entries
        if e["side"] == "buy"
        and e["key"] == order["asset"]
        and e["channel"] == order["channel"]
        and e["at"] >= order["at"]
        and e.get("id") not in used
    ]


def pending_matches(db, entries):
    used = {
        r[0]
        for r in db.execute(
            "SELECT trade_id FROM fund_orders WHERE trade_id IS NOT NULL"
        )
    }
    return [
        dict(
            order_id=o["id"],
            trade_id=e.get("id"),
            line=e.get("line"),
            application=o["amount"],
            cash=money(cash(e)),
            at=e["at"],
            channel=o["channel"],
            asset=o["asset"],
            external_id=e["external_id"],
        )
        for o in db.execute("SELECT * FROM fund_orders WHERE status='pending'")
        for e in candidates(o, entries, used)
    ]


def match_order(db, order_id, trade_id, accept_difference=False, link=True):
    order = db.execute(
        "SELECT * FROM fund_orders WHERE id=? AND status='pending'", (order_id,)
    ).fetchone()
    trade = db.execute(
        "SELECT data FROM ledger_entries WHERE id=? AND state='active'", (trade_id,)
    ).fetchone()
    check(order and trade, "请核对申购和成交状态", 409)
    entry = json.loads(trade["data"])
    check(
        candidates(order, [entry], set()), "资产、份额类别、渠道或成交时间不匹配", 409
    )
    check(
        not db.execute(
            "SELECT 1 FROM fund_orders WHERE trade_id=?", (trade_id,)
        ).fetchone(),
        "这笔成交已用于其他申购",
        409,
    )
    check(
        accept_difference or cash(entry) == D(order["amount"]),
        "实付和预留不同，请核实差额",
        409,
    )
    batch = order["batch_id"]
    current = db.execute(
        "SELECT batch_id FROM trade_links WHERE trade_id=?", (trade_id,)
    ).fetchone()
    if current and batch:
        check(current[0] == batch, "该成交归属其他批次，请先核对", 409)
    elif batch and link:
        plans.link(db, batch, trade_id)
    db.execute(
        "UPDATE fund_orders SET trade_id=?,status='confirmed',updated=? WHERE id=?",
        (trade_id, int(time.time()), order_id),
    )


def returns(db):
    return [
        dict(r) for r in db.execute("SELECT * FROM budget_returns ORDER BY id DESC")
    ]


def record_return(db, period_id, trade_id, sequence, amount, reason):
    db.execute(
        """INSERT INTO budget_returns(period_id,trade_id,sequence,amount,reason,created)
        VALUES(?,?,?,?,?,?)""",
        (period_id, trade_id, sequence, money(amount), reason, int(time.time())),
    )


def first_period_start(db):
    return db.execute("SELECT min(at) FROM budget_periods").fetchone()[0]


def eligible_sale(entry, first):
    return entry["side"] == "sell" and (first is None or entry["at"] >= first)


def reconcile_returns(db, sequence, original):
    """Clamp previously approved credits, newest period first. Never re-credit on a later increase."""
    rows = db.execute(
        "SELECT * FROM budget_returns WHERE sequence=? ORDER BY period_id DESC",
        (sequence,),
    ).fetchall()
    if not rows:
        return
    current = db.execute(
        """SELECT id,data FROM ledger_entries
        WHERE sequence=? AND state='active' AND side='sell'""",
        (sequence,),
    ).fetchone()
    sale = json.loads(current["data"]) if current else None
    if sale and eligible_sale(sale, first_period_start(db)):
        proceeds = cash(sale)
        reason = "更正冲回"
    else:
        proceeds = ZERO
        reason = "卖出更正至首个预算周期前，冲回回补" if sale else "撤销冲回"
    by_period = defaultdict(D)
    for row in rows:
        by_period[row["period_id"]] += D(row["amount"])
    excess = sum(by_period.values()) - proceeds
    for period, total in by_period.items():
        if excess <= 0:
            break
        remove = min(excess, total)
        if remove:
            record_return(
                db,
                period,
                current["id"] if current else original,
                sequence,
                -remove,
                reason,
            )
            excess -= remove


def period_basis(db, entries, start, history):
    first = first_period_start(db) or start
    prior_buys = sum(
        (
            D(e["cash"])
            for e in entries
            if e["side"] == "buy" and first <= e["at"] < start
        ),
        ZERO,
    )
    previous = {
        r[0] for r in db.execute("SELECT id FROM budget_periods WHERE at<?", (start,))
    }
    return (
        sum((D(r["amount"]) for r in history if r["period_id"] in previous), ZERO)
        - prior_buys
    )


def start_period(db, at, initial):
    start = when(at)
    last = db.execute(
        "SELECT * FROM budget_periods ORDER BY id DESC LIMIT 1"
    ).fetchone()
    check(not last or start > last["at"], "新周期须晚于上一周期的开始时间", 409)
    entries = store.active(db)
    replay(entries)
    baseline = period_basis(db, entries, start, returns(db))
    db.execute(
        """INSERT INTO budget_periods(at,initial,prior_net,created) VALUES(?,?,?,?)""",
        (start, money(initial), money(baseline), int(time.time())),
    )


def summary(db, entries=None):
    if entries is None:
        entries = store.active(db)
        replay(entries)
    period = db.execute(
        "SELECT * FROM budget_periods ORDER BY id DESC LIMIT 1"
    ).fetchone()
    pid = period["id"] if period else None
    history = returns(db)
    changes = [dict(r) for r in db.execute("SELECT * FROM budget_changes ORDER BY id")]
    adjustments = sum(
        (D(c["amount"]) for c in changes if c["period_id"] == pid and not c["plan_id"]),
        ZERO,
    )
    caps = {
        c["plan_id"]: D(c["amount"])
        for c in changes
        if c["plan_id"] and not c["batch_id"]
    }
    credited = defaultdict(D)
    active_credit = defaultdict(D)
    for r in history:
        credited[r["sequence"]] += D(r["amount"])
        if r["period_id"] == pid:
            active_credit[r["sequence"]] += D(r["amount"])
    buys = []
    sales = []
    first = first_period_start(db)
    for e in entries:
        if e["side"] == "buy" and period and e["at"] >= period["at"]:
            buys.append({k: e[k] for k in ("id", "name", "channel", "at", "cash")})
        if eligible_sale(e, first):
            applied = credited[e["sequence"]]
            sales.append(
                dict(
                    id=e["id"],
                    sequence=e["sequence"],
                    at=e["at"],
                    channel=e["channel"],
                    asset=e["name"],
                    cash=e["cash"],
                    applied=money(applied),
                    reversible=money(active_credit[e["sequence"]]),
                    remaining=money(D(e["cash"]) - applied),
                )
            )
    pending = [
        dict(r) for r in db.execute("SELECT * FROM fund_orders WHERE status='pending'")
    ]
    conflicts = pending_matches(db, entries)
    reserved = sum((D(r["amount"]) for r in pending), ZERO)
    held = defaultdict(D)
    for r in pending:
        held[r["batch_id"]] += D(r["amount"])
    spent = sum((D(b["cash"]) for b in buys), ZERO)
    refill = sum(active_credit.values(), ZERO)
    balance = (
        D(period["initial"]) + adjustments + refill - spent - reserved
        if period
        else None
    )
    delta = (
        (period_basis(db, entries, period["at"], history) - D(period["prior_net"]))
        if period
        else ZERO
    )
    groups = []
    batches = []
    for p in plans.list_plans(db):
        cap = caps.get(p["id"])
        hold = sum((held[b["id"]] for b in p["batches"]), ZERO)
        left = cap - D(p["spent"]) - hold if cap is not None else None
        groups.append(
            dict(
                id=p["id"],
                name=p["name"],
                limit=money(cap),
                spent=p["spent"],
                reserved=money(hold),
                balance=money(left),
                paused=bool(p["paused"]),
            )
        )
        for b in p["batches"]:
            booked = held[b["id"]]
            room = D(b["budget"]) - D(b["spent"]) - booked if b["budget"] else None
            reason = next(
                (
                    msg
                    for flag, msg in [
                        (not period, "尚未设置总预算"),
                        (delta, "上期差额待核对"),
                        (conflicts, "申购与成交待核对"),
                        (p["paused"], "计划已暂停"),
                        (b["completion"], "已完成"),
                        (left is None, "缺计划上限"),
                        (room is None, "缺批次上限"),
                    ]
                    if flag
                ),
                None,
            )
            available = ZERO if reason else max(ZERO, min(balance, left, room))
            batches.append(
                dict(
                    id=b["id"],
                    plan_id=p["id"],
                    ordinal=b["ordinal"],
                    asset=p["asset"],
                    name=p["name"],
                    target=b["target"],
                    limit=b["budget"],
                    spent=b["spent"],
                    reserved=money(booked),
                    balance=money(room),
                    available=money(available),
                    reason=reason or ("额度不足" if not available else None),
                )
            )
    return dict(
        version=store.version(db),
        period=dict(period) if period else None,
        balance=money(balance),
        spent=money(spent),
        reserved=money(reserved),
        adjustments=money(adjustments),
        replenished=money(refill),
        prior_delta=money(delta),
        plans=groups,
        batches=batches,
        buys=buys[::-1],
        sales=sales[::-1],
        history=history,
        pending=pending,
        changes=changes[::-1],
        conflicts=conflicts,
    )
