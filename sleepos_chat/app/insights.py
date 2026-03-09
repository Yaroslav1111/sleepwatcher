"""
Evidence-based insights engine v2.
Multi-window rolling correlations, lag analysis, threshold detection,
conditional patterns, anomaly detection.
All analysis is deterministic; LLM only narrates results.
"""
from __future__ import annotations

import logging
import math
import statistics
from collections import defaultdict
from typing import Optional

from .models import DailyMetrics, InsightResult

logger = logging.getLogger(__name__)

WINDOWS = [7, 14, 28]
MIN_SAMPLE = 5
EFFECT_SIZE_THRESHOLD = 0.25  # |r| minimum to report
ANOMALY_ZSCORE_THRESHOLD = 1.5


# ──────────────────────────────────────────────────────────────────────────────
# Statistical helpers
# ──────────────────────────────────────────────────────────────────────────────


def pearson_r(xs: list[float], ys: list[float]) -> float:
    """Pearson correlation coefficient."""
    n = len(xs)
    if n < 3:
        return 0.0
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    den_x = math.sqrt(sum((x - mean_x) ** 2 for x in xs))
    den_y = math.sqrt(sum((y - mean_y) ** 2 for y in ys))
    if den_x * den_y == 0:
        return 0.0
    return round(num / (den_x * den_y), 4)


def confidence_level(r: float, n: int) -> str:
    """Classify confidence based on effect size and sample size."""
    abs_r = abs(r)
    if n >= 14 and abs_r >= 0.5:
        return "high"
    elif n >= 7 and abs_r >= 0.3:
        return "medium"
    return "low"


def stability_check(r_windows: list[float]) -> str:
    """Check if correlation direction is stable across windows."""
    if len(r_windows) < 2:
        return "stable"
    signs = [1 if r >= 0 else -1 for r in r_windows]
    if len(set(signs)) == 1:
        return "stable"
    return "unstable"


def zscore(values: list[float], value: float) -> float:
    """Z-score of value relative to list."""
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    std = statistics.stdev(values)
    if std == 0:
        return 0.0
    return (value - mean) / std


def lag_correlation(xs: list[float], ys: list[float], lag: int) -> float:
    """Pearson r with lag offset (xs[:-lag] vs ys[lag:])."""
    if lag <= 0 or len(xs) <= lag:
        return pearson_r(xs, ys)
    return pearson_r(xs[:-lag], ys[lag:])


# ──────────────────────────────────────────────────────────────────────────────
# Insight candidates
# ──────────────────────────────────────────────────────────────────────────────

RELATION_CONFIGS = [
    {
        "name": "steps_vs_sleep_onset",
        "x_attr": "steps_today",
        "y_attr": "sleep_pressure_estimate",
        "description_template": "More steps → {dir} sleep pressure",
    },
    {
        "name": "training_vs_fragmentation",
        "x_attr": "training_load",
        "y_attr": "fragmentation_score",
        "description_template": "Higher training load → {dir} sleep fragmentation",
    },
    {
        "name": "hr_delta_vs_battery",
        "x_attr": "hr_delta",
        "y_attr": "battery_score",
        "description_template": "HR delta → {dir} next-day battery",
    },
    {
        "name": "sleep_duration_vs_stress",
        "x_attr": "sleep_duration_min",
        "y_attr": "stress_proxy",
        "description_template": "Sleep duration → {dir} stress proxy",
    },
    {
        "name": "steps_vs_sleep_duration",
        "x_attr": "steps_today",
        "y_attr": "sleep_duration_min",
        "description_template": "More steps → {dir} sleep duration",
    },
    {
        "name": "deep_ratio_vs_battery",
        "x_attr": "deep_min",
        "y_attr": "battery_score",
        "description_template": "Deep sleep → {dir} battery score",
    },
    {
        "name": "sleep_pressure_vs_rem",
        "x_attr": "sleep_pressure_estimate",
        "y_attr": "rem_min",
        "description_template": "Higher sleep pressure → {dir} REM minutes",
    },
    {
        "name": "chronic_debt_vs_fragmentation",
        "x_attr": "sleep_debt_chronic",
        "y_attr": "fragmentation_score",
        "description_template": "Chronic debt → {dir} fragmentation",
    },
]


def _get_values(metrics: list[DailyMetrics], attr: str) -> list[float]:
    """Extract non-zero attribute values."""
    return [float(getattr(m, attr, 0) or 0) for m in metrics]


