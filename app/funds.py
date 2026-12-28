"""Independent price streams for exchange ETFs and published feeder NAVs."""

import asyncio
from datetime import datetime, date
from decimal import Decimal as D
import time

from app.collectors.funds import CATALOG, fetch, instrument, price_for
from app.collectors.markets import SH
from app.local_store import connect, next_public_id, preference
from app.market_quality import (
    ETF_TTL,
    NAV_TRIGGER_DAYS,
    NAV_VALUATION_DAYS,
    assess,
    etf_session as session,
)
from app.monitoring.events import queue, quiet_period
from app.monitoring.plan_alerts import evaluate_plans
from app.monitoring.recovery import disconnected
from config import OFFLINE


def local(ts):
    return datetime.fromtimestamp(ts, SH)


def latest(db, key):
    return db.execute(
        """SELECT q.*,n.day,n.revision,n.known_at,n.received AS nav_received,
        n.reason AS nav_reason,f.enabled,f.error FROM fund_feeds f
        JOIN quotes q ON q.id=f.quote_id AND q.symbol=f.asset
        LEFT JOIN fund_nav_versions n ON n.quote_id=q.id AND n.asset=q.symbol WHERE f.asset=?""",
        (key,),
    ).fetchone()


def quote_data(q, now, *, after, offline):
    if not q:
        return None
    item = assess(
        q["symbol"],
        q,
        now,
        after=after,
        offline=offline,
        enabled=q["enabled"],
        error=q["error"],
    )
    item.update(
        price=price_for(q["symbol"], str(q["price"])),
        at=q["day"] or local(q["ts"]).strftime("%Y-%m-%d %H:%M:%S"),
        mode="share",
        auto=True,
    )
    return item


def update_feed(db, key, now, error=None, quote_id=None):
    db.execute(
        """INSERT INTO fund_feeds(asset,last_poll,error,error_since,last_ok,quote_id) VALUES(?,?,?,?,?,?)
        ON CONFLICT(asset) DO UPDATE SET last_poll=excluded.last_poll,error=excluded.error,
        last_ok=coalesce(excluded.last_ok,last_ok),quote_id=coalesce(excluded.quote_id,quote_id),
        error_since=CASE WHEN excluded.error IS NOT NULL THEN coalesce(error_since,excluded.error_since) END""",
        (key, now, error, now if error else None, None if error else now, quote_id),
    )


def evaluate_rules(db, key, q, now):
    price = D(str(q["price"]))
    asset = instrument(key)
    night = quiet_period(db, now)
    for rule in db.execute(
        "SELECT * FROM fund_rules WHERE enabled AND asset=?", (key,)
    ).fetchall():
        below = rule["direction"] == "below"
        limit = D(rule["threshold"])
        hit = price <= limit if below else price >= limit
        if hit == bool(rule["hit"]):
            continue
        db.execute("UPDATE fund_rules SET hit=? WHERE id=?", (hit, rule["id"]))
        if not hit:
            continue
        kind = (q["day"] + " 单位净值") if asset.share else "场内价"
        msg = f"{asset.label} · {kind} {price_for(key, str(price))} 元/份 {'≤' if below else '≥'} {rule['threshold']}"
        job = None if night else queue(db, now, "基金到价 · " + asset.name, msg)
        db.execute(
            """INSERT INTO alert_events(id,at,rule,quote_id,contract,level,value,message,reason,night,notification)
            VALUES(?,?,?,?,'',1,?,?,?,?,?)""",
            (
                next_public_id(db, "alert_events"),
                now,
                f"fund:{rule['id']}",
                q["id"],
                float(price),
                msg,
                "quiet" if night else "send",
                night,
                job,
            ),
        )


