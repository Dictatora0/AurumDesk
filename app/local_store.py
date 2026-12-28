"""SQLite storage. The old database is a read-only migration source."""

from contextlib import contextmanager
from pathlib import Path
import hashlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import time

from config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, checksum TEXT, applied INTEGER);
CREATE TABLE IF NOT EXISTS preferences(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS quotes(
 id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, contract TEXT NOT NULL DEFAULT '',
 ts INTEGER NOT NULL, received INTEGER NOT NULL, price REAL NOT NULL CHECK(price>0),
 source TEXT NOT NULL, quality TEXT NOT NULL, spot_id INTEGER REFERENCES quotes, fx_id INTEGER REFERENCES quotes,
 UNIQUE(symbol,contract,ts,source,price,quality));
CREATE INDEX IF NOT EXISTS quote_window ON quotes(symbol,contract,ts DESC) WHERE quality='ok';
CREATE TABLE IF NOT EXISTS market_state(symbol TEXT PRIMARY KEY, quote_id INTEGER REFERENCES quotes);
CREATE TABLE IF NOT EXISTS cycles(id INTEGER PRIMARY KEY, at INTEGER NOT NULL, status TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS cycle_time ON cycles(at);
CREATE TABLE IF NOT EXISTS daily_bars(
 day TEXT PRIMARY KEY, open REAL, high REAL, low REAL, close REAL, volume REAL,
 source TEXT NOT NULL, available INTEGER NOT NULL, revision INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS bar_revisions AS SELECT * FROM daily_bars WHERE 0;
CREATE TABLE IF NOT EXISTS sync_runs(key TEXT PRIMARY KEY, status TEXT, rows INTEGER, detail TEXT, at INTEGER);
CREATE TABLE IF NOT EXISTS rules(id INTEGER PRIMARY KEY AUTOINCREMENT,
 symbol TEXT NOT NULL, mode TEXT NOT NULL, threshold REAL NOT NULL, major REAL,
 minutes INTEGER NOT NULL, cooldown INTEGER NOT NULL, enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS alert_states(
 rule TEXT, contract TEXT, level INTEGER NOT NULL, last_sent INTEGER, last_quote INTEGER, PRIMARY KEY(rule,contract));
CREATE TABLE IF NOT EXISTS outbox(
 id INTEGER PRIMARY KEY AUTOINCREMENT, created INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER DEFAULT 0, updated INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS alert_events(
 id INTEGER PRIMARY KEY, at INTEGER NOT NULL, rule TEXT, quote_id INTEGER REFERENCES quotes,
 base_id INTEGER REFERENCES quotes, contract TEXT, level INTEGER, value REAL, message TEXT,
 reason TEXT, night TEXT, notification INTEGER REFERENCES outbox, UNIQUE(rule,quote_id));
CREATE INDEX IF NOT EXISTS event_night ON alert_events(night);
CREATE TABLE IF NOT EXISTS digest_runs(night TEXT PRIMARY KEY, notification INTEGER REFERENCES outbox);
CREATE TABLE IF NOT EXISTS attempts(notification INTEGER REFERENCES outbox, at INTEGER, status TEXT, detail TEXT);
"""


@contextmanager
def connect(path=None, *, write=False, timeout=10):
    path = Path(path or settings.database_path).resolve()
    db = sqlite3.connect(
        path.as_uri() + "?mode=" + ("rw" if write else "ro"), uri=True, timeout=timeout
    )
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    finally:
        db.close()


def verify(db):
    if (
        db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        or db.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise ValueError("数据库完整性或外键检查失败，保留原库")


def snapshot(source, target):
    """Publish only a checked, complete backup. Never overwrite an existing file."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=target.parent, suffix=".part")
    os.close(fd)
    try:
        db = sqlite3.connect(name)
        try:
            with connect(source) as old:
                old.backup(db)
            verify(db)
        finally:
            db.close()
        os.link(name, target)
    finally:
        Path(name).unlink(missing_ok=True)


def daily_snapshot(source, target):
    """Share unchanged blocks on APFS. Migrations always use SQLite backup()."""
    source, target = Path(source).resolve(), Path(target)
    if sys.platform == "darwin":
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=target.parent) as folder:
            stage = Path(folder) / "daily.db"
            try:
                # Reserve the single writer before inspecting journal state.
                # Never copy a live WAL database, or a file needing recovery.
                with connect(source, write=True) as db:
                    safe = (
                        db.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
                        and not Path(str(source) + "-journal").exists()
                        and not Path(str(source) + "-wal").exists()
                    )
                    if safe:
                        subprocess.run(
                            ["/bin/cp", "-c", str(source), str(stage)],
                            check=True,
                            timeout=2,
                            stderr=subprocess.DEVNULL,
                        )
                if safe:
                    stage.chmod(0o600)
                    with connect(stage) as copied:
                        verify(copied)
            except (OSError, subprocess.SubprocessError, sqlite3.Error, ValueError):
                pass
            else:
                if safe:
                    os.link(stage, target)
                    return
    snapshot(source, target)


def initialize(path, legacy=None):
    from sqlalchemy import create_engine
    from app.models import Base

    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest = hashlib.sha256(SCHEMA.encode()).hexdigest()
    if path.exists():
        with connect(path) as db:
            existing = db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='schema_migrations'"
            ).fetchone()
        if existing:
            from app.ledger.schema import upgrade

            upgrade(path, digest)
            return
        if path.stat().st_size:
            raise ValueError(
                "指定工作库已有数据，请用 GOLDPRICE_LEGACY 指定只读原库并选择新工作目录"
            )
        path.unlink()
    with tempfile.TemporaryDirectory(dir=path.parent) as root:
        stage = Path(root) / "stage.db"
        counts = {}
        if legacy:
            original = Path(legacy)
            if not original.is_file() or original.resolve() == path.resolve():
                raise ValueError("原库路径不可用，取消迁移")
            archive = path.parent / "backups" / f"before-v1-{time.time_ns()}.db"
            snapshot(original, archive)
            snapshot(archive, stage)
            with connect(stage) as db:
                for table in (
                    "price_history",
                    "price_sources",
                    "position_state",
                    "custom_alert_rules",
                    "notification_delivery_logs",
                    "analysis_signals",
                    "advice_snapshots",
                ):
                    if db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name=?", (table,)
                    ).fetchone():
                        counts[table] = db.execute(
                            f"SELECT count(*) FROM {table}"
                        ).fetchone()[0]
        engine = create_engine(f"sqlite:///{stage}")
        try:
            Base.metadata.create_all(engine)
        finally:
            engine.dispose()
        with connect(stage, write=True) as db:
            db.executescript(SCHEMA)
            db.execute(
                "INSERT INTO schema_migrations VALUES(1,?,?)",
                (digest, int(time.time())),
            )
            from app.ledger.schema import install_after

            install_after(db, 1)
            # Starter rules are editable in the local dashboard.
            db.executemany(
                "INSERT INTO rules(symbol,mode,threshold,major,minutes,cooldown) VALUES(?,?,?,?,?,30)",
                [
                    (s, mode, low, high, minutes)
                    for s in ("XAU/USD", "XAU/CNY")
                    for mode in ("up", "down")
                    for minutes, low, high in (
                        (15, 0.5, 1.0),
                        (60, 1.0, 2.0),
                        (1440, 2.0, 4.0),
                    )
                ],
            )
            for key, count in counts.items():
                if db.execute(f"SELECT count(*) FROM {key}").fetchone()[0] != count:
                    raise ValueError(f"{key} 迁移对账失败")
            verify(db)
        stage.chmod(0o600)
        os.link(stage, path)


def preference(db, key, default=""):
    row = db.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


# These pre-v10 tables have INTEGER PRIMARY KEY but no sqlite_sequence.
# Allocate inside the caller's write transaction. Rebuild remembers the
# highest public ID across books so an old URL cannot resolve to a new row.
PUBLIC_TABLES = (
    "alert_events",
    "plans",
    "plan_batches",
    "decision_snapshots",
    "reduction_goals",
)


def next_public_id(db, table):
    if table not in PUBLIC_TABLES:
        raise ValueError("未知的链接类型")
    high = db.execute(f"SELECT coalesce(max(id),0) FROM {table}").fetchone()[0]
    return max(high, int(preference(db, "prior_public_id", "0"))) + 1
