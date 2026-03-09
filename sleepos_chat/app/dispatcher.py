"""Core orchestrator: morning poll, evening plan, replanning, weekly report."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from .adaptive_model import update_adaptive_params_weekly
from .config import get_settings
from .dedupe import (
    check_stability,
    convert_to_db_model,
    deduplicate_sessions,
    session_is_mature,
)
from .fit_client import create_fit_client
from .insights import analyze_insights, threshold_detection
from .llm_client import LLMClient
from .memory import get_context_messages, maybe_compact_memory, store_message
from .metrics import compute_daily_metrics
from .models import DailyMetrics, Plan, WeeklyReport, WeeklySnapshot
from .planner import compute_sleep_plan, parse_constraints
from .render import (
    render_evening_plan,
    render_insights,
    render_morning_summary,
    render_replan,
    render_weekly_report,
)
from .scoring import battery_reasons, compute_battery_subscores
from .utils_time import (
    dt_utc_to_ms,
    local_to_utc,
    local_tz,
    ms_to_dt_utc,
    now_local,
    now_utc,
    utc_to_local,
)
from .weather import fetch_weather

logger = logging.getLogger(__name__)
settings = get_settings()


# ──────────────────────────────────────────────────────────────────────────────
# Morning poll
# ──────────────────────────────────────────────────────────────────────────────


async def run_morning_poll(bot, user_id: int) -> None:
    """Poll for sleep data and send morning summary if ready."""
    import repository as repo
    from . import repository as repo

    today = now_local().date()
    state = await repo.get_send_state(user_id, today)
    if state.get("morning_sent"):
        return

    profile = await repo.get_profile(user_id)
    tokens = await repo.get_google_tokens(user_id)
    fit = create_fit_client(tokens.get("access_token") if not settings.mock_mode else None)

    try:
        # Poll sleep for last 24h
        now = now_utc()
        start_ms = dt_utc_to_ms(now - timedelta(hours=24))
        end_ms = dt_utc_to_ms(now)

        sessions = await fit.get_sleep_sessions(start_ms, end_ms)
        sessions = deduplicate_sessions(sessions)

        if not sessions:
            logger.debug("No sleep sessions found for user %d", user_id)
            return

        # Check stability and maturity
        best_session = max(sessions, key=lambda s: s.source_priority)
        is_stable = check_stability(user_id, best_session)
        is_mature = session_is_mature(best_session, min_age_minutes=60)

        if not (is_stable or is_mature):
            logger.debug("Session not ready for user %d (not stable/mature)", user_id)
            return

        # Convert and store session
        db_session = convert_to_db_model(user_id, best_session)
        await repo.upsert_sleep_session(db_session)

        # Fetch activity data
        hr_series = await fit.get_hr_series(best_session.start_ms, best_session.end_ms)
        steps = await fit.get_steps_today(db_session.session_date)
        workouts = await fit.get_workouts(start_ms, end_ms)

        # Get recent sessions for context
        recent_sessions = await repo.get_sleep_sessions(user_id, days=14)

        # Get previous resting HR
        prev_metrics = await repo.get_recent_metrics(user_id, days=7)
        prev_hr = prev_metrics[-1].resting_hr if prev_metrics else 0.0

        # Compute metrics
        metrics = compute_daily_metrics(
            user_id=user_id,
            session=db_session,
            hr_series=hr_series,
            steps_today=steps,
            workouts=workouts,
            recent_sessions=recent_sessions,
            prev_resting_hr=prev_hr,
        )

        # Compute battery score
        adaptive = await repo.get_adaptive_params(user_id)
        all_metrics = await repo.get_recent_metrics(user_id, days=7)
        recent_battery = [m.battery_score for m in all_metrics if m.battery_score > 0]
        subscores = compute_battery_subscores(
            metrics, adaptive, recent_battery,
            stage_data_available=db_session.stage_data_available,
        )
        metrics.battery_score = subscores.total
        await repo.upsert_daily_metrics(metrics)
        await repo.upsert_battery_subscores(user_id, db_session.session_date, subscores)

        # Compute insights
        all_metrics_fresh = await repo.get_recent_metrics(user_id, days=28)
        insights = analyze_insights(all_metrics_fresh)

        # Build LLM input
        llm = LLMClient(profile.llm_provider)
        try:
            morning_data = {
                "sleep_duration_min": metrics.sleep_duration_min,
                "deep_min": metrics.deep_min,
                "rem_min": metrics.rem_min,
                "battery_score": metrics.battery_score,
                "hr_delta": metrics.hr_delta,
                "steps_today": metrics.steps_today,
                "stress_proxy": metrics.stress_proxy,
                "fragmentation_score": metrics.fragmentation_score,
                "sleep_debt_acute": metrics.sleep_debt_acute,
            }
            summary = await llm.narrate_morning(morning_data, insights[:3])
        finally:
            await llm.close()

        text = render_morning_summary(summary)
        await bot.send_message(user_id, text, parse_mode="Markdown")
        await repo.set_send_state(user_id, today, morning_sent=True)
        logger.info("Morning summary sent to user %d", user_id)

    except Exception as e:
        logger.error("Morning poll error for user %d: %s", user_id, e, exc_info=True)
    finally:
        await fit.close()


# ──────────────────────────────────────────────────────────────────────────────
# Evening plan
# ──────────────────────────────────────────────────────────────────────────────


async def run_evening_plan(bot, user_id: int, scheduler=None) -> None:
    """Compute and send evening sleep plan."""
    from . import repository as repo

    today = now_local().date()
    state = await repo.get_send_state(user_id, today)
    if state.get("evening_sent"):
        return

    profile = await repo.get_profile(user_id)
    tokens = await repo.get_google_tokens(user_id)
    fit = create_fit_client(tokens.get("access_token") if not settings.mock_mode else None)

    try:
        # Fetch latest activity
        now = now_utc()
        start_ms = dt_utc_to_ms(now - timedelta(hours=18))
        end_ms = dt_utc_to_ms(now)

        steps = await fit.get_steps_today(today)
        hr_series = await fit.get_hr_series(start_ms, end_ms)
        workouts = await fit.get_workouts(start_ms, end_ms)

        recent_sessions = await repo.get_sleep_sessions(user_id, days=14)
        prev_metrics = await repo.get_recent_metrics(user_id, days=14)
        prev_hr = prev_metrics[-1].resting_hr if prev_metrics else 0.0

        # Build placeholder today metrics for planning
        latest_metric = prev_metrics[-1] if prev_metrics else None

        # Get adaptive params
        adaptive = await repo.get_adaptive_params(user_id)

        # Weather
        weather = await fetch_weather(settings.weather_latitude, settings.weather_longitude)

        # Compute plan
        plan = compute_sleep_plan(
            user_id=user_id,
            wake_time_hhmm=profile.default_wake_time,
            routine_buffer_min=profile.routine_buffer_min,
            metrics=latest_metric,
            adaptive=adaptive,
        )
        await repo.upsert_plan(plan)

        # Schedule pre-sleep notification
        if scheduler and plan.presleep_notify_utc:
            _schedule_presleep(scheduler, bot, user_id, plan)

        # LLM narration
        plan_data = plan.model_dump()
        plan_data["plan_date"] = str(plan_data["plan_date"])
        metrics_data = latest_metric.model_dump() if latest_metric else {}
        metrics_data["metric_date"] = str(metrics_data.get("metric_date", today))
        metrics_data["steps_today"] = steps
        if weather.summary:
            metrics_data["weather_note"] = weather.summary

        llm = LLMClient(profile.llm_provider)
        try:
            evening = await llm.narrate_evening(metrics_data, plan_data)
        finally:
            await llm.close()

        text = render_evening_plan(evening)
        await bot.send_message(user_id, text, parse_mode="Markdown")
        await repo.set_send_state(user_id, today, evening_sent=True)
        logger.info("Evening plan sent to user %d", user_id)

    except Exception as e:
        logger.error("Evening plan error for user %d: %s", user_id, e, exc_info=True)
    finally:
        await fit.close()


# ──────────────────────────────────────────────────────────────────────────────
# Pre-sleep notification
# ──────────────────────────────────────────────────────────────────────────────


def _schedule_presleep(scheduler, bot, user_id: int, plan: Plan) -> None:
    """Schedule (or reschedule) the pre-sleep notification."""
    from apscheduler.triggers.date import DateTrigger

    if not plan.presleep_notify_utc:
        return

    notify_dt = datetime.fromisoformat(plan.presleep_notify_utc)
    if notify_dt <= now_utc():
        return

    job_id = f"presleep_{user_id}"
    # Remove existing job if any
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)

    scheduler.add_job(
        send_presleep_notification,
        trigger=DateTrigger(run_date=notify_dt, timezone=ZoneInfo("UTC")),
        args=[bot, user_id],
        id=job_id,
        replace_existing=True,
    )
    local_str = utc_to_local(notify_dt).strftime("%H:%M")
    logger.info("Pre-sleep notification scheduled for user %d at %s local", user_id, local_str)


async def send_presleep_notification(bot, user_id: int) -> None:
    from . import repository as repo

    today = now_local().date()
    state = await repo.get_send_state(user_id, today)
    if state.get("presleep_sent"):
        return

    plan = await repo.get_plan(user_id, today)
    onset = plan.sleep_onset_target if plan else "—"
    wake = plan.wake_time if plan else "04:00"

    text = (
        f"🔔 *Time to prepare for sleep!*\n\n"
        f"Your sleep onset target: `{onset}`\n"
        f"Wake time: `{wake}`\n\n"
        f"💡 *Start winding down now:*\n"
        f"  • Dim the lights\n"
        f"  • Stop screens\n"
        f"  • Cool your room to 18-20°C\n"
        f"  • Light stretching or reading\n\n"
        f"_Good night! Sleep well._ 🌙"
    )
    await bot.send_message(user_id, text, parse_mode="Markdown")
    await repo.set_send_state(user_id, today, presleep_sent=True)
    logger.info("Pre-sleep notification sent to user %d", user_id)


# ──────────────────────────────────────────────────────────────────────────────
# Chat / Replanning
# ──────────────────────────────────────────────────────────────────────────────


async def handle_chat(bot, user_id: int, text: str, scheduler=None) -> None:
    """Handle free-text message: chat reply + optional replan."""
    from . import repository as repo

    await store_message(user_id, "user", text)
    profile = await repo.get_profile(user_id)

    # Detect time constraints
    constraint = parse_constraints(text)
    replan_triggered = False

    if constraint:
        today = now_local().date()
        plan = await repo.get_plan(user_id, today)
        latest_metric = None
        all_m = await repo.get_recent_metrics(user_id, days=3)
        if all_m:
            latest_metric = all_m[-1]
        adaptive = await repo.get_adaptive_params(user_id)

        new_plan = compute_sleep_plan(
            user_id=user_id,
            wake_time_hhmm=profile.default_wake_time,
            routine_buffer_min=profile.routine_buffer_min,
            metrics=latest_metric,
            adaptive=adaptive,
            constraints=constraint,
        )
        await repo.upsert_plan(new_plan)

        if scheduler:
            _schedule_presleep(scheduler, bot, user_id, new_plan)

        llm = LLMClient(profile.llm_provider)
        try:
            replan = await llm.narrate_replan(
                plan.model_dump() if plan else {},
                new_plan.model_dump(),
                constraint,
            )
        finally:
            await llm.close()

        replan_text = render_replan(replan)
        # Fix model_dump date serialization
        await bot.send_message(user_id, replan_text, parse_mode="Markdown")
        await store_message(user_id, "assistant", replan_text)
        replan_triggered = True

    if not replan_triggered:
        # Normal chat
        context = await get_context_messages(user_id)
        prefs = profile.preferences
        profile_summary = (
            f"Wake: {profile.default_wake_time}, "
            f"buffer: {profile.routine_buffer_min}min, "
            f"prefs: {prefs}"
        )

        llm = LLMClient(profile.llm_provider)
        try:
            reply = await llm.chat_reply(text, context, profile_summary)
        finally:
            await llm.close()

        # Handle preference updates
        if reply.preference_update:
            pu = reply.preference_update
            from .memory import update_user_preference
            await update_user_preference(user_id, pu.get("key", ""), pu.get("value", ""))

        # Handle plan updates from chat
        if reply.plan_update:
            constraint = reply.plan_update
            today = now_local().date()
            all_m = await repo.get_recent_metrics(user_id, days=3)
            latest_metric = all_m[-1] if all_m else None
            adaptive = await repo.get_adaptive_params(user_id)
            new_plan = compute_sleep_plan(
                user_id=user_id,
                wake_time_hhmm=profile.default_wake_time,
                routine_buffer_min=profile.routine_buffer_min,
                metrics=latest_metric,
                adaptive=adaptive,
                constraints=constraint,
            )
            await repo.upsert_plan(new_plan)
            if scheduler:
                _schedule_presleep(scheduler, bot, user_id, new_plan)

        await bot.send_message(user_id, reply.text, parse_mode="Markdown")
        await store_message(user_id, "assistant", reply.text)

    # Maybe compact memory
    llm_for_memory = LLMClient(profile.llm_provider)
    try:
        await maybe_compact_memory(user_id, llm_for_memory)
    finally:
        await llm_for_memory.close()


# ──────────────────────────────────────────────────────────────────────────────
# Weekly report
# ──────────────────────────────────────────────────────────────────────────────


async def run_weekly_report(bot, user_id: int) -> None:
    """Generate and send Sunday weekly report."""
    from . import repository as repo

    profile = await repo.get_profile(user_id)
    metrics = await repo.get_recent_metrics(user_id, days=7)

    if len(metrics) < 3:
        await bot.send_message(user_id, "📊 Not enough data for weekly report yet.")
        return

    # Update adaptive params
    sessions = await repo.get_sleep_sessions(user_id, days=14)
    await update_adaptive_params_weekly(user_id, sessions, metrics)

    # Compute snapshot
    avg_battery = sum(m.battery_score for m in metrics) / len(metrics)
    avg_sleep = sum(m.sleep_duration_min for m in metrics) / len(metrics)
    avg_steps = sum(m.steps_today for m in metrics) / len(metrics)
    avg_stress = sum(m.stress_proxy for m in metrics) / len(metrics)

    # Battery slope (linear regression)
    n = len(metrics)
    batteries = [m.battery_score for m in metrics]
    x_mean = (n - 1) / 2
    y_mean = sum(batteries) / n
    num = sum((i - x_mean) * (b - y_mean) for i, b in enumerate(batteries))
    den = sum((i - x_mean) ** 2 for i in range(n))
    slope = num / den if den else 0.0

    # Chronotype drift
    adaptive = await repo.get_adaptive_params(user_id)

    # Sleep pressure quality
    pressure_scores = [m.sleep_pressure_estimate for m in metrics]
    pressure_quality = "good" if sum(p > 60 for p in pressure_scores) >= 5 else "moderate"

    snap = WeeklySnapshot(
        user_id=user_id,
        snapshot_date=now_local().date(),
        avg_battery=round(avg_battery, 1),
        avg_sleep_duration_min=round(avg_sleep, 1),
        avg_steps=round(avg_steps, 1),
        avg_stress=round(avg_stress, 1),
        chronotype_drift_min=adaptive.chronotype_index * 60,
        stability_score=adaptive.circadian_stability_score,
        sleep_pressure_quality=sum(pressure_scores) / max(len(pressure_scores), 1),
        battery_slope=round(slope, 3),
    )
    await repo.upsert_weekly_snapshot(snap)

    insights = analyze_insights(metrics)

    snapshot_data = snap.model_dump()
    snapshot_data["snapshot_date"] = str(snapshot_data["snapshot_date"])
    snapshot_data["insights"] = [i.description for i in insights[:3]]
    snapshot_data["avg_deep_min"] = sum(m.deep_min for m in metrics) / n
    snapshot_data["avg_rem_min"] = sum(m.rem_min for m in metrics) / n

    llm = LLMClient(profile.llm_provider)
    try:
        report = await llm.narrate_weekly(snapshot_data)
    finally:
        await llm.close()

    text = render_weekly_report(report)
    if insights:
        text += "\n\n" + render_insights(insights[:3])

    await bot.send_message(user_id, text, parse_mode="Markdown")
    logger.info("Weekly report sent to user %d", user_id)
