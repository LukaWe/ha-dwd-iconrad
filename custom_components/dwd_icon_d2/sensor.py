"""Sensors for DWD ICON-D2: Open-Meteo current values + raw DWD point."""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    DEGREE,
    PERCENTAGE,
    UnitOfLength,
    UnitOfPrecipitationDepth,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolumetricFlux,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DwdIconConfigEntry
from .const import (
    ATTRIBUTION,
    KONRAD_ATTRIBUTION,
    RADAR_ATTRIBUTION,
    konrad_severity_band,
    significant_weather,
)
from .coordinator import (
    DwdIconCoordinator,
    KonradCoordinator,
    OpenMeteoCoordinator,
    RadarCoordinator,
    RucCoordinator,
)
from .dwd_icon import DwdIconData
from .dwd_konrad import KonradPointData
from .dwd_radar import RadarData
from .dwd_ruc import DwdRucData
from .entity import StableIdEntity, build_device_info

TEMP = SensorDeviceClass.TEMPERATURE
MEAS = SensorStateClass.MEASUREMENT


# --------------------------------------------------------------------------- #
# Open-Meteo (current conditions)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, kw_only=True)
class OMSensor(SensorEntityDescription):
    """Open-Meteo current-value sensor."""

    value_fn: Callable[[dict], StateType]
    attrs_fn: Callable[[dict], dict] | None = None


def _sig(current: dict) -> str:
    _key, de, _en = significant_weather(current.get("weather_code"))
    return de


def _sig_attrs(current: dict) -> dict:
    code = current.get("weather_code")
    key, _de, en = significant_weather(code)
    return {"wmo_code": code, "category": key, "english": en}


OM_SENSORS: tuple[OMSensor, ...] = (
    OMSensor(
        key="temperature", translation_key="temperature", device_class=TEMP, state_class=MEAS,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda c: c.get("temperature_2m"),
    ),
    OMSensor(
        key="apparent_temperature", translation_key="apparent_temperature", device_class=TEMP,
        state_class=MEAS, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda c: c.get("apparent_temperature"),
    ),
    OMSensor(
        key="dew_point", translation_key="dew_point", device_class=TEMP, state_class=MEAS,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda c: c.get("dew_point_2m"),
    ),
    OMSensor(
        key="humidity", translation_key="humidity", device_class=SensorDeviceClass.HUMIDITY,
        state_class=MEAS, native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda c: c.get("relative_humidity_2m"),
    ),
    OMSensor(
        key="pressure", translation_key="pressure", device_class=SensorDeviceClass.PRESSURE,
        state_class=MEAS, native_unit_of_measurement=UnitOfPressure.HPA,
        value_fn=lambda c: c.get("pressure_msl"),
    ),
    OMSensor(
        key="wind_speed", translation_key="wind_speed", device_class=SensorDeviceClass.WIND_SPEED,
        state_class=MEAS, native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        value_fn=lambda c: c.get("wind_speed_10m"),
    ),
    OMSensor(
        key="wind_gust", translation_key="wind_gust", device_class=SensorDeviceClass.WIND_SPEED,
        state_class=MEAS, native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        value_fn=lambda c: c.get("wind_gusts_10m"),
    ),
    OMSensor(
        key="wind_bearing", translation_key="wind_bearing", icon="mdi:compass",
        native_unit_of_measurement=DEGREE, state_class=MEAS,
        value_fn=lambda c: c.get("wind_direction_10m"),
    ),
    OMSensor(
        key="cloud_cover", translation_key="cloud_cover", icon="mdi:cloud-percent",
        state_class=MEAS, native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda c: c.get("cloud_cover"),
    ),
    OMSensor(
        key="visibility", translation_key="visibility", device_class=SensorDeviceClass.DISTANCE,
        state_class=MEAS, native_unit_of_measurement=UnitOfLength.METERS,
        value_fn=lambda c: c.get("visibility"),
    ),
    OMSensor(
        key="precipitation", translation_key="precipitation",
        device_class=SensorDeviceClass.PRECIPITATION, state_class=MEAS,
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        value_fn=lambda c: c.get("precipitation"),
    ),
    OMSensor(
        key="significant_weather", translation_key="significant_weather",
        icon="mdi:weather-partly-rainy",
        value_fn=_sig, attrs_fn=_sig_attrs,
    ),
)


