"""Compare only the production report section and the compiled Vue alternative.

All requests are intercepted in-memory. No server, app import, account or
network is required. The same HTML form, CSS and request code drive both.
"""

import argparse
import gzip
import json
from pathlib import Path
from statistics import median
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright


HERE = Path(__file__).resolve().parent
STATIC = HERE.parents[1] / "static"
ORIGIN = "http://127.0.0.1"
API = "/api/v2/review/decisions/performance"


def fixture(count):
    rows = [
        dict(
            id=1,
            side="buy",
            visible_at=1781748000,
            channel="银行 <甲>",
            vs_hold="1234.50",
            vs_plan=None,
            actual="-2.00",
            reason=None,
            plan_note="同日净值修订，仅更新估值，原计划不可验证",
            actual_note=None,
        ),
        dict(
            id=2,
            side="sell",
            visible_at=1781748200,
            channel="柜台",
            vs_hold=None,
            vs_plan=None,
            actual=None,
            reason="尚未到达评估日",
            actual_note="未到期",
        ),
        dict(
            id=3,
            side="buy",
            visible_at=1781748400,
            channel=None,
            vs_hold=None,
            vs_plan=None,
            actual=None,
            reason="缺当时的真实渠道",
            actual_note="未指定渠道",
        ),
    ]
    samples = (count + 2) // 3
    empty = dict(count=0, median=None, better=0, equal=0, worse=0)
    return dict(
        total=count,
        pending=(count + 1) // 3,
        missing=count // 3,
        truncated=count == 200,
        vs_hold=dict(
            empty, count=samples, median="1234.50" if count else None, better=samples
        ),
        vs_plan=empty,
        actual=dict(
            empty, count=samples, median="-2.00" if count else None, worse=samples
        ),
        rows=[dict(rows[i % 3], id=i + 1) for i in range(count)],
    )


def assets():
    html = (STATIC / "review.html").read_text()
    article = html[html.index('<article class="sheet" id="track">') :]
    article = article[: article.index("</article>") + len("</article>")]
    css = "\n".join(
        (STATIC / f"css/{name}.css").read_text()
        for name in ("ledger", "review", "desk")
    )
    shell = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <style>{css}</style>
        <main class="wrap"><p id="feedback-review"></p>
        <div id="review-content"><section id="weekly">{article}</section></div></main>
        <script src="/report.js"></script>"""
    js = (STATIC / "js/review.js").read_text()
    common = (
        js[: js.index("function stats(")]
        + js[
            js.index('$("track-form").oninput') : js.index("function clearPerformance(")
        ]
    )
    native = js[js.index("function clearPerformance(") :]
    vue = (
        HERE / "dist/report.js"
    ).read_text() + "\nconst {clearPerformance,renderPerformance}=ReviewPilot;"
    return shell, {
        key: common + renderer for key, renderer in [("native", native), ("vue", vue)]
    }


def run(browser, shell, js, *, width=1200, count=3, keyboard=False, screenshot=None):
    page = browser.new_page(viewport={"width": width, "height": 880})
    page.set_default_timeout(4000)
    errors, submissions = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def route(req):
        url = urlparse(req.request.url)
        if not req.request.url.startswith(ORIGIN + "/"):
            errors.append("Unexpected origin " + url.netloc)
            return req.abort()
        if url.path == "/":
            return req.fulfill(body=shell, content_type="text/html")
        if url.path == "/report.js":
            return req.fulfill(body=js, content_type="text/javascript")
        if url.path == API and req.request.method == "POST":
            submissions.append(req.request.post_data_json)
            return req.fulfill(json=fixture(count))
        errors.append("Unexpected resource " + url.path)
        req.abort()

    page.route("**/*", route)
    page.add_init_script("""document.addEventListener("DOMContentLoaded", () => {
        const root = document.getElementById("track-results");
        const observer = new MutationObserver(() => {
          if (root.childElementCount) {
            performance.mark("report-ready");
            observer.disconnect();
          }
        });
        observer.observe(root, { childList: true });
        if (location.search === "?auto") document.getElementById("track-form").requestSubmit();
    })""")
    try:
        page.goto(ORIGIN + ("/" if keyboard else "/?auto"))
        if keyboard:
            for _ in range(4):
                page.keyboard.press("Tab")
            assert page.locator("#track-form button:focus").count()
            page.keyboard.press("Enter")
        page.wait_for_function("""() => performance.getEntriesByName("report-ready").length
            && performance.getEntriesByName("first-contentful-paint").length""")
        result = page.locator("#track-results")
        assert submissions == [dict(days=90, horizon=7, slippage=0)]
        assert result.locator("tbody tr").count() == count
        if not count:
            assert "还没有留存" in result.inner_text()
        if count and keyboard:
            page.keyboard.press("Tab")
            assert page.locator("summary:focus").count()
            page.keyboard.press("Enter")
            assert result.locator("details[open]").count()
            page.keyboard.press("Tab")
            assert result.locator(".scroll:focus").count()
            assert (
                "¥1,234.50" in result.inner_text() and "¥-2.00" in result.inner_text()
            )
            assert (
                "暂无样本" in result.inner_text() and "银行 <甲>" in result.inner_text()
            )
            if width < 500:
                page.keyboard.press("ArrowRight")
                page.wait_for_function(
                    "document.querySelector('.scroll').scrollLeft > 0"
                )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if screenshot:
            page.screenshot(path=screenshot, full_page=True)
        values = result.evaluate("""node => ({
            text: node.textContent.replace(/\\s/g, ''),
            bars: Array.from(node.querySelectorAll('.track-bar span'), e => [e.className, e.style.width])
        })""")
        times = page.evaluate("""() => ['first-contentful-paint','report-ready']
            .map(name=>performance.getEntriesByName(name)[0].startTime)""")
        page.locator('input[name="slippage"]').fill("20")
        assert not result.inner_text().strip()
        assert not errors, errors
        return values, times
    finally:
        page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--chromium", type=Path, help="Existing Chromium headless executable"
    )
    parser.add_argument("--samples", type=int, default=9)
    parser.add_argument(
        "--output", type=Path, default=HERE.parents[1] / "tmp/review-vue"
    )
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    args.output.mkdir(parents=True, exist_ok=True)
    shell, scripts = assets()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=args.chromium)
        report = dict(chromium=browser.version, samples=args.samples, variants={})
        for key, js in scripts.items():
            report["variants"][key] = dict(
                bytes=len(js.encode()),
                gzip_bytes=len(gzip.compress(js.encode(), mtime=0)),
                timings=[],
            )
        for count, width in ((0, 360), (3, 360), (3, 390), (3, 1200), (200, 1200)):
            observed = [
                run(
                    browser,
                    shell,
                    js,
                    width=width,
                    count=count,
                    keyboard=True,
                    screenshot=args.output / f"{key}-{count}-{width}.png",
                )[0]
                for key, js in scripts.items()
            ]
            assert observed[0] == observed[1], "report content differs"
        for i in range(args.samples):
            keys = list(scripts) if i % 2 == 0 else list(reversed(scripts))
            for key in keys:
                _, times = run(browser, shell, scripts[key])
                report["variants"][key]["timings"].append(times)
        for variant in report["variants"].values():
            fcp, ready = zip(*variant["timings"])
            variant.update(fcp_ms=median(fcp), ready_ms=round(median(ready), 2))
        browser.close()
    data = json.dumps(report, indent=2)
    (args.output / "results.json").write_text(data + "\n")
    print(data)


if __name__ == "__main__":
    main()
