"""Closed catalog of exchange instruments and manager-disclosed unit NAVs."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal as D
import json
import re
import subprocess

from bs4 import BeautifulSoup
from app.collectors.markets import SH
from app.ledger.core import check, number


@dataclass(frozen=True)
class Instrument:
    code: str
    name: str
    symbol: str
    share: str = ""

    @property
    def kind(self):
        return "fund" if self.share else "etf"

    @property
    def key(self):
        return f"{self.kind}:{self.code}:{self.share}"

    @property
    def precision(self):
        return 4 if self.share else 3

    @property
    def source(self):
        return "华安基金" if self.share else "上海证券交易所"

    @property
    def label(self):
        return f"{self.name} {self.code}"


CATALOG = {
    i.key: i
    for i in (
        Instrument("518880", "华安黄金ETF", "黄金ETF"),
        Instrument("518800", "国泰黄金ETF", "黄金基金"),
        Instrument("518850", "华夏黄金ETF", "黄金9999"),
        *(
            Instrument(code, "华安黄金ETF联接" + s, "", s)
            for code, s in (("000216", "A"), ("000217", "C"), ("022653", "I"))
        ),
    )
}


def instrument(key):
    item = CATALOG.get(key)
    check(item, "未核验该基金代码及份额类别")
    return item


def price_for(key, value):
    precision = instrument(key).precision
    return f"{number(value, '每份价格', precision):.{precision}f}"


@dataclass(frozen=True)
class Sample:
    asset: str
    price: str
    day: str
    ts: int | None = None


def parse(key, raw):
    item = instrument(key)
    try:
        if item.share:
            page = BeautifulSoup(raw.decode("utf-8"), "html.parser")
            heading = page.select_one("h1")
            code = heading.select_one("strong")
            if code.get_text(strip=True) != item.code or not heading.get_text(
                strip=True
            ).startswith(item.name + item.code):
                raise ValueError("基金代码或份额类别不符")

            def field(cls, label):
                cells = page.select(".fund_infos_bx_t ." + cls + " span")
                if len(cells) != 2 or cells[0].get_text(strip=True) != label:
                    raise ValueError("基金净值字段不符")
                return cells[1].get_text(strip=True)

            day = date.fromisoformat(field("li1", "日期"))
            price = field("li2", "单位净值")
            if not re.fullmatch(r"[0-9]+\.[0-9]{4}", price):
                raise ValueError("净值精度不符")
            return Sample(key, price_for(key, price), day.isoformat())

        data = json.loads(raw, parse_float=D)
        code, name, clock, price, volume, prev = data["snap"]
        if code != item.code or data["code"] != code or name != item.symbol:
            raise ValueError("上交所代码或简称不符")
        if not isinstance(volume, int) or volume <= 0 or not isinstance(clock, int):
            raise ValueError("场内成交量或时间无效")
        stamp = datetime.strptime(f"{data['date']}{clock:06d}", "%Y%m%d%H%M%S").replace(
            tzinfo=SH
        )
        amount = D(str(price))
        if (
            not amount.is_finite()
            or amount != amount.quantize(D("0.001"))
            or abs(amount / D(str(prev)) - 1) > D(".2")
        ):
            raise ValueError("场内报价异常")
        return Sample(
            key,
            price_for(key, f"{amount:.3f}"),
            str(stamp.date()),
            int(stamp.timestamp()),
        )
    except (TypeError, AttributeError, ArithmeticError, KeyError, UnicodeError) as err:
        raise ValueError("公开行情格式异常") from err


def fetch(key):
    item = instrument(key)
    if item.share:
        url = f"https://www.huaan.com.cn/funds/{item.code}/index.shtml"
        origin = "https://www.huaan.com.cn/"
    else:
        url = f"https://yunhq.sse.com.cn:32042/v1/sh1/snap/{item.code}?select=code,name,time,last,volume,prev_close"
        origin = "https://www.sse.com.cn/"
    raw = subprocess.check_output(
        [
            "/usr/bin/curl",
            "-q",
            "-fsS",
            "--max-time",
            "10",
            "--max-filesize",
            "500000",
            "-e",
            origin,
            url,
        ],
        stderr=subprocess.DEVNULL,
        timeout=12,
    )
    return parse(key, raw)
