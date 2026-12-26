"""One durable transition per plan and newly accepted instrument price."""

from collections import defaultdict
from decimal import Decimal

from .events import quiet_period, queue
from app.collectors.funds import instrument, price_for


def body(price, batches, asset="gold"):
    parts = [f"第{b['ordinal']}批 {b['target']}" for b in batches]
    if asset != "gold":
        return (
            f"{instrument(asset).label} {price_for(asset, str(price))} 元/份 · "
            + "、".join(parts)
            + " 元/份"
        )
    return f"Au99.99 {price:.2f} 元/克 · " + "、".join(parts) + " 元/克"


def evaluate_plans(db, q, now, asset="gold"):
    hits = defaultdict(list)
    price = Decimal(str(q["price"]))
    for row in db.execute(
        """SELECT b.*,p.name FROM plan_batches b
        JOIN plans p ON p.id=b.plan_id
        WHERE NOT p.paused AND p.asset=? AND b.completion IS NULL
        ORDER BY b.plan_id,b.ordinal""",
        (asset,),
    ).fetchall():
        hit = price <= Decimal(row["target"])
        db.execute(
            "UPDATE plan_batches SET hit=?,last_quote=? WHERE id=?",
            (hit, q["id"], row["id"]),
        )
        if hit and not row["hit"]:
            hits[row["plan_id"]].append(row)
    if not hits:
        return
    night = quiet_period(db, now)
    for plan_id, batches in hits.items():
        name = batches[0]["name"]
        message = body(price, batches, asset)
        job = None if night else queue(db, now, "分批到价 · " + name, message)
        event = db.execute(
            """INSERT INTO alert_events(at,rule,quote_id,contract,level,value,message,reason,night,notification)
            VALUES(?,?,?,'',1,?,?,?,?,?)""",
            (
                now,
                f"plan:{plan_id}",
                q["id"],
                q["price"],
                name + " · " + message,
                "quiet" if night else "send",
                night,
                job,
            ),
        ).lastrowid
        db.executemany(
            "INSERT INTO plan_hits VALUES(?,?)", [(event, b["id"]) for b in batches]
        )


def trim_pending(db):
    """A purchase or pause can happen between detection and native delivery."""
    for job, event, price in db.execute("""SELECT o.id,e.id,e.value FROM outbox o
        JOIN alert_events e ON e.notification=o.id
        WHERE o.status='pending' AND e.rule LIKE 'plan:%'""").fetchall():
        rows = db.execute(
            """SELECT b.ordinal,b.target,p.asset FROM plan_hits h
            JOIN plan_batches b ON b.id=h.batch_id JOIN plans p ON p.id=b.plan_id
            WHERE h.event_id=? AND b.completion IS NULL AND NOT p.paused
            ORDER BY b.ordinal""",
            (event,),
        ).fetchall()
        if rows:
            db.execute(
                "UPDATE outbox SET body=? WHERE id=?",
                (body(price, rows, rows[0]["asset"]), job),
            )
        else:
            db.execute(
                "UPDATE outbox SET status='expired',detail='批次已完成或暂停' WHERE id=?",
                (job,),
            )