def analyze_insights(
    metrics: list[DailyMetrics],
    max_insights: int = 8,
) -> list[InsightResult]:
    """
    Run multi-window correlation analysis, lag analysis, and anomaly detection.
    Returns ranked list of insights sorted by effect_size descending.
    """
    results: list[InsightResult] = []

    for config in RELATION_CONFIGS:
        best: Optional[InsightResult] = None

        for window in WINDOWS:
            window_metrics = metrics[-window:]
            if len(window_metrics) < MIN_SAMPLE:
                continue

            xs = _get_values(window_metrics, config["x_attr"])
            ys = _get_values(window_metrics, config["y_attr"])

            r = pearson_r(xs, ys)
            if abs(r) < EFFECT_SIZE_THRESHOLD:
                continue

            n = len(window_metrics)
            conf = confidence_level(r, n)

            # Check stability across windows
            r_all_windows = []
            for w2 in WINDOWS:
                wm2 = metrics[-w2:]
                if len(wm2) >= MIN_SAMPLE:
                    xs2 = _get_values(wm2, config["x_attr"])
                    ys2 = _get_values(wm2, config["y_attr"])
                    r_all_windows.append(pearson_r(xs2, ys2))
            stab = stability_check(r_all_windows)

            dir_word = "higher" if r > 0 else "lower"
            desc = config["description_template"].format(dir=dir_word)

            insight = InsightResult(
                relation=config["name"],
                effect_size=round(abs(r), 4),
                sample_size=n,
                confidence=conf,
                stability=stab,
                window_days=window,
                lag_days=0,
                description=desc,
            )

            if best is None or abs(r) > best.effect_size:
                best = insight

        # Lag analysis (1-2 day lag)
        for lag in [1, 2]:
            window_metrics = metrics[-14:]
            if len(window_metrics) < MIN_SAMPLE + lag:
                continue
            xs = _get_values(window_metrics, config["x_attr"])
            ys = _get_values(window_metrics, config["y_attr"])
            r_lag = lag_correlation(xs, ys, lag)
            if abs(r_lag) >= EFFECT_SIZE_THRESHOLD and (best is None or abs(r_lag) > best.effect_size):
                n = len(window_metrics) - lag
                dir_word = "higher" if r_lag > 0 else "lower"
                desc = config["description_template"].format(dir=dir_word) + f" ({lag}d lag)"
                best = InsightResult(
                    relation=config["name"],
                    effect_size=round(abs(r_lag), 4),
                    sample_size=n,
                    confidence=confidence_level(r_lag, n),
                    stability="stable",
                    window_days=14,
                    lag_days=lag,
                    description=desc,
                )

        if best:
            results.append(best)

    # ── Anomaly detection ───────────────────────────────────────────────────
    if len(metrics) >= 7:
        today = metrics[-1] if metrics else None
        if today:
            for attr in ["battery_score", "stress_proxy", "sleep_duration_min", "fragmentation_score"]:
                history = _get_values(metrics[:-1], attr)
                today_val = float(getattr(today, attr, 0) or 0)
                if len(history) >= 5 and today_val > 0:
                    z = zscore(history, today_val)
                    if abs(z) >= ANOMALY_ZSCORE_THRESHOLD:
                        direction = "unusually high" if z > 0 else "unusually low"
                        results.append(InsightResult(
                            relation=f"anomaly_{attr}",
                            effect_size=round(abs(z) / 3, 4),
                            sample_size=len(history),
                            confidence="medium",
                            stability="stable",
                            window_days=len(history),
                            lag_days=0,
                            description=f"Today's {attr.replace('_', ' ')} is {direction} (z={z:.1f})",
                        ))

    # Sort by effect size, deduplicate by relation
    seen_relations: set[str] = set()
    ranked: list[InsightResult] = []
    for ins in sorted(results, key=lambda x: -x.effect_size):
        if ins.relation not in seen_relations:
            seen_relations.add(ins.relation)
            ranked.append(ins)
        if len(ranked) >= max_insights:
            break

    return ranked


def threshold_detection(
    metrics: list[DailyMetrics],
) -> list[str]:
    """
    Detect threshold effects: e.g., >10k steps → earlier sleep onset.
    Returns list of detected thresholds as strings.
    """
    findings = []
    if len(metrics) < 10:
        return findings

    # Steps threshold
    steps = _get_values(metrics, "steps_today")
    sleep_dur = _get_values(metrics, "sleep_duration_min")
    if steps and sleep_dur:
        median_steps = statistics.median(steps)
        high_step_dur = [s for s, d in zip(steps, sleep_dur) if s > median_steps]
        low_step_dur = [s for s, d in zip(steps, sleep_dur) if s <= median_steps]
        if high_step_dur and low_step_dur:
            diff = statistics.mean(high_step_dur) - statistics.mean(low_step_dur)
            if abs(diff) > 20:
                direction = "longer" if diff > 0 else "shorter"
                findings.append(
                    f"Days above {median_steps:.0f} steps → {abs(diff):.0f}m {direction} sleep"
                )

    return findings
