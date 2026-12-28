"""Exercise the management CLI against isolated, offline services on loopback."""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def check(home, occupied):
    db = home / "monitor.db"
    descriptor = db.with_suffix(".instance")
    record = db.with_suffix(".managed.json")
    env = dict(
        os.environ,
        PYTHON_BIN=sys.executable,
        GOLDPRICE_HOME=str(home),
        DATABASE_PATH=str(db),
        GOLDPRICE_ENV_FILE="",
        GOLDPRICE_LEGACY="",
        GOLDPRICE_OFFLINE="1",
        ENABLE_NOTIFICATION="false",
    )
    env.pop("GOLDPRICE_PARENT", None)

    def run(*args, code=0):
        result = subprocess.run(
            [str(ROOT / "manage.sh"), *args],
            cwd=home,
            env=env,
            text=True,
            capture_output=True,
            timeout=45,
        )
        if result.returncode != code:
            raise AssertionError(
                (args, result.returncode, result.stdout, result.stderr)
            )
        return result.stdout + result.stderr

    def info():
        return json.loads(descriptor.read_text())

    run("status", code=3)
    run("doctor")
    # A stale PID in the old location or an abandoned marker grants no ownership.
    record.write_text(json.dumps({"pid": os.getpid()}))
    run("stop")
    run("init-db")
    run("start", "--offline", "--port", str(occupied))
    try:
        first = info()
        assert first["port"] != occupied
        for command in ["start", "status", "daemon-check"]:
            output = run(command)
            assert str(first["port"]) in output and first["token"] not in output
            assert info()["pid"] == first["pid"]
        run("start", "--live", code=1)
        run("restart", "--port", "65536", code=2)
        run("init-db", code=1)
        run("sync-history", "2026-09-01", "2026-09-30", code=1)
        run("logs", "5", "--no-follow")
        original = record.read_text()
        try:
            record.write_text(json.dumps(dict(json.loads(original), created=0)))
            run("stop", code=1)
            run("restart", code=1)
            assert info()["pid"] == first["pid"]
        finally:
            record.write_text(original)
        run("restart")
        assert info()["pid"] != first["pid"]
        assert info()["port"] != occupied
        assert json.loads(record.read_text())["offline"] is True
        run("daemon-check")
    finally:
        run("stop")
    run("stop")
    assert db.is_file() and not descriptor.exists() and not record.exists()
    print("Preview startup, port fallback, idempotence, ownership and restart passed")

    # A foreground run.py process has the same database and valid local credentials.
    # It is owned by its caller and the management CLI must leave it alone.
    with (home / "manual.log").open("wb") as log:
        manual = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "run.py"),
                "--no-notify",
                "--port",
                str(occupied),
            ],
            stdout=log,
            stderr=log,
            env=env,
            cwd=ROOT,
        )
        try:
            for _ in range(150):
                if descriptor.exists() or manual.poll() is not None:
                    break
                time.sleep(0.1)
            assert info()["pid"] == manual.pid
            for command in ["start", "stop", "restart"]:
                run(command, code=1)
                assert manual.poll() is None
        finally:
            manual.terminate()
            manual.wait(timeout=20)
    print("Unmanaged foreground service preserved")


if __name__ == "__main__":
    with (
        TemporaryDirectory(prefix="aurumdesk checks ") as folder,
        socket.socket() as sock,
    ):
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        check(Path(folder), sock.getsockname()[1])
