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
            print("background suspension and unchanged chart requests checked")
            assert "夜间持续监控" in page.locator("#readiness").inner_text()
            page.locator("#source-log summary").click()
            assert "XAU/USD" in page.locator("#feed-log").inner_text()
            page.locator("#source-log summary").click()
            page.locator("#transitions summary").click()
            assert "系统唤醒" in page.locator("#machine-events").inner_text()
            page.locator("#runtime").screenshot(path=str(work / "runtime.png"))
            page.get_by_role("button", name="添加规则").click()
            page.locator("input[name=threshold]").fill("700")
            page.get_by_text("保存规则").click()
            page.get_by_text("700 元/克").first.wait_for()
            page.locator("#rules-body tr:last-child").get_by_text("已启用").click()
            page.locator("#rules-body tr:last-child").get_by_text("已暂停").wait_for()
            page.locator("#test").click()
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
                "¥9,315.00", exact=True
            ).first.wait_for()
            assert "140.00" in page.locator("#realized").inner_text()
            page.screenshot(path=str(work / "ledger.png"), full_page=True)
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.screenshot(path=str(work / "ledger-mobile.png"), full_page=True)
            page.locator("#rows").get_by_text("更正", exact=True).first.click()
            page.locator("#trade [name=fee]").fill("6")
            page.locator("#trade button[type=submit]").click()
            page.locator("#trade-modal").wait_for(state="hidden")
            page.locator("#realized").filter(has_text="139.00").wait_for()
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
            page.locator("#realized").filter(has_text="139.00").wait_for()
            print("ledger ui and CSV/XLSX checks passed")
            page.goto(url + "/")
            page.wait_for_load_state("networkidle")
            assert page.evaluate("typeof Chart !== 'undefined'"), errors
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
            page.goto(url + "/")
            page.locator("#range-switch [data-range='1Y']").click()
            page.wait_for_load_state("networkidle")
            assert page.evaluate(
                "Chart.getChart('priceChart')?.data.datasets.some(d=>d.label.startsWith('持仓均价'))"
            ), errors
            kinds = page.evaluate(
                "Chart.getChart('priceChart').data.datasets.map(d=>d.label)"
            )
            assert all(
                any(x.startswith(kind) for x in kinds)
                for kind in ("实际买入", "实际卖出", "批次目标", "策略信号")
            )
            assert (
                page.evaluate(
                    "Chart.getChart('priceChart').data.datasets.find(d=>d.label==='实际买入').data.length"
                )
                == 1
            )
            index, last = page.evaluate("""() => {
              const chart=Chart.getChart("priceChart");
              const series=chart.data.datasets.findIndex(d=>d.label==="实际买入");
              return [chart.getDatasetMeta(series)._parsed[0].x, chart.data.labels.length-1];
            }""")
            assert index == last, (index, last)
            page.locator(".chart-section").screenshot(path=str(work / "plan-chart.png"))
            page.locator("#review-plan").click()
            page.locator("#plan-name").fill("另一份计划")
            page.locator("#plan-editor [type=submit]").click()
            page.get_by_role("heading", name="另一份计划").wait_for()
            new_ticket = json.load(opener.open(req))["ticket"]
            page.goto(url + "/?open=menu&view=ledger&plan=1#" + new_ticket)
            page.wait_for_url("**/ledger#plan-1")
            page.get_by_role("heading", name="六月积存").wait_for()
            assert page.locator("#plan-selector").input_value() == "1"
            print("plan, ledger, markers, notification route and mobile checks passed")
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
            browser.close()
    finally:
        proc.terminate()
        proc.wait(timeout=15)
        assert not path.exists()
