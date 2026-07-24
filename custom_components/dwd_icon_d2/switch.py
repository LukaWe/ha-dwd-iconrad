"""Auto-hour toggle for the ICON-D2 map."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DwdIconConfigEntry
from .coordinator import MapCoordinator, RucMapCoordinator
from .entity import StableIdEntity, build_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DwdIconConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the auto-hour switches."""
    data = entry.runtime_data
    entities: list[SwitchEntity] = [MapAutoHourSwitch(data.map, entry)]
    if data.ruc_map is not None:
        entities.append(RucMapAutoHourSwitch(data.ruc_map, entry))
    async_add_entities(entities)


class MapAutoHourSwitch(StableIdEntity, CoordinatorEntity[MapCoordinator], SwitchEntity):
    """When on, the map tracks the forecast hour nearest to now."""

    _attr_has_entity_name = True
    _attr_translation_key = "map_auto_hour"
    _attr_icon = "mdi:clock-check-outline"

    def __init__(
        self, coordinator: MapCoordinator, entry: DwdIconConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_map_auto_hour"
        self._attr_device_info = build_device_info(entry)

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.lead_hour is None

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.set_lead_hour(None)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        # Freeze at whatever hour is currently shown.
        current = self.coordinator.data.forecast_hour if self.coordinator.data else 0
        self.coordinator.set_lead_hour(current)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class RucMapAutoHourSwitch(StableIdEntity, CoordinatorEntity[RucMapCoordinator], SwitchEntity):
    """When on, the RUC map tracks the forecast hour nearest to now."""

    _attr_has_entity_name = True
    _attr_translation_key = "ruc_map_auto_hour"
    _attr_icon = "mdi:clock-check-outline"

    def __init__(
        self, coordinator: RucMapCoordinator, entry: DwdIconConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_ruc_map_auto_hour"
        self._attr_device_info = build_device_info(entry)

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.lead_hour is None

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.set_lead_hour(None)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.set_lead_hour(self.coordinator.lead_hour or 0)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()
