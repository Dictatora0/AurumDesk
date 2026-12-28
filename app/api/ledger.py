from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from app.local_store import connect
from app.ledger import store, valuation, imports, plans, projection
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
def read_ledger(
    asset: str | None = None,
    side: Literal["buy", "sell", "opening"] | None = None,
    offset: int = Query(0, ge=0, lt=2**63),
    limit: int = Query(30, gt=0, le=200),
    channel: str | None = None,
):
    with connect() as db:
        from app.ledger.budgets import pending_matches

        book = projection.read(db)
        data = valuation.portfolio(
            db,
            book=book,
            asset_key=asset,
            side=side,
            offset=offset,
            limit=limit,
            channel=channel,
        )
        return dict(
            **data,
            plans=plans.list_plans(db),
            matches=pending_matches(db, book.entries),
        )


@router.get("/transactions")
def transactions(
    asset: str | None = None,
    side: Literal["buy", "sell", "opening"] | None = None,
    offset: int = Query(0, ge=0, lt=2**63),
    limit: int = Query(30, gt=0, le=200),
    channel: str | None = None,
    audit_only: bool = False,
):
    with connect() as db:
        if audit_only:
            return dict(items=store.audit(db, limit, offset), version=store.version(db))
        page = projection.transaction_page(
            projection.read(db), asset, side, offset, limit, channel
        )
        return dict(
            **page, audit=store.audit(db, limit, offset), version=store.version(db)
        )


@router.get("/transactions/candidates")
def candidates(
    asset: str,
    side: Literal["buy", "sell"],
    batch_id: int | None = Query(None, gt=0, lt=2**63),
    offset: int = Query(0, ge=0, lt=2**63),
    limit: int = Query(100, ge=1, le=200),
):
    """Fetch matching fills on demand even if they predate the first page."""
    with connect() as db:
        links = (
            dict(db.execute("SELECT trade_id,batch_id FROM trade_links"))
            if batch_id
            else {}
        )
        available, linked = [], []
        for row in reversed(projection.read(db).entries):
            if row["key"] != asset or row["side"] != side:
                continue
            group = links.get(row["id"])
            if group and group != batch_id:
                continue
            result = linked if group else available
            result.append(row)

        def brief(row):
            return {
                k: row[k] for k in ("id", "at", "channel", "unit", "quantity", "cash")
            }

        return dict(
            version=store.version(db),
            total=len(available),
            items=[brief(r) for r in available[offset : offset + limit]],
            linked=[brief(r) for r in linked],
        )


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
