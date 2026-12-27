"""Read the two installed macOS processes without querying the live service."""

import argparse
import ctypes
import json
from pathlib import Path
import sys
import time

import psutil

MIB = 1024**2
# Upgrades can retain the original login-item path with a new Finder shortcut.
BUNDLE = Path.home() / "Applications/AurumDesk.app"
if not BUNDLE.exists():
    BUNDLE = BUNDLE.with_name("GoldPrice.app")
BASE = BUNDLE.resolve() / "Contents"
TARGETS = {
    "menu": BASE / "MacOS/AurumDesk",
    "service": BASE / "Resources/service/AurumDeskService",
}


def processes():
    found = {}
    for proc in psutil.process_iter(["exe"]):
        for name, binary in TARGETS.items():
            if proc.info["exe"] == str(binary):
                if name in found:
                    raise RuntimeError("发现多个同路径进程，无法比较")
                found[name] = proc
    if set(found) != set(TARGETS):
        raise RuntimeError("请先启动已安装的 AurumDesk")
    return found


def read(proc, lib):
    if not proc.is_running():
        raise RuntimeError("采样期间进程重启，请重新测量")
    # macOS sys/resource.h: rusage_info_v2, 16-byte UUID then 18 uint64 fields.
    # Interrupt wakeups are a process counter, not a count of laptop sleep events.
    fields = (ctypes.c_uint64 * 20)()
    if lib.proc_pid_rusage(proc.pid, 2, ctypes.byref(fields)):
        raise OSError(ctypes.get_errno(), "读取进程统计失败")
    return dict(
        cpu=sum(proc.cpu_times()[:2]),
        wakeups=fields[5],
        foot=fields[9],
        read=fields[18],
        write=fields[19],
        fds=proc.num_fds(),
        threads=proc.num_threads(),
    )


def summarize(samples, elapsed, targets=TARGETS):
    result = {}
    for name in (*targets, "total"):
        keys = targets if name == "total" else [name]

        def value(row, key):
            return sum(row[n][key] for n in keys)

        def change(key):
            return value(samples[-1], key) - value(samples[0], key)

        footprint = [value(row, "foot") / MIB for row in samples]
        result[name] = dict(
            cpu_pct_one_core=round(100 * change("cpu") / elapsed, 4),
            mean_footprint_mib=round(sum(footprint) / len(footprint), 3),
            peak_footprint_mib=round(max(footprint), 3),
            read_kib=change("read") / 1024,
            written_kib=change("write") / 1024,
            interrupt_wakeups=change("wakeups"),
            fd_change=change("fds"),
            thread_change=change("threads"),
        )
    return result


def main():
    parser = argparse.ArgumentParser(description="只读采样 AurumDesk 菜单栏和后台服务")
    parser.add_argument("--seconds", type=int, default=90, help="采样秒数，默认 90")
    args = parser.parse_args()
    if sys.platform != "darwin" or not 1 <= args.seconds <= 3600:
        parser.error("请在 macOS 上运行，采样时长为 1 至 3600 秒")
    targets = processes()
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    samples = []
    start = time.monotonic()
    for idx in range(args.seconds + 1):
        time.sleep(max(0, start + idx - time.monotonic()))
        samples.append({k: read(proc, lib) for k, proc in targets.items()})
    elapsed = time.monotonic() - start
    print(
        json.dumps(
            dict(elapsed=round(elapsed, 3), **summarize(samples, elapsed)), indent=2
        )
    )


if __name__ == "__main__":
    main()
