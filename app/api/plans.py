"""Local-only plan editing, using the same optimistic version as the ledger."""

from fastapi import APIRouter, Query
from pydantic import Field

from app.api.ledger import Payload
from app.ledger import plans, store
from app.local_store import connect

router = APIRouter(prefix="/api/v2/plans", tags=["plans"])


class Batch(Payload):
    target: str
    budget: str | None = None


class Change(Payload):
    version: int = Field(ge=0)


class Plan(Change):
    asset: str = "gold"
    name: str
    reference: str
    batches: list[Batch] = Field(min_length=1, max_length=10)


class Link(Change):
    trade_id: int = Field(gt=0, lt=2**63)


class Toggle(Change):
    enabled: bool


@router.get("")
def read():
    with connect() as db:
        return dict(version=store.version(db), plans=plans.list_plans(db))


@router.get("/markers")
def chart():
    with connect() as db:
        return plans.markers(db)


@router.post("")
def save(plan: Plan):
    with connect(write=True) as db:
        store.require_version(db, plan.version)
        return plans.create(db, plan.name, plan.reference, plan.batches, plan.asset)


@router.post("/batches/{key}/links")
def associate(key: int, link: Link):
    with connect(write=True) as db:
        store.require_version(db, link.version)
        plans.link(db, key, link.trade_id)
        return store.finish(db)


@router.delete("/batches/{key}/links/{trade_id}")
def dissociate(key: int, trade_id: int, version: int = Query(ge=0)):
    with connect(write=True) as db:
        store.require_version(db, version)
        plans.unlink(db, key, trade_id)
        return store.finish(db)


@router.post("/batches/{key}/manual")
def complete(key: int, toggle: Toggle):
    with connect(write=True) as db:
        store.require_version(db, toggle.version)
        return plans.manual(db, key, toggle.enabled)


@router.post("/{key}/pause")
def pause(key: int, toggle: Toggle):
    with connect(write=True) as db:
        store.require_version(db, toggle.version)
        return plans.pause(db, key, toggle.enabled)
