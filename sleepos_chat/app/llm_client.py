"""LLM client supporting OpenAI and Gemini backends."""
from __future__ import annotations

import json
import logging
from typing import Optional

import httpx
from pydantic import ValidationError

from .config import get_settings
from .models import (
    ChatReply,
    EveningPlan,
    InsightResult,
    MorningSummary,
    ReplanResponse,
    WeeklyReport,
)

logger = logging.getLogger(__name__)
settings = get_settings()

# ──────────────────────────────────────────────────────────────────────────────
# Prompt templates
# ──────────────────────────────────────────────────────────────────────────────

MORNING_SYSTEM = """You are SleepOS, a personal sleep coach. 
Respond ONLY with valid JSON matching the MorningSummary schema.
Be encouraging, specific, and evidence-based. No hallucinations.
Schema: {headline: str, sleep_duration_str: str, deep_min: int, rem_min: int,
battery_score: float, battery_label: str, hr_delta: float,
steps_today: int, insights: list[str], actions: list[str], wind_down_suggestion: str}"""

EVENING_SYSTEM = """You are SleepOS, a personal sleep coach.
Respond ONLY with valid JSON matching the EveningPlan schema.
Be specific, actionable, science-backed. No hallucinations.
Schema: {headline: str, battery_score: float, stress_proxy: float,
steps_today: int, avg_hr: float, training_load: float,
wake_time: str, sleep_onset_target: str, wind_down_start: str, in_bed_time: str,
cycle_count: int, total_sleep_min: int, is_emergency: bool, emergency_reason: str,
checklist: list[str], late_rule: str, presleep_notify_local: str}"""

CHAT_SYSTEM = """You are SleepOS, a knowledgeable sleep and wellness coach.
You help users optimize sleep, energy, and recovery.
Remember user preferences and provide personalized, evidence-based advice.
When the user mentions time constraints (travel, events, movies), extract them and suggest a plan update.
Reply in JSON: {text: str, plan_update: null|{type: str, value: str}, preference_update: null|{key: str, value: str}}"""

WEEKLY_SYSTEM = """You are SleepOS. Analyze the weekly sleep data and generate a Sunday report.
Reply in JSON matching WeeklyReport schema.
Schema: {chronotype_drift_min: float, stability_trend: str, sleep_pressure_quality: str,
battery_trend_slope: float, top_changes: list[str], experimental_recommendation: str, narrative: str}"""


