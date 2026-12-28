"""v10. Preserve the basis of existing journals. New books start by account."""

DDL = (
    """CREATE TABLE ledger_accounts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE)""",
    "ALTER TABLE ledger_entries ADD COLUMN account_id INTEGER REFERENCES ledger_accounts",
    "CREATE INDEX ledger_account_order ON ledger_entries(account_id,asset,state,at,sequence)",
    "CREATE INDEX ledger_sequence ON ledger_entries(sequence)",
    "CREATE INDEX ledger_audit ON ledger_entries(changed DESC,id DESC) WHERE state!='active'",
    """INSERT INTO preferences(key,value)
        SELECT 'account_mode', CASE WHEN EXISTS(SELECT 1 FROM ledger_entries)
        THEN '0' ELSE '1' END""",
    "INSERT INTO preferences VALUES('ledger_id',lower(hex(randomblob(16))))",
    # This clock advances only on mutations to the journal. Monitor ticks do not
    # invalidate accounts. Replacements/voids also invalidate append checkpoints.
    """CREATE TABLE journal_clock (
        id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, rewrite INTEGER NOT NULL)""",
    "INSERT INTO journal_clock VALUES(1,0,0)",
    """CREATE TRIGGER journal_added AFTER INSERT ON ledger_entries BEGIN
        UPDATE journal_clock SET revision=revision+1 WHERE id=1;
    END""",
    *(
        f"""CREATE TRIGGER journal_{event.lower()} AFTER {event} ON ledger_entries BEGIN
            UPDATE journal_clock SET revision=revision+1,rewrite=rewrite+1 WHERE id=1;
        END"""
        for event in ("UPDATE", "DELETE")
    ),
    "DELETE FROM ledger_imports WHERE confirmed IS NULL",
)
