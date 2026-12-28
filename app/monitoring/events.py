"""Durable transition rules. Caller commits quotes, events and the outbox together."""

import json
import time
from datetime import datetime, timedelta

from app.collectors.markets import CNY, DOM, FUT, SH, SPOT, TTL, UNITS
from app.local_store import connect, next_public_id, preference

from .notifications import (
    checkpoint_conversion,
    condition,
    event_rows,
    expire_handoffs,
    render_pending,
    rule_problem,
    start_attempt,
)

TEST_NOTIFICATION_TITLE = "AurumDesk · 测试通知"
# Old deliveries remain in the same database after the rename.
TEST_NOTIFICATION_TITLES = {TEST_NOTIFICATION_TITLE, "GoldPrice · 测试通知"}


def quiet_period(db, now):
    start = preference(db, "start", "23:00")
    end = preference(db, "end", "07:00")
    local = datetime.fromtimestamp(now, SH)
    clock = local.strftime("%H:%M")
    if start == end or not (
        start <= clock < end if start < end else clock >= start or clock < end
    ):
        return None
    if start > end and clock < end:
        local -= timedelta(days=1)
    return local.date().isoformat()


def queue(db, at, title, body):
    return db.execute(
        "INSERT INTO outbox(created,title,body) VALUES(?,?,?)", (at, title, body)
    ).lastrowid


def rules_for(db, symbol):
    for row in db.execute(
        "SELECT * FROM rules WHERE enabled=1 AND symbol=?", (symbol,)
    ):
        yield "rule:" + str(row["id"]), row
    if symbol == DOM:
        for r in db.execute("SELECT * FROM custom_alert_rules WHERE enabled=1"):
            mode = {
                "price_below": "below",
                "price_above": "above",
                "daily_change_abs_gte": "abs",
                "rsi_above": "rsi_high",
                "rsi_below": "rsi_low",
            }.get(r["rule_type"])
            if mode:
                key = f"legacy:{r['id']}:{r['rule_type']}:{r['threshold']}"
                yield (
                    key,
                    dict(
                        mode=mode,
                        threshold=r["threshold"],
                        major=None,
                        minutes=1440,
                        cooldown=r["cooldown_minutes"],
                        version=r["updated_at"],
                    ),
                )
        yield (
            "domestic:spike",
            dict(mode="abs", threshold=5, major=5, minutes=60, cooldown=30, version=1),
        )


def measure(db, q, rule, *, replay=False):
    mode = rule["mode"]
    if mode in ("above", "below"):
        return q["price"], None
    if mode.startswith("rsi"):
        from app.official import known_bars

        rows = [r["close"] for r in known_bars(db, q["received"], limit=15)]
        if len(rows) < 15:
            return None, None
        changes = [a - b for a, b in zip(rows, rows[1:])]
        denom = sum(abs(x) for x in changes)
        return (100 * sum(max(0, x) for x in changes) / denom if denom else 50), None
    target = q["ts"] - rule["minutes"] * 60
    tolerance = min(180, max(15, rule["minutes"] * 6))
    bounds = (q["symbol"], q["contract"], target - tolerance, target)
    sql = """SELECT id,price FROM quotes WHERE symbol=? AND contract=? AND quality='ok'
        AND ts BETWEEN ? AND ?"""
    # Both replay and live comparisons must use baselines already observable
    # at this quote, including the order of same-second commits.
    sql += " AND received-ts BETWEEN 0 AND ? AND received<=? AND id<?"
    bounds += (TTL[q["symbol"]], q["received"], q["id"])
    base = db.execute(sql + " ORDER BY ts DESC,id DESC LIMIT 1", bounds).fetchone()
    if not base:
        return None, None
    return round((q["price"] / base["price"] - 1) * 100, 8), base["id"]


def trigger_level(r, value):
    mode = r["mode"]
    adjusted = {"down": -value, "abs": abs(value)}.get(mode, value)

    def hit(threshold):
        return (
            adjusted <= threshold
            if mode in ("below", "rsi_low")
            else adjusted >= threshold
        )

    level = (
        2 if r["major"] is not None and hit(r["major"]) else int(hit(r["threshold"]))
    )
    if mode == "abs" and value < 0:
        level = -level
    return level


