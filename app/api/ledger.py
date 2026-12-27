from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from app.local_store import connect
from app.ledger import store, valuation, imports, plans
from app.ledger.core import normalize, check

router = APIRouter(prefix="/api/v2", tags=["ledger"])


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Mutation(Payload):
    version: int = Field(ge=0)
    entry: dict
    approve_legacy: bool = False


class NewTrade(Mutation):
    batch_id: int | None = Field(default=None, gt=0, lt=2**63)


class Quote(Payload):
    version: int = Field(ge=0)
    asset: str
    mode: Literal["gram", "piece", "share"]
    price: str
    at: str
    source: str
    fee: str = "0"
    included: bool = False


class Preview(Payload):
    name: str = Field(max_length=200)
    content: str = Field(max_length=5600000)
    mapping: dict[str, str] = Field(default_factory=dict, max_length=20)
    replace: bool = False


class Match(Payload):
    line: int = Field(gt=0)
    order_id: int = Field(gt=0, lt=2**63)
    accept_difference: bool = False


class Confirmation(Payload):
    matches: list[Match] = Field(default_factory=list, max_length=3000)
    token: str = Field(max_length=64)
    approve_legacy: bool = False


@router.get("/ledger")
def read_ledger():
    with connect() as db:
        from app.ledger.budgets import pending_matches

        data = valuation.portfolio(db)
        return dict(
            **data,
            plans=plans.list_plans(db),
            matches=pending_matches(db, data["transactions"]),
        )


@router.get("/transactions")
def transactions():
    result = read_ledger()
    return {
        "items": result["transactions"],
        "audit": result["audit"],
        "version": result["version"],
    }


@router.post("/transactions")
def create(payload: NewTrade):
    e = normalize(payload.entry)
    with connect(write=True) as db:
        store.require_version(db, payload.version)
        store.activate(db, [e], payload.approve_legacy)
        key = store.insert(db, e)
        if payload.batch_id is not None:
            plans.link(db, payload.batch_id, key)
        return dict(id=key, **store.finish(db))


@router.put("/transactions/{key}")
def correct(key: int, payload: Mutation):
    e = normalize(payload.entry)
    with connect(write=True) as db:
        store.require_version(db, payload.version)
        return store.amend(db, key, e)


@router.delete("/transactions/{key}")
def cancel(key: int, version: int = Query(ge=0)):
    with connect(write=True) as db:
        store.require_version(db, version)
        return store.amend(db, key)


@router.post("/ledger/quotes")
def save_quote(q: Quote):
    with connect(write=True) as db:
        store.require_version(db, q.version)
        return valuation.set_quote(
            db, key=q.asset, **q.model_dump(exclude={"version", "asset"})
        )


@router.delete("/ledger/quotes/{key}")
def revoke(key: int, version: int = Query(ge=0)):
    import time

    with connect(write=True) as db:
        store.require_version(db, version)
        row = db.execute(
            "SELECT asset FROM ledger_quotes WHERE id=? AND revoked IS NULL", (key,)
        ).fetchone()
        check(row, "报价已失效", 409)
        db.execute(
            "UPDATE ledger_quotes SET revoked=? WHERE asset=? AND revoked IS NULL",
            (int(time.time()), row["asset"]),
        )
        return {"version": store.bump(db)}


@router.get("/imports/template.{fmt}")
def template(fmt: str):
    if fmt not in ("csv", "xlsx"):
        raise HTTPException(404)
    mime = (
        "text/csv"
        if fmt == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return Response(
        imports.template(fmt),
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="AurumDesk.{fmt}"'},
    )


@router.post("/imports/preview")
def import_preview(payload: Preview):
    return imports.preview(**payload.model_dump())


@router.post("/imports/confirm")
def import_confirm(payload: Confirmation):
    return imports.confirm(payload.token, payload.approve_legacy, payload.matches)
