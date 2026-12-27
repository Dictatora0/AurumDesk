from __future__ import annotations

import bisect
import json
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Dict, Optional

if TYPE_CHECKING:
    from sklearn.linear_model import LogisticRegression

from app.database import get_db_session
from app.models import AnalysisSignal, PriceHistory


_MODEL_CACHE: dict = {
    "as_of": None,
    "model": None,
    "samples": 0,
    "expires_at": None,
    "horizon_days": None,
}

DEFAULT_PROBABILITY_HORIZON_DAYS = 7


def _safe_float(value, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _alignment_to_number(alignment: Optional[str]) -> float:
    if alignment == "bullish_aligned":
        return 1.0
    if alignment == "bearish_aligned":
        return -1.0
    return 0.0


def _extract_features_from_payload(indicators: Dict) -> list[float]:
    setup_flags = indicators.get("setup_flags", []) or []
    confirmation_flags = indicators.get("confirmation_flags", []) or []
    risk_flags = indicators.get("risk_flags", []) or []
    momentum = indicators.get("momentum", {}) or {}
    timeframe = (
        indicators.get("timeframe_analysis", {})
        or indicators.get("timeframe", {})
        or {}
    )

    return [
        len(setup_flags),
        len(confirmation_flags),
        1.0 if indicators.get("entry_ready") else 0.0,
        1.0 if "falling_knife" in risk_flags else 0.0,
        _safe_float(indicators.get("rsi"), 50.0),
        _safe_float(indicators.get("macd_histogram"), 0.0),
        _safe_float(indicators.get("volatility"), 2.0),
        _safe_float(momentum.get("change_pct"), 0.0),
        _safe_float(momentum.get("acceleration"), 0.0),
        _alignment_to_number(timeframe.get("alignment")),
    ]


def _build_training_samples(
    *,
    horizon_days: int = DEFAULT_PROBABILITY_HORIZON_DAYS,
    max_signals: int = 800,
    dates=None,
) -> tuple[list[list[float]], list[int]]:
    known_at = datetime.now()
    with get_db_session(read_only=True) as session:
        signals = (
            session.query(
                AnalysisSignal.timestamp,
                AnalysisSignal.price_cny_per_gram,
                AnalysisSignal.indicators,
            )
            .filter(
                AnalysisSignal.signal_type == "buy",
                AnalysisSignal.created_at <= known_at,
                AnalysisSignal.timestamp <= known_at - timedelta(days=horizon_days),
            )
            .order_by(AnalysisSignal.timestamp.desc())
            .limit(max_signals)
            .all()
        )
        if not signals:
            return [], []

        signals = list(reversed(signals))
        min_target = signals[0][0] + timedelta(days=horizon_days)
        price_rows = (
            session.query(PriceHistory.timestamp, PriceHistory.price_cny_per_gram)
            .filter(
                PriceHistory.timestamp >= min_target,
                PriceHistory.timestamp <= known_at,
                PriceHistory.created_at <= known_at,
            )
            .order_by(PriceHistory.timestamp.asc())
            .all()
        )

    if not price_rows:
        return [], []

    price_timestamps = [row[0] for row in price_rows]
    price_values = [row[1] for row in price_rows]

    features: list[list[float]] = []
    labels: list[int] = []

    for signal_timestamp, signal_price, indicators_raw in signals:
        if not signal_price or signal_price < 0:
            continue
        target_time = signal_timestamp + timedelta(days=horizon_days)
        idx = bisect.bisect_left(price_timestamps, target_time)
        if (
            idx >= len(price_values)
            or price_timestamps[idx].date() != target_time.date()
        ):
            continue

        future_price = price_values[idx]
        if future_price is None:
            continue

        future_return = (future_price - signal_price) / signal_price
        label = 1 if future_return > 0 else 0

        indicators = {}
        if indicators_raw:
            try:
                indicators = json.loads(indicators_raw)
            except json.JSONDecodeError:
                indicators = {}

        feature_row = _extract_features_from_payload(
            indicators if isinstance(indicators, dict) else {}
        )
        features.append(feature_row)
        labels.append(label)
        if dates is not None:
            dates.append(str(signal_timestamp.date()))

    return features, labels


def _train_logistic_model(
    *, horizon_days: int = DEFAULT_PROBABILITY_HORIZON_DAYS
) -> tuple[Optional[LogisticRegression], int]:
    dates = []
    features, labels = _build_training_samples(horizon_days=horizon_days, dates=dates)
    _MODEL_CACHE["span"] = [dates[0], dates[-1]] if dates else None
    if len(features) < 60:
        return None, len(features)
    if len(set(labels)) < 2:
        return None, len(features)

    import numpy as np
    from sklearn.linear_model import LogisticRegression

    model = LogisticRegression(
        max_iter=800,
        class_weight="balanced",
        solver="lbfgs",
    )
    model.fit(np.asarray(features), np.asarray(labels))
    return model, len(features)


def _get_latest_signal_timestamp() -> Optional[datetime]:
    with get_db_session(read_only=True) as session:
        latest = (
            session.query(AnalysisSignal.timestamp)
            .order_by(AnalysisSignal.timestamp.desc())
            .first()
        )
    return latest[0] if latest else None


def _get_cached_model(
    *, horizon_days: int = DEFAULT_PROBABILITY_HORIZON_DAYS
) -> tuple[Optional[LogisticRegression], int]:
    now = datetime.now()
    latest_ts = _get_latest_signal_timestamp()

    if (
        _MODEL_CACHE.get("model") is not None
        and _MODEL_CACHE.get("as_of") == latest_ts
        and _MODEL_CACHE.get("horizon_days") == horizon_days
        and _MODEL_CACHE.get("expires_at") is not None
        and _MODEL_CACHE.get("expires_at") > now
    ):
        return _MODEL_CACHE["model"], int(_MODEL_CACHE.get("samples", 0))

    model, sample_count = _train_logistic_model(horizon_days=horizon_days)
    _MODEL_CACHE["model"] = model
    _MODEL_CACHE["samples"] = sample_count
    _MODEL_CACHE["as_of"] = latest_ts
    _MODEL_CACHE["horizon_days"] = horizon_days
    _MODEL_CACHE["expires_at"] = now + timedelta(minutes=10)
    return model, sample_count


def predict_upside_probability(
    feature_payload: Dict,
    fallback_probability: float,
    *,
    horizon_days: int = DEFAULT_PROBABILITY_HORIZON_DAYS,
) -> tuple[float, str, int, int]:
    try:
        model, sample_count = _get_cached_model(horizon_days=horizon_days)
    except Exception:
        return fallback_probability, "heuristic", 0, horizon_days

    if model is None:
        return fallback_probability, "heuristic", sample_count, horizon_days

    try:
        import numpy as np

        vector = np.asarray([_extract_features_from_payload(feature_payload)])
        probability = float(model.predict_proba(vector)[0][1])
    except Exception:
        return fallback_probability, "heuristic", sample_count, horizon_days

    return probability, "logistic_regression", sample_count, horizon_days


def training_span(samples):
    """Return the dates observed by this prediction, even after a cache refresh."""
    if samples and _MODEL_CACHE.get("samples") == samples:
        return _MODEL_CACHE.get("span")
    return None


def forward_results(db, now):
    """Score only versioned observations and punctual, subsequently received gold quotes."""
    from app.collectors.markets import DOM, SH

    groups = {}
    skipped = 0
    for row in db.execute("""SELECT timestamp,created_at,price_cny_per_gram,indicators
        FROM domestic_analysis_signals WHERE signal_type='buy' ORDER BY timestamp DESC,id DESC LIMIT 800"""):
        try:
            meta = json.loads(row["indicators"])
            source = meta["probability_source"]
            version = meta["probability_version"]
            horizon = int(meta["probability_horizon_days"])
            probability = float(meta["upside_probability"])
            seen = int(
                meta.get("probability_observed")
                or datetime.fromisoformat(row["created_at"])
                .replace(tzinfo=SH)
                .timestamp()
            )
            if (
                source not in ("logistic_regression", "heuristic")
                or not isinstance(version, str)
                or not version
                or not 1 <= horizon <= 365
                or not 0 <= probability <= 1
                or seen > now
                or seen < 0
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError, OverflowError):
            skipped += 1
            continue
        group = groups.setdefault(
            (source, version, horizon),
            dict(
                source=source,
                version=version,
                samples=meta.get("probability_samples"),
                span=meta.get("probability_span"),
                horizon=horizon,
                reason=meta.get("probability_reason"),
                valid=0,
                pending=0,
                missing=0,
                sum=0,
            ),
        )
        target = seen + horizon * 86400
        if now < target + 300:
            group["pending"] += 1
            continue
        tick = db.execute(
            """SELECT price FROM quotes WHERE symbol=? AND quality='ok' AND contract=''
            AND ts BETWEEN ? AND ? AND received BETWEEN ts AND ? ORDER BY ts,id LIMIT 1""",
            (DOM, target, target + 300, target + 300),
        ).fetchone()
        if not tick:
            group["missing"] += 1
            continue
        outcome = int(tick[0] > row["price_cny_per_gram"])
        group["valid"] += 1
        group["sum"] += (probability - outcome) ** 2
    for g in groups.values():
        total = g.pop("sum")
        g["brier"] = round(total / g["valid"], 6) if g["valid"] else None
    return dict(models=list(groups.values()), unverified=skipped)
