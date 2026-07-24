"""Forecast-hour slider for the ICON-D2 map."""
from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DwdIconConfigEntry
from .const import MAP_MAX_HOUR, MAP_RUC_MAX_HOUR, RADAR_MAX_MIN, RADAR_STEP_MIN
from .coordinator import MapCoordinator, RadarMapCoordinator, RucMapCoordinator
from .entity import StableIdEntity, build_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DwdIconConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the forecast-hour sliders."""
    data = entry.runtime_data
    entities: list[NumberEntity] = [MapHourNumber(data.map, entry)]
    if data.ruc_map is not None:
        entities.append(RucMapHourNumber(data.ruc_map, entry))
    if data.radar_map is not None:
        entities.append(RadarMinuteNumber(data.radar_map, entry))
    async_add_entities(entities)


class MapHourNumber(StableIdEntity, CoordinatorEntity[MapCoordinator], NumberEntity):
    """Slider that sets the map's forecast hour (also turns Auto off)."""

    _attr_has_entity_name = True
    _attr_translation_key = "map_forecast_hour"
    _attr_icon = "mdi:clock-time-four-outline"
    _attr_native_min_value = 0
    _attr_native_max_value = MAP_MAX_HOUR
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER
    _attr_native_unit_of_measurement = UnitOfTime.HOURS

    def __init__(
        self, coordinator: MapCoordinator, entry: DwdIconConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_map_hour_number"
        self._attr_device_info = build_device_info(entry)

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self) -> float:
        # Reflect the hour actually on the map (the auto-picked one when in
        # auto mode), so the slider always sits at the current step.
        if self.coordinator.data is not None:
            return float(self.coordinator.data.forecast_hour)
        return float(self.coordinator.lead_hour or 0)

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.set_lead_hour(int(value))
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class RucMapHourNumber(StableIdEntity, CoordinatorEntity[RucMapCoordinator], NumberEntity):
    """Slider that sets the RUC map's forecast hour (also turns Auto off)."""

    _attr_has_entity_name = True
    _attr_translation_key = "ruc_map_forecast_hour"
    _attr_icon = "mdi:clock-time-four-outline"
    _attr_native_min_value = 0
    _attr_native_max_value = MAP_RUC_MAX_HOUR
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER
    _attr_native_unit_of_measurement = UnitOfTime.HOURS

    def __init__(
        self, coordinator: RucMapCoordinator, entry: DwdIconConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_ruc_map_hour_number"
        self._attr_device_info = build_device_info(entry)

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self) -> float:
        return float(self.coordinator.lead_hour or 0)

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.set_lead_hour(int(value))
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class RadarMinuteNumber(StableIdEntity, CoordinatorEntity[RadarMapCoordinator], NumberEntity):
    """Slider that sets the radar map's forecast lead time (minutes)."""

    _attr_has_entity_name = True
    _attr_translation_key = "radar_forecast_minute"
    _attr_icon = "mdi:radar"
    _attr_native_min_value = 0
    _attr_native_max_value = RADAR_MAX_MIN
    _attr_native_step = RADAR_STEP_MIN
    _attr_mode = NumberMode.SLIDER
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(
        self, coordinator: RadarMapCoordinator, entry: DwdIconConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_radar_minute"
        self._attr_device_info = build_device_info(entry)

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self) -> float:
        if self.coordinator.data is not None:
            return float(self.coordinator.data.lead_min)
        return float(self.coordinator.lead_min)

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.set_lead_min(int(value))
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()
