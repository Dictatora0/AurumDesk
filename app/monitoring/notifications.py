"""Durable filtering and immutable handoff contents for the native outbox."""

import json

from app.collectors.markets import CNY, FX, SKEW, SPOT, TTL
from app.local_store import preference

HANDOFF_TIMEOUT = 90


def delivery_status(status, updated, now):
    """A disconnected native client cannot be relied on to advance the queue."""
    if status == "sending" and (updated is None or updated < now - HANDOFF_TIMEOUT):
        return "unknown"
    return status


def checkpoint_conversion(db, key, quote, previous):
    # Keep the invalid chain even if a fresh pair arrives before the wake
    # heartbeat. Retain only the window in which a replay can still be live.
    oldest = db.execute(
        "SELECT min(ts) FROM quotes WHERE id IN (?,?)",
        (quote["spot_id"], quote["fx_id"]),
    ).fetchone()[0]
    db.execute(
        "DELETE FROM conversion_checkpoints WHERE rule=? AND latest<?",
        (key, quote["ts"] - TTL[CNY] - SKEW),
    )
    if oldest < quote["ts"]:
        db.execute(
            """INSERT INTO conversion_checkpoints
               (rule,quote_id,oldest,latest,previous_level,previous_quote)
               VALUES(?,?,?,?,?,?)""",
            (
                key,
                quote["id"],
                oldest,
                quote["ts"],
                previous["level"] if previous else 0,
                previous["last_quote"] if previous else None,
            ),
        )


def repair_conversions(db, after):
    # Follow only the contiguous invalid tail. A valid newer observation,
    # a deleted rule or a pre-wake state ends the chain. Receipts stay intact.
    while rows := db.execute(
        """SELECT c.* FROM conversion_checkpoints c JOIN alert_states s
           ON c.rule=s.rule AND c.quote_id=s.last_quote AND s.contract=''
           WHERE c.oldest<? AND c.latest>=?""",
        (after, after),
    ).fetchall():
        db.executemany(
            """UPDATE alert_states SET level=:previous_level,last_quote=:previous_quote
               WHERE rule=:rule AND contract='' AND last_quote=:quote_id""",
            map(dict, rows),
        )


def recheck_conversions(db, after, pulse):
    """Recover a missed crossing if an independent live pair arrived before wake."""
    from app.market import current, snapshot

    from .events import dispatch, evaluate

    q = current(db, CNY)
    if not q or q["ts"] < after:
        return
    now = pulse["at"] if pulse else max(after, q["received"])
    # A crossing already recorded on a valid pair (including quiet or cooldown)
    # must not produce another event just because this wake arrived late.
    levels = {}
    for row in db.execute(
        """SELECT c.rule,c.previous_level FROM conversion_checkpoints c
           JOIN alert_states s ON s.rule=c.rule AND s.contract=''
           WHERE c.oldest<? AND c.latest>=? AND s.last_quote=?
             AND s.last_quote>c.quote_id AND s.last_quote>c.replay_after_id
             AND s.level!=0
             AND NOT EXISTS (
                 SELECT 1 FROM alert_events e JOIN quotes v ON e.quote_id=v.id
                 JOIN quotes spot ON spot.id=v.spot_id JOIN quotes fx ON fx.id=v.fx_id
                 WHERE e.rule=c.rule AND e.quote_id>c.quote_id
                   AND spot.ts>=? AND fx.ts>=?)
           ORDER BY c.quote_id""",
        (after, after, q["id"], after, after),
    ):
        levels.setdefault(row["rule"], row["previous_level"])
    if not levels:
        return
    items = snapshot(db, now, pulse=pulse)["items"]
    if items[CNY]["state"] != "live":
        return
    fx_only = items[FX]["received"] > items[SPOT]["received"]
    dispatch(db, now, SPOT, evaluate(db, q, now, fx_only, recheck=levels))


