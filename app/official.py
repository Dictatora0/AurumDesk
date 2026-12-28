"""Official SGE Au99.99 daily bars. This path never emits a market event."""

import calendar
from datetime import date, datetime, timedelta
import math
import re
import time
from zoneinfo import ZoneInfo

import subprocess
from bs4 import BeautifulSoup

from app.local_store import connect
from config import OFFLINE

BASE = "https://www.sge.com.cn/sjzx/"
SH = ZoneInfo("Asia/Shanghai")


def number(text):
    value = float(text.replace(",", ""))
    if not math.isfinite(value):
        raise ValueError("non-finite")
    return value


def parse(html, legacy_day=None):
    soup = BeautifulSoup(html, "lxml")
    if legacy_day:
        title = soup.find("h1")
        match = re.search(
            r"(\d{4})年(\d{1,2})月(\d{1,2})日", title.get_text() if title else ""
        )
        if not match or str(date(*map(int, match.groups()))) != legacy_day:
            raise ValueError("旧版公告日期与索引不符")
    result = {}
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        header = [
            c.get_text(strip=True).split("（")[0]
            for c in rows[0].find_all(["th", "td"])
        ]
        if not {"合约", "开盘价", "最高价", "最低价", "收盘价", "成交量"}.issubset(
            header
        ):
            continue
        for row in rows[1:]:
            cells = dict(
                zip(header, [t.get_text(strip=True) for t in row.find_all("td")])
            )
            if cells.get("合约") != "Au99.99":
                continue
            day = date.fromisoformat(legacy_day or cells["日期"]).isoformat()
            values = tuple(
                number(cells[k])
                for k in ("开盘价", "最高价", "最低价", "收盘价", "成交量")
            )
            o, h, low, c, v = values
            if not (0 < low <= min(o, c) <= max(o, c) <= h and v >= 0):
                raise ValueError("无效日线 " + day)
            if day in result and values != result[day]:
                raise ValueError("同日存在冲突日线")
            result[day] = values
    return result


def save_bars(db, bars, url, now):
    changed = 0
    for day, values in sorted(bars.items()):
        prior = db.execute("SELECT * FROM daily_bars WHERE day=?", (day,)).fetchone()
        if prior and tuple(prior)[1:6] == tuple(values):
            continue
        if prior:
            db.execute(
                "INSERT INTO bar_revisions SELECT * FROM daily_bars WHERE day=?", (day,)
            )
        db.execute(
            "INSERT OR REPLACE INTO daily_bars VALUES(?,?,?,?,?,?,?,?,?)",
            (day, *values, url, now, prior["revision"] + 1 if prior else 1),
        )
        changed += 1
    return changed


def get(url):
    if OFFLINE:
        raise RuntimeError("离线模式")
    for attempt in range(3):
        time.sleep(1 + attempt * 2)
        try:
            if not url.startswith(BASE):
                raise ValueError("只允许读取上金所行情")
            text = subprocess.check_output(
                ["/usr/bin/curl", "-q", "-fsS", "--max-time", "20", url], timeout=24
            ).decode("utf-8")
            if "</html>" not in text.lower():
                raise ValueError("不完整的交易所页面")
            return text
        except (subprocess.SubprocessError, ValueError):
            if attempt == 2:
                raise


def recent(start, end):
    bars = {}
    for page in range(1, 5):
        url = f"{BASE}quotation_daily_new?start_date={start}&end_date={end}&inst_ids=Au99.99&p={page}"
        html = get(url)
        values = parse(html)
        if set(values) & set(bars) or any(
            not start.isoformat() <= day <= end.isoformat() for day in values
        ):
            raise ValueError("交易所分页越界或重复")
        bars.update(values)
        if not re.search(r"gotoPage\([^)]*,'\d+'\)>下一页", html):
            return bars, url.rsplit("&p=", 1)[0]
    raise ValueError("分页超过单月范围")


