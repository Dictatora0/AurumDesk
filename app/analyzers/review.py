"""Time-ordered prediction audit. A retrospective replay never creates live records."""

from collections import deque
from datetime import datetime, date, timedelta
from statistics import median, quantiles, fmean
import hashlib
import json
import time

from app.collectors.markets import SH
from app.local_store import connect, preference
from app.trading_calendar import closure

MODEL = "weekly-quantiles-v1"
PERIOD = timedelta(days=7)


def version(data):
    return hashlib.sha256(
        json.dumps(
            data, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def versions(db, now):
    return [
        dict(r)
        for r in db.execute(
            """SELECT day,open,close,available,revision FROM
          (SELECT * FROM daily_bars UNION ALL SELECT * FROM bar_revisions)
          WHERE available<=? AND day<=? AND close>0 ORDER BY day,revision""",
            (now, str(datetime.fromtimestamp(now, SH).date())),
        )
    ]


def estimate(origin, training, pairs):
    # Use only exact 7-calendar-day pairs whose outcomes are already in the prefix.
    if len(pairs) < 30:
        return None
    ratios = [x[1]["close"] / x[0]["close"] for x in pairs]
    scale = training["close"]
    deciles = quantiles(ratios, n=10, method="inclusive")
    return dict(
        origin=str(origin),
        target=str(origin + PERIOD),
        model=MODEL,
        samples=len(pairs),
        reference=scale,
        point=round(scale * median(ratios), 4),
        lower=round(scale * deciles[0], 4),
        upper=round(scale * deciles[-1], 4),
    )


def walk(bars, *, last_only=False):
    pairs = deque(maxlen=60)
    last = max(bars, default=None)
    for d, r in sorted(bars.items()):
        if d - PERIOD in bars:
            pairs.append((bars[d - PERIOD], r))
        if last_only and d != last:
            continue
        point = estimate(d, r, pairs)
        if point:
            if last_only:
                point["data_version"] = version([r, list(pairs)])
            yield point


def enabled(db):
    return preference(db, "forecast_capture", "1") == "1"


def capture(db, now):
    if not enabled(db):
        return False
    local = datetime.fromtimestamp(now, SH)
    bars = {date.fromisoformat(r["day"]): r for r in versions(db, now)}
    if not bars:
        return False
    day = max(bars)
    if (local.date() - day).days > 3 or (day == local.date() and local.hour < 16):
        return False
    result = next(walk(bars, last_only=True), None)
    if not result:
        return False
    return bool(
        db.execute(
            """INSERT INTO forecast_snapshots
        (issued,model,origin,target,data_version,reference,point,lower,upper,samples)
        VALUES(:issued,:model,:origin,:target,:data_version,:reference,:point,:lower,:upper,:samples)
        ON CONFLICT(model,origin,target) DO NOTHING""",
            dict(result, issued=now),
        ).rowcount
    )


def capture_latest():
    now = int(time.time())
    today = datetime.fromtimestamp(now, SH).date()
    with connect() as db:
        if not enabled(db):
            return
        last = db.execute(
            "SELECT day FROM daily_bars WHERE day BETWEEN ? AND ? AND available<=? ORDER BY day DESC LIMIT 1",
            (str(today - timedelta(days=3)), str(today), now),
        ).fetchone()
        if not last or db.execute(
            "SELECT 1 FROM forecast_snapshots WHERE model=? AND origin=?", (MODEL, last[0])
        ).fetchone():
            return
    with connect(write=True) as db:
        capture(db, int(time.time()))


def outcome(target, today, bars):
    if target > today:
        return "pending"
    if target in bars:
        return "valid"
    if closure(target):
        return "closed"
    return "pending" if target == today else "missing"


def summarize(predictions, bars, today):
    counts = dict(pending=0, valid=0, missing=0, closed=0)
    rows = []
    errors = []
    baseline = []
    inside = 0
    for f in predictions:
        target = date.fromisoformat(f["target"])
        status = outcome(target, today, bars)
        counts[status] += 1
        actual = None
        if status == "valid":
            actual = bars[target]["close"]
            errors.append(abs(f["point"] - actual))
            baseline.append(abs(f["reference"] - actual))
            inside += int(f["lower"] <= actual <= f["upper"])
        rows.append(
            dict(f, status=status, actual=actual, holiday=closure(target) is True)
        )
    n = len(errors)
    due = n + counts["missing"]
    return dict(
        **counts,
        rows=rows[::-1][:60],
        total=len(rows),
        missing_rate=round(counts["missing"] * 100 / due, 2) if due else None,
        coverage=round(100 * inside / n, 2) if n else None,
        mae=round(fmean(errors), 4) if n else None,
        baseline_mae=round(fmean(baseline), 4) if n else None,
    )


def forecast(db, now):
    today = datetime.fromtimestamp(now, SH).date()
    past = versions(db, now)
    live = [
        dict(r)
        for r in db.execute(
            """SELECT * FROM forecast_snapshots WHERE issued<=? AND model=? ORDER BY origin""",
            (now, MODEL),
        )
    ]
    bars = {date.fromisoformat(r["day"]): r for r in past}
    # Initial versions only in the illustrative sequence. Revisions must not be
    # inserted retroactively into its training sets. Live scoring uses current truth.
    original = {date.fromisoformat(r["day"]): r for r in past if r["revision"] == 1}
    return dict(
        model=MODEL,
        live=summarize(live, bars, today),
        replay=summarize(walk(original), original, today),
    )
