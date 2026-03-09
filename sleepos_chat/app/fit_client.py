"""Google Fit REST API client with MockFitClient fallback."""
from __future__ import annotations

import hashlib
import json
import logging
import random
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

import httpx

from .config import get_settings
from .models import FitActivityPoint, FitSleepSession, FitSleepStage, FitWorkout
from .utils_time import dt_utc_to_ms, ms_to_dt_utc, now_utc

logger = logging.getLogger(__name__)
settings = get_settings()

GOOGLE_FIT_BASE = "https://www.googleapis.com/fitness/v1/users/me"
SLEEP_DATA_TYPE = "com.google.sleep.segment"
STEPS_DATA_TYPE = "com.google.step_count.delta"
HR_DATA_TYPE = "com.google.heart_rate.bpm"
CALORIES_DATA_TYPE = "com.google.calories.expended"

# Source priority map
SOURCE_PRIORITY: dict[str, int] = {
    "healthsync": 100,
    "health sync": 100,
    "huawei": 90,
    "samsung": 80,
    "fitbit": 70,
    "garmin": 70,
    "polar": 70,
    "google": 10,
    "android": 10,
}


def _source_priority(name: str) -> int:
    name_lower = name.lower()
    for key, priority in SOURCE_PRIORITY.items():
        if key in name_lower:
            return priority
    return 20


class FitClient:
    """Real Google Fit REST API client."""

    def __init__(self, access_token: str):
        self.access_token = access_token
        self._client = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=30.0,
        )

    async def close(self):
        await self._client.aclose()

    async def _get(self, url: str, **params) -> dict:
        resp = await self._client.get(url, params=params)
        resp.raise_for_status()
        return resp.json()

    async def _post(self, url: str, body: dict) -> dict:
        resp = await self._client.post(url, json=body)
        resp.raise_for_status()
        return resp.json()

    async def get_sleep_sessions(self, start_ms: int, end_ms: int) -> list[FitSleepSession]:
        url = f"{GOOGLE_FIT_BASE}/sessions"
        data = await self._get(url, startTime=_ms_to_rfc3339(start_ms), endTime=_ms_to_rfc3339(end_ms), activityType=72)
        sessions: list[FitSleepSession] = []
        for s in data.get("session", []):
            session_id = s["id"]
            s_ms = int(s["startTimeMillis"])
            e_ms = int(s["endTimeMillis"])
            source = s.get("application", {}).get("name", "")
            stages = await self._get_sleep_stages(s_ms, e_ms)
            sessions.append(FitSleepSession(
                session_id=session_id,
                name=s.get("name", "Sleep"),
                start_ms=s_ms,
                end_ms=e_ms,
                stages=stages,
                source_name=source,
                source_priority=_source_priority(source),
            ))
        return sessions

    async def _get_sleep_stages(self, start_ms: int, end_ms: int) -> list[FitSleepStage]:
        url = f"{GOOGLE_FIT_BASE}/dataset:aggregate"
        body = {
            "aggregateBy": [{"dataTypeName": SLEEP_DATA_TYPE}],
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms,
        }
        try:
            data = await self._post(url, body)
            stages = []
            for bucket in data.get("bucket", []):
                for ds in bucket.get("dataset", []):
                    for pt in ds.get("point", []):
                        stages.append(FitSleepStage(
                            start_ns=int(pt["startTimeNanos"]),
                            end_ns=int(pt["endTimeNanos"]),
                            stage=pt["value"][0]["intVal"],
                        ))
            return stages
        except Exception as e:
            logger.warning("Failed to fetch sleep stages: %s", e)
            return []

    async def get_activity_data(self, start_ms: int, end_ms: int, data_type: str) -> list[FitActivityPoint]:
        url = f"{GOOGLE_FIT_BASE}/dataset:aggregate"
        body = {
            "aggregateBy": [{"dataTypeName": data_type}],
            "bucketByTime": {"durationMillis": 3600000},  # 1-hour buckets
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms,
        }
        try:
            data = await self._post(url, body)
            points = []
            for bucket in data.get("bucket", []):
                b_start = int(bucket["startTimeMillis"])
                b_end = int(bucket["endTimeMillis"])
                for ds in bucket.get("dataset", []):
                    for pt in ds.get("point", []):
                        for val in pt.get("value", []):
                            v = val.get("fpVal") or val.get("intVal") or 0
                            points.append(FitActivityPoint(
                                start_ms=b_start, end_ms=b_end,
                                value=float(v), data_type=data_type,
                            ))
            return points
        except Exception as e:
            logger.warning("Failed to fetch %s: %s", data_type, e)
            return []

    async def get_steps_today(self, date_local: date) -> int:
        tz = ZoneInfo(settings.timezone)
        start = datetime.combine(date_local, datetime.min.time(), tzinfo=tz)
        end = start + timedelta(days=1)
        points = await self.get_activity_data(
            dt_utc_to_ms(start), dt_utc_to_ms(end), STEPS_DATA_TYPE
        )
        return int(sum(p.value for p in points))

    async def get_hr_series(self, start_ms: int, end_ms: int) -> list[float]:
        points = await self.get_activity_data(start_ms, end_ms, HR_DATA_TYPE)
        return [p.value for p in points if p.value > 0]

    async def get_workouts(self, start_ms: int, end_ms: int) -> list[FitWorkout]:
        url = f"{GOOGLE_FIT_BASE}/sessions"
        try:
            data = await self._get(url, startTime=_ms_to_rfc3339(start_ms), endTime=_ms_to_rfc3339(end_ms))
            workouts = []
            for s in data.get("session", []):
                act = s.get("activityType", 0)
                if act != 72:  # not sleep
                    workouts.append(FitWorkout(
                        start_ms=int(s["startTimeMillis"]),
                        end_ms=int(s["endTimeMillis"]),
                        activity_type=act,
                    ))
            return workouts
        except Exception as e:
            logger.warning("Failed to fetch workouts: %s", e)
            return []


