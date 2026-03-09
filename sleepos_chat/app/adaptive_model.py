"""Personal calibration / adaptive model – auto-learns weekly."""
from __future__ import annotations

import logging
import math
import statistics
from datetime import date, datetime, timedelta
from typing import Optional

from .models import AdaptiveParamsDB, DailyMetrics, SleepSessionDB
from .utils_time import hhmm_to_time

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# Cycle length estimation
# ──────────────────────────────────────────────────────────────────────────────


def estimate_cycle_length_from_stages(sessions: list[SleepSessionDB]) -> float:
    """
    Estimate personal cycle length by looking at deep→REM transitions.
    Uses stage duration data when available.
    Falls back to 90 min default.
    """
    cycle_lengths = []
    for s in sessions:
        if not s.stage_data_available or s.duration_min < 180:
            continue
        # Each deep+REM block = one cycle
        # We can estimate via deep peaks if we had raw stage data
        # Without raw stages at this level, use duration / expected_cycles
        expected_cycles = round(s.duration_min / 90)
        if expected_cycles >= 3:
            estimated_cycle = s.duration_min / expected_cycles
            cycle_lengths.append(estimated_cycle)

    if len(cycle_lengths) < 3:
        return 90.0

    # Use median to be robust to outliers
    return round(statistics.median(cycle_lengths), 1)


def estimate_cycle_from_rem(
    rem_min: int,
    light_min: int,
    deep_min: int,
    duration_min: int,
) -> float:
    """
    Estimate cycle length from stage proportions.
    REM occurs ~every 90 min with increasing duration.
    """
    if duration_min < 180 or rem_min == 0:
        return 90.0
    # Estimate number of cycles: REM grows each cycle
    # Simple model: total sleep / (deep_ratio + 1) * correction
    if deep_min + rem_min + light_min > 0:
        cycle_fraction = (deep_min + rem_min) / (deep_min + rem_min + light_min)
        n_cycles = max(3, round(duration_min / 90))
        return round(duration_min / n_cycles, 1)
    return 90.0


# ──────────────────────────────────────────────────────────────────────────────
# Chronotype index
# ──────────────────────────────────────────────────────────────────────────────


def compute_chronotype_index(sessions: list[SleepSessionDB]) -> float:
    """
    Chronotype index: mean sleep midpoint deviation from 02:00 (in hours).
    Negative = earlier (morning type), positive = later (evening type).
    Computed over 14-28 days.
    """
    if not sessions:
        return 0.0

    midpoints_h = []
    for s in sessions:
        start_h = s.start_utc.hour + s.start_utc.minute / 60
        end_h = s.end_utc.hour + s.end_utc.minute / 60
        if end_h < start_h:
            end_h += 24
        mid_h = (start_h + end_h) / 2
        # Normalize to -12..+12 range centered on 02:00 (02h)
        deviation = mid_h - 2.0
        if deviation > 12:
            deviation -= 24
        elif deviation < -12:
            deviation += 24
        midpoints_h.append(deviation)

    return round(statistics.mean(midpoints_h), 2)


# ──────────────────────────────────────────────────────────────────────────────
# Circadian stability score
# ──────────────────────────────────────────────────────────────────────────────


def compute_circadian_stability(
    sessions: list[SleepSessionDB],
    window_days: int = 7,
) -> float:
    """
    Stability score 0-1 (1 = very stable).
    Based on std dev of bedtime and wake time.
    """
    if len(sessions) < 3:
        return 1.0

    # Get last window_days sessions
    recent = sessions[-window_days:]

    # Bedtime hour (as float)
    bedtimes = []
    waketimes = []
    for s in recent:
        bed_h = s.start_utc.hour + s.start_utc.minute / 60
        wake_h = s.end_utc.hour + s.end_utc.minute / 60
        bedtimes.append(bed_h)
        waketimes.append(wake_h)

    if len(bedtimes) < 2:
        return 1.0

    bed_std = statistics.stdev(bedtimes)
    wake_std = statistics.stdev(waketimes)
    avg_std = (bed_std + wake_std) / 2

    # std dev of 0h = 1.0 stability, std dev of 3h = 0 stability
    stability = max(0.0, 1.0 - avg_std / 3.0)
    return round(stability, 3)


# ──────────────────────────────────────────────────────────────────────────────
# Sleep latency average
# ──────────────────────────────────────────────────────────────────────────────


def compute_sleep_latency_avg(sessions: list[SleepSessionDB]) -> float:
    """
    14-day moving average of time awake before first sleep stage.
    Approximated as time_awake_before_sleep_min when stages available,
    otherwise falls back to 14 min default.
    """
    latencies = []
    for s in sessions:
        if s.stage_data_available and s.awake_min > 0:
            # First awake segment as proxy
            latencies.append(min(60, s.awake_min))

    if not latencies:
        return 14.0
    return round(statistics.mean(latencies[-14:]), 1)


# ──────────────────────────────────────────────────────────────────────────────
# Adaptive routine buffer
# ──────────────────────────────────────────────────────────────────────────────