def record(sample, now, *, backfill=False):
    key = sample.asset
    asset = instrument(key)
    price = price_for(key, sample.price)
    day = date.fromisoformat(sample.day)
    age = (local(now).date() - day).days
    with connect(write=True) as db:
        state = db.execute("SELECT * FROM fund_feeds WHERE asset=?", (key,)).fetchone()
        if state and (
            not state["enabled"] or (asset.share and (state["last_poll"] or 0) > now)
        ):
            return
        if disconnected(db, now):
            return
        old = latest(db, key)
        after = int(preference(db, "live_after", "0"))
        if age < 0:
            return update_feed(db, key, now, "日期晚于本机时间")
        if asset.share:
            if sample.ts is not None:
                raise ValueError("单位净值不能用推算时间")
            previous = db.execute(
                """SELECT * FROM fund_nav_versions WHERE asset=? AND day=?
                ORDER BY revision DESC LIMIT 1""",
                (key, sample.day),
            ).fetchone()
            if previous and previous["price"] == price:
                return update_feed(db, key, now)
            revision = previous["revision"] + 1 if previous else 1
            current = not old or sample.day >= old["day"]
            new_day = not old or sample.day > old["day"]
            reason = (
                "revision"
                if previous
                else "history"
                if backfill or not new_day or age > NAV_TRIGGER_DAYS
                else "new"
            )
            trigger = reason == "new"
            ts = now
            contract = f"{sample.day}/{revision}"
            quality = "ok"
        else:
            ts = sample.ts
            if not ts or local(ts).date() != day or ts > now or day.weekday() >= 5:
                return update_feed(db, key, now, "场内报价时间无效")
            if old and ts <= old["ts"]:
                if ts == old["ts"] and D(str(old["price"])) == D(price):
                    return update_feed(db, key, now)
                return update_feed(db, key, now, "时间倒退或同秒冲突")
            if (
                old
                and age == 0
                and local(old["ts"]).date() == day
                and abs(D(price) / D(str(old["price"])) - 1) > D(".2")
            ):
                return update_feed(db, key, now, "价格偏离前值")
            trigger = (
                not backfill
                and session(ts)
                and session(now)
                and now - ts <= ETF_TTL
                and ts >= after
            )
            if not trigger and (local(ts).hour < 15 or age > NAV_VALUATION_DAYS):
                return update_feed(db, key, now, "非交易窗口或报价过期")
            # The exchange also publishes snapshots after 15:00. Keep those for
            # valuation but never turn them into fresh crossing events.
            current = True
            contract = ""
            quality = "ok" if trigger else "close"
        qid = db.execute(
            """INSERT INTO quotes(symbol,contract,ts,received,price,source,quality)
            VALUES(?,?,?,?,?,?,?)""",
            (key, contract, ts, now, float(price), asset.source, quality),
        ).lastrowid
        if asset.share:
            db.execute(
                """INSERT INTO fund_nav_versions(asset,day,revision,price,known_at,received,quote_id,reason)
                VALUES(?,?,?,?,?,?,?,?)""",
                (key, sample.day, revision, price, now, now, qid, reason),
            )
        update_feed(db, key, now, quote_id=qid if current else None)
        if trigger:
            q = latest(db, key)
            if assess(key, q, now, after=after)["eligible"]:
                evaluate_rules(db, key, q, now)
                evaluate_plans(db, q, now, asset=key)
        return qid


def overview(db):
    now = int(time.time())
    rows = {r["asset"]: r for r in db.execute("SELECT * FROM fund_feeds")}
    after = int(preference(db, "live_after", "0"))
    offline = disconnected(db, now)
    items = []
    for key, item in CATALOG.items():
        state = dict(rows.get(key, {}))
        q = quote_data(latest(db, key), now, after=after, offline=offline)
        error = state.get("error")
        active = bool(state.get("enabled", 1))
        live = bool(q and not item.share and q["eligible"])
        history = [
            dict(r)
            for r in db.execute(
                """SELECT day,price,known_at,received,revision,reason
            FROM fund_nav_versions WHERE asset=? ORDER BY received DESC,rowid DESC LIMIT 12""",
                (key,),
            )
        ]
        stale = bool(
            q
            and (
                q["known_at"] > now
                or not 0
                <= (local(now).date() - date.fromisoformat(q["at"][:10])).days
                <= NAV_VALUATION_DAYS
            )
        )
        items.append(
            dict(
                key=key,
                kind=item.kind,
                name=item.name,
                share=item.share,
                code=item.code,
                source=item.source,
                precision=item.precision,
                quote=q,
                live=live,
                enabled=active,
                stale=stale,
                last_poll=state.get("last_poll"),
                last_ok=state.get("last_ok"),
                error=error,
                since=state.get("error_since"),
                history=history,
            )
        )
    return dict(
        items=items,
        rules=[dict(r) for r in db.execute("SELECT * FROM fund_rules ORDER BY id")],
        orders=[
            dict(r) for r in db.execute("SELECT * FROM fund_orders ORDER BY id DESC")
        ],
    )


def interval(item, now):
    if item.share:
        return 900 if 17 <= local(now).hour <= 23 else 3600
    return 30 if session(now) else 3600


def due(now):
    with connect() as db:
        if disconnected(db, now):
            return []
        rows = {r["asset"]: r for r in db.execute("SELECT * FROM fund_feeds")}
        return [
            key
            for key, i in CATALOG.items()
            if key not in rows
            or (
                rows[key]["enabled"]
                and (
                    not rows[key]["last_poll"]
                    or now - rows[key]["last_poll"] >= interval(i, now) - 1
                )
            )
        ]


def poll(key):
    try:
        sample = fetch(key)
        if sample.asset != key:
            raise ValueError("代码不一致")
        record(sample, int(time.time()))
    except Exception as err:
        with connect(write=True) as db:
            update_feed(
                db,
                key,
                int(time.time()),
                "报价未通过校验" if isinstance(err, ValueError) else "采集失败",
            )


async def collect():
    if OFFLINE:
        return
    keys = await asyncio.to_thread(due, int(time.time()))
    await asyncio.gather(*(asyncio.to_thread(poll, k) for k in keys))
