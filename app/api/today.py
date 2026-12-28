"""Small on-demand personal view, never called by the native heartbeat."""

import time
from fastapi import APIRouter
from pydantic import Field
from app.collectors.funds import CATALOG
from app.collectors.markets import DOM, SPOT
from config import settings
from app.ledger import store, plans, budgets, projection
from app.ledger.core import check, text, number, plain, when
from app.ledger.performance import report
from app.local_store import connect
from app.market import snapshot
from app.analyzers.weekly import spread_change
from .ledger import Payload

router = APIRouter(prefix="/api/v2/today", tags=["today"])


class ChannelQuote(Payload):
    version: int
    asset: str
    channel: str
    at: str
    source: str
    ask: str = ""
    bid: str = ""


@router.post("/quotes")
def enter_quote(q: ChannelQuote):
    asset, channel, source = text(q.asset), text(q.channel), text(q.source)
    check(channel and source and (q.ask or q.bid), "请填写渠道、来源和至少一个价格")
    ask = plain(number(q.ask, "买入报价")) if q.ask else None
    bid = plain(number(q.bid, "卖出报价")) if q.bid else None
    with connect(write=True) as db:
        store.require_version(db, q.version)
        check(
            asset == "gold"
            or asset in CATALOG
            or db.execute(
                "SELECT 1 FROM ledger_entries WHERE asset=? AND state='active'",
                (asset,),
            ).fetchone(),
            "请先登记该标的",
        )
        db.execute(
            """INSERT INTO channel_quotes(asset,channel,at,source,ask,bid,created)
                   VALUES(?,?,?,?,?,?,?)""",
            (asset, channel, when(q.at), source, ask, bid, int(time.time())),
        )
        return dict(version=store.bump(db))


@router.delete("/quotes/{key}")
def revoke(key: int, version: int):
    with connect(write=True) as db:
        store.require_version(db, version)
        check(
            db.execute(
                "UPDATE channel_quotes SET revoked=? WHERE id=? AND revoked IS NULL",
                (int(time.time()), key),
            ).rowcount,
            "该报价已变更",
            409,
        )
        return dict(version=store.bump(db))


@router.get("")
def today():
    with connect() as db:
        now = int(time.time())
        markets = snapshot(db, now)
        book = projection.read(db)
        entries = book.entries
        performance = report(db, now, markets=markets, book=book)
        groups = plans.list_plans(db)
        pending = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM fund_orders WHERE status='pending' ORDER BY at"
            )
        ]
        recent = [
            dict(row)
            for row in db.execute(
                "SELECT id,at,message,rule FROM alert_events ORDER BY id DESC LIMIT 8"
            )
        ]
        channels = [
            dict(row)
            for row in db.execute(
                """SELECT * FROM channel_quotes q WHERE revoked IS NULL AND id=(
            SELECT id FROM channel_quotes WHERE asset=q.asset AND channel=q.channel AND revoked IS NULL
            ORDER BY at DESC,id DESC LIMIT 1) ORDER BY at DESC"""
            )
        ]
        gaps = [
            dict(r)
            for r in db.execute(
                """SELECT * FROM (SELECT lag(at) OVER (ORDER BY id) previous,at
            FROM cycles WHERE at>?) WHERE at-previous>? ORDER BY at DESC LIMIT 5""",
                (now - 86400, settings.collection_interval * 2 + 10),
            )
        ]
        traces = {
            symbol: [
                list(row)
                for row in db.execute(
                    """SELECT ts,price FROM quotes WHERE symbol=? AND ts BETWEEN ? AND ?
            AND received<=? AND quality='ok' ORDER BY ts""",
                    (symbol, now - 3600, now, now),
                )
            ]
            for symbol in (DOM, SPOT)
        }
        budget = budgets.summary(db, entries)
        brief = {
            k: budget[k] for k in ("balance", "reserved", "prior_delta", "replenished")
        }
        brief["conflicts"] = len(budget["conflicts"])
        brief["unallocated"] = sum(
            1 for s in budget["sales"] if float(s["remaining"]) > 0
        )
        return dict(
            spread_change=spread_change(db, markets, now),
            budget=brief,
            as_of=now,
            gaps=gaps,
            traces=traces,
            ledger_version=store.version(db),
            markets=markets,
            performance=performance,
            channel_quotes=channels,
            plans=groups,
            tasks=dict(pending=pending, events=recent),
        )


@router.get("/calendar")
def economic_calendar():
    from app.analyzers.calendar import calendar

    with connect() as db:
        return calendar(db, int(time.time()))


@router.get("/banks")
def bank_quotes():
    from app.collectors.bank_gold import board

    return board()


class QuoteCost(Payload):
    id: int = Field(gt=0, lt=2**63)
    buy_fee: str = ""
    sell_fee: str = ""


class Comparison(Payload):
    quantity: str
    channels: list[QuoteCost] = Field(min_length=2, max_length=30)


@router.post("/compare")
def compare_quotes(request: Comparison):
    from app.analyzers.channel_comparison import compare_channels

    with connect() as db:
        return compare_channels(db, request, int(time.time()))
