"""APScheduler timezone-aware job scheduler."""
from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

_scheduler: AsyncIOScheduler | None = None


def get_scheduler() -> AsyncIOScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = AsyncIOScheduler(
            timezone=ZoneInfo("UTC"),
            job_defaults={
                "coalesce": True,
                "max_instances": 1,
                "misfire_grace_time": 300,
            },
        )
    return _scheduler


def setup_jobs(bot, scheduler: AsyncIOScheduler) -> None:
    """Register all recurring jobs."""
    from .dispatcher import run_evening_plan, run_morning_poll, run_weekly_report

    tz = ZoneInfo(settings.timezone)

    # ── Morning poll: every 10 min from 03:00 to 10:30 local ────────────────
    scheduler.add_job(
        _morning_poll_all_users,
        trigger=CronTrigger(
            hour=f"{settings.morning_poll_start_hour}-{settings.morning_poll_end_hour}",
            minute=f"*/{settings.morning_poll_interval_min}",
            timezone=tz,
        ),
        id="morning_poll",
        args=[bot, scheduler],
        replace_existing=True,
    )
    logger.info(
        "Morning poll job scheduled: every %d min from %02d:00 to %02d:30 local",
        settings.morning_poll_interval_min,
        settings.morning_poll_start_hour,
        settings.morning_poll_end_hour,
    )

    # ── Evening plan: daily at 19:00 local ───────────────────────────────────
    scheduler.add_job(
        _evening_plan_all_users,
        trigger=CronTrigger(
            hour=settings.evening_plan_hour,
            minute=0,
            timezone=tz,
        ),
        id="evening_plan",
        args=[bot, scheduler],
        replace_existing=True,
    )
    logger.info("Evening plan job scheduled at %02d:00 local", settings.evening_plan_hour)

    # ── Weekly Sunday report: every Sunday at 09:00 local ───────────────────
    scheduler.add_job(
        _weekly_report_all_users,
        trigger=CronTrigger(
            day_of_week="sun",
            hour=9,
            minute=0,
            timezone=tz,
        ),
        id="weekly_report",
        args=[bot],
        replace_existing=True,
    )
    logger.info("Weekly report job scheduled: Sundays at 09:00 local")


async def _morning_poll_all_users(bot, scheduler) -> None:
    from . import repository as repo
    from .dispatcher import run_morning_poll

    user_ids = await repo.get_all_user_ids()
    for uid in user_ids:
        try:
            await run_morning_poll(bot, uid)
        except Exception as e:
            logger.error("Morning poll failed for user %d: %s", uid, e)


async def _evening_plan_all_users(bot, scheduler) -> None:
    from . import repository as repo
    from .dispatcher import run_evening_plan

    user_ids = await repo.get_all_user_ids()
    for uid in user_ids:
        try:
            await run_evening_plan(bot, uid, scheduler)
        except Exception as e:
            logger.error("Evening plan failed for user %d: %s", uid, e)


async def _weekly_report_all_users(bot) -> None:
    from . import repository as repo
    from .dispatcher import run_weekly_report

    user_ids = await repo.get_all_user_ids()
    for uid in user_ids:
        try:
            await run_weekly_report(bot, uid)
        except Exception as e:
            logger.error("Weekly report failed for user %d: %s", uid, e)
