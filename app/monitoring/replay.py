"""Read-only preview of a new rule, assuming immediate successful submissions."""

from collections import deque
from datetime import datetime

from app.collectors.markets import SH, TTL
from .events import crossing, delivery_reason, measure, quiet_period, trigger_level


def preview(db, rule, days, now):
    start = now - days * 86400
    symbol = rule["symbol"]
    counts = dict(send=0, quiet=0, cooldown=0, major=0)
    states, observed = {}, set()
    recent = deque(maxlen=8)
    samples = eligible = 0
    first = last = None
    for q in db.execute(
        """SELECT id, symbol, contract, ts, received, price FROM quotes
        WHERE symbol=? AND quality='ok' AND ts>=? AND ts<=received
          AND received BETWEEN ? AND ? AND received-ts<=?
        ORDER BY received,id""",
        (symbol, start - TTL[symbol], start, now, TTL[symbol]),
    ):
        at, contract = q["received"], q["contract"]
        samples += 1
        first = at if first is None else first
        last = at
        observed.add(datetime.fromtimestamp(at, SH).date())
        value, _ = measure(db, q, rule, replay=True)
        if value is None:
            continue
        eligible += 1
        old, sent = states.get(contract, (0, None))
        level = trigger_level(rule, value)
        if crossing(old, level):
            reason = delivery_reason(rule, at, quiet_period(db, at), sent, level)
            counts[reason] += 1
            counts["major"] += level == 2
            if reason == "send":
                sent = at
            recent.appendleft(
                dict(at=at, contract=contract, value=value, level=level, reason=reason)
            )
        states[contract] = (level, sent)
    return dict(
        days=days,
        start=start,
        end=now,
        first=first,
        last=last,
        observed_days=len(observed),
        samples=samples,
        eligible=eligible,
        missing_base=samples - eligible,
        counts=counts,
        recent=list(recent),
    )
