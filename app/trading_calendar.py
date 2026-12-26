"""SGE published calendar. Outside the verified years, report unknown weekdays."""

from datetime import timedelta

# https://www.sge.com.cn/jjsnotice/{announcement_id}
CLOSURES = {
    2024: (
        "10005742",
        "0101 0210-0217 0404-0406 0501-0505 0608-0610 0915-0917 1001-1007",
    ),
    2025: ("10006448", "0101 0128-0204 0404-0406 0501-0505 0531-0602 1001-1008"),
    2027: (
        "10007722",
        "0101-0103 0205-0213 0403-0405 0501-0505 0609 0915 1001-1007",
    ),
    2026: (
        "10007108",
        "0101-0103 0215-0223 0404-0406 0501-0505 0619-0621 0925-0927 1001-1007",
    ),
}


def closure(day):
    if day.weekday() >= 5:
        return True
    if day.year not in CLOSURES:
        return None
    key = day.strftime("%m%d")
    return any(span[:4] <= key <= span[-4:] for span in CLOSURES[day.year][1].split())


def domestic_closed(local):
    # https://www.sge.com.cn/cpfw/Au9999
    # Session windows include the evening of the prior working day.
    day = local.date()
    minutes = local.hour * 60 + local.minute
    if minutes < 151 or minutes >= 1200:
        evening = day - timedelta(days=1) if minutes < 151 else day
        if closure(evening):
            return True
        next_day = evening + timedelta(days=1)
        while next_day.weekday() >= 5:
            next_day += timedelta(days=1)
        return bool(closure(next_day))
    return bool(closure(day)) or not (540 <= minutes <= 930)
