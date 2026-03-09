"""Configuration via environment variables using pydantic-settings."""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Telegram ──────────────────────────────────────────────────────────────
    telegram_bot_token: str = Field(..., description="BotFather token")
    allowed_user_ids: list[int] = Field(
        default_factory=list,
        description="Comma-separated Telegram user IDs allowed to use the bot (empty = allow all)",
    )

    # ── Google Fit OAuth ──────────────────────────────────────────────────────
    google_client_id: str = Field(default="", description="Google OAuth2 client ID")
    google_client_secret: str = Field(default="", description="Google OAuth2 client secret")
    google_redirect_uri: str = Field(
        default="http://localhost:8080/oauth/callback",
        description="OAuth2 redirect URI",
    )
    oauth_server_port: int = Field(default=8080, description="Local OAuth callback server port")

    # ── LLM ──────────────────────────────────────────────────────────────────
    llm_provider: str = Field(default="openai", description="'openai' or 'gemini'")
    openai_api_key: str = Field(default="", description="OpenAI API key")
    openai_model: str = Field(default="gpt-4o-mini", description="OpenAI model name")
    gemini_api_key: str = Field(default="", description="Google Gemini API key")
    gemini_model: str = Field(default="gemini-1.5-flash", description="Gemini model name")

    # ── Database ──────────────────────────────────────────────────────────────
    db_path: str = Field(default="sleepos.db", description="SQLite database file path")

    # ── Timezone & Defaults ───────────────────────────────────────────────────
    timezone: str = Field(default="Europe/Amsterdam", description="Local timezone name")
    default_wake_time: str = Field(default="04:00", description="Default wake-up time HH:MM")
    default_routine_buffer_min: int = Field(
        default=60, description="Default wind-down buffer in minutes"
    )
    evening_plan_hour: int = Field(default=19, description="Evening plan trigger hour (local)")
    morning_poll_start_hour: int = Field(default=3, description="Morning poll start hour (local)")
    morning_poll_end_hour: int = Field(default=10, description="Morning poll end hour (local)")
    morning_poll_interval_min: int = Field(default=10, description="Morning poll interval minutes")

    # ── Mock / Demo ───────────────────────────────────────────────────────────
    mock_mode: bool = Field(
        default=True,
        description="Use mock Google Fit data (no real OAuth required)",
    )

    # ── Weather ───────────────────────────────────────────────────────────────
    weather_enabled: bool = Field(default=False, description="Enable Open-Meteo weather fetch")
    weather_latitude: float = Field(default=52.37, description="Location latitude")
    weather_longitude: float = Field(default=4.90, description="Location longitude")

    # ── Memory ────────────────────────────────────────────────────────────────
    conversation_memory_size: int = Field(
        default=40, description="Number of recent messages kept in context"
    )
    memory_compact_threshold: int = Field(
        default=20, description="Compact memory after this many messages per day"
    )

    # ── Logging ───────────────────────────────────────────────────────────────
    log_level: str = Field(default="INFO", description="Logging level")
    log_format: str = Field(default="json", description="'json' or 'text'")

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def parse_user_ids(cls, v):
        if isinstance(v, str):
            return [int(x.strip()) for x in v.split(",") if x.strip()]
        return v

    @field_validator("llm_provider")
    @classmethod
    def validate_provider(cls, v):
        if v not in ("openai", "gemini"):
            raise ValueError("llm_provider must be 'openai' or 'gemini'")
        return v


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
