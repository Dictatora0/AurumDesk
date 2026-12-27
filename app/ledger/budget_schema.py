"""v8. Funds in the journal remain authoritative. Only user choices need new rows."""

DDL = (
    """CREATE TABLE budget_periods(
       id INTEGER PRIMARY KEY, at TEXT NOT NULL UNIQUE, initial TEXT NOT NULL,
       prior_net TEXT NOT NULL, created INTEGER NOT NULL)""",
    """CREATE TABLE budget_changes(
       id INTEGER PRIMARY KEY, period_id INTEGER NOT NULL REFERENCES budget_periods,
       plan_id INTEGER REFERENCES plans, batch_id INTEGER REFERENCES plan_batches,
       amount TEXT NOT NULL, note TEXT NOT NULL, created INTEGER NOT NULL)""",
    """CREATE TABLE budget_returns(
       id INTEGER PRIMARY KEY, period_id INTEGER NOT NULL REFERENCES budget_periods,
       trade_id INTEGER NOT NULL REFERENCES ledger_entries, sequence INTEGER NOT NULL,
       amount TEXT NOT NULL, reason TEXT NOT NULL, created INTEGER NOT NULL)""",
    "CREATE INDEX return_origin ON budget_returns(sequence,period_id)",
    """CREATE TABLE budget_requests(
       key TEXT PRIMARY KEY, payload TEXT NOT NULL, response TEXT NOT NULL)""",
)
