"""Pure-Python fetch + parse of the DWD KONRAD3D convective-cell nowcast.

KONRAD3D (KONvektionsentwicklung in RADarprodukten, 3D) is DWD's operational
detection and tracking of convective cells. Every 5 minutes it publishes a plain
XML file listing each thunderstorm cell in Germany as an object: its outline
polygon, 3D centroid, a severity value, hail/gust/mesocyclone flags, echo top,
cell speed and a 12-step (+5..+60 min) forecast track of centroid positions.

Everything here is stdlib only (``xml.etree`` + ``aiohttp``): no GRIB, no CCSDS,
no numpy, so this module stays importable without the heavy image stack and does
its work without a sidecar. Rendering the cells onto the map lives in
``map_render.py``; this module only handles I/O, parsing and the per-location
summary the sensors consume.

DWD marks absent values with a sentinel (``-1000000000`` and decimal variants)
and absent timestamps with ``not-a-date-time``; both are normalised to ``None``.
"""
from __future__ import annotations

import asyncio
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone

import aiohttp

from .const import (
    KONRAD_APPROACH_KM,
    KONRAD_DIR_URL,
    KONRAD_HAIL_KM,
    KONRAD_MAX_DISTANCE_KM,
    KONRAD_MESO_KM,
    KONRAD_NEARBY_KM,
    KONRAD_SENTINEL_GUARD,
)


class DwdKonradError(Exception):
    """Raised when KONRAD3D data cannot be fetched or parsed."""


_FILE_RE = re.compile(r"KONRAD3D_(\d{8}T\d{6})\.xml")
_HTTP_TIMEOUT = 60


# --------------------------------------------------------------------------- #
# Geometry helpers
# --------------------------------------------------------------------------- #
def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlam / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    """Compass bearing (degrees) from point 1 to point 2."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlam = math.radians(lon2 - lon1)
    y = math.sin(dlam) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dlam)
    return round(math.degrees(math.atan2(y, x)) % 360)


# --------------------------------------------------------------------------- #
# XML value parsing (sentinel-aware)
# --------------------------------------------------------------------------- #
def _num(text: str | None) -> float | None:
    """Parse a float, mapping DWD's missing-value sentinel to None."""
    if text is None:
        return None
    text = text.strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return None if value <= KONRAD_SENTINEL_GUARD else value


def _dt(text: str | None) -> datetime | None:
    """Parse an ISO-8601 UTC timestamp; 'not-a-date-time' -> None."""
    if not text or "not-a-date-time" in text:
        return None
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None


def _find_num(el: ET.Element, path: str) -> float | None:
    return _num(el.findtext(path))


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass
class ForecastPoint:
    """One extrapolated centroid position along a cell's nowcast track."""

    lead_min: int
    lat: float
    lon: float


@dataclass
class Cell:
    """A single convective cell with the attributes we surface."""

    identifier: str
    lat: float
    lon: float
    severity: float | None          # intensity/severity_decimal
    severity_class: int | None      # intensity/severity
    speed_kmh: float | None         # tracking/cell_speed
    echo_top_m: float | None        # geometry/echo_top_msl
    vertical_extent_m: float | None
    area_km2: float | None
    hail_flag: bool                 # intensity/hail_flag
    large_hail_volume: float | None  # hymec/volume_large_hail
    hail_volume_total: float | None  # hymec/volume_hail_total
    gust_flag: bool                 # intensity/gust_flag
    max_gust_kmh: float | None      # intensity/maximum_estimated_wind_gust
    vil: float | None               # intensity/cell_based_VIL
    meso_index: float | None        # mesocyclone/mesocyclone_severity_index
    meso_diameter_km: float | None
    lightning_rate: float | None    # lightning/lightning_rate (flashes/min)
    lightning_density: float | None  # lightning/lightning_density
    lightning_jumps: int
    first_detection: datetime | None
    polygon: list[tuple[float, float]] = field(default_factory=list)  # (lat, lon)
    track: list[ForecastPoint] = field(default_factory=list)

    @property
    def has_hail(self) -> bool:
        return (
            self.hail_flag
            or bool(self.large_hail_volume and self.large_hail_volume > 0)
            or bool(self.hail_volume_total and self.hail_volume_total > 0)
        )

    @property
    def has_mesocyclone(self) -> bool:
        return bool(self.meso_index and self.meso_index > 0) or bool(
            self.meso_diameter_km and self.meso_diameter_km > 0
        )

    @property
    def heading_deg(self) -> int | None:
        """Direction the cell is travelling, from centroid to its first step."""
        if not self.track:
            return None
        first = self.track[0]
        return _bearing(self.lat, self.lon, first.lat, first.lon)


@dataclass
class KonradFile:
    """A parsed KONRAD3D snapshot: its reference time and every cell."""

    reference_time: datetime
    cells: list[Cell]