def compute_adaptive_routine_buffer(
    base_buffer_min: int,
    sleep_latency_avg: float,
    delayed_onset_days: int,  # days in last 7 where onset was >30 min late
    late_exercise_today: bool,
    evening_hr_elevation: float,  # bpm above resting
) -> int:
    """
    Dynamically adjust routine buffer (wind-down time).
    Base + latency adjustment + penalties.
    """
    buffer = base_buffer_min

    # Adjust for personal latency (add extra buffer if slow to fall asleep)
    if sleep_latency_avg > 20:
        buffer += int((sleep_latency_avg - 14) * 0.5)

    # More wind-down if frequently delayed onset
    if delayed_onset_days >= 3:
        buffer += 15
    elif delayed_onset_days >= 1:
        buffer += 8

    # Late exercise adds arousal
    if late_exercise_today:
        buffer += 20

    # Evening HR elevation (sympathetic activation)
    if evening_hr_elevation > 10:
        buffer += 15
    elif evening_hr_elevation > 5:
        buffer += 8

    # Clamp to 45-120 min
    return max(45, min(120, buffer))


# ──────────────────────────────────────────────────────────────────────────────
# Weekly update
# ──────────────────────────────────────────────────────────────────────────────


async def update_adaptive_params_weekly(
    user_id: int,
    sessions: list[SleepSessionDB],
    metrics: list[DailyMetrics],
) -> AdaptiveParamsDB:
    """
    Recompute adaptive parameters from recent data and persist.
    Called every Sunday or after 7+ new sessions.
    """
    from . import repository as repo

    params = await repo.get_adaptive_params(user_id)

    if len(sessions) >= 3:
        # Update cycle length
        new_cycle = estimate_cycle_length_from_stages(sessions)
        # Weighted average: 70% old, 30% new
        params.personal_cycle_length_min = round(
            params.personal_cycle_length_min * 0.7 + new_cycle * 0.3, 1
        )

        # Update chronotype
        params.chronotype_index = compute_chronotype_index(sessions)

        # Update stability
        params.circadian_stability_score = compute_circadian_stability(sessions)

        # Update latency
        params.personal_sleep_latency_avg_min = compute_sleep_latency_avg(sessions)

        params.last_updated = datetime.utcnow()

        await repo.update_adaptive_params(
            user_id,
            personal_cycle_length_min=params.personal_cycle_length_min,
            chronotype_index=params.chronotype_index,
            circadian_stability_score=params.circadian_stability_score,
            personal_sleep_latency_avg_min=params.personal_sleep_latency_avg_min,
            last_updated=params.last_updated.isoformat(),
        )
        logger.info(
            "Updated adaptive params for user %d: cycle=%.1f, chrono=%.2f, stability=%.3f, latency=%.1f",
            user_id,
            params.personal_cycle_length_min,
            params.chronotype_index,
            params.circadian_stability_score,
            params.personal_sleep_latency_avg_min,
        )

    return params


# ──────────────────────────────────────────────────────────────────────────────
# Phase estimation for wake-friendly timing
# ──────────────────────────────────────────────────────────────────────────────


def estimate_sleep_phase_at_wake(
    sleep_onset: datetime,
    wake_time: datetime,
    cycle_length_min: float = 90.0,
) -> tuple[str, float]:
    """
    Estimate which phase user would be in at wake_time.
    Returns (phase_name, minutes_into_phase).
    Phases: light → deep → light → REM (per cycle).
    """
    total_min = (wake_time - sleep_onset).total_seconds() / 60
    cycle_phase = total_min % cycle_length_min

    # Each cycle: 0-20% light, 20-45% deep, 45-70% light, 70-100% REM
    deep_start = cycle_length_min * 0.20
    deep_end = cycle_length_min * 0.45
    light2_end = cycle_length_min * 0.70

    if cycle_phase < deep_start:
        return "light", cycle_phase
    elif cycle_phase < deep_end:
        return "deep", cycle_phase - deep_start
    elif cycle_phase < light2_end:
        return "light", cycle_phase - deep_end
    else:
        return "rem", cycle_phase - light2_end


def find_optimal_wake_window(
    sleep_onset: datetime,
    target_wake: datetime,
    cycle_length_min: float = 90.0,
    window_min: int = 30,
) -> datetime:
    """
    Find the closest light/REM phase boundary within ±window_min of target_wake.
    Returns the optimal wake time (may be same as target if already in light/REM).
    """
    best_time = target_wake
    best_penalty = float("inf")

    for offset in range(-window_min, window_min + 1, 5):
        candidate = target_wake + timedelta(minutes=offset)
        phase, phase_min = estimate_sleep_phase_at_wake(sleep_onset, candidate, cycle_length_min)
        # Penalty: prefer light or REM, penalize deep
        if phase == "deep":
            penalty = 100 + phase_min
        elif phase == "light":
            penalty = phase_min * 0.5
        else:  # REM
            penalty = phase_min * 0.3
        if penalty < best_penalty:
            best_penalty = penalty
            best_time = candidate

    return best_time
