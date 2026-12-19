"""Coordinator for fetching the Remeha Home data."""

from datetime import datetime, timedelta
import logging

import asyncio
from aiohttp.client_exceptions import ClientError, ClientResponseError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.exceptions import ConfigEntryAuthFailed

from .api import RemehaHomeAPI
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Home Assistant 2026.x turned DeviceInfo into a dataclass with a `via_device_id`
# field and deprecated the `via_device` identifier tuple (removed in 2027.8).
# Older versions only support `via_device`, so detect which one to use.
_HAS_VIA_DEVICE_ID = "via_device_id" in getattr(DeviceInfo, "__dataclass_fields__", {})

# Number of failed dashboard requests in a row that keep the last data, before the
# update fails and the entities become unavailable (one poll every 60 seconds).
MAX_TOLERATED_FAILED_UPDATES = 3

_EMPTY_CONSUMPTION_DATA = {
    "heatingEnergyConsumed": 0.0,
    "hotWaterEnergyConsumed": 0.0,
    "coolingEnergyConsumed": 0.0,
    "heatingEnergyDelivered": 0.0,
    "hotWaterEnergyDelivered": 0.0,
    "coolingEnergyDelivered": 0.0,
}


class RemehaHomeUpdateCoordinator(DataUpdateCoordinator):
    """Remeha Home update coordinator."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: RemehaHomeAPI
    ) -> None:
        """Initialize Remeha Home update coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=60),
        )
        self.api = api
        self.items = {}
        self.device_info = {}
        self.technical_info = {}
        self.appliance_consumption_data = {}
        self.appliance_last_consumption_data_update = {}
        self.heating_curves = {}
        self.pre_heat_overrides = {}
        self.heating_curve_last_update = {}
        self.failed_dashboard_updates = 0

    async def _async_update_data(self):
        """Fetch data from API endpoint.

        This is the place to pre-process the data to lookup tables
        so entities can quickly look up their data.
        """
        try:
            async with asyncio.timeout(30):
                data = await self.api.async_get_dashboard()
                _LOGGER.debug("Requested dashboard information: %s", data)
        except ClientResponseError as err:
            # Raising ConfigEntryAuthFailed will cancel future updates
            # and start a config flow with SOURCE_REAUTH (async_step_reauth)
            if err.status == 401:
                raise ConfigEntryAuthFailed from err

            return self._handle_failed_dashboard_update(err)
        except (ClientError, TimeoutError) as err:
            return self._handle_failed_dashboard_update(err)

        self.failed_dashboard_updates = 0

        # Save the current time for appliance usage data updates
        now = datetime.now()

        for appliance in data["appliances"]:
            appliance_id = appliance["applianceId"]
            self.items[appliance_id] = appliance

            # Request appliance technical information the first time it is discovered
            if appliance_id not in self.technical_info:
                self.technical_info[appliance_id] = (
                    await self.api.async_get_appliance_technical_information(
                        appliance_id
                    )
                )
                _LOGGER.debug(
                    "Requested technical information for appliance %s: %s",
                    appliance_id,
                    self.technical_info[appliance_id],
                )

            # Only update appliance usage data every 15 minutes
            if (appliance_id not in self.appliance_last_consumption_data_update) or (
                now - self.appliance_last_consumption_data_update[appliance_id]
                >= timedelta(minutes=14, seconds=45)
            ):
                try:
                    # Consumption data is optional, so never let a slow consumption
                    # endpoint fail the whole dashboard update.
                    async with asyncio.timeout(15):
                        consumption_data = (
                            await self.api.async_get_consumption_data_for_today(
                                appliance_id
                            )
                        )
                    _LOGGER.debug(
                        "Requested consumption data for appliance %s: %s",
                        appliance_id,
                        consumption_data,
                    )

                    if len(consumption_data["data"]) > 0:
                        self.appliance_consumption_data[appliance_id] = (
                            consumption_data["data"][0]
                        )
                    else:
                        # Some appliances (e.g. heat pumps) never report consumption
                        # data, so this is expected and not worth a warning.
                        _LOGGER.debug(
                            "No consumption data found for appliance %s", appliance_id
                        )
                        self.appliance_consumption_data[appliance_id] = dict(
                            _EMPTY_CONSUMPTION_DATA
                        )

                    self.appliance_last_consumption_data_update[appliance_id] = now
                except (ClientError, TimeoutError) as err:
                    _LOGGER.warning(
                        "Failed to request consumption data for appliance %s: %r",
                        appliance_id,
                        err,
                    )

            # Get the cached consumption data for the appliance or use default values
            if appliance_id in self.appliance_consumption_data:
                appliance["consumptionData"] = self.appliance_consumption_data[
                    appliance_id
                ]
            else:
                appliance["consumptionData"] = dict(_EMPTY_CONSUMPTION_DATA)

            appliance_device_kwargs = {
                "identifiers": {(DOMAIN, appliance_id)},
                "name": appliance["houseName"],
                "manufacturer": "Remeha",
                "model": self.technical_info[appliance_id]["applianceName"],
            }
            self.device_info[appliance_id] = DeviceInfo(**appliance_device_kwargs)
            via_device_kwargs = self._via_device_kwargs(
                appliance_id, appliance_device_kwargs
            )

            for climate_zone in appliance["climateZones"]:
                climate_zone_id = climate_zone["climateZoneId"]
                # This assumes that all climate zones for an appliance share the same gateway
                gateways = self.technical_info[appliance_id][
                    "internetConnectedGateways"
                ]

                if len(gateways) > 1:
                    _LOGGER.warning(
                        "Appliance %s has more than one gateway, using technical information from the first one",
                        appliance_id,
                    )

                if len(gateways) > 0:
                    gateway_info = gateways[0]
                else:
                    _LOGGER.warning(
                        "Appliance %s has no gateways, using unknown values",
                        appliance_id,
                    )
                    gateway_info = {
                        "name": "Unknown",
                        "hardwareVersion": "Unknown",
                        "softwareVersion": "Unknown",
                    }

                self._apply_pre_heat_override(climate_zone, now)
                await self._async_update_heating_curve(climate_zone_id, now)
                if (curve := self.heating_curves.get(climate_zone_id)) is not None:
                    climate_zone["heatingCurve"] = curve

                self.items[climate_zone_id] = climate_zone
                self.device_info[climate_zone_id] = DeviceInfo(
                    identifiers={(DOMAIN, climate_zone_id)},
                    name=climate_zone["name"],
                    manufacturer="Remeha",
                    model=gateway_info["name"],
                    hw_version=gateway_info["hardwareVersion"],
                    sw_version=gateway_info["softwareVersion"],
                    **via_device_kwargs,
                )

            for hot_water_zone in appliance["hotWaterZones"]:
                hot_water_zone_id = hot_water_zone["hotWaterZoneId"]
                # The API keeps reporting the old boost end time after boost has
                # been stopped early, so only keep it while boost is active.
                if hot_water_zone.get("dhwZoneMode") != "Boost":
                    hot_water_zone["boostModeEndTime"] = None
                self.items[hot_water_zone_id] = hot_water_zone
                self.device_info[hot_water_zone_id] = DeviceInfo(
                    identifiers={(DOMAIN, hot_water_zone_id)},
                    name=hot_water_zone["name"],
                    manufacturer="Remeha",
                    model="Hot Water Zone",
                    **via_device_kwargs,
                )

        return data

    def _handle_failed_dashboard_update(self, err: Exception):
        """Keep the last data when a single dashboard request fails.

        The Remeha API times out now and then. Failing the update would make every
        entity unavailable until the next poll, so keep showing the last data for
        a few polls and only fail once the API has been down for a while.
        """
        self.failed_dashboard_updates += 1
        if (
            self.data is None
            or self.failed_dashboard_updates > MAX_TOLERATED_FAILED_UPDATES
        ):
            raise UpdateFailed(
                f"Error requesting the Remeha Home dashboard: {err!r}"
            ) from err

        _LOGGER.warning(
            "Failed to request the Remeha Home dashboard (%s of %s tolerated "
            "failures in a row), "
            "keeping the last data: %r",
            self.failed_dashboard_updates,
            MAX_TOLERATED_FAILED_UPDATES,
            err,
        )
        return self.data

    def _apply_pre_heat_override(self, climate_zone: dict, now) -> None:
        """Keep a just-written pre-heat setting while the dashboard is stale.

        After a change, the dashboard can keep reporting the old pre-heat setting
        for a while. Show the written value until the dashboard reports it too, or
        for at most 5 minutes.
        """
        climate_zone_id = climate_zone["climateZoneId"]
        if (override := self.pre_heat_overrides.get(climate_zone_id)) is None:
            return
        enabled, expires = override
        pre_heat = climate_zone.get("preHeat")
        if (
            not isinstance(pre_heat, dict)
            or pre_heat.get("enabled") == enabled
            or now >= expires
        ):
            del self.pre_heat_overrides[climate_zone_id]
            return
        climate_zone["preHeat"] = {**pre_heat, "enabled": enabled}

    def set_pre_heat(self, climate_zone_id: str, enabled: bool) -> None:
        """Store a pre-heat setting that was just written."""
        self.pre_heat_overrides[climate_zone_id] = (
            enabled,
            datetime.now() + timedelta(minutes=5),
        )
        zone = self.items.get(climate_zone_id)
        if zone is not None and isinstance(zone.get("preHeat"), dict):
            zone["preHeat"] = {**zone["preHeat"], "enabled": enabled}

    async def _async_update_heating_curve(self, climate_zone_id: str, now) -> None:
        """Fetch the heating curve of a climate zone every 15 minutes.

        The heating curve is not part of the dashboard and only changes when it is
        edited, so it is cached. Zones without a heating curve are retried later.
        """
        last_update = self.heating_curve_last_update.get(climate_zone_id)
        if last_update is not None and now - last_update < timedelta(
            minutes=14, seconds=45
        ):
            return

        self.heating_curve_last_update[climate_zone_id] = now
        try:
            async with asyncio.timeout(15):
                curve = await self.api.async_get_heating_curve(climate_zone_id)
        except (ClientError, TimeoutError) as err:
            _LOGGER.debug(
                "Failed to request the heating curve of climate zone %s: %r",
                climate_zone_id,
                err,
            )
            return

        _LOGGER.debug(
            "Requested heating curve for climate zone %s: %s", climate_zone_id, curve
        )
        if isinstance(curve, dict) and "slope" in curve and "baseSetpoint" in curve:
            self.heating_curves[climate_zone_id] = curve

    def set_heating_curve(
        self, climate_zone_id: str, slope: float, base_setpoint: float
    ) -> None:
        """Store a heating curve that was just written, and refetch it next poll."""
        curve = self.heating_curves.setdefault(climate_zone_id, {})
        curve["slope"] = slope
        curve["baseSetpoint"] = base_setpoint
        self.heating_curve_last_update.pop(climate_zone_id, None)

    def _via_device_kwargs(self, appliance_id: str, appliance_device_kwargs: dict):
        """Return the DeviceInfo kwargs linking a zone device to its appliance.

        The appliance device must exist before the zone devices are created, but
        platforms are set up in parallel, so register the appliance device here.
        """
        if self.config_entry is None:
            return {}
        device = dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            **appliance_device_kwargs,
        )
        if _HAS_VIA_DEVICE_ID:
            return {"via_device_id": device.id}
        return {"via_device": (DOMAIN, appliance_id)}

    def get_by_id(self, item_id: str):
        """Return item with the specified item id."""
        return self.items.get(item_id)

    def get_device_info(self, item_id: str):
        """Return device info for the item with the specified id."""
        return self.device_info.get(item_id)
