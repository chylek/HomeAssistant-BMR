"""Config flow for BMR integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode

from .const import DOMAIN, CannotConnect, CONF_CAN_COOL, CONF_DATA_COORDINATOR, CONF_VENTILATION_PROGRAM
from .client import Bmr, AuthException

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Required(CONF_URL): str,
        vol.Required(CONF_CAN_COOL): bool,
    }
)


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input allows us to connect.

    Data has the keys from STEP_USER_DATA_SCHEMA with values provided by the user.
    """
    session = async_get_clientsession(hass)
    client = Bmr(data[CONF_URL], data[CONF_USERNAME], data[CONF_PASSWORD], data.get(CONF_CAN_COOL, False), session)

    num_circuits = await client.getNumCircuits()
    circuit_names = await client.getCircuitNames()

    # Return info that you want to store in the config entry.
    return {
        "num_circuits": num_circuits,
        "circuit_names": circuit_names,
    }


class BMRConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for BMR."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Create the options flow."""
        return BMROptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> Any:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                user_input[CONF_URL] = user_input[CONF_URL].strip().rstrip("/")
                if "://" not in user_input[CONF_URL]:
                    user_input[CONF_URL] = "http://" + user_input[CONF_URL]
                additional = await validate_input(self.hass, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except AuthException:
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                user_input.update(additional)
                return self.async_create_entry(title="BMR", data=user_input)

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )


class BMROptionsFlow(OptionsFlow):
    """Choose the ventilation program that HA may overwrite."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> Any:
        """Handle the only step."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        entry_data = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id, {})
        coordinator = entry_data.get(CONF_DATA_COORDINATOR)
        programs = ((coordinator.data if coordinator else None) or {}).get("ventilation_programs")
        if not programs:
            return self.async_abort(reason="no_ventilation")
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Optional(
                    CONF_VENTILATION_PROGRAM,
                    description={"suggested_value": self.config_entry.options.get(CONF_VENTILATION_PROGRAM)},
                ): SelectSelector(SelectSelectorConfig(
                    options=[{"value": str(p["id"]), "label": f"{p['id'] + 1}. {p['name']}"} for p in programs],
                    mode=SelectSelectorMode.DROPDOWN,
                )),
            }),
        )
