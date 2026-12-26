"""Version 5. These records are independent of the user's trade journal."""

import hashlib
import time

DDL = (
    """CREATE TABLE simulation_runs(
    id INTEGER PRIMARY KEY, created INTEGER NOT NULL, strategy TEXT NOT NULL,
    data_version TEXT NOT NULL, fee INTEGER NOT NULL, slippage INTEGER NOT NULL,
    start TEXT NOT NULL, end TEXT NOT NULL, horizon INTEGER NOT NULL, result TEXT NOT NULL,
    UNIQUE(strategy,data_version,fee,slippage,start,end,horizon))""",
    """CREATE TABLE forecast_snapshots(
    id INTEGER PRIMARY KEY, issued INTEGER NOT NULL, model TEXT NOT NULL, origin TEXT NOT NULL,
    target TEXT NOT NULL, data_version TEXT NOT NULL, reference REAL NOT NULL,
    point REAL NOT NULL, lower REAL NOT NULL, upper REAL NOT NULL, samples INTEGER NOT NULL,
    UNIQUE(model,origin,target))""",
    "CREATE INDEX review_prices ON quotes(symbol,ts,received)",
)
DIGEST = hashlib.sha256("\n".join(DDL).encode()).hexdigest()


def install(db):
    for statement in DDL:
        db.execute(statement)
    db.execute(
        "INSERT INTO schema_migrations VALUES(5,?,?)", (DIGEST, int(time.time()))
    )
