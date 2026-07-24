"""Data update coordinators for the DWD ICON-D2 integration."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import dwd_icon, dwd_konrad, dwd_radar, dwd_ruc, open_meteo
from .shared_fetch import SharedFetch
from .const import (
    DOMAIN,
    DWD_INTERVAL,
    DWD_MAX_FORECAST_HOUR,
    KONRAD_INTERVAL,
    MAP_AREAS,
    MAP_DEFAULT_AREA,
    MAP_DEFAULT_LAYER,
    MAP_INTERVAL,
    MAP_LAYERS,
    MAP_TILE_SUBDIR,
    OPEN_METEO_INTERVAL,
    RADAR_INTERVAL,
    RUC_INTERVAL,
    RUC_MAP_LAYERS,
)

_LOGGER = logging.getLogger(__name__)


class OpenMeteoCoordinator(DataUpdateCoordinator[open_meteo.OpenMeteoData]):
    """Polls Open-Meteo's DWD ICON-D2 endpoint for the weather card."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        latitude: float,
        longitude: float,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_open_meteo",
            update_interval=OPEN_METEO_INTERVAL,
        )
        self._latitude = latitude
        self._longitude = longitude

    async def _async_update_data(self) -> open_meteo.OpenMeteoData:
        session = async_get_clientsession(self.hass)
        try:
            return await open_meteo.async_fetch(
                session, self._latitude, self._longitude
            )
        except open_meteo.OpenMeteoError as err:
            raise UpdateFailed(f"Open-Meteo: {err}") from err


class DwdIconCoordinator(DataUpdateCoordinator[dwd_icon.DwdIconData]):
    """Downloads and decodes raw ICON-D2 GRIB2 from DWD Open Data."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        latitude: float,
        longitude: float,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_dwd_icon",
            update_interval=DWD_INTERVAL,
        )
        self._latitude = latitude
        self._longitude = longitude

    async def _async_update_data(self) -> dwd_icon.DwdIconData:
        session = async_get_clientsession(self.hass)
        try:
            return await dwd_icon.async_fetch(
                session,
                self._latitude,
                self._longitude,
                self.hass.async_add_executor_job,
                previous=self.data,
            )
        except dwd_icon.DwdIconError as err:
            raise UpdateFailed(f"DWD Open Data: {err}") from err


class RucCoordinator(DataUpdateCoordinator[dwd_ruc.DwdRucData]):
    """Hourly ICON-D2-RUC point values.

    Two interchangeable sources produce the same data shape: the decoder
    sidecar (HTTP, compiled libaec) or the builtin engine (bundled pure-Python
    CCSDS decoder running in an executor thread).
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        latitude: float,
        longitude: float,
        sidecar_url: str | None = None,
        engine=None,  # dwd_ruc_local.RucLocalEngine in builtin mode
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_ruc",
            update_interval=RUC_INTERVAL,
        )
        self._lat = latitude
        self._lon = longitude
        self._engine = engine
        self._fetcher = (
            dwd_ruc.RucFetcher(latitude, longitude, sidecar_url)
            if engine is None
            else None
        )

    @property
    def decoder_source(self) -> str:
        """Which decoder feeds this coordinator (shown as an attribute)."""
        return "builtin" if self._engine is not None else "sidecar"

    async def _async_update_data(self) -> dwd_ruc.DwdRucData:
        session = async_get_clientsession(self.hass)
        try:
            if self._engine is not None:
                return await self._engine.point(
                    session, self.hass.async_add_executor_job, self._lat, self._lon
                )
            return await self._fetcher.fetch(session)
        except dwd_ruc.DwdRucError as err:
            raise UpdateFailed(f"ICON-D2-RUC: {err}") from err


@dataclass
class RucMapResult:
    """A RUC map PNG fetched from the sidecar plus the controls used."""

    png: bytes
    rendered_at: datetime
    layer: str
    area: str
    forecast_hour: int | None


def _render_ruc_local(
    fields: dict,
    resampler,
    center_lat: float,
    center_lon: float,
    half_lat: float,
    half_lon: float,
    zoom: int,
    tile_dir: str,
    label: str,
    layer: str,
    place: str,
) -> bytes:
    """Blocking: render a builtin-mode RUC map (runs in executor)."""
    from . import map_render  # lazy: keeps numpy/Pillow off the load path

    cfg = map_render.MapConfig(
        center_lat, center_lon, half_lat, half_lon, zoom, tile_dir
    )
    return map_render.render_ruc_native(fields, resampler, cfg, label, layer, place)


