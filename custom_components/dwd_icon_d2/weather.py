"""Weather entity backed by Open-Meteo's DWD ICON-D2 model."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from homeassistant.components.weather import (
    Forecast,
    WeatherEntity,
    WeatherEntityFeature,
)
from homeassistant.const import (
    UnitOfLength,
    UnitOfPrecipitationDepth,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DwdIconConfigEntry
from .const import ATTRIBUTION, DOMAIN, wmo_to_condition
from .coordinator import OpenMeteoCoordinator
from .entity import build_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DwdIconConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the weather entity."""
    async_add_entities([DwdIconWeather(entry.runtime_data.open_meteo, entry)])


def _to_datetime(value: str | None, offset: int) -> str | None:
    """Attach the location's UTC offset to an Open-Meteo local timestamp."""
    if not value:
        return None
    try:
        naive = datetime.fromisoformat(value)
    except ValueError:
        return None
    return naive.replace(tzinfo=timezone(timedelta(seconds=offset))).isoformat()


class DwdIconWeather(
    CoordinatorEntity[OpenMeteoCoordinator], WeatherEntity
):
    """Current conditions and forecasts from ICON-D2 via Open-Meteo."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_attribution = ATTRIBUTION
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_pressure_unit = UnitOfPressure.HPA
    _attr_native_wind_speed_unit = UnitOfSpeed.KILOMETERS_PER_HOUR
    _attr_native_visibility_unit = UnitOfLength.METERS
    _attr_native_precipitation_unit = UnitOfPrecipitationDepth.MILLIMETERS
    _attr_supported_features = (
        WeatherEntityFeature.FORECAST_DAILY | WeatherEntityFeature.FORECAST_HOURLY
    )

    def __init__(
        self, coordinator: OpenMeteoCoordinator, entry: DwdIconConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_weather"
        self._attr_device_info = build_device_info(entry)

    @property
    def _current(self) -> dict:
        return self.coordinator.data.current if self.coordinator.data else {}

    @property
    def condition(self) -> str | None:
        return wmo_to_condition(
            self._current.get("weather_code"),
            bool(self._current.get("is_day", 1)),
        )

    @property
    def native_temperature(self) -> float | None:
        return self._current.get("temperature_2m")

    @property
    def native_apparent_temperature(self) -> float | None:
        return self._current.get("apparent_temperature")

    @property
    def native_dew_point(self) -> float | None:
        return self._current.get("dew_point_2m")

    @property
    def humidity(self) -> float | None:
        return self._current.get("relative_humidity_2m")

    @property
    def native_pressure(self) -> float | None:
        return self._current.get("pressure_msl")

    @property
    def native_wind_speed(self) -> float | None:
        return self._current.get("wind_speed_10m")

    @property
    def native_wind_gust_speed(self) -> float | None:
        return self._current.get("wind_gusts_10m")

    @property
    def wind_bearing(self) -> float | None:
        return self._current.get("wind_direction_10m")

    @property
    def cloud_coverage(self) -> float | None:
        return self._current.get("cloud_cover")

    @property
    def native_visibility(self) -> float | None:
        return self._current.get("visibility")

    def _offset(self) -> int:
        return self.coordinator.data.utc_offset_seconds if self.coordinator.data else 0

    async def async_forecast_daily(self) -> list[Forecast] | None:
        if not self.coordinator.data:
            return None
        offset = self._offset()
        out: list[Forecast] = []
        for row in self.coordinator.data.daily:
            out.append(
                Forecast(
                    datetime=_to_datetime(row.get("time"), offset),
                    condition=wmo_to_condition(row.get("weather_code"), True),
                    native_temperature=row.get("temperature_2m_max"),
                    native_templow=row.get("temperature_2m_min"),
                    native_apparent_temperature=row.get("apparent_temperature_max"),
                    native_precipitation=row.get("precipitation_sum"),
                    precipitation_probability=row.get("precipitation_probability_max"),
                    native_wind_speed=row.get("wind_speed_10m_max"),
                    native_wind_gust_speed=row.get("wind_gusts_10m_max"),
                    wind_bearing=row.get("wind_direction_10m_dominant"),
                    uv_index=row.get("uv_index_max"),
                )
            )
        return out

    async def async_forecast_hourly(self) -> list[Forecast] | None:
        if not self.coordinator.data:
            return None
        offset = self._offset()
        out: list[Forecast] = []
        for row in self.coordinator.data.hourly:
            out.append(
                Forecast(
                    datetime=_to_datetime(row.get("time"), offset),
                    condition=wmo_to_condition(row.get("weather_code"), True),
                    native_temperature=row.get("temperature_2m"),
                    native_apparent_temperature=row.get("apparent_temperature"),
                    native_dew_point=row.get("dew_point_2m"),
                    humidity=row.get("relative_humidity_2m"),
                    native_pressure=row.get("pressure_msl"),
                    cloud_coverage=row.get("cloud_cover"),
                    native_precipitation=row.get("precipitation"),
                    precipitation_probability=row.get("precipitation_probability"),
                    native_wind_speed=row.get("wind_speed_10m"),
                    native_wind_gust_speed=row.get("wind_gusts_10m"),
                    wind_bearing=row.get("wind_direction_10m"),
                    native_visibility=row.get("visibility"),
                )
            )
        return out
