"""Pydantic models for all data structures used across the application."""
from __future__ import annotations

from datetime import date, datetime, time
from typing import Optional

from pydantic import BaseModel, Field


# ── Raw Google Fit models ──────────────────────────────────────────────────────


class FitSleepStage(BaseModel):
    start_ns: int
    end_ns: int
    stage: int  # 1=awake, 2=sleep, 3=out-of-bed, 4=light, 5=deep, 6=REM


class FitSleepSession(BaseModel):
    session_id: str
    name: str
    start_ms: int
    end_ms: int
    stages: list[FitSleepStage] = Field(default_factory=list)
    source_name: str = ""
    source_priority: int = 0


class FitActivityPoint(BaseModel):
    start_ms: int
    end_ms: int
    value: float
    data_type: str  # "steps", "heart_rate", "calories"


class FitWorkout(BaseModel):
    start_ms: int
    end_ms: int
    activity_type: int
    calories: float = 0.0
    steps: int = 0


# ── Processed / stored models ─────────────────────────────────────────────────


class SleepSessionDB(BaseModel):
    user_id: int
    session_date: date
    source_name: str
    source_priority: int
    start_utc: datetime
    end_utc: datetime
    duration_min: int
    deep_min: int = 0
    rem_min: int = 0
    light_min: int = 0
    awake_min: int = 0
    stage_data_available: bool = False
    fragmentation_score: float = 0.0
    data_hash: str = ""


class DailyMetrics(BaseModel):
    user_id: int
    metric_date: date
    # Sleep basics
    sleep_duration_min: int = 0
    deep_min: int = 0
    rem_min: int = 0
    light_min: int = 0
    awake_min: int = 0
    sleep_efficiency: float = 0.0
    sleep_midpoint_time: Optional[str] = None       # HH:MM local
    # Advanced stage metrics
    sleep_stage_balance_score: float = 0.0
    deep_sleep_first_half_ratio: float = 0.0
    rem_last_third_ratio: float = 0.0
    late_night_fragmentation_score: float = 0.0
    # HR
    resting_hr: float = 0.0
    min_hr: float = 0.0
    hr_delta: float = 0.0
    hr_variability_proxy: float = 0.0
    # Activity
    steps_today: int = 0
    steps_7d_avg: float = 0.0
    training_load: float = 0.0
    # Stress & pressure
    stress_proxy: float = 0.0
    sleep_pressure_estimate: float = 0.0
    # Risk proxies
    evening_light_risk: float = 0.0
    temperature_risk_proxy: float = 0.0
    # Composite scores
    battery_score: float = 0.0
    fragmentation_score: float = 0.0
    # Sleep debt
    sleep_debt_acute: float = 0.0
    sleep_debt_chronic: float = 0.0
    # Adherence
    adherence_minutes: int = 0
    # Timing
    time_awake_before_sleep_min: int = 0
    time_awake_after_wake_min: int = 0


class BatterySubscores(BaseModel):
    duration_adequacy: float = 0.0
    sleep_efficiency: float = 0.0
    stage_quality: float = 0.0
    fragmentation: float = 0.0
    hr_delta: float = 0.0
    acute_debt: float = 0.0
    chronic_debt: float = 0.0
    circadian_alignment: float = 0.0
    stability_trend: float = 0.0
    training_load_interaction: float = 0.0
    sleep_pressure_match: float = 0.0
    total: float = 0.0


class AdaptiveParamsDB(BaseModel):
    user_id: int
    personal_sleep_latency_avg_min: float = 14.0
    personal_cycle_length_min: float = 90.0
    chronotype_index: float = 0.0          # negative = early, positive = late
    circadian_stability_score: float = 1.0 # 0-1 (1=very stable)
    last_updated: Optional[datetime] = None


class Plan(BaseModel):
    user_id: int
    plan_date: date
    wake_time: str = "04:00"
    sleep_onset_target: str = "20:30"
    wind_down_start: str = "19:30"
    in_bed_time: str = "20:20"
    presleep_notify_utc: Optional[str] = None   # ISO datetime string
    cycle_count: int = 5
    cycle_length_min: float = 90.0
    total_sleep_min: int = 450
    is_emergency: bool = False
    emergency_reason: str = ""
    constraints_applied: str = ""


class UserProfile(BaseModel):
    user_id: int
    default_wake_time: str = "04:00"
    routine_buffer_min: int = 60
    timezone: str = "Europe/Amsterdam"
    preferences: dict = Field(default_factory=dict)
    llm_provider: str = "openai"


class WeeklySnapshot(BaseModel):
    user_id: int
    snapshot_date: date
    avg_battery: float = 0.0
    avg_sleep_duration_min: float = 0.0
    avg_steps: float = 0.0
    avg_stress: float = 0.0
    chronotype_drift_min: float = 0.0
    stability_score: float = 0.0
    sleep_pressure_quality: float = 0.0
    battery_slope: float = 0.0


# ── Telegram message schemas ──────────────────────────────────────────────────


class MorningSummary(BaseModel):
    headline: str
    sleep_duration_str: str
    deep_min: int
    rem_min: int
    battery_score: float
    battery_label: str
    hr_delta: float
    steps_today: int
    insights: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    wind_down_suggestion: str = ""


class EveningPlan(BaseModel):
    headline: str
    battery_score: float
    stress_proxy: float
    steps_today: int
    avg_hr: float
    training_load: float
    wake_time: str
    sleep_onset_target: str
    wind_down_start: str
    in_bed_time: str
    cycle_count: int
    total_sleep_min: int
    is_emergency: bool
    emergency_reason: str
    checklist: list[str] = Field(default_factory=list)
    late_rule: str = ""
    presleep_notify_local: str = ""


class ReplanResponse(BaseModel):
    headline: str
    new_onset: str
    new_wind_down: str
    new_in_bed: str
    is_emergency: bool
    emergency_reason: str
    best_case: str = ""
    delayed_case: str = ""
    constraint_parsed: str = ""


class ChatReply(BaseModel):
    text: str
    plan_update: Optional[dict] = None
    preference_update: Optional[dict] = None


class InsightResult(BaseModel):
    relation: str
    effect_size: float
    sample_size: int
    confidence: str        # "low" | "medium" | "high"
    stability: str         # "stable" | "unstable"
    window_days: int
    lag_days: int = 0
    description: str = ""


class WeeklyReport(BaseModel):
    chronotype_drift_min: float
    stability_trend: str
    sleep_pressure_quality: str
    battery_trend_slope: float
    top_changes: list[str] = Field(default_factory=list)
    experimental_recommendation: str = ""
    narrative: str = ""
