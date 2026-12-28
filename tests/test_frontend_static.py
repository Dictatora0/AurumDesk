"""Navigation and assets of the four local workspaces."""

from pathlib import Path

import pytest
from bs4 import BeautifulSoup

STATIC = Path(__file__).resolve().parents[1] / "static"
PAGES = ("today", "monitor", "ledger", "review")


@pytest.mark.parametrize("page", PAGES)
def test_workspace_navigation_and_local_assets(page):
    doc = BeautifulSoup((STATIC / f"{page}.html").read_text(), "html.parser")
    assert doc.select_one('nav a[aria-current="page"]')["href"] == "/" + page
    assert [a["href"] for a in doc.select("header nav a")] == ["/" + p for p in PAGES]
    assert doc.select_one('link[href="/static/css/desk.css"]')
    for icon in doc.select('svg use[href^="/static/"]'):
        path, name = icon["href"].split("#")
        sprite = (STATIC / path.removeprefix("/static/")).read_text()
        assert f'id="{name}"' in sprite
    for a in doc.select('a[href^="#"]'):
        assert doc.find(id=a["href"][1:])
    assert not doc.select('a[href="/"], a[href^="/#"]')
    for node in doc.select("script[src],link[rel=stylesheet]"):
        source = node.get("src") or node["href"]
        assert source.startswith("/static/")
        assert (STATIC / source.removeprefix("/static/")).is_file()
        if node.name == "script":
            assert node.has_attr("defer") or node.get("type") == "module"


def test_retired_page_has_no_remaining_entry_points():
    assert {p.stem for p in STATIC.glob("*.html")} == set(PAGES)
    for path in [*STATIC.glob("*.html"), *STATIC.glob("js/*.js")]:
        source = path.read_text()
        assert "详细分析" not in source
        assert "goldprice-trial" not in source


def test_monitor_keeps_local_chart_and_access_to_saved_rules():
    doc = BeautifulSoup((STATIC / "monitor.html").read_text(), "html.parser")
    assert doc.select_one(
        'script[src="/static/vendor/lightweight-charts.standalone.production.js"]'
    )
    assert doc.select_one("#plot")
    assert doc.select_one("#rules #original-rules")
