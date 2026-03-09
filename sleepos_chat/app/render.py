"""Telegram Markdown rendering for all message types."""
from __future__ import annotations

from .models import (
    EveningPlan,
    InsightResult,
    MorningSummary,
    ReplanResponse,
    WeeklyReport,
)
from .utils_time import format_duration


def _battery_bar(score: float) -> str:
    filled = int(score / 10)
    empty = 10 - filled
    return "█" * filled + "░" * empty


def render_morning_summary(summary: MorningSummary) -> str:
    bar = _battery_bar(summary.battery_score)
    lines = [
        f"☀️ *Morning Sleep Summary*",
        f"",
        f"*{summary.headline}*",
        f"",
        f"💤 Sleep: `{summary.sleep_duration_str}`",
        f"🔵 Deep: `{summary.deep_min}m`  |  🟣 REM: `{summary.rem_min}m`",
        f"",
        f"🔋 Battery: `{summary.battery_score:.0f}/100`",
        f"`[{bar}]` {summary.battery_label}",
    ]
    if summary.hr_delta != 0:
        arrow = "↑" if summary.hr_delta > 0 else "↓"
        lines.append(f"❤️ HR delta: `{arrow}{abs(summary.hr_delta):.1f} bpm`")
    if summary.steps_today:
        lines.append(f"👟 Steps: `{summary.steps_today:,}`")

    if summary.insights:
        lines.append("")
        lines.append("💡 *Insights:*")
        for ins in summary.insights[:3]:
            lines.append(f"  • {ins}")

    if summary.actions:
        lines.append("")
        lines.append("✅ *Today's actions:*")
        for act in summary.actions[:4]:
            lines.append(f"  • {act}")

    if summary.wind_down_suggestion:
        lines.append("")
        lines.append(f"🌙 Tonight: {summary.wind_down_suggestion}")

    return "\n".join(lines)


def render_evening_plan(plan: EveningPlan) -> str:
    bar = _battery_bar(plan.battery_score)
    lines = [
        f"🌆 *Evening Sleep Plan*",
        f"",
        f"*{plan.headline}*",
        f"",
        f"📊 *Today's metrics:*",
        f"🔋 Battery: `{plan.battery_score:.0f}/100` `[{bar}]`",
        f"😓 Stress: `{plan.stress_proxy:.0f}/100`",
        f"👟 Steps: `{plan.steps_today:,}`",
        f"❤️ Avg HR: `{plan.avg_hr:.0f} bpm`",
    ]

    if plan.training_load > 0:
        lines.append(f"🏋️ Training load: `{plan.training_load:.0f}`")

    lines += [
        f"",
        f"⏰ *Tonight's schedule:*",
        f"🌙 Wind-down start: `{plan.wind_down_start}`",
        f"🛏 In bed: `{plan.in_bed_time}`",
        f"😴 Sleep onset: `{plan.sleep_onset_target}`",
        f"⏰ Wake: `{plan.wake_time}`",
        f"",
        f"💫 *{plan.cycle_count} cycles × {plan.total_sleep_min // plan.cycle_count if plan.cycle_count else 90}m = {format_duration(plan.total_sleep_min)}*",
    ]

    if plan.is_emergency:
        lines += [
            f"",
            f"⚠️ *Emergency mode:* {plan.emergency_reason}",
        ]

    if plan.checklist:
        lines.append("")
        lines.append("📋 *Wind-down checklist:*")
        for item in plan.checklist[:5]:
            lines.append(f"  ☐ {item}")

    if plan.late_rule:
        lines += ["", f"📌 *Late rule:* {plan.late_rule}"]

    if plan.presleep_notify_local:
        lines += ["", f"🔔 Pre-sleep reminder: `{plan.presleep_notify_local}`"]

    return "\n".join(lines)


