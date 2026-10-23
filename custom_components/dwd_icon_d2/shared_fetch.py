"""Per-instance shared fetch cache for the 5-minute national products.

RADOLAN RV and KONRAD3D are single, nationwide files that several coordinators
need every 5-minute cycle: the point sensors, the map, the combined map — and
each of those again for every configured location. Fetched independently, the
same multi-megabyte file (RV ~8–13 MB, KONRAD3D ~1.4 MB) is downloaded many
times over, multiplying the load on DWD's open-data server for no benefit.

This hands one shared copy to every consumer **without ever serving a version
older than a direct fetch would return** — the explicit requirement here:

- **Radar** uses a conditional GET on the fixed ``composite_rv_LATEST`` URL. The
  server answers ``304 Not Modified`` (0 bytes) when the cached copy is still
  current, or ``200`` with the new version otherwise. Freshness is therefore
  re-validated against the server on *every* call; the big body only crosses the
  wire when it actually changed.
- **KONRAD3D** file names carry a timestamp, so the directory listing — fetched
  fresh on every call — yields the current version's URL. The ~1.4 MB XML is
  downloaded only when that URL differs from the cached one.

An :class:`asyncio.Lock` per product serialises concurrent refreshes so a newly
published version is downloaded once, not once per waiting consumer. Because the
version check runs on every call, no consumer is handed a staler file than it
would have fetched on its own.
"""
from __future__ import annotations

import asyncio

import aiohttp

from .const import RADAR_LATEST_URL
from .dwd_konrad import DwdKonradError, async_download_url, async_latest_url
from .dwd_radar import DwdRadarError

_TIMEOUT = 60


class SharedFetch:
    """Version-aware, freshness-preserving cache shared across config entries."""

    def __init__(self) -> None:
        self._radar_lock = asyncio.Lock()
        self._radar_raw: bytes | None = None
        self._radar_etag: str | None = None
        self._radar_modified: str | None = None

        self._konrad_lock = asyncio.Lock()
        self._konrad_url: str | None = None
        self._konrad_raw: bytes | None = None

    async def async_radar_tar(self, session: aiohttp.ClientSession) -> bytes:
        """Return the current RV archive, re-validated via a conditional GET."""
        async with self._radar_lock:
            headers: dict[str, str] = {}
            if self._radar_raw is not None:
                if self._radar_etag:
                    headers["If-None-Match"] = self._radar_etag
                elif self._radar_modified:
                    headers["If-Modified-Since"] = self._radar_modified
            try:
                async with asyncio.timeout(_TIMEOUT):
                    resp = await session.get(RADAR_LATEST_URL, headers=headers)
                    if resp.status == 304 and self._radar_raw is not None:
                        await resp.read()  # release the connection
                        return self._radar_raw
                    if resp.status != 200:
                        raise DwdRadarError(f"HTTP {resp.status} for RV_LATEST")
                    raw = await resp.read()
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                raise DwdRadarError(f"RV download failed: {err}") from err
            self._radar_raw = raw
            self._radar_etag = resp.headers.get("ETag")
            self._radar_modified = resp.headers.get("Last-Modified")
            return raw

    async def async_konrad_xml(self, session: aiohttp.ClientSession) -> bytes:
        """Return the current KONRAD3D XML; download only when the URL changed."""
        # The listing is fetched fresh (outside the download lock) so every
        # consumer independently confirms the newest version.
        url = await async_latest_url(session)
        async with self._konrad_lock:
            if self._konrad_url == url and self._konrad_raw is not None:
                return self._konrad_raw
            raw = await async_download_url(session, url)
            self._konrad_url = url
            self._konrad_raw = raw
            return raw
