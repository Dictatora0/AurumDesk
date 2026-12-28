"""Offline book replacement. The original is locked until the final file is checked."""

from contextlib import closing, contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import stat
import tempfile
import time

from app.local_store import SCHEMA, connect, initialize, verify
from .schema import checksum, install_after, migrations


# Only these tables are copied. In particular, never copy an entire source
# schema or run DDL obtained from a backup. The optional original price tables
# predate the domestic series and may have fewer columns.
MONITOR = (
    "quotes",
    "market_state",
    "daily_bars",
    "bar_revisions",
    "sync_runs",
    "domestic_price_history",
    "domestic_price_sources",
    "domestic_source_diagnostics",
    "rules",
    "custom_alert_rules",
    "fund_feeds",
    "fund_nav_versions",
    "fund_rules",
)
LEGACY = {
    "price_history": {
        "id": "INTEGER PRIMARY KEY",
        "timestamp": "",
        "price_cny_per_gram": "",
        "source_count": "",
        "created_at": "",
    },
    "price_sources": {
        "id": "INTEGER PRIMARY KEY",
        "price_history_id": "INTEGER REFERENCES price_history",
        "source_name": "",
        "price_cny_per_gram": "",
        "is_valid": "",
        "created_at": "",
    },
}
RULE_STATE = """WHERE rule='domestic:spike'
    OR rule IN (SELECT 'rule:'||id FROM previous.rules)
    OR rule GLOB 'legacy:[0-9]*:*'"""
PREFERENCES = """SELECT key,value FROM previous.preferences
                 WHERE key IN ('start','end','forecast_capture')"""


def _file(path):
    if not path.is_absolute() or path != path.resolve(strict=True):
        raise ValueError("请使用不经过链接的绝对路径")
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != os.getuid()
    ):
        raise ValueError("请使用本人所有、没有链接的独立文件")
    return info


def _database(path):
    if path.suffix != ".db":
        raise ValueError("需要 .db 工作库")
    info = _file(path)
    if any(os.path.lexists(str(path) + ext) for ext in ("-wal", "-shm", "-journal")):
        raise ValueError("检测到 SQLite 日志，请正常关闭所有连接后重试，勿手动清除日志")
    return info


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _digest(path):
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def _copy(source, target):
    """Copy an open, locked file or a private snapshot, never overwrite."""
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as dest:
        shutil.copyfileobj(source, dest, length=1024 * 1024)
        dest.flush()
        os.fsync(dest.fileno())
    source.seek(0)
    expected = hashlib.file_digest(source, "sha256").hexdigest()
    if _digest(target) != expected:
        raise ValueError("文件复制校验失败")
    return expected


def _validate(db):
    verify(db)
    versions = [
        tuple(row)
        for row in db.execute(
            "SELECT version,checksum FROM schema_migrations ORDER BY version"
        )
    ]
    known = [(1, hashlib.sha256(SCHEMA.encode()).hexdigest())] + [
        (i, checksum(ddl)) for i, (_, ddl) in enumerate(migrations(), 2)
    ]
    if not versions or versions != known[: len(versions)]:
        raise ValueError("工作库版本或迁移校验不匹配")
    return len(versions)


@contextmanager
def _exclusive(path):
    # Hold exactly the same flock as app.instance.ownership. A second SQLite
    # lock also excludes a writer which bypasses the application.
    if path.parent.name == "backups" or path.parent.parent.name == "backups":
        raise ValueError("备份不能作为工作库，请使用恢复操作")
    info = _database(path)
    lock = path.with_suffix(".lock")
    fd = os.open(lock, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "wb") as stream:
        if not os.path.samestat(_file(lock), os.fstat(stream.fileno())):
            raise ValueError("实例锁已变更")
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("请先停止使用此工作库的应用和后台服务") from exc
        # Closing *any* descriptor to this inode can release SQLite's POSIX
        # locks. Keep the source descriptor open until SQLite itself closes.
        with (
            path.open("rb") as original,
            closing(
                sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)
            ) as db,
        ):
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise ValueError("仅支持正常关闭、使用 DELETE 日志模式的数据库")
            db.execute("BEGIN EXCLUSIVE")
            if not os.path.samestat(info, os.fstat(original.fileno())):
                raise ValueError("工作库在加锁期间已变更")
            _validate(db)
            yield original


def _backup(path, original, operation):
    root = path.parent / "backups"
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o022
    ):
        raise ValueError("备份目录不安全")
    folder = Path(tempfile.mkdtemp(dir=root, prefix=f"book-{time.time_ns()}-"))
    target = folder / f"before-{operation}.db"
    part = target.with_suffix(".part")
    signature = target.with_suffix(".sha256")
    digest = _copy(original, part)
    with connect(part) as copied:
        _validate(copied)
    with signature.open("x") as receipt:
        receipt.write(f"{digest}  {path.name}\n")
    signature.chmod(0o600)
    _sync(signature)
    os.link(part, target)
    part.unlink()
    for directory in (folder, root, path.parent):
        _sync(directory)
    return target, digest


