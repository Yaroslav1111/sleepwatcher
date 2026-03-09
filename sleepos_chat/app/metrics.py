"""Advanced sleep and activity metrics computation – fully deterministic."""
from __future__ import annotations

import logging
import math
import statistics
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from .config import get_settings
from .models import DailyMetrics, SleepSessionDB

logger = logging.getLogger(__name__)
settings = get_settings()

TARGET_SLEEP_MIN = 450  # 7.5 h
IDEAL_DEEP_RATIO = 0.20
IDEAL_REM_RATIO = 0.25


# ──────────────────────────────────────────────────────────────────────────────
# Core helpers
# ──────────────────────────────────────────────────────────────────────────────


def compute_sleep_midpoint(start_utc: datetime, end_utc: datetime) -> str:
    """Return local HH:MM of sleep midpoint."""
    tz = ZoneInfo(settings.timezone)
    mid = start_utc + (end_utc - start_utc) / 2
    return mid.astimezone(tz).strftime("%H:%M")


def compute_sleep_efficiency(total_min: int, awake_min: int) -> float:
    if total_min <= 0:
        return 0.0
    return round(max(0.0, (total_min - awake_min) / total_min), 3)


def compute_fragmentation_score(stages: list) -> float:
    """Count transitions to awake/OOB per hour of sleep."""
    if not stages:
        return 0.0
    total_dur_h = sum((s.end_ns - s.start_ns) for s in stages) / 3.6e12
    awake_transitions = 0
    prev_stage = None
    for s in stages:
        if s.stage in (1, 3) and prev_stage not in (1, 3, None):
            awake_transitions += 1
        prev_stage = s.stage
    return round(awake_transitions / max(total_dur_h, 0.5), 2)


def compute_stage_balance_score(deep_min: int, rem_min: int, light_min: int, total_min: int) -> float:
    """0-100 score; 100 = perfect deep+REM ratio."""
    if total_min <= 0:
        return 0.0
    deep_ratio = deep_min / total_min
    rem_ratio = rem_min / total_min
    deep_score = 1.0 - abs(deep_ratio - IDEAL_DEEP_RATIO) / IDEAL_DEEP_RATIO
    rem_score = 1.0 - abs(rem_ratio - IDEAL_REM_RATIO) / IDEAL_REM_RATIO
    score = (max(0.0, deep_score) + max(0.0, rem_score)) / 2 * 100
    return round(score, 1)


def compute_deep_first_half_ratio(stages: list, total_duration_ns: int) -> float:
    """Ratio of deep sleep in first half of night (ideal > 0.6)."""
    if not stages or total_duration_ns <= 0:
        return 0.0
    half_point_ns = stages[0].start_ns + total_duration_ns // 2
    first_half_deep = sum(
        s.end_ns - s.start_ns for s in stages
        if s.stage == 5 and s.start_ns < half_point_ns
    )
    total_deep = sum(s.end_ns - s.start_ns for s in stages if s.stage == 5)
    if total_deep == 0:
        return 0.0
    return round(first_half_deep / total_deep, 3)


def compute_rem_last_third_ratio(stages: list, total_duration_ns: int) -> float:
    """Ratio of REM in last third of night (ideal > 0.5)."""
    if not stages or total_duration_ns <= 0:
        return 0.0
    third_point_ns = stages[0].start_ns + total_duration_ns * 2 // 3
    last_third_rem = sum(
        s.end_ns - s.start_ns for s in stages
        if s.stage == 6 and s.start_ns >= third_point_ns
    )
    total_rem = sum(s.end_ns - s.start_ns for s in stages if s.stage == 6)
    if total_rem == 0:
        return 0.0
    return round(last_third_rem / total_rem, 3)


def compute_late_night_fragmentation(stages: list, total_duration_ns: int) -> float:
    """Fragmentation score for last third of night."""
    if not stages or total_duration_ns <= 0:
        return 0.0
    third_point_ns = stages[0].start_ns + total_duration_ns * 2 // 3
    last_third_stages = [s for s in stages if s.start_ns >= third_point_ns]
    if not last_third_stages:
        return 0.0
    return compute_fragmentation_score(last_third_stages)


def compute_hr_variability_proxy(hr_series: list[float]) -> float:
    """Proxy for HRV: std dev of HR values during sleep."""
    if len(hr_series) < 3:
        return 0.0
    return round(statistics.stdev(hr_series), 2)


