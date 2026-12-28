"""Offline reconstruction drills use only throwaway SQLite books."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys

import pytest

from app.local_store import connect, initialize, preference, verify


@pytest.fixture
def book(tmp_path):
    path = tmp_path / "monitor.db"
    initialize(path)
    with connect(path, write=True) as db:
        db.execute("DELETE FROM rules")
        db.execute(
            """INSERT INTO rules(id,symbol,mode,threshold,minutes,cooldown,version)
            VALUES(33,'Au99.99','below',700,60,30,4)"""
        )
        db.execute(
            """INSERT INTO quotes(id,symbol,ts,received,price,source,quality,spot_id,fx_id)
            VALUES(1,'XAU/USD',91,91,3000,'test','ok',NULL,NULL),
                  (2,'USD/CNY',92,92,7,'test','ok',NULL,NULL),
                  (3,'XAU/CNY',92,92,675,'test','ok',1,2),
                  (4,'Au99.99',94,94,680,'test','ok',NULL,NULL),
                  (5,'fund',90,90,1.5,'test','ok',NULL,NULL)"""
        )
        db.execute("INSERT INTO market_state VALUES('Au99.99',4),('XAU/CNY',3)")
        db.execute(
            """INSERT INTO custom_alert_rules
               VALUES(4,'旧提醒','price_below',700,'["system"]',1,30,NULL,1,1)"""
        )
        db.execute(
            """INSERT INTO alert_states VALUES
                ('rule:33','',1,96,4),('legacy:4:price_below:700.0','',1,96,4),
                ('plan:34','',1,96,4)"""
        )
        db.execute(
            "INSERT INTO conversion_checkpoints VALUES('rule:33',3,91,92,0,NULL,0)"
        )
        db.execute("INSERT INTO fund_feeds(asset,enabled,quote_id) VALUES('fund',0,5)")
        db.execute(
            """INSERT INTO fund_nav_versions
               VALUES ('fund','2026-01-02',2,'1.5000',89,90,5,'revision')"""
        )
        db.execute(
            """INSERT INTO fund_rules(asset,direction,threshold,hit)
               VALUES('fund','below','1.6',1)"""
        )
        db.execute("INSERT INTO daily_bars VALUES('2026-01-01',1,3,1,2,3,'test',92,2)")
        db.execute("INSERT INTO bar_revisions SELECT * FROM daily_bars")
        db.execute("INSERT INTO domestic_price_history VALUES(8,96,699,1,96)")
        db.execute("INSERT INTO domestic_price_sources VALUES(42,8,'test',699,1,96)")
        db.execute(
            "CREATE TABLE price_history(id INTEGER PRIMARY KEY,timestamp,price_cny_per_gram)"
        )
        db.execute(
            "CREATE TABLE price_sources(id INTEGER PRIMARY KEY,price_history_id,source_name)"
        )
        db.execute("INSERT INTO price_history VALUES (8,70,680)")
        db.execute("INSERT INTO price_sources VALUES (7,8,'old')")
        db.execute("INSERT INTO position_state VALUES(1,2,10,20,'private',1,1)")
        db.execute(
            "INSERT INTO ledger_entries(id,sequence,asset,at,side,data,created) VALUES(77,1,'gold',1,'buy','{}',1)"
        )
        db.execute(
            "INSERT INTO ledger_imports VALUES('preview','hash','a',1,24,'{}',NULL)"
        )
        db.execute("INSERT INTO ledger_quotes VALUES(1,'gold',1,'{}',1,NULL)")
        db.execute(
            "INSERT INTO channel_quotes VALUES(1,'gold','test',1,'manual',1,NULL,1,NULL)"
        )
        db.execute(
            "INSERT INTO plans(id,asset,name,reference,created,version) VALUES(34,'gold','private',1,1,1)"
        )
        db.execute("INSERT INTO budget_periods VALUES(1,1,1,1,1)")
        db.execute("INSERT INTO budget_requests VALUES('private','secret','secret')")
        db.execute(
            "INSERT INTO fund_orders VALUES(1,'fund',NULL,1,'private',1,'pending',NULL,1)"
        )
        db.execute(
            "INSERT INTO reduction_goals VALUES(1,'gold','private','price',10,1,NULL)"
        )
        db.execute(
            "INSERT INTO decision_snapshots VALUES(1,'private','x',1,1,NULL,'gold','buy','{}','{}',1)"
        )
        db.execute(
            "INSERT INTO outbox(id,created,title,body) VALUES(52,96,'private','private')"
        )
        db.execute(
            "INSERT INTO alert_events(at,rule,quote_id,notification) VALUES(96,'rule:33',4,52)"
        )
        db.execute(
            """INSERT OR REPLACE INTO preferences VALUES ('start','22:55'),('end','07:01'),
                ('ledger_version','24'),('private','secret'),('live_after','60')"""
        )
    return path


def cli(*args):
    script = Path(__file__).resolve().parents[1] / "manage.sh"
    return subprocess.run(
        [str(script), "rebuild-book", *args],
        env={
            "GOLDPRICE_ENV_FILE": "",
            "GOLDPRICE_OFFLINE": "1",
            "PYTHON_BIN": sys.executable,
        },
        capture_output=True,
        text=True,
        timeout=15,
    )


def test_cli_requires_path_and_specific_confirmation(book):
    old = book.read_bytes()
    for args in [
        ["--confirm-rebuild"],
        ["--database", book],
        ["--database", book, "--restore", book, "--confirm-rebuild"],
        ["--database", book, "--confirm-restore"],
        ["--database", book, "--confirm-reb"],
    ]:
        result = cli(*args)
        assert result.returncode and "usage:" in result.stderr.lower()
        assert old == book.read_bytes() and not (book.parent / "backups").exists()


def test_rebuild_keeps_only_prices_and_monitor_settings(book):
    old = book.read_bytes()
    result = cli("--database", book, "--confirm-rebuild")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    backup = Path(report["backup"])
    assert backup.read_bytes() == old
    assert report["backup_sha256"] == hashlib.sha256(old).hexdigest()
    assert stat.S_IMODE(backup.parent.stat().st_mode) == 0o700
    assert (
        stat.S_IMODE(backup.stat().st_mode)
        == stat.S_IMODE(book.stat().st_mode)
        == 0o600
    )
    assert report["counts"]["quotes"] == 5
    with connect(book) as db:
        verify(db)
        assert preference(db, "ledger_gold") == preference(db, "account_mode") == "1"
        assert 2**40 <= int(preference(db, "ledger_version")) < 2**48
        assert int(preference(db, "live_after")) > 94
        assert preference(db, "start") == "22:55" and preference(db, "end") == "07:01"
        assert not preference(db, "private")
        assert tuple(
            db.execute("SELECT spot_id,fx_id FROM quotes WHERE id=3").fetchone()
        ) == (1, 2)
        assert tuple(
            db.execute("SELECT enabled,quote_id FROM fund_feeds").fetchone()
        ) == (0, 5)
        assert db.execute("SELECT hit FROM fund_rules").fetchone()[0] == 1
        assert db.execute("SELECT revision FROM fund_nav_versions").fetchone()[0] == 2
        assert db.execute("SELECT revision FROM bar_revisions").fetchone()[0] == 2
        assert (
            db.execute("SELECT price_history_id FROM price_sources").fetchone()[0] == 8
        )
        assert (
            db.execute(
                "SELECT price_history_id FROM domestic_price_sources"
            ).fetchone()[0]
            == 8
        )
        assert [tuple(r) for r in db.execute("SELECT id,version FROM rules")] == [
            (33, 4)
        ]
        assert db.execute("SELECT count(*) FROM custom_alert_rules").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM alert_states").fetchone()[0] == 2
        assert (
            db.execute(
                "SELECT last_sent FROM alert_states WHERE rule='rule:33'"
            ).fetchone()[0]
            == 96
        )
        for table in (
            "ledger_entries",
            "ledger_quotes",
            "channel_quotes",
            "ledger_imports",
            "position_state",
            "plans",
            "budget_periods",
            "budget_requests",
            "fund_orders",
            "reduction_goals",
            "decision_snapshots",
            "outbox",
            "alert_events",
            "conversion_checkpoints",
        ):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone(), table
    with connect(book, write=True) as db:
        assert (
            db.execute(
                "INSERT INTO outbox(created,title,body) VALUES(1,'new','test')"
            ).lastrowid
            > 52
        )
        assert (
            db.execute(
                "INSERT INTO ledger_entries(sequence,asset,at,side,data,created) VALUES(1,'gold',1,'buy','{}',1)"
            ).lastrowid
            > 77
        )


def test_original_and_new_transactions_survive_two_restores(book):
    from app.ledger import rebuild

    original = book.read_bytes()
    report = rebuild.rebuild_book(book, confirm=True)
    backup = Path(report["backup"])
    with connect(book, write=True) as db:
        db.execute(
            "INSERT INTO ledger_entries(sequence,asset,at,side,data,created) VALUES(1,'gold',2,'buy','new',2)"
        )
    fresh = book.read_bytes()
    restored = cli("--database", book, "--restore", backup, "--confirm-restore")
    assert restored.returncode == 0, restored.stderr
    assert book.read_bytes() == backup.read_bytes() == original
    saved = Path(json.loads(restored.stdout)["backup"])
    assert saved.read_bytes() == fresh
    rebuild.restore_book(book, saved, confirm=True)
    assert book.read_bytes() == fresh


def test_restoring_damaged_or_wrong_backup_never_overwrites(book):
    from app.ledger import rebuild

    backup = Path(rebuild.rebuild_book(book, confirm=True)["backup"])
    fresh = book.read_bytes()
    with pytest.raises(ValueError):
        rebuild.restore_book(book, book, confirm=True)
    with pytest.raises(ValueError):
        rebuild.restore_book(book, backup)
    with connect(backup, write=True) as db:
        db.execute("DELETE FROM rules")
    with pytest.raises(ValueError, match="校验"):
        rebuild.restore_book(book, backup, confirm=True)
    assert book.read_bytes() == fresh


@pytest.mark.parametrize(
    "problem", ["damage", "checksum", "references", "sidecar", "wrong-table"]
)
def test_invalid_sources_abort_without_cutover(book, problem):
    from app.ledger import rebuild

    if problem == "damage":
        book.write_bytes(b"not a database")
    elif problem == "sidecar":
        Path(str(book) + "-wal").write_bytes(b"")
    else:
        with connect(book, write=True) as db:
            db.execute(
                {
                    "checksum": "UPDATE schema_migrations SET checksum='bad' WHERE version=1",
                    "references": "UPDATE alert_states SET last_quote=999 WHERE rule='rule:33'",
                    "wrong-table": "DROP TABLE daily_bars",
                }[problem]
            )
    old = book.read_bytes()
    with pytest.raises((ValueError, sqlite3.Error)):
        rebuild.rebuild_book(book, confirm=True)
    assert book.read_bytes() == old


def test_busy_service_or_database_aborts_without_backup(book):
    from app.ledger import rebuild

    old = book.read_bytes()
    with book.with_suffix(".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="停"):
            rebuild.rebuild_book(book, confirm=True)
    with connect(book, write=True):
        with pytest.raises((RuntimeError, sqlite3.OperationalError)):
            rebuild.rebuild_book(book, confirm=True)
    assert not (book.parent / "backups").exists()
    assert old == book.read_bytes()


def test_path_guards_and_no_unconfirmed_operation(book, monkeypatch):
    from app.ledger import rebuild

    old = book.read_bytes()
    with pytest.raises(ValueError):
        rebuild.rebuild_book(book)
    monkeypatch.chdir(book.parent)
    alias = book.with_name("link.db")
    alias.symlink_to(book)
    for path in (book.name, alias):
        with pytest.raises(ValueError):
            rebuild.rebuild_book(path, confirm=True)
    alias.unlink()
    os.link(book, alias)
    with pytest.raises(ValueError):
        rebuild.rebuild_book(book, confirm=True)
    alias.unlink()
    for target in (book.with_suffix(".lock"), book.parent / "backups"):
        target.symlink_to(book.parent)
        with pytest.raises((ValueError, OSError)):
            rebuild.rebuild_book(book, confirm=True)
        target.unlink()
    assert old == book.read_bytes()


@pytest.mark.parametrize("when", ["during", "after"])
def test_interrupted_switch_preserves_original_and_backup(book, monkeypatch, when):
    from app.ledger import rebuild

    old = book.read_bytes()
    swap = os.replace

    def interrupted(src, dst):
        if Path(dst) == book:
            monkeypatch.setattr(os, "replace", swap)
            if when == "after":
                swap(src, dst)
            raise KeyboardInterrupt()
        return swap(src, dst)

    monkeypatch.setattr(os, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        rebuild.rebuild_book(book, confirm=True)
    assert old == book.read_bytes()
    backups = list((book.parent / "backups").rglob("*.db"))
    assert len(backups) == 1 and backups[0].read_bytes() == old


def test_equal_count_wrong_price_prevents_switch(book, monkeypatch):
    from app.ledger import rebuild

    old = book.read_bytes()
    actual_copy = rebuild._copy_monitoring

    def bad_copy(db):
        actual_copy(db)
        db.execute("UPDATE quotes SET price=price+1 WHERE id=4")

    monkeypatch.setattr(rebuild, "_copy_monitoring", bad_copy)
    with pytest.raises(ValueError, match="对账"):
        rebuild.rebuild_book(book, confirm=True)
    assert old == book.read_bytes()


@pytest.mark.parametrize("stop", ["before", "after"])
def test_process_exit_leaves_a_whole_readable_book_and_recoverable_archive(book, stop):
    old = book.read_bytes()
    fault = """