@dataclass
class KonradPointData:
    """Per-location summary derived from a KONRAD3D snapshot."""

    reference_time: datetime
    nearest: Cell | None
    nearest_distance_km: float | None
    nearest_bearing_deg: int | None       # where to look, from the location
    eta_min: int | None                   # until a track enters KONRAD_APPROACH_KM
    eta_cell: Cell | None
    eta_distance_km: float | None
    cells_nearby: int
    hail: bool
    hail_distance_km: float | None
    mesocyclone: bool
    meso_distance_km: float | None
    nearby: bool


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def _parse_polygon(feat: ET.Element) -> list[tuple[float, float]]:
    poly = feat.find(
        "geometry/polygons_projected/geodetic_coordinates/polygon"
    )
    if poly is None:
        return []
    lat_txt = poly.findtext("latitudes")
    lon_txt = poly.findtext("longitudes")
    if not lat_txt or not lon_txt:
        return []
    try:
        lats = [float(v) for v in lat_txt.split()]
        lons = [float(v) for v in lon_txt.split()]
    except ValueError:
        return []
    return list(zip(lats, lons))


def _parse_track(feat: ET.Element, ref: datetime) -> list[ForecastPoint]:
    track: list[ForecastPoint] = []
    for cf in feat.findall("forecast/centroid_forecasts/centroid_forecast"):
        when = _dt(cf.get("forecast_time"))
        lat = _num(cf.findtext("geodetic_coordinate/latitude"))
        lon = _num(cf.findtext("geodetic_coordinate/longitude"))
        if when is None or lat is None or lon is None:
            continue
        lead = round((when - ref).total_seconds() / 60.0)
        track.append(ForecastPoint(lead, lat, lon))
    track.sort(key=lambda p: p.lead_min)
    return track


def _parse_feature(feat: ET.Element, ref: datetime) -> Cell | None:
    lat = _find_num(feat, "geometry/centroid_3d/geodetic_coordinate/latitude")
    lon = _find_num(feat, "geometry/centroid_3d/geodetic_coordinate/longitude")
    if lat is None or lon is None:
        return None  # a cell without a position is unusable

    sev_class = _find_num(feat, "intensity/severity")
    return Cell(
        identifier=feat.get("identifier", feat.findtext("metadata/identifier", "")),
        lat=lat,
        lon=lon,
        severity=_find_num(feat, "intensity/severity_decimal"),
        severity_class=int(sev_class) if sev_class is not None else None,
        speed_kmh=_find_num(feat, "tracking/cell_speed"),
        echo_top_m=_find_num(feat, "geometry/echo_top_msl"),
        vertical_extent_m=_find_num(feat, "geometry/vertical_extent"),
        area_km2=_find_num(feat, "geometry/covered_area"),
        hail_flag=(_find_num(feat, "intensity/hail_flag") or 0) >= 1,
        large_hail_volume=_find_num(feat, "hymec/volume_large_hail"),
        hail_volume_total=_find_num(feat, "hymec/volume_hail_total"),
        gust_flag=(_find_num(feat, "intensity/gust_flag") or 0) >= 1,
        max_gust_kmh=_find_num(feat, "intensity/maximum_estimated_wind_gust"),
        vil=_find_num(feat, "intensity/cell_based_VIL"),
        meso_index=_find_num(feat, "mesocyclone/mesocyclone_severity_index"),
        meso_diameter_km=_find_num(
            feat, "mesocyclone/mesocyclone_diameter_equivalent"
        ),
        lightning_rate=_find_num(feat, "lightning/lightning_rate"),
        lightning_density=_find_num(feat, "lightning/lightning_density"),
        lightning_jumps=int(
            _find_num(feat, "lightning/number_detected_lightning_jumps") or 0
        ),
        first_detection=_dt(feat.findtext("tracking/reference_time_first_detection")),
        polygon=_parse_polygon(feat),
        track=_parse_track(feat, ref),
    )


