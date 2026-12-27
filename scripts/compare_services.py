"""Compare two source trees with isolated, idle local services on macOS."""

import argparse
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import psutil
from measure_runtime import read, summarize


def compare(old, new, root, seconds):
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    processes = {}
    try:
        for key, repo in (("before", old), ("after", new)):
            home = root / key
            home.mkdir(mode=0o700)
            env = dict(
                os.environ,
                GOLDPRICE_HOME=str(home),
                GOLDPRICE_ENV_FILE="",
                DATABASE_PATH=str(home / "test.db"),
                GOLDPRICE_OFFLINE="1",
                GOLDPRICE_LEGACY="",
                ENABLE_NOTIFICATION="false",
            )
            p = subprocess.Popen(
                [sys.executable, "run.py", "--no-notify"],
                cwd=repo,
                env=env,
                stdout=subprocess.DEVNULL,
            )
            processes[key] = p
            for _ in range(200):
                if p.poll() is not None:
                    raise RuntimeError("临时服务启动失败")
                if (home / "test.instance").exists():
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("临时服务未就绪")
        targets = {k: psutil.Process(p.pid) for k, p in processes.items()}
        time.sleep(5)
        for _ in range(3):
            samples = []
            start = time.monotonic()
            for i in range(seconds + 1):
                time.sleep(max(0, start + i - time.monotonic()))
                samples.append({k: read(p, lib) for k, p in targets.items()})
            elapsed = time.monotonic() - start
            result = summarize(samples, elapsed, tuple(targets))
            result.pop("total")
            print(json.dumps(dict(elapsed=round(elapsed, 2), **result)), flush=True)
    finally:
        for p in processes.values():
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=15)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("old", type=Path)
    parser.add_argument(
        "--seconds", type=int, default=90, choices=range(1, 3601), metavar="N"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aurumdesk-compare-") as root:
        compare(
            args.old.resolve(),
            Path(__file__).resolve().parents[1],
            Path(root),
            args.seconds,
        )
