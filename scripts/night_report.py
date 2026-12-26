"""Read-only evidence for a completed real monitoring night, in Shanghai time."""

import argparse
from datetime import datetime, timedelta, date
import json
import sys
from pathlib import Path
from collections import Counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.collectors.markets import SH, UNITS, CNY, SPOT, TTL, closed
from app.local_store import connect, preference
from app.monitoring.events import TEST_NOTIFICATION_TITLES


def report(db, day):
    key = day.isoformat()
    start = preference(db, "start", "23:00")
    end = preference(db, "end", "07:00")
    if start == end:
        raise ValueError("静默时段已关闭")
    begin = int(
        datetime.fromisoformat(key + "T" + start).replace(tzinfo=SH).timestamp()
    )
    stop_day = day + timedelta(days=int(start > end))
    stop = int(
        datetime.fromisoformat(str(stop_day) + "T" + end).replace(tzinfo=SH).timestamp()
    )
    rows = db.execute(
        "SELECT at,status FROM cycles WHERE at BETWEEN ? AND ? ORDER BY at",
        (begin, stop + 180),
    )
    seen = {k: [begin] for k in UNITS}
    times = [begin]
    pids = set()
    power = Counter()
    permissions = Counter()
    network = Counter()
    bad_power = 0
    missing_pid = 0
    last_sample = None
    failures = Counter()
    first_idle = None
    attempted = Counter()
    missing_metadata = 0
    intervals = set()
    first_awake = None
    last_awake = None
    failed_at = {k: [] for k in UNITS}
    interval = None
    for at, raw in rows:
        data = json.loads(raw)
        native = (
            json.loads(data["native"])
            if data.get("native", "offline") != "offline"
            else {}
        )
        status = (
            native.get("power", "unknown")
            if 0 <= at - native.get("at", 0) < 16
            else "unknown"
        )
        if at >= stop:
            if (
                status in ("battery", "idle")
                and first_idle is None
                and native["at"] >= stop
            ):
                first_idle = native["at"]
            continue
        interval = data.get("interval", 30)
        intervals.add(interval)
        if status == "awake":
            first_awake = first_awake or native["at"]
            last_awake = native["at"]
        if "attempted" not in data:
            missing_metadata += 1
        attempted.update(data.get("attempted", []))
        times.append(at)
        if data.get("pid") is not None:
            pids.add(data["pid"])
        else:
            missing_pid += 1
        last_sample = at
        power[status] += 1
        permissions[
            native.get("permission", "unknown") if status != "unknown" else "unknown"
        ] += 1
        network[
            native.get("network", "unknown") if status != "unknown" else "unknown"
        ] += 1
        if status != "awake" and not (at - begin <= 10 and status == "idle"):
            bad_power += 1
        for symbol in data.get("updated", []):
            seen[symbol].append(at)
        for symbol in data.get("errors", {}):
            failures[symbol] += 1
            failed_at[symbol].append((at, data["errors"][symbol]))

    def stamp(ts):
        return datetime.fromtimestamp(ts, SH).isoformat() if ts else None

    def spans(values):
        return list(zip(values, values[1:] + [stop]))

    def gap(values):
        return max(y - x for x, y in spans(values))

    def longest(values):
        a, b = max(spans(values), key=lambda pair: pair[1] - pair[0])
        return dict(start=stamp(a), end=stamp(b))

    def describe(symbol, samples):
        count = None
        if len(intervals) == 1 and symbol != CNY:
            count = sum(
                not closed(symbol, tick) for tick in range(begin, stop, interval)
            )
        last = db.execute(
            """SELECT ts,received,source FROM quotes WHERE symbol=? AND quality='ok'
            AND received>=? AND received<? ORDER BY received DESC, id DESC LIMIT 1""",
            (symbol, begin, stop),
        ).fetchone()
        errors = failed_at[symbol]
        return dict(
            expected_open_polls=count,
            polled=attempted[symbol]
            if symbol != CNY and not missing_metadata
            else None,
            updates=len(samples) - 1,
            max_gap_seconds=gap(samples),
            longest_gap=longest(samples),
            last_quote=stamp(last["ts"]) if last else None,
            received=stamp(last["received"]) if last else None,
            source=last["source"] if last else None,
            errors=dict(Counter(reason for _, reason in errors)),
            first_error=stamp(errors[0][0]) if errors else None,
            last_error=stamp(errors[-1][0]) if errors else None,
        )

    notices = [
        dict(r)
        for r in db.execute(
            """SELECT title,status,count(*) AS count
        FROM outbox WHERE created BETWEEN ? AND ? GROUP BY title,status""",
            (begin, stop + 180),
        )
    ]
    result = dict(
        night=key,
        start=start,
        end=end,
        expected=len(range(begin, stop, interval)) if len(intervals) == 1 else None,
        missing_poll_records=missing_metadata,
        observed=len(times) - 1,
        processes=len(pids),
        max_gap_seconds=gap(times),
        gaps=[
            dict(start=stamp(a), end=stamp(b), seconds=b - a)
            for a, b in spans(times)
            if b - a > (interval or 30) * 2 + 10
        ],
        quotes={s: describe(s, t) for s, t in seen.items()},
        source_errors=dict(failures),
        power_samples=dict(power),
        permissions=dict(permissions),
        network_samples=dict(network),
        last_cycle=stamp(last_sample),
        transitions=[
            dict(at=stamp(event["at"]), kind=event["kind"])
            for event in json.loads(preference(db, "mac_events", "[]"))
            if begin <= event["at"] <= stop + 180
        ],
        first_awake=stamp(first_awake),
        last_awake=stamp(last_awake),
        first_idle_after=stamp(first_idle),
        released=bool(last_awake and first_idle and first_idle >= stop),
        notifications=notices,
        events=[
            dict(
                trigger=stamp(r["at"]),
                rule=r["rule"],
                reason=r["reason"],
                level=r["level"],
                notification=r["notification"],
            )
            for r in db.execute(
                "SELECT at,rule,reason,level,notification FROM alert_events WHERE night=? ORDER BY at",
                (key,),
            )
        ],
        deliveries=[
            dict(
                id=r["id"],
                title=r["title"],
                created=stamp(r["created"]),
                receipt=stamp(r["at"]),
                result=r["result"],
                status=r["status"],
            )
            for r in db.execute(
                """SELECT o.id,o.title,o.created,o.status,a.at,a.status AS result
                FROM outbox o LEFT JOIN attempts a ON o.id=a.notification
                WHERE o.created BETWEEN ? AND ? ORDER BY o.id,a.at""",
                (begin, stop + 180),
            )
        ],
        summary_count=db.execute(
            "SELECT count(notification) FROM digest_runs WHERE night=?", (key,)
        ).fetchone()[0],
    )

    for field in ("deliveries", "notifications"):
        result["test_" + field] = [
            d for d in result[field] if d["title"] in TEST_NOTIFICATION_TITLES
        ]
        result[field] = [
            d for d in result[field] if d["title"] not in TEST_NOTIFICATION_TITLES
        ]
    blockers = []
    if datetime.now(SH).timestamp() < stop + 180:
        blockers.append("尚未到静默结束后三分钟")
    if all(closed(SPOT, t) for t in range(begin, stop, 60)):
        blockers.append("外盘在整个窗口休市")
    if not result["observed"]:
        blockers.append("无连续采集证据")
    if result["processes"] != 1 or missing_pid:
        blockers.append("无法确认单个后台进程")
    if result["expected"] is None or missing_metadata:
        blockers.append("采集间隔变化或请求记录缺失")
    if result["gaps"]:
        blockers.append("采集存在未解释的中断")
    if not first_awake or bad_power:
        blockers.append("缺少夜间防睡眠记录")
    if not result["released"]:
        blockers.append("未观察到时段结束后释放")
    if permissions["authorized"] != result["observed"]:
        blockers.append("通知权限异常或缺少记录")
    if network["online"] != result["observed"]:
        blockers.append("网络不可用或状态未知")
    spot = result["quotes"][SPOT]
    if not spot["last_quote"] or not spot["updates"] or not spot["polled"]:
        blockers.append("没有有效的外盘现货样本")
    elif spot["max_gap_seconds"] > TTL[SPOT] or spot["errors"]:
        blockers.append("外盘现货停更或采集失败，需核对原因")
    if any(d["status"] != "submitted" for d in result["deliveries"]):
        blockers.append("存在未成功提交的通知")
    if any(e["level"] == 1 and e["notification"] is not None for e in result["events"]):
        blockers.append("普通事件在静默期内投递")
    if any(e["level"] == 2 and not e["notification"] for e in result["events"]):
        blockers.append("重大事件没有关联通知")
    if result["summary_count"] != int(bool(result["events"])):
        blockers.append("晨间摘要与事件数量不符")
    result["blockers"] = blockers
    result["ready_for_review"] = not blockers
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("day", type=date.fromisoformat, help="静默开始日 YYYY-MM-DD")
    args = parser.parse_args()
    with connect() as db:
        print(json.dumps(report(db, args.day), ensure_ascii=False, indent=2))
