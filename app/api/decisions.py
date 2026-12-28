"""Local personal decisions. No path to a trading or notification service."""

import time
from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import Field

from app.analyzers import personal_decision as decisions
from app.api.ledger import Payload
from app.ledger import store
from app.ledger.core import check
from app.local_store import connect

router = APIRouter(prefix="/api/v2/decisions", tags=["decisions"])
Key = Annotated[int, Field(gt=0, lt=2**63)]


class Change(Payload):
    version: int = Field(ge=0)


class Goal(Change):
    asset: str
    kind: Literal["price", "cap", "drawdown"]
    value: str
    channel: str | None = None


class Tier(Payload):
    from_amount: str
    fee: str


class Preview(Payload):
    side: Literal["buy", "sell"]
    asset: str
    event_id: Key | None = None
    batch_id: Key | None = None
    goal_id: Key | None = None
    channel: str | None = None
    price: str | None = None
    quantity: str | None = None
    step: str | None = None
    fee: str | None = None
    rate: str | None = None
    minimum_fee: str | None = None
    tiers: list[Tier] | None = Field(None, max_length=20)
    limit: str | None = None
    sellable: str | None = None
    change_pct: str | None = None
    digest: str | None = None

    def calculate(self, db):
        args = self.model_dump(exclude_none=True, exclude={"digest"})
        return decisions.preview(db, args, int(time.time()))


class Outcome(Payload):
    trade_id: Key | None = None
    reason: str | None = None


@router.get("/goals")
def goals():
    with connect() as db:
        return dict(version=store.version(db), goals=decisions.goals(db))


@router.post("/goals")
def add(goal: Goal):
    with connect(write=True) as db:
        store.require_version(db, goal.version)
        key = decisions.add_goal(
            db, goal.asset, goal.channel, goal.kind, goal.value, int(time.time())
        )
        return dict(id=key, version=store.bump(db))


@router.post("/goals/{key}/disable")
def disable(key: Key, change: Change):
    with connect(write=True) as db:
        store.require_version(db, change.version)
        check(
            db.execute(
                "UPDATE reduction_goals SET disabled=? WHERE id=? AND disabled IS NULL",
                (int(time.time()), key),
            ).rowcount,
            "条件不存在或已停用",
            409,
        )
        return dict(id=key, version=store.bump(db))


@router.post("/preview")
def preview(request: Preview):
    with connect() as db:
        return request.calculate(db)


@router.post("/save")
def save(request: Preview):
    with connect(write=True) as db:
        result = request.calculate(db)
        check(
            request.digest is None or request.digest == result["digest"],
            "试算依据已变，请重新核对",
            409,
        )
        return decisions.save(db, result)


@router.post("/discover")
def discover():
    # Most ticks see the same conditions. Acquire a writer only on a transition
    # and recalculate from that transaction before persisting the decision.
    with connect() as db:
        items = decisions.discover(db, int(time.time()), read_only=True)
        if items is not None:
            return dict(items=items)
    with connect(write=True) as db:
        return dict(items=decisions.discover(db, int(time.time())))


@router.get("/history")
def history(before_id: Key | None = None):
    with connect() as db:
        return dict(items=decisions.history(db, before_id))


@router.get("/{key}")
def detail(key: Key):
    with connect() as db:
        return decisions.detail(db, key, int(time.time()))


@router.post("/{key}/outcomes")
def outcome(key: Key, result: Outcome):
    with connect(write=True) as db:
        return decisions.outcome(
            db, key, result.trade_id, result.reason, int(time.time())
        )
