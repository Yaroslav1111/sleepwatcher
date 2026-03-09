"""Async SQLite repository – all DB operations in one place."""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Any, AsyncIterator, Optional

import aiosqlite

from .config import get_settings
from .models import (
    AdaptiveParamsDB,
    BatterySubscores,
    DailyMetrics,
    Plan,
    SleepSessionDB,
    UserProfile,
    WeeklySnapshot,
)

logger = logging.getLogger(__name__)
settings = get_settings()

# ──────────────────────────────────────────────────────────────────────────────
# Schema DDL
# ──────────────────────────────────────────────────────────────────────────────

_DDL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS users (
    user_id     INTEGER PRIMARY KEY,
    username    TEXT,
    first_name  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS profile (
    user_id              INTEGER PRIMARY KEY REFERENCES users(user_id),
    default_wake_time    TEXT NOT NULL DEFAULT '04:00',
    routine_buffer_min   INTEGER NOT NULL DEFAULT 60,
    timezone             TEXT NOT NULL DEFAULT 'Europe/Amsterdam',
    preferences          TEXT NOT NULL DEFAULT '{}',
    llm_provider         TEXT NOT NULL DEFAULT 'openai',
    google_access_token  TEXT,
    google_refresh_token TEXT,
    google_token_expiry  TEXT,
    updated_at           TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sleep_sessions (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id              INTEGER NOT NULL REFERENCES users(user_id),
    session_date         TEXT NOT NULL,
    source_name          TEXT NOT NULL DEFAULT '',
    source_priority      INTEGER NOT NULL DEFAULT 0,
    start_utc            TEXT NOT NULL,
    end_utc              TEXT NOT NULL,
    duration_min         INTEGER NOT NULL DEFAULT 0,
    deep_min             INTEGER NOT NULL DEFAULT 0,
    rem_min              INTEGER NOT NULL DEFAULT 0,
    light_min            INTEGER NOT NULL DEFAULT 0,
    awake_min            INTEGER NOT NULL DEFAULT 0,
    stage_data_available INTEGER NOT NULL DEFAULT 0,
    fragmentation_score  REAL NOT NULL DEFAULT 0.0,
    data_hash            TEXT NOT NULL DEFAULT '',
    created_at           TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, session_date, source_name)
);
CREATE INDEX IF NOT EXISTS idx_sleep_user_date ON sleep_sessions(user_id, session_date);

CREATE TABLE IF NOT EXISTS daily_metrics (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id                     INTEGER NOT NULL REFERENCES users(user_id),
    metric_date                 TEXT NOT NULL,
    sleep_duration_min          INTEGER NOT NULL DEFAULT 0,
    deep_min                    INTEGER NOT NULL DEFAULT 0,
    rem_min                     INTEGER NOT NULL DEFAULT 0,
    light_min                   INTEGER NOT NULL DEFAULT 0,
    awake_min                   INTEGER NOT NULL DEFAULT 0,
    sleep_efficiency            REAL NOT NULL DEFAULT 0.0,
    sleep_midpoint_time         TEXT,
    sleep_stage_balance_score   REAL NOT NULL DEFAULT 0.0,
    deep_sleep_first_half_ratio REAL NOT NULL DEFAULT 0.0,
    rem_last_third_ratio        REAL NOT NULL DEFAULT 0.0,
    late_night_fragmentation_score REAL NOT NULL DEFAULT 0.0,
    resting_hr                  REAL NOT NULL DEFAULT 0.0,
    min_hr                      REAL NOT NULL DEFAULT 0.0,
    hr_delta                    REAL NOT NULL DEFAULT 0.0,
    hr_variability_proxy        REAL NOT NULL DEFAULT 0.0,
    steps_today                 INTEGER NOT NULL DEFAULT 0,
    steps_7d_avg                REAL NOT NULL DEFAULT 0.0,
    training_load               REAL NOT NULL DEFAULT 0.0,
    stress_proxy                REAL NOT NULL DEFAULT 0.0,
    sleep_pressure_estimate     REAL NOT NULL DEFAULT 0.0,
    evening_light_risk          REAL NOT NULL DEFAULT 0.0,
    temperature_risk_proxy      REAL NOT NULL DEFAULT 0.0,
    battery_score               REAL NOT NULL DEFAULT 0.0,
    fragmentation_score         REAL NOT NULL DEFAULT 0.0,
    sleep_debt_acute            REAL NOT NULL DEFAULT 0.0,
    sleep_debt_chronic          REAL NOT NULL DEFAULT 0.0,
    adherence_minutes           INTEGER NOT NULL DEFAULT 0,
    time_awake_before_sleep_min INTEGER NOT NULL DEFAULT 0,
    time_awake_after_wake_min   INTEGER NOT NULL DEFAULT 0,
    created_at                  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, metric_date)
);
CREATE INDEX IF NOT EXISTS idx_metrics_user_date ON daily_metrics(user_id, metric_date);

