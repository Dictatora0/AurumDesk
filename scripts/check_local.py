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
        import webbrowser

        ticket = call("/native/ticket", "POST")["ticket"]
        webbrowser.open(f"http://127.0.0.1:{endpoint['port']}/?open=menu#{ticket}")
