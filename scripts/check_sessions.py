"""Two isolated offline databases, one real browser profile, no installed app."""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
HTTP = build_opener(ProxyHandler({}))


def isolated_env(home):
    home.mkdir()
    env = dict(
        os.environ,
        HOME=str(home),
        GOLDPRICE_HOME=str(home),
        DATABASE_PATH=str(home / "monitor.db"),
        GOLDPRICE_ENV_FILE="",
        GOLDPRICE_LEGACY="",
        GOLDPRICE_OFFLINE="1",
        ENABLE_NOTIFICATION="false",
    )
    for key in ("GOLDPRICE_PREVIEW", "GOLDPRICE_PARENT", "PYTHONPATH"):
        env.pop(key, None)
    return env


def url(peer):
    return f"http://127.0.0.1:{peer['port']}"


def read_peer(home):
    return json.loads((home / "monitor.instance").read_text())


@contextmanager
def service(home):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        preferred = sock.getsockname()[1]
    command = [sys.executable, ROOT / "run.py", "--port", str(preferred), "--no-notify"]
    env = isolated_env(home)
    with (home / "service.log").open("w") as log:
        proc = subprocess.Popen(command, cwd=home, env=env, stdout=log, stderr=log)
        try:
            for _ in range(150):
                if proc.poll() is not None:
                    raise RuntimeError("isolated service exited")
                try:
                    peer = read_peer(home)
                    assert peer["pid"] == proc.pid
                    with HTTP.open(url(peer) + "/healthcheck", timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("isolated service did not become ready")
            yield peer
        finally:
            proc.terminate()
            proc.wait(timeout=15)


@contextmanager
def preview(home, occupied):
    env = isolated_env(home)

    def manage(action):
        args = [] if action == "stop" else ["--offline", "--port", str(occupied)]
        subprocess.run(
            [sys.executable, ROOT / "scripts/manage.py", action, *args],
            env=env,
            cwd=home,
            check=True,
            timeout=45,
            stdout=subprocess.DEVNULL,
        )

    manage("start")
    try:
        yield manage
    finally:
        manage("stop")


def seed(home, start):
    with sqlite3.connect(home / "monitor.db") as db:
        db.execute("INSERT OR REPLACE INTO preferences VALUES('start',?)", (start,))


def authorize(page, peer):
    req = Request(
        url(peer) + "/native/ticket",
        method="POST",
        headers={"Authorization": "Bearer " + peer["token"]},
    )
    with HTTP.open(req, timeout=3) as response:
        ticket = json.load(response)["ticket"]
    page.goto(url(peer) + "/?open=menu&view=monitor#" + ticket)
    page.wait_for_url(url(peer) + "/monitor")
    assert page.evaluate("location.hash") == ""


def wait_connected(page):
    # Run the predicate directly. Playwright's wait_for_function can use eval,
    # which the dashboard's content security policy intentionally disallows.
    page.evaluate(
        """() => new Promise((resolve, reject) => {
            const until = performance.now() + 9000;
            function inspect() {
                if (socket?.readyState === WebSocket.OPEN) return resolve(true);
                if (performance.now() >= until) return reject('dashboard not connected');
                setTimeout(inspect, 50);
            }
            inspect();
        })"""
    )


def check(page, peer, start, preview):
    assert page.reload().status == 200
    page.wait_for_load_state("networkidle")
    wait_connected(page)
    assert page.locator(".preview-banner").is_visible() == preview
    assert ("源码预览" in page.title()) == preview
    assert (
        page.evaluate("fetch('/api/v2/markets').then(r=>r.json()).then(m=>m.start)")
        == start
    )
    assert (
        page.evaluate("fetch('/native/claim',{method:'POST'}).then(r=>r.status)") == 401
    )
    assert "gp_session" not in page.evaluate("document.cookie")
    for path in ("/ws", "/api/v1/ws"):
        pong = page.evaluate(
            """path => new Promise((resolve, reject) => {
                const ws = new WebSocket('ws://' + location.host + path);
                const timer = setTimeout(() => {ws.close(); reject('pong timeout')}, 3000);
                ws.onopen = () => ws.send('ping');
                ws.onmessage = e => {
                    if (JSON.parse(e.data).type === 'pong') {
                        clearTimeout(timer); ws.close(); resolve(true);
                    }
                };
                ws.onerror = () => reject('connection rejected');
            })""",
            path,
        )
        assert pong and page.url == url(peer) + "/monitor"


def main(folder):
    one, two = folder / "service", folder / "preview"
    with (
        service(one) as first,
        preview(two, first["port"]) as manage,
        sync_playwright() as p,
    ):
        second = read_peer(two)
        assert second["port"] != first["port"]
        seed(one, "19:20")
        seed(two, "22:45")
        browser = p.chromium.launch(channel="chrome", headless=True)
        try:
            context = browser.new_context()
            context.set_default_timeout(8000)
            a, b = context.new_page(), context.new_page()
            authorize(a, first)
            assert context.request.get(url(second) + "/today").status == 401
            authorize(b, second)
            for _ in range(2):
                check(a, first, "19:20", False)
                check(b, second, "22:45", True)
            # Exercise the dashboard's own five-second retry on both pages.
            for page in (a, b):
                page.evaluate("socket.close()")
            for page in (a, b):
                wait_connected(page)
            print(
                "PASS two ports, one profile, preview label, reload and WebSocket reconnect"
            )
            manage("restart")
            restarted = read_peer(two)
            assert (
                second["pid"] != restarted["pid"]
                and second["port"] == restarted["port"]
            )
            assert context.request.get(url(restarted) + "/today").status == 401
            check(a, first, "19:20", False)
            authorize(b, restarted)
            check(b, restarted, "22:45", True)
            check(a, first, "19:20", False)
            print("PASS one-sided restart, stale cookie rejected, other session intact")
        finally:
            browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="aurum-sessions-") as tmp:
        main(Path(tmp))