# --------------------------------------------------------------------------- #
# DWD Open Data (raw ICON-D2 decoded at the grid point)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, kw_only=True)
class DwdSensor(SensorEntityDescription):
    """Raw ICON-D2 point-value sensor."""

    value_fn: Callable[[DwdIconData], StateType]


def _wind_speed(d: DwdIconData) -> StateType:
    u, v = d.values.get("u_10m"), d.values.get("v_10m")
    return round(math.hypot(u, v), 1) if u is not None and v is not None else None


def _wind_dir(d: DwdIconData) -> StateType:
    u, v = d.values.get("u_10m"), d.values.get("v_10m")
    if u is None or v is None:
        return None
    return round(math.degrees(math.atan2(-u, -v)) % 360)


def _sig_dwd(d: DwdIconData) -> StateType:
    ww = d.values.get("ww")
    if ww is None:
        return None
    return significant_weather(int(round(ww)))[1]


DWD_SENSORS: tuple[DwdSensor, ...] = (
    DwdSensor(
        key="dwd_significant_weather", translation_key="dwd_significant_weather",
        icon="mdi:weather-lightning-rainy", value_fn=_sig_dwd,
    ),
    DwdSensor(
        key="dwd_temperature", translation_key="dwd_temperature", device_class=TEMP,
        state_class=MEAS, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: _round(d.values.get("t_2m")),
    ),
    DwdSensor(
        key="dwd_dew_point", translation_key="dwd_dew_point", device_class=TEMP,
        state_class=MEAS, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: _round(d.values.get("td_2m")),
    ),
    DwdSensor(
        key="dwd_humidity", translation_key="dwd_humidity",
        device_class=SensorDeviceClass.HUMIDITY, state_class=MEAS,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda d: _round(d.values.get("relhum_2m")),
    ),
    DwdSensor(
        key="dwd_pressure", translation_key="dwd_pressure",
        device_class=SensorDeviceClass.PRESSURE, state_class=MEAS,
        native_unit_of_measurement=UnitOfPressure.HPA,
        value_fn=lambda d: _round(d.values.get("pmsl"), 1),
    ),
    DwdSensor(
        key="dwd_cloud_cover", translation_key="dwd_cloud_cover", icon="mdi:cloud-percent",
        state_class=MEAS, native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda d: _round(d.values.get("clct")),
    ),
    DwdSensor(
        key="dwd_precipitation", translation_key="dwd_precipitation",
        device_class=SensorDeviceClass.PRECIPITATION, state_class=MEAS,
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        value_fn=lambda d: _round(d.values.get("tot_prec"), 2),
    ),
    DwdSensor(
        key="dwd_wind_speed", translation_key="dwd_wind_speed",
        device_class=SensorDeviceClass.WIND_SPEED, state_class=MEAS,
        native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        value_fn=_wind_speed,
    ),
    DwdSensor(
        key="dwd_wind_gust", translation_key="dwd_wind_gust",
        device_class=SensorDeviceClass.WIND_SPEED, state_class=MEAS,
        native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        value_fn=lambda d: _round(d.values.get("vmax_10m"), 1),
    ),
    DwdSensor(
        key="dwd_wind_bearing", translation_key="dwd_wind_bearing", icon="mdi:compass",
        native_unit_of_measurement=DEGREE, state_class=MEAS, value_fn=_wind_dir,
    ),
)


def _round(value: float | None, digits: int = 1) -> float | None:
    return round(value, digits) if value is not None else None


# --------------------------------------------------------------------------- #
# ICON-D2-RUC (hourly rapid update, decoded at the grid point)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, kw_only=True)
class RucSensor(SensorEntityDescription):
    """Hourly RUC point-value sensor."""

    value_fn: Callable[[DwdRucData], StateType]


def _ruc_wind_speed(d: DwdRucData) -> StateType:
    u, v = d.values.get("U_10M"), d.values.get("V_10M")
    return round(math.hypot(u, v), 1) if u is not None and v is not None else None


def _ruc_wind_dir(d: DwdRucData) -> StateType:
    u, v = d.values.get("U_10M"), d.values.get("V_10M")
    if u is None or v is None:
        return None
    return round(math.degrees(math.atan2(-u, -v)) % 360)


def _ruc_sig(d: DwdRucData) -> StateType:
    ww = d.values.get("WW")
    return significant_weather(int(round(ww)))[1] if ww is not None else None


