"""Describe one observation at a specified instant, without changing its audit row."""

from datetime import date, datetime, timedelta

from app.collectors.funds import CATALOG
from app.collectors.markets import (
    CNY,
    DOM,
    FX,
    FUT,
    SH,
    SKEW,
    SPOT,
    TTL,
    UNITS,
    closed,
    contract_for,
)
from app.local_store import preference
from app.monitoring.recovery import disconnected

CHANNEL_TTL = 300
ETF_TTL = 120
NAV_TRIGGER_DAYS = 3
NAV_VALUATION_DAYS = 7


def etf_session(ts):
    local = datetime.fromtimestamp(ts, SH)
    sec = local.hour * 3600 + local.minute * 60 + local.second
    return local.weekday() < 5 and (
        570 * 60 <= sec <= 690 * 60 or 780 * 60 <= sec <= 900 * 60
    )


def assess(symbol, row, now, *, after=0, offline=False, error=False, enabled=True):
    """A stored 'ok' is necessary but insufficient for an alert or a decision.

    A NAV has a valuation day, never an inferred upstream publication time.
    Expiry is inclusive. A holiday, recovery fence or feed failure can intervene.
    """
    q = dict(row) if row else {}
    fund = CATALOG.get(symbol)
    nav = bool(fund and fund.share)
    ts = q.get("ts")
    known = max(q.get(k) or 0 for k in ("received", "known_at", "nav_received")) or None
    day = date.fromisoformat(q["day"]) if nav and q.get("day") else None
    expires = None
    if day:
        midnight = datetime.combine(day, datetime.min.time(), SH)
        expires = int((midnight + timedelta(days=NAV_TRIGGER_DAYS + 1)).timestamp()) - 1
    elif ts and not nav:
        expires = ts + (ETF_TTL if fund else TTL[symbol])
    q.update(
        symbol=symbol,
        unit="元/份" if fund else UNITS[symbol],
        source_at=None if nav else ts,
        source_day=q.get("day"),
        known_at=known,
        revision=q.get("revision"),
        expires_at=expires,
    )

    def status(state, code, reason):
        return dict(
            q, state=state, eligible=state == "live", reason_code=code, reason=reason
        )

    if not enabled:
        return status("stale", "paused", "已暂停采集")
    if not fund and closed(symbol, now):
        return status("closed", "closed", "当前休市，等待开市后新报价")
    if offline:
        return status("error", "offline", "网络已断开")
    if error:
        return status("error", "feed_error", "最近一次采集失败")
    if not row:
        return status("missing", "missing", "等待首次有效报价")
    if not ts or not known or not q.get("received") or ts > known or known > now:
        return status("stale", "not_known", "该时点尚未获知有效报价")
    if symbol == FUT and (
        q.get("contract") != contract_for(now) or q.get("contract") != contract_for(ts)
    ):
        return status(
            "stale", "wrong_contract", "不属于当前监控合约 " + contract_for(now)
        )
    if q["quality"] == "close":
        return status("stale", "close", "收盘快照仅供估值")
    if q["quality"] != "ok":
        return status("stale", q["quality"], "报价过期、休市或未通过校验")
    if nav:
        if (
            not day
            or day > datetime.fromtimestamp(now, SH).date()
            or not row["known_at"]
        ):
            return status("stale", "invalid_nav", "净值所属日或获知时间无效")
        if q.get("nav_reason") == "revision" or q["revision"] != 1:
            return status("stale", "revision", "同日净值修订，仅更新估值")
        if q.get("nav_reason") != "new":
            return status("stale", "history", "历史补录，仅供核对")
    if ts < after:
        return status("stale", "before_recovery", "等待恢复后新报价")
    if now > expires:
        message = (
            f"净值所属日已超过 {NAV_TRIGGER_DAYS} 天"
            if nav
            else f"报价已超过 {expires - ts} 秒"
        )
        return status("stale", "expired", message)
    if fund and not nav and not (etf_session(ts) and etf_session(now)):
        return status("stale", "closed", "当前或报价时不在场内交易时段")
    if not fund and closed(symbol, ts):
        return status("stale", "closed_source", "来源时间不在交易时段")
    return status("live", "ok", None)


