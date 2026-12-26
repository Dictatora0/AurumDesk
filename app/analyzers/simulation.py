"""Replay a versioned moving-average rule separately from logged buy signals."""

from datetime import date, timedelta
from statistics import fmean
import json

from app.trading_calendar import closure, CLOSURES
from app.collectors.markets import SH
from datetime import datetime
from .review import outcome, versions, version
from .weekly import midnight, ONE


def next_session(d):
    d += ONE
    while closure(d):
        d += ONE
    return d


def evaluate(entries, bars, end, horizon, fee=0, slippage=0, *, completed):
    valid = []
    gaps = []
    counts = dict(missing=0, pending=0, closed=0)
    f = fee / 10000
    s = slippage / 10000
    for item in entries:
        day = date.fromisoformat(item["entry"])
        target = day + timedelta(days=horizon)
        status = outcome(target, end, bars)
        price = item["price"]
        sample = dict(item, target=str(target))
        if target == end and completed and status == "pending":
            status = "missing"
        if day > end or (day == end and not completed and not price):
            status = "pending"
        elif not price or price <= 0:
            status = "missing"
        if status != "valid":
            counts[status] += 1
            gaps.append(dict(sample, status=status))
            continue
        close = bars[target]["close"]
        ratio = close / price
        net = ratio * (1 - s) * (1 - f) / ((1 + s) * (1 + f))
        valid.append(
            dict(
                sample,
                close=close,
                gross=round(100 * (ratio - 1), 5),
                net=round(100 * (net - 1), 5),
            )
        )
    return dict(
        rows=valid[::-1],
        gaps=gaps[::-1],
        valid=len(valid),
        count=len(entries),
        **counts,
        average=round(fmean(r["net"] for r in valid), 4) if valid else None,
        positive=round(100 * sum(r["net"] > 0 for r in valid) / len(valid), 2)
        if valid
        else None,
    )


def decisions(history, start, end, mode):
    # A decision at 18:00 precedes the next session's evening open. Never
    # decide on one day's closing quote and fill at that very same close.
    series = sorted(history, key=lambda r: (r["available"], r["revision"]))
    known = {}
    i = 0
    d = start
    unavailable = 0
    while d <= end:
        cutoff = midnight(d) + 18 * 3600
        while i < len(series) and series[i]["available"] <= cutoff:
            r = series[i]
            key = date.fromisoformat(r["day"])
            if key not in known or r["revision"] > known[key]["revision"]:
                known[key] = r
            i += 1
        if closure(d) is not True:
            window = []
            prev = d
            while len(window) < 20:
                if closure(prev) is not True:
                    if prev not in known:
                        break
                    window.append(known[prev]["close"])
                prev -= ONE
            if len(window) < 20:
                unavailable += 1
            else:
                fast, slow = fmean(window[:5]), fmean(window)
                qualifies = fast > slow if mode == "trend" else fast < slow
                if qualifies:
                    yield d, fast, slow
        d += ONE
    yield None, unavailable, None


def simulate(db, opts, end, now):
    start = end - timedelta(days=opts.window - 1)
    cutoff = min(now, midnight(end + ONE) - 1)
    completed = now >= midnight(end + ONE)
    decision_end = end if cutoff >= midnight(end) + 18 * 3600 else end - ONE
    signal_cutoff = datetime.fromtimestamp(cutoff + 1, SH).strftime("%Y-%m-%d %H:%M:%S")
    history = versions(db, cutoff)
    bars = {date.fromisoformat(r["day"]): r for r in history}
    signals = [
        dict(r)
        for r in db.execute(
            """SELECT id,timestamp,price_cny_per_gram AS price,
        substr(timestamp,1,10) AS entry FROM domestic_analysis_signals
        WHERE signal_type='buy' AND timestamp>=? AND timestamp<? AND
        (created_at IS NULL OR created_at<?) ORDER BY timestamp,id""",
            (str(start), signal_cutoff, signal_cutoff),
        )
    ]
    data_version = version([history, signals, str(decision_end), completed, CLOSURES])
    strategy = f"ma5-20-{opts.mode}-v1"
    params = dict(
        start=str(start),
        end=str(end),
        horizon=opts.horizon,
        fee=opts.fee,
        slippage=opts.slippage,
        data_version=data_version,
        strategy=strategy,
    )
    existing = db.execute(
        """SELECT * FROM simulation_runs WHERE strategy=:strategy AND data_version=:data_version
        AND fee=:fee AND slippage=:slippage AND start=:start AND end=:end AND horizon=:horizon""",
        params,
    ).fetchone()
    if existing:
        return unpack(existing)
    entries = []
    for d, a, b in decisions(history, start, decision_end, opts.mode):
        if d is None:
            unavailable = a
            break
        entry = next_session(d)
        entries.append(
            dict(
                decision=str(d),
                entry=str(entry),
                price=bars.get(entry, {}).get("open"),
                fast=round(a, 4),
                slow=round(b, 4),
            )
        )
    result = evaluate(
        entries, bars, end, opts.horizon, opts.fee, opts.slippage, completed=completed
    )
    result.update(
        unavailable=unavailable,
        signals=evaluate(signals, bars, end, opts.horizon, completed=completed),
    )
    row = db.execute(
        """INSERT INTO simulation_runs
        (strategy,data_version,fee,slippage,start,end,horizon,result,created)
        VALUES(:strategy,:data_version,:fee,:slippage,:start,:end,:horizon,:result,:created) RETURNING *""",
        dict(params, result=json.dumps(result, separators=(",", ":")), created=now),
    ).fetchone()
    return unpack(row)


def unpack(row):
    value = dict(row)
    return {**json.loads(value.pop("result")), **value}