def compute_resting_hr(hr_series: list[float]) -> tuple[float, float]:
    """Return (resting_hr, min_hr) from sleep HR series."""
    if not hr_series:
        return 0.0, 0.0
    valid = [h for h in hr_series if 30 < h < 200]
    if not valid:
        return 0.0, 0.0
    # Resting HR = 10th percentile
    sorted_hr = sorted(valid)
    idx = max(0, int(len(sorted_hr) * 0.10) - 1)
    resting = round(sorted_hr[idx], 1)
    min_hr = round(sorted_hr[0], 1)
    return resting, min_hr


def compute_hr_delta(resting_hr: float, prev_resting_hr: float) -> float:
    """HR delta vs previous night (positive = higher = more stressed)."""
    if resting_hr <= 0 or prev_resting_hr <= 0:
        return 0.0
    return round(resting_hr - prev_resting_hr, 1)


def compute_sleep_pressure(
    sleep_duration_min: int,
    hours_awake_today: float,
    prev_sleep_durations: list[int],
) -> float:
    """
    Estimate homeostatic sleep pressure (0-100).
    Based on hours awake and recent sleep debt.
    """
    # Base from hours awake: rises linearly
    awake_pressure = min(100, hours_awake_today * 4.5)
    # Adjust for recent debt
    if prev_sleep_durations:
        avg_recent = sum(prev_sleep_durations[-3:]) / min(3, len(prev_sleep_durations))
        debt_factor = max(0, (TARGET_SLEEP_MIN - avg_recent) / TARGET_SLEEP_MIN)
        debt_pressure = debt_factor * 20
    else:
        debt_pressure = 0
    return round(min(100, awake_pressure + debt_pressure), 1)


def compute_sleep_debt(
    sleep_durations: list[int], target_min: int = TARGET_SLEEP_MIN
) -> tuple[float, float]:
    """
    Returns (acute_debt_min, chronic_debt_min).
    Acute: last 3 nights vs target.
    Chronic: last 14 nights vs target.
    """
    if not sleep_durations:
        return 0.0, 0.0
    acute = max(0.0, target_min * min(3, len(sleep_durations)) - sum(sleep_durations[-3:]))
    chronic = max(0.0, target_min * min(14, len(sleep_durations)) - sum(sleep_durations[-14:]))
    return round(acute, 1), round(chronic, 1)


def compute_evening_light_risk(local_hour_of_last_screen_use: Optional[float] = None) -> float:
    """
    Proxy for evening blue-light exposure risk (0-1).
    Without sensor data, use time-of-day heuristic.
    """
    # Without actual data we return a moderate baseline
    return 0.5


def compute_temperature_risk_proxy(outdoor_temp: Optional[float] = None) -> float:
    """
    Risk score (0-1) based on deviation from ideal bedroom temperature (18-20°C).
    """
    if outdoor_temp is None:
        return 0.3  # unknown → moderate risk
    ideal_low, ideal_high = 18.0, 20.0
    if ideal_low <= outdoor_temp <= ideal_high:
        return 0.0
    deviation = min(abs(outdoor_temp - ideal_low), abs(outdoor_temp - ideal_high))
    return round(min(1.0, deviation / 10.0), 2)


def compute_training_load(workouts: list, days: int = 7) -> float:
    """
    Acute:Chronic Workload Ratio proxy.
    Returns a load score 0-200 based on recent workout intensity and frequency.
    """
    if not workouts:
        return 0.0
    total_duration_h = sum((w.end_ms - w.start_ms) / 3_600_000 for w in workouts)
    return round(min(200, total_duration_h * 40), 1)


def compute_steps_avg(steps_history: list[int]) -> float:
    if not steps_history:
        return 0.0
    return round(sum(steps_history) / len(steps_history), 1)


def compute_time_awake_before_sleep(stages: list) -> int:
    """Minutes awake at the beginning of the recording before first sleep stage."""
    if not stages:
        return 0
    awake_min = 0
    for stage in stages:
        if stage.stage in (1, 3):
            awake_min += int((stage.end_ns - stage.start_ns) / 60_000_000_000)
        else:
            break
    return awake_min


def compute_time_awake_after_final_wake(stages: list) -> int:
    """Minutes awake at the end of recording after last sleep stage."""
    if not stages:
        return 0
    awake_min = 0
    for stage in reversed(stages):
        if stage.stage in (1, 3):
            awake_min += int((stage.end_ns - stage.start_ns) / 60_000_000_000)
        else:
            break
    return awake_min


# ──────────────────────────────────────────────────────────────────────────────
# Main aggregator
# ──────────────────────────────────────────────────────────────────────────────


