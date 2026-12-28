"""Offline browser regression with an isolated service, collision and duplicate launch."""

import os
import json
import subprocess
import time
import sys
import sqlite3
import tempfile
import socket
from pathlib import Path
from playwright.sync_api import sync_playwright
from urllib.request import build_opener, ProxyHandler, Request

root = Path.cwd()
work = root / "tmp/browser-check"
work.mkdir(exist_ok=True, parents=True)
command = (
    [sys.executable, str(root / "run.py")]
    if len(sys.argv) < 2
    else [str(Path(sys.argv[1]).resolve())]
)


def check_ledger_pricing(page):
    """Run before any purchases, then void the sample opening for the remaining checks."""
    modal = page.locator("#trade-modal")
    trade = page.locator("#trade")
    mode = trade.locator("#pricing")
    summary = trade.locator("#trade-sum")

    def field(name):
        return trade.locator(f"[name={name}]")

    def close():
        trade.get_by_role("button", name="取消").click()
        modal.wait_for(state="hidden")

    def save():
        trade.locator("button[type=submit]").click()
        modal.wait_for(state="hidden", timeout=4500)

    page.locator("#create").click()
    field("form").select_option("bank")
    assert field("side").input_value() == "opening"
    assert "均克价" in trade.locator("#price-label").inner_text()
    assert field("amount").is_disabled() and field("fee").is_disabled()
    trade.locator("#new-buy").click()
    assert field("side").input_value() == "buy"
    field("quantity").fill("1")
    field("unit_price").fill("610.005")
    field("fee").fill("1")
    assert "¥611.01" in summary.inner_text()
    mode.select_option("net")
    assert field("amount").input_value() == "611.01"
    assert "¥611.01" in summary.inner_text() and field("unit_price").is_disabled()
    mode.select_option("gross")
    assert field("amount").input_value() == "610.01"
    field("side").select_option("opening")
    field("form").select_option("online")
    assert mode.input_value() == "unit"
    field("quantity").fill("5")
    assert "成本未知" in summary.inner_text()
    field("unit_price").fill("0")
    assert "¥0.00" in summary.inner_text()
    for kind in ["fund", "etf"]:
        field("kind").select_option(kind)
        assert (
            mode.input_value() == "unit"
            and "每份" in trade.locator("#price-label").inner_text()
        )
        assert (
            field("unit_price").input_value() == ""
            and field("quantity").input_value() == ""
        )
        field("quantity").fill("100")
        field("unit_price").fill("7.12345")
        assert "¥712.35" in summary.inner_text()
    field("kind").select_option("jewelry")
    assert (
        field("quantity").input_value() == "1"
        and field("quantity").get_attribute("readonly") is not None
    )
    assert field("unit_price").is_disabled() and field("amount").is_visible()
    field("kind").select_option("gold")
    field("form").select_option("bar")
    assert mode.input_value() == "gross" and field("pieces").is_visible()
    assert field("quantity").input_value() == ""
    close()

    page.locator("#start-opening").click()
    field("form").select_option("bank")
    field("channel").fill("示例银行")
    field("at").fill("2026-02-20T14:00:00")
    field("quantity").fill("2.5")
    field("unit_price").fill("680.122")
    assert "¥1,700.31" in summary.inner_text()
    mode.select_option("gross")
    assert field("amount").input_value() == "1700.31"
    mode.select_option("unit")
    assert field("unit_price").input_value() == "680.122"
    page.screenshot(path=str(work / "opening-bank.png"))
    page.set_viewport_size({"width": 360, "height": 800})
    assert modal.evaluate("el=>el.scrollWidth<=el.clientWidth")
    page.screenshot(path=str(work / "opening-bank-narrow.png"))
    save()
    holdings = page.locator("#holdings")
    holdings.get_by_text("¥1,700.31", exact=True).first.wait_for()
    rows = page.locator("#rows")
    rows.get_by_text("详情", exact=True).first.click()
    assert "680.122 元/克" in page.locator("#details").inner_text()
    page.keyboard.press("Escape")
    rows.get_by_text("更正", exact=True).first.click()
    assert (
        mode.input_value() == "unit" and field("unit_price").input_value() == "680.122"
    )
    field("quantity").fill("5")
    assert "¥3,400.61" in summary.inner_text()
    save()
    holdings.get_by_text("¥3,400.61", exact=True).first.wait_for()
    holdings.get_by_text("卖出", exact=True).first.click()
    assert (
        field("form").input_value() == "bank"
        and field("channel").input_value() == "示例银行"
    )
    field("unit_price").fill("700")
    field("fee").fill("3")
    assert "¥3,497.00" in summary.inner_text()
    close()
    page.locator("#create").click()
    field("form").select_option("bank")
    assert field("side").input_value() == "buy" and mode.input_value() == "unit"
    close()
    page.once("dialog", lambda d: d.accept())
    rows.get_by_text("撤销", exact=True).first.click()
    page.locator("#start-opening").wait_for()
    page.set_viewport_size({"width": 1320, "height": 940})
    print(
        "opening, pricing modes, fee rounding, corrections and product defaults passed"
    )


