"""v4. Preserve both valuation dates and the time each NAV became observable."""

import hashlib
import time

DDL = (
    """CREATE TABLE fund_feeds(
       asset TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1,
       quote_id INTEGER REFERENCES quotes, last_poll INTEGER, last_ok INTEGER,
       error TEXT, error_since INTEGER)""",
    """CREATE TABLE fund_nav_versions(
       asset TEXT NOT NULL,day TEXT NOT NULL,revision INTEGER NOT NULL,price TEXT NOT NULL,
       known_at INTEGER NOT NULL,received INTEGER NOT NULL,quote_id INTEGER NOT NULL UNIQUE REFERENCES quotes,
       reason TEXT NOT NULL,PRIMARY KEY(asset,day,revision))""",
    """CREATE TABLE fund_rules(
       id INTEGER PRIMARY KEY AUTOINCREMENT,asset TEXT NOT NULL,direction TEXT NOT NULL,
       threshold TEXT NOT NULL,hit INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1,
       UNIQUE(asset,direction,threshold))""",
    """CREATE TABLE fund_orders(
       id INTEGER PRIMARY KEY,asset TEXT NOT NULL,batch_id INTEGER REFERENCES plan_batches,
       amount TEXT NOT NULL,channel TEXT NOT NULL,at TEXT NOT NULL,status TEXT NOT NULL,
       trade_id INTEGER UNIQUE REFERENCES ledger_entries,updated INTEGER NOT NULL)""",
    "CREATE INDEX fund_latest ON fund_nav_versions(asset,received DESC)",
    "CREATE INDEX event_delivery ON alert_events(notification)",
)
DIGEST = hashlib.sha256("\n".join(DDL).encode()).hexdigest()


def install(db):
    for sql in DDL:
        db.execute(sql)
    db.execute(
        "INSERT INTO schema_migrations VALUES(4,?,?)", (DIGEST, int(time.time()))
    )
