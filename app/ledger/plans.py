"""Asset-specific plans. Only linked, active purchases contribute to spending."""

from collections import defaultdict
from decimal import Decimal as D, localcontext
import time

from app.local_store import next_public_id
from . import store
from .settlement import receipt
from .core import check, money, number, plain, replay, text, unit_cost
from app.monitoring.plan_alerts import trim_pending


def create(db, name, reference, batches, asset="gold"):
    from app.collectors.funds import price_for

    name = text(name, 40)
    check(name, "请填写计划名称")
    ref = (
        plain(number(reference, "初始参考价", 4))
        if asset == "gold"
        else price_for(asset, reference)
    )
    new = db.execute(
        "INSERT INTO plans(id,asset,name,reference,created,version) VALUES(?,?,?,?,?,?)",
        (
            next_public_id(db, "plans"),
            asset,
            name,
            ref,
            int(time.time()),
            store.version(db) + 1,
        ),
    ).lastrowid
    for ordinal, item in enumerate(batches, 1):
        target = (
            plain(number(item.target, f"第 {ordinal} 批目标价", 4))
            if asset == "gold"
            else price_for(asset, item.target)
        )
        budget = (
            money(number(item.budget, f"第 {ordinal} 批预算", 2))
            if item.budget is not None
            else None
        )
        db.execute(
            "INSERT INTO plan_batches(id,plan_id,ordinal,target,budget) VALUES(?,?,?,?,?)",
            (next_public_id(db, "plan_batches"), new, ordinal, target, budget),
        )
    return dict(id=new, version=store.bump(db))


def require_batch(db, key):
    row = db.execute(
        """SELECT b.*,p.asset,p.paused FROM plan_batches b
                        JOIN plans p ON b.plan_id=p.id WHERE b.id=?""",
        (key,),
    ).fetchone()
    check(row, "找不到该批次", 404)
    return row


def touch(db, plan_id):
    db.execute(
        "UPDATE plans SET version=? WHERE id=?", (store.version(db) + 1, plan_id)
    )


def link(db, key, trade_id):
    b = require_batch(db, key)
    trade = db.execute(
        "SELECT asset,side FROM ledger_entries WHERE id=? AND state='active'",
        (trade_id,),
    ).fetchone()
    check(
        trade and trade["asset"] == b["asset"] and trade["side"] == "buy",
        "只可关联同资产的有效买入流水",
        409,
    )
    check(not b["completion"], "该批已完成，请先核对成交记录", 409)
    added = db.execute("INSERT OR IGNORE INTO trade_links VALUES(?,?)", (trade_id, key))
    check(added.rowcount, "该流水已关联，请先解除原关联", 409)


def unlink(db, key, trade_id):
    row = db.execute(
        "DELETE FROM trade_links WHERE batch_id=? AND trade_id=?", (key, trade_id)
    )
    check(row.rowcount, "关联已变化，请刷新", 409)


def recalculate(db, entries):
    # Use the ledger's own fee-inclusive cash, including net-amount records.
    links = dict(db.execute("SELECT trade_id,batch_id FROM trade_links"))
    spent = defaultdict(lambda: D(0))
    for entry in entries:
        batch_id = links.get(entry["id"])
        if batch_id:
            spent[batch_id] += D(entry["cash"])
    changed = False
    for row in db.execute("SELECT * FROM plan_batches").fetchall():
        total = spent[row["id"]]
        reason = row["completion"]
        if reason != "manual":
            reason = "budget" if row["budget"] and total >= D(row["budget"]) else None
        if (money(total), reason) != (row["spent"], row["completion"]):
            db.execute(
                "UPDATE plan_batches SET spent=?,completion=? WHERE id=?",
                (money(total), reason, row["id"]),
            )
            touch(db, row["plan_id"])
            changed = True
    if changed:
        trim_pending(db)


def manual(db, key, enabled):
    row = require_batch(db, key)
    check(row["completion"] != "budget", "该批已按预算完成，请核对关联的成交", 409)
    db.execute(
        "UPDATE plan_batches SET completion=? WHERE id=?",
        ("manual" if enabled else None, key),
    )
    touch(db, row["plan_id"])
    trim_pending(db)
    return store.finish(db)


def pause(db, plan_id, enabled):
    changed = db.execute("UPDATE plans SET paused=? WHERE id=?", (enabled, plan_id))
    check(changed.rowcount, "找不到该计划", 404)
    touch(db, plan_id)
    trim_pending(db)
    return dict(version=store.bump(db))


def summary(plan):
    batches = plan["batches"]
    funded = [b for b in batches if b["budget"]]
    with localcontext() as ctx:
        ctx.prec = 54
        total = sum((D(b["budget"]) for b in funded), D(0))
        grams = sum((D(b["budget"]) / D(b["target"]) for b in funded), D(0))

        def add(rows, field):
            return money(sum((D(b[field]) for b in rows), D(0))) if rows else None

        plan.update(
            average=(
                money(total / grams)
                if plan["asset"] == "gold"
                else f"{total / grams:.4f}"
            )
            if grams
            else None,
            budget=money(total) if funded else None,
            remaining=add(funded, "remaining"),
            spent=add(batches, "spent"),
            overrun=add(funded, "overrun"),
            completed=sum(bool(b["completion"]) for b in batches),
            unbudgeted=len(batches) - len(funded),
        )


def list_plans(db):
    items = {
        p["id"]: dict(**p, batches=[])
        for p in db.execute("SELECT * FROM plans ORDER BY paused, id DESC")
    }
    if not items:
        return []
    links = defaultdict(list)
    for trade, batch in db.execute(
        "SELECT trade_id,batch_id FROM trade_links ORDER BY trade_id"
    ):
        links[batch].append(trade)
    batches = db.execute("""SELECT b.*,q.ts last_at,q.price last_price FROM plan_batches b
        LEFT JOIN quotes q ON q.id=b.last_quote ORDER BY b.plan_id,b.ordinal""")
    for row in batches:
        b = dict(row)
        b["trades"] = links[b["id"]]
        b["hit"] = bool(b["hit"])
        delta = D(b["budget"]) - D(b["spent"]) if b["budget"] else None
        b["remaining"] = (
            money(max(delta, D(0)) if not b["completion"] else D(0))
            if delta is not None
            else None
        )
        b["overrun"] = money(max(-delta, D(0))) if delta is not None else None
        items[b["plan_id"]]["batches"].append(b)
    for plan in items.values():
        summary(plan)
    return list(items.values())


def markers(db):
    entries = [e for e in store.active(db) if e["key"] == "gold"]
    holding = replay(entries).get("gold")
    trades = []
    for e in entries:
        if e["side"] == "opening":
            continue
        amount = receipt(e).gross
        trades.append(
            dict(
                id=e["id"],
                at=e["at"],
                side=e["side"],
                price=unit_cost(amount, D(e["quantity"])),
            )
        )
    targets = [
        dict(r)
        for r in db.execute("""SELECT p.name,p.id,b.ordinal,b.target
        FROM plans p JOIN plan_batches b ON b.plan_id=p.id
        WHERE p.asset='gold' AND NOT p.paused AND b.completion IS NULL ORDER BY p.id,b.ordinal""")
    ]
    return dict(
        trades=trades,
        targets=targets,
        average=unit_cost(holding.cost, holding.quantity) if holding else None,
    )
