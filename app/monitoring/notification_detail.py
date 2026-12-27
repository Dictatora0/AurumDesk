"""Read-only notification history and a fresh comparison at a single instant."""

import json
from decimal import Decimal

from app.collectors.markets import FUT
from app.local_store import preference

from .events import TEST_NOTIFICATION_TITLES, measure
from .notifications import (
    batch_problem,
    condition,
    delivery_status,
    event_rows,
    rule_problem,
)
from .recovery import disconnected


def current_quote(db, symbol, markets, now):
    if symbol in markets:
        return markets[symbol]
    if not symbol.startswith(("fund:", "etf:")):
        return None
    from app.funds import latest, local, session

    q = latest(db, symbol)
    if not q:
        return None
    healthy = db.execute(
        "SELECT 1 FROM fund_feeds WHERE asset=? AND enabled AND error IS NULL",
        (symbol,),
    ).fetchone()
    if q["day"]:
        from datetime import date

        valid = 0 <= (local(now).date() - date.fromisoformat(q["day"])).days <= 7
    else:
        valid = (
            session(now)
            and q["quality"] == "ok"
            and 0 <= now - q["ts"] <= 120
            and q["ts"] >= int(preference(db, "live_after", "0"))
        )
    valid = healthy and valid and not disconnected(db, now)
    return dict(q, state="live" if valid else "stale", unit="元/份")


def comparison(db, event, markets, now):
    spec = event["condition"]
    quote = event["quote"]
    current = dict(match=None, batches=[], quote=None)
    if not quote or not spec:
        return dict(current, reason="缺少原始记录，无法核验")
    q = current_quote(db, quote["symbol"], markets, now)
    current["quote"] = q
    reason = rule_problem(db, event, spec)
    if not reason and (not q or q["state"] != "live"):
        reason = "等待有效报价"
    if not reason and quote["symbol"] == FUT and q["contract"] != quote["contract"]:
        reason = "原合约已切换"
    if "batches" in spec:
        for batch in spec["batches"]:
            problem = batch_problem(db, event["id"], batch) or reason
            match = (
                None
                if problem
                else Decimal(str(q["price"])) <= Decimal(batch["target"])
            )
            current["batches"].append(dict(batch, match=match, reason=problem))
        matches = [b["match"] for b in current["batches"] if b["match"] is not None]
        current.update(match=any(matches) if matches else None, reason=reason)
        return current
    if reason or spec["mode"] == "signal":
        return dict(current, reason=reason or "策略信号请结合最新分析核对")
    value, base = measure(db, q, spec)
    if value is None:
        return dict(current, reason="缺少该周期的基准报价")
    adjusted = {"down": -value, "abs": abs(value)}.get(spec["mode"], value)
    threshold = spec["major"] if event["level"] == 2 else spec["threshold"]
    match = (
        adjusted <= float(threshold)
        if spec["mode"] in ("below", "rsi_low")
        else adjusted >= float(threshold)
    )
    return dict(current, match=match, value=value, base_id=base)


def quote_by_id(db, key):
    if key:
        quote = db.execute(
            """SELECT q.*,n.day,n.revision,n.known_at FROM quotes q
               LEFT JOIN fund_nav_versions n ON n.quote_id=q.id WHERE q.id=?""",
            (key,),
        ).fetchone()
        return dict(quote) if quote else None


def delivery_record(row, now, timestamp="updated"):
    return dict(row, status=delivery_status(row["status"], row[timestamp], now))