def sync_unit(key, loader, refresh=False):
    with connect() as db:
        if (
            not refresh
            and db.execute(
                "SELECT 1 FROM sync_runs WHERE key=? AND status='ok'", (key,)
            ).fetchone()
        ):
            return 0
    try:
        rows, url = loader()
        if not rows:
            raise ValueError("无合格 Au99.99 记录，等待复核")
        with connect(write=True) as db:
            now = int(time.time())
            count = save_bars(db, rows, url, now)
            db.execute(
                "INSERT OR REPLACE INTO sync_runs VALUES(?,?,?,?,?)",
                (key, "ok", len(rows), url, now),
            )
        return count
    except Exception as error:
        with connect(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO sync_runs VALUES(?,?,?,?,?)",
                (key, "error", 0, str(error)[:200], int(time.time())),
            )
        raise


def sync(start, end, refresh=False):
    """Old archive is newest first. Each committed unit is restartable."""
    today = datetime.now(SH).date()
    if start > end or end > today:
        raise ValueError("日期范围有误")
    count = 0
    cursor = max(start, date(2024, 1, 1))
    while cursor <= end:
        stop = min(
            end, cursor.replace(day=calendar.monthrange(cursor.year, cursor.month)[1])
        )
        count += sync_unit(
            f"{cursor}/{stop}", lambda: recent(cursor, stop), refresh or stop == today
        )
        cursor = stop + timedelta(days=1)
    if start.year < 2024:
        for page in range(1, 501):
            index = BeautifulSoup(get(f"{BASE}mrhqsj?p={page}"), "lxml")
            dates = []
            for link in index.select("a[href^='/sjzx/mrhqsj/']"):
                match = re.search(r"(\d{4})年(\d+)月(\d+)日", link.get_text())
                if not match:
                    continue
                day = date(*map(int, match.groups()))
                dates.append(day)
                if start <= day <= end:
                    url = "https://www.sge.com.cn" + link["href"]
                    count += sync_unit(
                        str(day), lambda: (parse(get(url), str(day)), url), refresh
                    )
            if not dates:
                raise ValueError("旧版索引无可识别日期")
            if min(dates) <= start:
                break
    return count


def known_bars(db, at, *, start="0001-01-01", limit=-1):
    """Newest first. Select the last revision already received at this instant."""
    end = str(datetime.fromtimestamp(at, SH).date())
    return db.execute(
        """SELECT day,open,high,low,close,volume,source,available,revision FROM (
            SELECT *,row_number() OVER(PARTITION BY day ORDER BY revision DESC) AS rn
            FROM (SELECT * FROM daily_bars UNION ALL SELECT * FROM bar_revisions)
            WHERE available<=? AND day BETWEEN ? AND ?
        ) WHERE rn=1 ORDER BY day DESC LIMIT ?""",
        (at, start, end, limit),
    )


def series(days):
    now = int(time.time())
    start = (datetime.fromtimestamp(now, SH).date() - timedelta(days=days)).isoformat()
    with connect() as db:
        return [
            dict(
                r,
                unit="元/克",
                source_day=r["day"],
                source_at=None,
                known_at=r["available"],
                expires_at=None,
                eligible=False,
                state="reference",
                reason_code="daily_bar",
                reason="官方日线仅供分析和估值",
            )
            for r in reversed(known_bars(db, now, start=start).fetchall())
        ]


def coverage(db):
    by_year = []
    for (year,) in db.execute(
        "SELECT DISTINCT substr(day,1,4) FROM daily_bars ORDER BY 1"
    ):
        days = [
            r[0]
            for r in db.execute(
                "SELECT day FROM daily_bars WHERE day LIKE ? ORDER BY day",
                (year + "-%",),
            )
        ]
        from app.trading_calendar import closure

        missing, holidays, unchecked = [], [], []
        cursor = date.fromisoformat(days[0])
        while str(cursor) <= days[-1]:
            if cursor.weekday() < 5 and str(cursor) not in days:
                state = closure(cursor)
                (unchecked if state is None else holidays if state else missing).append(
                    str(cursor)
                )
            cursor += timedelta(days=1)
        by_year.append(
            dict(
                year=year,
                first=days[0],
                last=days[-1],
                count=len(days),
                missing=missing,
                holidays=holidays,
                unchecked_weekdays=unchecked,
            )
        )
    return by_year
