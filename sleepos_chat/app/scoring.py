"""Multi-component battery score (11 components) – deterministic."""
from __future__ import annotations

import math
from datetime import date
from typing import Optional

from .models import AdaptiveParamsDB, BatterySubscores, DailyMetrics

TARGET_SLEEP_MIN = 450      # 7.5 h
MIN_ADEQUATE_SLEEP = 300    # 5 h
MAX_ADEQUATE_SLEEP = 600    # 10 h

# Component weights (must sum to 1.0)
WEIGHTS = {
    "duration_adequacy": 0.20,
    "sleep_efficiency": 0.10,
    "stage_quality": 0.12,
    "fragmentation": 0.08,
    "hr_delta": 0.10,
    "acute_debt": 0.10,
    "chronic_debt": 0.08,
    "circadian_alignment": 0.08,
    "stability_trend": 0.05,
    "training_load_interaction": 0.05,
    "sleep_pressure_match": 0.04,
}


def _sigmoid(x: float, k: float = 1.0) -> float:
    return 1.0 / (1.0 + math.exp(-k * x))


def score_duration_adequacy(duration_min: int) -> float:
    """1.0 at 7-9h, falls off on both sides."""
    if duration_min <= 0:
        return 0.0
    h = duration_min / 60.0
    if h >= 7.0 and h <= 9.0:
        return 1.0
    elif h < 7.0:
        return max(0.0, (h - 4.0) / 3.0)
    else:
        return max(0.0, 1.0 - (h - 9.0) / 3.0)


def score_sleep_efficiency(efficiency: float) -> float:
    """1.0 at ≥0.90, 0 at 0.70."""
    return max(0.0, min(1.0, (efficiency - 0.70) / 0.20))


def score_stage_quality(
    deep_min: int, rem_min: int, total_min: int, stage_data: bool
) -> float:
    """Score based on deep + REM proportions."""
    if not stage_data or total_min <= 0:
        return 0.5  # neutral when no data
    deep_ratio = deep_min / total_min
    rem_ratio = rem_min / total_min
    # Ideal: deep ≥ 15%, REM ≥ 20%
    deep_score = min(1.0, deep_ratio / 0.15)
    rem_score = min(1.0, rem_ratio / 0.20)
    return round((deep_score + rem_score) / 2, 3)


def score_fragmentation(frag_score: float) -> float:
    """Lower fragmentation → higher score. Frag 0 = 1.0, frag 3+ = 0."""
    return max(0.0, 1.0 - frag_score / 3.0)


def score_hr_delta(hr_delta: float) -> float:
    """
    HR delta relative to baseline.
    Negative delta (lower HR) = better recovery.
    0 delta = 0.8, +5 bpm = ~0.3, -5 bpm = 1.0.
    """
    if hr_delta == 0.0:
        return 0.8
    if hr_delta < 0:
        # Lower HR = better
        return min(1.0, 0.8 + abs(hr_delta) * 0.04)
    else:
        # Higher HR = worse
        return max(0.0, 0.8 - hr_delta * 0.1)


def score_acute_debt(acute_debt_min: float) -> float:
    """1.0 when no acute debt, 0 at ≥450 min debt (3 nights × 2.5h)."""
    return max(0.0, 1.0 - acute_debt_min / 450.0)


def score_chronic_debt(chronic_debt_min: float) -> float:
    """1.0 when no chronic debt, 0 at ≥1440 min."""
    return max(0.0, 1.0 - chronic_debt_min / 1440.0)


def score_circadian_alignment(
    sleep_midpoint: Optional[str],
    chronotype_index: float = 0.0,
) -> float:
    """
    Score for alignment between actual sleep midpoint and chronotype.
    chronotype_index < 0 → early bird (ideal midpoint 01:00)
    chronotype_index > 0 → night owl (ideal midpoint 03:30)
    """
    if not sleep_midpoint:
        return 0.7
    try:
        h, m = sleep_midpoint.split(":")
        actual_mid_h = int(h) + int(m) / 60
    except Exception:
        return 0.7
    # Ideal midpoint shifts with chronotype
    ideal_mid = 2.0 + chronotype_index * 1.5  # hours after midnight
    diff_h = abs(actual_mid_h - ideal_mid)
    # Handle midnight wrap
    if diff_h > 12:
        diff_h = 24 - diff_h
    return max(0.0, 1.0 - diff_h / 4.0)


