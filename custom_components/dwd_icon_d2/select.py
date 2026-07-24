"""Selectors that configure the rendered ICON-D2 map (hour, layer, area)."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DwdIconConfigEntry
from .const import MAP_AREAS, MAP_LAYERS, RUC_MAP_LAYERS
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
    """Set up the map selectors."""
    data = entry.runtime_data
    entities: list[_MapSelect] = [
        MapLayerSelect(data.map, entry),
        MapAreaSelect(data.map, entry),
    ]
    if data.ruc_map is not None:
        entities += [
            RucMapLayerSelect(data.ruc_map, entry),
            RucMapAreaSelect(data.ruc_map, entry),
        ]
    # The radar map has a single layer (precipitation), so only the extent is
    # selectable.
    if data.radar_map is not None:
        entities.append(RadarAreaSelect(data.radar_map, entry))
    # The KONRAD3D cell map is a single object view, so only the extent applies.
    if data.konrad_map is not None:
        entities.append(KonradAreaSelect(data.konrad_map, entry))
    # The combined radar+cells map likewise only needs an extent selector.
    if data.combined_map is not None:
        entities.append(CombinedAreaSelect(data.combined_map, entry))
    async_add_entities(entities)


class _MapSelect(
    StableIdEntity, RestoreEntity, CoordinatorEntity[MapCoordinator], SelectEntity
):
    """Base for the map's configuration selectors.

    The chosen option is restored across restarts (RestoreEntity), so whatever
    parameter/extent the user last selected in the UI becomes their default —
    the shipped default (``MAP_DEFAULT_LAYER`` / ``MAP_DEFAULT_AREA``) only
    applies until the first selection is made.
    """

    _attr_has_entity_name = True
    _key = ""

    def __init__(
        self, coordinator: MapCoordinator, entry: DwdIconConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{self._key}"
        self._attr_device_info = build_device_info(entry)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if (
            last is not None
            and last.state not in (None, "unknown", "unavailable")
            and last.state in self.options
            and last.state != self.current_option
        ):
            # Reuse the subclass's own option->key mapping and refresh.
            await self.async_select_option(last.state)

    @property
    def available(self) -> bool:
        # Controls hold UI state and must stay usable even if a render fails,
        # so the user can always change back and recover.
        return True


class MapLayerSelect(_MapSelect):
    """Choose which parameter the map shows."""

    _attr_translation_key = "map_layer"
    _attr_icon = "mdi:layers-outline"
    _key = "map_layer"
    _attr_options = [label for label, _params in MAP_LAYERS.values()]

    @property
    def current_option(self) -> str:
        return MAP_LAYERS[self.coordinator.layer][0]

    async def async_select_option(self, option: str) -> None:
        for key, (label, _params) in MAP_LAYERS.items():
            if label == option:
                self.coordinator.set_layer(key)
                break
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class MapAreaSelect(_MapSelect):
    """Choose the map extent / zoom."""

    _attr_translation_key = "map_area"
    _attr_icon = "mdi:map-outline"
    _key = "map_area"
    _attr_options = list(MAP_AREAS)

    @property
    def current_option(self) -> str:
        return self.coordinator.area

    async def async_select_option(self, option: str) -> None:
        if option in MAP_AREAS:
            self.coordinator.set_area(option)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class RucMapLayerSelect(_MapSelect):
    """Layer selector for the RUC map.

    Uses its own layer list (RUC_MAP_LAYERS) rather than the model map's, so it
    can offer native-grid-only layers such as the LPI lightning potential.
    """

    _attr_translation_key = "ruc_map_layer"
    _attr_icon = "mdi:layers-outline"
    _key = "ruc_map_layer"
    _attr_options = list(RUC_MAP_LAYERS.values())

    def __init__(self, coordinator: RucMapCoordinator, entry) -> None:
        super().__init__(coordinator, entry)

    @property
    def current_option(self) -> str:
        return RUC_MAP_LAYERS[self.coordinator.layer]

    async def async_select_option(self, option: str) -> None:
        for key, label in RUC_MAP_LAYERS.items():
            if label == option:
                self.coordinator.set_layer(key)
                break
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class RucMapAreaSelect(MapAreaSelect):
    """Area selector for the RUC map."""

    _attr_translation_key = "ruc_map_area"
    _key = "ruc_map_area"

    def __init__(self, coordinator: RucMapCoordinator, entry) -> None:
        super().__init__(coordinator, entry)


class RadarAreaSelect(MapAreaSelect):
    """Extent selector for the radar-nowcast map."""

    _attr_translation_key = "radar_area"
    _key = "radar_area"

    def __init__(self, coordinator: RadarMapCoordinator, entry) -> None:
        super().__init__(coordinator, entry)


class KonradAreaSelect(MapAreaSelect):
    """Extent selector for the KONRAD3D cell map."""

    _attr_translation_key = "storm_cells_area"
    _key = "konrad_area"

    def __init__(self, coordinator: KonradMapCoordinator, entry) -> None:
        super().__init__(coordinator, entry)


class CombinedAreaSelect(MapAreaSelect):
    """Extent selector for the combined radar+cells map."""

    _attr_translation_key = "radar_storm_cells_area"
    _key = "combined_area"

    def __init__(self, coordinator: CombinedMapCoordinator, entry) -> None:
        super().__init__(coordinator, entry)