class RucMapCoordinator(DataUpdateCoordinator[RucMapResult]):
    """The hourly ICON-D2-RUC map.

    Sidecar mode fetches the finished PNG over HTTP; builtin mode decodes the
    native-grid fields in-process and renders the same map locally.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        latitude: float,
        longitude: float,
        place: str,
        sidecar_url: str | None = None,
        engine=None,  # dwd_ruc_local.RucLocalEngine in builtin mode
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_ruc_map",
            update_interval=RUC_INTERVAL,
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=0.5, immediate=True
            ),
        )
        self._lat = latitude
        self._lon = longitude
        self._place = place
        self._engine = engine
        self._base = (
            sidecar_url.rstrip("/") + "/map" if sidecar_url is not None else None
        )
        self._tile_dir = hass.config.path(MAP_TILE_SUBDIR)
        self.lead_hour: int | None = None  # None = auto (track now)
        self.layer = MAP_DEFAULT_LAYER
        self.area = MAP_DEFAULT_AREA

    @property
    def decoder_source(self) -> str:
        """Which decoder renders this map (shown as an attribute)."""
        return "builtin" if self._engine is not None else "sidecar"

    def set_lead_hour(self, hour: int | None) -> None:
        self.lead_hour = hour

    def set_layer(self, layer: str) -> None:
        self.layer = layer

    def set_area(self, area: str) -> None:
        self.area = area

    async def _fetch_sidecar_png(self, session) -> bytes:
        params = {
            "lat": f"{self._lat:.5f}",
            "lon": f"{self._lon:.5f}",
            "layer": self.layer,
            "area": self.area,
            "hour": "auto" if self.lead_hour is None else str(self.lead_hour),
            "name": self._place,
        }
        try:
            async with asyncio.timeout(150):
                resp = await session.get(self._base, params=params)
                if resp.status != 200:
                    text = await resp.text()
                    raise UpdateFailed(f"RUC map sidecar: HTTP {resp.status}: {text[:200]}")
                return await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise UpdateFailed(f"RUC map sidecar unreachable: {err}") from err

    async def _render_builtin_png(self, session) -> bytes:
        from .const import RUC_LAYER_PARAMS
        from .dwd_ruc import DwdRucError

        try:
            fields, resampler, run, fhr = await self._engine.map_fields(
                session,
                self.hass.async_add_executor_job,
                RUC_LAYER_PARAMS[self.layer],
                self.lead_hour,
            )
        except DwdRucError as err:
            raise UpdateFailed(f"ICON-D2-RUC: {err}") from err

        valid = run + timedelta(hours=fhr)
        label = (
            f"ICON-D2-RUC · {RUC_MAP_LAYERS[self.layer]} · "
            f"{dt_util.as_local(valid):%d.%m. %H:%M} Uhr · "
            f"Lauf {dt_util.as_local(run):%H} Uhr +{fhr} h"
        )
        half_lat, half_lon, zoom = MAP_AREAS[self.area]
        return await self.hass.async_add_executor_job(
            _render_ruc_local,
            fields,
            resampler,
            self._lat,
            self._lon,
            half_lat,
            half_lon,
            zoom,
            self._tile_dir,
            label,
            self.layer,
            self._place,
        )

    async def _async_update_data(self) -> RucMapResult:
        session = async_get_clientsession(self.hass)
        if self._engine is not None:
            png = await self._render_builtin_png(session)
        else:
            png = await self._fetch_sidecar_png(session)
        return RucMapResult(
            png=png,
            rendered_at=dt_util.utcnow(),
            layer=self.layer,
            area=self.area,
            forecast_hour=self.lead_hour,
        )


@dataclass
class MapResult:
    """A rendered significant-weather map plus its provenance."""

    png: bytes
    run: datetime
    forecast_hour: int
    valid: datetime
    layer: str
    area: str
    rendered_at: datetime


def _decode_and_render(
    raws: dict[str, bytes],
    center_lat: float,
    center_lon: float,
    half_lat: float,
    half_lon: float,
    zoom: int,
    tile_dir: str,
    label: str,
    layer: str,
    place: str,
) -> bytes:
    """Blocking: decode GRIB fields and render the map (runs in executor)."""
    from . import map_render  # lazy: keeps numpy/Pillow off the load path

    fields = {k: map_render.decode_field_bz2(v) for k, v in raws.items()}
    cfg = map_render.MapConfig(
        center_lat, center_lon, half_lat, half_lon, zoom, tile_dir
    )
    return map_render.render_map(fields, cfg, label, layer, place)


class MapCoordinator(DataUpdateCoordinator[MapResult]):
    """Downloads ICON-D2 fields and renders the significant-weather map."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        latitude: float,
        longitude: float,
        place: str,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_map",
            update_interval=MAP_INTERVAL,
            # Respond to selector changes almost immediately (default is 10 s).
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=0.5, immediate=True
            ),
        )
        self._latitude = latitude
        self._longitude = longitude
        self._place = place
        self._tile_dir = hass.config.path(MAP_TILE_SUBDIR)
        # Cache the downloaded GRIB bytes for the current run so that switching
        # area (same data, different crop) or an overlapping layer is instant.
        self._raw_cache: dict[tuple[int, str], bytes] = {}
        self._cache_run: datetime | None = None
        self.lead_hour: int | None = None  # None = auto (track now)
        self.layer = MAP_DEFAULT_LAYER
        self.area = MAP_DEFAULT_AREA

    def set_lead_hour(self, hour: int | None) -> None:
        self.lead_hour = hour

    def set_layer(self, layer: str) -> None:
        self.layer = layer

    def set_area(self, area: str) -> None:
        self.area = area

    def _effective_hour(self, run_dt: datetime) -> int:
        if self.lead_hour is not None:
            return self.lead_hour
        delta = (dt_util.utcnow() - run_dt).total_seconds() / 3600.0
        return max(0, min(round(delta), DWD_MAX_FORECAST_HOUR))

    async def _async_update_data(self) -> MapResult:
        session = async_get_clientsession(self.hass)
        params = MAP_LAYERS[self.layer][1]
        try:
            run_dt = await dwd_icon.async_latest_run(session)
            fhr = self._effective_hour(run_dt)
            if (
                self.data is not None
                and self.data.run == run_dt
                and self.data.forecast_hour == fhr
                and self.data.layer == self.layer
                and self.data.area == self.area
            ):
                return self.data
            if self._cache_run != run_dt:
                self._raw_cache.clear()
                self._cache_run = run_dt
            raws: dict[str, bytes] = {}
            for param, key in params.items():
                cached = self._raw_cache.get((fhr, param))
                if cached is not None:
                    raws[key] = cached
                    continue
                data = await dwd_icon.async_download_grib(session, run_dt, fhr, param)
                if data is not None:
                    self._raw_cache[(fhr, param)] = data
                    raws[key] = data
        except dwd_icon.DwdIconError as err:
            raise UpdateFailed(f"DWD Open Data: {err}") from err

        if not raws:
            raise UpdateFailed("no ICON-D2 map fields available for this step")

        half_lat, half_lon, zoom = MAP_AREAS[self.area]
        valid = run_dt + timedelta(hours=fhr)
        label = (
            f"ICON-D2 · {MAP_LAYERS[self.layer][0]} · "
            f"{dt_util.as_local(valid):%d.%m. %H:%M} Uhr · "
            f"Lauf {dt_util.as_local(run_dt):%H} Uhr +{fhr} h"
        )
        png = await self.hass.async_add_executor_job(
            _decode_and_render,
            raws,
            self._latitude,
            self._longitude,
            half_lat,
            half_lon,
            zoom,
            self._tile_dir,
            label,
            self.layer,
            self._place,
        )
        return MapResult(
            png=png,
            run=run_dt,
            forecast_hour=fhr,
            valid=valid,
            layer=self.layer,
            area=self.area,
            rendered_at=dt_util.utcnow(),
        )