RUC_SENSORS: tuple[RucSensor, ...] = (
    RucSensor(
        key="ruc_significant_weather", translation_key="ruc_significant_weather",
        icon="mdi:weather-lightning-rainy", value_fn=_ruc_sig,
    ),
    RucSensor(
        key="ruc_temperature", translation_key="ruc_temperature", device_class=TEMP,
        state_class=MEAS, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: _round(d.values.get("T_2M")),
    ),
    RucSensor(
        key="ruc_dew_point", translation_key="ruc_dew_point", device_class=TEMP,
        state_class=MEAS, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: _round(d.values.get("TD_2M")),
    ),
    RucSensor(
        key="ruc_humidity", translation_key="ruc_humidity",
        device_class=SensorDeviceClass.HUMIDITY, state_class=MEAS,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda d: _round(d.values.get("RELHUM_2M")),
    ),
    RucSensor(
        key="ruc_pressure", translation_key="ruc_pressure",
        device_class=SensorDeviceClass.PRESSURE, state_class=MEAS,
        native_unit_of_measurement=UnitOfPressure.HPA,
        value_fn=lambda d: _round(d.values.get("PMSL"), 1),
    ),
    RucSensor(
        key="ruc_cloud_cover", translation_key="ruc_cloud_cover", icon="mdi:cloud-percent",
        state_class=MEAS, native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda d: _round(d.values.get("CLCT")),
    ),
    RucSensor(
        key="ruc_precipitation", translation_key="ruc_precipitation",
        device_class=SensorDeviceClass.PRECIPITATION, state_class=MEAS,
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        value_fn=lambda d: _round(d.values.get("TOT_PREC"), 2),
    ),
    RucSensor(
        key="ruc_wind_speed", translation_key="ruc_wind_speed",
        device_class=SensorDeviceClass.WIND_SPEED, state_class=MEAS,
        native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        value_fn=_ruc_wind_speed,
    ),
    RucSensor(
        key="ruc_wind_gust", translation_key="ruc_wind_gust",
        device_class=SensorDeviceClass.WIND_SPEED, state_class=MEAS,
        native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        value_fn=lambda d: _round(d.values.get("VMAX_10M"), 1),
    ),
    RucSensor(
        key="ruc_wind_bearing", translation_key="ruc_wind_bearing", icon="mdi:compass",
        native_unit_of_measurement=DEGREE, state_class=MEAS, value_fn=_ruc_wind_dir,
    ),
    RucSensor(
        key="ruc_lightning_potential", translation_key="ruc_lightning_potential",
        icon="mdi:flash", state_class=MEAS, native_unit_of_measurement="J/kg",
        value_fn=lambda d: _round(d.values.get("LPI"), 1),
    ),
)


# --------------------------------------------------------------------------- #
# DWD radar nowcast (RADOLAN RV, decoded at the grid point)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, kw_only=True)
class RadarSensorDesc(SensorEntityDescription):
    """Radar point-nowcast sensor."""

    value_fn: Callable[[RadarData], StateType]


def _radar_rain_now(d: RadarData) -> StateType:
    return d.series[0][1] if d.series else None


def _radar_rain_start(d: RadarData) -> StateType:
    """Minutes until rain first reaches 0.1 mm/h; None if it stays dry."""
    for lead, mmh in d.series:
        if mmh is not None and mmh >= 0.1:
            return lead
    return None


def _radar_precip_2h(d: RadarData) -> StateType:
    """Total precipitation expected over the next 2 h (mm)."""
    # Each future step is a 5-minute accumulation: mm = (mm/h) * 5/60.
    total = sum(mmh for lead, mmh in d.series if lead > 0 and mmh) / 12.0
    return round(total, 2)


RADAR_SENSORS: tuple[RadarSensorDesc, ...] = (
    RadarSensorDesc(
        key="radar_rain_now", translation_key="radar_rain_now",
        device_class=SensorDeviceClass.PRECIPITATION_INTENSITY, state_class=MEAS,
        native_unit_of_measurement=UnitOfVolumetricFlux.MILLIMETERS_PER_HOUR,
        value_fn=_radar_rain_now,
    ),
    RadarSensorDesc(
        key="radar_rain_start", translation_key="radar_rain_start",
        icon="mdi:weather-rainy", device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=_radar_rain_start,
    ),
    RadarSensorDesc(
        key="radar_precip_2h", translation_key="radar_precip_2h",
        device_class=SensorDeviceClass.PRECIPITATION, state_class=MEAS,
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        value_fn=_radar_precip_2h,
    ),
)


