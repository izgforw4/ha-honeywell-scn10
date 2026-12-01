"""Config and options flow."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers import selector

from homeassistant import config_entries

from .client import SCN10AuthError, SCN10Client, SCN10Error
from .const import CONF_HOST, CONF_INDOOR_SENSORS, DEFAULT_HOST, DOMAIN, UDID


class SCN10ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            client = SCN10Client(user_input[CONF_HOST], user_input[CONF_USERNAME], user_input[CONF_PASSWORD], udid=UDID)
            try:
                await self.hass.async_add_executor_job(client.login)
            except SCN10AuthError:
                errors["base"] = "invalid_auth"
            except SCN10Error:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(user_input[CONF_HOST].rstrip("/"))
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=f"SCN-10 ({user_input[CONF_HOST]})", data=user_input)
        return self.async_show_form(
            step_id="user",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=DEFAULT_HOST): str,
                    vol.Required(CONF_USERNAME): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return SCN10OptionsFlow()


class SCN10OptionsFlow(config_entries.OptionsFlow):
    """Pick indoor temperature sensors; the SCN-10 itself has no room sensor."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options.get(CONF_INDOOR_SENSORS, [])
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_INDOOR_SENSORS, default=current): selector.EntitySelector(
                        selector.EntitySelectorConfig(domain="sensor", device_class="temperature", multiple=True)
                    )
                }
            ),
        )
