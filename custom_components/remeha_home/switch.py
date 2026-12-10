"""Platform for switch integration."""

from __future__ import annotations
import logging


from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import RemehaHomeAPI
from .boost import DhwBoostController
from .const import DOMAIN
from .coordinator import RemehaHomeUpdateCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up the Remeha Home switch entities from a config entry."""
    api = hass.data[DOMAIN][entry.entry_id]["api"]
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    entities = []
    for appliance in coordinator.data["appliances"]:
        for climate_zone in appliance["climateZones"]:
            climate_zone_id = climate_zone["climateZoneId"]

            entities.append(
                RemehaHomeFireplaceModeSwitch(api, coordinator, climate_zone_id)
            )

            if appliance.get("capabilityPreHeat") and isinstance(
                (climate_zone.get("preHeat") or {}).get("enabled"), bool
            ):
                entities.append(
                    RemehaHomePreHeatSwitch(
                        api, coordinator, appliance["applianceId"], climate_zone_id
                    )
                )

    boost_controllers = hass.data[DOMAIN][entry.entry_id]["boost_controllers"]
    for hot_water_zone_id, controller in boost_controllers.items():
        entities.append(
            RemehaHomeDhwBoostSwitch(coordinator, hot_water_zone_id, controller)
        )

    async_add_entities(entities)


class RemehaHomeSwitch(CoordinatorEntity, SwitchEntity):
    """Representation of a switch."""

    _attr_has_entity_name = True

    def __init__(
        self,
        api: RemehaHomeAPI,
        coordinator: RemehaHomeUpdateCoordinator,
        climate_zone_id: str,
        entity_description: SwitchEntityDescription,
    ) -> None:
        """Create a Remeha Home switch entity."""
        super().__init__(coordinator)
        self.api = api
        self.climate_zone_id = climate_zone_id
        self.entity_description = entity_description

        self._attr_unique_id = "_".join(
            [DOMAIN, self.climate_zone_id, entity_description.key]
        )

    @property
    def _data(self):
        """Return the climate zone data for this switch."""
        return self.coordinator.get_by_id(self.climate_zone_id)

    @property
    def is_on(self) -> bool:
        """Return the state of this switch."""
        return self._data[self.entity_description.key]

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info for this device."""
        return self.coordinator.get_device_info(self.climate_zone_id)


class RemehaHomeFireplaceModeSwitch(RemehaHomeSwitch):
    """Representation of a fireplace mode switch."""

    def __init__(
        self,
        api: RemehaHomeAPI,
        coordinator: RemehaHomeUpdateCoordinator,
        climate_zone_id: str,
    ) -> None:
        """Create a Remeha Home fireplace mode switch entity."""
        super().__init__(
            api,
            coordinator,
            climate_zone_id,
            SwitchEntityDescription(
                key="firePlaceModeActive",
                name="Fireplace Mode",
                device_class=SwitchDeviceClass.SWITCH,
            ),
        )

    @property
    def icon(self):
        """Return the icon for this switch."""
        if self.is_on:
            return "mdi:fireplace"
        return "mdi:fireplace-off"

    async def async_turn_on(self, **kwargs):
        """Turn the entity on."""
        _LOGGER.debug("Enable fireplace mode")
        await self.api.async_set_fireplace_mode(self.climate_zone_id, True)
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs):
        """Turn the entity off."""
        _LOGGER.debug("Disable fireplace mode")
        await self.api.async_set_fireplace_mode(self.climate_zone_id, False)
        await self.coordinator.async_request_refresh()


class RemehaHomePreHeatSwitch(CoordinatorEntity, SwitchEntity):
    """Switch to turn pre-heat of a climate zone on or off.

    With pre-heat on, the zone starts heating early to reach the next setpoint of
    the clock program on time. The Pre-heat Active binary sensor shows when it does.
    """

    _attr_has_entity_name = True
    _attr_name = "Pre-heat"
    _attr_icon = "mdi:clock-start"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        api: RemehaHomeAPI,
        coordinator: RemehaHomeUpdateCoordinator,
        appliance_id: str,
        climate_zone_id: str,
    ) -> None:
        """Create a Remeha Home pre-heat switch entity."""
        super().__init__(coordinator)
        self.api = api
        self.appliance_id = appliance_id
        self.climate_zone_id = climate_zone_id
        # Same unique id as upstream PR msvisser/remeha_home#122
        self._attr_unique_id = "_".join([DOMAIN, climate_zone_id, "preHeat.enabled"])

    @property
    def is_on(self) -> bool | None:
        """Return whether pre-heat is on."""
        zone = self.coordinator.get_by_id(self.climate_zone_id) or {}
        return (zone.get("preHeat") or {}).get("enabled")

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info for this device."""
        return self.coordinator.get_device_info(self.climate_zone_id)

    async def async_turn_on(self, **kwargs):
        """Turn pre-heat on."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs):
        """Turn pre-heat off."""
        await self._async_set(False)

    async def _async_set(self, enabled: bool) -> None:
        """Send pre-heat for all zones of the appliance, with this one changed."""
        appliance = self.coordinator.get_by_id(self.appliance_id) or {}
        enabled_by_zone = {}
        for zone in appliance.get("climateZones", []):
            zone_enabled = (zone.get("preHeat") or {}).get("enabled")
            if isinstance(zone_enabled, bool):
                enabled_by_zone[zone["climateZoneId"]] = zone_enabled
        enabled_by_zone[self.climate_zone_id] = enabled

        _LOGGER.debug("Setting pre-heat to %s", enabled_by_zone)
        await self.api.async_set_pre_heat(self.appliance_id, enabled_by_zone)
        self.coordinator.set_pre_heat(self.climate_zone_id, enabled)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class RemehaHomeDhwBoostSwitch(CoordinatorEntity, SwitchEntity):
    """Switch to boost a hot water zone (native or emulated, see boost.py)."""

    _attr_has_entity_name = True
    _attr_name = "Boost"
    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self,
        coordinator: RemehaHomeUpdateCoordinator,
        hot_water_zone_id: str,
        controller: DhwBoostController,
    ) -> None:
        """Create a Remeha Home hot water boost switch entity."""
        super().__init__(coordinator)
        self.hot_water_zone_id = hot_water_zone_id
        self.controller = controller
        self._attr_unique_id = "_".join([DOMAIN, self.hot_water_zone_id, "boost"])

    @property
    def is_on(self) -> bool:
        """Return whether a boost is running."""
        return self.controller.is_active

    @property
    def icon(self):
        """Return the icon for this switch."""
        return "mdi:water-boiler-alert" if self.is_on else "mdi:water-boiler"

    @property
    def extra_state_attributes(self):
        """Return the boost method and end time."""
        end_time = self.controller.end_time
        return {
            "boost_method": self.controller.method,
            "boost_end_time": end_time.isoformat() if end_time else None,
        }

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info for this device."""
        return self.coordinator.get_device_info(self.hot_water_zone_id)

    async def async_turn_on(self, **kwargs):
        """Start a boost."""
        await self.controller.async_start()

    async def async_turn_off(self, **kwargs):
        """Stop the boost and return to the previous mode (schedule for native)."""
        await self.controller.async_stop(restore=True)
