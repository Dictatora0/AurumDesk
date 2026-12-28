"""Keep the v2 ledger DDL immutable. Upgrade only known versions with a verified snapshot."""

import hashlib
import time

DDL = (
    """CREATE TABLE ledger_entries(
 id INTEGER PRIMARY KEY AUTOINCREMENT, sequence INTEGER NOT NULL, asset TEXT NOT NULL,
 at TEXT NOT NULL, side TEXT NOT NULL, data TEXT NOT NULL, created INTEGER NOT NULL,
 previous INTEGER UNIQUE REFERENCES ledger_entries, state TEXT NOT NULL DEFAULT 'active',
 batch TEXT, line INTEGER, changed INTEGER)""",
    "CREATE INDEX ledger_order ON ledger_entries(state,at,sequence)",
    """CREATE TABLE ledger_quotes(
 id INTEGER PRIMARY KEY,asset TEXT NOT NULL,at TEXT NOT NULL, data TEXT NOT NULL,
 created INTEGER NOT NULL, revoked INTEGER)""",
    """CREATE TABLE ledger_imports(
 token TEXT PRIMARY KEY, file_hash TEXT NOT NULL, filename TEXT NOT NULL, created INTEGER NOT NULL,
 version INTEGER NOT NULL, payload TEXT NOT NULL, confirmed INTEGER)""",
    "CREATE UNIQUE INDEX ledger_done ON ledger_imports(file_hash) WHERE confirmed IS NOT NULL",
)
DIGEST = hashlib.sha256("\n".join(DDL).encode()).hexdigest()


def install(db):
    for sql in DDL:
        db.execute(sql)
    db.execute(
        "INSERT INTO schema_migrations VALUES(2,?,?)", (DIGEST, int(time.time()))
    )


def migrations():
    from . import (
        plan_schema,
        fund_schema,
        review_schema,
        notification_schema,
        channel_schema,
        budget_schema,
        decision_schema,
        account_schema,
    )

    # The order and SQL of a published version must never change.
    return (
        ("ledger", DDL),
        ("plans", plan_schema.DDL),
        ("funds", fund_schema.DDL),
        ("review", review_schema.DDL),
        ("notifications", notification_schema.DDL),
        ("channels", channel_schema.DDL),
        ("budgets", budget_schema.DDL),
        ("decisions", decision_schema.DDL),
        ("accounts", account_schema.DDL),
    )


def checksum(ddl):
    return hashlib.sha256("\n".join(ddl).encode()).hexdigest()


def install_after(db, version):
    for index, (_, ddl) in enumerate(migrations(), 2):
        if index <= version:
            continue
        for sql in ddl:
            db.execute(sql)
        db.execute(
            "INSERT INTO schema_migrations VALUES(?,?,?)",
            (index, checksum(ddl), int(time.time())),
        )


def upgrade(path, digest):
    from app.local_store import connect, snapshot, verify

    steps = migrations()
    target = [(1, digest)] + [
        (idx, checksum(ddl)) for idx, (_, ddl) in enumerate(steps, 2)
    ]

    def versions(db):
        return [
            tuple(row)
            for row in db.execute(
                "SELECT version,checksum FROM schema_migrations ORDER BY version"
            )
        ]

    with connect(path) as db:
        rows = versions(db)
    if rows == target:
        return
    if not rows or rows != target[: len(rows)]:
        raise ValueError("工作库版本或校验信息不匹配，已停止升级")
    step = steps[len(rows) - 1][0]
    snapshot(path, path.parent / "backups" / f"before-{step}-{time.time_ns()}.db")
    with connect(path, write=True) as db:
        if versions(db) == target:
            return
        if versions(db) != rows:
            raise ValueError("迁移期间数据库版本发生变化")
        install_after(db, len(rows))
        verify(db)