CREATE TABLE IF NOT EXISTS battery_subscores (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id                INTEGER NOT NULL REFERENCES users(user_id),
    metric_date            TEXT NOT NULL,
    duration_adequacy      REAL NOT NULL DEFAULT 0.0,
    sleep_efficiency       REAL NOT NULL DEFAULT 0.0,
    stage_quality          REAL NOT NULL DEFAULT 0.0,
    fragmentation          REAL NOT NULL DEFAULT 0.0,
    hr_delta               REAL NOT NULL DEFAULT 0.0,
    acute_debt             REAL NOT NULL DEFAULT 0.0,
    chronic_debt           REAL NOT NULL DEFAULT 0.0,
    circadian_alignment    REAL NOT NULL DEFAULT 0.0,
    stability_trend        REAL NOT NULL DEFAULT 0.0,
    training_load_interaction REAL NOT NULL DEFAULT 0.0,
    sleep_pressure_match   REAL NOT NULL DEFAULT 0.0,
    total                  REAL NOT NULL DEFAULT 0.0,
    UNIQUE(user_id, metric_date)
);
CREATE INDEX IF NOT EXISTS idx_subscores_user_date ON battery_subscores(user_id, metric_date);

CREATE TABLE IF NOT EXISTS plans (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id              INTEGER NOT NULL REFERENCES users(user_id),
    plan_date            TEXT NOT NULL,
    wake_time            TEXT NOT NULL DEFAULT '04:00',
    sleep_onset_target   TEXT NOT NULL DEFAULT '20:30',
    wind_down_start      TEXT NOT NULL DEFAULT '19:30',
    in_bed_time          TEXT NOT NULL DEFAULT '20:20',
    presleep_notify_utc  TEXT,
    cycle_count          INTEGER NOT NULL DEFAULT 5,
    cycle_length_min     REAL NOT NULL DEFAULT 90.0,
    total_sleep_min      INTEGER NOT NULL DEFAULT 450,
    is_emergency         INTEGER NOT NULL DEFAULT 0,
    emergency_reason     TEXT NOT NULL DEFAULT '',
    constraints_applied  TEXT NOT NULL DEFAULT '',
    created_at           TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, plan_date)
);
CREATE INDEX IF NOT EXISTS idx_plans_user_date ON plans(user_id, plan_date);

CREATE TABLE IF NOT EXISTS adaptive_params (
    user_id                        INTEGER PRIMARY KEY REFERENCES users(user_id),
    personal_sleep_latency_avg_min REAL NOT NULL DEFAULT 14.0,
    personal_cycle_length_min      REAL NOT NULL DEFAULT 90.0,
    chronotype_index               REAL NOT NULL DEFAULT 0.0,
    circadian_stability_score      REAL NOT NULL DEFAULT 1.0,
    last_updated                   TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(user_id),
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(user_id, created_at);

CREATE TABLE IF NOT EXISTS memory_summaries (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(user_id),
    summary_date TEXT NOT NULL,
    summary_text TEXT NOT NULL,
    tags         TEXT NOT NULL DEFAULT '[]',
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, summary_date)
);

