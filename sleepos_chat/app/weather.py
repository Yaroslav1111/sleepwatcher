"""Open-Meteo weather integration with sleep risk analysis."""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Optional

import httpx

from .config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

IDEAL_TEMP_LOW = 18.0
IDEAL_TEMP_HIGH = 20.0
IDEAL_HUMIDITY_LOW = 40.0
IDEAL_HUMIDITY_HIGH = 60.0
PRESSURE_CHANGE_THRESHOLD = 5.0  # hPa change over 24h = risk


class WeatherData:
    def __init__(self):
        self.temp_c: Optional[float] = None
        self.humidity_pct: Optional[float] = None
        self.pressure_hpa: Optional[float] = None
        self.pressure_change_24h: Optional[float] = None
        self.moon_illumination: float = 0.0
        self.temp_risk: float = 0.0
        self.humidity_risk: float = 0.0
        self.pressure_risk: float = 0.0
        self.summary: str = ""


async def fetch_weather(lat: float, lon: float) -> WeatherData:
    """Fetch current weather from Open-Meteo API."""
    wd = WeatherData()
    if not settings.weather_enabled:
        return wd

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current": "temperature_2m,relative_humidity_2m,surface_pressure",
                    "hourly": "surface_pressure",
                    "forecast_days": 1,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            current = data.get("current", {})
            wd.temp_c = current.get("temperature_2m")
            wd.humidity_pct = current.get("relative_humidity_2m")
            wd.pressure_hpa = current.get("surface_pressure")

            # Compute 24h pressure change
            hourly = data.get("hourly", {})
            pressures = hourly.get("surface_pressure", [])
            if len(pressures) >= 24:
                wd.pressure_change_24h = abs(pressures[-1] - pressures[-24])

            # Compute risks
            wd.temp_risk = _temperature_risk(wd.temp_c)
            wd.humidity_risk = _humidity_risk(wd.humidity_pct)
            wd.pressure_risk = _pressure_risk(wd.pressure_change_24h)
            wd.moon_illumination = compute_moon_illumination(date.today())
            wd.summary = _build_summary(wd)

    except Exception as e:
        logger.warning("Weather fetch failed: %s", e)

    return wd


def _temperature_risk(temp: Optional[float]) -> float:
    if temp is None:
        return 0.3
    if IDEAL_TEMP_LOW <= temp <= IDEAL_TEMP_HIGH:
        return 0.0
    deviation = min(abs(temp - IDEAL_TEMP_LOW), abs(temp - IDEAL_TEMP_HIGH))
    return round(min(1.0, deviation / 10.0), 2)


def _humidity_risk(humidity: Optional[float]) -> float:
    if humidity is None:
        return 0.2
    if IDEAL_HUMIDITY_LOW <= humidity <= IDEAL_HUMIDITY_HIGH:
        return 0.0
    deviation = min(abs(humidity - IDEAL_HUMIDITY_LOW), abs(humidity - IDEAL_HUMIDITY_HIGH))
    return round(min(1.0, deviation / 30.0), 2)


def _pressure_risk(change: Optional[float]) -> float:
    if change is None:
        return 0.0
    return round(min(1.0, change / PRESSURE_CHANGE_THRESHOLD), 2) if change > PRESSURE_CHANGE_THRESHOLD else 0.0


def compute_moon_illumination(d: date) -> float:
    """
    Approximate moon illumination (0-1) using simple phase calculation.
    New moon = 0, Full moon = 1.
    """
    # Known new moon reference: Jan 11, 2024
    ref_new_moon = date(2024, 1, 11)
    days_since = (d - ref_new_moon).days
    cycle_day = days_since % 29.53
    illumination = 0.5 * (1 - __import__("math").cos(2 * __import__("math").pi * cycle_day / 29.53))
    return round(illumination, 3)


def _build_summary(wd: WeatherData) -> str:
    parts = []
    if wd.temp_c is not None:
        if wd.temp_risk > 0.3:
            diff = wd.temp_c - (IDEAL_TEMP_LOW + IDEAL_TEMP_HIGH) / 2
            direction = "warm" if diff > 0 else "cool"
            parts.append(f"Room may be too {direction} ({wd.temp_c:.1f}°C, ideal 18-20°C)")
    if wd.humidity_risk > 0.3:
        parts.append(f"Humidity outside comfort range ({wd.humidity_pct:.0f}%, ideal 40-60%)")
    if wd.pressure_risk > 0.3:
        parts.append(f"Rapid pressure change ({wd.pressure_change_24h:.1f} hPa/24h) may affect sleep")
    moon_pct = wd.moon_illumination * 100
    if moon_pct > 80:
        parts.append(f"Full moon tonight ({moon_pct:.0f}% illumination) – use blackout curtains")
    return "; ".join(parts) if parts else "Weather conditions are sleep-friendly"