def score_stability_trend(
    recent_battery_scores: list[float],
) -> float:
    """Score based on 7-day battery trend. Improving → 1.0, declining → 0."""
    if len(recent_battery_scores) < 3:
        return 0.7
    # Linear regression slope
    n = len(recent_battery_scores)
    x_mean = (n - 1) / 2
    y_mean = sum(recent_battery_scores) / n
    numerator = sum((i - x_mean) * (y - y_mean) for i, y in enumerate(recent_battery_scores))
    denominator = sum((i - x_mean) ** 2 for i in range(n))
    if denominator == 0:
        return 0.7
    slope = numerator / denominator
    # slope per day, normalise to -1..+1
    return min(1.0, max(0.0, 0.5 + slope / 10.0))


def score_training_load(training_load: float, sleep_duration_min: int) -> float:
    """
    High training load + short sleep = penalty.
    Optimal: moderate load + adequate sleep.
    """
    if training_load == 0:
        return 0.8  # no training, neutral
    # Load 0-100 = optimal, 100-150 = good, 150+ = risky if sleep short
    if training_load <= 100:
        return 1.0
    excess_load = max(0, training_load - 100)
    sleep_h = sleep_duration_min / 60
    penalty = excess_load / 200.0 * max(0, 1.0 - sleep_h / 8.0)
    return max(0.0, 1.0 - penalty)


def score_sleep_pressure_match(
    sleep_pressure: float,
    sleep_duration_min: int,
) -> float:
    """
    High sleep pressure + long sleep = good match.
    High pressure + short sleep = mismatch.
    """
    if sleep_pressure <= 0:
        return 0.7
    pressure_norm = sleep_pressure / 100.0
    sleep_norm = min(1.0, sleep_duration_min / TARGET_SLEEP_MIN)
    match = 1.0 - abs(pressure_norm - sleep_norm)
    return round(max(0.0, match), 3)


def compute_battery_subscores(
    m: DailyMetrics,
    adaptive: Optional[AdaptiveParamsDB] = None,
    recent_battery_scores: Optional[list[float]] = None,
    stage_data_available: bool = False,
) -> BatterySubscores:
    """Compute all 11 battery sub-scores and weighted total."""

    chrono_index = adaptive.chronotype_index if adaptive else 0.0

    sub = BatterySubscores(
        duration_adequacy=score_duration_adequacy(m.sleep_duration_min),
        sleep_efficiency=score_sleep_efficiency(m.sleep_efficiency),
        stage_quality=score_stage_quality(m.deep_min, m.rem_min, m.sleep_duration_min, stage_data_available),
        fragmentation=score_fragmentation(m.fragmentation_score),
        hr_delta=score_hr_delta(m.hr_delta),
        acute_debt=score_acute_debt(m.sleep_debt_acute),
        chronic_debt=score_chronic_debt(m.sleep_debt_chronic),
        circadian_alignment=score_circadian_alignment(m.sleep_midpoint_time, chrono_index),
        stability_trend=score_stability_trend(recent_battery_scores or []),
        training_load_interaction=score_training_load(m.training_load, m.sleep_duration_min),
        sleep_pressure_match=score_sleep_pressure_match(m.sleep_pressure_estimate, m.sleep_duration_min),
    )

    total = sum(
        getattr(sub, k) * w
        for k, w in WEIGHTS.items()
    )
    sub.total = round(min(100.0, total * 100), 1)
    return sub


def battery_score_to_label(score: float) -> str:
    if score >= 85:
        return "Excellent ⚡⚡⚡"
    elif score >= 70:
        return "Good ⚡⚡"
    elif score >= 55:
        return "Moderate ⚡"
    elif score >= 40:
        return "Low 🔋"
    else:
        return "Critical 🪫"


def battery_reasons(sub: BatterySubscores) -> list[str]:
    """Return top 3 reasons for battery score (lowest sub-scores)."""
    scores = {
        "Sleep duration": sub.duration_adequacy,
        "Sleep efficiency": sub.sleep_efficiency,
        "Stage quality": sub.stage_quality,
        "Fragmentation": sub.fragmentation,
        "HR recovery": sub.hr_delta,
        "Acute sleep debt": sub.acute_debt,
        "Chronic sleep debt": sub.chronic_debt,
        "Circadian alignment": sub.circadian_alignment,
        "Consistency trend": sub.stability_trend,
        "Training load": sub.training_load_interaction,
        "Sleep pressure match": sub.sleep_pressure_match,
    }
    sorted_scores = sorted(scores.items(), key=lambda x: x[1])
    return [f"{name}: {round(score * 100, 0):.0f}/100" for name, score in sorted_scores[:3]]
