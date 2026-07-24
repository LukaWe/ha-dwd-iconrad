"""Hourly ICON-D2-RUC point values via the decoder sidecar.

ICON-D2-RUC is published on the native icosahedral grid with CCSDS/AEC compression,
which needs the compiled libaec — not installable in Home Assistant's Alpine
container. So the fetching + CCSDS decoding runs in a separate glibc sidecar
container (see the ``sidecar/`` folder), and this module is just a thin HTTP client
to it: it asks the sidecar for the nearest-grid-point values at a lat/lon.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime

import aiohttp


class DwdRucError(Exception):
    """Raised when RUC data cannot be fetched from the sidecar."""


@dataclass
class DwdRucData:
    """Decoded RUC values at the target point plus provenance."""

    run: datetime
    forecast_hour: int
    valid_time: datetime
    grid_lat: float
    grid_lon: float
    grid_distance_km: float
    values: dict[str, float] = field(default_factory=dict)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


class RucFetcher:
    """Fetches RUC point values from the decoder sidecar over HTTP."""

    def __init__(self, latitude: float, longitude: float, sidecar_url: str) -> None:
        self._lat = latitude
        self._lon = longitude
        self._base = sidecar_url.rstrip("/")

    async def fetch(self, session: aiohttp.ClientSession) -> DwdRucData:
        params = {"lat": f"{self._lat:.5f}", "lon": f"{self._lon:.5f}"}
        try:
            async with asyncio.timeout(120):
                resp = await session.get(self._base, params=params)
                payload = await resp.json(content_type=None)
                if resp.status != 200:
                    msg = payload.get("error") if isinstance(payload, dict) else resp.status
                    raise DwdRucError(f"sidecar: {msg}")
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise DwdRucError(f"sidecar unreachable: {err}") from err

        run = _parse_dt(payload.get("run"))
        valid = _parse_dt(payload.get("valid_time"))
        values = payload.get("values") or {}
        if run is None or not values:
            raise DwdRucError("sidecar returned no RUC data")

        return DwdRucData(
            run=run,
            forecast_hour=int(payload.get("forecast_hour", 0)),
            valid_time=valid or run,
            grid_lat=float(payload.get("grid_lat", 0.0)),
            grid_lon=float(payload.get("grid_lon", 0.0)),
            grid_distance_km=float(payload.get("grid_distance_km", 0.0)),
            values={k: float(v) for k, v in values.items()},
        )
