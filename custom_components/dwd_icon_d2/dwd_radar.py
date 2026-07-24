"""Pure-Python fetch + decode of the DWD RADOLAN RV radar nowcast.

The RV product is a 5-minute precipitation nowcast on the 1 km DE1200 grid,
published every 5 minutes and reaching +120 min in 5-minute steps. It ships as
a single ``DE1200_RV_LATEST.tar.bz2`` holding 25 RADOLAN binary members (lead
000..120). No native libraries are needed: each member is an ASCII header
terminated by ETX (0x03) followed by row-major little-endian ``uint16`` samples
(``value & 0x0FFF`` = precip in 0.01 mm per 5 min; ``value & 0x2000`` marks
cells outside the radar composite).

The full-grid decode and rendering live in ``map_render.py`` (numpy/Pillow);
this module only handles I/O, the archive layout and single-point extraction,
so it stays importable without the heavy image stack (mirrors ``dwd_icon.py``).
"""
from __future__ import annotations

import asyncio
import bz2
import io
import math
import re
import tarfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import aiohttp

from .const import RADAR_LATEST_URL


class DwdRadarError(Exception):
    """Raised when radar data cannot be fetched or decoded."""


# --------------------------------------------------------------------------- #
# DE1200 polar-stereographic grid (ported from wradlib)
# --------------------------------------------------------------------------- #
# The same constants are mirrored (vectorised) in map_render.py for rendering.
_ER = 6370.040                # earth radius, km
_PHI0 = math.radians(60.0)    # standard parallel
_LAM0 = 10.0                  # central meridian, deg E
_J0, _I0 = 470, 600           # DE1200 offset of the 9E/51N reference pixel
_RES = 1.0                    # grid spacing, km
NROWS, NCOLS = 1200, 1100     # DE1200 dimensions (rows south->north, cols west->east)
NODATA_FLAG = 0x2000          # high-nibble bit marking "no radar coverage"


def _radolan_xy(lon: float, lat: float) -> tuple[float, float]:
    """Forward polar-stereographic projection: (lon, lat) -> (x, y) in km."""
    phi = math.radians(lat)
    lam = math.radians(lon - _LAM0)
    m = (1.0 + math.sin(_PHI0)) / (1.0 + math.sin(phi))
    return (
        _ER * m * math.cos(phi) * math.sin(lam),
        -_ER * m * math.cos(phi) * math.cos(lam),
    )


_REF_X, _REF_Y = _radolan_xy(9.0, 51.0)
_X_LL = _REF_X - _J0          # projected x of column 0 (west edge)
_Y_LL = _REF_Y - _I0          # projected y of row 0 (south edge)


def latlon_to_cell(lat: float, lon: float) -> tuple[int, int] | None:
    """Return (row, col) of the DE1200 cell nearest (lat, lon), or None."""
    x, y = _radolan_xy(lon, lat)
    col = round((x - _X_LL) / _RES)
    row = round((y - _Y_LL) / _RES)
    if 0 <= row < NROWS and 0 <= col < NCOLS:
        return row, col
    return None


def cell_center(row: int, col: int) -> tuple[float, float]:
    """Inverse projection: approximate (lat, lon) of a DE1200 cell centre."""
    x = _X_LL + col * _RES
    y = _Y_LL + row * _RES
    lon = math.degrees(math.atan2(x, -y)) + _LAM0
    rho = math.hypot(x, y)
    phi = math.pi / 2.0 - 2.0 * math.atan(rho / (_ER * (1.0 + math.sin(_PHI0))))
    return math.degrees(phi), lon


def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlam / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# --------------------------------------------------------------------------- #
# RADOLAN header + archive parsing
# --------------------------------------------------------------------------- #
# RV<DD><HH><MM><id:5><MM><YY> ... VV<lead> ... <station,station,...>
_HDR_RE = re.compile(r"^\w\w(\d\d)(\d\d)(\d\d)\d{5}(\d\d)(\d\d)")
_VV_RE = re.compile(r"VV\s*(\d+)")
_STATIONS_RE = re.compile(r"<([^>]*)>")


@dataclass
class RadarMember:
    """One RADOLAN forecast step: its lead time and the raw payload."""

    lead_min: int
    payload: bytes
    header_len: int  # bytes up to and including the ETX terminator


@dataclass
class RadarTar:
    """A decoded RV archive: the analysis run plus every forecast step."""

    run: datetime  # analysis time (UTC); step lead 0 is valid at this time
    members: dict[int, RadarMember]
    stations: int


