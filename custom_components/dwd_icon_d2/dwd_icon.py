"""Pure-Python fetch + decode of raw ICON-D2 GRIB2 from DWD Open Data.

No native GRIB libraries required: ICON-D2 single-level files use GRIB2 data
representation template 0 (grid-point simple packing), which we unpack for a
single grid point (the configured location) directly.
"""
from __future__ import annotations

import asyncio
import bz2
import re
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import aiohttp

from .const import (
    DWD_BASE_URL,
    DWD_MAX_FORECAST_HOUR,
    DWD_PARAMS,
    apply_transform,
)

_LISTING_RE_TMPL = (
    r"icon-d2_germany_regular-lat-lon_single-level_"
    r"(?P<run>\d{{10}})_(?P<fhr>\d{{3}})_[^\"'<>]*?{param}\.grib2\.bz2"
)


class DwdIconError(Exception):
    """Raised when DWD data cannot be fetched or decoded."""


@dataclass
class DwdIconData:
    """Decoded ICON-D2 values at the target point plus provenance."""

    run: datetime  # model run start (UTC)
    forecast_hour: int
    valid_time: datetime  # UTC
    values: dict[str, float] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# GRIB2 decoding (pure Python)
# --------------------------------------------------------------------------- #
def _smint(raw: int, bits: int) -> int:
    """Decode a GRIB2 sign-magnitude signed integer."""
    sign = raw >> (bits - 1)
    mag = raw & ((1 << (bits - 1)) - 1)
    return -mag if sign else mag


def _parse_sections(buf: bytes) -> dict[int, bytes]:
    if buf[:4] != b"GRIB":
        raise DwdIconError("not a GRIB message")
    if buf[7] != 2:
        raise DwdIconError("not GRIB edition 2")
    total = int.from_bytes(buf[8:16], "big")
    pos = 16
    secs: dict[int, bytes] = {}
    while pos < total - 4:
        if buf[pos : pos + 4] == b"7777":
            break
        length = int.from_bytes(buf[pos : pos + 4], "big")
        if length <= 0:
            break
        secs[buf[pos + 4]] = buf[pos : pos + length]
        pos += length
    return secs


def _grid_index(sec3: bytes, lat: float, lon: float) -> int:
    """Return the scan-order index of the grid point nearest (lat, lon)."""
    if int.from_bytes(sec3[12:14], "big") != 0:
        raise DwdIconError("unsupported grid definition template")
    ni = int.from_bytes(sec3[30:34], "big")
    nj = int.from_bytes(sec3[34:38], "big")
    la1 = _smint(int.from_bytes(sec3[46:50], "big"), 32) * 1e-6
    lo1 = _smint(int.from_bytes(sec3[50:54], "big"), 32) * 1e-6
    di = int.from_bytes(sec3[63:67], "big") * 1e-6
    dj = int.from_bytes(sec3[67:71], "big") * 1e-6
    scan = sec3[71]
    i_neg = scan & 0x80
    j_pos = scan & 0x40
    j_consecutive = scan & 0x20

    q_lon = lon + 360.0 if lon < lo1 else lon
    i = round((lo1 - q_lon) / di) if i_neg else round((q_lon - lo1) / di)
    j = round((lat - la1) / dj) if j_pos else round((la1 - lat) / dj)
    if not (0 <= i < ni and 0 <= j < nj):
        raise DwdIconError(f"point outside grid (i={i}, j={j})")
    return i * nj + j if j_consecutive else j * ni + i


def _read_bits(payload: bytes, bit_offset: int, nbits: int) -> int:
    if nbits == 0:
        return 0
    byte_off = bit_offset // 8
    end_byte = (bit_offset + nbits + 7) // 8
    chunk = int.from_bytes(payload[byte_off:end_byte], "big")
    total_bits = (end_byte - byte_off) * 8
    right = total_bits - (bit_offset - byte_off * 8 + nbits)
    return (chunk >> right) & ((1 << nbits) - 1)


def decode_point(grib: bytes, lat: float, lon: float) -> float:
    """Decode the value of a single-message GRIB2 field at (lat, lon)."""
    secs = _parse_sections(grib)
    try:
        sec3, sec5, sec6, sec7 = secs[3], secs[5], secs[6], secs[7]
    except KeyError as err:
        raise DwdIconError(f"missing GRIB section {err}") from err

    n = _grid_index(sec3, lat, lon)

    if int.from_bytes(sec5[9:11], "big") != 0:
        raise DwdIconError("unsupported data representation template")
    ref = struct.unpack(">f", sec5[11:15])[0]
    binscale = _smint(int.from_bytes(sec5[15:17], "big"), 16)
    decscale = _smint(int.from_bytes(sec5[17:19], "big"), 16)
    nbits = sec5[19]

    bm_ind = sec6[5]
    if bm_ind == 0:
        bitmap = sec6[6:]
        byte_i, bit_i = n // 8, n % 8
        if not (bitmap[byte_i] >> (7 - bit_i)) & 1:
            return float("nan")
        rank = bin(int.from_bytes(bitmap[:byte_i], "big")).count("1") if byte_i else 0
        if bit_i:
            rank += bin(bitmap[byte_i] >> (8 - bit_i)).count("1")
    elif bm_ind == 255:
        rank = n
    else:
        raise DwdIconError(f"unsupported bitmap indicator {bm_ind}")

    packed = _read_bits(sec7[5:], rank * nbits, nbits)
    return (ref + packed * (2.0**binscale)) / (10.0**decscale)


def decompress_and_decode(raw_bz2: bytes, lat: float, lon: float) -> float:
    """Blocking helper (run in executor): bunzip then decode a point."""
    return decode_point(bz2.decompress(raw_bz2), lat, lon)


