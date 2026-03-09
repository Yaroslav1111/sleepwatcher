"""Sleep session deduplication with source-priority scoring."""
from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from datetime import timedelta

from .models import FitSleepSession, SleepSessionDB

logger = logging.getLogger(__name__)

# Overlap threshold: two sessions overlap if shared duration > X % of the shorter one
OVERLAP_THRESHOLD = 0.5
# Stability check: two consecutive polls are "stable" if their data hash matches
_poll_cache: dict[tuple[int, str], str] = {}


def compute_session_hash(session: FitSleepSession) -> str:
    payload = f"{session.start_ms}:{session.end_ms}:{len(session.stages)}"
    return hashlib.md5(payload.encode()).hexdigest()


def sessions_overlap(a: FitSleepSession, b: FitSleepSession) -> bool:
    overlap_start = max(a.start_ms, b.start_ms)
    overlap_end = min(a.end_ms, b.end_ms)
    if overlap_end <= overlap_start:
        return False
    overlap_ms = overlap_end - overlap_start
    shorter_ms = min(a.end_ms - a.start_ms, b.end_ms - b.start_ms)
    return (overlap_ms / shorter_ms) >= OVERLAP_THRESHOLD


def deduplicate_sessions(sessions: list[FitSleepSession]) -> list[FitSleepSession]:
    """
    Remove duplicate sessions that overlap significantly.
    Keep the session with the highest source_priority.
    """
    if not sessions:
        return []

    # Sort by priority descending, then by duration descending
    sorted_sessions = sorted(
        sessions,
        key=lambda s: (s.source_priority, s.end_ms - s.start_ms),
        reverse=True,
    )

    kept: list[FitSleepSession] = []
    for candidate in sorted_sessions:
        overlaps = False
        for existing in kept:
            if sessions_overlap(candidate, existing):
                overlaps = True
                logger.debug(
                    "Deduped session %s (priority %d) overlaps with %s (priority %d)",
                    candidate.session_id, candidate.source_priority,
                    existing.session_id, existing.source_priority,
                )
                break
        if not overlaps:
            kept.append(candidate)

    return kept


def check_stability(user_id: int, session: FitSleepSession) -> bool:
    """
    Return True if session hash matches previous poll hash (stable across 2 polls).
    Side effect: stores current hash in cache.
    """
    key = (user_id, session.session_id)
    current_hash = compute_session_hash(session)
    prev_hash = _poll_cache.get(key)
    _poll_cache[key] = current_hash
    return prev_hash is not None and prev_hash == current_hash


def session_is_mature(session: FitSleepSession, min_age_minutes: int = 60) -> bool:
    """Session is mature if end time is older than min_age_minutes."""
    from .utils_time import now_utc
    age_min = (now_utc().timestamp() * 1000 - session.end_ms) / 60000
    return age_min >= min_age_minutes


def convert_to_db_model(
    user_id: int, session: FitSleepSession
) -> SleepSessionDB:
    """Convert FitSleepSession to SleepSessionDB with stage aggregation."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from .config import get_settings

    cfg = get_settings()
    tz = ZoneInfo(cfg.timezone)

    start_utc = datetime.fromtimestamp(session.start_ms / 1000, tz=ZoneInfo("UTC"))
    end_utc = datetime.fromtimestamp(session.end_ms / 1000, tz=ZoneInfo("UTC"))
    duration_min = int((session.end_ms - session.start_ms) / 60000)

    # Assign session_date based on local wake time
    wake_local = end_utc.astimezone(tz)
    session_date = wake_local.date()
    if wake_local.hour < 12:
        # Morning wake → previous night
        pass

    # Aggregate stage minutes
    deep_min = rem_min = light_min = awake_min = 0
    stage_data_available = len(session.stages) > 0

    for stage in session.stages:
        dur = int((stage.end_ns - stage.start_ns) / 60_000_000_000)
        if stage.stage == 5:
            deep_min += dur
        elif stage.stage == 6:
            rem_min += dur
        elif stage.stage == 4:
            light_min += dur
        elif stage.stage in (1, 3):
            awake_min += dur
        elif stage.stage == 2:
            light_min += dur  # generic sleep → light

    # Fragmentation: count awake segments / total sleep time
    awake_segs = sum(1 for s in session.stages if s.stage in (1, 3))
    fragmentation = round(awake_segs / max(duration_min / 60, 1), 3)

    return SleepSessionDB(
        user_id=user_id,
        session_date=session_date,
        source_name=session.source_name,
        source_priority=session.source_priority,
        start_utc=start_utc,
        end_utc=end_utc,
        duration_min=duration_min,
        deep_min=deep_min,
        rem_min=rem_min,
        light_min=light_min,
        awake_min=awake_min,
        stage_data_available=stage_data_available,
        fragmentation_score=fragmentation,
        data_hash=compute_session_hash(session),
    )
