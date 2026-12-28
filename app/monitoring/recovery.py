"""Keep an audit trail of Mac transitions without recording network identifiers."""

import json
import sqlite3
from contextlib import contextmanager
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.collectors.markets import SPOT
from app.local_store import connect, preference
from config import settings


class NativeBusy(Exception):
    """The native transaction did not commit. Retrying its input is safe."""


@contextmanager
def native_write():
    # SQLite can wait both at BEGIN IMMEDIATE and at COMMIT. Leave headroom
    # below the menu bar's four-second HTTP timeout for both waits and the work.
    try:
        with connect(write=True, timeout=1) as db:
            yield db
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 0xFF in (
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_LOCKED,
        ):
            raise NativeBusy from exc
        raise


class MacEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9-]{1,48}$")
    at: int = Field(ge=1)
    kind: Literal[
        "start",
        "wake",
        "sleep",
        "screen_off",
        "screen_on",
        "offline",
        "reconnected",
        "ac",
        "battery",
        "assert_on",
        "assert_off",
        "overnight_on",
        "overnight_off",
    ]


def cutover(db, at, *, pulse=None):
    """A post-resume quote must have an upstream timestamp at or after the transition."""
    if at <= int(preference(db, "live_after", "0")):
        return
    db.execute("INSERT OR REPLACE INTO preferences VALUES('live_after',?)", (str(at),))
    from .notifications import recheck_conversions, render_pending, repair_conversions

    repair_conversions(db, at)
    recheck_conversions(db, at, pulse)

    # Revalidate each event. One bad conversion must not cancel an independent
    # spot alert in the same job. Never alter a submitted or in-flight attempt.
    for job in db.execute(
        """SELECT * FROM outbox o WHERE o.status='pending'
           AND EXISTS (SELECT 1 FROM alert_events WHERE notification=o.id)"""
    ).fetchall():
        render_pending(db, job)


# The service has one native owner. Keep just its last committed pulse in
# memory, tied to the exact checkpoint and database that produced it.
_last_pulse = None


def remember_contact(checkpoint, meta):
    global _last_pulse
    _last_pulse = (checkpoint, meta)


def contact_key(db):
    return (db.execute("PRAGMA database_list").fetchone()[2], preference(db, "native"))


def native_meta(db):
    key = contact_key(db)
    recent = _last_pulse
    if recent and recent[0] == key:
        return recent[1]
    return json.loads(key[1]) if key[1] else {}


def heartbeat(db, meta, events):
    old = json.loads(preference(db, "native", "{}"))
    recovered = False
    if events:
        log = json.loads(preference(db, "mac_events", "[]"))
        seen = {e["id"] for e in log}
        for event in events:
            if event["id"] in seen:
                continue
            seen.add(event["id"])
            row = {**event, "at": min(event["at"], meta["at"])}
            log.append(row)
            if row["kind"] in ("wake", "reconnected"):
                cutover(db, row["at"], pulse=meta)
                recovered = True
        db.execute(
            "INSERT OR REPLACE INTO preferences VALUES('mac_events',?)",
            (json.dumps(log[-256:]),),
        )
    if (
        old.get("network") == "offline"
        and meta.get("network") == "online"
        and not recovered
    ):
        cutover(db, meta["at"], pulse=meta)
        recovered = True
    if meta.get("network") == "offline" and old.get("network") != "offline":
        cutover(db, meta["at"], pulse=meta)
    elapsed = meta["at"] - old.get("at", 0)
    if events or not 0 <= elapsed < 60 or {**old, "at": meta["at"]} != meta:
        db.execute(
            "INSERT INTO preferences VALUES('native',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps(meta),),
        )
    return recovered


def disconnected(db, now):
    meta = native_meta(db)
    return meta.get("network") == "offline" and 0 <= now - meta["at"] <= 15


def record_feeds(db, attempted, changes, errors, now, after):
    """An idle round is not a successful poll. Keep the most recent outage for each source."""
    if not attempted and not changes:
        return
    feeds = json.loads(preference(db, "feed_status", "{}"))
    for symbol in attempted:
        item = feeds.setdefault(symbol, {})
        item["last_poll"] = now
        if symbol in errors:
            item.setdefault("since", now)
            item["error"] = errors[symbol]
        elif item.get("error"):
            item["last_outage"] = dict(
                start=item.pop("since"), end=now, reason=item.pop("error")
            )
    for symbol, q in changes.items():
        item = feeds.setdefault(symbol, {})
        item["last_valid"] = q["ts"]
        if after and item.get("first_after", 0) < after:
            item["first_after"] = now
    db.execute(
        "INSERT OR REPLACE INTO preferences VALUES('feed_status',?)",
        (json.dumps(feeds),),
    )


def runtime(db, state, now):
    native = state.get("native") or {}
    checks = []
    if not native:
        checks.append("菜单栏未连接")
    else:
        if not native.get("login"):
            checks.append("登录时启动未开启")
        if native.get("power") == "battery":
            checks.append("请接入电源")
        if not native.get("overnight"):
            checks.append("请在菜单栏打开夜间持续监控")
        if native.get("network") != "online":
            checks.append("等待网络连接")
    if not state["notify"] or state["permission"] != "authorized":
        checks.append("请允许本机通知")
    if state["start"] == state["end"]:
        checks.append("请设置夜间时段")
    elif native.get("overnight") and native.get("power") == "idle":
        from app.monitoring.events import quiet_period

        if quiet_period(db, now):
            checks.append("夜间防睡眠尚未生效")
    if state["items"][SPOT]["state"] != "live":
        checks.append("等待有效外盘报价")
    if not state["at"] or now - state["at"] > settings.collection_interval * 2 + 10:
        checks.append("等待采集恢复")
    after = int(preference(db, "live_after", "0"))
    events = json.loads(preference(db, "mac_events", "[]"))
    feeds = json.loads(preference(db, "feed_status", "{}"))
    sleep_gaps = []
    asleep = None
    for event in events:
        if event["kind"] == "sleep":
            asleep = event["at"]
        elif event["kind"] == "start":
            asleep = None
        elif event["kind"] == "wake":
            sleep_gaps.append(dict(start=asleep, end=event["at"], crossed=None))
            asleep = None
    return dict(
        checks=checks,
        sleep_gaps=list(reversed(sleep_gaps[-10:])),
        events=[dict(at=e["at"], kind=e["kind"]) for e in reversed(events[-30:])],
        after=after or None,
        feeds=feeds,
        recovered={
            k: f["first_after"]
            for k, f in feeds.items()
            if after and f.get("first_after", 0) >= after
        },
    )
