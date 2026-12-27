"""v7. User-entered, side-specific prices are independent of monitored quotes."""

DDL = (
    """CREATE TABLE channel_quotes(
        id INTEGER PRIMARY KEY, asset TEXT NOT NULL, channel TEXT NOT NULL,
        at TEXT NOT NULL, source TEXT NOT NULL, ask TEXT, bid TEXT,
        created INTEGER NOT NULL, revoked INTEGER)""",
    "CREATE INDEX channel_latest ON channel_quotes(asset,channel,at DESC,id DESC)",
)
