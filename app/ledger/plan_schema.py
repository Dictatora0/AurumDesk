"""Add plans without rewriting the checksums of versions one and two."""

import hashlib
import time

DDL = (
    """CREATE TABLE plans(
        id INTEGER PRIMARY KEY, asset TEXT NOT NULL, name TEXT NOT NULL,
        reference TEXT NOT NULL, created INTEGER NOT NULL, version INTEGER NOT NULL,
        paused INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE plan_batches(
        id INTEGER PRIMARY KEY, plan_id INTEGER NOT NULL REFERENCES plans,
        ordinal INTEGER NOT NULL, target TEXT NOT NULL, budget TEXT,
        spent TEXT NOT NULL DEFAULT '0.00', completion TEXT CHECK(completion IN ('manual','budget')),
        hit INTEGER NOT NULL DEFAULT 0, last_quote INTEGER REFERENCES quotes,
        UNIQUE(plan_id,ordinal))""",
    """CREATE TABLE trade_links(
        trade_id INTEGER PRIMARY KEY REFERENCES ledger_entries,
        batch_id INTEGER NOT NULL REFERENCES plan_batches)""",
    """CREATE TABLE plan_hits(
        event_id INTEGER NOT NULL REFERENCES alert_events,
        batch_id INTEGER NOT NULL REFERENCES plan_batches, PRIMARY KEY(event_id,batch_id))""",
)
DIGEST = hashlib.sha256("\n".join(DDL).encode()).hexdigest()


def install(db):
    for sql in DDL:
        db.execute(sql)
    db.execute(
        "INSERT INTO schema_migrations VALUES(3,?,?)", (DIGEST, int(time.time()))
    )
