"""Lightweight aiohttp OAuth2 callback server for Google Fit."""
from __future__ import annotations

import asyncio
import logging
import urllib.parse
from typing import Optional

from aiohttp import web

from .config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

_pending_states: dict[str, int] = {}  # state → user_id
_tokens: dict[int, dict] = {}          # user_id → token dict


def get_auth_url(user_id: int) -> str:
    """Generate Google OAuth2 authorization URL."""
    import secrets
    state = secrets.token_urlsafe(16)
    _pending_states[state] = user_id

    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": (
            "https://www.googleapis.com/auth/fitness.sleep.read "
            "https://www.googleapis.com/auth/fitness.activity.read "
            "https://www.googleapis.com/auth/fitness.heart_rate.read"
        ),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)


async def exchange_code(code: str, user_id: int) -> dict:
    """Exchange authorization code for tokens."""
    import httpx
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": settings.google_redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        resp.raise_for_status()
        return resp.json()


async def refresh_token(refresh_tok: str) -> dict:
    """Refresh access token."""
    import httpx
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "refresh_token": refresh_tok,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        return resp.json()


class OAuthServer:
    def __init__(self):
        self._app = web.Application()
        self._app.router.add_get("/oauth/callback", self._handle_callback)
        self._app.router.add_get("/health", self._health)
        self._runner: Optional[web.AppRunner] = None
        self._on_token_callback = None

    def set_token_callback(self, callback):
        self._on_token_callback = callback

    async def _health(self, request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    async def _handle_callback(self, request: web.Request) -> web.Response:
        code = request.query.get("code")
        state = request.query.get("state")
        error = request.query.get("error")

        if error:
            logger.error("OAuth error: %s", error)
            return web.Response(text=f"OAuth error: {error}", status=400)

        if not code or not state:
            return web.Response(text="Missing code or state", status=400)

        user_id = _pending_states.pop(state, None)
        if not user_id:
            return web.Response(text="Invalid state", status=400)

        try:
            tokens = await exchange_code(code, user_id)
            if self._on_token_callback:
                await self._on_token_callback(user_id, tokens)
            _tokens[user_id] = tokens
            logger.info("OAuth success for user %d", user_id)
            return web.Response(
                text="✅ Connected! You can close this window and return to Telegram.",
                content_type="text/html",
            )
        except Exception as e:
            logger.error("OAuth token exchange failed: %s", e)
            return web.Response(text=f"Token exchange failed: {e}", status=500)

    async def start(self):
        self._runner = web.AppRunner(self._app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "0.0.0.0", settings.oauth_server_port)
        await site.start()
        logger.info("OAuth server started on port %d", settings.oauth_server_port)

    async def stop(self):
        if self._runner:
            await self._runner.cleanup()