def _parse_header(hdr: str) -> tuple[datetime, int, int]:
    m = _HDR_RE.match(hdr)
    if not m:
        raise DwdRadarError("unrecognised RADOLAN header")
    dd, hh, mm, mo, yr = (int(g) for g in m.groups())
    run = datetime(2000 + yr, mo, dd, hh, mm, tzinfo=timezone.utc)
    vv = _VV_RE.search(hdr)
    lead = int(vv.group(1)) if vv else 0
    st = _STATIONS_RE.search(hdr)
    stations = len([s for s in st.group(1).split(",") if s]) if st else 0
    return run, lead, stations


def parse_tar(raw_bz2: bytes) -> RadarTar:
    """Blocking: bunzip the RV archive and index every forecast step.

    Runs in an executor — bz2 expands ~500 KB to ~66 MB (25 x 2.64 MB); the
    caller extracts what it needs and lets the archive go out of scope.
    """
    try:
        tar_bytes = bz2.decompress(raw_bz2)
    except (OSError, ValueError) as err:
        raise DwdRadarError(f"bz2 decompress failed: {err}") from err

    members: dict[int, RadarMember] = {}
    run: datetime | None = None
    stations = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes)) as tar:
            for info in tar.getmembers():
                if not info.isfile():
                    continue
                handle = tar.extractfile(info)
                if handle is None:
                    continue
                payload = handle.read()
                etx = payload.find(b"\x03")
                if etx < 0:
                    continue
                hdr = payload[:etx].decode("latin1", "replace")
                run, lead, st = _parse_header(hdr)
                stations = max(stations, st)
                members[lead] = RadarMember(lead, payload, etx + 1)
    except tarfile.TarError as err:
        raise DwdRadarError(f"corrupt RV archive: {err}") from err

    if run is None or not members:
        raise DwdRadarError("no RADOLAN members in RV archive")
    return RadarTar(run=run, members=members, stations=stations)


def _cell_value(member: RadarMember, row: int, col: int) -> float | None:
    """Precip (mm per 5 min) at one cell, or None where there is no coverage."""
    off = member.header_len + (row * NCOLS + col) * 2
    raw = member.payload[off] | (member.payload[off + 1] << 8)
    if raw & NODATA_FLAG:
        return None
    return (raw & 0x0FFF) * 0.01


# --------------------------------------------------------------------------- #
# Point nowcast (for the radar sensors)
# --------------------------------------------------------------------------- #
@dataclass
class RadarData:
    """Per-location nowcast: mm/h at every 5-minute step out to +2 h."""

    run: datetime
    series: list[tuple[int, float | None]]  # (lead_min, mm/h)
    grid_lat: float
    grid_lon: float
    grid_distance_km: float


def build_point_data(tar: RadarTar, lat: float, lon: float) -> RadarData:
    """Extract the rain-rate series at (lat, lon) from a parsed archive."""
    cell = latlon_to_cell(lat, lon)
    if cell is None:
        raise DwdRadarError("location is outside the DE1200 radar grid")
    row, col = cell
    series: list[tuple[int, float | None]] = []
    for lead in sorted(tar.members):
        mm5 = _cell_value(tar.members[lead], row, col)
        series.append((lead, None if mm5 is None else round(mm5 * 12.0, 2)))
    clat, clon = cell_center(row, col)
    return RadarData(
        run=tar.run,
        series=series,
        grid_lat=clat,
        grid_lon=clon,
        grid_distance_km=_haversine(lat, lon, clat, clon),
    )


# --------------------------------------------------------------------------- #
# Fetch
# --------------------------------------------------------------------------- #
async def async_fetch_tar(session: aiohttp.ClientSession) -> bytes:
    """Download the newest RV archive (compressed bytes)."""
    try:
        async with asyncio.timeout(60):
            resp = await session.get(RADAR_LATEST_URL)
            if resp.status != 200:
                raise DwdRadarError(f"HTTP {resp.status} for RV_LATEST")
            return await resp.read()
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise DwdRadarError(f"RV download failed: {err}") from err


async def async_fetch_point(
    session: aiohttp.ClientSession,
    latitude: float,
    longitude: float,
    executor,
) -> RadarData:
    """Fetch the archive and return the point nowcast for (lat, lon)."""
    raw = await async_fetch_tar(session)
    tar = await executor(parse_tar, raw)
    return build_point_data(tar, latitude, longitude)


def valid_time(run: datetime, lead_min: int) -> datetime:
    """Valid time of a forecast step."""
    return run + timedelta(minutes=lead_min)
