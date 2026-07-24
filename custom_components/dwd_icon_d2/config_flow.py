"""Config and options flow for DWD ICON-D2.

The form is grouped into collapsible sections and uses Home Assistant selectors
(toggles, a labelled radio group, a map picker, a URL field) so the dialog reads
in plain language instead of raw option keys. Section input arrives nested, so
it is flattened back to the flat structure the rest of the integration stores.
"""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, CONF_NAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.selector import (
    BooleanSelector,
    LocationSelector,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ENABLE_COMBINED,
    CONF_ENABLE_DWD_DIRECT,
    CONF_ENABLE_KONRAD,
    CONF_ENABLE_RADAR,
    CONF_RUC_MODE,
    CONF_RUC_SIDECAR_URL,
    DEFAULT_LATITUDE,
    DEFAULT_LONGITUDE,
    DEFAULT_NAME,
    DEFAULT_RUC_SIDECAR_URL,
    DOMAIN,
    RUC_MODE_DISABLED,
    RUC_MODES,
    resolve_ruc_mode,
)

# Section keys (also referenced by the translation files) and the map-picker
# field key, kept local since they only exist inside the form.
SECTION_PLACE = "place"
SECTION_MODEL = "model"
SECTION_NOWCAST = "nowcast"
CONF_LOCATION = "location"


def _ruc_mode_selector() -> SelectSelector:
    """Radio group whose option labels come from the `ruc_mode` translation."""
    return SelectSelector(
        SelectSelectorConfig(
            options=list(RUC_MODES),
            mode=SelectSelectorMode.LIST,
            translation_key="ruc_mode",
        )
    )


def _model_section(*, dwd: bool, mode: str, url: str) -> section:
    """The model-run data sources: raw ICON-D2 grid point + hourly RUC."""
    return section(
        vol.Schema(
            {
                vol.Required(CONF_ENABLE_DWD_DIRECT, default=dwd): BooleanSelector(),
                vol.Required(CONF_RUC_MODE, default=mode): _ruc_mode_selector(),
                vol.Optional(CONF_RUC_SIDECAR_URL, default=url): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.URL)
                ),
            }
        ),
        {"collapsed": False},
    )


def _nowcast_section(*, radar: bool, konrad: bool, combined: bool) -> section:
    """The 5-minute radar nowcasts: rain radar + convective cells."""
    return section(
        vol.Schema(
            {
                vol.Required(CONF_ENABLE_RADAR, default=radar): BooleanSelector(),
                vol.Required(CONF_ENABLE_KONRAD, default=konrad): BooleanSelector(),
                vol.Required(CONF_ENABLE_COMBINED, default=combined): BooleanSelector(),
            }
        ),
        {"collapsed": False},
    )


def _flatten(user_input: dict[str, Any]) -> dict[str, Any]:
    """Merge sectioned form input back into the flat structure that is stored."""
    flat: dict[str, Any] = {}
    for key, value in user_input.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    location = flat.pop(CONF_LOCATION, None)
    if isinstance(location, dict):
        flat[CONF_LATITUDE] = location.get("latitude")
        flat[CONF_LONGITUDE] = location.get("longitude")
    return flat


class DwdIconConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the initial setup."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            data = _flatten(user_input)
            lat = data[CONF_LATITUDE]
            lon = data[CONF_LONGITUDE]
            await self.async_set_unique_id(f"{lat:.4f},{lon:.4f}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=data[CONF_NAME], data=data)

        default_name = self.hass.config.location_name or DEFAULT_NAME
        default_lat = self.hass.config.latitude or DEFAULT_LATITUDE
        default_lon = self.hass.config.longitude or DEFAULT_LONGITUDE
        schema = vol.Schema(
            {
                vol.Required(SECTION_PLACE): section(
                    vol.Schema(
                        {
                            vol.Required(CONF_NAME, default=default_name): TextSelector(),
                            vol.Required(
                                CONF_LOCATION,
                                default={
                                    "latitude": default_lat,
                                    "longitude": default_lon,
                                },
                            ): LocationSelector(),
                        }
                    ),
                    {"collapsed": False},
                ),
                vol.Required(SECTION_MODEL): _model_section(
                    dwd=True, mode=RUC_MODE_DISABLED, url=DEFAULT_RUC_SIDECAR_URL
                ),
                vol.Required(SECTION_NOWCAST): _nowcast_section(
                    radar=False, konrad=False, combined=False
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        return DwdIconOptionsFlow()


class DwdIconOptionsFlow(OptionsFlow):
    """Turn the optional data sources on or off after setup."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=_flatten(user_input))

        opts, data = self.config_entry.options, self.config_entry.data
        cur_dwd = opts.get(CONF_ENABLE_DWD_DIRECT, data.get(CONF_ENABLE_DWD_DIRECT, True))
        cur_mode = resolve_ruc_mode(opts, data)
        cur_radar = opts.get(CONF_ENABLE_RADAR, data.get(CONF_ENABLE_RADAR, False))
        cur_konrad = opts.get(CONF_ENABLE_KONRAD, data.get(CONF_ENABLE_KONRAD, False))
        cur_combined = opts.get(
            CONF_ENABLE_COMBINED, data.get(CONF_ENABLE_COMBINED, False)
        )
        cur_url = opts.get(
            CONF_RUC_SIDECAR_URL, data.get(CONF_RUC_SIDECAR_URL, DEFAULT_RUC_SIDECAR_URL)
        )
        schema = vol.Schema(
            {
                vol.Required(SECTION_MODEL): _model_section(
                    dwd=cur_dwd, mode=cur_mode, url=cur_url
                ),
                vol.Required(SECTION_NOWCAST): _nowcast_section(
                    radar=cur_radar, konrad=cur_konrad, combined=cur_combined
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