CREATE TABLE IF NOT EXISTS send_state (
    user_id       INTEGER PRIMARY KEY REFERENCES users(user_id),
    state_date    TEXT NOT NULL,
    morning_sent  INTEGER NOT NULL DEFAULT 0,
    evening_sent  INTEGER NOT NULL DEFAULT 0,
    presleep_sent INTEGER NOT NULL DEFAULT 0,
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS weekly_snapshots (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id                INTEGER NOT NULL REFERENCES users(user_id),
    snapshot_date          TEXT NOT NULL,
    avg_battery            REAL NOT NULL DEFAULT 0.0,
    avg_sleep_duration_min REAL NOT NULL DEFAULT 0.0,
    avg_steps              REAL NOT NULL DEFAULT 0.0,
    avg_stress             REAL NOT NULL DEFAULT 0.0,
    chronotype_drift_min   REAL NOT NULL DEFAULT 0.0,
    stability_score        REAL NOT NULL DEFAULT 0.0,
    sleep_pressure_quality REAL NOT NULL DEFAULT 0.0,
    battery_slope          REAL NOT NULL DEFAULT 0.0,
    created_at             TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, snapshot_date)
);
"""


# ──────────────────────────────────────────────────────────────────────────────
# Connection helper
# ──────────────────────────────────────────────────────────────────────────────


@asynccontextmanager
async def _db() -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(settings.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        await conn.executescript("PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;")
        yield conn


async def init_db() -> None:
    """Create all tables and indices."""
    async with aiosqlite.connect(settings.db_path) as conn:
        await conn.executescript(_DDL)
        await conn.commit()
    logger.info("Database initialised at %s", settings.db_path)


# ──────────────────────────────────────────────────────────────────────────────
# Users
# ──────────────────────────────────────────────────────────────────────────────


async def upsert_user(user_id: int, username: str = "", first_name: str = "") -> None:
    async with _db() as conn:
        await conn.execute(
            """INSERT INTO users(user_id, username, first_name)
               VALUES(?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,
               first_name=excluded.first_name""",
            (user_id, username, first_name),
        )
        await conn.execute(
            "INSERT OR IGNORE INTO profile(user_id) VALUES(?)", (user_id,)
        )
        await conn.execute(
            "INSERT OR IGNORE INTO adaptive_params(user_id) VALUES(?)", (user_id,)
        )
        await conn.execute(
            """INSERT OR IGNORE INTO send_state(user_id, state_date)
               VALUES(?, date('now'))""",
            (user_id,),
        )
        await conn.commit()


async def get_all_user_ids() -> list[int]:
    async with _db() as conn:
        cur = await conn.execute("SELECT user_id FROM users")
        rows = await cur.fetchall()
        return [r["user_id"] for r in rows]


# ──────────────────────────────────────────────────────────────────────────────
# Profile
# ──────────────────────────────────────────────────────────────────────────────


async def get_profile(user_id: int) -> UserProfile:
    async with _db() as conn:
        cur = await conn.execute("SELECT * FROM profile WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        if not row:
            return UserProfile(user_id=user_id)
        prefs = json.loads(row["preferences"] or "{}")
        return UserProfile(
            user_id=user_id,
            default_wake_time=row["default_wake_time"],
            routine_buffer_min=row["routine_buffer_min"],
            timezone=row["timezone"],
            preferences=prefs,
            llm_provider=row["llm_provider"],
        )


async def update_profile(user_id: int, **kwargs: Any) -> None:
    if not kwargs:
        return
    allowed = {
        "default_wake_time", "routine_buffer_min", "timezone", "preferences", "llm_provider",
        "google_access_token", "google_refresh_token", "google_token_expiry",
    }
    fields = {k: v for k, v in kwargs.items() if k in allowed}
    if "preferences" in fields and isinstance(fields["preferences"], dict):
        fields["preferences"] = json.dumps(fields["preferences"])
    set_clause = ", ".join(f"{k}=?" for k in fields)
    async with _db() as conn:
        await conn.execute(
            f"UPDATE profile SET {set_clause}, updated_at=datetime('now') WHERE user_id=?",
            (*fields.values(), user_id),
        )
        await conn.commit()


async def get_google_tokens(user_id: int) -> dict[str, str]:
    async with _db() as conn:
        cur = await conn.execute(
            "SELECT google_access_token, google_refresh_token, google_token_expiry FROM profile WHERE user_id=?",
            (user_id,),
        )
        row = await cur.fetchone()
        if not row:
            return {}
        return {
            "access_token": row["google_access_token"] or "",
            "refresh_token": row["google_refresh_token"] or "",
            "token_expiry": row["google_token_expiry"] or "",
        }


# ──────────────────────────────────────────────────────────────────────────────
# Sleep sessions
# ──────────────────────────────────────────────────────────────────────────────


async def upsert_sleep_session(s: SleepSessionDB) -> None:
    async with _db() as conn:
        await conn.execute(
            """INSERT INTO sleep_sessions(
                user_id, session_date, source_name, source_priority,
                start_utc, end_utc, duration_min, deep_min, rem_min,
                light_min, awake_min, stage_data_available, fragmentation_score, data_hash
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(user_id, session_date, source_name) DO UPDATE SET
                source_priority=excluded.source_priority,
                start_utc=excluded.start_utc, end_utc=excluded.end_utc,
                duration_min=excluded.duration_min, deep_min=excluded.deep_min,
                rem_min=excluded.rem_min, light_min=excluded.light_min,
                awake_min=excluded.awake_min,
                stage_data_available=excluded.stage_data_available,
                fragmentation_score=excluded.fragmentation_score,
                data_hash=excluded.data_hash""",
            (
                s.user_id, str(s.session_date), s.source_name, s.source_priority,
                s.start_utc.isoformat(), s.end_utc.isoformat(), s.duration_min,
                s.deep_min, s.rem_min, s.light_min, s.awake_min,
                int(s.stage_data_available), s.fragmentation_score, s.data_hash,
            ),
        )
        await conn.commit()


async def get_sleep_session(user_id: int, session_date: date) -> Optional[SleepSessionDB]:
    async with _db() as conn:
        cur = await conn.execute(
            """SELECT * FROM sleep_sessions
               WHERE user_id=? AND session_date=?
               ORDER BY source_priority DESC LIMIT 1""",
            (user_id, str(session_date)),
        )
        row = await cur.fetchone()
        if not row:
            return None
        return _row_to_sleep(row)


async def get_sleep_sessions(user_id: int, days: int = 14) -> list[SleepSessionDB]:
    since = (date.today() - timedelta(days=days)).isoformat()
    async with _db() as conn:
        cur = await conn.execute(
            """SELECT * FROM sleep_sessions
               WHERE user_id=? AND session_date >= ?
               ORDER BY session_date ASC, source_priority DESC""",
            (user_id, since),
        )
        rows = await cur.fetchall()
        seen: dict[str, SleepSessionDB] = {}
        for r in rows:
            d = r["session_date"]
            if d not in seen or r["source_priority"] >= seen[d].source_priority:
                seen[d] = _row_to_sleep(r)
        return list(seen.values())


def _row_to_sleep(row: aiosqlite.Row) -> SleepSessionDB:
    return SleepSessionDB(
        user_id=row["user_id"],
        session_date=date.fromisoformat(row["session_date"]),
        source_name=row["source_name"],
        source_priority=row["source_priority"],
        start_utc=datetime.fromisoformat(row["start_utc"]),
        end_utc=datetime.fromisoformat(row["end_utc"]),
        duration_min=row["duration_min"],
        deep_min=row["deep_min"],
        rem_min=row["rem_min"],
        light_min=row["light_min"],
        awake_min=row["awake_min"],
        stage_data_available=bool(row["stage_data_available"]),
        fragmentation_score=row["fragmentation_score"],
        data_hash=row["data_hash"],
    )


# ──────────────────────────────────────────────────────────────────────────────
# Daily metrics
# ──────────────────────────────────────────────────────────────────────────────


async def upsert_daily_metrics(m: DailyMetrics) -> None:
    async with _db() as conn:
        await conn.execute(
            """INSERT INTO daily_metrics(
                user_id, metric_date, sleep_duration_min, deep_min, rem_min,
                light_min, awake_min, sleep_efficiency, sleep_midpoint_time,
                sleep_stage_balance_score, deep_sleep_first_half_ratio,
                rem_last_third_ratio, late_night_fragmentation_score,
                resting_hr, min_hr, hr_delta, hr_variability_proxy,
                steps_today, steps_7d_avg, training_load, stress_proxy,
                sleep_pressure_estimate, evening_light_risk, temperature_risk_proxy,
                battery_score, fragmentation_score, sleep_debt_acute, sleep_debt_chronic,
                adherence_minutes, time_awake_before_sleep_min, time_awake_after_wake_min
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(user_id, metric_date) DO UPDATE SET
                sleep_duration_min=excluded.sleep_duration_min,
                deep_min=excluded.deep_min, rem_min=excluded.rem_min,
                light_min=excluded.light_min, awake_min=excluded.awake_min,
                sleep_efficiency=excluded.sleep_efficiency,
                sleep_midpoint_time=excluded.sleep_midpoint_time,
                sleep_stage_balance_score=excluded.sleep_stage_balance_score,
                deep_sleep_first_half_ratio=excluded.deep_sleep_first_half_ratio,
                rem_last_third_ratio=excluded.rem_last_third_ratio,
                late_night_fragmentation_score=excluded.late_night_fragmentation_score,
                resting_hr=excluded.resting_hr, min_hr=excluded.min_hr,
                hr_delta=excluded.hr_delta,
                hr_variability_proxy=excluded.hr_variability_proxy,
                steps_today=excluded.steps_today, steps_7d_avg=excluded.steps_7d_avg,
                training_load=excluded.training_load, stress_proxy=excluded.stress_proxy,
                sleep_pressure_estimate=excluded.sleep_pressure_estimate,
                evening_light_risk=excluded.evening_light_risk,
                temperature_risk_proxy=excluded.temperature_risk_proxy,
                battery_score=excluded.battery_score,
                fragmentation_score=excluded.fragmentation_score,
                sleep_debt_acute=excluded.sleep_debt_acute,
                sleep_debt_chronic=excluded.sleep_debt_chronic,
                adherence_minutes=excluded.adherence_minutes,
                time_awake_before_sleep_min=excluded.time_awake_before_sleep_min,
                time_awake_after_wake_min=excluded.time_awake_after_wake_min""",
            (
                m.user_id, str(m.metric_date), m.sleep_duration_min, m.deep_min, m.rem_min,
                m.light_min, m.awake_min, m.sleep_efficiency, m.sleep_midpoint_time,
                m.sleep_stage_balance_score, m.deep_sleep_first_half_ratio,
                m.rem_last_third_ratio, m.late_night_fragmentation_score,
                m.resting_hr, m.min_hr, m.hr_delta, m.hr_variability_proxy,
                m.steps_today, m.steps_7d_avg, m.training_load, m.stress_proxy,
                m.sleep_pressure_estimate, m.evening_light_risk, m.temperature_risk_proxy,
                m.battery_score, m.fragmentation_score, m.sleep_debt_acute, m.sleep_debt_chronic,
                m.adherence_minutes, m.time_awake_before_sleep_min, m.time_awake_after_wake_min,
            ),
        )
        await conn.commit()


async def get_daily_metrics(user_id: int, metric_date: date) -> Optional[DailyMetrics]:
    async with _db() as conn:
        cur = await conn.execute(
            "SELECT * FROM daily_metrics WHERE user_id=? AND metric_date=?",
            (user_id, str(metric_date)),
        )
        row = await cur.fetchone()
        if not row:
            return None
        return _row_to_metrics(row)


async def get_recent_metrics(user_id: int, days: int = 14) -> list[DailyMetrics]:
    since = (date.today() - timedelta(days=days)).isoformat()
    async with _db() as conn:
        cur = await conn.execute(
            "SELECT * FROM daily_metrics WHERE user_id=? AND metric_date >= ? ORDER BY metric_date ASC",
            (user_id, since),
        )
        rows = await cur.fetchall()
        return [_row_to_metrics(r) for r in rows]


def _row_to_metrics(row: aiosqlite.Row) -> DailyMetrics:
    return DailyMetrics(
        user_id=row["user_id"],
        metric_date=date.fromisoformat(row["metric_date"]),
        sleep_duration_min=row["sleep_duration_min"],
        deep_min=row["deep_min"],
        rem_min=row["rem_min"],
        light_min=row["light_min"],
        awake_min=row["awake_min"],
        sleep_efficiency=row["sleep_efficiency"],
        sleep_midpoint_time=row["sleep_midpoint_time"],
        sleep_stage_balance_score=row["sleep_stage_balance_score"],
        deep_sleep_first_half_ratio=row["deep_sleep_first_half_ratio"],
        rem_last_third_ratio=row["rem_last_third_ratio"],
        late_night_fragmentation_score=row["late_night_fragmentation_score"],
        resting_hr=row["resting_hr"],
        min_hr=row["min_hr"],
        hr_delta=row["hr_delta"],
        hr_variability_proxy=row["hr_variability_proxy"],
        steps_today=row["steps_today"],
        steps_7d_avg=row["steps_7d_avg"],
        training_load=row["training_load"],
        stress_proxy=row["stress_proxy"],
        sleep_pressure_estimate=row["sleep_pressure_estimate"],
        evening_light_risk=row["evening_light_risk"],
        temperature_risk_proxy=row["temperature_risk_proxy"],
        battery_score=row["battery_score"],
        fragmentation_score=row["fragmentation_score"],
        sleep_debt_acute=row["sleep_debt_acute"],
        sleep_debt_chronic=row["sleep_debt_chronic"],
        adherence_minutes=row["adherence_minutes"],
        time_awake_before_sleep_min=row["time_awake_before_sleep_min"],
        time_awake_after_wake_min=row["time_awake_after_wake_min"],
    )


# ──────────────────────────────────────────────────────────────────────────────
# Battery subscores
# ──────────────────────────────────────────────────────────────────────────────


async def upsert_battery_subscores(user_id: int, d: date, sub: BatterySubscores) -> None:
    async with _db() as conn:
        await conn.execute(
            """INSERT INTO battery_subscores(
                user_id, metric_date, duration_adequacy, sleep_efficiency,
                stage_quality, fragmentation, hr_delta, acute_debt, chronic_debt,
                circadian_alignment, stability_trend, training_load_interaction,
                sleep_pressure_match, total
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(user_id, metric_date) DO UPDATE SET
                duration_adequacy=excluded.duration_adequacy,
                sleep_efficiency=excluded.sleep_efficiency,
                stage_quality=excluded.stage_quality,
                fragmentation=excluded.fragmentation,
                hr_delta=excluded.hr_delta, acute_debt=excluded.acute_debt,
                chronic_debt=excluded.chronic_debt,
                circadian_alignment=excluded.circadian_alignment,
                stability_trend=excluded.stability_trend,
                training_load_interaction=excluded.training_load_interaction,
                sleep_pressure_match=excluded.sleep_pressure_match,
                total=excluded.total""",
            (
                user_id, str(d), sub.duration_adequacy, sub.sleep_efficiency,
                sub.stage_quality, sub.fragmentation, sub.hr_delta, sub.acute_debt,
                sub.chronic_debt, sub.circadian_alignment, sub.stability_trend,
                sub.training_load_interaction, sub.sleep_pressure_match, sub.total,
            ),
        )
        await conn.commit()


# ──────────────────────────────────────────────────────────────────────────────
# Plans
# ──────────────────────────────────────────────────────────────────────────────


async def upsert_plan(p: Plan) -> None:
    async with _db() as conn:
        await conn.execute(
            """INSERT INTO plans(
                user_id, plan_date, wake_time, sleep_onset_target,
                wind_down_start, in_bed_time, presleep_notify_utc,
                cycle_count, cycle_length_min, total_sleep_min,
                is_emergency, emergency_reason, constraints_applied
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(user_id, plan_date) DO UPDATE SET
                wake_time=excluded.wake_time,
                sleep_onset_target=excluded.sleep_onset_target,
                wind_down_start=excluded.wind_down_start,
                in_bed_time=excluded.in_bed_time,
                presleep_notify_utc=excluded.presleep_notify_utc,
                cycle_count=excluded.cycle_count,
                cycle_length_min=excluded.cycle_length_min,
                total_sleep_min=excluded.total_sleep_min,
                is_emergency=excluded.is_emergency,
                emergency_reason=excluded.emergency_reason,
                constraints_applied=excluded.constraints_applied,
                created_at=datetime('now')""",
            (
                p.user_id, str(p.plan_date), p.wake_time, p.sleep_onset_target,
                p.wind_down_start, p.in_bed_time, p.presleep_notify_utc,
                p.cycle_count, p.cycle_length_min, p.total_sleep_min,
                int(p.is_emergency), p.emergency_reason, p.constraints_applied,
            ),
        )
        await conn.commit()


async def get_plan(user_id: int, plan_date: date) -> Optional[Plan]:
    async with _db() as conn:
        cur = await conn.execute(
            "SELECT * FROM plans WHERE user_id=? AND plan_date=? ORDER BY created_at DESC LIMIT 1",
            (user_id, str(plan_date)),
        )
        row = await cur.fetchone()
        if not row:
            return None
        return Plan(
            user_id=row["user_id"],
            plan_date=date.fromisoformat(row["plan_date"]),
            wake_time=row["wake_time"],
            sleep_onset_target=row["sleep_onset_target"],
            wind_down_start=row["wind_down_start"],
            in_bed_time=row["in_bed_time"],
            presleep_notify_utc=row["presleep_notify_utc"],
            cycle_count=row["cycle_count"],
            cycle_length_min=row["cycle_length_min"],
            total_sleep_min=row["total_sleep_min"],
            is_emergency=bool(row["is_emergency"]),
            emergency_reason=row["emergency_reason"],
            constraints_applied=row["constraints_applied"],
        )


# ──────────────────────────────────────────────────────────────────────────────
# Adaptive params
# ──────────────────────────────────────────────────────────────────────────────


async def get_adaptive_params(user_id: int) -> AdaptiveParamsDB:
    async with _db() as conn:
        cur = await conn.execute(
            "SELECT * FROM adaptive_params WHERE user_id=?", (user_id,)
        )
        row = await cur.fetchone()
        if not row:
            return AdaptiveParamsDB(user_id=user_id)
        return AdaptiveParamsDB(
            user_id=user_id,
            personal_sleep_latency_avg_min=row["personal_sleep_latency_avg_min"],
            personal_cycle_length_min=row["personal_cycle_length_min"],
            chronotype_index=row["chronotype_index"],
            circadian_stability_score=row["circadian_stability_score"],
            last_updated=datetime.fromisoformat(row["last_updated"]) if row["last_updated"] else None,
        )


async def update_adaptive_params(user_id: int, **kwargs: Any) -> None:
    fields = {k: v for k, v in kwargs.items() if k in {
        "personal_sleep_latency_avg_min", "personal_cycle_length_min",
        "chronotype_index", "circadian_stability_score", "last_updated",
    }}
    if not fields:
        return
    set_clause = ", ".join(f"{k}=?" for k in fields)
    async with _db() as conn:
        await conn.execute(
            f"UPDATE adaptive_params SET {set_clause} WHERE user_id=?",
            (*fields.values(), user_id),
        )
        await conn.commit()


# ──────────────────────────────────────────────────────────────────────────────
# Send state
# ──────────────────────────────────────────────────────────────────────────────


async def get_send_state(user_id: int, state_date: date) -> dict[str, bool]:
    async with _db() as conn:
        cur = await conn.execute(
            "SELECT * FROM send_state WHERE user_id=? AND state_date=?",
            (user_id, str(state_date)),
        )
        row = await cur.fetchone()
        if not row:
            return {"morning_sent": False, "evening_sent": False, "presleep_sent": False}
        return {
            "morning_sent": bool(row["morning_sent"]),
            "evening_sent": bool(row["evening_sent"]),
            "presleep_sent": bool(row["presleep_sent"]),
        }


async def set_send_state(user_id: int, state_date: date, **kwargs: bool) -> None:
    allowed = {"morning_sent", "evening_sent", "presleep_sent"}
    fields = {k: int(v) for k, v in kwargs.items() if k in allowed}
    if not fields:
        return
    async with _db() as conn:
        await conn.execute(
            """INSERT INTO send_state(user_id, state_date)
               VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET state_date=?""",
            (user_id, str(state_date), str(state_date)),
        )
        for k, v in fields.items():
            await conn.execute(
                f"UPDATE send_state SET {k}=?, updated_at=datetime('now') WHERE user_id=?",
                (v, user_id),
            )
        await conn.commit()


# ──────────────────────────────────────────────────────────────────────────────
# Messages / Memory
# ──────────────────────────────────────────────────────────────────────────────


async def add_message(user_id: int, role: str, content: str) -> None:
    async with _db() as conn:
        await conn.execute(
            "INSERT INTO messages(user_id, role, content) VALUES(?,?,?)",
            (user_id, role, content),
        )
        await conn.commit()


async def get_recent_messages(user_id: int, limit: int = 40) -> list[dict]:
    async with _db() as conn:
        cur = await conn.execute(
            "SELECT role, content, created_at FROM messages WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        )
        rows = await cur.fetchall()
        return [{"role": r["role"], "content": r["content"], "ts": r["created_at"]} for r in reversed(rows)]


async def get_message_count_today(user_id: int) -> int:
    async with _db() as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) as cnt FROM messages WHERE user_id=? AND date(created_at)=date('now')",
            (user_id,),
        )
        row = await cur.fetchone()
        return row["cnt"] if row else 0


async def upsert_memory_summary(user_id: int, summary_date: date, text: str, tags: list[str]) -> None:
    async with _db() as conn:
        await conn.execute(
            """INSERT INTO memory_summaries(user_id, summary_date, summary_text, tags)
               VALUES(?,?,?,?)
               ON CONFLICT(user_id, summary_date) DO UPDATE SET
                summary_text=excluded.summary_text, tags=excluded.tags""",
            (user_id, str(summary_date), text, json.dumps(tags)),
        )
        await conn.commit()


async def get_memory_summaries(user_id: int, days: int = 7) -> list[dict]:
    since = (date.today() - timedelta(days=days)).isoformat()
    async with _db() as conn:
        cur = await conn.execute(
            "SELECT summary_date, summary_text, tags FROM memory_summaries WHERE user_id=? AND summary_date>=? ORDER BY summary_date DESC",
            (user_id, since),
        )
        rows = await cur.fetchall()
        return [{"date": r["summary_date"], "text": r["summary_text"], "tags": json.loads(r["tags"] or "[]")} for r in rows]


# ──────────────────────────────────────────────────────────────────────────────
# Weekly snapshots
# ──────────────────────────────────────────────────────────────────────────────


async def upsert_weekly_snapshot(snap: WeeklySnapshot) -> None:
    async with _db() as conn:
        await conn.execute(
            """INSERT INTO weekly_snapshots(
                user_id, snapshot_date, avg_battery, avg_sleep_duration_min,
                avg_steps, avg_stress, chronotype_drift_min, stability_score,
                sleep_pressure_quality, battery_slope
               ) VALUES(?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(user_id, snapshot_date) DO UPDATE SET
                avg_battery=excluded.avg_battery,
                avg_sleep_duration_min=excluded.avg_sleep_duration_min,
                avg_steps=excluded.avg_steps, avg_stress=excluded.avg_stress,
                chronotype_drift_min=excluded.chronotype_drift_min,
                stability_score=excluded.stability_score,
                sleep_pressure_quality=excluded.sleep_pressure_quality,
                battery_slope=excluded.battery_slope""",
            (
                snap.user_id, str(snap.snapshot_date), snap.avg_battery,
                snap.avg_sleep_duration_min, snap.avg_steps, snap.avg_stress,
                snap.chronotype_drift_min, snap.stability_score,
                snap.sleep_pressure_quality, snap.battery_slope,
            ),
        )
        await conn.commit()


async def get_weekly_snapshots(user_id: int, limit: int = 8) -> list[WeeklySnapshot]:
    async with _db() as conn:
        cur = await conn.execute(
            "SELECT * FROM weekly_snapshots WHERE user_id=? ORDER BY snapshot_date DESC LIMIT ?",
            (user_id, limit),
        )
        rows = await cur.fetchall()
        return [
            WeeklySnapshot(
                user_id=r["user_id"],
                snapshot_date=date.fromisoformat(r["snapshot_date"]),
                avg_battery=r["avg_battery"],
                avg_sleep_duration_min=r["avg_sleep_duration_min"],
                avg_steps=r["avg_steps"],
                avg_stress=r["avg_stress"],
                chronotype_drift_min=r["chronotype_drift_min"],
                stability_score=r["stability_score"],
                sleep_pressure_quality=r["sleep_pressure_quality"],
                battery_slope=r["battery_slope"],
            )
            for r in rows
        ]