def render_replan(replan: ReplanResponse) -> str:
    lines = [
        f"🔄 *Plan Updated*",
        f"",
        f"*{replan.headline}*",
        f"",
        f"📌 Constraint: _{replan.constraint_parsed}_",
        f"",
        f"⏰ *New schedule:*",
        f"🌙 Wind-down: `{replan.new_wind_down}`",
        f"🛏 In bed: `{replan.new_in_bed}`",
        f"😴 Sleep onset: `{replan.new_onset}`",
    ]

    if replan.is_emergency:
        lines += ["", f"⚠️ *{replan.emergency_reason}*"]

    if replan.best_case:
        lines += ["", f"✨ Best case: {replan.best_case}"]
    if replan.delayed_case:
        lines.append(f"📉 If delayed: {replan.delayed_case}")

    return "\n".join(lines)


def render_weekly_report(report: WeeklyReport) -> str:
    drift_str = (
        f"+{report.chronotype_drift_min:.0f}m later"
        if report.chronotype_drift_min > 0
        else f"{abs(report.chronotype_drift_min):.0f}m earlier"
        if report.chronotype_drift_min < 0
        else "stable"
    )
    slope_str = (
        f"↑ improving" if report.battery_trend_slope > 0.5
        else "↓ declining" if report.battery_trend_slope < -0.5
        else "→ stable"
    )
    lines = [
        f"📊 *Weekly Sleep Report*",
        f"",
        f"🕐 Chronotype drift: `{drift_str}`",
        f"📈 Battery trend: `{slope_str}`",
        f"🌀 Circadian stability: `{report.stability_trend}`",
        f"💤 Sleep pressure regulation: `{report.sleep_pressure_quality}`",
    ]

    if report.top_changes:
        lines.append("")
        lines.append("🏆 *Top adaptive changes:*")
        for change in report.top_changes[:3]:
            lines.append(f"  • {change}")

    if report.experimental_recommendation:
        lines += ["", f"🧪 *Experimental:* {report.experimental_recommendation}"]

    if report.narrative:
        lines += ["", f"📝 {report.narrative}"]

    return "\n".join(lines)


def render_insights(insights: list[InsightResult]) -> str:
    if not insights:
        return "📊 Not enough data for insights yet. Keep tracking!"

    lines = ["💡 *Evidence-based insights:*", ""]
    for ins in insights[:5]:
        conf_icon = "🟢" if ins.confidence == "high" else "🟡" if ins.confidence == "medium" else "🔴"
        lines.append(
            f"{conf_icon} {ins.description}\n"
            f"   _r={ins.effect_size:.2f}, n={ins.sample_size}, "
            f"window={ins.window_days}d"
            + (f", lag={ins.lag_days}d" if ins.lag_days else "")
            + f", stability={ins.stability}_"
        )
    return "\n".join(lines)


def render_status(profile, metrics, plan, adaptive) -> str:
    lines = [
        "📋 *SleepOS Status*",
        "",
        f"⏰ Default wake: `{profile.default_wake_time}`",
        f"🌀 Wind-down buffer: `{profile.routine_buffer_min} min`",
        f"🤖 LLM provider: `{profile.llm_provider}`",
    ]

    if metrics:
        lines += [
            "",
            f"📊 *Last night:*",
            f"💤 Sleep: `{format_duration(metrics.sleep_duration_min)}`",
            f"🔋 Battery: `{metrics.battery_score:.0f}/100`",
            f"😓 Stress: `{metrics.stress_proxy:.0f}/100`",
        ]

    if plan:
        lines += [
            "",
            f"📅 *Tonight's plan:*",
            f"🌙 Wind-down: `{plan.wind_down_start}`",
            f"😴 Sleep onset: `{plan.sleep_onset_target}`",
            f"⏰ Wake: `{plan.wake_time}`",
        ]

    if adaptive:
        lines += [
            "",
            f"🧬 *Adaptive model:*",
            f"🔄 Cycle length: `{adaptive.personal_cycle_length_min:.0f} min`",
            f"⏱ Avg latency: `{adaptive.personal_sleep_latency_avg_min:.0f} min`",
            f"☀️🦉 Chronotype: `{'early bird' if adaptive.chronotype_index < -0.5 else 'night owl' if adaptive.chronotype_index > 0.5 else 'intermediate'}`",
            f"📊 Stability: `{adaptive.circadian_stability_score:.0%}`",
        ]

    return "\n".join(lines)
