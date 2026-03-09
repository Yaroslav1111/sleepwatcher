"""Sleep cycle planner – deterministic, uses personal adaptive params."""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from .adaptive_model import compute_adaptive_routine_buffer, find_optimal_wake_window
from .config import get_settings
from .models import AdaptiveParamsDB, DailyMetrics, Plan
from .utils_time import hhmm_today_local, local_tz, now_local

logger = logging.getLogger(__name__)
settings = get_settings()

# Allowed cycle options (hours)
CYCLE_OPTIONS_H = [4.5, 6.0, 7.5, 9.0]
MAX_DAILY_SHIFT_MIN = 30
EMERGENCY_MIN_SLEEP_H = 4.5


def _parse_hhmm(hhmm: str, base_date: date | None = None) -> datetime:
    """Parse HH:MM into timezone-aware datetime (today or base_date in local tz)."""
    h, m = hhmm.split(":")
    d = base_date or now_local().date()
    return datetime.combine(d, time(int(h), int(m)), tzinfo=local_tz())


def _to_hhmm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def _pick_cycles(
    available_sleep_min: float,
    cycle_length_min: float,
    battery_score: float,
    acute_debt: float,
) -> tuple[int, float]:
    """
    Pick optimal cycle count.
    Returns (cycle_count, total_sleep_min).
    """
    target_options = [(round(h * 60 / cycle_length_min), h * 60) for h in CYCLE_OPTIONS_H]

    best_cycles = 5
    best_total = cycle_length_min * 5

    for n_cycles, total_min in sorted(target_options, key=lambda x: -x[1]):
        if total_min <= available_sleep_min:
            best_cycles = n_cycles
            best_total = total_min
            break

    # Recovery mode: if battery < 50 or acute debt > 90 min, prefer longer
    if battery_score < 50 or acute_debt > 90:
        for n_cycles, total_min in sorted(target_options, key=lambda x: -x[1]):
            if total_min <= available_sleep_min:
                best_cycles = n_cycles
                best_total = total_min
                break

    return best_cycles, best_total


def compute_sleep_plan(
    user_id: int,
    wake_time_hhmm: str,
    routine_buffer_min: int,
    metrics: Optional[DailyMetrics],
    adaptive: Optional[AdaptiveParamsDB],
    constraints: Optional[dict] = None,
    plan_date: Optional[date] = None,
) -> Plan:
    """
    Main planner.
    1. Get target wake time
    2. Compute sleep onset working backwards from wake
    3. Adjust for cycle alignment (phase-aware)
    4. Compute wind-down and in-bed times
    5. Apply constraints if any
    6. Emergency fallback if impossible
    """
    today = plan_date or now_local().date()
    tz = local_tz()

    battery = metrics.battery_score if metrics else 70.0
    acute_debt = metrics.sleep_debt_acute if metrics else 0.0
    training_load = metrics.training_load if metrics else 0.0
    sleep_pressure = metrics.sleep_pressure_estimate if metrics else 50.0
    latency_avg = adaptive.personal_sleep_latency_avg_min if adaptive else 14.0
    cycle_length = adaptive.personal_cycle_length_min if adaptive else 90.0

    # Wake time (04:00 by default)
    wake_dt = _parse_hhmm(wake_time_hhmm, today + timedelta(days=1))

    # Late exercise / HR elevation flags
    late_exercise = training_load > 80
    evening_hr_elevation = max(0.0, metrics.hr_delta if metrics else 0.0) * 2

    # Adaptive buffer
    delayed_onset_days = 0  # TODO: query from DB in dispatcher
    dyn_buffer = compute_adaptive_routine_buffer(
        base_buffer_min=routine_buffer_min,
        sleep_latency_avg=latency_avg,
        delayed_onset_days=delayed_onset_days,
        late_exercise_today=late_exercise,
        evening_hr_elevation=evening_hr_elevation,
    )

    # Target: 7.5h (5 cycles at 90 min) as baseline
    target_sleep_min = 5 * cycle_length

    # Minimum sleep: 4.5h
    min_sleep_min = EMERGENCY_MIN_SLEEP_H * 60

    # Sleep onset = wake - target_sleep - latency
    sleep_onset_dt = wake_dt - timedelta(minutes=target_sleep_min + latency_avg)

    # Apply constraints
    latest_onset_dt = sleep_onset_dt  # track constraints
    constraints_applied = ""
    is_emergency = False
    emergency_reason = ""

    if constraints:
        constraint_type = constraints.get("type")
        constraint_val = constraints.get("value")

        if constraint_type == "latest_sleep_by":
            # User must be asleep by HH:MM
            forced_onset = _parse_hhmm(str(constraint_val), today)
            if forced_onset > sleep_onset_dt:
                sleep_onset_dt = forced_onset
                constraints_applied = f"Forced onset by {constraint_val}"
                logger.info("Constraint: latest sleep by %s", constraint_val)

        elif constraint_type == "event_end_time":
            # Event ends at HH:MM, sleep after
            event_end = _parse_hhmm(str(constraint_val), today)
            grace = timedelta(minutes=30)  # 30 min to wind down after event
            forced_onset = event_end + grace
            if forced_onset > sleep_onset_dt:
                sleep_onset_dt = forced_onset
                constraints_applied = f"Event ends {constraint_val}, onset pushed"

        elif constraint_type == "travel_time":
            # Arrive home at HH:MM
            arrive_home = _parse_hhmm(str(constraint_val), today)
            forced_onset = arrive_home + timedelta(minutes=45)
            if forced_onset > sleep_onset_dt:
                sleep_onset_dt = forced_onset
                constraints_applied = f"Travel home {constraint_val}, onset pushed"

        elif constraint_type == "early_wake":
            # Earlier wake time requested
            early_wake = _parse_hhmm(str(constraint_val), today + timedelta(days=1))
            if early_wake < wake_dt:
                wake_dt = early_wake
                sleep_onset_dt = wake_dt - timedelta(minutes=target_sleep_min + latency_avg)
                constraints_applied = f"Early wake at {constraint_val}"

        elif constraint_type == "relative_min":
            # "In X minutes" → delay onset
            delay_min = int(constraint_val)
            sleep_onset_dt = now_local() + timedelta(minutes=delay_min)
            constraints_applied = f"Sleep in {delay_min} min (user request)"

    # Check if feasible (at least min sleep)
    available_min = (wake_dt - sleep_onset_dt).total_seconds() / 60 - latency_avg
    if available_min < min_sleep_min:
        is_emergency = True
        # Find best emergency option
        best_onset = wake_dt - timedelta(minutes=min_sleep_min + latency_avg)
        sleep_loss = min_sleep_min - available_min
        emergency_reason = (
            f"Only {available_min:.0f}m available (min {min_sleep_min:.0f}m). "
            f"Sleep deficit: {sleep_loss:.0f}m."
        )
        sleep_onset_dt = best_onset
        available_min = min_sleep_min

    # Phase-optimized onset: adjust ±15 min to avoid deep wake
    optimized_wake = find_optimal_wake_window(
        sleep_onset=sleep_onset_dt,
        target_wake=wake_dt,
        cycle_length_min=cycle_length,
        window_min=15,
    )
    # Recompute onset to match optimized wake with same sleep duration
    onset_adjustment = (optimized_wake - wake_dt).total_seconds() / 60
    if not is_emergency:
        sleep_onset_dt += timedelta(minutes=onset_adjustment)

    # Pick cycle count
    cycle_count, total_sleep_min = _pick_cycles(
        available_min, cycle_length, battery, acute_debt
    )

    # Wind-down start = onset - buffer
    wind_down_dt = sleep_onset_dt - timedelta(minutes=dyn_buffer)
    in_bed_dt = sleep_onset_dt - timedelta(minutes=10)

    # Pre-sleep notification = onset - 60 min (UTC)
    presleep_notify_local = wind_down_dt
    from .utils_time import local_to_utc
    presleep_notify_utc = local_to_utc(presleep_notify_local)

    return Plan(
        user_id=user_id,
        plan_date=today,
        wake_time=wake_time_hhmm,
        sleep_onset_target=_to_hhmm(sleep_onset_dt),
        wind_down_start=_to_hhmm(wind_down_dt),
        in_bed_time=_to_hhmm(in_bed_dt),
        presleep_notify_utc=presleep_notify_utc.isoformat(),
        cycle_count=cycle_count,
        cycle_length_min=cycle_length,
        total_sleep_min=int(total_sleep_min),
        is_emergency=is_emergency,
        emergency_reason=emergency_reason,
        constraints_applied=constraints_applied,
    )


