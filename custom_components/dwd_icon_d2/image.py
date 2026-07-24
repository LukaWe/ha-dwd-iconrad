"""Rendered ICON-D2 significant-weather map as an image entity."""
from __future__ import annotations

from datetime import datetime

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DwdIconConfigEntry
from .const import ATTRIBUTION, KONRAD_ATTRIBUTION, RADAR_ATTRIBUTION
from .coordinator import (
    CombinedMapCoordinator,
    KonradMapCoordinator,
    MapCoordinator,
    RadarMapCoordinator,
    RucMapCoordinator,
)
from .entity import StableIdEntity, build_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DwdIconConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the map image entities."""
    data = entry.runtime_data
    entities: list = [DwdIconMap(hass, data.map, entry)]
    if data.ruc_map is not None:
        entities.append(RucMap(hass, data.ruc_map, entry))
    if data.radar_map is not None:
        entities.append(RadarMap(hass, data.radar_map, entry))
    if data.konrad_map is not None:
        entities.append(KonradMap(hass, data.konrad_map, entry))
    if data.combined_map is not None:
        entities.append(CombinedMap(hass, data.combined_map, entry))
    async_add_entities(entities)


class DwdIconMap(StableIdEntity, CoordinatorEntity[MapCoordinator], ImageEntity):
    """Serves the rendered ICON-D2 significant-weather map."""

    _attr_has_entity_name = True
    _attr_translation_key = "significant_weather_map"
    _attr_content_type = "image/png"
    _attr_attribution = ATTRIBUTION

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: MapCoordinator,
        entry: DwdIconConfigEntry,
    ) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        ImageEntity.__init__(self, hass)
        self._attr_unique_id = f"{entry.entry_id}_map"
        self._attr_device_info = build_device_info(entry)

    @property
    def available(self) -> bool:
        # Keep showing the last good map if a later render fails, rather than
        # a broken image; recovers automatically on the next success.
        return self.coordinator.data is not None

    @property
    def image_last_updated(self) -> datetime | None:
        # Use the render time so the frontend refetches on any change,
        # including layer/area switches that keep the same valid time.
        return self.coordinator.data.rendered_at if self.coordinator.data else None

    async def async_image(self) -> bytes | None:
        return self.coordinator.data.png if self.coordinator.data else None

    @property
    def extra_state_attributes(self) -> dict | None:
        data = self.coordinator.data
        if not data:
            return None
        return {
            "model_run": data.run.isoformat(),
            "forecast_hour": data.forecast_hour,
            "valid_time": data.valid.isoformat(),
            "layer": data.layer,
            "area": data.area,
        }


class RucMap(StableIdEntity, CoordinatorEntity[RucMapCoordinator], ImageEntity):
    """Serves the hourly ICON-D2-RUC map PNG rendered by the sidecar."""

    _attr_has_entity_name = True
    _attr_translation_key = "ruc_map"
    _attr_content_type = "image/png"
    _attr_attribution = ATTRIBUTION

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: RucMapCoordinator,
        entry: DwdIconConfigEntry,
    ) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        ImageEntity.__init__(self, hass)
        self._attr_unique_id = f"{entry.entry_id}_ruc_map"
        self._attr_device_info = build_device_info(entry)

    @property
    def available(self) -> bool:
        return self.coordinator.data is not None

    @property
    def image_last_updated(self) -> datetime | None:
        return self.coordinator.data.rendered_at if self.coordinator.data else None

    async def async_image(self) -> bytes | None:
        return self.coordinator.data.png if self.coordinator.data else None

    @property
    def extra_state_attributes(self) -> dict | None:
        data = self.coordinator.data
        if not data:
            return None
        return {
            "layer": data.layer,
            "area": data.area,
            "forecast_hour": data.forecast_hour if data.forecast_hour is not None else "auto",
            # Which CCSDS decoder rendered this map: "builtin" or "sidecar".
            "decoder": self.coordinator.decoder_source,
        }


class RadarMap(StableIdEntity, CoordinatorEntity[RadarMapCoordinator], ImageEntity):
    """Serves the rendered RADOLAN RV radar-nowcast map."""

    _attr_has_entity_name = True
    _attr_translation_key = "radar_nowcast"
    _attr_content_type = "image/png"
    _attr_attribution = RADAR_ATTRIBUTION

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: RadarMapCoordinator,
        entry: DwdIconConfigEntry,
    ) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        ImageEntity.__init__(self, hass)
        self._attr_unique_id = f"{entry.entry_id}_radar_map"
        self._attr_device_info = build_device_info(entry)

    @property
    def available(self) -> bool:
        return self.coordinator.data is not None

    @property
    def image_last_updated(self) -> datetime | None:
        return self.coordinator.data.rendered_at if self.coordinator.data else None

    async def async_image(self) -> bytes | None:
        return self.coordinator.data.png if self.coordinator.data else None

    @property
    def extra_state_attributes(self) -> dict | None:
        data = self.coordinator.data
        if not data:
            return None
        return {
            "model_run": data.run.isoformat(),
            "valid_time": data.valid.isoformat(),
            "forecast_minute": data.lead_min,
            "area": data.area,
            "radar_stations": data.stations,
        }


class KonradMap(StableIdEntity, CoordinatorEntity[KonradMapCoordinator], ImageEntity):
    """Serves the rendered KONRAD3D convective-cell map."""

    _attr_has_entity_name = True
    _attr_translation_key = "storm_cells"
    _attr_content_type = "image/png"
    _attr_attribution = KONRAD_ATTRIBUTION

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: KonradMapCoordinator,
        entry: DwdIconConfigEntry,
    ) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        ImageEntity.__init__(self, hass)
        self._attr_unique_id = f"{entry.entry_id}_konrad_map"
        self._attr_device_info = build_device_info(entry)

    @property
    def available(self) -> bool:
        return self.coordinator.data is not None

    @property
    def image_last_updated(self) -> datetime | None:
        return self.coordinator.data.rendered_at if self.coordinator.data else None

    async def async_image(self) -> bytes | None:
        return self.coordinator.data.png if self.coordinator.data else None

    @property
    def extra_state_attributes(self) -> dict | None:
        data = self.coordinator.data
        if not data:
            return None
        return {
            "reference_time": data.reference_time.isoformat(),
            "cell_count": data.cell_count,
            "area": data.area,
        }


class CombinedMap(
    StableIdEntity, CoordinatorEntity[CombinedMapCoordinator], ImageEntity
):
    """Serves the combined radar-background + KONRAD3D-cells map."""

    _attr_has_entity_name = True
    _attr_translation_key = "radar_storm_cells"
    _attr_content_type = "image/png"
    _attr_attribution = KONRAD_ATTRIBUTION

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: CombinedMapCoordinator,
        entry: DwdIconConfigEntry,
    ) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        ImageEntity.__init__(self, hass)
        self._attr_unique_id = f"{entry.entry_id}_combined_map"
        self._attr_device_info = build_device_info(entry)

    @property
    def available(self) -> bool:
        return self.coordinator.data is not None

    @property
    def image_last_updated(self) -> datetime | None:
        return self.coordinator.data.rendered_at if self.coordinator.data else None

    async def async_image(self) -> bytes | None:
        return self.coordinator.data.png if self.coordinator.data else None

    @property
    def extra_state_attributes(self) -> dict | None:
        data = self.coordinator.data
        if not data:
            return None
        return {
            "radar_run": data.radar_run.isoformat(),
            "valid_time": data.valid.isoformat(),
            "reference_time": data.reference_time.isoformat(),
            "cell_count": data.cell_count,
            "area": data.area,
            "radar_stations": data.stations,
        }