class OpenAIClient:
    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model
        self._client = httpx.AsyncClient(
            base_url="https://api.openai.com/v1",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=60.0,
        )

    async def close(self):
        await self._client.aclose()

    async def chat(self, system: str, user: str, temperature: float = 0.3) -> str:
        resp = await self._client.post(
            "/chat/completions",
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "temperature": temperature,
                "response_format": {"type": "json_object"},
            },
        )
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"]

    async def simple_completion(self, prompt: str) -> str:
        resp = await self._client.post(
            "/chat/completions",
            json={
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.5,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"]


class GeminiClient:
    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model
        self._client = httpx.AsyncClient(
            base_url=f"https://generativelanguage.googleapis.com/v1beta/models/{model}",
            timeout=60.0,
        )

    async def close(self):
        await self._client.aclose()

    async def chat(self, system: str, user: str, temperature: float = 0.3) -> str:
        resp = await self._client.post(
            f":generateContent?key={self.api_key}",
            json={
                "system_instruction": {"parts": [{"text": system}]},
                "contents": [{"parts": [{"text": user}]}],
                "generationConfig": {
                    "temperature": temperature,
                    "responseMimeType": "application/json",
                },
            },
        )
        resp.raise_for_status()
        data = resp.json()
        return data["candidates"][0]["content"]["parts"][0]["text"]

    async def simple_completion(self, prompt: str) -> str:
        resp = await self._client.post(
            f":generateContent?key={self.api_key}",
            json={"contents": [{"parts": [{"text": prompt}]}]},
        )
        resp.raise_for_status()
        data = resp.json()
        return data["candidates"][0]["content"]["parts"][0]["text"]


class LLMClient:
    """Unified LLM client that wraps OpenAI or Gemini."""

    def __init__(self, provider: str = "openai"):
        self._provider = provider
        if provider == "openai":
            self._backend = OpenAIClient(settings.openai_api_key, settings.openai_model)
        else:
            self._backend = GeminiClient(settings.gemini_api_key, settings.gemini_model)

    async def close(self):
        await self._backend.close()

    async def simple_completion(self, prompt: str) -> str:
        return await self._backend.simple_completion(prompt)

    async def narrate_morning(self, data: dict, insights: list[InsightResult]) -> MorningSummary:
        insight_strs = [f"- {i.description} (r={i.effect_size:.2f}, n={i.sample_size})" for i in insights]
        user_prompt = (
            f"Sleep data:\n{json.dumps(data, ensure_ascii=False, indent=2)}\n\n"
            f"Evidence-based insights (use these, do not hallucinate):\n"
            + "\n".join(insight_strs or ["No significant insights yet."])
        )
        try:
            raw = await self._backend.chat(MORNING_SYSTEM, user_prompt)
            return MorningSummary.model_validate_json(raw)
        except (ValidationError, Exception) as e:
            logger.error("LLM morning narration failed: %s", e)
            return _fallback_morning(data)

    async def narrate_evening(self, data: dict, plan: dict) -> EveningPlan:
        user_prompt = (
            f"Current metrics:\n{json.dumps(data, ensure_ascii=False, indent=2)}\n\n"
            f"Computed plan:\n{json.dumps(plan, ensure_ascii=False, indent=2)}"
        )
        try:
            raw = await self._backend.chat(EVENING_SYSTEM, user_prompt)
            return EveningPlan.model_validate_json(raw)
        except (ValidationError, Exception) as e:
            logger.error("LLM evening narration failed: %s", e)
            return _fallback_evening(data, plan)

    async def chat_reply(
        self,
        user_message: str,
        context: list[dict],
        profile_summary: str,
    ) -> ChatReply:
        system = CHAT_SYSTEM + f"\n\nUser profile: {profile_summary}"
        context_str = "\n".join(
            f"{m['role'].upper()}: {m['content']}" for m in context[-10:]
        )
        user_prompt = f"Conversation history:\n{context_str}\n\nUser: {user_message}"
        try:
            raw = await self._backend.chat(system, user_prompt)
            return ChatReply.model_validate_json(raw)
        except (ValidationError, Exception) as e:
            logger.warning("LLM chat reply failed: %s", e)
            return ChatReply(text="I couldn't process that. Please try again.")

    async def narrate_replan(self, original: dict, updated: dict, constraint: dict) -> ReplanResponse:
        user_prompt = (
            f"Original plan: {json.dumps(original, ensure_ascii=False)}\n"
            f"Updated plan: {json.dumps(updated, ensure_ascii=False)}\n"
            f"Constraint: {json.dumps(constraint, ensure_ascii=False)}"
        )
        system = (
            "You are SleepOS. Generate a replan response in JSON.\n"
            "Schema: {headline: str, new_onset: str, new_wind_down: str, new_in_bed: str, "
            "is_emergency: bool, emergency_reason: str, best_case: str, delayed_case: str, constraint_parsed: str}"
        )
        try:
            raw = await self._backend.chat(system, user_prompt)
            return ReplanResponse.model_validate_json(raw)
        except (ValidationError, Exception) as e:
            logger.error("LLM replan failed: %s", e)
            return ReplanResponse(
                headline="Plan updated",
                new_onset=updated.get("sleep_onset_target", ""),
                new_wind_down=updated.get("wind_down_start", ""),
                new_in_bed=updated.get("in_bed_time", ""),
                is_emergency=updated.get("is_emergency", False),
                emergency_reason=updated.get("emergency_reason", ""),
                constraint_parsed=str(constraint),
            )

    async def narrate_weekly(self, snapshot: dict) -> WeeklyReport:
        user_prompt = f"Weekly data:\n{json.dumps(snapshot, ensure_ascii=False, indent=2)}"
        try:
            raw = await self._backend.chat(WEEKLY_SYSTEM, user_prompt)
            return WeeklyReport.model_validate_json(raw)
        except (ValidationError, Exception) as e:
            logger.error("LLM weekly report failed: %s", e)
            return WeeklyReport(
                chronotype_drift_min=snapshot.get("chronotype_drift_min", 0),
                stability_trend="unknown",
                sleep_pressure_quality="unknown",
                battery_trend_slope=snapshot.get("battery_slope", 0),
                narrative="Weekly report generation failed.",
            )


# ──────────────────────────────────────────────────────────────────────────────
# Fallback renderers (no LLM)
# ──────────────────────────────────────────────────────────────────────────────


def _fallback_morning(data: dict) -> MorningSummary:
    dur = data.get("sleep_duration_min", 0)
    h, m = divmod(dur, 60)
    battery = data.get("battery_score", 0)
    return MorningSummary(
        headline="Good morning! Here's your sleep summary.",
        sleep_duration_str=f"{h}h {m}m",
        deep_min=data.get("deep_min", 0),
        rem_min=data.get("rem_min", 0),
        battery_score=battery,
        battery_label="Good ⚡⚡" if battery >= 70 else "Low 🔋",
        hr_delta=data.get("hr_delta", 0),
        steps_today=data.get("steps_today", 0),
        insights=[],
        actions=["Hydrate within 30 min of waking", "Get 10 min of sunlight"],
        wind_down_suggestion="",
    )


def _fallback_evening(data: dict, plan: dict) -> EveningPlan:
    return EveningPlan(
        headline="Evening plan ready.",
        battery_score=data.get("battery_score", 70),
        stress_proxy=data.get("stress_proxy", 30),
        steps_today=data.get("steps_today", 0),
        avg_hr=data.get("resting_hr", 55),
        training_load=data.get("training_load", 0),
        wake_time=plan.get("wake_time", "04:00"),
        sleep_onset_target=plan.get("sleep_onset_target", "20:30"),
        wind_down_start=plan.get("wind_down_start", "19:30"),
        in_bed_time=plan.get("in_bed_time", "20:20"),
        cycle_count=plan.get("cycle_count", 5),
        total_sleep_min=plan.get("total_sleep_min", 450),
        is_emergency=plan.get("is_emergency", False),
        emergency_reason=plan.get("emergency_reason", ""),
        checklist=["Dim lights", "Stop screens 30 min before bed", "Cool bedroom to 18-20°C"],
        late_rule="",
        presleep_notify_local="",
    )
