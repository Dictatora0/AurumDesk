"""Local controls for watched funds, crossing rules and subscription receipts."""

import time
from typing import Literal

from fastapi import APIRouter, Query
from pydantic import Field

from app import funds
from app.api.plans import Change, Toggle
from app.collectors.funds import instrument, price_for
from app.ledger import plans, store, budgets
from app.ledger.core import check, money, normalize, number, text, when
from app.local_store import connect

router = APIRouter(prefix="/api/v2/funds", tags=["funds"])


class Watch(Toggle):
    asset: str


class Rule(Change):
    asset: str
    direction: Literal["below", "above"]
    threshold: str


class Order(Change):
    asset: str
    batch_id: int | None = Field(default=None, gt=0, lt=2**63)
    at: str
    amount: str
    channel: str


class Match(Change):
    trade_id: int = Field(gt=0, lt=2**63)
    accept_difference: bool = False
    link: bool = True


@router.post("/orders/{key}/match")
def match(key: int, q: Match):
    with connect(write=True) as db:
        store.require_version(db, q.version)
        budgets.match_order(db, key, q.trade_id, q.accept_difference, q.link)
        return dict(id=q.trade_id, **store.finish(db))


class Receipt(Change):
    distinct: bool = False
    at: str
    amount: str
    quantity: str
    fee: str
    external_id: str = ""
    link: bool = True


@router.get("")
def read():
    with connect() as db:
        return dict(version=store.version(db), **funds.overview(db))


def expire(db, rules):
    db.executemany(
        """UPDATE outbox SET status='expired',detail='该基金或规则已停用'
        WHERE status='pending' AND id IN (SELECT notification FROM alert_events WHERE rule=?)""",
        [(key,) for key in rules],
    )


@router.post("/watch")
def watch(w: Watch):
    instrument(w.asset)
    with connect(write=True) as db:
        store.require_version(db, w.version)
        db.execute(
            """INSERT INTO fund_feeds(asset,enabled) VALUES(?,?)
            ON CONFLICT(asset) DO UPDATE SET enabled=excluded.enabled,last_poll=NULL""",
            (w.asset, w.enabled),
        )
        if not w.enabled:
            expire(
                db,
                [
                    "fund:" + str(r[0])
                    for r in db.execute(
                        "SELECT id FROM fund_rules WHERE asset=?", (w.asset,)
                    )
                ]
                + [
                    "plan:" + str(r[0])
                    for r in db.execute(
                        "SELECT id FROM plans WHERE asset=?", (w.asset,)
                    )
                ],
            )
        return dict(version=store.bump(db))


@router.post("/rules")
def add(rule: Rule):
    value = price_for(rule.asset, rule.threshold)
    with connect(write=True) as db:
        store.require_version(db, rule.version)
        row = db.execute(
            "INSERT OR IGNORE INTO fund_rules(asset,direction,threshold) VALUES(?,?,?)",
            (rule.asset, rule.direction, value),
        )
        check(row.rowcount, "已有相同提醒", 409)
        return dict(id=row.lastrowid, version=store.bump(db))


@router.post("/rules/{key}")
def enable(key: int, change: Toggle):
    with connect(write=True) as db:
        store.require_version(db, change.version)
        row = db.execute(
            "UPDATE fund_rules SET enabled=? WHERE id=?", (change.enabled, key)
        )
        check(row.rowcount, "提醒不存在", 404)
        if not change.enabled:
            expire(db, [f"fund:{key}"])
        return dict(version=store.bump(db))


@router.delete("/rules/{key}")
def delete(key: int, version: int = Query(ge=0)):
    with connect(write=True) as db:
        store.require_version(db, version)
        row = db.execute("DELETE FROM fund_rules WHERE id=?", (key,))
        check(row.rowcount, "提醒不存在", 404)
        expire(db, [f"fund:{key}"])
        return dict(version=store.bump(db))


@router.post("/orders")
def order(o: Order):
    check(instrument(o.asset).share, "待确认申购仅适用于联接基金")
    at, channel, amount = (
        when(o.at),
        text(o.channel),
        money(number(o.amount, "申购金额", 2)),
    )
    check(channel, "请填写渠道")
    with connect(write=True) as db:
        store.require_version(db, o.version)
        if o.batch_id:
            batch = plans.require_batch(db, o.batch_id)
            check(
                batch["asset"] == o.asset and not batch["completion"],
                "请核对份额类别和批次状态",
                409,
            )
        row = db.execute(
            """INSERT INTO fund_orders(asset,batch_id,amount,channel,at,status,updated)
            VALUES(?,?,?,?,?,'pending',?)""",
            (o.asset, o.batch_id, amount, channel, at, int(time.time())),
        )
        return dict(id=row.lastrowid, version=store.bump(db))


def pending(db, key, version):
    store.require_version(db, version)
    row = db.execute(
        "SELECT * FROM fund_orders WHERE id=? AND status='pending'", (key,)
    ).fetchone()
    check(row, "申购已处理或不存在", 409)
    return row


@router.post("/orders/{key}/cancel")
def cancel(key: int, change: Change):
    with connect(write=True) as db:
        pending(db, key, change.version)
        db.execute(
            "UPDATE fund_orders SET status='cancelled',updated=? WHERE id=?",
            (int(time.time()), key),
        )
        return dict(version=store.bump(db))


@router.post("/orders/{key}/confirm")
def confirm(key: int, receipt: Receipt):
    with connect(write=True) as db:
        order = pending(db, key, receipt.version)
        if not receipt.distinct:
            check(
                not any(
                    r["order_id"] == key
                    for r in budgets.pending_matches(db, store.active(db))
                ),
                "存在可关联的同渠道成交，请核对已有流水",
                409,
            )
        i = instrument(order["asset"])
        check(text(receipt.fee), "请填写实际手续费，免手续费填 0")
        e = normalize(
            dict(
                kind=i.kind,
                code=i.code,
                share=i.share,
                side="buy",
                basis="net",
                channel=order["channel"],
                at=receipt.at,
                quantity=receipt.quantity,
                amount=receipt.amount,
                fee=receipt.fee,
                external_id=receipt.external_id,
                note=f"申购确认 #{key}",
            )
        )
        check(e["at"] >= order["at"], "确认时间不能早于申购时间")
        trade = store.insert(db, e)
        if receipt.link and order["batch_id"]:
            plans.link(db, order["batch_id"], trade)
        db.execute(
            """UPDATE fund_orders SET status='confirmed',trade_id=?,updated=? WHERE id=?""",
            (trade, int(time.time()), key),
        )
        return dict(id=trade, **store.finish(db))
