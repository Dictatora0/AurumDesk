"""Accelerate one day of native status polls in a fresh, offline, temporary home."""

from pathlib import Path
import json
import os
import sqlite3
import sys
import tempfile
import time


def main():
    import psutil

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory(prefix="goldprice-pulses-") as home:
        path = Path(home) / "monitor.db"
        os.environ.update(
            DATABASE_PATH=str(path),
            GOLDPRICE_HOME=home,
            GOLDPRICE_OFFLINE="1",
            GOLDPRICE_LEGACY="",
            GOLDPRICE_ENV_FILE="",
            ENABLE_NOTIFICATION="true",
        )
        from app.api import markets
        from app.local_store import initialize, connect, verify
        from app.market import snapshot
        from config import settings

        assert Path(settings.database_path).resolve() == path.resolve()
        initialize(path)
        proc = psutil.Process()
        start = 1_798_200_000

        class Clock:
            now = start

            def time(self):
                return self.now

        clock = Clock()
        markets.time = clock
        options = dict(
            pid=os.getpid(), events=[], permission="authorized", network="online"
        )
        writes = 0
        samples = []
        t0 = time.perf_counter()
        monitor = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            previous = monitor.execute("PRAGMA data_version").fetchone()[0]
            for n in range(28800):
                clock.now = start + 3 * n
                response = markets.next_message(**options)
                assert response["markets"]["native"]["at"] == clock.now
                assert "id" not in response
                version = monitor.execute("PRAGMA data_version").fetchone()[0]
                writes += int(previous != version)
                previous = version
                if (n + 1) % 3600 == 0:
                    samples.append(
                        dict(
                            polls=n + 1,
                            rss_mib=round(proc.memory_info().rss / 2**20, 2),
                            fds=proc.num_fds(),
                            db_bytes=path.stat().st_size,
                        )
                    )
        finally:
            monitor.close()
        with connect(path) as db:
            verify(db)
            assert snapshot(db, clock.now + 15)["native"]["at"] == clock.now
            assert snapshot(db, clock.now + 16)["native"] is None
        assert writes == 1440, writes
        print(
            json.dumps(
                dict(
                    commits=writes,
                    seconds=round(time.perf_counter() - t0, 2),
                    samples=samples,
                ),
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
