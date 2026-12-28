"""Weekly attribution and forward-only, per-decision scenario comparisons."""

import json
from datetime import datetime
from decimal import Decimal as D, localcontext
from app.collectors.markets import SH
from app.ledger import store
from app.ledger.budgets import cash
from app.ledger.core import money, plain, check
from .weekly import midnight, ONE

ZERO = D(0)


def journal(db, start, end, now):
    begin, stop = midnight(start), min(now + 1, midnight(end + ONE))
    rows = []
    version = store.version(db)
    counted = set()
    for r in db.execute(
        """SELECT * FROM decision_snapshots
        WHERE visible_at>=? AND visible_at<? ORDER BY visible_at DESC,id DESC""",
        (begin, stop),
    ):
        snapshot = json.loads(r["result"])
        scenario = snapshot.get("scenario") or {}
        outcomes = db.execute(
            """SELECT o.*,e.state,e.data FROM decision_outcomes o
             LEFT JOIN ledger_entries e ON o.trade_id=e.id
             WHERE o.decision_id=? AND o.created<=? ORDER BY o.id""",
            (r["id"], now),
        )
        reasons, valid, changed, timeline = [], [], [], []
        invalid_sequences, linked_sequences = set(), set()
        for outcome in outcomes:
            label = outcome["reason"] or (
                "关联成交" if outcome["state"] == "active" else "历史成交已变更"
            )
            timeline.append(
                dict(at=outcome["created"], label=label, trade=outcome["trade_id"])
            )
            if outcome["reason"]:
                reasons.append(outcome["reason"])
            elif outcome["state"] != "active":
                invalid_sequences.add(outcome["sequence"])
                changed.append(outcome["trade_id"])
            elif outcome["trade_id"] not in counted:
                linked_sequences.add(outcome["sequence"])
                counted.add(outcome["trade_id"])
                valid.append((outcome["trade_id"], json.loads(outcome["data"])))
        quantity = sum((D(e["quantity"]) for _, e in valid), ZERO)
        paid = sum((cash(e) for _, e in valid), ZERO)
        fees = sum((D(e["fee"]) for _, e in valid), ZERO)
        intended = (
            abs(D(scenario["cash"])) if scenario.get("cash") is not None else None
        )
        quote = snapshot.get("channel_quote") or {}
        stale = version != r["ledger_version"] or (
            bool(quote)
            and (
                not quote.get("at")
                or now
                - int(
                    datetime.fromisoformat(quote["at"]).replace(tzinfo=SH).timestamp()
                )
                > 300
            )
        )
        if invalid_sequences - linked_sequences:
            status = "成交待核对"
        elif valid:
            status = (
                "部分成交"
                if quantity < D(scenario.get("quantity") or "0")
                else "已成交"
            )
        elif reasons:
            status = "已暂缓"
        elif stale:
            status = "条件失效"
        else:
            status = "未处理"
        cap = snapshot.get("balances", {}).get("available")
        rows.append(
            dict(
                id=r["id"],
                at=r["visible_at"],
                asset=r["asset"],
                title=snapshot["title"],
                side=r["side"],
                status=status,
                reasons=reasons,
                timeline=timeline,
                expired=stale,
                target=snapshot.get("target"),
                channel_limit=snapshot.get("inputs", {}).get("limit"),
                fill_price=plain(
                    (paid - fees if r["side"] == "buy" else paid + fees) / quantity
                )
                if quantity
                else None,
                event=r["event_id"],
                quantity=plain(quantity),
                trades=[i for i, _ in valid],
                invalid=changed,
                actual=money(paid) if valid else None,
                fees=money(fees) if valid else None,
                expected=money(intended),
                deviation=money(paid - intended)
                if valid and intended is not None
                else None,
                over=money(max(ZERO, paid - D(cap)))
                if valid and r["side"] == "buy" and cap is not None
                else None,
            )
        )
    events = [
        dict(e, submissions=0)
        for e in db.execute(
            """SELECT id,at,message,notification
          FROM alert_events WHERE at>=? AND at<? AND rule LIKE 'plan:%' ORDER BY at DESC,id DESC""",
            (begin, stop),
        )
    ]
    by_id = {e["id"]: e for e in events}
    for attempt in db.execute(
        """SELECT items FROM notification_attempts WHERE status='submitted'
        AND at>=? AND at<=? AND notification IN (SELECT notification FROM alert_events
        WHERE at>=? AND at<? AND rule LIKE 'plan:%')""",
        (begin, now, begin, stop),
    ):
        for event_id in {item["event_id"] for item in json.loads(attempt[0])}:
            if event_id in by_id:
                by_id[event_id]["submissions"] += 1
    return dict(
        rows=rows,
        events=events,
        reviewed=sum(bool(r["timeline"]) for r in rows),
        deferred=sum(bool(r["reasons"]) for r in rows),
        fills=len(counted),
        triggers=len(events),
        duplicates=sum(max(0, e["submissions"] - 1) for e in events),
        over=money(sum((D(r["over"] or 0) for r in rows), ZERO)),
    )


