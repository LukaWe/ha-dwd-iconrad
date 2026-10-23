"""Constants and shared lookups for the DWD ICON-D2 integration."""
from __future__ import annotations

from datetime import timedelta

DOMAIN = "dwd_icon_d2"

# --- Configuration keys / defaults -----------------------------------------
CONF_NAME = "name"
CONF_LATITUDE = "latitude"
CONF_LONGITUDE = "longitude"
CONF_ENABLE_DWD_DIRECT = "enable_dwd_direct"
CONF_ENABLE_RUC = "enable_ruc"  # legacy bool; superseded by CONF_RUC_MODE
CONF_ENABLE_RADAR = "enable_radar"
CONF_ENABLE_KONRAD = "enable_konrad"
CONF_ENABLE_COMBINED = "enable_combined"  # radar background + KONRAD3D cells
CONF_RUC_MODE = "ruc_mode"
CONF_RUC_SIDECAR_URL = "ruc_sidecar_url"
DEFAULT_RUC_SIDECAR_URL = "http://ruc-decoder:8092"

# How ICON-D2-RUC is decoded:
#   disabled - no RUC entities at all
#   sidecar  - a separate glibc container decodes via compiled libaec (fastest)
#   builtin  - the bundled pure-Python CCSDS decoder runs inside Home Assistant
#              (no extra container; costs CPU on the HA host)
RUC_MODE_DISABLED = "disabled"
RUC_MODE_SIDECAR = "sidecar"
RUC_MODE_BUILTIN = "builtin"
RUC_MODES = (RUC_MODE_DISABLED, RUC_MODE_SIDECAR, RUC_MODE_BUILTIN)


def resolve_ruc_mode(options: dict, data: dict) -> str:
    """Effective RUC mode, honouring the legacy enable_ruc boolean."""
    mode = options.get(CONF_RUC_MODE, data.get(CONF_RUC_MODE))
    if mode in RUC_MODES:
        return mode
    legacy = options.get(CONF_ENABLE_RUC, data.get(CONF_ENABLE_RUC, False))
    return RUC_MODE_SIDECAR if legacy else RUC_MODE_DISABLED

DEFAULT_NAME = "DWD ICON-D2"
# Fallback only (roughly the centre of Germany) — the config flow defaults to
# your Home Assistant home location instead.
DEFAULT_LATITUDE = 51.1657
DEFAULT_LONGITUDE = 10.4515

# Open-Meteo re-serves DWD ICON-D2. The model updates every 3 h; polling every
# 20 min keeps the interpolated "current" values fresh without hammering it.
OPEN_METEO_INTERVAL = timedelta(minutes=20)
# The raw GRIB2 run only changes every 3 h; check hourly and skip unchanged runs.
DWD_INTERVAL = timedelta(minutes=60)
# ICON-D2-RUC publishes a fresh run every hour; poll a bit more often to catch it.
RUC_INTERVAL = timedelta(minutes=20)
# DWD RADOLAN RV radar nowcast is refreshed every 5 minutes.
RADAR_INTERVAL = timedelta(minutes=5)
# DWD KONRAD3D convective-cell nowcast is published every 5 minutes.
KONRAD_INTERVAL = timedelta(minutes=5)

ATTRIBUTION = "Data based on ICON-D2 by Deutscher Wetterdienst (DWD)"
RADAR_ATTRIBUTION = "Radar nowcast (RADOLAN RV) by Deutscher Wetterdienst (DWD)"
KONRAD_ATTRIBUTION = "Convective-cell nowcast (KONRAD3D) by Deutscher Wetterdienst (DWD)"

# --- Open-Meteo ------------------------------------------------------------
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_MODEL = "dwd_icon_d2"

OM_CURRENT = [
    "temperature_2m",
    "relative_humidity_2m",
    "apparent_temperature",
    "dew_point_2m",
    "is_day",
    "weather_code",
    "cloud_cover",
    "pressure_msl",
    "surface_pressure",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "visibility",
    "precipitation",
]
OM_HOURLY = [
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "apparent_temperature",
    "precipitation_probability",
    "precipitation",
    "weather_code",
    "pressure_msl",
    "cloud_cover",
    "visibility",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
]
OM_DAILY = [
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "apparent_temperature_max",
    "apparent_temperature_min",
    "sunrise",
    "sunset",
    "precipitation_sum",
    "precipitation_probability_max",
    "wind_speed_10m_max",
    "wind_gusts_10m_max",
    "wind_direction_10m_dominant",
    "uv_index_max",
]

