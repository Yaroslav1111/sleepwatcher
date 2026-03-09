"""Telegram bot entrypoint – aiogram v3."""
from __future__ import annotations

import asyncio
import logging
import sys
from datetime import date

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import Message

from .config import get_settings
from .dispatcher import handle_chat, run_evening_plan, run_morning_poll, run_weekly_report
from .oauth_server import OAuthServer, get_auth_url
from .render import render_status
from .repository import (
    get_adaptive_params,
    get_all_user_ids,
    get_daily_metrics,
    get_plan,
    get_profile,
    init_db,
    upsert_user,
)
from .scheduler import get_scheduler, setup_jobs
from .utils_time import now_local

logger = logging.getLogger(__name__)
settings = get_settings()

router = Router()
_bot: Bot | None = None
_scheduler = None


# ──────────────────────────────────────────────────────────────────────────────
# Access control
# ──────────────────────────────────────────────────────────────────────────────


def _is_allowed(user_id: int) -> bool:
    if not settings.allowed_user_ids:
        return True
    return user_id in settings.allowed_user_ids


# ──────────────────────────────────────────────────────────────────────────────
# Command handlers
# ──────────────────────────────────────────────────────────────────────────────


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    if not _is_allowed(message.from_user.id):
        await message.answer("⛔ You are not authorized to use this bot.")
        return

    uid = message.from_user.id
    await upsert_user(
        uid,
        username=message.from_user.username or "",
        first_name=message.from_user.first_name or "",
    )
    await message.answer(
        "👋 *Welcome to SleepOS!*\n\n"
        "I'm your AI sleep coach. I'll help you optimize your sleep, energy, and recovery.\n\n"
        "📋 *What I can do:*\n"
        "• Send morning sleep summaries when your watch data is ready\n"
        "• Plan your evening sleep schedule at 19:00\n"
        "• Remind you 1 hour before your sleep target\n"
        "• Replan dynamically when you tell me about events or travel\n"
        "• Learn your patterns and give evidence-based insights\n\n"
        "🔗 Start with /connect\\_fit to link Google Fit, or just chat!\n"
        "Use /help for all commands.",
        parse_mode="Markdown",
    )


@router.message(Command("connect_fit"))
async def cmd_connect_fit(message: Message) -> None:
    if not _is_allowed(message.from_user.id):
        return
    if settings.mock_mode:
        await message.answer(
            "ℹ️ Bot is running in *mock mode* – Google Fit not required.\n"
            "Sample data is generated automatically.\n\n"
            "To use real data, set `MOCK_MODE=false` and provide Google OAuth credentials.",
            parse_mode="Markdown",
        )
        return

    uid = message.from_user.id
    auth_url = get_auth_url(uid)
    await message.answer(
        f"🔗 [Click here to connect Google Fit]({auth_url})\n\n"
        "After authorizing, return here and I'll start tracking your data.",
        parse_mode="Markdown",
        disable_web_page_preview=True,
    )


@router.message(Command("provider"))
async def cmd_provider(message: Message) -> None:
    if not _is_allowed(message.from_user.id):
        return
    uid = message.from_user.id
    args = message.text.split()
    if len(args) < 2 or args[1] not in ("openai", "gemini"):
        profile = await get_profile(uid)
        await message.answer(
            f"Current LLM provider: `{profile.llm_provider}`\n"
            "Usage: `/provider openai` or `/provider gemini`",
            parse_mode="Markdown",
        )
        return

    from .repository import update_profile
    await update_profile(uid, llm_provider=args[1])
    await message.answer(f"✅ LLM provider set to `{args[1]}`", parse_mode="Markdown")


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    if not _is_allowed(message.from_user.id):
        return
    uid = message.from_user.id
    await upsert_user(uid)
    profile = await get_profile(uid)
    today = now_local().date()
    metrics = await get_daily_metrics(uid, today)
    if not metrics:
        from datetime import timedelta
        metrics = await get_daily_metrics(uid, today - timedelta(days=1))
    plan = await get_plan(uid, today)
    adaptive = await get_adaptive_params(uid)
    text = render_status(profile, metrics, plan, adaptive)
    await message.answer(text, parse_mode="Markdown")


@router.message(Command("plan"))
async def cmd_plan(message: Message) -> None:
    if not _is_allowed(message.from_user.id):
        return
    uid = message.from_user.id
    await upsert_user(uid)
    await message.answer("⏳ Computing your evening plan…")
    await run_evening_plan(_bot, uid, _scheduler)


@router.message(Command("sleep"))
async def cmd_sleep(message: Message) -> None:
    if not _is_allowed(message.from_user.id):
        return
    uid = message.from_user.id
    await upsert_user(uid)
    today = now_local().date()
    from datetime import timedelta
    from .repository import get_sleep_sessions
    from .render import render_insights
    from .insights import analyze_insights

    sessions = await get_sleep_sessions(uid, days=7)
    metrics = await get_daily_metrics(uid, today) or await get_daily_metrics(uid, today - timedelta(days=1))
    if not sessions:
        await message.answer("No sleep data found yet. Make sure Google Fit is connected or mock mode is on.")
        return

    latest = sessions[-1]
    from .utils_time import format_duration
    from .scoring import battery_score_to_label
    battery = metrics.battery_score if metrics else 0
    text = (
        f"💤 *Last sleep session:* {latest.session_date}\n"
        f"⏱ Duration: `{format_duration(latest.duration_min)}`\n"
        f"🔵 Deep: `{latest.deep_min}m` | 🟣 REM: `{latest.rem_min}m`\n"
        f"⚡ Fragmentation: `{latest.fragmentation_score:.2f}`\n"
    )
    if metrics:
        text += (
            f"\n🔋 Battery: `{battery:.0f}/100` {battery_score_to_label(battery)}\n"
            f"😓 Stress: `{metrics.stress_proxy:.0f}/100`\n"
        )
    await message.answer(text, parse_mode="Markdown")


