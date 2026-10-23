"""The DWD ICON-D2 integration."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, Platform
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ENABLE_COMBINED,
    CONF_ENABLE_DWD_DIRECT,
    CONF_ENABLE_KONRAD,
    CONF_ENABLE_RADAR,
    CONF_RUC_SIDECAR_URL,
    DEFAULT_RUC_SIDECAR_URL,
    DOMAIN,
    RUC_MODE_BUILTIN,
    RUC_MODE_SIDECAR,
    resolve_ruc_mode,
)
from .coordinator import (
    CombinedMapCoordinator,
    DwdIconCoordinator,
    KonradCoordinator,
    KonradMapCoordinator,
    MapCoordinator,
    OpenMeteoCoordinator,
    RadarCoordinator,
    RadarMapCoordinator,
    RucCoordinator,
    RucMapCoordinator,
)
from .shared_fetch import SharedFetch

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.WEATHER,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.IMAGE,
    Platform.SELECT,
    Platform.NUMBER,
    Platform.SWITCH,
]


@dataclass
class RuntimeData:
    """Coordinators kept alive for the lifetime of a config entry."""

    open_meteo: OpenMeteoCoordinator
    dwd: DwdIconCoordinator | None
    map: MapCoordinator
    ruc: RucCoordinator | None
    ruc_map: RucMapCoordinator | None
    radar: RadarCoordinator | None
    radar_map: RadarMapCoordinator | None
    konrad: KonradCoordinator | None
    konrad_map: KonradMapCoordinator | None
    combined_map: CombinedMapCoordinator | None


type DwdIconConfigEntry = ConfigEntry[RuntimeData]


async def async_setup_entry(
    hass: HomeAssistant, entry: DwdIconConfigEntry
) -> bool:
    """Set up DWD ICON-D2 from a config entry."""
    latitude = entry.data[CONF_LATITUDE]
    longitude = entry.data[CONF_LONGITUDE]

    # One shared fetch cache per Home Assistant instance for the national
    # 5-minute products (radar RV, KONRAD3D): several coordinators — and every
    # configured location — reuse the same downloaded copy instead of each
    # pulling the multi-megabyte file every 5 minutes.
    shared_fetch: SharedFetch = hass.data.setdefault(DOMAIN, {}).setdefault(
        "shared_fetch", SharedFetch()
    )

    open_meteo = OpenMeteoCoordinator(hass, entry, latitude, longitude)
    await open_meteo.async_config_entry_first_refresh()

    dwd: DwdIconCoordinator | None = None
    enable_dwd = entry.options.get(
        CONF_ENABLE_DWD_DIRECT, entry.data.get(CONF_ENABLE_DWD_DIRECT, True)
    )
    if enable_dwd:
        dwd = DwdIconCoordinator(hass, entry, latitude, longitude)
        # Don't block setup if DWD Open Data is temporarily unreachable;
        # its entities simply stay unavailable until the next refresh.
        await dwd.async_refresh()

    # The rendered map pulls the same DWD Open Data; never block setup on it.
    map_coordinator = MapCoordinator(hass, entry, latitude, longitude, entry.title)
    await map_coordinator.async_refresh()

    # Optional hourly ICON-D2-RUC. Two ways to decode it: the sidecar container
    # (compiled libaec, fetched over HTTP) or the builtin pure-Python CCSDS
    # decoder running in-process. If the source fails, only the RUC entities
    # are affected; the rest of the integration keeps working.
    ruc: RucCoordinator | None = None
    ruc_map: RucMapCoordinator | None = None
    ruc_mode = resolve_ruc_mode(entry.options, entry.data)
    _LOGGER.info("ICON-D2-RUC mode for %s: %s", entry.title, ruc_mode)
    if ruc_mode == RUC_MODE_SIDECAR:
        sidecar_url = entry.options.get(
            CONF_RUC_SIDECAR_URL,
            entry.data.get(CONF_RUC_SIDECAR_URL, DEFAULT_RUC_SIDECAR_URL),
        )
        ruc = RucCoordinator(hass, entry, latitude, longitude, sidecar_url=sidecar_url)
        await ruc.async_refresh()
        ruc_map = RucMapCoordinator(
            hass, entry, latitude, longitude, entry.title, sidecar_url=sidecar_url
        )
        await ruc_map.async_refresh()
    elif ruc_mode == RUC_MODE_BUILTIN:
        from . import dwd_ruc_local  # lazy: pulls in numpy only in this mode

        engine = dwd_ruc_local.RucLocalEngine()
        ruc = RucCoordinator(hass, entry, latitude, longitude, engine=engine)
        await ruc.async_refresh()
        ruc_map = RucMapCoordinator(
            hass, entry, latitude, longitude, entry.title, engine=engine
        )
        await ruc_map.async_refresh()

    # Optional DWD radar nowcast (RADOLAN RV). Decoded in-process, so no sidecar
    # is needed; like the others it never blocks setup if DWD is unreachable.
    radar: RadarCoordinator | None = None
    radar_map: RadarMapCoordinator | None = None
    enable_radar = entry.options.get(
        CONF_ENABLE_RADAR, entry.data.get(CONF_ENABLE_RADAR, False)
    )
    if enable_radar:
        radar = RadarCoordinator(hass, entry, latitude, longitude, shared_fetch)
        await radar.async_refresh()
        radar_map = RadarMapCoordinator(
            hass, entry, latitude, longitude, entry.title, shared_fetch
        )
        await radar_map.async_refresh()

    # Optional DWD KONRAD3D convective-cell nowcast. Plain XML parsed in-process
    # (no GRIB/CCSDS, no sidecar); like the others it never blocks setup.
    konrad: KonradCoordinator | None = None
    konrad_map: KonradMapCoordinator | None = None
    enable_konrad = entry.options.get(
        CONF_ENABLE_KONRAD, entry.data.get(CONF_ENABLE_KONRAD, False)
    )
    if enable_konrad:
        konrad = KonradCoordinator(hass, entry, latitude, longitude, shared_fetch)
        await konrad.async_refresh()
        konrad_map = KonradMapCoordinator(
            hass, entry, latitude, longitude, entry.title, shared_fetch
        )
        await konrad_map.async_refresh()

    # Optional combined map: rain radar as the background with the KONRAD3D
    # cells drawn on top. Self-contained (fetches both feeds itself), so it can
    # be enabled independently of the standalone radar and cell maps.
    combined_map: CombinedMapCoordinator | None = None
    enable_combined = entry.options.get(
        CONF_ENABLE_COMBINED, entry.data.get(CONF_ENABLE_COMBINED, False)
    )
    if enable_combined:
        combined_map = CombinedMapCoordinator(
            hass, entry, latitude, longitude, entry.title, shared_fetch
        )
        await combined_map.async_refresh()

    entry.runtime_data = RuntimeData(
        open_meteo=open_meteo,
        dwd=dwd,
        map=map_coordinator,
        ruc=ruc,
        ruc_map=ruc_map,
        radar=radar,
        radar_map=radar_map,
        konrad=konrad,
        konrad_map=konrad_map,
        combined_map=combined_map,
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: DwdIconConfigEntry
) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload_entry(
    hass: HomeAssistant, entry: DwdIconConfigEntry
) -> None:
    """Reload the entry when its options change."""
    await hass.config_entries.async_reload(entry.entry_id)