# --- DWD Open Data (raw ICON-D2 GRIB2) -------------------------------------
DWD_BASE_URL = "https://opendata.dwd.de/weather/nwp/icon-d2/grib"
# ICON-D2 main runs (UTC). No hourly RUC on the free server.
DWD_RUN_HOURS = (0, 3, 6, 9, 12, 15, 18, 21)
DWD_MAX_FORECAST_HOUR = 48

# ICON-D2-RUC (hourly rapid update). In sidecar mode the GRIB handling lives in
# sidecar/ruc_service.py; in builtin mode dwd_ruc_local.py + ccsds.py do the
# same work in-process. Both read the same DWD Open Data tree:
RUC_OPENDATA_URL = "https://opendata.dwd.de/weather/nwp/v1/m/icon-d2-ruc/p"
RUC_MAX_FORECAST_HOUR = 27
# Map layer -> native-grid GRIB params it needs (uppercase RUC naming).
RUC_LAYER_PARAMS: dict[str, tuple[str, ...]] = {
    "sigwx": ("CLCT", "WW", "U_10M", "V_10M"),
    "precip": ("TOT_PREC", "U_10M", "V_10M"),
    "temp": ("T_2M",),
    "clouds": ("CLCT",),
    "wind": ("U_10M", "V_10M"),
    # LPI (Lightning Potential Index) is on the native grid only, so it rides
    # the RUC decode path — the model map has no regular-grid equivalent.
    "lightning": ("LPI",),
}
# Layer key -> label for the RUC map's selector. Mirrors MAP_LAYERS (shared
# render branches) but adds RUC-only layers that exist on the native grid.
RUC_MAP_LAYERS: dict[str, str] = {
    "sigwx": "Signifikantes Wetter",
    "precip": "Niederschlag",
    "temp": "Temperatur (2 m)",
    "clouds": "Bewölkung",
    "wind": "Wind (10 m)",
    "lightning": "Blitzpotenzial (LPI)",
}
# GRIB parameter -> unit transform, applied after decoding at the grid point.
RUC_PARAMS: dict[str, str] = {
    "T_2M": "kelvin_to_c",
    "TD_2M": "kelvin_to_c",
    "RELHUM_2M": "identity",
    "PMSL": "pa_to_hpa",
    "CLCT": "identity",
    "TOT_PREC": "identity",
    "U_10M": "ms_to_kmh",
    "V_10M": "ms_to_kmh",
    "VMAX_10M": "ms_to_kmh",
    "WW": "identity",
    "LPI": "identity",  # Lightning Potential Index, J/kg
}

# --- DWD RADOLAN RV radar nowcast ------------------------------------------
# 5-minute precipitation nowcast on the 1 km DE1200 grid, out to +120 min in
# 5-minute steps. A single archive holds all 25 lead times as ODIM_H5 files;
# decoded in-process (pure Python + numpy), so this works without the RUC
# sidecar.
RADAR_LATEST_URL = (
    "https://opendata.dwd.de/weather/radar/composite/rv/composite_rv_LATEST.tar"
)
RADAR_MAX_MIN = 120  # RV forecasts reach +120 min
RADAR_STEP_MIN = 5   # published every 5 minutes

# --- DWD KONRAD3D convective-cell nowcast ----------------------------------
# Object-based thunderstorm-cell detection and tracking. Each 5-minute file is
# plain XML listing every convective cell in Germany with its outline, severity,
# hail/gust/mesocyclone flags, motion and a 12-step (+5..+60 min) forecast track.
# Parsed in-process with the stdlib XML parser — no GRIB, no CCSDS, no sidecar.
KONRAD_DIR_URL = "https://opendata.dwd.de/weather/radar/konrad3d/"
# DWD marks "no value" with this sentinel (also seen as -1000000000.00 / .000);
# any number at or below the guard is treated as missing.
KONRAD_SENTINEL_GUARD = -1.0e8

# Distance thresholds (km), measured to the cell centroid. These bound how far
# out each derived entity still considers a cell "relevant"; stated plainly so
# the sensors stay local and meaningful rather than reacting to storms hundreds
# of kilometres away.
KONRAD_MAX_DISTANCE_KM = 150.0   # nearest-cell / count horizon
KONRAD_NEARBY_KM = 30.0          # "storm cell nearby" alert radius
KONRAD_APPROACH_KM = 25.0        # ETA: how close a track must come to "arrive"
KONRAD_HAIL_KM = 40.0            # hail-cell alert radius
KONRAD_MESO_KM = 60.0            # mesocyclone alert radius