def _radar_point_from_raw(raw: bytes, lat: float, lon: float) -> dwd_radar.RadarData:
    """Blocking: bunzip the RV archive and summarise it at (lat, lon)."""
    return dwd_radar.build_point_data(dwd_radar.parse_tar(raw), lat, lon)


class RadarCoordinator(DataUpdateCoordinator[dwd_radar.RadarData]):
    """Fetches the RADOLAN RV point nowcast (mm/h out to +2 h) for the sensors."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        latitude: float,
        longitude: float,
        shared: SharedFetch,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_radar",
            update_interval=RADAR_INTERVAL,
        )
        self._latitude = latitude
        self._longitude = longitude
        self._shared = shared

    async def _async_update_data(self) -> dwd_radar.RadarData:
        session = async_get_clientsession(self.hass)
        try:
            raw = await self._shared.async_radar_tar(session)
            return await self.hass.async_add_executor_job(
                _radar_point_from_raw, raw, self._latitude, self._longitude
            )
        except dwd_radar.DwdRadarError as err:
            raise UpdateFailed(f"Radar: {err}") from err


@dataclass
class RadarMapResult:
    """A rendered radar-nowcast frame plus its provenance."""

    png: bytes
    run: datetime
    valid: datetime
    lead_min: int
    area: str
    stations: int
    rendered_at: datetime


def _decode_and_render_radar(
    raw_bz2: bytes,
    lead_target: int,
    center_lat: float,
    center_lon: float,
    half_lat: float,
    half_lon: float,
    zoom: int,
    tile_dir: str,
    place: str,
) -> tuple[bytes, datetime, datetime, int, int]:
    """Blocking: decode the requested RV step and render it (runs in executor)."""
    from . import map_render  # lazy: keeps numpy/Pillow off the load path

    tar = dwd_radar.parse_tar(raw_bz2)
    leads = sorted(tar.members)
    lead = min(leads, key=lambda step: abs(step - lead_target))
    member = tar.members[lead]
    grid = map_render.decode_radar_grid(member.payload, member.header_len)
    valid = dwd_radar.valid_time(tar.run, lead)
    label = (
        f"Regenradar (RV) · {dt_util.as_local(valid):%d.%m. %H:%M} Uhr · "
        f"Lauf {dt_util.as_local(tar.run):%H:%M} +{lead} min"
    )
    cfg = map_render.MapConfig(
        center_lat, center_lon, half_lat, half_lon, zoom, tile_dir
    )
    png = map_render.render_radar(grid, cfg, label, place)
    return png, tar.run, valid, lead, tar.stations


class RadarMapCoordinator(DataUpdateCoordinator[RadarMapResult]):
    """Renders the RADOLAN RV radar nowcast map (chosen lead time / extent)."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        latitude: float,
        longitude: float,
        place: str,
        shared: SharedFetch,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_radar_map",
            update_interval=RADAR_INTERVAL,
            # Slider/area changes should re-render almost immediately.
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=0.5, immediate=True
            ),
        )
        self._latitude = latitude
        self._longitude = longitude
        self._place = place
        self._tile_dir = hass.config.path(MAP_TILE_SUBDIR)
        # The archive comes from the shared fetch cache: a conditional GET
        # re-validates freshness on every call, and the ~1.3 MB body only
        # downloads when the RV product actually changed — so moving the lead
        # slider re-renders without a re-download, and several coordinators (and
        # locations) share the one copy.
        self._shared = shared
        self.lead_min = 0
        self.area = MAP_DEFAULT_AREA

    def set_lead_min(self, minutes: int) -> None:
        self.lead_min = minutes

    def set_area(self, area: str) -> None:
        self.area = area

    async def _async_update_data(self) -> RadarMapResult:
        session = async_get_clientsession(self.hass)
        now = dt_util.utcnow()
        try:
            tar_bytes = await self._shared.async_radar_tar(session)
        except dwd_radar.DwdRadarError as err:
            raise UpdateFailed(f"Radar: {err}") from err

        half_lat, half_lon, zoom = MAP_AREAS[self.area]
        try:
            png, run, valid, lead, stations = await self.hass.async_add_executor_job(
                _decode_and_render_radar,
                tar_bytes,
                self.lead_min,
                self._latitude,
                self._longitude,
                half_lat,
                half_lon,
                zoom,
                self._tile_dir,
                self._place,
            )
        except dwd_radar.DwdRadarError as err:
            raise UpdateFailed(f"Radar render: {err}") from err

        return RadarMapResult(
            png=png,
            run=run,
            valid=valid,
            lead_min=lead,
            area=self.area,
            stations=stations,
            rendered_at=now,
        )


