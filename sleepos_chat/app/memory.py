"""Two-layer memory: structured DB + LLM-compressed summaries."""
from __future__ import annotations

import logging
from datetime import date, datetime

from .config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()


async def store_message(user_id: int, role: str, content: str) -> None:
    from . import repository as repo
    await repo.add_message(user_id, role, content)


async def get_context_messages(user_id: int) -> list[dict]:
    """Return recent messages + weekly summaries for LLM context."""
    from . import repository as repo
    messages = await repo.get_recent_messages(user_id, limit=settings.conversation_memory_size)
    summaries = await repo.get_memory_summaries(user_id, days=7)

    context: list[dict] = []

    # Add weekly summaries as system context
    for s in summaries:
        context.append({
            "role": "system",
            "content": f"[Daily summary {s['date']}] {s['text']} Tags: {', '.join(s.get('tags', []))}",
        })

    # Add recent conversation
    context.extend(messages)
    return context


async def maybe_compact_memory(user_id: int, llm_client) -> None:
    """Compact today's messages into a summary if threshold reached."""
    from . import repository as repo
    count = await repo.get_message_count_today(user_id)
    if count < settings.memory_compact_threshold:
        return

    messages = await repo.get_recent_messages(user_id, limit=settings.memory_compact_threshold)
    if not messages:
        return

    today_messages = [m for m in messages if m["ts"].startswith(str(date.today()))]
    if not today_messages:
        return

    conversation_text = "\n".join(
        f"{m['role'].upper()}: {m['content']}" for m in today_messages
    )
    prompt = (
        "Summarize this conversation in 2-3 sentences. "
        "Extract key preferences, plans, and health habits mentioned. "
        "Format as: [SUMMARY] ... [TAGS] tag1, tag2, tag3\n\n"
        f"{conversation_text}"
    )

    try:
        summary_text = await llm_client.simple_completion(prompt)
        # Parse tags
        tags = []
        if "[TAGS]" in summary_text:
            parts = summary_text.split("[TAGS]")
            summary_text = parts[0].replace("[SUMMARY]", "").strip()
            tags = [t.strip() for t in parts[1].split(",")]

        await repo.upsert_memory_summary(user_id, date.today(), summary_text, tags)
        logger.info("Compacted memory for user %d (%d messages)", user_id, len(today_messages))
    except Exception as e:
        logger.warning("Memory compaction failed for user %d: %s", user_id, e)


async def get_user_preferences(user_id: int) -> dict:
    """Return user preferences from profile."""
    from . import repository as repo
    profile = await repo.get_profile(user_id)
    return profile.preferences


async def update_user_preference(user_id: int, key: str, value: str) -> None:
    """Update a single preference."""
    from . import repository as repo
    profile = await repo.get_profile(user_id)
    prefs = dict(profile.preferences)
    prefs[key] = value
    await repo.update_profile(user_id, preferences=prefs)
    logger.info("Updated preference for user %d: %s=%s", user_id, key, value)
