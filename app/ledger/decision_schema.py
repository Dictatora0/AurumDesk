"""v9. Personal thresholds and append-only observations of decisions and results."""

DDL = (
    """CREATE TABLE reduction_goals(
        id INTEGER PRIMARY KEY, asset TEXT NOT NULL, channel TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('price','cap','drawdown')), value TEXT NOT NULL,
        created INTEGER NOT NULL, disabled INTEGER)""",
    """CREATE TABLE decision_snapshots(
        id INTEGER PRIMARY KEY, trigger_key TEXT NOT NULL, digest TEXT NOT NULL,
        visible_at INTEGER NOT NULL, ledger_version INTEGER NOT NULL, event_id INTEGER,
        asset TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('buy','sell')),
        inputs TEXT NOT NULL, result TEXT NOT NULL, automatic INTEGER NOT NULL,
        UNIQUE(trigger_key,digest))""",
    "CREATE INDEX decision_dates ON decision_snapshots(visible_at,id)",
    """CREATE TABLE decision_displays(
        trigger_key TEXT PRIMARY KEY NOT NULL,
        snapshot_id INTEGER NOT NULL REFERENCES decision_snapshots)""",
    """CREATE TABLE decision_outcomes(
        id INTEGER PRIMARY KEY, decision_id INTEGER NOT NULL REFERENCES decision_snapshots,
        created INTEGER NOT NULL, trade_id INTEGER UNIQUE REFERENCES ledger_entries,
        sequence INTEGER, reason TEXT,
        CHECK((trade_id IS NULL AND sequence IS NULL AND reason IS NOT NULL)
          OR (trade_id IS NOT NULL AND sequence IS NOT NULL AND reason IS NULL)))""",
    "CREATE INDEX decision_results ON decision_outcomes(decision_id,id)",
    *(
        f"""CREATE TRIGGER immutable_{table}_{action} BEFORE {action} ON {table}
            BEGIN SELECT RAISE(ABORT,'不可改写决策历史'); END"""
        for table in ("decision_snapshots", "decision_outcomes")
        for action in ("UPDATE", "DELETE")
    ),
)
