"""Async Open-Meteo client for the DWD ICON-D2 model."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime

import aiohttp

from .const import (
    OM_CURRENT,
    OM_DAILY,
    OM_HOURLY,
    OPEN_METEO_MODEL,
    OPEN_METEO_URL,
)


class OpenMeteoError(Exception):
    """Raised when the Open-Meteo request fails."""


@dataclass
class OpenMeteoData:
    """Parsed Open-Meteo response."""

    current: dict = field(default_factory=dict)
    hourly: list[dict] = field(default_factory=list)
    daily: list[dict] = field(default_factory=list)
    elevation: float | None = None
    utc_offset_seconds: int = 0


def _rows(block: dict | None, keys: list[str]) -> list[dict]:
    """Turn Open-Meteo's column arrays into a list of per-timestamp dicts."""
    if not block or "time" not in block:
        return []
    times = block["time"]
    rows: list[dict] = []
    for idx, ts in enumerate(times):
        row: dict = {"time": ts}
        for key in keys:
            values = block.get(key)
            if values is not None and idx < len(values):
                row[key] = values[idx]
        rows.append(row)
    return rows


async def async_fetch(
    session: aiohttp.ClientSession, latitude: float, longitude: float
) -> OpenMeteoData:
    """Fetch and parse ICON-D2 data for a point from Open-Meteo."""
    params = {
        "latitude": f"{latitude:.4f}",
        "longitude": f"{longitude:.4f}",
        "models": OPEN_METEO_MODEL,
        "current": ",".join(OM_CURRENT),
        "hourly": ",".join(OM_HOURLY),
        "daily": ",".join(OM_DAILY),
        "timezone": "auto",
        "wind_speed_unit": "kmh",
        "timeformat": "iso8601",
        "forecast_days": "7",
    }
    try:
        async with asyncio.timeout(30):
            resp = await session.get(OPEN_METEO_URL, params=params)
            if resp.status != 200:
                text = await resp.text()
                raise OpenMeteoError(f"HTTP {resp.status}: {text[:200]}")
            payload = await resp.json()
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise OpenMeteoError(str(err)) from err

    if "error" in payload and payload.get("error"):
        raise OpenMeteoError(payload.get("reason", "unknown Open-Meteo error"))

    current = dict(payload.get("current") or {})
    return OpenMeteoData(
        current=current,
        hourly=_rows(payload.get("hourly"), OM_HOURLY),
        daily=_rows(payload.get("daily"), OM_DAILY),
        elevation=payload.get("elevation"),
        utc_offset_seconds=int(payload.get("utc_offset_seconds") or 0),
    )


def parse_time(value: str | None) -> datetime | None:
    """Parse an Open-Meteo ISO timestamp (local, tz-naive) to datetime."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