def compare(db, key, horizon, slippage, now):
    with localcontext() as ctx:
        ctx.prec = 54
        return _compare(db, key, horizon, D(slippage) / 10000, now)


def _compare(db, key, horizon, slip, now):
    r = db.execute("SELECT * FROM decision_snapshots WHERE id=?", (key,)).fetchone()
    check(r, "找不到该版本", 404)
    case = json.loads(r["result"])
    inp = json.loads(r["inputs"])
    start = r["visible_at"]
    end = start + horizon * 86400
    channel = inp.get("channel") or (case.get("channel_quote") or {}).get("channel")
    info = dict(
        id=key,
        start=start,
        end=end,
        horizon=horizon,
        channel=channel,
        slippage=int(slip * 10000),
        rule=case.get("rule_version"),
        digest=r["digest"],
    )

    def gap(reason, state="missing"):
        return dict(info, state=state, reason=reason)

    from .personal_decision import Fees

    fees = Fees(inp)
    if not channel or not fees.known or not inp.get("step") or inp.get("price"):
        return gap("缺当时的真实渠道、交易单位或费用依据，假设报价不可验证")
    if case.get("executable_quantity") is None:
        return gap("当时缺少可执行数量，无法验证该方案")
    if now < end:
        return gap("尚未到达评估日", "pending")

    # Freeze the information set at the evaluation instant. Back-dated entries,
    # later corrections and later revocations cannot improve the sample.
    def local(ts):
        return (
            datetime.fromtimestamp(ts, SH)
            .replace(tzinfo=None)
            .isoformat(" ", timespec="seconds")
        )

    quotes = [
        dict(q)
        for q in db.execute(
            """SELECT * FROM channel_quotes
        WHERE asset=? AND channel=? AND created>? AND created<=? AND at>? AND at<=?
        AND (revoked IS NULL OR revoked>?) ORDER BY created,id""",
            (r["asset"], channel, start, end, local(start), local(end), end),
        )
        if 0
        <= q["created"]
        - int(datetime.fromisoformat(q["at"]).replace(tzinfo=SH).timestamp())
        <= 300
    ]
    buy = r["side"] == "buy"
    field = "ask" if buy else "bid"
    entry = next((q for q in quotes if q[field] and q["created"] < end), None)
    # A late recording of an older quote must not replace a newer observed price.
    marks = []
    for q in quotes:
        if not entry or not q["bid"] or q["created"] < entry["created"]:
            continue
        if q["at"] >= entry["at"] and (not marks or q["at"] >= marks[-1]["at"]):
            marks.append(q)
    if not entry or not marks or marks[-1]["at"][:10] != local(end)[:10]:
        return gap("需要判断后的同渠道成交参考价及评估日卖出报价")
    px = D(entry[field])
    fill = px * (1 + slip if buy else 1 - slip)
    starting = D(case.get("quantity") or 0)
    balances = case.get("balances") or {}
    if buy and balances.get("available") is None:
        return gap("缺少判断时的资金上限")
    available = max(ZERO, D(balances.get("available") or 0))
    funds = max(ZERO, D(balances.get("total") or 0))
    step = D(inp["step"])
    limit = D(inp["limit"]) if inp.get("limit") else None

    def simulate(qty):
        qty = qty // step * step
        gross = D(money(fill * qty))
        fee = fees.cost(gross) if qty else ZERO
        if (buy and (gross + fee > available or gross + fee > funds)) or (
            not buy and (qty > starting or gross <= fee)
        ):
            qty = gross = fee = ZERO
        if limit is not None and qty and (fill > limit if buy else fill < limit):
            qty = gross = fee = ZERO
        signed = qty if buy else -qty
        cashflow = (-gross if buy else gross) - fee
        peak = funds + starting * D(marks[0]["bid"])
        dd = ZERO
        for q in marks:
            net = funds + cashflow + (starting + signed) * D(q["bid"])
            peak = max(peak, net)
            if peak > 0:
                dd = max(dd, (peak - net) / peak)
        return dict(
            quantity=plain(qty),
            fee=money(fee),
            turnover=money(gross),
            delta=money(cashflow + signed * D(marks[-1]["bid"])),
            drawdown_pct=round(float(100 * dd), 4),
        )

    requested = D(case.get("executable_quantity") or 0)
    plan = None
    if buy and case.get("target") and case.get("batch"):
        # Replay a batch only with a new valid reference for this instrument.
        symbol = "Au99.99" if r["asset"] == "gold" else r["asset"]
        ref = db.execute(
            """SELECT price FROM quotes WHERE symbol=? AND quality='ok'
            AND ts>? AND received>? AND received<=? AND ts<=? ORDER BY received DESC,id DESC LIMIT 1""",
            (symbol, start, start, entry["created"], entry["created"]),
        ).fetchone()
        if ref and entry["created"] - start <= 300:
            plan_qty = ZERO
            if D(str(ref[0])) <= D(case["target"]):
                plan_qty = fees.maximum(fill, step, available)
            plan = simulate(plan_qty)
    return dict(
        info,
        state="valid",
        entry=plain(px),
        entry_id=entry["id"],
        end_price=marks[-1]["bid"],
        end_id=marks[-1]["id"],
        samples=len(marks),
        decision=simulate(requested),
        hold=simulate(ZERO),
        plan=plan,
        plan_note=None if plan else "无同期计划目标或合格参考价，原计划不可验证",
    )


