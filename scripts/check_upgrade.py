"""Rehearse v9 -> v10, an explicit rebuild, and rollback in a private Mac directory.

Use both signed distributions' actual bundled services. Only the menu test build
changes the home path, disables networking and skips login and permission prompts.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

from check_mac_app import ROOT, isolated_launcher

sys.path.insert(0, str(ROOT))
PRIOR = ROOT / "tmp/personal-release/AurumDesk-1.7.3-arm64-12.zip"
PRIOR_DIGEST = "20c840df0237568f48b2185e54e4c1a19181e03f8a631875775975ec6fed037b"


def execute(*cmd, timeout=90):
    return subprocess.run(
        cmd, check=True, stdout=subprocess.PIPE, text=True, timeout=timeout
    ).stdout


def rehearse(folder, previous):
    if hashlib.sha256(previous.read_bytes()).hexdigest() != PRIOR_DIGEST:
        raise ValueError("旧版归档与 1.7.3 构建 12 不符")
    path = folder / "monitor.db"
    os.environ.update(
        DATABASE_PATH=str(path),
        GOLDPRICE_HOME=str(folder),
        GOLDPRICE_OFFLINE="1",
        GOLDPRICE_LEGACY="",
        GOLDPRICE_ENV_FILE="",
        ENABLE_NOTIFICATION="false",
        PYTHON_BIN=sys.executable,
    )
    os.environ.pop("GOLDPRICE_PARENT", None)
    from app.local_store import connect, verify
    from app.ledger import store
    from app.ledger.core import normalize, replay

    old, new = folder / "Old.app", folder / "New.app"
    original = ROOT / "tmp/mac/AurumDesk.app"
    execute("ditto", "-x", "-k", previous, folder)
    (folder / "AurumDesk.app").rename(old)
    execute("ditto", original, new)
    identifier = f"local.aurumdesk.test.rehearsal.x{os.getpid()}"
    binary = folder / "TestMenu"
    src = ROOT / "macos/AurumDesk"
    execute(
        "xcrun",
        "swiftc",
        "-module-cache-path",
        folder / "swift",
        "-swift-version",
        "5",
        "-parse-as-library",
        "-D",
        "AURUMDESK_REHEARSAL",
        src / "MonitoringPolicy.swift",
        src / "AurumDesk.swift",
        "-o",
        binary,
    )
    for bundle, expected in ((old, "1.7.3"), (new, "1.8.0")):
        execute("codesign", "--verify", "--deep", "--strict", bundle)
        info = bundle / "Contents/Info.plist"
        meta = plistlib.loads(info.read_bytes())
        assert meta["CFBundleShortVersionString"] == expected
        meta.update(
            CFBundleIdentifier=identifier,
            AurumDeskReadyProtocol="1",
            CFBundleName="AurumDesk 验收",
        )
        info.write_bytes(plistlib.dumps(meta))
        # Replace only the menu and re-sign the outer wrapper. No backend recompile.
        exe = bundle / "Contents/MacOS" / meta["CFBundleExecutable"]
        exe.unlink()
        shutil.copy2(binary, exe)
        execute("codesign", "--force", "--sign", "-", bundle)
        execute("codesign", "--verify", "--deep", "--strict", bundle)
    runner = isolated_launcher(
        folder, identifier, [str(old), str(new)], folder / "monitor.lock"
    )

    def app(action, *args):
        return execute(
            "/usr/bin/osascript", "-l", "JavaScript", runner, action, *args
        ).strip()

    def start(version):
        state = app("start")
        assert version in state and "后台已就绪" in state, state
        pid = json.loads(path.with_suffix(".instance").read_text())["pid"]
        assert app("start") == state
        assert json.loads(path.with_suffix(".instance").read_text())["pid"] == pid

    def command(*args):
        return json.loads(
            execute(ROOT / "manage.sh", "rebuild-book", "--database", path, *args)
        )

    def audit(work, version, qty, prices):
        with connect(work) as db:
            verify(db)
            assert (
                db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
                == version
            )
            assert [
                r[0] for r in db.execute("SELECT price FROM quotes ORDER BY id")
            ] == prices
            assert db.execute("SELECT count(*) FROM rules").fetchone()[0] == 1
            entries = store.active(db)
            if qty:
                holding = replay(entries)["gold"]
                assert (
                    len(entries) == 1
                    and holding.quantity == qty
                    and holding.cost == qty * 600
                )
            else:
                assert not entries
            assert store.account_mode(db) == (version == 10 and qty != 2)

    def fill(qty, price):
        with connect(path, write=True) as db:
            row = normalize(
                dict(
                    kind="gold",
                    form="bank",
                    side="opening",
                    at="2026-02-01",
                    channel="模拟账户",
                    quantity=str(qty),
                    unit_price="600",
                )
            )
            store.activate(db, [row])
            store.insert(db, row)
            store.finish(db)
            db.execute(
                "INSERT INTO quotes(symbol,ts,received,price,source,quality) VALUES('Au99.99',?,?,?,'test','ok')",
                (price, price, price),
            )

    try:
        app("exclude", new)
        start("1.7.3")
        app("stop")
        with connect(path, write=True) as db:
            db.execute("DELETE FROM rules WHERE id != (SELECT min(id) FROM rules)")
        fill(2, 618)
        audit(path, 9, 2, [618])
        app("restore", new)
        start("1.8.0")
        audit(path, 10, 2, [618])
        app("stop")
        (original_backup,) = (folder / "backups").glob("before-accounts-*.db")
        audit(original_backup, 9, 2, [618])
        print(
            "In-place v9 to v10: preserved cost 1200 and legacy basis. Both service probes passed."
        )
        # Switch back to a COPY of the audited v9 snapshot inside this disposable directory.
        shutil.copy2(original_backup, folder / "staged.db")
        os.replace(folder / "staged.db", path)
        receipt = command("--confirm-rebuild")
        audit(path, 10, 0, [618])
        audit(Path(receipt["backup"]), 9, 2, [618])
        start("1.8.0")
        audit(path, 10, 0, [618])
        app("stop")
        fill(3, 620)
        audit(path, 10, 3, [618, 620])
        app("exclude", new)
        restored = command("--restore", receipt["backup"], "--confirm-restore")
        audit(Path(restored["backup"]), 10, 3, [618, 620])
        start("1.7.3")
        audit(path, 9, 2, [618])
        app("stop")
        print(
            "Rebuild and rollback: old service runs v9 again. New 3g and second quote preserved in backup."
        )
    finally:
        app("stop")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--previous", type=Path, default=PRIOR)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aurumdesk-upgrade-") as work:
        rehearse(Path(work).resolve(), args.previous)