@router.message(Command("profile"))
async def cmd_profile(message: Message) -> None:
    if not _is_allowed(message.from_user.id):
        return
    uid = message.from_user.id
    await upsert_user(uid)
    args = message.text.split(None, 2)

    if len(args) < 3:
        profile = await get_profile(uid)
        prefs = "\n".join(f"  • {k}: {v}" for k, v in profile.preferences.items()) or "  (none)"
        await message.answer(
            f"👤 *Your profile:*\n"
            f"⏰ Default wake: `{profile.default_wake_time}`\n"
            f"🌀 Routine buffer: `{profile.routine_buffer_min}m`\n"
            f"🤖 LLM: `{profile.llm_provider}`\n"
            f"\n📝 Preferences:\n{prefs}\n\n"
            "To update: `/profile wake 05:00` or `/profile buffer 75` or `/profile pref caffeine_cutoff 14:00`",
            parse_mode="Markdown",
        )
        return

    from .repository import update_profile
    key = args[1].lower()
    value = args[2]

    if key == "wake":
        await update_profile(uid, default_wake_time=value)
        await message.answer(f"✅ Wake time set to `{value}`", parse_mode="Markdown")
    elif key == "buffer":
        await update_profile(uid, routine_buffer_min=int(value))
        await message.answer(f"✅ Routine buffer set to `{value}m`", parse_mode="Markdown")
    elif key == "pref":
        kv = value.split(None, 1)
        if len(kv) == 2:
            from .memory import update_user_preference
            await update_user_preference(uid, kv[0], kv[1])
            await message.answer(f"✅ Preference `{kv[0]}` = `{kv[1]}` saved.", parse_mode="Markdown")
    else:
        await message.answer("Unknown profile key. Use: wake, buffer, or pref.")


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "📖 *SleepOS Commands:*\n\n"
        "/start – Welcome & onboarding\n"
        "/connect\\_fit – Connect Google Fit (OAuth)\n"
        "/provider – Get/set LLM provider (openai/gemini)\n"
        "/status – Your current status, metrics & plan\n"
        "/plan – Generate tonight's sleep plan now\n"
        "/sleep – View last sleep session details\n"
        "/profile – View/update your profile & preferences\n"
        "/help – This help message\n\n"
        "💬 *Free chat:*\n"
        "Just type naturally! I'll detect time constraints in your messages "
        "(e.g., 'movie ends at 22:30', 'I'll be home by midnight') and automatically replan.",
        parse_mode="Markdown",
    )


# ──────────────────────────────────────────────────────────────────────────────
# Free-text handler
# ──────────────────────────────────────────────────────────────────────────────


@router.message(F.text)
async def handle_text(message: Message) -> None:
    if not _is_allowed(message.from_user.id):
        return
    uid = message.from_user.id
    await upsert_user(uid)
    await handle_chat(_bot, uid, message.text, _scheduler)


# ──────────────────────────────────────────────────────────────────────────────
# Bot startup / shutdown
# ──────────────────────────────────────────────────────────────────────────────


async def main() -> None:
    global _bot, _scheduler

    # Logging
    log_level = getattr(logging, settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
    )

    logger.info("SleepOS starting up (mock_mode=%s, tz=%s)", settings.mock_mode, settings.timezone)

    # Init DB
    await init_db()

    # Init bot
    _bot = Bot(token=settings.telegram_bot_token)
    dp = Dispatcher()
    dp.include_router(router)

    # Init scheduler
    _scheduler = get_scheduler()
    setup_jobs(_bot, _scheduler)
    _scheduler.start()
    logger.info("APScheduler started with %d jobs", len(_scheduler.get_jobs()))

    # Init OAuth server (if not mock)
    oauth_server = OAuthServer()
    if not settings.mock_mode and settings.google_client_id:
        async def on_token(user_id: int, tokens: dict) -> None:
            from .repository import update_profile
            from datetime import datetime, timedelta
            expiry = (datetime.utcnow() + timedelta(seconds=tokens.get("expires_in", 3600))).isoformat()
            await update_profile(
                user_id,
                google_access_token=tokens.get("access_token", ""),
                google_refresh_token=tokens.get("refresh_token", ""),
                google_token_expiry=expiry,
            )
            await _bot.send_message(user_id, "✅ Google Fit connected successfully!")

        oauth_server.set_token_callback(on_token)
        await oauth_server.start()

    try:
        logger.info("Starting Telegram polling…")
        await dp.start_polling(_bot, allowed_updates=["message"])
    finally:
        _scheduler.shutdown()
        await oauth_server.stop()
        await _bot.session.close()
        logger.info("SleepOS stopped.")


if __name__ == "__main__":
    asyncio.run(main())