import os, sys
from pathlib import Path
from app.ledger import rebuild
book = Path(sys.argv[1])
swap = os.replace
def crash(src, dst):
    if Path(dst) == book:
        if sys.argv[2] == "after":
            swap(src, dst)
        os._exit(74)
    return swap(src, dst)
os.replace = crash
rebuild.rebuild_book(book, confirm=True)
"""
    result = subprocess.run(
        [sys.executable, "-c", fault, str(book), stop],
        cwd=Path(__file__).resolve().parents[1],
        env={
            "GOLDPRICE_ENV_FILE": "",
            "GOLDPRICE_OFFLINE": "1",
            "GOLDPRICE_HOME": str(book.parent),
            "DATABASE_PATH": str(book),
        },
        timeout=15,
    )
    assert result.returncode == 74
    with connect(book) as db:
        verify(db)
        assert db.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == int(
            stop == "before"
        )
    (archive,) = (book.parent / "backups").rglob("before-rebuild.db")
    assert archive.read_bytes() == old
    result = cli("--database", book, "--restore", archive, "--confirm-restore")
    assert result.returncode == 0, result.stderr
    assert book.read_bytes() == old


def test_backup_lost_during_reconciliation_prevents_replacement(book, monkeypatch):
    from app.ledger import rebuild

    old = book.read_bytes()
    audit = rebuild._audit

    def remove_backup(db):
        counts = audit(db)
        (archive,) = (book.parent / "backups").rglob("before-rebuild.db")
        archive.write_bytes(b"truncated")
        return counts

    monkeypatch.setattr(rebuild, "_audit", remove_backup)
    with pytest.raises(ValueError, match="校验"):
        rebuild.rebuild_book(book, confirm=True)
    assert old == book.read_bytes()


def test_history_cannot_trigger_a_second_alert(book, monkeypatch):
    from app.ledger import rebuild
    from app.collectors.markets import DOM, Tick
    from app.market import ingest
    from config import settings
    from datetime import datetime

    monkeypatch.setattr(settings, "database_path", str(book))
    now = int(datetime.fromisoformat("2026-06-18T14:00:00+08:00").timestamp())
    monkeypatch.setattr(rebuild.time, "time", lambda: now)
    rebuild.rebuild_book(book, confirm=True)
    assert not ingest([Tick(DOM, 710, now - 1, "old")], now=now)
    assert DOM in ingest([Tick(DOM, 690, now + 1, "fresh")], now=now + 1)
    with connect(book) as db:
        assert not db.execute("SELECT 1 FROM outbox").fetchone()
        assert not db.execute("SELECT 1 FROM alert_events").fetchone()
    ingest([Tick(DOM, 710, now + 2, "fresh")], now=now + 2)
    ingest([Tick(DOM, 690, now + 3, "fresh")], now=now + 3)
    with connect(book) as db:
        assert db.execute("SELECT count(*) FROM alert_events").fetchone()[0] == 2
        assert db.execute("SELECT min(id) FROM alert_events").fetchone()[0] > 1
        assert db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 1


@pytest.mark.parametrize("version", [1, 9])
def test_old_database_is_upgraded_only_in_a_disposable_copy(tmp_path, version):
    from app.ledger import schema, store, rebuild
    from app.ledger.core import normalize
    from unittest.mock import patch

    path = tmp_path / "旧账本.db"
    with patch.object(
        schema, "migrations", return_value=schema.migrations()[: version - 1]
    ):
        initialize(path)
    with connect(path, write=True) as db:
        db.execute("DELETE FROM rules")
        if version == 9:
            db.execute(
                "INSERT INTO ledger_imports VALUES('old','hash','a',1,0,'{}',NULL)"
            )
    old = path.read_bytes()
    archive = Path(rebuild.rebuild_book(path, confirm=True)["backup"])
    assert old == archive.read_bytes()
    with connect(path, write=True) as db:
        assert not db.execute("SELECT 1 FROM rules").fetchone()
        assert not db.execute("SELECT 1 FROM ledger_imports").fetchone()
        assert store.account_mode(db) and store.gold_enabled(db)
        assert store.active(db) == [] and store.position(db)["quantity_gram"] == 0
        before = store.version(db)
        store.insert(
            db,
            normalize(
                dict(
                    kind="gold",
                    form="bank",
                    side="opening",
                    at="2026-01-01",
                    channel="甲",
                    quantity="2",
                    unit_price="600",
                )
            ),
        )
        assert store.finish(db) == {"version": before + 1}
        assert store.active(db)[0]["account_id"] > 0
    rebuild.restore_book(path, archive, confirm=True)
    assert path.read_bytes() == old
    with connect(path) as db:
        assert (
            db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
            == version
        )


@pytest.mark.parametrize(
    "mutation",
    [
        "INSERT INTO outbox(created,title,body) VALUES(0,'old','old')",
        "UPDATE preferences SET value='00:00' WHERE key='start'",
        "INSERT INTO position_state VALUES(1,2,10,20,'private',1,1)",
    ],
)
def test_unauthorized_carryover_fails_before_publication(book, monkeypatch, mutation):
    from app.ledger import rebuild

    old = book.read_bytes()
    actual = rebuild._copy_monitoring

    def bad_copy(db):
        actual(db)
        db.execute(mutation)

    monkeypatch.setattr(rebuild, "_copy_monitoring", bad_copy)
    with pytest.raises(ValueError, match="对账"):
        rebuild.rebuild_book(book, confirm=True)
    assert book.read_bytes() == old


def test_invalid_conversion_relationship_rejected(book):
    from app.ledger import rebuild

    with connect(book, write=True) as db:
        db.execute("UPDATE quotes SET spot_id=2,fx_id=1 WHERE id=3")
    old = book.read_bytes()
    with pytest.raises(ValueError, match="对账"):
        rebuild.rebuild_book(book, confirm=True)
    assert book.read_bytes() == old


def test_archive_cannot_be_selected_as_the_working_book(book):
    from app.ledger import rebuild

    archive = Path(rebuild.rebuild_book(book, confirm=True)["backup"])
    old = archive.read_bytes()
    with pytest.raises(ValueError):
        rebuild.rebuild_book(archive, confirm=True)
    assert archive.read_bytes() == old


def test_fund_nav_and_recrossing_after_rebuild(tmp_path, monkeypatch):
    from datetime import datetime
    from app.collectors.funds import Sample
    from app.funds import record
    from app.ledger import rebuild
    from config import settings

    path = tmp_path / "monitor.db"
    initialize(path)
    monkeypatch.setattr(settings, "database_path", str(path))
    now = int(datetime.fromisoformat("2026-06-18T10:00:00+08:00").timestamp())
    monkeypatch.setattr(rebuild.time, "time", lambda: now)
    with connect(path, write=True) as db:
        db.execute("""INSERT INTO fund_rules(asset,direction,threshold)
                      VALUES('fund:000216:A','below','1.5000')""")

    def nav(day, value, seconds):
        record(Sample("fund:000216:A", value, day), now + seconds)

    nav("2026-06-15", "1.4000", 0)
    with connect(path) as db:
        assert db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 1
    rebuild.rebuild_book(path, confirm=True)
    nav("2026-06-15", "1.4000", 1)
    nav("2026-06-15", "1.4200", 2)
    nav("2026-06-16", "1.4300", 3)
    with connect(path) as db:
        assert not db.execute("SELECT 1 FROM outbox").fetchone()
        assert db.execute("SELECT count(*) FROM fund_nav_versions").fetchone()[0] == 3
    nav("2026-06-17", "1.6000", 4)
    nav("2026-06-18", "1.4200", 5)
    with connect(path) as db:
        assert db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 1


def test_prior_links_never_open_a_new_plan_after_multiple_resets(book):
    from types import SimpleNamespace
    from app.ledger import plans, rebuild

    last = 34
    for _ in range(2):
        rebuild.rebuild_book(book, confirm=True)
        with connect(book, write=True) as db:
            result = plans.create(
                db, "新计划", "610", [SimpleNamespace(target="600", budget="3000")]
            )
            assert result["id"] > last
            last = result["id"]
            assert db.execute("SELECT id FROM plan_batches").fetchone()[0] > 1