# --------------------------------------------------------------------------- #
# Fetch orchestration
# --------------------------------------------------------------------------- #
def _dir_url(run_hour: int, param: str) -> str:
    return f"{DWD_BASE_URL}/{run_hour:02d}/{param}/"


async def _list_dir(session: aiohttp.ClientSession, url: str) -> str:
    async with asyncio.timeout(30):
        resp = await session.get(url)
        if resp.status == 404:
            return ""
        if resp.status != 200:
            raise DwdIconError(f"HTTP {resp.status} for {url}")
        return await resp.text()


def _candidate_runs(now: datetime) -> list[datetime]:
    floor_hour = (now.hour // 3) * 3
    base = now.replace(hour=floor_hour, minute=0, second=0, microsecond=0)
    return [base - timedelta(hours=3 * i) for i in range(5)]


async def _select_run(
    session: aiohttp.ClientSession, now: datetime
) -> tuple[datetime, int]:
    """Pick the newest published run and the forecast hour valid nearest now."""
    pattern = re.compile(_LISTING_RE_TMPL.format(param="t_2m"))
    for run_dt in _candidate_runs(now):
        listing = await _list_dir(session, _dir_url(run_dt.hour, "t_2m"))
        if not listing:
            continue
        run_str = run_dt.strftime("%Y%m%d%H")
        fhrs = sorted(
            {
                int(m.group("fhr"))
                for m in pattern.finditer(listing)
                if m.group("run") == run_str
            }
        )
        if not fhrs:
            continue
        target = (now - run_dt).total_seconds() / 3600.0
        fhr = min(
            (f for f in fhrs if f <= DWD_MAX_FORECAST_HOUR),
            key=lambda f: abs(f - target),
        )
        return run_dt, fhr
    raise DwdIconError("no published ICON-D2 run found on DWD Open Data")


async def _fetch_param(
    session: aiohttp.ClientSession,
    run_dt: datetime,
    fhr: int,
    param: str,
    lat: float,
    lon: float,
    executor,
) -> float | None:
    """Download and decode one parameter at the target point."""
    run_str = run_dt.strftime("%Y%m%d%H")
    filename = (
        f"icon-d2_germany_regular-lat-lon_single-level_"
        f"{run_str}_{fhr:03d}_2d_{param}.grib2.bz2"
    )
    url = _dir_url(run_dt.hour, param) + filename

    async with asyncio.timeout(60):
        resp = await session.get(url)
        if resp.status == 404:
            # Fall back to scanning the directory for the exact filename token.
            listing = await _list_dir(session, _dir_url(run_dt.hour, param))
            pattern = re.compile(_LISTING_RE_TMPL.format(param=re.escape(param)))
            match = next(
                (
                    m
                    for m in pattern.finditer(listing)
                    if m.group("run") == run_str and int(m.group("fhr")) == fhr
                ),
                None,
            )
            if match is None:
                return None
            resp = await session.get(_dir_url(run_dt.hour, param) + match.group(0))
        if resp.status != 200:
            raise DwdIconError(f"HTTP {resp.status} for {url}")
        raw = await resp.read()

    return await executor(decompress_and_decode, raw, lat, lon)


async def async_fetch(
    session: aiohttp.ClientSession,
    latitude: float,
    longitude: float,
    executor,
    previous: DwdIconData | None = None,
) -> DwdIconData:
    """Fetch the configured DWD parameters at the target point.

    If ``previous`` already holds the newest run and forecast hour, it is
    returned unchanged to avoid re-downloading several MB of GRIB2.
    """
    now = datetime.now(timezone.utc)
    run_dt, fhr = await _select_run(session, now)
    if (
        previous is not None
        and previous.run == run_dt
        and previous.forecast_hour == fhr
    ):
        return previous

    values: dict[str, float] = {}
    for param, (_name, _unit, kind) in DWD_PARAMS.items():
        try:
            raw = await _fetch_param(
                session, run_dt, fhr, param, latitude, longitude, executor
            )
        except DwdIconError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise DwdIconError(f"{param}: {err}") from err
        if raw is None or raw != raw:  # missing or NaN
            continue
        values[param] = apply_transform(kind, raw)

    if not values:
        raise DwdIconError("no parameters could be decoded")

    return DwdIconData(
        run=run_dt,
        forecast_hour=fhr,
        valid_time=run_dt + timedelta(hours=fhr),
        values=values,
    )


async def async_latest_run(session: aiohttp.ClientSession) -> datetime:
    """Return the newest published ICON-D2 run (UTC)."""
    run_dt, _fhr = await _select_run(session, datetime.now(timezone.utc))
    return run_dt


async def async_download_grib(
    session: aiohttp.ClientSession, run_dt: datetime, fhr: int, param: str
) -> bytes | None:
    """Download the compressed GRIB2 (.bz2) bytes for one parameter/step."""
    run_str = run_dt.strftime("%Y%m%d%H")
    filename = (
        f"icon-d2_germany_regular-lat-lon_single-level_"
        f"{run_str}_{fhr:03d}_2d_{param}.grib2.bz2"
    )
    dir_url = _dir_url(run_dt.hour, param)
    async with asyncio.timeout(60):
        resp = await session.get(dir_url + filename)
        if resp.status == 404:
            listing = await _list_dir(session, dir_url)
            pattern = re.compile(_LISTING_RE_TMPL.format(param=re.escape(param)))
            match = next(
                (
                    m
                    for m in pattern.finditer(listing)
                    if m.group("run") == run_str and int(m.group("fhr")) == fhr
                ),
                None,
            )
            if match is None:
                return None
            resp = await session.get(dir_url + match.group(0))
        if resp.status != 200:
            raise DwdIconError(f"HTTP {resp.status} for {dir_url}{filename}")
        return await resp.read()
