"""Shared helpers for DWD ICON-D2 entities."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.typing import UNDEFINED

from .const import DOMAIN


def build_device_info(entry: ConfigEntry) -> DeviceInfo:
    """Group all entities of an entry under one device."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer="Deutscher Wetterdienst (DWD)",
        model="ICON-D2",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url="https://opendata.dwd.de/weather/nwp/icon-d2/",
    )


class StableIdEntity(Entity):
    """Keep entity IDs stable and language-independent.

    Home Assistant derives the object id (the entity_id suffix) from the entity
    name in the configured language for the languages listed in
    ``NATIVE_ENTITY_IDS`` — German is one of them. Because the entity names are
    translated, that would localise the entity IDs: a freshly added German
    device would get e.g. ``image.<name>_karte_signifikantes_wetter`` instead of
    the documented ``image.<name>_significant_weather_map``, which is
    inconsistent with older installs and with every example in the README.

    Deriving the object id from the English (default-language) name instead
    restores stable, documented IDs, while the visible display name still
    follows the Home Assistant language via the normal translation lookup.
    """

    @property
    def suggested_object_id(self) -> str | None:
        platform = self.platform
        translations = getattr(
            platform, "default_language_platform_translations", None
        )
        if platform is not None and translations is not None:
            name = self._name_internal(
                self._object_id_device_class_name, translations
            )
            if name is not UNDEFINED and name is not None:
                return name
        return super().suggested_object_id