def _konrad_point_from_raw(
    raw: bytes, lat: float, lon: float
) -> dwd_konrad.KonradPointData:
    """Blocking: parse the KONRAD3D XML and summarise it at (lat, lon)."""
    return dwd_konrad.build_point_data(dwd_konrad.parse_konrad(raw), lat, lon)


class KonradCoordinator(DataUpdateCoordinator[dwd_konrad.KonradPointData]):
    """Fetches the KONRAD3D convective-cell nowcast summarised at the location."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        latitude: float,
        longitude: float,
        shared: SharedFetch,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_konrad",
            update_interval=KONRAD_INTERVAL,
        )
        self._latitude = latitude
        self._longitude = longitude
        self._shared = shared

    async def _async_update_data(self) -> dwd_konrad.KonradPointData:
        session = async_get_clientsession(self.hass)
        try:
            raw = await self._shared.async_konrad_xml(session)
            return await self.hass.async_add_executor_job(
                _konrad_point_from_raw, raw, self._latitude, self._longitude
            )
        except dwd_konrad.DwdKonradError as err:
            raise UpdateFailed(f"KONRAD3D: {err}") from err


@dataclass
class KonradMapResult:
    """A rendered KONRAD3D cell map plus its provenance."""

    png: bytes
    reference_time: datetime
    cell_count: int
    area: str
    rendered_at: datetime


def _decode_and_render_konrad(
    raw: bytes,
    center_lat: float,
    center_lon: float,
    half_lat: float,
    half_lon: float,
    zoom: int,
    tile_dir: str,
    place: str,
) -> tuple[bytes, datetime, int]:
    """Blocking: parse the KONRAD3D file and render the cells (runs in executor)."""
    from . import map_render  # lazy: keeps Pillow off the load path

    kfile = dwd_konrad.parse_konrad(raw)
    cells = [
        {
            "lat": c.lat,
            "lon": c.lon,
            "severity": c.severity,
            "has_hail": c.has_hail,
            "has_meso": c.has_mesocyclone,
            "polygon": c.polygon,
            "track": [(p.lat, p.lon) for p in c.track],
        }
        for c in kfile.cells
    ]
    label = (
        f"KONRAD3D · Gewitterzellen · "
        f"{dt_util.as_local(kfile.reference_time):%d.%m. %H:%M} Uhr · "
        f"{len(kfile.cells)} Zellen"
    )
    cfg = map_render.MapConfig(
        center_lat, center_lon, half_lat, half_lon, zoom, tile_dir
    )
    png = map_render.render_konrad(cells, cfg, label, place)
    return png, kfile.reference_time, len(kfile.cells)


class KonradMapCoordinator(DataUpdateCoordinator[KonradMapResult]):
    """Renders the KONRAD3D convective-cell map for the chosen extent."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        latitude: float,
        longitude: float,
        place: str,
        shared: SharedFetch,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_konrad_map",
            update_interval=KONRAD_INTERVAL,
            # Area changes should re-render almost immediately.
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=0.5, immediate=True
            ),
        )
        self._latitude = latitude
        self._longitude = longitude
        self._place = place
        self._tile_dir = hass.config.path(MAP_TILE_SUBDIR)
        # The XML comes from the shared fetch cache: the directory listing is
        # checked fresh on every call, and the ~1.4 MB body only downloads when
        # a newer snapshot is published — so switching extent re-renders without
        # a re-download, and several coordinators (and locations) share one copy.
        self._shared = shared
        self.area = MAP_DEFAULT_AREA

    def set_area(self, area: str) -> None:
        self.area = area

    async def _async_update_data(self) -> KonradMapResult:
        session = async_get_clientsession(self.hass)
        now = dt_util.utcnow()
        try:
            xml_bytes = await self._shared.async_konrad_xml(session)
        except dwd_konrad.DwdKonradError as err:
            raise UpdateFailed(f"KONRAD3D: {err}") from err

        half_lat, half_lon, zoom = MAP_AREAS[self.area]
        try:
            png, ref, count = await self.hass.async_add_executor_job(
                _decode_and_render_konrad,
                xml_bytes,
                self._latitude,
                self._longitude,
                half_lat,
                half_lon,
                zoom,
                self._tile_dir,
                self._place,
            )
        except dwd_konrad.DwdKonradError as err:
            raise UpdateFailed(f"KONRAD3D render: {err}") from err

        return KonradMapResult(
            png=png,
            reference_time=ref,
            cell_count=count,
            area=self.area,
            rendered_at=now,
        )


