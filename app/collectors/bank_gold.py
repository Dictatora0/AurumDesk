"""Anonymous public price board. No account, cookies or ledger data in requests."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from threading import Lock
import time
from defusedxml import ElementTree
import subprocess

from app.collectors.markets import SH
from app.ledger.core import check, number, plain
from config import OFFLINE

SOURCES = {
    "ccb": ("建设银行", "https://finance.ccb.com/cn/home/news/gjshjjc01.xml"),
    "icbc": ("工商银行", "https://mybank.icbc.com.cn/servlet/AsynGetDataServlet"),
    "cmbc": (
        "民生银行 · 京东",
        "https://api.jdjygold.com/gw2/generic/produTools/h5/m/getGoldPrice?goldCode=CMBC-JCJ",
    ),
}


def reference(ask, bid, day, at, now):
    buy, sell = number(ask, "客户买价", 4), number(bid, "客户卖价", 4)
    check(buy >= sell, "报价倒挂")
    check(
        day <= datetime.fromtimestamp(now, SH).date().isoformat()
        and (at is None or at <= now),
        "报价时间在未来",
    )
    return dict(
        ask=plain(buy),
        bid=plain(sell),
        day=day,
        at=at,
        fresh=at is not None and now - at <= 300,
    )


def parse_ccb(payload, now):
    root = ElementTree.fromstring(payload)
    (row,) = [
        q
        for q in root.findall("ReferencePriceSettlement")
        if q.findtext("PM_Txn_Vrty_Cd") == "23" and q.findtext("CcyCd") == "156"
    ]
    stamp = datetime.strptime(row.findtext("Tms"), "%Y-%m-%d %H:%M:%S.%f").replace(
        tzinfo=SH
    )
    return reference(
        row.findtext("Cst_Buy_Prc"),
        row.findtext("Cst_Sell_Prc"),
        stamp.date().isoformat(),
        int(stamp.timestamp()),
        now,
    )


def parse_icbc(payload, now):
    check(not payload["TranErrorCode"], "工行报价不可用")
    (row,) = [
        q
        for q in payload["rf"]
        if q["proCode"] == "080020000521" and q["ProductName"] == "积存金"
    ]
    # sysdate is the server clock. ActiveDate only establishes the day.
    day = datetime.strptime(row["ActiveDate"], "%Y-%m-%d").date().isoformat()
    return reference(row["ActivePrice"], row["SellPrice"], day, None, now)


def parse_cmbc(payload, now):
    result = payload["resultData"]
    q = result["data"]
    check(
        payload["success"] is True
        and result["success"] is True
        and q["uniqueCode"] == "CMBC-JCJ"
        and q["name"] == "民生银行积存金",
        "产品不匹配",
    )
    d = q["tradeDateTime"]
    stamp = datetime(
        *(
            d[k]
            for k in ("year", "monthValue", "dayOfMonth", "hour", "minute", "second")
        ),
        tzinfo=SH,
    )
    at = int(stamp.timestamp())
    check(at <= now, "报价时间在未来")
    return dict(
        last=plain(number(q["lastPrice"], "参考价", 4)),
        at=at,
        day=stamp.date().isoformat(),
        fresh=False,
    )


def fetch(code):
    url = SOURCES[code][1]
    # Fixed endpoints only. Reject redirects and oversize/unexpected responses.
    args = [
        "/usr/bin/curl",
        "-q",
        "-fsS",
        "--proto",
        "=https",
        "--connect-timeout",
        "3",
        "--max-time",
        "8",
        "--max-filesize",
        "65536",
    ]
    if code == "icbc":
        args.extend(["--data", "tranCode=A00622"])
    content = subprocess.check_output(
        [*args, url], timeout=10, stderr=subprocess.DEVNULL
    )
    check(len(content) <= 65536, "响应过长")
    now = int(time.time())
    if code == "ccb":
        return parse_ccb(content, now)
    payload = json.loads(content, parse_float=str)
    return (parse_icbc if code == "icbc" else parse_cmbc)(payload, now)


def read_source(code):
    item = dict(code=code, name=SOURCES[code][0])
    try:
        item.update(fetch(code))
    except (
        subprocess.SubprocessError,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        ElementTree.ParseError,
        RecursionError,
    ):
        item["error"] = "暂时无法核验"
    return item


_lock = Lock()
_cache = None


def board():
    global _cache
    if OFFLINE:
        return dict(offline=True, items=[])
    with _lock:
        if not _cache or not 0 <= time.monotonic() - _cache[0] < 30:
            with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
                rows = list(pool.map(read_source, SOURCES))
            _cache = (time.monotonic(), int(time.time()), rows)
        _, fetched, rows = _cache
        now = int(time.time())
        return dict(
            offline=False,
            fetched=fetched,
            items=[
                dict(q, fresh=bool(q.get("fresh") and 0 <= now - q["at"] <= 300))
                for q in rows
            ],
        )