# --------------------------------------------------------------------------- #
# DWD KONRAD3D convective-cell nowcast (object-based, per location)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, kw_only=True)
class KonradSensorDesc(SensorEntityDescription):
    """Convective-cell nowcast sensor derived from KONRAD3D."""

    value_fn: Callable[[KonradPointData], StateType]
    attrs_fn: Callable[[KonradPointData], dict | None] | None = None


def _k_distance(d: KonradPointData) -> StateType:
    return round(d.nearest_distance_km, 1) if d.nearest_distance_km is not None else None


def _k_distance_attrs(d: KonradPointData) -> dict | None:
    base = {
        "reference_time": d.reference_time.isoformat(),
        "cells_nearby": d.cells_nearby,
    }
    c = d.nearest
    if c is None:
        return base
    _key, de, en = konrad_severity_band(c.severity)
    base.update(
        {
            "cell_id": c.identifier,
            "severity": c.severity,
            "severity_class": c.severity_class,
            "severity_label": de,
            "severity_label_en": en,
            "bearing": d.nearest_bearing_deg,
            "heading": c.heading_deg,
            "speed_kmh": _round(c.speed_kmh),
            "hail": c.has_hail,
            "large_hail": bool(c.large_hail_volume and c.large_hail_volume > 0),
            "gust": c.gust_flag,
            "max_gust_kmh": _round(c.max_gust_kmh),
            "mesocyclone": c.has_mesocyclone,
            "echo_top_m": _round(c.echo_top_m, 0),
            # Observed lightning activity for this cell (from DWD's own input):
            # rate (flashes/min) and density, plus the sudden-intensification jumps.
            "lightning_rate": c.lightning_rate,
            "lightning_density": c.lightning_density,
            "lightning_jumps": c.lightning_jumps,
            "first_detection": (
                c.first_detection.isoformat() if c.first_detection else None
            ),
            "forecast": [
                {"lead_min": p.lead_min, "lat": round(p.lat, 4), "lon": round(p.lon, 4)}
                for p in c.track
            ],
        }
    )
    return base


def _k_eta(d: KonradPointData) -> StateType:
    return d.eta_min


def _k_eta_attrs(d: KonradPointData) -> dict | None:
    c = d.eta_cell
    if c is None:
        return {"reference_time": d.reference_time.isoformat()}
    _key, de, _en = konrad_severity_band(c.severity)
    return {
        "reference_time": d.reference_time.isoformat(),
        "cell_id": c.identifier,
        "severity_label": de,
        "closest_km": _round(d.eta_distance_km),
        "speed_kmh": _round(c.speed_kmh),
        "heading": c.heading_deg,
    }


def _k_severity(d: KonradPointData) -> StateType:
    if d.nearest is None or d.nearest.severity is None:
        return None
    return round(d.nearest.severity, 2)


def _k_severity_attrs(d: KonradPointData) -> dict | None:
    if d.nearest is None or d.nearest.severity is None:
        return None
    _key, de, en = konrad_severity_band(d.nearest.severity)
    return {"label": de, "label_en": en, "class": d.nearest.severity_class}


def _k_count(d: KonradPointData) -> StateType:
    return d.cells_nearby


