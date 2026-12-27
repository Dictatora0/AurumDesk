"""Commit an observed batch. The menu, browser and rules share these identities."""

from datetime import datetime
import json
import time
import os

from app.collectors.markets import (
    DOM,
    SPOT,
    CNY,
    FX,
    FUT,
    SKEW,
    TTL,
    UNITS,
    Tick,
    closed,
    contract_for,
)
from app.collectors.global_gold import GlobalGoldCollector
from app.local_store import connect, preference
from app.monitoring.events import evaluate, dispatch
from app.monitoring.plan_alerts import evaluate_plans
from app.monitoring.recovery import disconnected, record_feeds, native_meta
from config import settings


def current(db, symbol):
    return db.execute(
        """SELECT q.* FROM market_state m JOIN quotes q ON q.id=m.quote_id
        WHERE m.symbol=?""",
        (symbol,),
    ).fetchone()


def fresh(row, now):
    return (
        row is not None
        and row["quality"] == "ok"
        and 0 <= now - row["ts"] <= TTL[row["symbol"]]
        and not closed(row["symbol"], now)
    )


def paired(left, right, now):
    return (
        fresh(left, now) and fresh(right, now) and abs(left["ts"] - right["ts"]) <= SKEW
    )


def comparable_spread(dom, spot, fx, converted, at):
    """Compare only a conversion derived from these exact inputs, as known at at."""
    for row, symbol in zip((dom, spot, fx, converted), (DOM, SPOT, FX, CNY)):
        if (
            not row
            or row["symbol"] != symbol
            or row["quality"] != "ok"
            or row["received"] > at
            or not 0 <= at - row["ts"] <= TTL[symbol]
        ):
            return None
    times = (dom["ts"], spot["ts"], fx["ts"])
    gap = max(times) - min(times)
    if (
        gap > SKEW
        or converted["spot_id"] != spot["id"]
        or converted["fx_id"] != fx["id"]
        or converted["ts"] != max(spot["ts"], fx["ts"])
    ):
        return None
    return dict(
        domestic=dom["price"],
        converted=converted["price"],
        at=max(times),
        gap=gap,
        value=dom["price"] - converted["price"],
        spot_id=spot["id"],
        fx_id=fx["id"],
        domestic_id=dom["id"],
    )