with (
    tempfile.TemporaryDirectory() as folder,
    socket.socket() as occupied,
    (work / "ui-service.log").open("w") as log,
):
    occupied.bind(("127.0.0.1", 0))
    occupied.listen()
    env = {
        **os.environ,
        "GOLDPRICE_LEGACY": "",
        "GOLDPRICE_OFFLINE": "1",
        "GOLDPRICE_HOME": folder,
        "GOLDPRICE_ENV_FILE": "",
        "ENABLE_NOTIFICATION": "true",
    }
    env.pop("PYTHONPATH", None)
    env.pop("DATABASE_PATH", None)
    path = Path(folder) / "monitor.instance"
    cmd = [*command, "--port", str(occupied.getsockname()[1])]
    proc = subprocess.Popen(cmd, cwd=folder, env=env, stdout=log, stderr=log)
    try:
        opener = build_opener(ProxyHandler({}))
        for _ in range(120):
            if proc.poll() is not None:
                raise RuntimeError("service exit")
            if path.is_file():
                info = json.loads(path.read_text())
                assert info["port"] != occupied.getsockname()[1]
                url = "http://127.0.0.1:" + str(info["port"])
                try:
                    if opener.open(url + "/healthcheck", timeout=1).status == 200:
                        break
                except OSError:
                    pass
            time.sleep(0.3)
        else:
            raise RuntimeError("startup timeout")
        other = subprocess.run(
            cmd, cwd=root, env=env, timeout=40, stdout=subprocess.PIPE, stderr=log
        )
        assert (
            other.returncode == 0
            and "复用" in other.stdout.decode()
            and proc.poll() is None
        )
        print("single instance", info["port"], flush=True)
        with sqlite3.connect(str(Path(folder) / "monitor.db")) as db:
            from datetime import date, timedelta

            for i in range(60):
                day = str(date.today() - timedelta(days=i))
                price = 785 - i / 3
                db.execute(
                    "INSERT INTO daily_bars VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        day,
                        price,
                        price + 2,
                        price - 2,
                        price + 1,
                        120,
                        "模拟回放",
                        int(time.time()),
                        1,
                    ),
                )
            for symbol, contract, price in [
                ("Au99.99", "", 785.5),
                ("XAU/USD", "", 3636.99),
                ("USD/CNY", "", 6.6808),
                ("GC", "GC2702", 3653.849),
            ]:
                db.execute(
                    "insert into quotes(symbol,contract,ts,received,price,source,quality) values(?,?,?,?,?,?,?)",
                    (
                        symbol,
                        contract,
                        1798223398,
                        1798223398,
                        price,
                        "测试样本",
                        "delayed",
                    ),
                )
        # Exercise the real native request shape in this isolated, offline instance.
        pulse = Request(
            url
            + "/native/claim?network=online&power=idle&permission=authorized&login=true&overnight=false",
            data=json.dumps(
                [{"kind": "wake", "id": "demo-wake", "at": int(time.time())}]
            ).encode(),
            headers={
                "Authorization": "Bearer " + info["token"],
                "Content-Type": "application/json",
            },
            method="POST",
        )
        assert json.load(opener.open(pulse)) == {}
        req = Request(
            url + "/native/ticket",
            headers={"Authorization": "Bearer " + info["token"]},
            method="POST",
        )
        ticket = json.load(opener.open(req))["ticket"]
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1320, "height": 870})
            errors = []
            page.on(
                "response",
                lambda r: print("response", r.status, r.url.split("?")[0])
                if r.status >= 400
                else None,
            )
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on(
                "console",
                lambda msg: errors.append(msg.text[:200])
                if msg.type == "error"
                else None,
            )
            page.set_default_timeout(8000)
            requests = []
            page.on(
                "request",
                lambda r: requests.append(r.url.split("/api/v2/")[-1].split("?")[0]),
            )
            page.goto(url + "/?open=menu#" + ticket)
            page.wait_for_url("**/monitor")
            assert "AurumDesk" in page.title()
            assert page.locator("header .brand").inner_text().strip() == "AurumDesk"
            page.wait_for_load_state("networkidle")
            print(
                page.locator("body").inner_text()[:240],
                len(page.locator("#plot canvas").all()),
                errors[:2],
                flush=True,
            )
            page.screenshot(path=str(work / "monitor.png"))
            assert page.locator("#plot canvas").count() > 0
            assert page.locator("#runtime").count() == 1
            assert "60 个交易日" in page.locator("#origin").inner_text()
            assert "787.00" in page.locator("#extremes").inner_text()
            page.locator('#chart-type [data-style="area"]').click()
            assert (
                page.locator('#chart-type [aria-pressed="true"]').inner_text()
                == "收盘线"
            )
            assert page.locator("#plot canvas").count() > 0
            page.locator('#chart-type [data-style="candle"]').click()
            assert requests.count("bars") == 1, requests.count("bars")
            await_refresh = "async () => {await refresh();await refresh()}"
            page.evaluate(await_refresh)
            assert requests.count("bars") == 1
            old_count = requests.count("monitor")
            page.evaluate("""() => {
                Object.defineProperty(document, "hidden", {value:true,configurable:true});
                document.dispatchEvent(new Event("visibilitychange"));
            }""")
            page.evaluate(await_refresh)
            assert requests.count("monitor") == old_count
            with page.expect_response(lambda r: r.url.endswith("/api/v2/monitor")):
                page.evaluate("""() => {
                    delete document.hidden;
                    document.dispatchEvent(new Event("visibilitychange"));
                }""")
            page.wait_for_load_state("networkidle")
            assert requests.count("monitor") == old_count + 1
            assert requests.count("bars") == 1
            page.locator('#range [data-days="0"]').click()
            page.get_by_role("button", name="查看 90 天日线").wait_for()
            assert page.locator("#chart-type").is_hidden()
            page.get_by_role("button", name="查看 90 天日线").click()
            page.locator("#plot canvas").first.wait_for()
            assert page.locator("#chart-type").is_visible()
            with page.expect_response(
                lambda r: r.url.endswith("/api/v2/bars?days=10000")
            ) as all_days:
                page.locator('#range [data-days="10000"]').click()
            assert all_days.value.ok
            page.locator("#plot canvas").first.wait_for()
            print(
                "chart modes, empty intraday, background suspension and unchanged requests checked"
            )
            assert "夜间持续监控" in page.locator("#readiness").inner_text()
            page.locator("#source-log summary").click()
            assert "XAU/USD" in page.locator("#feed-log").inner_text()
            page.locator("#source-log summary").click()
            page.locator("#transitions summary").click()
            assert "系统唤醒" in page.locator("#machine-events").inner_text()
            page.locator("#runtime").screenshot(path=str(work / "runtime.png"))
            assert not page.locator("#original-rules").is_visible()
            assert page.evaluate("""async()=> (await fetch(
              '/api/alerts?name=sample&rule_type=price_below&threshold=680&channels=system',
              {method:'POST'})).ok""")
            page.reload()
            page.locator("#original-rules summary").click()
            page.locator("#original-rules").get_by_text("暂停提醒").click()
            page.locator("#original-rules").get_by_text("恢复提醒").click()
            page.locator("#original-rules").get_by_text("暂停提醒").wait_for()
            page.once("dialog", lambda d: d.accept())
            page.locator("#original-rules").get_by_text("删除", exact=True).click()
            page.locator("#original-rules").wait_for(state="hidden")
            page.get_by_role("button", name="添加规则").click()
            page.locator("input[name=threshold]").fill("700")
            page.locator("#test-days").select_option("7")
            page.locator("#test-rule").click()
            page.locator("#rule-results").get_by_text(
                "样本不足", exact=False
            ).wait_for()
            page.locator("#editor").screenshot(path=str(work / "rule-preview.png"))
            page.locator("input[name=threshold]").fill("701")
            assert not page.locator("#rule-results").inner_text()
            page.locator("input[name=threshold]").fill("700")
            page.get_by_text("保存规则").click()
            page.get_by_text("700 元/克").first.wait_for()
            page.locator("#rules-body tr:last-child").get_by_text("已启用").click()
            page.locator("#rules-body tr:last-child").get_by_text("已暂停").wait_for()
            with page.expect_response("**/api/v2/test") as delivery:
                page.locator("#test").click()
            assert delivery.value.ok
            assert (
                json.load(
                    opener.open(
                        Request(
                            url + "/api/v2/monitor",
                            headers={"Authorization": "Bearer " + info["token"]},
                        )
                    )
                )["messages"][0]["status"]
                == "pending"
            )
            page.set_viewport_size({"width": 390, "height": 844})
            page.evaluate("window.scrollTo(0,0)")
            page.wait_for_timeout(400)
            page.screenshot(path=str(work / "mobile.png"))
            page.wait_for_function(
                "() => chart.timeScale().getVisibleLogicalRange()?.from < 1"
            )
            assert page.evaluate("chart.timeScale().getVisibleLogicalRange().to >= 59")
            assert page.locator("#rules .scroll").evaluate(
                "(node) => node.scrollWidth <= node.clientWidth"
            )
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.locator("#runtime").screenshot(path=str(work / "runtime-mobile.png"))
            assert not errors, errors
            page.set_viewport_size({"width": 1320, "height": 940})
            assert page.get_by_role("link", name="个人账本").count() == 1
            page.get_by_role("link", name="个人账本").click()
            page.wait_for_url("**/ledger")
            assert "AurumDesk" in page.title()
            assert page.locator("header .brand").inner_text().strip() == "AurumDesk"
            page.locator("#start-opening").wait_for()
            page.screenshot(path=str(work / "ledger-empty.png"))
            check_ledger_pricing(page)
            page.locator("#create").click()
            page.locator("#trade [name=at]").fill("2026-03-01T14:15:00")
            page.locator("#trade [name=quantity]").fill("10")
            page.locator("#trade [name=amount]").fill("6000")
            page.locator("#trade [name=fee]").fill("10")
            page.locator("#trade [name=channel]").fill("银行")
            page.locator("#trade button[type=submit]").click()
            page.locator("#trade-modal").wait_for(state="hidden")
            page.locator("#holdings").get_by_text("10 克", exact=True).first.wait_for()
            page.locator("#holdings button").first.click()
            page.locator("#quote [name=price]").fill("680")
            page.locator("#quote [name=source]").fill("银行")
            page.locator("#quote button[type=submit]").click()
            page.locator("#quote-modal").wait_for(state="hidden")
            page.locator("#holdings").get_by_text(
                "¥6,800.00", exact=True
            ).first.wait_for()
            page.locator("#open-import").click()
            page.locator("#file").set_input_files(
                dict(
                    name="test.csv",
                    mimeType="text/csv",
                    buffer="类别,方向,成交时间,数量,单位,单价,手续费,渠道\n投资金,买入,2026-03-02,10,克,640,10,金条\n投资金,卖出,2026-03-03,5,克,650,5,银行\n".encode(),
                )
            )
            page.locator("#preview").click()
            page.locator("#confirm-import:enabled").wait_for()
            page.screenshot(path=str(work / "ledger-import.png"))
            page.locator("#confirm-import").click()
            page.locator("#import-modal").wait_for(state="hidden")
            page.locator("#holdings").get_by_text(
                "¥9,415.00", exact=True
            ).first.wait_for()
            assert "240.00" in page.locator("#realized").inner_text()
            page.locator("#feedback").wait_for(state="hidden")
            page.locator("#holdings").screenshot(path=str(work / "ledger-accounts.png"))
            page.screenshot(path=str(work / "ledger.png"), full_page=True)
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            bank = page.locator(".account-row").filter(has_text="银行").first
            for action, direction, qty in (("买入", "buy", ""), ("卖出", "sell", "5")):
                bank.get_by_role("button", name=action, exact=True).click(timeout=2500)
                assert page.locator("#trade [name=channel]").input_value() == "银行"
                assert page.locator("#trade [name=side]").input_value() == direction
                assert page.locator("#trade [name=quantity]").input_value() == qty
                page.keyboard.press("Escape")
                page.locator("#trade-modal").wait_for(state="hidden")
            page.locator("#feedback").wait_for(state="hidden")
            page.screenshot(path=str(work / "ledger-mobile.png"), full_page=True)
            page.locator("#rows").get_by_text("更正", exact=True).first.click()
            page.locator("#trade [name=fee]").fill("6")
            page.locator("#trade button[type=submit]").click()
            page.locator("#trade-modal").wait_for(state="hidden")
            page.locator("#realized").filter(has_text="239.00").wait_for()
            page.set_viewport_size({"width": 1320, "height": 940})
            from openpyxl import load_workbook
            from io import BytesIO

            with opener.open(
                Request(
                    url + "/api/v2/imports/template.xlsx",
                    headers={"Authorization": "Bearer " + info["token"]},
                )
            ) as response:
                workbook = load_workbook(BytesIO(response.read()))
            sheet = workbook.active
            cells = {
                "类别": "首饰",
                "方向": "买入",
                "成交时间": "2026-03-04",
                "数量": 1,
                "单位": "件",
                "金额": 3800,
                "金额口径": "未含手续费",
                "手续费": 0,
                "渠道": "金店",
                "首饰编号": "项链",
                "毛重": 6.25,
                "纯度百分比": 80,
                "工费": 300,
            }
            sheet.append([cells.get(c.value) for c in sheet[1]])
            buf = BytesIO()
            workbook.save(buf)
            page.locator("#open-import").click()
            page.locator("#file").set_input_files(
                dict(
                    name="test.xlsx",
                    mimeType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    buffer=buf.getvalue(),
                )
            )
            page.locator("#preview").click()
            page.locator("#confirm-import:enabled").wait_for()
            page.locator("#confirm-import").click()
            page.locator("#holdings").get_by_text("含金 5 克").wait_for()
            page.get_by_role("button", name="回收报价").click()
            page.locator("#quote [name=price]").fill("660")
            page.locator("#quote [name=fee]").fill("20")
            page.locator("#quote [name=source]").fill("金店")
            page.locator("#quote button[type=submit]").click()
            page.locator("#holdings").get_by_text("¥3,280.00", exact=True).wait_for()
            page.screenshot(path=str(work / "ledger-multi.png"), full_page=True)
            new_ticket = json.load(opener.open(req))["ticket"]
            page.goto(url + "/?open=menu&view=ledger#" + new_ticket)
            page.wait_for_url("**/ledger")
            assert "AurumDesk" in page.title()
            assert page.locator("header .brand").inner_text().strip() == "AurumDesk"
            page.locator("#realized").filter(has_text="239.00").wait_for()
            print("ledger ui and CSV/XLSX checks passed")
            page.goto(url + "/")
            page.wait_for_load_state("networkidle")
            page.wait_for_url("**/today")
            page.locator("#calendar-next").wait_for()
            assert not page.locator('nav a[href="/"]').count()
            page.goto(url + "/ledger")
            page.locator("#new-plan").click()
            page.locator("#plan-name").fill("六月积存")
            page.locator("#plan-reference").fill("700")
            page.locator("#plan-budget").fill("6000")
            page.locator("#generate-plan").click()
            assert page.locator("#plan-draft [name=target]").count() == 3
            assert (
                page.locator("#plan-draft [name=target]").nth(2).input_value()
                == "672.28"
            )
            page.screenshot(path=str(work / "plan-setup.png"))
            page.locator("#plan-editor button[type=submit]").click()
            batches = page.locator("#plans .installment")
            one = batches.first
            one.get_by_text("登记买入").click()
            page.locator("#trade [name=quantity]").fill("3")
            page.locator("#trade [name=amount]").fill("1996")
            page.locator("#trade [name=fee]").fill("4")
            page.locator("#trade [name=channel]").fill("银行")
            page.locator("#trade button[type=submit]").click()
            one.get_by_text("预算已满").wait_for()
            assert "¥2,000.00" in one.inner_text()
            page.reload()
            one.get_by_text("预算已满").wait_for()
            page.locator("#rows button", has_text="更正").first.click()
            page.locator("#trade [name=fee]").fill("3")
            page.locator("#trade button[type=submit]").click()
            one.get_by_text("余 ¥1.00").wait_for()
            two = batches.nth(1)
            two.get_by_text("关联流水").click()
            page.locator("#available-trades").select_option(index=1)
            page.locator("#link-form [type=submit]").click()
            two.get_by_text("预算已满").wait_for()
            assert "超支" in two.inner_text()
            page.screenshot(path=str(work / "plans.png"), full_page=True)
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.screenshot(path=str(work / "plans-mobile.png"), full_page=True)
            two.get_by_text("关联流水").click()
            page.on("dialog", lambda d: d.accept())
            page.get_by_role("button", name="解除关联").click()
            two.get_by_text("余 ¥2,000.00").wait_for()
            assert page.locator("#rows tr").count() == 5
            batches.nth(2).get_by_text("手动完成").click()
            batches.nth(2).get_by_text("手动完成", exact=True).wait_for()
            page.get_by_text("暂停提醒", exact=True).click()
            page.get_by_text("恢复提醒", exact=True).click()
            page.get_by_text("暂停提醒", exact=True).wait_for()
            page.set_viewport_size({"width": 1320, "height": 900})
            page.goto(url + "/static/index.html")
            page.wait_for_url("**/today")
            page.locator('nav a[href="/ledger"]').click()
            page.locator("#new-plan").click()
            page.locator("#plan-reference").fill("700")
            page.locator("#generate-plan").click()
            page.locator("#plan-name").fill("另一份计划")
            page.locator("#plan-editor [type=submit]").click()
            page.get_by_role("heading", name="另一份计划").wait_for()
            new_ticket = json.load(opener.open(req))["ticket"]
            page.goto(url + "/?open=menu&view=ledger&plan=1#" + new_ticket)
            page.wait_for_url("**/ledger#plan-1")
            page.get_by_role("heading", name="六月积存").wait_for()
            assert page.locator("#plan-selector").input_value() == "1"
            print(
                "plan, ledger, home redirect, notification route and mobile checks passed"
            )
            # Seed published data only in the throw-away DB, without live polling.
            with sqlite3.connect(str(Path(folder) / "monitor.db")) as db:
                stamp = int(time.time())
                for key, price in [
                    ("etf:518880:", 4.891),
                    ("fund:000216:A", 2.7004),
                    ("fund:000217:C", 2.6224),
                ]:
                    is_nav = key.startswith("fund:")
                    q = db.execute(
                        "INSERT INTO quotes(symbol,ts,received,price,source,quality) VALUES(?,?,?,?,?,?)",
                        (
                            key,
                            stamp,
                            stamp,
                            price,
                            "模拟来源",
                            "ok" if is_nav else "close",
                        ),
                    ).lastrowid
                    db.execute(
                        "INSERT INTO fund_feeds(asset,quote_id,last_poll,last_ok) VALUES(?,?,?,?)",
                        (key, q, stamp, stamp),
                    )
                    if is_nav:
                        db.execute(
                            "INSERT INTO fund_nav_versions VALUES(?,?,?,?,?,?,?,?)",
                            (
                                key,
                                str(date.today()),
                                1,
                                str(price),
                                stamp,
                                stamp,
                                q,
                                "new",
                            ),
                        )
            new_ticket = json.load(opener.open(req))["ticket"]
            page.goto(url + "/?open=menu&view=funds#" + new_ticket)
            page.wait_for_url("**/ledger#funds")
            etf = page.locator('#funds [data-code="518880"]')
            a = page.locator('#funds [data-code="000216"]')
            c = page.locator('#funds [data-code="000217"]')
            a.get_by_text("2.7004", exact=True).wait_for()
            assert "2.6224" in c.inner_text()
            etf.get_by_text("设提醒").click()
            page.locator("#fund-rule [name=threshold]").fill("4.900")
            page.locator("#fund-rule [type=submit]").click()
            page.locator("#fund-rules").get_by_text("4.900", exact=False).wait_for()
            page.locator("#fund-rules").get_by_text("暂停", exact=True).click()
            page.locator("#fund-rules").get_by_text("恢复", exact=True).click()
            page.locator("#fund-rules").get_by_text("暂停", exact=True).wait_for()
            a.get_by_text("建计划").click()
            assert page.locator("#plan-asset").input_value() == "fund:000216:A"
            assert page.locator("#plan-reference").input_value() == "2.7004"
            page.locator("#plan-count").fill("2")
            page.locator("#plan-budget").fill("1000")
            page.locator("#generate-plan").click()
            assert (
                page.locator("#plan-draft [name=target]").nth(1).input_value()
                == "2.6464"
            )
            page.locator("#plan-editor [type=submit]").click()
            page.locator("#plans").get_by_text("元/份", exact=True).first.wait_for()
            before = page.locator("#value").inner_text()
            for cancel in (True, False):
                page.locator("#plans .installment").first.get_by_text(
                    "登记申购"
                ).click()
                page.locator("#subscription [name=amount]").fill("500")
                page.locator("#subscription [name=channel]").fill("银行")
                page.locator("#subscription [type=submit]").click()
                page.locator("#pending-orders").get_by_text(
                    "确认份额", exact=True
                ).wait_for()
                assert page.locator("#value").inner_text() == before
                if cancel:
                    page.locator("#pending-orders").get_by_text(
                        "撤单", exact=True
                    ).click()
                    page.locator("#pending-orders").get_by_text(
                        "撤单", exact=True
                    ).wait_for(state="hidden")
            page.locator("#funds").screenshot(
                path=str(work / "funds.png"),
                mask=[],
                style="#feedback{visibility:hidden}",
            )
            page.locator("#pending-orders").get_by_text("确认份额", exact=True).click()
            page.locator("#receipt [name=quantity]").fill("190")
            page.locator("#receipt [name=fee]").fill("2")
            page.locator("#receipt [type=submit]").click()
            page.locator("#plans .installment").first.get_by_text("预算已满").wait_for()
            page.locator("#holdings").get_by_text("¥513.08", exact=True).wait_for()
            assert page.locator("#rows tr").count() == 6
            page.locator("#plans .installment").nth(1).get_by_text("登记买入").click()
            assert page.locator("#trade [name=code]").input_value() == "000216"
            assert page.locator("#trade [name=share]").input_value() == "A"
            assert page.locator("#trade-plan").input_value()
            page.keyboard.press("Escape")
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.locator("#funds").screenshot(
                path=str(work / "funds-mobile.png"),
                style="#feedback{visibility:hidden}",
            )
            a.get_by_text("详情", exact=True).click()
            assert "2.7004" in page.locator("#fund-detail").inner_text()
            page.locator("#toggle-watch").click()
            a.get_by_text("已暂停", exact=True).wait_for()
            page.locator("#holdings").get_by_text("待估值", exact=True).wait_for()
            print("fund quotes, rules, orders, plans and mobile checks passed")
            new_ticket = json.load(opener.open(req))["ticket"]
            page.goto(url + "/?open=menu&view=review#" + new_ticket)
            page.wait_for_url("**/review")
            assert "AurumDesk" in page.title()
            assert page.locator("header .brand").inner_text().strip() == "AurumDesk"
            page.locator("#review-content").wait_for()
            page.locator("#week-chart svg").wait_for()
            page.locator("#history-coverage").click()
            assert page.locator("#ohlc-days tbody tr").count() > 0
            page.locator("#history-coverage").click()
            assert page.locator("#trades tbody tr").count() >= 1
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.screenshot(path=str(work / "review-mobile.png"))
            page.set_viewport_size({"width": 1320, "height": 940})
            page.locator("#prev-week").click()
            page.locator("#next-week:enabled").wait_for()
            page.locator("#next-week").click()
            page.locator("#next-week:disabled").wait_for()
            page.screenshot(path=str(work / "review.png"))
            page.locator("#tab-strategy").click()
            page.locator("#fee-bps").fill("4")
            page.locator("#run-review").click()
            page.locator("#run-result [data-run]").wait_for()
            page.screenshot(path=str(work / "review-strategy.png"))
            page.reload()
            page.locator("#run-result [data-run]").wait_for()
            page.locator("#tab-forecast").click()
            page.locator("#replay-table tbody tr").first.wait_for()
            assert (
                "价格不变基线" in page.locator("#replay-table .comparison").inner_text()
            )
            page.locator("#toggle-capture").click()
            page.get_by_role("button", name="恢复自动留存").wait_for()
            page.locator("#toggle-capture").click()
            page.get_by_role("button", name="暂停自动留存").wait_for()
            page.screenshot(path=str(work / "review-forecast.png"))
            page.set_viewport_size({"width": 390, "height": 844})
            for part in ["forecast", "strategy", "weekly"]:
                page.locator("#tab-" + part).click()
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            print(
                "weekly report, journal, simulations, forecast audit and mobile checks passed"
            )
            assert not errors, errors
            print("ui passed")
            page.goto(url + "/today")
            page.locator("#assets .record").first.wait_for()
            assert "Au99.99" in page.locator("#markets").inner_text()
            trend = page.locator('#trend-plot [role="slider"]')
            trend.wait_for()
            assert "60 个交易日" in page.locator("#trend-period").inner_text()
            n_bars = requests.count("bars")
            page.locator('#trend-days [data-days="30"]').click()
            assert int(trend.get_attribute("aria-valuemax")) < 59
            trend.press("Home")
            assert trend.get_attribute("aria-valuenow") == "0"
            first_close = page.locator("#trend-value").inner_text()
            trend.press("ArrowRight")
            assert first_close != page.locator("#trend-value").inner_text()
            page.locator('#trend-days [data-days="365"]').click()
            assert trend.get_attribute("aria-valuemax") == "59"
            page.locator('#trend-days [data-days="90"]').click()
            assert requests.count("bars") == n_bars
            page.locator("#privacy").click()
            assert not page.locator("#personal").is_visible()
            assert trend.is_visible()
            page.reload()
            trend.wait_for()
            assert page.locator("#personal").is_hidden()
            assert page.locator("#privacy").inner_text() == "显示金额"
            page.locator("#privacy").click()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.locator("#calendar-panel summary").click()
            page.locator("#calendar-body h3").first.wait_for()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.screenshot(path=str(work / "today-390.png"), full_page=True)
            page.locator("#calendar-panel summary").click()
            page.locator("#bank-open").click()
            page.locator("#bank-status").get_by_text("离线模式", exact=False).wait_for()
            page.keyboard.press("Escape")
            page.route(
                "**/api/v2/today/banks",
                lambda route: route.fulfill(
                    json={
                        "offline": False,
                        "fetched": int(time.time()),
                        "items": [
                            {
                                "name": "合成银行甲",
                                "at": int(time.time()) - 1,
                                "ask": "698",
                                "bid": "694",
                                "fresh": True,
                            },
                            {
                                "name": "合成银行乙",
                                "at": None,
                                "day": "2026-12-18",
                                "ask": "699",
                                "bid": "698",
                                "fresh": False,
                            },
                            {
                                "name": "合成渠道丙",
                                "at": int(time.time()) - 500,
                                "last": "700",
                                "fresh": False,
                            },
                        ],
                    }
                ),
            )
            page.locator("#bank-open").click()
            page.locator("#bank-board").get_by_text("仅参考", exact=False).wait_for()
            assert page.locator("#bank-modal").evaluate(
                "(el)=>el.scrollWidth<=el.clientWidth"
            )
            page.locator("#bank-modal").screenshot(path=str(work / "banks-mobile.png"))
            page.locator("#bank-board .bank-row").nth(1).get_by_role("button").click()
            assert not page.locator("#price-form [name=at]").input_value()
            assert not page.locator("#price-form [name=ask]").input_value()
            page.keyboard.press("Escape")
            page.locator("#bank-open").click()
            page.locator("#bank-board .bank-row").first.get_by_role("button").click()
            assert page.locator("#price-form [name=ask]").input_value() == "698"
            page.locator("#price-form button[type=submit]").click()
            page.locator("#quotes").get_by_text(
                "合成银行甲", exact=False
            ).first.wait_for()
            page.unroute("**/api/v2/today/banks")
            page.set_viewport_size({"width": 1320, "height": 920})
            page.locator("#add-quote").click()
            form = page.locator("#price-form")
            form.locator("[name=channel]").fill("测试银行")
            form.locator("[name=source]").fill("隔离样本")
            form.locator("[name=ask]").fill("697")
            form.locator("button[type=submit]").click()
            page.locator("#quotes").get_by_text(
                "测试银行", exact=False
            ).first.wait_for()
            page.locator("#compare-channels").click()
            for row in page.locator(".cost-line").all():
                row.locator("input[type=checkbox]").check()
                row.locator("[name=buy_fee]").fill("0")
            page.locator("#channel-form button[type=submit]").click()
            page.locator("#channel-results").get_by_text("买入实付最低").wait_for()
            assert (
                "测试银行"
                in page.locator("#channel-results .row")
                .filter(has_text="买入实付最低")
                .inner_text()
            )
            page.locator("#channel-modal").screenshot(
                path=str(work / "channel-comparison.png")
            )
            page.locator("#channel-form [name=quantity]").fill("2")
            assert not page.locator("#channel-results").inner_text()
            page.keyboard.press("Escape")
            page.screenshot(path=str(work / "today.png"), full_page=True)
            assert not errors, errors
            print("today: privacy, assets, channel quotes, 390 + 1320")
            page.locator("#budget-open").click()
            page.locator("#start-period").click()
            budget = page.locator("#budget-edit")
            budget.locator("[name=amount]").fill("10000")
            budget.locator("button[type=submit]").click()
            budget.locator("#budget-confirm").click()
            page.locator("#budget-period").get_by_text(
                "初始额度", exact=False
            ).first.wait_for()
            page.screenshot(path=str(work / "budget.png"))
            page.locator("#budget-modal .close").first.click()
            page.locator("#budget-summary").get_by_text(
                "可用总额度", exact=False
            ).first.wait_for()
            print("budget preview and confirmation")
            page.locator("#goal-open").click()
            goal = page.locator("#goal-form")
            goal.locator("[name=kind]").select_option("cap")
            goal.locator("[name=value]").fill("3000")
            goal.locator("button[type=submit]").click()
            goal.locator("#goals").get_by_text("持仓超过", exact=False).wait_for()
            goal.locator("#goals button").first.click()
            goal.locator("#goals button").first.wait_for(state="detached")
            page.keyboard.press("Escape")
            page.locator("#basket-open").click()
            page.locator("#basket-add").click()
            for name, value in dict(
                price="697", step="1", fee="5", minimum_fee="3"
            ).items():
                page.locator(f"#basket-rows [name={name}]").fill(value)
            page.locator("#basket-form button[type=submit]").click()
            page.locator("#basket-result").get_by_text(
                "剩余总额度", exact=False
            ).wait_for()
            page.keyboard.press("Escape")
            before_trades = page.evaluate(
                "fetch('/api/v2/transactions').then(r=>r.json()).then(v=>v.items.length)"
            )
            assert not errors, errors
            page.locator("#decision-open").click()
            calc = page.locator("#decision-form")
            for name, value in dict(
                price="697", quantity="2", step="1", fee="5", limit="695"
            ).items():
                calc.locator(f"input[name={name}]").fill(value)
            calc.locator("button[type=submit]").click()
            page.locator("#preview-result").get_by_text(
                "1,399.00", exact=False
            ).first.wait_for()
            page.screenshot(path=str(work / "decision.png"))
            page.locator("#keep-decision").click()
            page.locator("#defer-reason").fill("等待渠道价回落")
            page.locator("#defer-save").click()
            page.locator("#outcomes").get_by_text(
                "等待渠道价回落", exact=False
            ).first.wait_for()
            page.keyboard.press("Escape")
            page.goto(url + "/review")
            page.locator("#decision-week").get_by_text(
                "等待渠道价回落", exact=False
            ).first.wait_for()
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.locator("#track-form button").click()
            page.locator(".track-metrics").wait_for()
            page.locator("#track-results summary").click()
            page.locator("#track").screenshot(path=str(work / "performance.png"))
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert before_trades == page.evaluate(
                "fetch('/api/v2/transactions').then(r=>r.json()).then(v=>v.items.length)"
            )
            print("threshold, basket and decision saved and reviewed with no trade")
            before = page.evaluate(
                "fetch('/api/v2/ledger').then(r=>r.json()).then(v=>v.version)"
            )
            page.goto(url + "/monitor?notification=1")
            page.locator("#notification-detail[open]").wait_for()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.keyboard.press("Escape")
            page.locator("#notification-detail").wait_for(state="hidden")
            assert before == page.evaluate(
                "fetch('/api/v2/ledger').then(r=>r.json()).then(v=>v.version)"
            )
            assert not errors, errors
            # An account with a quote but no holdings cannot borrow the other bank's grams.
            current = page.request.get(url + "/api/v2/budgets").json()
            invalid = page.request.post(
                url + "/api/v2/transactions",
                data=dict(
                    version=current["version"],
                    entry=dict(
                        at=current["period"]["at"],
                        kind="gold",
                        quantity="1",
                        side="sell",
                        amount="705",
                        fee="5",
                        channel="测试银行",
                        external_id="invalid-sale",
                    ),
                ),
            )
            assert invalid.status == 409 and "持仓" in invalid.text(), invalid.text()
            # Simulate an actual recorded sale in the private test ledger.
            original = page.evaluate("""async () => {
              const get=async()=> (await fetch('/api/v2/budgets')).json();
              const orig=await get();
              const r=await fetch('/api/v2/transactions',{method:'POST',
                headers:{'Content-Type':'application/json'},body:JSON.stringify({
                version:orig.version,entry:{at:orig.period.at,kind:'gold',quantity:'1',side:'sell',
                  amount:'705',fee:'5',channel:'银行',external_id:'isolated-sale-1'}})});
              if(!r.ok)throw Error(await r.text());
              const sold=await get();
              if(sold.balance!==orig.balance)throw Error('自动回补');
              return Number(sold.balance);
            }""")
            page.goto(url + "/today")
            page.locator("#budget-open").click()
            page.get_by_role("button", name="全部或部分回补").first.click()
            budget = page.locator("#budget-edit")
            assert budget.locator("[name=amount]").input_value() == "700.00"
            budget.locator("[name=amount]").fill("200")
            budget.locator("button[type=submit]").click()
            budget.locator("#budget-confirm").click()
            page.locator("#budget-rest").get_by_text(
                "可回补 ¥500.00", exact=False
            ).first.wait_for()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert (
                page.evaluate(
                    "fetch('/api/v2/budgets').then(r=>r.json()).then(v=>Number(v.balance))"
                )
                == original + 200
            )
            assert not errors, errors
            print(
                "partial replenishment 200/700 verified, keyboard and mobile checks passed"
            )
            page.route(
                "**/api/v2/bars?days=365",
                lambda route: route.fulfill(json={"items": []}),
            )
            page.goto(url + "/today")
            page.locator("#trend-plot").get_by_text(
                "暂无官方日线", exact=False
            ).wait_for()
            assert page.locator("#trend-value").inner_text() == ""
            assert not errors, errors
            print(
                "empty series, range selection, keyboard and privacy persistence passed"
            )
            browser.close()
    finally:
        proc.terminate()
        proc.wait(timeout=15)
        assert not path.exists()