# KONRAD3D severity: DWD publishes an integer class plus a decimal refinement.
# The bands below are only our presentation of that decimal value for the UI —
# they are NOT official DWD warning categories. key -> (upper bound exclusive).
_KONRAD_SEVERITY_BANDS: tuple[tuple[float, str, str, str], ...] = (
    (1.0, "weak", "Schwach", "Weak"),
    (2.0, "moderate", "Mäßig", "Moderate"),
    (3.0, "strong", "Kräftig", "Strong"),
    (float("inf"), "severe", "Schwer", "Severe"),
)


def konrad_severity_band(value: float | None) -> tuple[str, str, str]:
    """Return (key, german_label, english_label) for a severity value."""
    if value is None:
        return ("none", "Keine", "None")
    for upper, key, de, en in _KONRAD_SEVERITY_BANDS:
        if value < upper:
            return (key, de, en)
    return ("severe", "Schwer", "Severe")


# --- Rendered ICON-D2 maps -------------------------------------------------
MAP_INTERVAL = timedelta(minutes=30)
MAP_TILE_SUBDIR = "dwd_icon_d2_tiles"

# Forecast-hour selector: "Auto" tracks the step nearest to now.
MAP_LEAD_HOURS = (0, 1, 2, 3, 4, 5, 6, 9, 12, 18, 24)
MAP_AUTO_LABEL = "Auto (jetzt)"
MAP_MAX_HOUR = 24  # slider range for the ICON-D2 map forecast-hour entity
MAP_RUC_MAX_HOUR = 27  # ICON-D2-RUC forecasts run to +27 h

# Selectable layers: key -> (German label, {GRIB param: render-field key}).
MAP_LAYERS: dict[str, tuple[str, dict[str, str]]] = {
    "sigwx": ("Signifikantes Wetter",
              {"clct": "clct", "ww": "ww", "u_10m": "u", "v_10m": "v"}),
    "precip": ("Niederschlag", {"tot_prec": "precip", "u_10m": "u", "v_10m": "v"}),
    "temp": ("Temperatur (2 m)", {"t_2m": "t2m"}),
    "clouds": ("Bewölkung", {"clct": "clct"}),
    "wind": ("Wind (10 m)", {"u_10m": "u", "v_10m": "v"}),
}
MAP_DEFAULT_LAYER = "sigwx"

# Selectable extents: key -> (half_lat, half_lon, zoom).
MAP_AREAS: dict[str, tuple[float, float, int]] = {
    "Nah": (0.45, 0.72, 10),
    "Mittel": (0.66, 1.12, 9),
    "Weit": (1.5, 2.5, 8),
}
MAP_DEFAULT_AREA = "Mittel"

# Parameters pulled straight from DWD and decoded at the configured grid point.
# key: directory name on the open-data server (also the filename token).
# Each entry: (friendly name, unit after transform, transform-kind)
DWD_PARAMS: dict[str, tuple[str, str, str]] = {
    "t_2m": ("Temperature", "°C", "kelvin_to_c"),
    "relhum_2m": ("Humidity", "%", "identity"),
    "td_2m": ("Dew point", "°C", "kelvin_to_c"),
    "pmsl": ("Pressure", "hPa", "pa_to_hpa"),
    "clct": ("Cloud cover", "%", "identity"),
    "tot_prec": ("Precipitation", "mm", "identity"),
    "u_10m": ("Wind u", "km/h", "ms_to_kmh"),
    "v_10m": ("Wind v", "km/h", "ms_to_kmh"),
    "vmax_10m": ("Wind gust", "km/h", "ms_to_kmh"),
    "ww": ("Significant weather", "code", "identity"),
}


def apply_transform(kind: str, value: float) -> float:
    """Convert a raw GRIB value to the human-facing unit."""
    if value != value:  # NaN
        return value
    if kind == "kelvin_to_c":
        return value - 273.15
    if kind == "pa_to_hpa":
        return value / 100.0
    if kind == "ms_to_kmh":
        return value * 3.6
    return value