class MockFitClient:
    """Deterministic mock client for demo/testing without real Google Fit."""

    def __init__(self, seed: int = 42):
        self._rng = random.Random(seed)

    async def close(self):
        pass

    async def get_sleep_sessions(self, start_ms: int, end_ms: int) -> list[FitSleepSession]:
        """Generate realistic mock sleep sessions for the past 14 days."""
        sessions = []
        start_dt = ms_to_dt_utc(start_ms)
        end_dt = ms_to_dt_utc(end_ms)

        cur = start_dt.replace(hour=22, minute=0, second=0, microsecond=0)
        if cur < start_dt:
            cur += timedelta(days=1)

        while cur < end_dt:
            # Random bedtime variation ±30 min
            offset_min = self._rng.randint(-30, 30)
            bed_time = cur + timedelta(minutes=offset_min)
            # Sleep duration 5.5 – 8 hours
            dur_min = self._rng.randint(330, 480)
            wake_time = bed_time + timedelta(minutes=dur_min)

            stages = self._gen_stages(bed_time, wake_time)
            session_id = hashlib.md5(f"{bed_time.isoformat()}".encode()).hexdigest()[:16]

            sessions.append(FitSleepSession(
                session_id=session_id,
                name="Sleep",
                start_ms=dt_utc_to_ms(bed_time),
                end_ms=dt_utc_to_ms(wake_time),
                stages=stages,
                source_name="HealthSync/Huawei GT 3 Pro",
                source_priority=100,
            ))
            cur += timedelta(days=1)

        return sessions

    def _gen_stages(self, start: datetime, end: datetime) -> list[FitSleepStage]:
        """Generate realistic 90-min cycle sleep stages."""
        stages = []
        total_min = int((end - start).total_seconds() / 60)
        # cycles: light→deep→light→REM
        cycle_patterns = [
            [(4, 30), (5, 30), (4, 15), (6, 15)],   # cycle 1: more deep
            [(4, 20), (5, 15), (4, 20), (6, 35)],   # cycle 2
            [(4, 10), (5, 10), (4, 25), (6, 45)],   # cycle 3: more REM
            [(4, 5),  (5, 5),  (4, 25), (6, 55)],   # cycle 4: mostly REM
        ]
        cursor = start
        for ci, pattern in enumerate(cycle_patterns):
            if (cursor - start).total_seconds() / 60 >= total_min:
                break
            for stage, dur in pattern:
                seg_end = cursor + timedelta(minutes=dur)
                if (seg_end - start).total_seconds() / 60 > total_min:
                    seg_end = end
                stages.append(FitSleepStage(
                    start_ns=int(cursor.timestamp() * 1e9),
                    end_ns=int(seg_end.timestamp() * 1e9),
                    stage=stage,
                ))
                cursor = seg_end
                if cursor >= end:
                    break
        return stages

    async def get_hr_series(self, start_ms: int, end_ms: int) -> list[float]:
        """Generate HR series during sleep (45-65 bpm)."""
        hrs = []
        start_dt = ms_to_dt_utc(start_ms)
        end_dt = ms_to_dt_utc(end_ms)
        cur = start_dt
        while cur < end_dt:
            base = 52.0
            variation = self._rng.gauss(0, 4)
            hrs.append(max(40.0, min(80.0, base + variation)))
            cur += timedelta(minutes=5)
        return hrs

    async def get_steps_today(self, date_local: date) -> int:
        self._rng.seed(date_local.toordinal())
        return self._rng.randint(6000, 14000)

    async def get_workouts(self, start_ms: int, end_ms: int) -> list[FitWorkout]:
        """Occasionally generate a workout session."""
        start_dt = ms_to_dt_utc(start_ms)
        workouts = []
        self._rng.seed(int(start_dt.timestamp()) % 10000)
        if self._rng.random() < 0.4:  # 40% chance of workout
            workout_start = start_dt.replace(hour=17, minute=30)
            workouts.append(FitWorkout(
                start_ms=dt_utc_to_ms(workout_start),
                end_ms=dt_utc_to_ms(workout_start + timedelta(minutes=45)),
                activity_type=8,  # running
                calories=450.0,
                steps=5500,
            ))
        return workouts

    async def get_activity_data(self, start_ms: int, end_ms: int, data_type: str) -> list[FitActivityPoint]:
        return []


def _ms_to_rfc3339(ms: int) -> str:
    dt = ms_to_dt_utc(ms)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def create_fit_client(access_token: str | None = None) -> FitClient | MockFitClient:
    """Factory: return real or mock client based on config."""
    if settings.mock_mode or not access_token:
        logger.info("Using MockFitClient")
        return MockFitClient()
    return FitClient(access_token)