KONRAD_SENSORS: tuple[KonradSensorDesc, ...] = (
    KonradSensorDesc(
        key="konrad_cell_distance", translation_key="konrad_cell_distance",
        icon="mdi:map-marker-distance",
        device_class=SensorDeviceClass.DISTANCE, state_class=MEAS,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        value_fn=_k_distance, attrs_fn=_k_distance_attrs,
    ),
    KonradSensorDesc(
        key="konrad_cell_eta", translation_key="konrad_cell_eta",
        icon="mdi:weather-lightning", device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=_k_eta, attrs_fn=_k_eta_attrs,
    ),
    KonradSensorDesc(
        key="konrad_cell_severity", translation_key="konrad_cell_severity",
        icon="mdi:weather-lightning", state_class=MEAS,
        value_fn=_k_severity, attrs_fn=_k_severity_attrs,
    ),
    KonradSensorDesc(
        key="konrad_cells_nearby", translation_key="konrad_cells_nearby",
        icon="mdi:weather-lightning-rainy", state_class=MEAS,
        value_fn=_k_count,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DwdIconConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors."""
    data = entry.runtime_data
    entities: list[SensorEntity] = [
        OpenMeteoSensor(data.open_meteo, entry, desc) for desc in OM_SENSORS
    ]
    if data.dwd is not None:
        entities.extend(
            DwdIconSensor(data.dwd, entry, desc) for desc in DWD_SENSORS
        )
    if data.ruc is not None:
        entities.extend(
            RucSensor_(data.ruc, entry, desc) for desc in RUC_SENSORS
        )
    if data.radar is not None:
        entities.extend(
            RadarPointSensor(data.radar, entry, desc) for desc in RADAR_SENSORS
        )
    if data.konrad is not None:
        entities.extend(
            KonradSensor(data.konrad, entry, desc) for desc in KONRAD_SENSORS
        )
    async_add_entities(entities)


class OpenMeteoSensor(StableIdEntity, CoordinatorEntity[OpenMeteoCoordinator], SensorEntity):
    """Sensor exposing a single Open-Meteo current value."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    entity_description: OMSensor

    def __init__(
        self,
        coordinator: OpenMeteoCoordinator,
        entry: DwdIconConfigEntry,
        description: OMSensor,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> StateType:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data.current)

    @property
    def extra_state_attributes(self) -> dict | None:
        if not self.coordinator.data or self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data.current)


class DwdIconSensor(StableIdEntity, CoordinatorEntity[DwdIconCoordinator], SensorEntity):
    """Sensor exposing a raw ICON-D2 value decoded at the grid point."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    entity_description: DwdSensor

    def __init__(
        self,
        coordinator: DwdIconCoordinator,
        entry: DwdIconConfigEntry,
        description: DwdSensor,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> StateType:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict | None:
        data = self.coordinator.data
        if not data:
            return None
        return {
            "model_run": data.run.isoformat(),
            "forecast_hour": data.forecast_hour,
            "valid_time": data.valid_time.isoformat(),
        }


class RucSensor_(StableIdEntity, CoordinatorEntity[RucCoordinator], SensorEntity):
    """Sensor exposing an hourly ICON-D2-RUC value at the grid point."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    entity_description: RucSensor

    def __init__(
        self,
        coordinator: RucCoordinator,
        entry: DwdIconConfigEntry,
        description: RucSensor,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> StateType:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict | None:
        data = self.coordinator.data
        if not data:
            return None
        return {
            "model_run": data.run.isoformat(),
            "forecast_hour": data.forecast_hour,
            "valid_time": data.valid_time.isoformat(),
            "grid_lat": round(data.grid_lat, 4),
            "grid_lon": round(data.grid_lon, 4),
            "grid_distance_km": round(data.grid_distance_km, 2),
            # Which CCSDS decoder produced this: "builtin" or "sidecar".
            "decoder": self.coordinator.decoder_source,
        }


class RadarPointSensor(StableIdEntity, CoordinatorEntity[RadarCoordinator], SensorEntity):
    """Sensor exposing a value from the RADOLAN RV point nowcast."""

    _attr_has_entity_name = True
    _attr_attribution = RADAR_ATTRIBUTION
    entity_description: RadarSensorDesc

    def __init__(
        self,
        coordinator: RadarCoordinator,
        entry: DwdIconConfigEntry,
        description: RadarSensorDesc,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> StateType:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict | None:
        data = self.coordinator.data
        if not data:
            return None
        return {
            "model_run": data.run.isoformat(),
            "grid_lat": round(data.grid_lat, 4),
            "grid_lon": round(data.grid_lon, 4),
            "grid_distance_km": round(data.grid_distance_km, 2),
            # Full minute-by-minute (5-min step) forecast in mm/h for charts.
            "forecast": {str(lead): mmh for lead, mmh in data.series},
        }


class KonradSensor(StableIdEntity, CoordinatorEntity[KonradCoordinator], SensorEntity):
    """Sensor exposing a value from the KONRAD3D convective-cell nowcast."""

    _attr_has_entity_name = True
    _attr_attribution = KONRAD_ATTRIBUTION
    entity_description: KonradSensorDesc

    def __init__(
        self,
        coordinator: KonradCoordinator,
        entry: DwdIconConfigEntry,
        description: KonradSensorDesc,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> StateType:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict | None:
        if not self.coordinator.data or self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