def recovery_problem(db, quote_id, after):
    if not after:
        return None
    quote = db.execute(
        "SELECT symbol,ts,spot_id,fx_id FROM quotes WHERE id=?", (quote_id,)
    ).fetchone()
    if not quote or quote["ts"] < after:
        return "恢复前的行情提醒"
    # A composite uses max(spot.ts, fx.ts). Its newer leg must not hide an
    # older input when the wake transition arrives after the quote commit.
    if quote["symbol"] == CNY:
        for key, symbol, label in (("spot_id", SPOT, "现货"), ("fx_id", FX, "汇率")):
            if not db.execute(
                "SELECT 1 FROM quotes WHERE id=? AND symbol=? AND quality='ok' AND ts>=?",
                (quote[key], symbol, after),
            ).fetchone():
                repair_conversions(db, after)
                return f"恢复前的{label}或缺少有效{label}引用"
    return None


def event_rows(db, job):
    return db.execute(
        "SELECT * FROM alert_events WHERE notification=? ORDER BY id", (job,)
    ).fetchall()


def condition(row):
    return json.loads(row["condition"]) if row["condition"] else {}


def rule_problem(db, event, spec):
    """Check trigger identity independently from whether price still qualifies."""
    if not spec:
        return "原始规则缺失，无法核验"
    asset = spec.get("asset", "")
    if (
        asset.startswith(("fund:", "etf:"))
        and db.execute(
            "SELECT 1 FROM fund_feeds WHERE asset=? AND NOT enabled", (asset,)
        ).fetchone()
    ):
        return "基金监控已停用"
    kind, _, suffix = event["rule"].partition(":")
    if kind == "plan":
        plan = db.execute("SELECT * FROM plans WHERE id=?", (suffix,)).fetchone()
        if not plan or plan["paused"]:
            return "计划已暂停或删除"
        if plan["asset"] != asset or plan["monitor_version"] != spec["monitor_version"]:
            return "计划监控已修改"
        return None
    fields = ()
    if kind == "legacy":
        row = db.execute(
            "SELECT enabled,updated_at AS version FROM custom_alert_rules WHERE id=?",
            (suffix.split(":")[0],),
        ).fetchone()
    elif kind == "rule":
        fields = ("symbol", "mode", "threshold", "minutes", "major", "cooldown")
        row = db.execute("SELECT * FROM rules WHERE id=?", (suffix,)).fetchone()
    elif kind == "fund":
        fields = ("asset", "mode", "threshold")
        row = db.execute(
            "SELECT *,direction AS mode FROM fund_rules WHERE id=?", (suffix,)
        ).fetchone()
    else:
        return None  # Built-in spike and analysis signal.
    if not row:
        return "规则已删除"
    if not row["enabled"]:
        return "规则已停用"
    if row["version"] != spec["version"] or any(row[k] != spec[k] for k in fields):
        return "规则已修改"
    return None


def batch_problem(db, event_id, batch):
    row = db.execute(
        """SELECT b.ordinal,b.target,b.completion FROM plan_hits h
           JOIN plan_batches b ON b.id=h.batch_id WHERE event_id=? AND batch_id=?""",
        (event_id, batch["id"]),
    ).fetchone()
    if (
        not row
        or row["ordinal"] != batch["ordinal"]
        or row["target"] != batch["target"]
    ):
        return "批次已修改"
    if row["completion"]:
        return "批次已完成"
    return None


