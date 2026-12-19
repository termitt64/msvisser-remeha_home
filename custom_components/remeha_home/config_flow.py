"""Config flow for Remeha Home."""

from typing import Any
import logging

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, OptionsFlow
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import AbstractOAuth2FlowHandler

from .const import (
    BOOST_METHOD_EMULATED,
    BOOST_METHOD_NATIVE,
    CONF_BOOST_DURATION,
    CONF_BOOST_METHOD,
    DEFAULT_BOOST_DURATION,
    DOMAIN,
)
from .api import RemehaHomeAuthFailed, RemehaHomeOAuth2Implementation

_LOGGER = logging.getLogger(__name__)


class RemehaHomeLoginFlowHandler(AbstractOAuth2FlowHandler, domain=DOMAIN):
    """Config flow to handle RemehaHome authentication."""

    DOMAIN = DOMAIN

    def __init__(self):
        """Create a Remeha Home login flow."""
        super().__init__()
        self.flow_impl: RemehaHomeOAuth2Implementation = None  # type: ignore

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return RemehaHomeOptionsFlow()

    @property
    def logger(self) -> logging.Logger:
        """Return logger."""
        return _LOGGER

    async def async_step_reauth(self, user_input=None):
        """Perform reauth upon an API authentication error."""
        _LOGGER.debug("reauth %s", user_input)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        """Dialog that informs the user that reauth is required."""
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm",
                data_schema=vol.Schema({}),
                last_step=False,
            )
        return await self.async_step_user()

    async def async_step_user(self, user_input=None):
        """Handle a flow start."""
        await self.async_set_unique_id(DOMAIN)

        # Create a new session with a cookie jar that does not quote cookies
        # This is necessary to avoid issues with the Remeha Home authentication flow
        cookie_jar = aiohttp.CookieJar(quote_cookie=False)

        self.async_register_implementation(
            self.hass,
            RemehaHomeOAuth2Implementation(
                async_create_clientsession(self.hass, cookie_jar=cookie_jar)
            ),
        )

        return await super().async_step_user(user_input)

    async def async_step_auth(self, user_input=None) -> dict[str, Any]:
        """Create an entry for auth."""
        errors = {}

        if user_input and CONF_EMAIL in user_input and CONF_PASSWORD in user_input:
            self.external_data = {
                "email": user_input[CONF_EMAIL],
                "password": user_input[CONF_PASSWORD],
            }
            try:
                return await self.async_step_creation()
            except RemehaHomeAuthFailed:
                errors["base"] = "failed_to_authenticate"

        if user_input is None or errors:
            return self.async_show_form(
                step_id="auth",
                data_schema=vol.Schema(
                    {
                        vol.Required(CONF_EMAIL, default=""): str,
                        vol.Required(CONF_PASSWORD, default=""): str,
                    }
                ),
                last_step=False,
                errors=errors,
            )

        return self.async_abort(reason="failed_to_authenticate")

    async def async_oauth_create_entry(self, data: dict) -> dict:
        """Create an oauth config entry or update existing entry for reauth."""
        existing_entry = await self.async_set_unique_id(DOMAIN)
        if existing_entry:
            self.hass.config_entries.async_update_entry(existing_entry, data=data)
            await self.hass.config_entries.async_reload(existing_entry.entry_id)
            return self.async_abort(reason="reauth_successful")

        return self.async_create_entry(title=self.external_data["email"], data=data)


class RemehaHomeOptionsFlow(OptionsFlow):
    """Options for Remeha Home."""

    async def async_step_init(self, user_input=None):
        """Manage the hot water boost options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        options = self.config_entry.options
        schema = {
            # Without a stored choice, the default depends on the appliance type
            vol.Optional(
                CONF_BOOST_METHOD,
                description={"suggested_value": options.get(CONF_BOOST_METHOD)},
            ): vol.In([BOOST_METHOD_EMULATED, BOOST_METHOD_NATIVE]),
            vol.Required(
                CONF_BOOST_DURATION,
                default=options.get(CONF_BOOST_DURATION, DEFAULT_BOOST_DURATION),
            ): vol.All(vol.Coerce(int), vol.Range(min=5, max=240)),
        }
        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))
