"""Versioned budget commands. Preview uses the exact write path and rolls back."""

import json
import time
from decimal import Decimal as D
from fastapi import APIRouter
from pydantic import Field
from app.api.ledger import Payload
from app.ledger import budgets, plans, store
from app.ledger.core import check, money, number, text, plain, replay
from app.local_store import connect

router = APIRouter(prefix="/api/v2/budgets", tags=["budgets"])


class Command(Payload):
    version: int = Field(ge=0)
    request_id: str = Field(min_length=8, max_length=100)
    amount: str
    preview: bool = False


class Period(Command):
    at: str


class Limit(Command):
    plan_id: int = Field(gt=0, lt=2**63)
    batch_id: int | None = Field(None, gt=0, lt=2**63)


class Adjustment(Command):
    note: str
    subtract: bool = False
    acknowledge: bool = False


class Return(Command):
    trade_id: int = Field(gt=0, lt=2**63)
    reverse: bool = False


def write(command, mutate):
    payload = type(command).__name__ + command.model_dump_json(exclude={"preview"})
    with connect(write=True) as db:
        prior = db.execute(
            "SELECT * FROM budget_requests WHERE key=?", (command.request_id,)
        ).fetchone()
        if prior:
            check(
                prior["payload"] == payload and not command.preview,
                "请求编号已经用于另一项操作",
                409,
            )
            return json.loads(prior["response"])
        store.require_version(db, command.version)
        state = budgets.summary(db)
        pid = state["period"]["id"] if state["period"] else None
        check(pid or isinstance(command, Period), "请先设置总预算", 409)
        amount = number(
            command.amount, "金额", 2, isinstance(command, (Period, Adjustment))
        )
        mutate(db, pid, state, amount)
        if command.preview:
            result = budgets.summary(db)
            db.rollback()
            return result
        result = store.finish(db)
        db.execute(
            "INSERT INTO budget_requests VALUES(?,?,?)",
            (command.request_id, payload, json.dumps(result)),
        )
        return result


@router.get("")
def read():
    with connect() as db:
        return budgets.summary(db)


@router.post("/periods")
def period(q: Period):
    def apply(db, pid, state, amount):
        check(D(state["prior_delta"]) == 0, "请先核对上期差额", 409)
        budgets.start_period(db, q.at, amount)

    return write(q, apply)


@router.post("/limits")
def limit(q: Limit):
    def apply(db, pid, state, amount):
        check(any(p["id"] == q.plan_id for p in state["plans"]), "找不到该计划", 404)
        if q.batch_id:
            batch = plans.require_batch(db, q.batch_id)
            check(batch["plan_id"] == q.plan_id, "批次与计划不匹配", 409)
            db.execute(
                "UPDATE plan_batches SET budget=? WHERE id=?",
                (money(amount), q.batch_id),
            )
            entries = store.active(db)
            replay(entries)
            plans.recalculate(db, entries)
        plans.touch(db, q.plan_id)
        db.execute(
            "INSERT INTO budget_changes(period_id,plan_id,batch_id,amount,note,created) VALUES(?,?,?,?,?,?)",
            (
                pid,
                q.plan_id,
                q.batch_id,
                money(amount),
                "批次上限" if q.batch_id else "计划上限",
                int(time.time()),
            ),
        )

    return write(q, apply)


@router.post("/adjustments")
def adjust(q: Adjustment):
    def apply(db, pid, state, amount):
        note = text(q.note, 180)
        check(note and (amount or q.acknowledge), "请填写调整金额和原因")
        if q.acknowledge:
            baseline = D(state["period"]["prior_net"]) + D(state["prior_delta"])
            db.execute(
                "UPDATE budget_periods SET prior_net=? WHERE id=?",
                (money(baseline), pid),
            )
            note = "已核对上期差额 " + state["prior_delta"] + "　" + note
        db.execute(
            "INSERT INTO budget_changes(period_id,amount,note,created) VALUES(?,?,?,?)",
            (pid, money(-amount if q.subtract else amount), note, int(time.time())),
        )

    return write(q, apply)


@router.post("/replenishments")
def replenish(q: Return):
    def apply(db, pid, state, amount):
        sale = next((s for s in state["sales"] if s["id"] == q.trade_id), None)
        check(sale, "请刷新并确认有效卖出流水", 409)
        available = D(sale["reversible"] if q.reverse else sale["remaining"])
        check(amount <= available, "超出本次可冲回或可回补金额", 409)
        budgets.record_return(
            db,
            pid,
            q.trade_id,
            sale["sequence"],
            -amount if q.reverse else amount,
            "手动冲回" if q.reverse else "确认回补",
        )

    return write(q, apply)


class FeeBand(Payload):
    from_amount: str
    fee: str


class Allocation(Payload):
    batch_id: int = Field(gt=0, lt=2**63)
    price: str
    step: str
    fee: str
    rate: str = "0"
    minimum_fee: str = "0"
    tiers: list[FeeBand] = Field(default_factory=list, max_length=20)


class Basket(Payload):
    version: int = Field(ge=0)
    items: list[Allocation] = Field(min_length=1, max_length=50)


@router.post("/allocate")
def allocate(q: Basket):
    """What-if only. Never reserve funds from a collection of hypothetical fills."""
    from decimal import localcontext
    from app.ledger.sizing import Fees
    from app.ledger.settlement import settle

    with connect() as db, localcontext() as ctx:
        ctx.prec = 54
        store.require_version(db, q.version)
        state = budgets.summary(db)
        check(state["period"], "请先设置总预算", 409)
        available = max(D(state["balance"]), D(0))
        groups = {p["id"]: D(p["balance"] or "0") for p in state["plans"]}
        batches = {b["id"]: b for b in state["batches"]}
        result = []
        for line in q.items:
            batch = batches.pop(line.batch_id, None)
            check(batch, "批次重复或不存在", 409)
            group = batch["plan_id"]
            cap = max(D(0), min(D(batch["available"]), available, groups[group]))
            step = number(line.step, "最小单位")
            if batch["asset"].startswith("etf:"):
                check(step % 1 == 0, "场内基金须按整份核对交易单位")
            price = number(line.price, "假设报价")
            fees = Fees(line.model_dump())
            quantity = fees.maximum(price, step, cap)
            gross = D(money(quantity * price))
            fee = fees.cost(gross) if quantity else D(0)
            total = settle("buy", gross, fee).cash
            check(total <= cap, "费用超过剩余额度")
            available -= total
            groups[group] -= total
            result.append(
                dict(
                    batch_id=line.batch_id,
                    quantity=plain(quantity),
                    fee=money(fee),
                    cash=money(total),
                    remaining=money(available),
                    reason=batch["reason"]
                    or ("不足最小单位" if not quantity else None),
                )
            )
        return dict(items=result, remaining=money(available))