def conversion(items):
    """Require the exact two observed legs, including their independent deadlines."""
    spot, fx, q = items[SPOT], items[FX], items[CNY]

    def unavailable(code, reason):
        return dict(
            q, state="unavailable", eligible=False, reason_code=code, reason=reason
        )

    for label, leg in (("现货", spot), ("汇率", fx)):
        if not leg["eligible"]:
            return unavailable("invalid_input", label + " · " + leg["reason"])
    if abs(spot["ts"] - fx["ts"]) > SKEW:
        return unavailable("skew", f"现货和汇率相差超过 {SKEW} 秒")
    if not q["eligible"]:
        return unavailable(q["reason_code"], q["reason"])
    if (
        q.get("spot_id") != spot["id"]
        or q.get("fx_id") != fx["id"]
        or q["ts"] != max(spot["ts"], fx["ts"])
        or q["known_at"] < max(spot["known_at"], fx["known_at"])
    ):
        return unavailable("input_mismatch", "折算引用与当前现货、汇率不一致")
    return dict(q, expires_at=min(r["expires_at"] for r in (q, spot, fx)))


def public_reference(row, fetched, now):
    """Public bank pages are informational even when both prices are recent."""
    at = row.get("at")
    expires = at + CHANNEL_TTL if at is not None else None
    if row.get("error"):
        code, reason = "feed_error", "公开报价暂时无法核验"
    elif at is None:
        code, reason = "day_only", "只有报价日期，缺少精确时间"
    elif not at <= fetched <= now <= expires:
        code, reason = "expired", "报价过期或时间无效"
    elif not row.get("fresh"):
        code, reason = "indicative", "仅有参考价，缺少双向报价"
    else:
        code, reason = "reference", "公开报价仅供参考"
    return dict(
        row,
        source=row["name"],
        unit=UNITS[DOM],
        source_day=row.get("day"),
        source_at=at,
        known_at=None if row.get("error") else fetched,
        revision=None,
        expires_at=expires,
        fresh=code == "reference",
        state="reference",
        eligible=False,
        reason_code=code,
        reason=reason,
    )


def current_quote(db, symbol, markets, now):
    """Read one current decision reference using a shared market snapshot."""
    if symbol in markets:
        return markets[symbol]
    if symbol not in CATALOG:
        return None
    from app.funds import latest

    q = latest(db, symbol)
    if not q:
        return None
    return assess(
        symbol,
        q,
        now,
        after=int(preference(db, "live_after", "0")),
        enabled=q["enabled"],
        error=q["error"],
        offline=disconnected(db, now),
    )


def plan_reference(db, symbol, start, cutoff):
    """Find the latest in-window observation, without today's feed state.

    A newly known revision supersedes its original value but is never itself
    a new-day crossing. A correction first observed after cutoff is invisible.
    """
    if symbol not in CATALOG and symbol != DOM:
        return None
    if symbol == DOM or not CATALOG[symbol].share:
        q = db.execute(
            """SELECT * FROM quotes WHERE symbol=? AND contract='' AND quality='ok'
            AND ts>? AND ts<=? AND received>? AND received<=? AND ts<=received
            ORDER BY ts DESC,id DESC LIMIT 1""",
            (symbol, start, cutoff, start, cutoff),
        ).fetchone()
        return assess(symbol, q, cutoff)
    q = db.execute(
        """SELECT q.*,n.day,n.revision,n.known_at,n.reason AS nav_reason,n.received AS nav_received
           FROM fund_nav_versions n JOIN quotes q ON n.quote_id=q.id
           WHERE n.asset=? AND q.symbol=n.asset AND q.quality='ok'
             AND n.received>? AND n.received<=? AND n.known_at<=?
             AND q.ts>? AND q.ts<=q.received AND q.received<=?
           ORDER BY n.day DESC,n.revision DESC LIMIT 1""",
        (symbol, start, cutoff, cutoff, start, cutoff),
    ).fetchone()
    return assess(symbol, q, cutoff)