def _verify_receipt(path, archive, digest):
    signature = archive.with_suffix(".sha256")
    _file(signature)
    if signature.read_text() != f"{digest}  {path.name}\n":
        raise ValueError("备份校验失败，或备份属于其他工作库")


def _restore_copy(path, archive, target):
    if archive.parent.parent != path.parent / "backups" or archive.name not in (
        "before-rebuild.db",
        "before-restore.db",
    ):
        raise ValueError("请指定本工作库重建或恢复时生成的备份")
    _database(archive)
    with archive.open("rb") as src:
        digest = _copy(src, target)
    _verify_receipt(path, archive, digest)
    with connect(target) as db:
        return _validate(db)


def _create_legacy(db):
    for table, fields in LEGACY.items():
        columns = [row[1] for row in db.execute(f"PRAGMA previous.table_info({table})")]
        if not columns:
            continue
        if "id" not in columns or not fields.keys() >= set(columns):
            raise ValueError(f"无法识别旧行情表 {table}，已停止")
        ddl = ",".join(f"{key} {fields[key]}" for key in columns)
        db.execute(f"CREATE TABLE {table}({ddl})")


def _selections(db):
    # Keep rowids too. Some price histories use them to break ties, and
    # revisions can have otherwise identical rows.
    for table in (*MONITOR, *LEGACY, "alert_states", "digest_runs"):
        fields = [row[1] for row in db.execute(f"PRAGMA main.table_info({table})")]
        if not fields and table in LEGACY:
            continue
        previous = [
            row[1] for row in db.execute(f"PRAGMA previous.table_info({table})")
        ]
        if set(previous) != set(fields):
            raise ValueError(f"{table} 字段对账失败")
        if table == "digest_runs":
            fields = ["night"]  # no link to an old delivery
        columns = ",".join(["rowid", *fields])
        condition = RULE_STATE if table == "alert_states" else ""
        yield table, columns, f"SELECT {columns} FROM previous.{table} {condition}"


def _public_floor(db):
    from app.local_store import PUBLIC_TABLES

    previous = db.execute(
        "SELECT value FROM previous.preferences WHERE key='prior_public_id'"
    ).fetchone()
    return max(
        int(previous[0]) if previous else 0,
        *(
            db.execute(f"SELECT coalesce(max(id),0) FROM previous.{table}").fetchone()[
                0
            ]
            for table in PUBLIC_TABLES
        ),
    )


def _copy_monitoring(db):
    _create_legacy(db)
    db.execute("DELETE FROM rules")  # never append the twelve starter rules
    for table, columns, query in _selections(db):
        db.execute(f"INSERT INTO main.{table}({columns}) {query}")
    db.execute(f"INSERT INTO preferences {PREFERENCES}")
    old = dict(
        db.execute("""SELECT key,value FROM previous.preferences
                             WHERE key IN ('ledger_version','live_after')""")
    )
    version = (1 << 47) + secrets.randbits(47)
    if version == int(old.get("ledger_version", "0")):
        version ^= 1
    after = max(int(time.time()) + 1, int(old.get("live_after", "0")))
    db.executemany(
        "INSERT OR REPLACE INTO preferences VALUES(?,?)",
        [
            ("ledger_gold", "1"),
            ("account_mode", "1"),
            ("ledger_version", str(version)),
            ("prior_public_id", str(_public_floor(db))),
            ("live_after", str(after)),
        ],
    )
    # Old Mac notification links address the outbox by its numeric ID. Use
    # a fresh range even if the last job in the previous book was deleted.
    for name in ("outbox", "ledger_entries", "ledger_accounts", "rules", "fund_rules"):
        floor = (
            version if name in ("outbox", "ledger_entries", "ledger_accounts") else 0
        )
        high = db.execute(
            "SELECT coalesce(max(seq),0) FROM previous.sqlite_sequence WHERE name=?",
            (name,),
        ).fetchone()[0]
        db.execute("DELETE FROM main.sqlite_sequence WHERE name=?", (name,))
        db.execute(
            "INSERT INTO main.sqlite_sequence VALUES(?,?)", (name, max(high, floor))
        )


def _audit_empty_book(db, carried):
    exemptions = {
        "preferences",
        "schema_migrations",
        "sqlite_sequence",
        "journal_clock",
    }
    for (table,) in db.execute(
        "SELECT name FROM main.sqlite_schema WHERE type='table'"
    ):
        if table not in carried and table not in exemptions:
            if db.execute(f"SELECT 1 FROM main.{table} LIMIT 1").fetchone():
                raise ValueError(f"新账本对账失败，{table} 应为空")
    settings = dict(db.execute("SELECT key,value FROM main.preferences"))
    controls = {
        key: settings.pop(key, None)
        for key in (
            "prior_public_id",
            "ledger_id",
            "ledger_version",
            "account_mode",
            "ledger_gold",
            "live_after",
        )
    }
    previous = db.execute(
        "SELECT value FROM previous.preferences WHERE key='ledger_id'"
    ).fetchone()
    if (
        settings != dict(db.execute(PREFERENCES))
        or controls["prior_public_id"] != str(_public_floor(db))
        or not controls["ledger_id"]
        or (previous and controls["ledger_id"] == previous[0])
        or controls["ledger_gold"] != "1"
        or controls["account_mode"] != "1"
        or not 2**47 <= int(controls["ledger_version"] or 0) < 2**48
        or not controls["live_after"]
        or db.execute(
            "SELECT 1 FROM digest_runs WHERE notification IS NOT NULL"
        ).fetchone()
    ):
        raise ValueError("新账本设置对账失败")