def parse_konrad(xml_bytes: bytes) -> KonradFile:
    """Blocking: parse a KONRAD3D XML file into cells (runs in an executor)."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as err:
        raise DwdKonradError(f"invalid KONRAD3D XML: {err}") from err

    cells_el = root.find("cells")
    ref = None
    if cells_el is not None:
        ref = _dt(cells_el.get("reference_time"))
    if ref is None:
        ref = _dt(root.findtext("head/metadata/reference_time"))
    if ref is None:
        raise DwdKonradError("KONRAD3D file has no reference time")

    cells: list[Cell] = []
    if cells_el is not None:
        for feat in cells_el.findall("feature"):
            cell = _parse_feature(feat, ref)
            if cell is not None:
                cells.append(cell)
    return KonradFile(reference_time=ref, cells=cells)


# --------------------------------------------------------------------------- #
# Per-location summary
# --------------------------------------------------------------------------- #
def _cell_eta(cell: Cell, lat: float, lon: float) -> tuple[int, float] | None:
    """First lead time (min) at which the cell's track enters the approach ring.

    Returns (lead_min, distance_km at that step), or None if the cell never
    comes within KONRAD_APPROACH_KM over its forecast horizon. Lead 0 is the
    current centroid, so a cell already on top of the location yields 0.
    """
    steps: list[tuple[int, float, float]] = [(0, cell.lat, cell.lon)]
    steps += [(p.lead_min, p.lat, p.lon) for p in cell.track]
    for lead, plat, plon in steps:
        dist = _haversine(lat, lon, plat, plon)
        if dist <= KONRAD_APPROACH_KM:
            return lead, dist
    return None


def build_point_data(kfile: KonradFile, lat: float, lon: float) -> KonradPointData:
    """Reduce a snapshot to the per-location facts the entities expose."""
    scored = [
        (_haversine(lat, lon, c.lat, c.lon), c) for c in kfile.cells
    ]
    relevant = sorted(
        (t for t in scored if t[0] <= KONRAD_MAX_DISTANCE_KM), key=lambda t: t[0]
    )

    nearest = relevant[0][1] if relevant else None
    nearest_dist = relevant[0][0] if relevant else None
    nearest_bearing = (
        _bearing(lat, lon, nearest.lat, nearest.lon) if nearest is not None else None
    )

    # Earliest arrival across every cell whose track enters the approach ring.
    eta_min: int | None = None
    eta_cell: Cell | None = None
    eta_dist: float | None = None
    for _dist, cell in scored:
        hit = _cell_eta(cell, lat, lon)
        if hit is None:
            continue
        lead, at_dist = hit
        if eta_min is None or lead < eta_min:
            eta_min, eta_cell, eta_dist = lead, cell, at_dist

    hail_dist = min(
        (d for d, c in scored if c.has_hail and d <= KONRAD_HAIL_KM),
        default=None,
    )
    meso_dist = min(
        (d for d, c in scored if c.has_mesocyclone and d <= KONRAD_MESO_KM),
        default=None,
    )

    nearby = (nearest_dist is not None and nearest_dist <= KONRAD_NEARBY_KM) or (
        eta_min is not None
    )

    return KonradPointData(
        reference_time=kfile.reference_time,
        nearest=nearest,
        nearest_distance_km=nearest_dist,
        nearest_bearing_deg=nearest_bearing,
        eta_min=eta_min,
        eta_cell=eta_cell,
        eta_distance_km=eta_dist,
        cells_nearby=len(relevant),
        hail=hail_dist is not None,
        hail_distance_km=hail_dist,
        mesocyclone=meso_dist is not None,
        meso_distance_km=meso_dist,
        nearby=nearby,
    )


# --------------------------------------------------------------------------- #
# Fetch
# --------------------------------------------------------------------------- #
async def _get_text(session: aiohttp.ClientSession, url: str) -> str:
    async with asyncio.timeout(_HTTP_TIMEOUT):
        resp = await session.get(url)
        if resp.status != 200:
            raise DwdKonradError(f"HTTP {resp.status} for {url}")
        return await resp.text()


async def async_latest_url(session: aiohttp.ClientSession) -> str:
    """Resolve the newest KONRAD3D file from the directory listing."""
    try:
        listing = await _get_text(session, KONRAD_DIR_URL)
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise DwdKonradError(f"KONRAD3D listing failed: {err}") from err
    stamps = _FILE_RE.findall(listing)
    if not stamps:
        raise DwdKonradError("no KONRAD3D files published")
    return f"{KONRAD_DIR_URL}KONRAD3D_{max(stamps)}.xml"


async def async_download_url(session: aiohttp.ClientSession, url: str) -> bytes:
    """Download a specific KONRAD3D XML file (raw bytes)."""
    try:
        async with asyncio.timeout(_HTTP_TIMEOUT):
            resp = await session.get(url)
            if resp.status != 200:
                raise DwdKonradError(f"HTTP {resp.status} for {url}")
            return await resp.read()
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise DwdKonradError(f"KONRAD3D download failed: {err}") from err


async def async_fetch_xml(session: aiohttp.ClientSession) -> bytes:
    """Download the newest KONRAD3D XML file (raw bytes)."""
    return await async_download_url(session, await async_latest_url(session))


async def async_fetch_point(
    session: aiohttp.ClientSession,
    latitude: float,
    longitude: float,
    executor,
) -> KonradPointData:
    """Fetch the newest snapshot and summarise it for (lat, lon)."""
    raw = await async_fetch_xml(session)
    kfile = await executor(parse_konrad, raw)
    return build_point_data(kfile, latitude, longitude)
