from __future__ import annotations

from typing import Any


def _safe_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number


def _pct_change(base: float | None, value: float | None) -> float | None:
    if base is None or value is None or base == 0:
        return None
    return ((value - base) / base) * 100


def _round_optional(value: float | None, digits: int = 3) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def _moving_average(values: list[float | None], window: int) -> list[float | None]:
    result: list[float | None] = []
    for index in range(len(values)):
        segment = values[index + 1 - window : index + 1]
        if index + 1 < window or any(value is None for value in segment):
            result.append(None)
            continue
        result.append(round(sum(value for value in segment if value is not None) / window, 3))
    return result


def _bollinger(values: list[float | None], window: int = 20, factor: float = 2) -> dict[str, list[float | None]]:
    upper: list[float | None] = []
    lower: list[float | None] = []
    middle = _moving_average(values, window)
    for index in range(len(values)):
        segment = values[index + 1 - window : index + 1]
        if index + 1 < window or any(value is None for value in segment):
            upper.append(None)
            lower.append(None)
            continue
        clean_segment = [value for value in segment if value is not None]
        mean = sum(clean_segment) / window
        variance = sum((value - mean) ** 2 for value in clean_segment) / window
        std_dev = variance**0.5
        upper.append(round(mean + std_dev * factor, 3))
        lower.append(round(mean - std_dev * factor, 3))
    return {"middle": middle, "upper": upper, "lower": lower}


def _enrich_points(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    prices = [_safe_float(item.get("price_cny_per_gram")) for item in points]
    finite_prices = [value for value in prices if value is not None]
    high_so_far: float | None = None
    low_so_far: float | None = None
    enriched: list[dict[str, Any]] = []
    first_price = finite_prices[0] if finite_prices else None

    for index, item in enumerate(points):
        price = prices[index]
        if price is not None:
            high_so_far = price if high_so_far is None else max(high_so_far, price)
            low_so_far = price if low_so_far is None else min(low_so_far, price)
        previous_price = prices[index - 1] if index > 0 else None
        range_span = (high_so_far - low_so_far) if high_so_far is not None and low_so_far is not None else None
        range_position = ((price - low_so_far) / range_span * 100) if price is not None and low_so_far is not None and range_span and range_span > 0 else None
        drawdown = _pct_change(high_so_far, price) if high_so_far is not None else None
        next_item = dict(item)
        next_item["change_pct"] = _round_optional(_pct_change(previous_price, price))
        next_item["total_return_pct"] = _round_optional(_pct_change(first_price, price))
        next_item["drawdown_pct"] = _round_optional(drawdown)
        next_item["range_position_pct"] = _round_optional(range_position)
        enriched.append(next_item)
    return enriched


def _range_position_label(position_pct: float | None) -> str:
    if position_pct is None:
        return "unknown"
    if position_pct >= 80:
        return "high"
    if position_pct <= 20:
        return "low"
    return "middle"


def _summarize(points: list[dict[str, Any]], overlays: dict[str, list[float | None]]) -> dict[str, Any]:
    if not points:
        return {
            "state": "暂无折线数据",
            "detail": "当前时间范围没有可用于折线图分析的价格序列。",
            "confidence": "low",
            "sample_count": 0,
            "latest": None,
            "signals": [],
        }

    prices = [_safe_float(item.get("price_cny_per_gram")) for item in points]
    finite_prices = [value for value in prices if value is not None]
    latest = points[-1]
    latest_price = _safe_float(latest.get("price_cny_per_gram"))
    latest_range_position = _safe_float(latest.get("range_position_pct"))
    range_label = _range_position_label(latest_range_position)
    recent_window = finite_prices[-min(12, len(finite_prices)) :]
    recent_change = _pct_change(recent_window[0], recent_window[-1]) if len(recent_window) >= 2 else None

    if recent_change is None:
        trend_state = "趋势待定"
        trend_detail = "样本偏少，暂时无法判断趋势。"
    elif recent_change >= 1.5:
        trend_state = "偏强上行"
        trend_detail = f"最近 {len(recent_window)} 个点上涨 {recent_change:.2f}%，价格中枢在抬升。"
    elif recent_change <= -1.5:
        trend_state = "偏弱下行"
        trend_detail = f"最近 {len(recent_window)} 个点回落 {recent_change:.2f}%，短线仍承压。"
    elif recent_change >= 0.4:
        trend_state = "温和上行"
        trend_detail = f"最近 {len(recent_window)} 个点上涨 {recent_change:.2f}%，趋势略偏多。"
    elif recent_change <= -0.4:
        trend_state = "温和回落"
        trend_detail = f"最近 {len(recent_window)} 个点回落 {recent_change:.2f}%，反弹力度不足。"
    else:
        trend_state = "窄幅整理"
        trend_detail = f"最近 {len(recent_window)} 个点变化 {recent_change:.2f}%，主要处于横盘消化。"

    range_text = {
        "high": "最新价靠近近期区间上沿，重点看能否突破并站稳。",
        "low": "最新价靠近近期区间下沿，重点观察是否出现承接。",
        "middle": "最新价处于近期区间中部，方向信号还不够强。",
        "unknown": "区间位置暂时无法评估。",
    }[range_label]
    ma30 = overlays["ma30"][-1] if overlays.get("ma30") else None
    ma_text = "MA30 尚未预热，暂时不用中期均线判断。"
    if ma30 is not None and latest_price is not None:
        deviation = _pct_change(ma30, latest_price)
        if deviation is not None:
            ma_text = f"价格相对 MA30 偏离 {deviation:.2f}%，{'站在均线上方' if deviation >= 0 else '仍在均线下方'}。"

    signals: list[str] = []
    if range_label == "high":
        signals.append("接近区间上沿")
    if range_label == "low":
        signals.append("接近区间下沿")
    if latest.get("drawdown_pct") is not None and float(latest["drawdown_pct"]) <= -2:
        signals.append("从近期高点回撤扩大")
    if ma30 is not None and latest_price is not None:
        signals.append("价格高于MA30" if latest_price >= ma30 else "价格低于MA30")

    confidence = "high" if len(points) >= 60 else "medium" if len(points) >= 20 else "low"
    return {
        "state": f"{trend_state} · 区间{range_label}",
        "detail": " ".join([trend_detail, range_text, ma_text]),
        "confidence": confidence,
        "sample_count": len(points),
        "latest": {
            "price": latest_price,
            "range_position": range_label,
            "range_position_pct": latest.get("range_position_pct"),
            "drawdown_pct": latest.get("drawdown_pct"),
        },
        "signals": signals or ["暂无强趋势信号"],
    }


def build_line_chart_analysis(points: list[dict[str, Any]], *, interval: str | None = None) -> dict[str, Any]:
    enriched = _enrich_points(points)
    prices = [_safe_float(item.get("price_cny_per_gram")) for item in enriched]
    bands = _bollinger(prices, 20, 2)
    overlays = {
        "ma20": bands["middle"],
        "ma30": _moving_average(prices, 30),
        "bb_upper": bands["upper"],
        "bb_lower": bands["lower"],
    }
    analysis = _summarize(enriched, overlays)
    analysis["interval"] = interval
    return {
        "items": enriched,
        "overlays": overlays,
        "analysis": analysis,
    }
