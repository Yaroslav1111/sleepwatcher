"""Timezone-aware time utilities."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .config import get_settings

settings = get_settings()


def local_tz() -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def now_local() -> datetime:
    return datetime.now(tz=local_tz())


def now_utc() -> datetime:
    return datetime.now(tz=ZoneInfo("UTC"))


def local_to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_tz())
    return dt.astimezone(ZoneInfo("UTC"))


def utc_to_local(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    return dt.astimezone(local_tz())


def hhmm_to_time(hhmm: str) -> time:
    """Parse 'HH:MM' string to time object."""
    h, m = hhmm.split(":")
    return time(int(h), int(m))


def time_to_hhmm(t: time) -> str:
    return t.strftime("%H:%M")


def hhmm_today_local(hhmm: str, base_date: date | None = None) -> datetime:
    """Return a timezone-aware datetime for HH:MM today (or base_date) in local tz."""
    d = base_date or now_local().date()
    t = hhmm_to_time(hhmm)
    return datetime.combine(d, t, tzinfo=local_tz())


def hhmm_today_utc(hhmm: str, base_date: date | None = None) -> datetime:
    return local_to_utc(hhmm_today_local(hhmm, base_date))


def ms_to_dt_utc(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=ZoneInfo("UTC"))


def dt_utc_to_ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def format_duration(minutes: int) -> str:
    """Format minutes as 'Xh Ym'."""
    h = minutes // 60
    m = minutes % 60
    if h == 0:
        return f"{m}m"
    if m == 0:
        return f"{h}h"
    return f"{h}h {m}m"


def parse_time_constraint(text: str) -> Optional_time_offset | None:
    """
    Parse natural-language time constraints from user messages.
    Returns (offset_minutes, absolute_time_str) or None.
    """
    import re

    text_lower = text.lower()

    # Patterns for relative offsets
    patterns_relative = [
        (r"через\s+(\d+)\s+минут", 1, "ru"),
        (r"in\s+(\d+)\s+minutes?", 1, "en"),
        (r"(\d+)\s+минут", 1, "ru"),
        (r"(\d+)\s+min", 1, "en"),
        (r"in\s+(\d+)\s+hours?", 60, "en"),
        (r"через\s+(\d+)\s+час", 60, "ru"),
    ]

    for pattern, multiplier, _ in patterns_relative:
        m = re.search(pattern, text_lower)
        if m:
            return {"type": "relative_min", "value": int(m.group(1)) * multiplier}

    # Absolute time patterns
    abs_patterns = [
        r"\b([0-2]?\d):([0-5]\d)\b",
        r"\b([0-2]?\d)\s*[:\s]\s*([0-5]\d)\b",
    ]
    for pattern in abs_patterns:
        m = re.search(pattern, text)
        if m:
            h, mn = int(m.group(1)), int(m.group(2))
            if 0 <= h <= 23 and 0 <= mn <= 59:
                return {"type": "absolute", "value": f"{h:02d}:{mn:02d}"}

    return None


# Type alias for optional return
Optional_time_offset = dict
