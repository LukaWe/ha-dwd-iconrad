"""Builtin ICON-D2-RUC decoding — no sidecar container required.

This module does in-process what ``sidecar/ruc_service.py`` does in its own
container: list the published ICON-D2-RUC runs on DWD Open Data, download the
CCSDS-compressed native-grid GRIB2 fields, decode them (via the bundled
pure-Python ``ccsds`` module instead of compiled libaec), and provide point
values and full fields for the map renderer.

Trade-off versus the sidecar: identical results (the decoder is verified
bit-exact against libaec), but the decoding costs CPU time on the Home
Assistant host itself — roughly a second per field on a desktop CPU and a few
seconds per field on a Raspberry Pi 4, a couple of times per hour, run in an
executor thread so the event loop is never blocked.

Kept free of Home Assistant imports so it can be tested standalone; the
coordinators pass in the aiohttp session, the executor and the timezone.
"""
from __future__ import annotations

import asyncio
import math
import re
import struct
from datetime import datetime, timedelta, timezone

import aiohttp
import numpy as np

from . import ccsds
from .const import RUC_MAX_FORECAST_HOUR, RUC_OPENDATA_URL, RUC_PARAMS, apply_transform
from .dwd_ruc import DwdRucData, DwdRucError

_RUN_RE = re.compile(r'href="(\d{4}-\d{2}-\d{2}T\d{2})%3A(\d{2})/"')
_HTTP_TIMEOUT = 60
# Each decoded field is ~4.3 MB (542k float64). The cap bounds worst-case
# memory at ~70 MB even when a user scrubs through many forecast hours on the
# map; the oldest cached field is evicted first (insertion order).
_MAX_CACHED_FIELDS = 16


# --------------------------------------------------------------------------- #
# GRIB2 (template 5.42) field decode using the bundled CCSDS decoder
# --------------------------------------------------------------------------- #
def _u(b: bytes) -> int:
    return int.from_bytes(b, "big")


def _smint(raw: int, bits: int) -> int:
    return -(raw & ((1 << (bits - 1)) - 1)) if raw >> (bits - 1) else raw


def _sections(buf: bytes) -> dict[int, bytes]:
    if buf[:4] != b"GRIB":
        raise DwdRucError("not a GRIB message")
    total = _u(buf[8:16])
    pos, secs = 16, {}
    while pos < total - 4:
        if buf[pos : pos + 4] == b"7777":
            break
        ln = _u(buf[pos : pos + 4])
        if ln <= 0:
            break
        secs[buf[pos + 4]] = buf[pos : pos + ln]
        pos += ln
    return secs


def decode_field(grib: bytes) -> np.ndarray:
    """Decode one CCSDS-packed GRIB2 message to a full field (NaN = missing).

    Blocking (numpy + the pure-Python entropy decoder); run in an executor.
    """
    s = _sections(grib)
    try:
        s3, s5, s6, s7 = s[3], s[5], s[6], s[7]
    except KeyError as err:
        raise DwdRucError(f"missing GRIB section {err}") from err
    if _u(s5[9:11]) != 42:
        raise DwdRucError("not CCSDS (template 5.42) packed")

    gridpts = _u(s3[6:10])
    ndp = _u(s5[5:9])
    ref = struct.unpack(">f", s5[11:15])[0]
    binscale = _smint(_u(s5[15:17]), 16)
    decscale = _smint(_u(s5[17:19]), 16)
    nbits = s5[19]
    cflags = s5[21]
    block = s5[22]
    rsi = _u(s5[23:25])
    bmind = s6[5]
    if cflags & 1:
        raise DwdRucError("signed CCSDS samples not supported")

    n = ndp if bmind == 0 else gridpts
    if nbits == 0:
        # Constant field (e.g. TOT_PREC at forecast hour 0): no coded payload,
        # every present point equals the reference value.
        vals = np.full(n, ref / (10.0**decscale))
    else:
        try:
            raw = ccsds.decode(
                s7[5:], n, nbits, block, rsi, preprocess=bool(cflags & 8)
            )
        except ccsds.CcsdsError as err:
            raise DwdRucError(f"CCSDS decode failed: {err}") from err
        vals = (ref + raw.astype(np.float64) * (2.0**binscale)) / (10.0**decscale)

    if bmind == 0:
        mask = np.unpackbits(np.frombuffer(s6[6:], dtype=np.uint8))[:gridpts]
        full = np.full(gridpts, np.nan)
        full[mask.astype(bool)] = vals
        return full
    if bmind != 255:
        raise DwdRucError(f"unsupported bitmap indicator {bmind}")
    return vals