# ──────────────────────────────────────────────────────────────────────────────
# Natural language constraint parser
# ──────────────────────────────────────────────────────────────────────────────

_PATTERNS: list[tuple[str, str, str]] = [
    # Russian patterns
    (r"фильм\s+(?:заканчивается|кончается)\s+в\s+(\d{1,2}[:h]\d{0,2})", "event_end_time", "ru"),
    (r"вернусь?\s+домой?\s+в\s+(\d{1,2}[:h]\d{0,2})", "travel_time", "ru"),
    (r"приеду\s+в\s+(\d{1,2}[:h]\d{0,2})", "travel_time", "ru"),
    (r"лечь?\s+спать?\s+не\s+раньше\s+(\d{1,2}[:h]\d{0,2})", "latest_sleep_by", "ru"),
    (r"встать?\s+в\s+(\d{1,2}[:h]\d{0,2})", "early_wake", "ru"),
    (r"проснуться\s+в\s+(\d{1,2}[:h]\d{0,2})", "early_wake", "ru"),
    (r"через\s+(\d+)\s+минут", "relative_min", "ru"),
    # English patterns
    (r"movie\s+ends?\s+at\s+(\d{1,2}[:h]\d{0,2})", "event_end_time", "en"),
    (r"home\s+by\s+(\d{1,2}[:h]\d{0,2})", "travel_time", "en"),
    (r"arrive\s+(?:home\s+)?(?:at\s+)?(\d{1,2}[:h]\d{0,2})", "travel_time", "en"),
    (r"wake\s+(?:up\s+)?at\s+(\d{1,2}[:h]\d{0,2})", "early_wake", "en"),
    (r"sleep\s+(?:by|at|after)\s+(\d{1,2}[:h]\d{0,2})", "latest_sleep_by", "en"),
    (r"in\s+(\d+)\s+minutes?", "relative_min", "en"),
    (r"event\s+ends?\s+at\s+(\d{1,2}[:h]\d{0,2})", "event_end_time", "en"),
]


def parse_constraints(text: str) -> Optional[dict]:
    """
    Extract time constraint from user message.
    Returns {'type': ..., 'value': ...} or None.
    """
    text_lower = text.lower()
    for pattern, constraint_type, _ in _PATTERNS:
        m = re.search(pattern, text_lower)
        if m:
            raw_val = m.group(1)
            if constraint_type == "relative_min":
                return {"type": constraint_type, "value": int(raw_val)}
            else:
                # Normalize time string
                raw_val = raw_val.replace("h", ":").strip()
                if ":" not in raw_val:
                    raw_val = f"{raw_val}:00"
                parts = raw_val.split(":")
                if len(parts) == 2:
                    h_str = parts[0].zfill(2)
                    m_str = (parts[1] or "0").zfill(2)
                    return {"type": constraint_type, "value": f"{h_str}:{m_str}"}
    return None
