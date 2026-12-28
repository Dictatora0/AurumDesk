"""Typed feeds. Missing identities and unknown timestamps fail closed."""

import asyncio
from dataclasses import dataclass
from datetime import datetime
import math
import re
import time
from zoneinfo import ZoneInfo

import requests
import subprocess
import json

from config import OFFLINE, settings

SH = ZoneInfo("Asia/Shanghai")
NY = ZoneInfo("America/New_York")
DOM, SPOT, FX, CNY, FUT = "Au99.99", "XAU/USD", "USD/CNY", "XAU/CNY", "GC"
UNITS = {
    DOM: "元/克",
    SPOT: "美元/金衡盎司",
    FX: "人民币/美元",
    CNY: "元/克",
    FUT: "美元/金衡盎司",
}
TTL = {DOM: 300, SPOT: 180, FX: 600, CNY: 180, FUT: 300}
SKEW = 120


@dataclass(frozen=True)
class Tick:
    symbol: str
    price: float
    ts: int
    source: str
    contract: str = ""
    spot_id: int | None = None
    fx_id: int | None = None

    def __post_init__(self):
        if (
            self.symbol not in UNITS
            or not math.isfinite(self.price)
            or self.price <= 0
            or type(self.ts) is not int
            or self.ts <= 0
            or not isinstance(self.source, str)
            or not self.source.strip()
            or (self.symbol != FUT and self.contract != "")
        ):
            raise ValueError("价格、时间或单位无效")
        if self.symbol == FUT and not re.fullmatch(
            "GC[0-9]{2}(0[1-9]|1[0-2])", self.contract
        ):
            raise ValueError("缺少有效交割月份")


def contract_for(now):
    # Explicit nearest even delivery month strictly after the current month.
    date = datetime.fromtimestamp(now, NY)
    month = (date.month // 2 + 1) * 2
    return f"GC{(date.year + (month > 12)) % 100:02d}{month if month <= 12 else 2:02d}"


def closed(symbol, now):
    # Only label known weekly breaks. Holidays and feed delays need separate evidence.
    if symbol == DOM:
        from app.trading_calendar import domestic_closed

        return domestic_closed(datetime.fromtimestamp(now, SH))
    if symbol == FX:
        local = datetime.fromtimestamp(now, SH)
        return local.weekday() == 6 or (local.weekday() == 5 and local.hour >= 3)
    local = datetime.fromtimestamp(now, NY)
    return (
        local.weekday() == 5
        or (local.weekday() == 4 and local.hour >= 17)
        or (local.weekday() == 6 and local.hour < 18)
    )


def domestic(payload):
    d = payload["data"]
    if d["f57"] != "AU9999" or d["f58"] != "黄金9999" or d["f59"] != 2:
        raise ValueError("国内品种不符")
    return Tick(DOM, float(d["f43"]), int(d["f86"]), "东方财富 · 118.AU9999")


def spot(payload):
    if payload["symbol"] != "XAU" or payload["currency"] != "USD":
        raise ValueError("现货或计价币种不符")
    ts = datetime.fromisoformat(payload["updatedAt"])
    if ts.tzinfo is None:
        raise ValueError("缺少上游时区")
    return Tick(
        SPOT, float(payload["price"]), int(ts.timestamp()), "Gold API · XAU 指示价"
    )


def parse_sina(text, key):
    found = re.search(r"hq_str_" + re.escape(key) + r'="([^"]+)"', text)
    if not found:
        raise ValueError("缺少相应代码")
    f = found[1].split(",")
    if key == "SGE_AU9999":
        if f[0] != "AU9999" or f[2] != "Au99.99":
            raise ValueError("备用源合约不符")
        ts = datetime.fromisoformat(f[16]).replace(tzinfo=SH)
        return Tick(DOM, float(f[3]), int(ts.timestamp()), "新浪 · SGE_AU9999")
    if key == "fx_susdcny":
        if f[9] not in ("美元人民币", "在岸人民币", "美元兑人民币"):
            raise ValueError("汇率代码不符")
        ts = datetime.fromisoformat(f[17] + "T" + f[0]).replace(tzinfo=SH)
        return Tick(FX, float(f[1]), int(ts.timestamp()), "新浪 · USD/CNY 第一报价")
    contract = key.removeprefix("hf_")
    if f[13] != "纽约黄金" + contract[2:]:
        raise ValueError("纽约期金月份无法核实")
    ts = datetime.fromisoformat(f[12] + "T" + f[6]).replace(tzinfo=SH)
    return Tick(FUT, float(f[0]), int(ts.timestamp()), "新浪 · 纽约黄金", contract)


def fetch(kind, month):
    timeout = (3, settings.data_source_timeout)
    if kind == DOM:
        url = "https://push2.eastmoney.com/api/qt/stock/get?secid=118.AU9999&fields=f43,f57,f58,f59,f86&fltt=2"
        try:
            output = subprocess.check_output(
                ["/usr/bin/curl", "-q", "-fsS", "--max-time", str(timeout[1]), url],
                timeout=timeout[1] + 2,
            )
            candidate = domestic(json.loads(output))
            if closed(DOM, time.time()) or 0 <= time.time() - candidate.ts < TTL[DOM]:
                return candidate
            raise ValueError("国内主源报价过期")
        except (subprocess.SubprocessError, KeyError, ValueError, TypeError):
            # Fallback only to a dated quote identified as the very same SGE contract.
            r = requests.get(
                "https://hq.sinajs.cn/list=SGE_AU9999",
                headers={"Referer": "https://finance.sina.com.cn/"},
                timeout=timeout,
            )
            r.raise_for_status()
            return parse_sina(r.content.decode("gb18030"), "SGE_AU9999")
    if kind == SPOT:
        r = requests.get("https://api.gold-api.com/price/XAU", timeout=timeout)
        r.raise_for_status()
        return spot(r.json())
    key = "fx_susdcny" if kind == FX else "hf_" + month
    r = requests.get(
        "https://hq.sinajs.cn/list=" + key,
        headers={"Referer": "https://finance.sina.com.cn/"},
        timeout=timeout,
    )
    r.raise_for_status()
    return parse_sina(r.content.decode("gb18030"), key)


async def fetch_markets():
    if OFFLINE:
        return [], {}
    from app.local_store import connect, preference

    now = int(time.time())
    month = contract_for(now)
    # During known breaks retain the last timestamp and refresh at most hourly.
    with connect() as db:
        keys = [
            symbol
            for symbol in (DOM, SPOT, FX, FUT)
            if not closed(symbol, now)
            or not 0 <= now - int(preference(db, "polled:" + symbol, "0")) < 3600
        ]
    results = await asyncio.gather(
        *(asyncio.to_thread(fetch, k, month) for k in keys), return_exceptions=True
    )
    return (
        [v for v in results if isinstance(v, Tick)],
        {
            k: type(v).__name__
            for k, v in zip(keys, results)
            if isinstance(v, Exception)
        },
    )
