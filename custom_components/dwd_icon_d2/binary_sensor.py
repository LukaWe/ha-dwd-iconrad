"""Binary sensors for the DWD KONRAD3D convective-cell nowcast.

These flag severe-weather conditions near the configured location, suitable as
automation triggers: a storm cell in the immediate vicinity, a hail cell within
range, or a detected mesocyclone (rotating storm). They stay off whenever there
is no relevant convection, which is the normal state most of the time.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DwdIconConfigEntry
from .const import KONRAD_ATTRIBUTION
from .coordinator import KonradCoordinator
from .dwd_konrad import KonradPointData
from .entity import StableIdEntity, build_device_info


@dataclass(frozen=True, kw_only=True)
class KonradBinaryDesc(BinarySensorEntityDescription):
    """A KONRAD3D-derived on/off condition."""

    is_on_fn: Callable[[KonradPointData], bool]
    attrs_fn: Callable[[KonradPointData], dict | None] | None = None


def _nearby_attrs(d: KonradPointData) -> dict | None:
    c = d.nearest
    return {
        "reference_time": d.reference_time.isoformat(),
        "distance_km": round(d.nearest_distance_km, 1)
        if d.nearest_distance_km is not None
        else None,
        "arrives_in_min": d.eta_min,
        "cell_id": c.identifier if c is not None else None,
    }


def _hail_attrs(d: KonradPointData) -> dict | None:
    return {
        "reference_time": d.reference_time.isoformat(),
        "distance_km": round(d.hail_distance_km, 1)
        if d.hail_distance_km is not None
        else None,
    }


def _meso_attrs(d: KonradPointData) -> dict | None:
    return {
        "reference_time": d.reference_time.isoformat(),
        "distance_km": round(d.meso_distance_km, 1)
        if d.meso_distance_km is not None
        else None,
    }


KONRAD_BINARY_SENSORS: tuple[KonradBinaryDesc, ...] = (
    KonradBinaryDesc(
        key="konrad_cell_nearby", translation_key="konrad_cell_nearby",
        icon="mdi:weather-lightning", device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda d: d.nearby, attrs_fn=_nearby_attrs,
    ),
    KonradBinaryDesc(
        key="konrad_hail_nearby", translation_key="konrad_hail_nearby",
        icon="mdi:weather-hail", device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda d: d.hail, attrs_fn=_hail_attrs,
    ),
    KonradBinaryDesc(
        key="konrad_mesocyclone_nearby", translation_key="konrad_mesocyclone_nearby",
        icon="mdi:weather-tornado", device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda d: d.mesocyclone, attrs_fn=_meso_attrs,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DwdIconConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the KONRAD3D binary sensors (only when the nowcast is enabled)."""
    data = entry.runtime_data
    if data.konrad is None:
        return
    async_add_entities(
        KonradBinarySensor(data.konrad, entry, desc)
        for desc in KONRAD_BINARY_SENSORS
    )


class KonradBinarySensor(StableIdEntity, CoordinatorEntity[KonradCoordinator], BinarySensorEntity):
    """On when a KONRAD3D condition is met near the configured location."""

    _attr_has_entity_name = True
    _attr_attribution = KONRAD_ATTRIBUTION
    entity_description: KonradBinaryDesc

    def __init__(
        self,
        coordinator: KonradCoordinator,
        entry: DwdIconConfigEntry,
        description: KonradBinaryDesc,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = build_device_info(entry)

    @property
    def is_on(self) -> bool | None:
        if not self.coordinator.data:
            return None
        return self.entity_description.is_on_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict | None:
        if not self.coordinator.data or self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