# --- WMO weather-code interpretation ---------------------------------------
# Valid Home Assistant weather conditions.
_C_CLEAR_NIGHT = "clear-night"
_C_CLOUDY = "cloudy"
_C_FOG = "fog"
_C_LIGHTNING_RAINY = "lightning-rainy"
_C_PARTLY = "partlycloudy"
_C_POURING = "pouring"
_C_RAINY = "rainy"
_C_SNOWY = "snowy"
_C_SNOWY_RAINY = "snowy-rainy"
_C_SUNNY = "sunny"

_WMO_TO_CONDITION: dict[int, str] = {
    0: _C_SUNNY,
    1: _C_PARTLY,
    2: _C_PARTLY,
    3: _C_CLOUDY,
    45: _C_FOG,
    48: _C_FOG,
    51: _C_RAINY,
    53: _C_RAINY,
    55: _C_RAINY,
    56: _C_SNOWY_RAINY,
    57: _C_SNOWY_RAINY,
    61: _C_RAINY,
    63: _C_RAINY,
    65: _C_POURING,
    66: _C_SNOWY_RAINY,
    67: _C_SNOWY_RAINY,
    71: _C_SNOWY,
    73: _C_SNOWY,
    75: _C_SNOWY,
    77: _C_SNOWY,
    80: _C_RAINY,
    81: _C_RAINY,
    82: _C_POURING,
    85: _C_SNOWY,
    86: _C_SNOWY,
    95: _C_LIGHTNING_RAINY,
    96: _C_LIGHTNING_RAINY,
    99: _C_LIGHTNING_RAINY,
}


def wmo_to_condition(code: int | None, is_day: bool = True) -> str | None:
    """Map a WMO ww code to a Home Assistant weather condition."""
    if code is None:
        return None
    cond = _WMO_TO_CONDITION.get(int(code), "exceptional")
    if cond == _C_SUNNY and not is_day:
        return _C_CLEAR_NIGHT
    return cond


# "Significant weather" categories. Covers the fuller WMO ww
# table (incl. sleet 68/69 and mixed showers 83/84) that the DWD ww GRIB emits.
_SIG_LABELS: dict[str, tuple[str, str]] = {
    "clear": ("Klar", "Clear"),
    "fair": ("Heiter", "Fair"),
    "partly": ("Wolkig", "Partly cloudy"),
    "cloudy": ("Bedeckt", "Overcast"),
    "fog": ("Nebel / Reifbildung", "Fog"),
    "rain_light": ("Regen leicht", "Light rain"),
    "rain_moderate": ("Regen mäßig", "Moderate rain"),
    "rain_heavy": ("Regen stark", "Heavy rain"),
    "freezing_rain": ("Gefrierender Regen", "Freezing rain"),
    "sleet": ("Schneeregen", "Sleet"),
    "snow_light": ("Schneefall leicht", "Light snow"),
    "snow_moderate": ("Schneefall mäßig", "Moderate snow"),
    "snow_heavy": ("Schneefall stark", "Heavy snow"),
    "thunderstorm": ("Gewitter", "Thunderstorm"),
    "thunderstorm_strong": ("Gewitter stark", "Severe thunderstorm"),
    "unknown": ("Unbekannt", "Unknown"),
}

_WMO_TO_SIG: dict[int, str] = {
    0: "clear", 1: "fair", 2: "partly", 3: "cloudy",
    45: "fog", 48: "fog",
    51: "rain_light", 53: "rain_moderate", 55: "rain_heavy",
    56: "freezing_rain", 57: "freezing_rain",
    61: "rain_light", 63: "rain_moderate", 65: "rain_heavy",
    66: "freezing_rain", 67: "freezing_rain",
    68: "sleet", 69: "sleet",
    71: "snow_light", 73: "snow_moderate", 75: "snow_heavy",
    77: "snow_light",
    80: "rain_light", 81: "rain_moderate", 82: "rain_heavy",
    83: "sleet", 84: "sleet",
    85: "snow_light", 86: "snow_heavy",
    95: "thunderstorm", 96: "thunderstorm_strong", 99: "thunderstorm_strong",
}


def significant_weather(code: int | None) -> tuple[str, str, str]:
    """Return (key, german_label, english_label) for a WMO ww code."""
    if code is None:
        key = "unknown"
    else:
        key = _WMO_TO_SIG.get(int(code), "unknown")
    de, en = _SIG_LABELS[key]
    return key, de, en
