"""Query the local service via its file capability; never print credentials."""

import json
from pathlib import Path
import sys
from urllib.request import build_opener, ProxyHandler, Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.instance import existing


def client(endpoint=None):
    endpoint = endpoint or existing()
    if not endpoint:
        raise SystemExit("本机后台未就绪")
    local = build_opener(ProxyHandler({}))

    def call(path, method="GET"):
        req = Request(
            f"http://127.0.0.1:{endpoint['port']}" + path,
            method=method,
            headers={"Authorization": "Bearer " + endpoint["token"]},
        )
        return json.load(local.open(req, timeout=5))

    return call


def open_dashboard(endpoint, view="monitor"):
    import webbrowser

    if view not in {"today", "monitor", "review", "ledger", "funds"}:
        raise ValueError("不支持的页面")
    ticket = client(endpoint)("/native/ticket", "POST")["ticket"]
    url = f"http://127.0.0.1:{endpoint['port']}/?open=menu&view={view}#{ticket}"
    if not webbrowser.open(url):
        raise OSError("浏览器未打开。请检查默认浏览器后重试。")


if __name__ == "__main__":
    endpoint = existing()
    if not endpoint:
        raise SystemExit("本机后台未就绪")
    call = client(endpoint)
    state = call("/api/v2/monitor")
    print(
        "pid",
        endpoint["pid"],
        "port",
        endpoint["port"],
        "cycle",
        state["version"],
        "last",
        state["at"],
    )
    print("native", state.get("native"))
    print(
        "feeds",
        [
            (symbol, q["state"], q.get("source"), q.get("ts"))
            for symbol, q in state["items"].items()
        ],
    )
    print("errors", state["errors"])
    print("days", sum(r["count"] for r in state["coverage"]))
    if "--test" in sys.argv:
        print("测试通知", call("/api/v2/test", "POST"))
    for item in state["messages"][:5]:
        if "测试通知" in item["title"]:
            print("测试回执", item["id"], item["status"], item["attempts"])
    if "--open" in sys.argv:
        open_dashboard(endpoint)