# --------------------------------------------------------------------------- #
# Engine: run selection, downloads, caching, point + map field access
# --------------------------------------------------------------------------- #
class RucLocalEngine:
    """Shared state for the builtin RUC mode (one instance per config entry).

    Mirrors the sidecar service: decoded fields are cached per model run /
    parameter / forecast hour, the native-grid coordinates (CLAT/CLON) and the
    map resampler are built once, and a stale run's cache is pruned when a
    newer run is used.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._grid: tuple[np.ndarray, np.ndarray] | None = None
        self._resampler = None  # map_render.NativeResampler, built lazily
        self._fields: dict[tuple[str, str, int], np.ndarray] = {}
        self._idx_cache: dict[tuple[float, float], tuple[int, float, float, float]] = {}

    # --- HTTP helpers ------------------------------------------------------ #
    async def _get(self, session: aiohttp.ClientSession, url: str) -> bytes | None:
        try:
            async with asyncio.timeout(_HTTP_TIMEOUT):
                resp = await session.get(url)
                if resp.status == 404:
                    return None
                if resp.status != 200:
                    raise DwdRucError(f"HTTP {resp.status} for {url}")
                return await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise DwdRucError(f"DWD Open Data unreachable: {err}") from err

    async def _get_text(self, session: aiohttp.ClientSession, url: str) -> str:
        data = await self._get(session, url)
        return data.decode("utf-8", "replace") if data else ""

    @staticmethod
    def _step_url(param: str, run: datetime, fhr: int) -> str:
        run_enc = run.strftime("%Y-%m-%dT%H") + "%3A00"
        return f"{RUC_OPENDATA_URL}/{param}/r/{run_enc}/s/PT{fhr:03d}H00M.grib2"

    async def _runs_desc(self, session: aiohttp.ClientSession) -> list[datetime]:
        text = await self._get_text(session, f"{RUC_OPENDATA_URL}/T_2M/r/")
        runs = {
            datetime.strptime(f"{m.group(1)}:{m.group(2)}", "%Y-%m-%dT%H:%M").replace(
                tzinfo=timezone.utc
            )
            for m in _RUN_RE.finditer(text)
        }
        if not runs:
            raise DwdRucError("no ICON-D2-RUC runs published")
        return sorted(runs, reverse=True)

    async def _run_for_step(
        self, session: aiohttp.ClientSession, fhr: int, tries: int = 4
    ) -> datetime:
        """Newest published run that already has forecast step ``fhr``.

        Runs publish their steps incrementally, so a just-started run may not
        contain a requested future step yet — fall back to an older run.
        """
        runs = await self._runs_desc(session)
        run_enc_suffix = f"PT{fhr:03d}H00M.grib2"
        for run in runs[:tries]:
            run_enc = run.strftime("%Y-%m-%dT%H") + "%3A00"
            listing = await self._get_text(
                session, f"{RUC_OPENDATA_URL}/T_2M/r/{run_enc}/s/"
            )
            if run_enc_suffix in listing:
                return run
        return runs[0]

    @staticmethod
    def _auto_hour(run: datetime) -> int:
        delta = (datetime.now(timezone.utc) - run).total_seconds() / 3600.0
        return max(0, min(round(delta), RUC_MAX_FORECAST_HOUR))

    # --- decoded-field access ---------------------------------------------- #
    async def _field(
        self,
        session: aiohttp.ClientSession,
        executor,
        run: datetime,
        param: str,
        fhr: int,
    ) -> np.ndarray | None:
        key = (run.isoformat(), param, fhr)
        field = self._fields.get(key)
        if field is None:
            raw = await self._get(session, self._step_url(param, run, fhr))
            if raw is None:
                return None
            field = await executor(decode_field, raw)
            while len(self._fields) >= _MAX_CACHED_FIELDS:
                self._fields.pop(next(iter(self._fields)))
            self._fields[key] = field
        return field

    def _prune(self, keep_run: datetime) -> None:
        keep = keep_run.isoformat()
        for key in [k for k in self._fields if k[0] != keep]:
            del self._fields[key]

    async def _ensure_grid(
        self, session: aiohttp.ClientSession, executor, run: datetime
    ) -> None:
        if self._grid is not None:
            return
        clat_raw = await self._get(session, self._step_url("CLAT", run, 0))
        clon_raw = await self._get(session, self._step_url("CLON", run, 0))
        if clat_raw is None or clon_raw is None:
            raise DwdRucError("RUC coordinate fields (CLAT/CLON) unavailable")
        clat = await executor(decode_field, clat_raw)
        clon = await executor(decode_field, clon_raw)
        if np.nanmax(np.abs(clat)) < 7:  # radians -> degrees, just in case
            clat, clon = np.degrees(clat), np.degrees(clon)
        self._grid = (clat, clon)

    def _nearest(self, lat: float, lon: float) -> tuple[int, float, float, float]:
        key = (round(lat, 5), round(lon, 5))
        cached = self._idx_cache.get(key)
        if cached is not None:
            return cached
        clat, clon = self._grid
        d2 = (clat - lat) ** 2 + (math.cos(math.radians(lat)) * (clon - lon)) ** 2
        idx = int(np.nanargmin(d2))
        res = (
            idx,
            float(clat[idx]),
            float(clon[idx]),
            float(math.sqrt(d2[idx]) * 111.0),
        )
        self._idx_cache[key] = res
        return res

    # --- public API used by the coordinators ------------------------------- #
    async def point(
        self, session: aiohttp.ClientSession, executor, lat: float, lon: float
    ) -> DwdRucData:
        """Nearest-grid-point values, like the sidecar's ``/`` endpoint."""
        async with self._lock:
            runs = await self._runs_desc(session)
            fhr = self._auto_hour(runs[0])
            run = await self._run_for_step(session, fhr)
            self._prune(run)
            await self._ensure_grid(session, executor, run)
            idx, glat, glon, dist = self._nearest(lat, lon)

            values: dict[str, float] = {}
            for param, kind in RUC_PARAMS.items():
                field = await self._field(session, executor, run, param, fhr)
                if field is None:
                    continue
                v = float(field[idx])
                if v == v:  # not NaN
                    values[param] = round(apply_transform(kind, v), 3)

            if not values:
                raise DwdRucError("no RUC fields available for this step")
            return DwdRucData(
                run=run,
                forecast_hour=fhr,
                valid_time=run + timedelta(hours=fhr),
                grid_lat=round(glat, 4),
                grid_lon=round(glon, 4),
                grid_distance_km=round(dist, 2),
                values=values,
            )

    async def map_fields(
        self,
        session: aiohttp.ClientSession,
        executor,
        layer_params: tuple[str, ...],
        hour: int | None,
    ) -> tuple[dict[str, np.ndarray], "object", datetime, int]:
        """Fields + resampler for one map render (like the sidecar's ``/map``).

        Returns ``(fields, resampler, run, forecast_hour)``; the caller does
        the actual rendering (it owns the tile cache and the label text).
        """
        from . import map_render  # lazy: keeps Pillow off the setup path

        async with self._lock:
            if hour is None:
                runs = await self._runs_desc(session)
                fhr = self._auto_hour(runs[0])
            else:
                fhr = max(0, min(int(hour), RUC_MAX_FORECAST_HOUR))
            run = await self._run_for_step(session, fhr)
            self._prune(run)
            await self._ensure_grid(session, executor, run)
            if self._resampler is None:
                clat, clon = self._grid
                self._resampler = await executor(
                    map_render.NativeResampler, clat, clon
                )

            fields: dict[str, np.ndarray] = {}
            for param in layer_params:
                field = await self._field(session, executor, run, param, fhr)
                if field is not None:
                    fields[param] = field
            if not fields:
                raise DwdRucError("no RUC fields available for this layer/step")
            return fields, self._resampler, run, fhr