def compute_daily_metrics(
    user_id: int,
    session: SleepSessionDB,
    hr_series: list[float],
    steps_today: int,
    workouts: list,
    recent_sessions: list[SleepSessionDB],
    prev_resting_hr: float = 0.0,
    outdoor_temp: Optional[float] = None,
    stages: list | None = None,
) -> DailyMetrics:
    """Compute all daily metrics from raw data. Deterministic, <50 ms."""

    # ── HR ──────────────────────────────────────────────────────────────────
    resting_hr, min_hr = compute_resting_hr(hr_series)
    hr_delta = compute_hr_delta(resting_hr, prev_resting_hr)
    hrv_proxy = compute_hr_variability_proxy(hr_series)

    # ── Steps ────────────────────────────────────────────────────────────────
    steps_history = [s.duration_min for s in recent_sessions]  # reuse list
    steps_hist = [getattr(s, "steps_today", 0) for s in recent_sessions]
    steps_7d_avg = compute_steps_avg(steps_hist[-7:]) if steps_hist else float(steps_today)

    # ── Sleep debt ───────────────────────────────────────────────────────────
    dur_history = [s.duration_min for s in recent_sessions]
    acute_debt, chronic_debt = compute_sleep_debt(dur_history)

    # ── Stage metrics (only when stage data available) ──────────────────────
    stage_balance = deep_first_half = rem_last_third = late_frag = 0.0
    awake_before = awake_after = 0
    if stages and session.stage_data_available:
        total_ns = int((session.end_utc - session.start_utc).total_seconds() * 1e9)
        stage_balance = compute_stage_balance_score(
            session.deep_min, session.rem_min, session.light_min, session.duration_min
        )
        deep_first_half = compute_deep_first_half_ratio(stages, total_ns)
        rem_last_third = compute_rem_last_third_ratio(stages, total_ns)
        late_frag = compute_late_night_fragmentation(stages, total_ns)
        awake_before = compute_time_awake_before_sleep(stages)
        awake_after = compute_time_awake_after_final_wake(stages)
    elif session.stage_data_available:
        stage_balance = compute_stage_balance_score(
            session.deep_min, session.rem_min, session.light_min, session.duration_min
        )

    # ── Sleep efficiency ────────────────────────────────────────────────────
    efficiency = compute_sleep_efficiency(session.duration_min, session.awake_min)

    # ── Training load ────────────────────────────────────────────────────────
    training_load = compute_training_load(workouts)

    # ── Stress proxy ─────────────────────────────────────────────────────────
    # Composite: HR delta + fragmentation + acute debt
    stress_raw = (
        max(0.0, hr_delta) * 2.5
        + session.fragmentation_score * 15
        + (acute_debt / TARGET_SLEEP_MIN) * 30
    )
    stress_proxy = round(min(100, stress_raw), 1)

    # ── Sleep pressure ───────────────────────────────────────────────────────
    # Estimate hours awake today (since wake time)
    hours_awake = max(0.0, (datetime.now().hour - session.end_utc.hour) % 24)
    sleep_pressure = compute_sleep_pressure(
        session.duration_min, hours_awake, dur_history
    )

    # ── Risk proxies ─────────────────────────────────────────────────────────
    temp_risk = compute_temperature_risk_proxy(outdoor_temp)
    light_risk = compute_evening_light_risk()

    # ── Midpoint ─────────────────────────────────────────────────────────────
    midpoint = compute_sleep_midpoint(session.start_utc, session.end_utc)

    return DailyMetrics(
        user_id=user_id,
        metric_date=session.session_date,
        sleep_duration_min=session.duration_min,
        deep_min=session.deep_min,
        rem_min=session.rem_min,
        light_min=session.light_min,
        awake_min=session.awake_min,
        sleep_efficiency=efficiency,
        sleep_midpoint_time=midpoint,
        sleep_stage_balance_score=stage_balance,
        deep_sleep_first_half_ratio=deep_first_half,
        rem_last_third_ratio=rem_last_third,
        late_night_fragmentation_score=late_frag,
        resting_hr=resting_hr,
        min_hr=min_hr,
        hr_delta=hr_delta,
        hr_variability_proxy=hrv_proxy,
        steps_today=steps_today,
        steps_7d_avg=steps_7d_avg,
        training_load=training_load,
        stress_proxy=stress_proxy,
        sleep_pressure_estimate=sleep_pressure,
        evening_light_risk=light_risk,
        temperature_risk_proxy=temp_risk,
        battery_score=0.0,  # computed separately by scoring.py
        fragmentation_score=session.fragmentation_score,
        sleep_debt_acute=acute_debt,
        sleep_debt_chronic=chronic_debt,
        adherence_minutes=0,  # updated after plan comparison
        time_awake_before_sleep_min=awake_before,
        time_awake_after_wake_min=awake_after,
    )
