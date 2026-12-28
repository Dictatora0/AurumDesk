"""Time source or bundled HTTP service against the same 10,000-row synthetic book."""

from http.client import HTTPConnection
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def fixture(path):
    from app.local_store import initialize, connect
    from app.ledger import store, budgets
    from app.ledger.core import normalize
    from decimal import Decimal

    initialize(path)
    with connect(write=True) as db:
        for i in range(10000):
            kind = i % 10
            fields = dict(kind="gold", form="bank", channel="银行" + str(i % 3))
            if kind == 6:
                fields = dict(kind="etf", channel="证券账户", code="518880")
            if kind == 7:
                fields = dict(kind="fund", channel="基金账户", code="000216", share="A")
            if kind == 8:
                fields = dict(
                    kind="gold",
                    form="bar",
                    channel="实物账户",
                    pieces="1",
                    purity="99.99",
                )
            fields.update(
                side="sell" if kind == 9 else "buy",
                at="2026-03-01",
                quantity="1",
                unit_price="610.005",
                fee="1",
                external_id=str(i),
            )
            store.insert(db, normalize(fields))
        store.finish(db)
        budgets.start_period(db, "2026-01-01", Decimal("6000000"))
        store.bump(db)


def timed(connection, headers, path, method="GET", body=None):
    t0 = time.perf_counter()
    connection.request(method, path, headers=headers, body=body)
    r = connection.getresponse()
    raw = r.read()
    ms = (time.perf_counter() - t0) * 1000
    assert r.status == 200, (r.status, path, raw[:120] if r.status != 200 else "")
    return ms, len(raw), json.loads(raw)


def run(root, packaged, ledger_first=False):
    path = root / "monitor.db"
    os.environ.update(
        DATABASE_PATH=str(path),
        GOLDPRICE_HOME=str(root),
        GOLDPRICE_ENV_FILE="",
        GOLDPRICE_OFFLINE="1",
        GOLDPRICE_LEGACY="",
        ENABLE_NOTIFICATION="false",
    )
    os.environ.pop("GOLDPRICE_PARENT", None)
    fixture(path)
    cmd = (
        [
            str(
                ROOT
                / "tmp/mac/AurumDesk.app/Contents/Resources/service/AurumDeskService"
            )
        ]
        if packaged
        else [sys.executable, str(ROOT / "run.py")]
    )
    start = time.perf_counter()
    with (root / "service.log").open("wb") as log:
        service = subprocess.Popen(
            [*cmd, "--port", "8178"], cwd=root, stdout=log, stderr=log
        )
        try:
            for _ in range(240):
                if service.poll() is not None:
                    raise RuntimeError("service exited")
                try:
                    endpoint = json.loads(path.with_suffix(".instance").read_text())
                    assert endpoint["pid"] == service.pid
                    conn = HTTPConnection("127.0.0.1", endpoint["port"], timeout=15)
                    auth = {"Authorization": "Bearer " + endpoint["token"]}
                    assert (
                        timed(conn, auth, "/native/identity")[2]["pid"] == service.pid
                    )
                    break
                except OSError:
                    time.sleep(0.15)
            else:
                raise TimeoutError("service was not ready")
            print(
                "bundled" if packaged else "source",
                "startup_ms",
                round((time.perf_counter() - start) * 1000, 1),
                flush=True,
            )
            reports = {}
            endpoints = [
                ("today", "today"),
                ("ledger", "ledger"),
                ("page", "transactions?offset=3000"),
                ("discover", "decisions/discover"),
            ]
            if ledger_first:
                endpoints[0], endpoints[1] = endpoints[1], endpoints[0]
            for name, uri in endpoints:
                times = []
                for _ in range(105):
                    ms, size, data = timed(
                        conn,
                        auth,
                        "/api/v2/" + uri,
                        "POST" if name == "discover" else "GET",
                    )
                    times.append(ms)
                    if name == "ledger":
                        assert (
                            data["total"] == 10000 and len(data["transactions"]) == 30
                        )
                        assert data["totals"]["realized"] == "-2000.00"
                    if name == "today":
                        assert data["budget"]["balance"] == "500910.00", data["budget"]
                    if name == "page":
                        assert data["items"][0]["id"] == 7000 and data["total"] == 10000
                samples = sorted(times[5:])
                result = dict(
                    p50_ms=round(statistics.median(samples), 2),
                    p95_ms=round(samples[94], 2),
                    first_ms=round(times[0], 2),
                    bytes=size,
                )
                reports[name] = result
                print(name, json.dumps(result), flush=True)
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome", headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                ticket = timed(conn, auth, "/native/ticket", "POST")[2]["ticket"]
                base = "http://127.0.0.1:" + str(endpoint["port"])
                page.goto(base + "/?view=ledger#" + ticket)
                page.locator("#rows tr").first.wait_for()
                print(
                    "browser_ledger_ms",
                    round(page.evaluate("performance.now()"), 1),
                    flush=True,
                )
                assert page.locator("#rows tr").count() == 30
                page.locator("#next").click()
                page.get_by_text("第 2 页", exact=False).wait_for()
                page.locator("#direction").select_option("sell")
                page.locator("#count").filter(has_text="共 1000 笔").wait_for()
                page.locator("#account-filter").select_option("银行0")
                page.locator("#count").filter(has_text="共 334 笔").wait_for()
                page.locator("#rows tr").first.get_by_text("详情").click()
                assert "#10000" in page.locator("#details").inner_text()
                page.keyboard.press("Escape")
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                browser.close()
            assert reports["today"]["p50_ms"] < 50 and reports["ledger"]["p50_ms"] < 80
            assert reports["ledger"]["bytes"] < 100 * 1024
            print("scale and browser pagination OK")
        finally:
            service.terminate()
            service.wait(timeout=25)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--packaged", action="store_true")
    parser.add_argument(
        "--ledger-first",
        action="store_true",
        help="让账本承担首次流水重放，单独测量冷启动",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aurumdesk-scale-") as tmp:
        run(Path(tmp).resolve(), args.packaged, args.ledger_first)