def _audit(db):
    counts = {}
    for table, columns, query in _selections(db):
        actual = db.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0]
        expected = db.execute(f"SELECT count(*) FROM ({query})").fetchone()[0]
        if (
            actual != expected
            or db.execute(
                f"{query} EXCEPT SELECT {columns} FROM main.{table} LIMIT 1"
            ).fetchone()
        ):
            raise ValueError(f"{table} 行数或内容对账失败")
        counts[table] = actual
    _audit_empty_book(db, counts)
    if db.execute("""SELECT 1 FROM alert_states s LEFT JOIN quotes q ON q.id=s.last_quote
        WHERE s.last_quote IS NOT NULL AND q.id IS NULL
        UNION ALL SELECT 1 FROM quotes q
            LEFT JOIN quotes s ON q.spot_id=s.id LEFT JOIN quotes f ON q.fx_id=f.id
            WHERE q.symbol='XAU/CNY' AND (s.symbol IS NOT 'XAU/USD' OR f.symbol IS NOT 'USD/CNY')
        UNION ALL SELECT 1 FROM market_state m JOIN quotes q ON q.id=m.quote_id WHERE m.symbol!=q.symbol
        UNION ALL SELECT 1 FROM fund_feeds f JOIN quotes q ON q.id=f.quote_id WHERE f.asset!=q.symbol
        UNION ALL SELECT 1 FROM fund_nav_versions f JOIN quotes q ON q.id=f.quote_id WHERE f.asset!=q.symbol
        LIMIT 1""").fetchone():
        raise ValueError("行情与触发记录关联对账失败")
    verify(db)
    return counts


def _fresh(stage, archive, version):
    # Upgrade a disposable clone when needed. Never run migrations on either
    # the actual working database or its immutable recovery copy.
    if version < len(migrations()) + 1:
        upgraded = stage.with_name("upgraded.db")
        with archive.open("rb") as data:
            _copy(data, upgraded)
        with connect(upgraded, write=True) as db:
            install_after(db, version)
            _validate(db)
        archive = upgraded
    initialize(stage, legacy=None)
    with connect(stage, write=True) as db:
        db.execute("ATTACH DATABASE ? AS previous", (archive.as_uri() + "?mode=ro",))
        if db.execute("""SELECT name FROM main.sqlite_schema WHERE type='table'
                EXCEPT SELECT name FROM previous.sqlite_schema WHERE type='table'""").fetchone():
            raise ValueError("源库缺少工作表")
        _copy_monitoring(db)
        return _audit(db)


def _switch(path, original, stage, rollback):
    if not os.path.samestat(os.fstat(original.fileno()), _database(path)):
        raise ValueError("切换前工作库路径已变更")
    _sync(stage)
    info = _database(stage)
    try:
        os.replace(stage, path)
        _sync(path.parent)
        with connect(path) as installed:
            _validate(installed)
    except BaseException:
        # A signal may arrive after rename(2) succeeds but before Python
        # records its return. Check the installed inode, not a local flag.
        if os.path.samestat(path.lstat(), info):
            os.replace(rollback, path)
            _sync(path.parent)
        raise


def _replace(database, restore):
    path = Path(database)
    operation = "restore" if restore else "rebuild"
    with (
        _exclusive(path) as original,
        tempfile.TemporaryDirectory(dir=path.parent, prefix=".book-") as work,
    ):
        stage = Path(work) / "ready.db"
        if restore:
            _restore_copy(path, restore, stage)
        archive, digest = _backup(path, original, operation)
        rollback = Path(work) / "rollback.db"
        version = _restore_copy(path, archive, rollback)
        counts = {} if restore else _fresh(stage, rollback, version)
        _database(archive)
        _verify_receipt(path, archive, digest)
        if _digest(archive) != digest:
            raise ValueError("切换前备份校验失败")
        if not restore:
            # Large histories can take time to reconcile. Fence off observations
            # from the entire rebuild, including the second of cutover.
            with connect(stage, write=True) as db:
                db.execute(
                    """UPDATE preferences SET value=max(CAST(value AS INTEGER),?)
                              WHERE key='live_after'""",
                    (int(time.time()) + 1,),
                )
        _switch(path, original, stage, rollback)
        return dict(
            operation=operation,
            database=str(path),
            backup=str(archive),
            backup_sha256=digest,
            counts=counts,
        )


def rebuild_book(database, *, confirm=False):
    if confirm is not True:
        raise ValueError("需要显式确认重新建账")
    return _replace(database, None)


def restore_book(database, backup, *, confirm=False):
    if confirm is not True:
        raise ValueError("需要显式确认整库恢复")
    return _replace(database, Path(backup))
