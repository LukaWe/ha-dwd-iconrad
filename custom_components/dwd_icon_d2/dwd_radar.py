"""Pure-Python fetch + decode of the DWD RV radar nowcast.

The RV product is a 5-minute precipitation nowcast on the 1 km DE1200 grid,
published every 5 minutes and reaching +120 min in 5-minute steps. It ships as
a single uncompressed ``composite_rv_LATEST.tar`` holding 25 ODIM_H5 members
(lead 000..120). No native libraries are needed: the bundled ``hdf5.py`` reads
each member's deflated ``uint32`` grid (stored north row first;
``raw * gain + offset`` = precip in mm per 5 min, ``undetect`` = dry,
``nodata`` = outside the radar composite).

The full-grid decode and rendering live in ``map_render.py`` (numpy/Pillow);
this module only handles I/O, the archive layout and single-point extraction,
so it stays importable without the heavy image stack (mirrors ``dwd_icon.py``).
"""
from __future__ import annotations

import asyncio
import io
import math
import tarfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import aiohttp

from . import hdf5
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
# ODIM_H5 members + archive parsing
# --------------------------------------------------------------------------- #
_DATA = "dataset1/data1"  # the single quantity (ACRR, 5-minute sum) per member


@dataclass
class RadarMember:
    """One forecast step: its lead time and the ODIM_H5 file holding it."""

    lead_min: int
    h5: hdf5.H5File  # metadata parsed; the grid is inflated by read_grid()


@dataclass
class RadarTar:
    """A decoded RV archive: the analysis run plus every forecast step."""

    run: datetime  # analysis time (UTC); step lead 0 is valid at this time
    members: dict[int, RadarMember]
    stations: int


@dataclass
class RadarGrid:
    """One step's raw samples plus the ODIM scaling to mm per 5 min."""

    samples: hdf5.Dataset  # (NROWS, NCOLS), row 0 = NORTH edge (ODIM order)
    gain: float
    offset: float
    nodata: float
    undetect: float


def _odim_time(date: str, time: str) -> datetime:
    return datetime.strptime(date + time, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def _parse_meta(h5: hdf5.H5File) -> tuple[datetime, int, int]:
    """(run, lead minutes, contributing radar count) of one member."""
    what = h5.attrs("what")
    run = _odim_time(what["date"], what["time"])
    step = h5.attrs("dataset1/what")
    valid = _odim_time(step["enddate"], step["endtime"])
    lead = round((valid - run).total_seconds() / 60)
    nodes = h5.attrs("how").get("nodes", "")  # "'deasb','deboo',..."
    stations = len([n for n in nodes.split(",") if n.strip(" '")])
    return run, lead, stations


def parse_tar(raw: bytes) -> RadarTar:
    """Blocking: open the RV archive and index every forecast step.

    Runs in an executor. Only each member's HDF5 metadata is read here; the
    ~5 MB grid per step is inflated on demand by :func:`read_grid`, so a caller
    needing one step never expands all 25.
    """
    members: dict[int, RadarMember] = {}
    run: datetime | None = None
    stations = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
            for info in tar.getmembers():
                if not info.isfile():
                    continue
                handle = tar.extractfile(info)
                if handle is None:
                    continue
                h5 = hdf5.H5File(handle.read())
                run, lead, st = _parse_meta(h5)
                stations = max(stations, st)
                members[lead] = RadarMember(lead, h5)
    except tarfile.TarError as err:
        raise DwdRadarError(f"corrupt RV archive: {err}") from err
    except (hdf5.Hdf5Error, KeyError, ValueError) as err:
        raise DwdRadarError(f"unreadable RV member: {err}") from err

    if run is None or not members:
        raise DwdRadarError("no ODIM members in RV archive")
    return RadarTar(run=run, members=members, stations=stations)


def read_grid(member: RadarMember) -> RadarGrid:
    """Blocking: inflate one step's sample grid."""
    try:
        what = member.h5.attrs(f"{_DATA}/what")
        samples = member.h5.dataset(f"{_DATA}/data")
        grid = RadarGrid(
            samples,
            float(what["gain"]),
            float(what["offset"]),
            float(what["nodata"]),
            float(what["undetect"]),
        )
    except (hdf5.Hdf5Error, KeyError) as err:
        raise DwdRadarError(f"unreadable RV grid: {err}") from err
    if samples.shape != (NROWS, NCOLS):
        raise DwdRadarError(f"unexpected RV grid shape {samples.shape}")
    return grid


def _cell_value(grid: RadarGrid, row: int, col: int) -> float | None:
    """Precip (mm per 5 min) at one cell, or None where there is no coverage."""
    raw = grid.samples.item(NROWS - 1 - row, col)  # ODIM stores north first
    if raw == grid.nodata:
        return None
    if raw == grid.undetect:
        return 0.0
    return raw * grid.gain + grid.offset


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
        mm5 = _cell_value(read_grid(tar.members[lead]), row, col)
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