def crossing(old, level):
    return level and (level * old <= 0 or abs(level) > abs(old))


def delivery_reason(rule, now, night, last, level):
    if level < 2:
        if night:
            return "quiet"
        if last and now - last < rule["cooldown"] * 60:
            return "cooldown"
    return "send"


def evaluate(db, q, now, fx_only=False, *, recheck=None):
    triggers = []
    for key, r in rules_for(db, q["symbol"]):
        if recheck is not None and key not in recheck:
            continue
        value, base = measure(db, q, r)
        if value is None:
            continue
        mode = r["mode"]
        level = trigger_level(r, value)
        state = db.execute(
            "SELECT * FROM alert_states WHERE rule=? AND contract=?",
            (key, q["contract"]),
        ).fetchone()
        last = state["last_sent"] if state else None
        if recheck is not None:
            # Keep the valid latest state. Compare it to the last observation
            # before the invalid chain, not to the suppressed crossing.
            old = recheck[key]
        else:
            old = state["level"] if state else 0
            if q["symbol"] == CNY:
                checkpoint_conversion(db, key, q, state)
            db.execute(
                """INSERT INTO alert_states VALUES(?,?,?,?,?)
                ON CONFLICT(rule,contract) DO UPDATE SET level=excluded.level,last_quote=excluded.last_quote""",
                (key, q["contract"], level, last, q["id"]),
            )
        if not crossing(old, level):
            continue
        level = abs(level)
        night = quiet_period(db, now)
        reason = delivery_reason(r, now, night, last, level)
        label = q["contract"] or q["symbol"]
        if mode.startswith("rsi"):
            label += f" RSI {value:.2f}"
        elif base:
            label += f" {r['minutes']}分钟 {value:+.2f}%"
        else:
            label += f" {value:.2f} {UNITS[q['symbol']]}"
        if q["symbol"] == CNY and fx_only:
            label += "（汇率更新）"
        event_id = db.execute(
            """INSERT INTO alert_events(id,at,rule,quote_id,base_id,contract,level,value,message,reason,night,condition)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                next_public_id(db, "alert_events"),
                now,
                key,
                q["id"],
                base,
                q["contract"],
                level,
                value,
                label,
                reason,
                night,
                json.dumps(dict(r, asset=q["symbol"])),
            ),
        ).lastrowid
        if reason == "send":
            triggers.append((event_id, level, label))
    return triggers


def dispatch(db, now, group, triggers):
    if not triggers:
        return
    name = {DOM: "国内黄金", SPOT: "国际现货黄金", FUT: "纽约期金"}[group]
    title = name + (
        " · 重大波动" if max(t[1] for t in triggers) == 2 else " · 行情提醒"
    )
    job = queue(db, now, title, "，".join(t[2] for t in triggers))
    db.executemany(
        "UPDATE alert_events SET notification=? WHERE id=?",
        [(job, t[0]) for t in triggers],
    )


def run_digest():
    # Most rounds have nothing to queue. Reserve the writer only if a night
    # is pending, then recheck both the period and the unsent days under lock.
    with connect(timeout=1) as db:
        if (
            quiet_period(db, int(time.time()))
            or not db.execute(
                """SELECT 1 FROM alert_events WHERE night IS NOT NULL
               AND night NOT IN (SELECT night FROM digest_runs) LIMIT 1"""
            ).fetchone()
        ):
            return
    with connect(write=True, timeout=1) as db:
        digest(db, int(time.time()))


def digest(db, now):
    if quiet_period(db, now):
        return
    rows = list(
        db.execute("""SELECT night,min(at),max(at),count(*),sum(level=2)
        FROM alert_events WHERE night IS NOT NULL AND night NOT IN (SELECT night FROM digest_runs)
        GROUP BY night ORDER BY night""")
    )
    for day, first, last, count, major in rows:
        if now - last > 86400:
            db.execute("INSERT INTO digest_runs VALUES(?,NULL)", (day,))
            continue
        msg = f"{day} 夜间共 {count} 项触发，重大 {major} 项。"
        peak = db.execute(
            """SELECT message,at FROM alert_events WHERE night=? AND base_id IS NOT NULL
            ORDER BY abs(value) DESC LIMIT 1""",
            (day,),
        ).fetchone()
        if peak:
            msg += (
                "触发中最大幅度 "
                + peak[0]
                + datetime.fromtimestamp(peak[1], SH).strftime("（%H:%M）")
            )
        start = (
            datetime.fromisoformat(day + "T" + preference(db, "start", "23:00"))
            .replace(tzinfo=SH)
            .timestamp()
        )
        times = (
            [start]
            + [
                r[0]
                for r in db.execute(
                    "SELECT at FROM cycles WHERE at>=? ORDER BY at", (start,)
                )
            ]
            + [now]
        )
        if any(b - a > 120 for a, b in zip(times, times[1:])):
            msg += " 采集中断过，请查看记录。"
        from app.market import snapshot

        live = snapshot(db, now)["items"][SPOT]
        if live["state"] == "live":
            msg += f" 当前现货 {live['price']:.2f} 美元/金衡盎司。"
        else:
            msg += " 最新现货待更新。"
        job = queue(db, now, "黄金行情 · 晨间摘要", msg)
        db.execute("INSERT INTO digest_runs VALUES(?,?)", (day, job))


def claim(db, now):
    return start_attempt(db, now)


def acknowledge(db, job, result, detail, now, *, attempt=None):
    expire_handoffs(db, now)
    # A timeout is not a terminal native receipt. A late success or denial
    # can settle that same attempt, but a late failure must never requeue it.
    prior = db.execute(
        """SELECT o.* FROM outbox o JOIN notification_attempts a
           ON a.notification=o.id AND a.attempt=o.attempts
           WHERE o.id=? AND (? IS NULL OR a.attempt=?) AND a.resolved IS NULL
             AND (o.status='sending' OR (o.status='unknown' AND a.status='unknown'
                  AND ? IN ('submitted','denied')))""",
        (job, attempt, attempt, result),
    ).fetchone()
    if not prior:
        return False
    status = "pending" if result == "failed" and prior["attempts"] < 3 else result
    db.execute(
        """UPDATE notification_attempts SET status=?,resolved=?,detail=?
           WHERE notification=? AND attempt=?""",
        (result, now, detail, job, prior["attempts"]),
    )
    db.execute(
        "UPDATE outbox SET status=?,updated=?,detail=? WHERE id=?",
        (status, now, detail, job),
    )
    db.execute("INSERT INTO attempts VALUES(?,?,?,?)", (job, now, result, detail))
    db.execute(
        """INSERT INTO notification_delivery_logs
        (rule_name,channel,level,title,message,status,attempt,max_attempts,error_message,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            f"outbox:{job}",
            "system",
            "critical" if "重大" in prior["title"] else "info",
            prior["title"],
            prior["body"],
            result,
            prior["attempts"],
            3,
            detail,
            datetime.fromtimestamp(now).isoformat(" ", timespec="microseconds"),
        ),
    )
    if status == "pending":
        render_pending(db, prior)
    if result == "submitted":
        payload = db.execute(
            "SELECT items FROM notification_attempts WHERE notification=? AND attempt=?",
            (job, prior["attempts"]),
        ).fetchone()
        included = (
            {item["event_id"] for item in json.loads(payload[0])} if payload else set()
        )
        for r in event_rows(db, job):
            if r["id"] not in included or rule_problem(db, r, condition(r)):
                continue
            db.execute(
                "UPDATE alert_states SET last_sent=? WHERE rule=? AND contract=?",
                (now, r["rule"], r["contract"]),
            )
            if r["rule"].startswith("signal:"):
                db.execute(
                    "UPDATE domestic_analysis_signals SET notified=1 WHERE id=?",
                    (int(r["rule"].split(":")[1]),),
                )
    return True
