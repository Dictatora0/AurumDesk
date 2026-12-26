"""Durable transition rules. Caller commits quotes, events and the outbox together."""

from datetime import datetime, timedelta
from app.collectors.markets import SH, DOM, CNY, FUT, SPOT, UNITS
from app.local_store import preference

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
                    ),
                )
        yield (
            "domestic:spike",
            dict(mode="abs", threshold=5, major=5, minutes=60, cooldown=30),
        )


def measure(db, q, rule):
    mode = rule["mode"]
    if mode in ("above", "below"):
        return q["price"], None
    if mode.startswith("rsi"):
        rows = list(
            db.execute(
                "SELECT close FROM daily_bars ORDER BY day DESC LIMIT 15",
            )
        )
        if len(rows) < 15:
            return None, None
        changes = [a[0] - b[0] for a, b in zip(rows, rows[1:])]
        denom = sum(abs(x) for x in changes)
        return (100 * sum(max(0, x) for x in changes) / denom if denom else 50), None
    target = q["ts"] - rule["minutes"] * 60
    tolerance = min(180, max(15, rule["minutes"] * 6))
    base = db.execute(
        """SELECT id,price FROM quotes WHERE symbol=? AND contract=? AND quality='ok'
        AND ts BETWEEN ? AND ? ORDER BY ts DESC LIMIT 1""",
        (q["symbol"], q["contract"], target - tolerance, target),
    ).fetchone()
    if not base:
        return None, None
    return round((q["price"] / base["price"] - 1) * 100, 8), base["id"]


def evaluate(db, q, now, fx_only=False):
    triggers = []
    for key, r in rules_for(db, q["symbol"]):
        value, base = measure(db, q, r)
        if value is None:
            continue
        mode = r["mode"]
        adjusted = {"down": -value, "abs": abs(value)}.get(mode, value)

        def hit(threshold):
            return (
                adjusted <= threshold
                if mode in ("below", "rsi_low")
                else adjusted >= threshold
            )

        level = (
            2
            if r["major"] is not None and hit(r["major"])
            else int(hit(r["threshold"]))
        )
        if mode == "abs" and value < 0:
            level = -level
        state = db.execute(
            "SELECT * FROM alert_states WHERE rule=? AND contract=?",
            (key, q["contract"]),
        ).fetchone()
        last = state["last_sent"] if state else None
        old = state["level"] if state else 0
        db.execute(
            """INSERT INTO alert_states VALUES(?,?,?,?,?)
            ON CONFLICT(rule,contract) DO UPDATE SET level=excluded.level,last_quote=excluded.last_quote""",
            (key, q["contract"], level, last, q["id"]),
        )
        if not level or (level * old > 0 and abs(level) <= abs(old)):
            continue
        level = abs(level)
        night = quiet_period(db, now)
        reason = "send"
        if level < 2:
            if night:
                reason = "quiet"
            elif last and now - last < r["cooldown"] * 60:
                reason = "cooldown"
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
            """INSERT INTO alert_events(at,rule,quote_id,base_id,contract,level,value,message,reason,night)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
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
    # An interrupted handoff is ambiguous. Never re-send blindly.
    db.execute(
        "UPDATE outbox SET status='unknown' WHERE status='sending' AND updated<?",
        (now - 90,),
    )
    db.execute(
        "UPDATE outbox SET status='expired' WHERE status='pending' AND created<?",
        (now - 300,),
    )
    row = db.execute(
        """SELECT * FROM outbox WHERE status='pending' AND
        (updated IS NULL OR updated<=?) ORDER BY id LIMIT 1""",
        (now - 10,),
    ).fetchone()
    if row:
        db.execute(
            "UPDATE outbox SET status='sending',updated=?,attempts=attempts+1 WHERE id=?",
            (now, row["id"]),
        )
        response = {k: row[k] for k in ("id", "title", "body")}
        plan = db.execute(
            "SELECT rule FROM alert_events WHERE notification=? AND (rule LIKE 'plan:%' OR rule LIKE 'fund:%')",
            (row["id"],),
        ).fetchone()
        if plan and plan[0].startswith("fund:"):
            response.update(view="funds")
        elif plan:
            response.update(view="ledger", plan_id=int(plan[0].split(":")[1]))
        return response
    return None


def acknowledge(db, job, result, detail, now):
    prior = db.execute(
        "SELECT * FROM outbox WHERE id=? AND status='sending'", (job,)
    ).fetchone()
    if not prior:
        return False
    status = "pending" if result == "failed" and prior["attempts"] < 3 else result
    if status == "pending":
        # A feed or price rule can be disabled during the native request.
        event = db.execute(
            """SELECT e.rule,q.symbol FROM alert_events e JOIN quotes q ON q.id=e.quote_id
            WHERE e.notification=? AND (e.rule LIKE 'fund:%' OR e.rule LIKE 'plan:%')""",
            (job,),
        ).fetchone()
        if event and event["symbol"].startswith(("fund:", "etf:")):
            if db.execute(
                "SELECT 1 FROM fund_feeds WHERE asset=? AND NOT enabled",
                (event["symbol"],),
            ).fetchone():
                status = "expired"
            elif (
                event["rule"].startswith("fund:")
                and not db.execute(
                    "SELECT 1 FROM fund_rules WHERE id=? AND enabled",
                    (int(event["rule"].split(":")[1]),),
                ).fetchone()
            ):
                status = "expired"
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
    if (
        status == "pending"
        and db.execute(
            "SELECT 1 FROM alert_events WHERE notification=? AND rule LIKE 'plan:%'",
            (job,),
        ).fetchone()
    ):
        # A purchase may have completed the batch during native handoff.
        from .plan_alerts import trim_pending

        trim_pending(db)
    if result == "submitted":
        for r in db.execute(
            "SELECT rule,contract FROM alert_events WHERE notification=?", (job,)
        ):
            db.execute(
                "UPDATE alert_states SET last_sent=? WHERE rule=? AND contract=?",
                (now, r[0], r[1]),
            )
            if r[0].startswith("signal:"):
                db.execute(
                    "UPDATE domestic_analysis_signals SET notified=1 WHERE id=?",
                    (int(r[0].split(":")[1]),),
                )
    return True
