"""One durable transition per plan and newly accepted instrument price."""

import json
from collections import defaultdict
from decimal import Decimal

from app.collectors.funds import instrument, price_for
from app.local_store import next_public_id

from .events import queue, quiet_period
from .notifications import trim_pending as trim_pending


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
        """SELECT b.*,p.name,p.version,p.monitor_version FROM plan_batches b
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
        job = None if night else queue(db, now, f"分批到价 · 计划 #{plan_id}", message)
        spec = dict(
            version=batches[0]["version"],
            monitor_version=batches[0]["monitor_version"],
            asset=asset,
            plan_id=plan_id,
            batches=[{k: b[k] for k in ("id", "ordinal", "target")} for b in batches],
        )
        event = db.execute(
            """INSERT INTO alert_events(id,at,rule,quote_id,contract,level,value,message,reason,night,notification,condition)
            VALUES(?,?,?,?,'',1,?,?,?,?,?,?)""",
            (
                next_public_id(db, "alert_events"),
                now,
                f"plan:{plan_id}",
                q["id"],
                q["price"],
                name + " · " + message,
                "quiet" if night else "send",
                night,
                job,
                json.dumps(spec),
            ),
        ).lastrowid
        db.executemany(
            "INSERT INTO plan_hits VALUES(?,?)", [(event, b["id"]) for b in batches]
        )
