"""Published times only. Event windows measure co-movement, never causality."""

from datetime import datetime
from app.collectors.markets import DOM, SPOT, FX, NY, TTL

# Dates in New York. The revised October 2027 FOMC session has no policy decision.
SCHEDULE = {
    "就业": (
        "https://www.bls.gov/schedule/news_release/empsit.htm",
        "08:30",
        "2026-11-06 2026-12-04 2027-01-08 2027-02-05 2027-03-05 2027-04-02 "
        "2027-05-07 2027-06-04 2027-07-02 2027-08-06 2027-09-03 2027-10-08 2027-11-05 2027-12-03",
    ),
    "CPI": (
        "https://www.bls.gov/schedule/news_release/cpi.htm",
        "08:30",
        "2026-11-10 2026-12-10 2027-01-13 2027-02-11 2027-03-10 2027-04-13 "
        "2027-05-12 2027-06-10 2027-07-14 2027-08-11 2027-09-14 2027-10-14 2027-11-10 2027-12-10",
    ),
    "FOMC": (
        "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
        "14:00",
        "2026-12-09 2027-01-27 2027-03-17 2027-04-28 2027-06-09 2027-07-28 2027-09-15 2027-11-17",
    ),
}
EVENTS = sorted(
    (
        int(datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=NY).timestamp()),
        kind,
        url,
    )
    for kind, (url, clock, days) in SCHEDULE.items()
    for day in days.split()
)


def movement(db, symbol, at):
    # Both endpoints must have been observable within their own windows.
    window = """SELECT ts,price FROM quotes WHERE symbol=? AND contract='' AND quality='ok'
        AND ts BETWEEN ? AND ? AND received BETWEEN ts AND ? AND received-ts<=?"""
    before = db.execute(
        window + " ORDER BY ts DESC,id DESC LIMIT 1",
        (symbol, at - 300, at - 1, at - 1, TTL[symbol]),
    ).fetchone()
    after = db.execute(
        window + " ORDER BY ts,id LIMIT 1",
        (symbol, at + 1800, at + 2100, at + 2100, TTL[symbol]),
    ).fetchone()
    if not before or not after:
        return None
    return dict(
        before=dict(before),
        after=dict(after),
        pct=round(100 * (after["price"] / before["price"] - 1), 4),
    )


def calendar(db, now):
    upcoming, recent = [], []
    for at, kind, url in EVENTS:
        item = dict(at=at, kind=kind, url=url)
        if at > now:
            upcoming.append(item)
        elif at >= now - 90 * 86400:
            recent.append(item)
    recent = recent[-3:][::-1]
    for event in recent:
        ready = now >= event["at"] + 2100
        event["status"] = "ready" if ready else "pending"
        event["changes"] = (
            {s: movement(db, s, event["at"]) for s in (SPOT, FX, DOM)} if ready else {}
        )
    return dict(
        as_of=now,
        verified="2026-12-27",
        through=EVENTS[-1][0],
        upcoming=upcoming[:6],
        recent=recent,
        expired=now >= EVENTS[-1][0],
    )