def accept(db, tick, now):
    old = current(db, tick.symbol)
    quality = "ok"
    if tick.ts > now:
        quality = "future"
    elif (
        now - tick.ts > TTL[tick.symbol]
        or closed(tick.symbol, now)
        or closed(tick.symbol, tick.ts)
    ):
        quality = "delayed"
    elif old and tick.symbol == FUT and tick.contract < old["contract"]:
        quality = "expired_contract"
    elif old and tick.contract == old["contract"] and tick.ts <= old["ts"]:
        if tick.ts == old["ts"] and tick.price == old["price"] and tick.symbol != CNY:
            return None
        # A new FX or spot input can share the same composite timestamp.
        if not (tick.symbol == CNY and tick.ts == old["ts"]):
            quality = "late"
    elif (
        old
        and old["contract"] == tick.contract
        and now - old["ts"] < 43200
        and abs(tick.price / old["price"] - 1)
        > settings.price_guard_relative_deviation_threshold
    ):
        quality = "outlier"
    if quality == "delayed":
        recent = db.execute(
            "SELECT ts,price FROM quotes WHERE symbol=? AND contract=? AND quality='delayed' ORDER BY id DESC LIMIT 1",
            (tick.symbol, tick.contract),
        ).fetchone()
        if recent and tuple(recent) == (tick.ts, tick.price):
            return None
    insert = db.execute(
        """INSERT OR IGNORE INTO quotes(symbol,contract,ts,received,price,source,quality,spot_id,fx_id)
        VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            tick.symbol,
            tick.contract,
            tick.ts,
            now,
            tick.price,
            tick.source,
            quality,
            tick.spot_id,
            tick.fx_id,
        ),
    )
    if not insert.rowcount or quality != "ok":
        return None
    db.execute(
        "INSERT OR REPLACE INTO market_state VALUES(?,?)",
        (tick.symbol, insert.lastrowid),
    )
    return current(db, tick.symbol)


def project_domestic(db, q, converted):
    """Old analyses see only verified domestic ticks. A companion source is never averaged in."""
    timestamp = datetime.fromtimestamp(q["ts"]).isoformat(" ", timespec="microseconds")
    idx = db.execute(
        """INSERT INTO domestic_price_history(timestamp,price_cny_per_gram,source_count,created_at)
        VALUES(?,?,1,?)""",
        (
            timestamp,
            q["price"],
            datetime.fromtimestamp(q["received"]).isoformat(
                " ", timespec="microseconds"
            ),
        ),
    ).lastrowid
    rows = [
        (
            idx,
            "eastmoney" if "东方财富" in q["source"] else "sge_au9999",
            q["price"],
            1,
            timestamp,
        )
    ]
    if converted:
        rows.append((idx, "comparison_only", converted["price"], 1, timestamp))
    db.executemany(
        """INSERT INTO domestic_price_sources(price_history_id,source_name,price_cny_per_gram,is_valid,created_at)
        VALUES(?,?,?,?,?)""",
        rows,
    )


def ingest(ticks, errors=None, now=None):
    now = int(time.time()) if now is None else now
    changes = {}
    if len({t.symbol for t in ticks}) != len(ticks) or any(
        t.symbol == CNY for t in ticks
    ):
        raise ValueError("每个采集轮次只接受每个源的一笔原始报价")
    with connect(write=True) as db:
        after = int(preference(db, "live_after", "0"))
        offline = disconnected(db, now)
        for t in ticks:
            if offline or (t.ts < after and not closed(t.symbol, now)):
                continue
            q = accept(db, t, now)
            if q:
                changes[t.symbol] = q
        spot, fx = current(db, SPOT), current(db, FX)
        inputs_ok = not set(errors or {}).intersection({FX, SPOT}) and paired(
            spot, fx, now
        )
        inputs_ok = inputs_ok and min(spot["ts"], fx["ts"]) >= after
        if (SPOT in changes or FX in changes) and inputs_ok:
            value = GlobalGoldCollector.convert_to_cny_per_gram(
                spot["price"], fx["price"]
            )
            tick = Tick(
                CNY,
                value,
                max(spot["ts"], fx["ts"]),
                "XAU/USD × USD/CNY ÷ 31.1034768",
                spot_id=spot["id"],
                fx_id=fx["id"],
            )
            q = accept(db, tick, now)
            if q:
                changes[CNY] = q
        if DOM in changes:
            cn = changes[DOM]
            evaluate_plans(db, cn, now)
            converted = current(db, CNY)
            project_domestic(
                db,
                cn,
                converted
                if inputs_ok
                and comparable_spread(cn, spot, fx, converted, now) is not None
                else None,
            )
        groups = {SPOT: [], DOM: [], FUT: []}
        for symbol, q in changes.items():
            if symbol != FX:
                group = SPOT if symbol == CNY else symbol
                groups[group].extend(evaluate(db, q, now, SPOT not in changes))
        for group, triggers in groups.items():
            dispatch(db, now, group, triggers)
        # Throttle off-hours requests even when a duplicate quote is discarded.
        attempted = sorted({t.symbol for t in ticks}.union(errors or {}))
        db.executemany(
            "INSERT OR REPLACE INTO preferences VALUES(?,?)",
            [("polled:" + name, str(now)) for name in attempted],
        )
        record_feeds(db, attempted, changes, errors or {}, now, after)
        status = dict(
            attempted=attempted,
            updated=list(changes),
            errors=errors or {},
            pid=os.getpid(),
            native=json.dumps(native_meta(db))
            if preference(db, "native")
            else "offline",
            interval=settings.collection_interval,
        )
        db.execute(
            "INSERT INTO cycles(at,status) VALUES(?,?)", (now, json.dumps(status))
        )
    return {symbol: dict(row) for symbol, row in changes.items()}


def snapshot(db, now=None, *, pulse=None):
    now = int(time.time()) if now is None else now
    latest = db.execute("SELECT * FROM cycles ORDER BY id DESC LIMIT 1").fetchone()
    status = json.loads(latest["status"]) if latest else {}
    items = {}
    after = int(preference(db, "live_after", "0"))
    meta = pulse if pulse is not None else native_meta(db)
    connected = 0 <= now - meta.get("at", 0) <= 15
    offline = connected and meta.get("network") == "offline"
    for symbol, unit in UNITS.items():
        row = current(db, symbol)
        if not row:
            row = db.execute(
                "SELECT * FROM quotes WHERE symbol=? AND quality='delayed' ORDER BY ts DESC LIMIT 1",
                (symbol,),
            ).fetchone()
        state = "live" if fresh(row, now) else "stale" if row else "missing"
        if row and row["ts"] < after:
            state = "stale"
        if row and row["symbol"] == FUT and row["contract"] != contract_for(now):
            state = "stale"
        if closed(symbol, now):
            state = "closed"
        elif offline or symbol in status.get("errors", {}):
            state = "error"
        items[symbol] = {
            **(dict(row) if row else {}),
            "symbol": symbol,
            "state": state,
            "unit": unit,
        }

    def comparable(a, b):
        return a["state"] == b["state"] == "live" and abs(a["ts"] - b["ts"]) <= SKEW

    cny = items[CNY]
    if (
        not comparable(items[SPOT], items[FX])
        or cny["state"] != "live"
        or cny.get("spot_id") != items[SPOT].get("id")
        or cny.get("fx_id") != items[FX].get("id")
    ):
        cny["state"] = "unavailable"
    spread = premium = None
    if comparable(items[DOM], cny):
        pair = comparable_spread(items[DOM], items[SPOT], items[FX], cny, now)
        if pair:
            spread = pair["value"]
            premium = 100 * spread / cny["price"]
    last = db.execute(
        "SELECT id,title,status,created,updated FROM outbox ORDER BY id DESC LIMIT 1"
    ).fetchone()
    notice = None
    if last:
        from app.monitoring.notifications import delivery_status

        notice = dict(last)
        notice["status"] = delivery_status(last["status"], notice.pop("updated"), now)
    return dict(
        latest_notice=notice,
        native=meta if connected else None,
        version=latest["id"] if latest else 0,
        at=latest["at"] if latest else None,
        errors=status.get("errors", {}),
        items=items,
        spread=spread,
        premium=premium,
        start=preference(db, "start", "23:00"),
        end=preference(db, "end", "07:00"),
        permission=meta.get("permission") if connected else "菜单栏未连接",
        notify=settings.enable_notification,
    )