@dataclass
class CombinedMapResult:
    """A rendered radar-background + KONRAD3D-cells frame plus its provenance."""

    png: bytes
    radar_run: datetime
    valid: datetime
    reference_time: datetime
    cell_count: int
    area: str
    stations: int
    rendered_at: datetime


def _decode_and_render_combined(
    raw_bz2: bytes,
    raw_xml: bytes,
    center_lat: float,
    center_lon: float,
    half_lat: float,
    half_lon: float,
    zoom: int,
    tile_dir: str,
    place: str,
) -> tuple[bytes, datetime, datetime, datetime, int, int]:
    """Blocking: decode the current radar frame + KONRAD cells, render both."""
    from . import map_render  # lazy: keeps numpy/Pillow off the load path

    # Radar background: use the earliest (nowcast "now") step.
    tar = dwd_radar.parse_tar(raw_bz2)
    lead = min(tar.members)
    member = tar.members[lead]
    grid = map_render.decode_radar_grid(member.payload, member.header_len)
    valid = dwd_radar.valid_time(tar.run, lead)

    # KONRAD3D cells on top.
    kfile = dwd_konrad.parse_konrad(raw_xml)
    cells = [
        {
            "lat": c.lat,
            "lon": c.lon,
            "severity": c.severity,
            "has_hail": c.has_hail,
            "has_meso": c.has_mesocyclone,
            "polygon": c.polygon,
            "track": [(p.lat, p.lon) for p in c.track],
        }
        for c in kfile.cells
    ]
    label = (
        f"Radar + KONRAD3D · {dt_util.as_local(valid):%d.%m. %H:%M} Uhr · "
        f"{len(kfile.cells)} Zellen"
    )
    cfg = map_render.MapConfig(
        center_lat, center_lon, half_lat, half_lon, zoom, tile_dir
    )
    png = map_render.render_radar_konrad(grid, cells, cfg, label, place)
    return png, tar.run, valid, kfile.reference_time, len(kfile.cells), tar.stations