def _distribution(values):
    from statistics import median

    return dict(
        count=len(values),
        better=sum(v > 0 for v in values),
        equal=sum(v == 0 for v in values),
        worse=sum(v < 0 for v in values),
        median=money(median(values)) if values else None,
    )


def _actual(db, row, replay, now):
    """Value only documented fills known by the horizon and still valid today."""
    start, stop, channel = replay["start"], replay["end"], replay["channel"]
    if now < stop:
        return None, "未到期"
    if not channel:
        return None, "未指定渠道"
    trades = db.execute(
        """SELECT e.* FROM decision_outcomes o
        JOIN ledger_entries e ON o.trade_id=e.id
        WHERE o.decision_id=? AND o.created<=? ORDER BY o.id""",
        (row["id"], stop),
    ).fetchall()
    if not trades:
        return None, "窗口内无关联成交"
    # A revoked leg cannot silently disappear from an otherwise profitable set.
    valid = [t for t in trades if t["state"] == "active" and t["created"] <= stop]
    if {t["sequence"] for t in trades} != {t["sequence"] for t in valid}:
        return None, "成交已变更或待核对"
    end = datetime.fromtimestamp(stop, SH).replace(tzinfo=None).isoformat(" ")
    marks = db.execute(
        """SELECT bid,at,created FROM channel_quotes
        WHERE asset=? AND channel=? AND bid IS NOT NULL AND at BETWEEN ? AND ?
          AND created<=? AND (revoked IS NULL OR revoked>?)
        ORDER BY at DESC,id DESC""",
        (row["asset"], channel, end[:10], end, stop, stop),
    )
    for mark in marks:
        when = int(datetime.fromisoformat(mark["at"]).replace(tzinfo=SH).timestamp())
        if 0 <= mark["created"] - when <= 300:
            break
    else:
        return None, "缺评估日同渠道卖价"
    result = ZERO
    for t in valid:
        data = json.loads(t["data"])
        at = int(datetime.fromisoformat(t["at"]).replace(tzinfo=SH).timestamp())
        if not (
            start <= at <= when
            and data["channel"] == channel
            and t["side"] == row["side"]
            and t["asset"] == row["asset"]
        ):
            return None, "渠道不匹配或报价早于成交"
        value = D(data["quantity"]) * D(mark["bid"]) - cash(data)
        result += value if row["side"] == "buy" else -value
    return money(result), None


def performance(db, days, horizon, slippage, now):
    since = now - days * 86400
    cases = db.execute(
        """SELECT id,visible_at,side,asset,automatic FROM decision_snapshots
        WHERE visible_at BETWEEN ? AND ? ORDER BY visible_at DESC,id DESC LIMIT 201""",
        (since, now),
    ).fetchall()
    rows, hold, plan, actual = [], [], [], []
    with localcontext() as ctx:
        ctx.prec = 54
        for row in cases[:200]:
            replay = compare(db, row["id"], horizon, slippage, now)
            against_hold = against_plan = None
            if replay["state"] == "valid":
                delta = D(replay["decision"]["delta"])
                against_hold = delta - D(replay["hold"]["delta"])
                hold.append(against_hold)
                if replay["plan"]:
                    against_plan = delta - D(replay["plan"]["delta"])
                    plan.append(against_plan)
            filled, note = _actual(db, row, replay, now)
            if filled is not None:
                actual.append(D(filled))
            rows.append(
                dict(
                    row,
                    state=replay["state"],
                    channel=replay["channel"],
                    reason=replay.get("reason"),
                    vs_hold=money(against_hold),
                    vs_plan=money(against_plan),
                    actual=filled,
                    actual_note=note,
                )
            )
    return dict(
        as_of=now,
        days=days,
        horizon=horizon,
        slippage=slippage,
        total=len(rows),
        truncated=len(cases) > len(rows),
        pending=sum(r["state"] == "pending" for r in rows),
        missing=sum(r["state"] == "missing" for r in rows),
        vs_hold=_distribution(hold),
        vs_plan=_distribution(plan),
        actual=_distribution(actual),
        rows=rows,
    )