def render_pending(db, job):
    """Rebuild from the original events, never from the last rendered body."""
    from .plan_alerts import body

    rows = event_rows(db, job["id"])
    message = {k: job[k] for k in ("id", "title", "body")}
    if not rows:  # Manual test, morning summary or an older standalone job.
        return message, []
    items, parts, levels = [], [], []
    after = int(preference(db, "live_after", "0"))
    for event in rows:
        spec = condition(event)
        reason = rule_problem(db, event, spec)
        reason = reason or recovery_problem(db, event["quote_id"], after)
        batches = []
        for batch in spec.get("batches", [None]):
            batch_id = batch["id"] if batch else 0
            problem = reason or (batch and batch_problem(db, event["id"], batch))
            if problem:
                db.execute(
                    """INSERT OR IGNORE INTO notification_filters(event_id,batch_id,reason)
                       VALUES(?,?,?)""",
                    (event["id"], batch_id, problem),
                )
            elif not db.execute(
                "SELECT 1 FROM notification_filters WHERE event_id=? AND batch_id=?",
                (event["id"], batch_id),
            ).fetchone():
                batches.append(batch)
        if not batches:
            continue
        if "plan_id" in spec:
            message.update(view="ledger", plan_id=spec["plan_id"])
            parts.append(body(event["value"], batches, spec["asset"]))
        else:
            if event["rule"].startswith("fund:"):
                message.update(view="funds")
            parts.append(event["message"])
        levels.append(event["level"])
        items.append(
            dict(event_id=event["id"], batches=[b["id"] for b in batches if b])
        )
    if not items:
        db.execute(
            "UPDATE outbox SET status='expired', detail='原提醒条件已失效' WHERE id=?",
            (job["id"],),
        )
        return None
    message["body"] = "，".join(parts)
    if max(levels) < 2 and message["title"].endswith(" · 重大波动"):
        message["title"] = message["title"].removesuffix("重大波动") + "行情提醒"
    if (message["title"], message["body"]) != (job["title"], job["body"]):
        db.execute(
            "UPDATE outbox SET title=?,body=? WHERE id=?",
            (message["title"], message["body"], job["id"]),
        )
    return message, items


def trim_pending(db, *, rule=None):
    jobs = db.execute(
        """SELECT o.* FROM outbox o WHERE status='pending' AND EXISTS(
           SELECT 1 FROM alert_events e WHERE e.notification=o.id AND
           (e.rule=? OR (? IS NULL AND e.rule LIKE 'plan:%')))""",
        (rule, rule),
    ).fetchall()
    for job in jobs:
        render_pending(db, job)


def expire_handoffs(db, now):
    # Never turn an interrupted handoff into another submission.
    db.execute(
        """UPDATE notification_attempts SET status='unknown'
           WHERE status='sending' AND at<?""",
        (now - HANDOFF_TIMEOUT,),
    )
    db.execute(
        "UPDATE outbox SET status='unknown' WHERE status='sending' AND (updated IS NULL OR updated<?)",
        (now - HANDOFF_TIMEOUT,),
    )


def start_attempt(db, now):
    expire_handoffs(db, now)
    db.execute(
        """UPDATE outbox SET status='expired',detail='等待投递超过五分钟'
           WHERE status='pending' AND created<?""",
        (now - 300,),
    )
    while job := db.execute(
        """SELECT * FROM outbox WHERE status='pending' AND
           (updated IS NULL OR updated<=?) ORDER BY id LIMIT 1""",
        (now - 10,),
    ).fetchone():
        result = render_pending(db, job)
        if not result:
            continue
        response, items = result
        db.execute(
            """INSERT INTO notification_attempts(notification,attempt,at,title,body,items)
               VALUES(?,?,?,?,?,?)""",
            (
                job["id"],
                job["attempts"] + 1,
                now,
                response["title"],
                response["body"],
                json.dumps(items),
            ),
        )
        db.execute(
            "UPDATE outbox SET status='sending',updated=?,attempts=attempts+1 WHERE id=?",
            (now, job["id"]),
        )
        response["attempt"] = job["attempts"] + 1
        return response
    return None


def menu_tasks(db):
    """Consider only a bounded tail, without fetching balances or replaying trades."""
    tasks = []
    rows = db.execute(
        """SELECT e.*,q.symbol,o.status FROM
           (SELECT * FROM alert_events ORDER BY id DESC LIMIT 12) e
           JOIN quotes q ON q.id=e.quote_id LEFT JOIN outbox o ON o.id=e.notification
           WHERE coalesce(o.status,'')!='expired' AND e.reason!='cooldown'
             AND NOT EXISTS (SELECT 1 FROM notification_filters f
                             WHERE f.event_id=e.id AND f.batch_id=0)
           ORDER BY e.id DESC"""
    )
    for row in rows:
        spec = condition(row)
        if rule_problem(db, row, spec):
            continue
        if "batches" in spec and all(
            batch_problem(db, row["id"], b) for b in spec["batches"]
        ):
            continue
        tasks.append({k: row[k] for k in ("id", "at", "notification", "symbol")})
        if len(tasks) == 3:
            break
    return tasks