class CombinedMapCoordinator(DataUpdateCoordinator[CombinedMapResult]):
    """Renders the combined radar-background + KONRAD3D-cells map.

    Self-contained: it pulls both the RADOLAN RV archive and the KONRAD3D XML
    from the shared fetch cache, so it works whether or not the standalone radar
    and cell maps are also enabled, and shares their one downloaded copy.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        latitude: float,
        longitude: float,
        place: str,
        shared: SharedFetch,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_combined_map",
            update_interval=RADAR_INTERVAL,
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=0.5, immediate=True
            ),
        )
        self._latitude = latitude
        self._longitude = longitude
        self._place = place
        self._tile_dir = hass.config.path(MAP_TILE_SUBDIR)
        self._shared = shared
        self.area = MAP_DEFAULT_AREA

    def set_area(self, area: str) -> None:
        self.area = area

    async def _async_update_data(self) -> CombinedMapResult:
        session = async_get_clientsession(self.hass)
        now = dt_util.utcnow()
        try:
            tar_bytes = await self._shared.async_radar_tar(session)
            xml_bytes = await self._shared.async_konrad_xml(session)
        except (dwd_radar.DwdRadarError, dwd_konrad.DwdKonradError) as err:
            raise UpdateFailed(f"Combined: {err}") from err

        half_lat, half_lon, zoom = MAP_AREAS[self.area]
        try:
            png, run, valid, ref, count, stations = (
                await self.hass.async_add_executor_job(
                    _decode_and_render_combined,
                    tar_bytes,
                    xml_bytes,
                    self._latitude,
                    self._longitude,
                    half_lat,
                    half_lon,
                    zoom,
                    self._tile_dir,
                    self._place,
                )
            )
        except (dwd_radar.DwdRadarError, dwd_konrad.DwdKonradError) as err:
            raise UpdateFailed(f"Combined render: {err}") from err

        return CombinedMapResult(
            png=png,
            radar_run=run,
            valid=valid,
            reference_time=ref,
            cell_count=count,
            area=self.area,
            stations=stations,
            rendered_at=now,
        )