def annotate_events(db, events, now):
    """Resolve per-event outcomes in two queries, independent of the queue page."""
    if not events:
        return []
    ids = [e["id"] for e in events]
    keys = ",".join("?" for _ in ids)
    filters = [
        dict(r)
        for r in db.execute(
            f"""SELECT * FROM notification_filters WHERE event_id IN ({keys})
            ORDER BY event_id,batch_id""",
            ids,
        )
    ]
    removed = {}
    for item in filters:
        removed.setdefault(item["event_id"], set()).add(item["batch_id"])
    # The final attempt can be a subset of an earlier failed one. Only an
    # acknowledged submission proves that the system accepted an event.
    jobs = {}
    for row in db.execute(
        f"""SELECT o.id,o.status,o.updated,a.items,a.status AS result
            FROM outbox o LEFT JOIN notification_attempts a
            ON a.notification=o.id AND a.attempt=o.attempts
            WHERE o.id IN (SELECT notification FROM alert_events WHERE id IN ({keys}))""",
        ids,
    ):
        accepted = (
            {i["event_id"]: i["batches"] for i in json.loads(row["items"])}
            if row["items"]
            else {}
        )
        jobs[row["id"]] = (
            delivery_status(row["status"], row["updated"], now),
            row["result"],
            accepted,
        )
    for event in events:
        event_id = event["id"]
        status, result, included = jobs.get(event["notification"], (None, None, {}))
        spec = event["condition"]
        if not isinstance(spec, dict):
            spec = condition(event)
        expected = {b["id"] for b in spec.get("batches", ())}
        skipped = removed.get(event_id, set())
        submitted = []
        if 0 in skipped or (expected and expected <= skipped):
            status = "filtered"
        elif status == "submitted":
            if result != "submitted":
                status = "unknown"
            elif event_id not in included:
                status = "filtered"
            else:
                submitted = included[event_id]
                if expected and set(submitted) != expected:
                    status = "partial" if submitted else "filtered"
        event.update(status=status, submitted_batches=submitted)
    return filters


def attempts(db, job, now):
    rows = []
    for row in db.execute(
        "SELECT * FROM notification_attempts WHERE notification=? ORDER BY attempt",
        (job,),
    ):
        rows.append(
            dict(delivery_record(row, now, "at"), items=json.loads(row["items"]))
        )
    if not rows or rows[0]["attempt"] > 1:
        limit = rows[0]["attempt"] - 1 if rows else -1
        legacy = db.execute(
            "SELECT * FROM attempts WHERE notification=? ORDER BY rowid LIMIT ?",
            (job, limit),
        )
        rows = [dict(r, attempt=i, items=None) for i, r in enumerate(legacy, 1)] + rows
    return rows


def detail(db, now, *, job=None, event_id=None):
    from app.market import snapshot

    if event_id is not None:
        row = db.execute(
            "SELECT * FROM alert_events WHERE id=?", (event_id,)
        ).fetchone()
        if not row:
            return None
        rows = [row]
        job = row["notification"]
    notification = None
    kind = "event"
    if job is not None:
        row = db.execute("SELECT * FROM outbox WHERE id=?", (job,)).fetchone()
        if not row:
            return None
        notification = delivery_record(row, now)
        if event_id is None:
            rows = event_rows(db, job)
        if row["title"] in TEST_NOTIFICATION_TITLES:
            kind = "test"
        elif db.execute(
            "SELECT 1 FROM digest_runs WHERE notification=?", (job,)
        ).fetchone():
            kind = "digest"
    items = snapshot(db, now)["items"]
    events = []
    for row in rows:
        event = dict(
            row,
            condition=condition(row),
            quote=quote_by_id(db, row["quote_id"]),
            base=quote_by_id(db, row["base_id"]),
            missing=[],
        )
        if not event["condition"]:
            event["missing"].append("原始规则")
            if (row["rule"] or "").startswith("plan:"):
                event["missing"].append("触发批次及阈值")
        if not event["quote"]:
            event["missing"].append("触发报价")
        event["current"] = comparison(db, event, items, now)
        events.append(event)
    filtered = annotate_events(db, events, now)
    history = attempts(db, job, now) if job else []
    missing = []
    if not events and kind == "event":
        missing.append("原始事件")
    if notification and (
        len(history) < notification["attempts"]
        or any(a["items"] is None for a in history)
    ):
        missing.append("提交明细")
    return dict(
        kind=kind,
        as_of=now,
        notification=notification,
        events=events,
        attempts=history,
        filtered=filtered,
        missing=missing,
    )
