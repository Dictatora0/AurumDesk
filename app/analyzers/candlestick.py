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


def _moving_average(values: list[float], window: int) -> list[float | None]:
    output: list[float | None] = []
    for index in range(len(values)):
        if index + 1 < window:
            output.append(None)
            continue
        segment = values[index + 1 - window : index + 1]
        output.append(round(sum(segment) / window, 3))
    return output


def _enrich_candle(candle: dict[str, Any], previous_close: float | None = None) -> dict[str, Any]:
    open_price = _safe_float(candle.get("open"))
    high_price = _safe_float(candle.get("high"))
    low_price = _safe_float(candle.get("low"))
    close_price = _safe_float(candle.get("close"))
    enriched = dict(candle)

    range_value = (
        high_price - low_price
        if high_price is not None and low_price is not None and high_price >= low_price
        else None
    )
    body_value = abs(close_price - open_price) if close_price is not None and open_price is not None else None
    upper_wick = (
        high_price - max(open_price, close_price)
        if high_price is not None and open_price is not None and close_price is not None
        else None
    )
    lower_wick = (
        min(open_price, close_price) - low_price
        if low_price is not None and open_price is not None and close_price is not None
        else None
    )

    enriched["change_pct"] = _round_optional(_pct_change(open_price, close_price))
    enriched["close_change_pct"] = _round_optional(_pct_change(previous_close, close_price))
    enriched["amplitude_pct"] = _round_optional(_pct_change(low_price, high_price))
    enriched["body_pct"] = _round_optional((body_value / range_value) * 100 if range_value else None)
    enriched["upper_wick_pct"] = _round_optional((upper_wick / range_value) * 100 if range_value else None)
    enriched["lower_wick_pct"] = _round_optional((lower_wick / range_value) * 100 if range_value else None)
    return enriched


def _classify_latest(candle: dict[str, Any]) -> dict[str, Any]:
    change_pct = _safe_float(candle.get("change_pct"))
    body_pct = _safe_float(candle.get("body_pct")) or 0
    upper_wick_pct = _safe_float(candle.get("upper_wick_pct")) or 0
    lower_wick_pct = _safe_float(candle.get("lower_wick_pct")) or 0

    if change_pct is None:
        return {
            "direction": "flat",
            "pattern": "结构待定",
            "message": "最新 K 线缺少足够 OHLC 信息，暂时不能判断承接或抛压。",
        }

    direction = "up" if change_pct > 0 else "down" if change_pct < 0 else "flat"
    if lower_wick_pct >= max(upper_wick_pct * 1.6, 24) and direction != "down":
        pattern = "下影承接"
        message = "盘中下探后被拉回，说明下方承接比单纯收盘价更强。"
    elif upper_wick_pct >= max(lower_wick_pct * 1.6, 24) and direction != "up":
        pattern = "上影抛压"
        message = "盘中冲高后回落，说明上方抛压仍需要消化。"
    elif body_pct >= 58 and direction == "up":
        pattern = "实体阳线"
        message = "实体占比较高，短线买盘推动更主动。"
    elif body_pct >= 58 and direction == "down":
        pattern = "实体阴线"
        message = "实体占比较高，短线卖压仍在主导。"
    elif body_pct <= 18:
        pattern = "十字震荡"
        message = "实体很小，多空暂时没有分出胜负。"
    else:
        pattern = "温和整理" if direction == "flat" else "温和反弹" if direction == "up" else "弱势回落"
        message = "最新 K 线仍属常规波动，需要结合前几根 K 线判断延续性。"

    return {
        "direction": direction,
        "pattern": pattern,
        "message": message,
    }


def _summarize_trend(candles: list[dict[str, Any]]) -> dict[str, str]:
    closes = [_safe_float(item.get("close")) for item in candles]
    closes = [value for value in closes if value is not None]
    if len(closes) < 2:
        return {"state": "样本不足", "detail": "K 线样本太少，暂时无法分析趋势延续性。"}

    recent = closes[-min(len(closes), 6) :]
    change_pct = _pct_change(recent[0], recent[-1])
    if change_pct is None:
        return {"state": "趋势待定", "detail": "最新收盘价变化异常，暂时不判断趋势。"}
    if change_pct >= 1.2:
        return {"state": "短线偏强", "detail": f"最近 {len(recent)} 根 K 线收盘价上行 {change_pct:.2f}%，买盘在抬高中枢。"}
    if change_pct <= -1.2:
        return {"state": "短线偏弱", "detail": f"最近 {len(recent)} 根 K 线收盘价回落 {change_pct:.2f}%，卖压仍在压低中枢。"}
    return {"state": "区间震荡", "detail": f"最近 {len(recent)} 根 K 线收盘价变化 {change_pct:.2f}%，暂时没有形成明确趋势。"}


def _build_signals(candles: list[dict[str, Any]], latest: dict[str, Any]) -> list[str]:
    signals: list[str] = []
    latest_close = _safe_float(latest.get("close"))
    if latest_close is None:
        return signals

    previous = candles[-7:-1]
    previous_highs = [_safe_float(item.get("high")) for item in previous]
    previous_lows = [_safe_float(item.get("low")) for item in previous]
    previous_highs = [value for value in previous_highs if value is not None]
    previous_lows = [value for value in previous_lows if value is not None]
    if previous_highs and latest_close > max(previous_highs):
        signals.append("收盘突破近期高点")
    if previous_lows and latest_close < min(previous_lows):
        signals.append("收盘跌破近期低点")
    if (_safe_float(latest.get("lower_wick_pct")) or 0) >= 35:
        signals.append("下影线承接明显")
    if (_safe_float(latest.get("upper_wick_pct")) or 0) >= 35:
        signals.append("上影线抛压明显")
    if (_safe_float(latest.get("activity")) or 0) >= 8:
        signals.append("高波动高活跃")
    return signals or ["暂无强触发信号"]


def build_candlestick_analysis(candles: list[dict[str, Any]], *, interval: str) -> dict[str, Any]:
    if not candles:
        return {
            "items": [],
            "overlays": {"ma5": [], "ma10": []},
            "analysis": {
                "state": "暂无K线数据",
                "detail": "当前时间范围没有可用 OHLC 数据。",
                "confidence": "low",
                "sample_count": 0,
                "latest": None,
                "signals": [],
                "interval": interval,
            },
        }

    enriched: list[dict[str, Any]] = []
    previous_close: float | None = None
    for candle in candles:
        next_candle = _enrich_candle(candle, previous_close)
        enriched.append(next_candle)
        previous_close = _safe_float(candle.get("close"))

    closes = [_safe_float(item.get("close")) for item in enriched]
    close_values = [value if value is not None else 0 for value in closes]
    overlays = {
        "ma5": _moving_average(close_values, 5),
        "ma10": _moving_average(close_values, 10),
    }
    latest = enriched[-1]
    latest_summary = _classify_latest(latest)
    trend = _summarize_trend(enriched)
    signals = _build_signals(enriched, latest)
    confidence = "high" if len(enriched) >= 20 else "medium" if len(enriched) >= 6 else "low"

    return {
        "items": enriched,
        "overlays": overlays,
        "analysis": {
            "state": f"{trend['state']} · {latest_summary['pattern']}",
            "detail": f"{trend['detail']} 最新 K 线：{latest_summary['message']}",
            "confidence": confidence,
            "sample_count": len(enriched),
            "latest": latest_summary,
            "signals": signals,
            "interval": interval,
        },
    }
