"""Read-only Mac lifecycle evidence. Launch registration is not proof of a login."""

from datetime import datetime
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.collectors.markets import SH
from app.local_store import connect, preference


def stamp(t):
    return datetime.fromtimestamp(t, SH).isoformat() if t else None


def report(db):
    events = json.loads(preference(db, "mac_events", "[]"))
    pairs = {
        "ac": ("power", "battery"),
        "screen_on": ("display", "screen_off"),
        "wake": ("sleep", "sleep"),
        "reconnected": ("network", "offline"),
    }
    pending = {}
    latest = {}
    active = False
    launches = 0
    for index, row in enumerate(events):
        kind, now = row["kind"], row["at"]
        if kind == "start":
            launches += 1
            pending.clear()
            active = False
        elif kind == "assert_on":
            active = True
        elif kind == "assert_off":
            if active and "battery" in pending:
                pending["battery"]["release_observed"] = True
            active = False
        elif kind in ("battery", "sleep", "offline", "screen_off"):
            pending[kind] = dict(begin=now)
            if kind == "battery":
                pending[kind].update(was_awake=active, release_observed=False)
        elif kind in pairs:
            key, origin = pairs[kind]
            event = pending.pop(origin, None)
            if event and event["begin"] <= now:
                latest[key] = (event, now, index)
    audit = dict(
        launches=launches,
        power=None,
        display=None,
        sleep=None,
        network=None,
        pending={k: stamp(v["begin"]) for k, v in pending.items()},
    )
    for key, (entry, end, index) in latest.items():
        start = entry.pop("begin")
        out = dict(start=stamp(start), end=stamp(end), seconds=end - start, **entry)
        audit[key] = out
        if key not in ("sleep", "network"):
            continue
        # Don't credit a subsequent session or another recovery for this transition.
        boundary = next(
            (
                e["at"]
                for e in events[index + 1 :]
                if e["kind"] in ("start", "sleep", "offline", "wake", "reconnected")
            ),
            2**62,
        )
        out["first_cycle"] = stamp(
            db.execute(
                "SELECT min(at) FROM cycles WHERE at>=? AND at<?", (end, boundary)
            ).fetchone()[0]
        )
        out["first_valid"] = {}
        for row in db.execute(
            """SELECT symbol,ts,received FROM quotes WHERE quality='ok'
             AND ts>=? AND received>=? AND received<? ORDER BY received,id""",
            (end, end, boundary),
        ):
            if row["symbol"] not in out["first_valid"]:
                out["first_valid"][row["symbol"]] = dict(
                    quote=stamp(row["ts"]),
                    received=stamp(row["received"]),
                    lag_seconds=row["received"] - end,
                )
        out["old_quote_events"] = db.execute(
            """SELECT count(*) FROM alert_events e
            JOIN quotes q ON e.quote_id=q.id WHERE e.at>=? AND e.at<? AND q.ts<?""",
            (end, boundary, end),
        ).fetchone()[0]
    return audit


if __name__ == "__main__":
    with connect() as db:
        print(json.dumps(report(db), indent=2, ensure_ascii=False))
