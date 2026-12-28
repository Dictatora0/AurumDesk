"""All changes run in one immediate transaction, with optimistic UI versions."""

import json
import time
from decimal import Decimal as D
from datetime import datetime
from app.collectors.markets import SH
from app.local_store import preference
from .core import check, money, plain, unit_cost, replay


def version(db):
    return int(preference(db, "ledger_version", "0"))


def require_version(db, expected):
    check(expected == version(db), "账本已变化，请刷新后重新核对", 409)


def bump(db):
    value = version(db) + 1
    db.execute(
        "INSERT OR REPLACE INTO preferences VALUES('ledger_updated',?)",
        (datetime.now(SH).isoformat(timespec="microseconds"),),
    )
    db.execute(
        "INSERT OR REPLACE INTO preferences VALUES('ledger_version',?)", (str(value),)
    )
    return value


def active(db):
    return [
        {
            **json.loads(row["data"]),
            **{k: row[k] for k in ("id", "sequence", "previous", "batch", "line")},
        }
        for row in db.execute(
            "SELECT * FROM ledger_entries WHERE state='active' ORDER BY at,sequence"
        )
    ]


def previous_position(db):
    row = db.execute(
        "SELECT * FROM position_state ORDER BY updated_at DESC LIMIT 1"
    ).fetchone()
    if not row or row["quantity_gram"] <= 0:
        return None
    q = D(str(row["quantity_gram"]))
    avg = D(str(row["avg_cost_price"])) if row["avg_cost_price"] is not None else None
    # Older summaries stored floats. Prefer their original price only when
    # representable by the new form, otherwise keep the cent-rounded total.
    price = plain(avg)
    if price and (len(price.partition(".")[2]) > 8 or avg >= D("1e12")):
        price = None
    return dict(
        quantity=plain(q),
        amount=money(q * avg) if avg is not None else None,
        unit_price=price,
        at=str(row["updated_at"])[:19],
        target=row["target_quantity_gram"],
    )


def gold_enabled(db):
    return preference(db, "ledger_gold") == "1"


def account_mode(db):
    return preference(db, "account_mode") == "1"


def bind_accounts(db, entries, *, preview=False):
    """The unique channel label acts as account alias, e.g. 工行·储蓄 or 工行·长期."""
    if not account_mode(db):
        return
    ids = {}
    for entry in entries:
        name = entry["channel"]
        if name not in ids:
            row = db.execute(
                "SELECT id FROM ledger_accounts WHERE name=?", (name,)
            ).fetchone()
            ids[name] = (
                row[0]
                if row
                else -(len(ids) + 1)
                if preview
                else db.execute(
                    "INSERT INTO ledger_accounts(name) VALUES(?)", (name,)
                ).lastrowid
            )
        entry["account_id"] = ids[name]


def insert(db, entry, previous=None, batch=None, line=None):
    entry = entry.copy()
    bind_accounts(db, [entry])
    sequence = (
        previous["sequence"]
        if previous
        else db.execute(
            "SELECT coalesce(max(sequence),0)+1 FROM ledger_entries"
        ).fetchone()[0]
    )
    columns = "sequence,asset,at,side,data,created,previous,batch,line"
    args = [
        sequence,
        entry["key"],
        entry["at"],
        entry["side"],
        json.dumps(entry, ensure_ascii=False),
        int(time.time()),
        previous["id"] if previous else None,
        batch,
        line,
    ]
    # The migration harness also writes fixtures on old schemas.
    if "account_id" in entry:
        columns += ",account_id"
        args.append(entry["account_id"])
    placeholders = ",".join("?" for _ in args)
    row = db.execute(
        f"INSERT INTO ledger_entries({columns}) VALUES({placeholders})", args
    )
    return row.lastrowid


def activate(db, entries, approved=False):
    if not gold_enabled(db) and any(e["key"] == "gold" for e in entries):
        check(
            not previous_position(db) or approved,
            "请先核对旧持仓，再确认切换到新账本",
            409,
        )
        db.execute("INSERT OR REPLACE INTO preferences VALUES('ledger_gold','1')")


def finish(db):
    from .plans import recalculate

    entries = active(db)
    replay(entries)
    recalculate(db, entries)
    return {"version": bump(db)}


def amend(db, key, entry=None):
    previous = db.execute(
        "SELECT * FROM ledger_entries WHERE id=? AND state='active'", (key,)
    ).fetchone()
    check(previous is not None, "流水已更正或撤销，请刷新", 409)
    if entry:
        check(
            entry["key"] == previous["asset"], "更换资产请先撤销原流水，再重新登记", 409
        )
    db.execute(
        "UPDATE ledger_entries SET state=?,changed=? WHERE id=?",
        ("corrected" if entry else "void", int(time.time()), key),
    )
    if entry:
        new_id = insert(db, entry, previous, previous["batch"], previous["line"])
        if entry["side"] == "buy":
            db.execute(
                "UPDATE trade_links SET trade_id=? WHERE trade_id=?", (new_id, key)
            )
    if entry and entry["side"] == "buy":
        db.execute(
            """UPDATE fund_orders SET trade_id=?,updated=?
            WHERE trade_id=? AND status='confirmed' AND channel=? AND at<=?""",
            (new_id, int(time.time()), key, entry["channel"], entry["at"]),
        )
    # A correction to a different channel or to before the application
    # invalidates the receipt. Never recreate a reservation implicitly.
    db.execute(
        "UPDATE fund_orders SET status='reversed',updated=? WHERE trade_id=?",
        (int(time.time()), key),
    )
    if previous["side"] == "sell":
        from .budgets import reconcile_returns

        reconcile_returns(db, previous["sequence"], key)
    db.execute("DELETE FROM trade_links WHERE trade_id=?", (key,))
    return finish(db)


def position(db):
    entries = [e for e in active(db) if e["key"] == "gold"]
    h = replay(entries).get("gold")
    quantity = h.quantity if h else D(0)
    avg = unit_cost(h.cost, quantity) if h else None
    old = previous_position(db)
    return dict(
        has_position=quantity > 0,
        quantity_gram=float(quantity),
        avg_cost_price=float(avg) if avg is not None else None,
        target_quantity_gram=old["target"] if old else None,
        notes=None,
        updated_at=preference(db, "ledger_updated", None),
        ledger_version=version(db),
        source="ledger",
        realized=money(h.realized) if h else "0.00",
    )


def audit(db, limit=30, offset=0):
    return [
        {
            **json.loads(row["data"]),
            "id": row["id"],
            "state": row["state"],
            "batch": row["batch"],
            "line": row["line"],
            "changed": datetime.fromtimestamp(row["changed"], SH).isoformat(
                timespec="seconds"
            ),
            "previous": row["previous"],
        }
        for row in db.execute(
            "SELECT * FROM ledger_entries WHERE state!='active' ORDER BY changed DESC,id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
    ]
