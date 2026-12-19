"""Hot water boost handling for Remeha Home.

Native boost uses the API's boost mode. On some appliances, such as a De Dietrich
Alezio S heat pump (EHC-04 with a Smart TC° RU2 thermostat), the cloud accepts and
reports boost mode, but it does not create a hot water demand. Emulated boost
switches the zone to continuous comfort instead, and restores the previous mode
when the boost duration has passed or the water has reached the comfort setpoint.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import logging

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
import homeassistant.util.dt as dt_util

from .api import RemehaHomeAPI
from .const import (
    BOOST_METHOD_EMULATED,
    CONF_BOOST_DURATION,
    CONF_BOOST_METHOD,
    DEFAULT_BOOST_DURATION,
    DOMAIN,
)
from .coordinator import RemehaHomeUpdateCoordinator
from .util import parse_api_time

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1

# If continuous comfort is not reported within this time after starting an
# emulated boost, the mode change apparently failed and the boost is abandoned.
CONFIRM_TIMEOUT = timedelta(minutes=5)

MODE_CONTINUOUS_COMFORT = "ContinuousComfort"
MODE_SCHEDULING = "Scheduling"
MODE_OFF = "Off"
MODE_BOOST = "Boost"


def default_boost_method(appliance: dict) -> str:
    """Return the default boost method for an appliance."""
    # Native boost was observed not to create a hot water demand on a heat pump
    if appliance.get("applianceType") == "HeatPump":
        return BOOST_METHOD_EMULATED
    return "native"


class DhwBoostController:
    """Control boost for one hot water zone, shared by the boost entities."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: RemehaHomeAPI,
        coordinator: RemehaHomeUpdateCoordinator,
        store: Store,
        stored: dict,
        hot_water_zone_id: str,
        method: str,
        duration: timedelta,
    ) -> None:
        """Create a boost controller."""
        self.hass = hass
        self.api = api
        self.coordinator = coordinator
        self.hot_water_zone_id = hot_water_zone_id
        self.method = method
        self.duration = duration
        self._store = store
        self._stored = stored
        self._unsub_timer: CALLBACK_TYPE | None = None
        # Zone data of the last poll that reported another mode during a boost.
        # The coordinator creates new zone data on every poll, so comparing the
        # object tells a new poll apart from a repeated listener update.
        self._mismatch_zone: dict | None = None

    # --- state -------------------------------------------------------------

    @property
    def emulated(self) -> bool:
        """Return whether boost is emulated with continuous comfort."""
        return self.method == BOOST_METHOD_EMULATED

    @property
    def _zone(self) -> dict:
        return self.coordinator.get_by_id(self.hot_water_zone_id) or {}

    @property
    def _state(self) -> dict | None:
        """Return the persisted emulated boost state, if a boost is running."""
        return self._stored.get(self.hot_water_zone_id)

    @property
    def is_active(self) -> bool:
        """Return whether a boost is running.

        A native boost started elsewhere (e.g. in the app) also counts, so it can
        be seen and stopped even when emulated boost is configured.
        """
        if self.emulated and self._state is not None:
            return True
        return self._zone.get("dhwZoneMode") == MODE_BOOST

    @property
    def end_time(self) -> datetime | None:
        """Return when the running boost ends."""
        if self.emulated:
            if (state := self._state) is None:
                return None
            return dt_util.parse_datetime(state["end_time"])
        return parse_api_time(self._zone.get("boostModeEndTime"), "boostModeEndTime")

    async def _async_save(self) -> None:
        await self._store.async_save(self._stored)

    @callback
    def _async_notify(self) -> None:
        """Let the coordinator entities pick up the new boost state."""
        self.coordinator.async_update_listeners()

    # --- lifecycle ---------------------------------------------------------

    async def async_setup(self) -> Callable[[], None]:
        """Resume a persisted emulated boost and start following updates."""
        unsub_listener = self.coordinator.async_add_listener(self._handle_update)
        if self._state is not None:
            if not self.emulated:
                # The method was switched to native while a boost was running
                await self.async_stop(restore=True)
            elif (end := self.end_time) is None or end <= dt_util.utcnow():
                _LOGGER.debug("Emulated boost ended while Home Assistant was down")
                await self.async_stop(restore=True)
            else:
                _LOGGER.debug("Resuming emulated boost until %s", end)
                self._schedule_timer(end)

        def unload() -> None:
            unsub_listener()
            self._cancel_timer()

        return unload

    def _schedule_timer(self, end: datetime) -> None:
        self._cancel_timer()
        self._unsub_timer = async_track_point_in_utc_time(
            self.hass, self._async_timer_fired, end
        )

    def _cancel_timer(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None

    async def _async_timer_fired(self, _now: datetime) -> None:
        self._unsub_timer = None
        _LOGGER.debug("Emulated boost duration has passed")
        await self.async_stop(restore=True)

    # --- actions -----------------------------------------------------------

    async def async_start(self) -> None:
        """Start a boost."""
        if not self.emulated:
            await self.api.async_activate_dhw_boost(self.hot_water_zone_id)
            self._zone["dhwZoneMode"] = MODE_BOOST
            self._async_notify()
            await self.coordinator.async_request_refresh()
            return

        now = dt_util.utcnow()
        if (state := self._state) is not None:
            # Already boosting: only extend the boost
            previous_mode = state["previous_mode"]
        else:
            previous_mode = self._zone.get("dhwZoneMode")
            await self.api.async_set_dhw_mode_continuous_comfort(
                self.hot_water_zone_id
            )

        end = now + self.duration
        self._stored[self.hot_water_zone_id] = {
            "previous_mode": previous_mode,
            "start_time": (state or {}).get("start_time", now.isoformat()),
            "end_time": end.isoformat(),
            "confirmed": (state or {}).get("confirmed", False),
        }
        await self._async_save()
        self._schedule_timer(end)
        _LOGGER.debug(
            "Emulated boost started until %s, previous mode %s", end, previous_mode
        )
        self._async_notify()
        await self.coordinator.async_request_refresh()

    async def async_stop(self, restore: bool = True) -> None:
        """Stop a boost, restoring the previous mode if requested."""
        if not self.emulated or self._state is None:
            if self._state is not None:
                # Left over from emulated boost before the method was changed
                restore_mode = self._state["previous_mode"]
                self._stored.pop(self.hot_water_zone_id)
                await self._async_save()
                if restore:
                    await self._async_set_mode(restore_mode)
                return
            if restore and self.is_active:
                # Native boost has no cancel endpoint; return to the schedule
                await self.api.async_set_dhw_mode_schedule(self.hot_water_zone_id)
                self._zone["dhwZoneMode"] = MODE_SCHEDULING
                self._async_notify()
                await self.coordinator.async_request_refresh()
            return

        state = self._stored.pop(self.hot_water_zone_id)
        self._mismatch_zone = None
        await self._async_save()
        self._cancel_timer()
        _LOGGER.debug(
            "Emulated boost stopped (restore=%s, previous mode %s)",
            restore,
            state["previous_mode"],
        )
        if restore:
            await self._async_set_mode(state["previous_mode"])
        self._async_notify()

    @callback
    def async_cancel(self) -> None:
        """Forget a running emulated boost without changing the mode.

        Used when the user selects another mode, which replaces the boost.
        """
        if self._state is None:
            return
        _LOGGER.debug("Emulated boost cancelled by a mode change")
        self._mismatch_zone = None
        self._stored.pop(self.hot_water_zone_id)
        self._cancel_timer()
        self.hass.async_create_task(self._async_save())
        self._async_notify()

    async def _async_set_mode(self, mode: str | None) -> None:
        """Switch the zone to a Remeha mode."""
        if mode == MODE_CONTINUOUS_COMFORT:
            return  # The zone is still in continuous comfort
        if mode == MODE_OFF:
            await self.api.async_set_dhw_mode_anti_frost(self.hot_water_zone_id)
        else:
            # Scheduling, and the fallback for Boost or unknown modes
            mode = MODE_SCHEDULING
            await self.api.async_set_dhw_mode_schedule(self.hot_water_zone_id)
        self._zone["dhwZoneMode"] = mode
        await self.coordinator.async_request_refresh()

    # --- coordinator updates -----------------------------------------------

    @callback
    def _handle_update(self) -> None:
        """Finish or cancel an emulated boost based on fresh dashboard data."""
        if not self.emulated or (state := self._state) is None:
            return
        zone = self._zone
        mode = zone.get("dhwZoneMode")

        if not state["confirmed"]:
            if mode == MODE_CONTINUOUS_COMFORT:
                state["confirmed"] = True
                self.hass.async_create_task(self._async_save())
            elif dt_util.utcnow() - dt_util.parse_datetime(
                state["start_time"]
            ) > CONFIRM_TIMEOUT:
                _LOGGER.warning(
                    "Hot water zone did not switch to continuous comfort, "
                    "abandoning the emulated boost"
                )
                self.async_cancel()
            return

        if mode != MODE_CONTINUOUS_COMFORT:
            # Changed outside of Home Assistant, e.g. in the app. A single poll can
            # still return stale data, so only cancel when two polls agree.
            if self._mismatch_zone is None:
                self._mismatch_zone = zone
                _LOGGER.debug(
                    "Hot water mode reported as %s during emulated boost, "
                    "waiting for the next poll",
                    mode,
                )
            elif self._mismatch_zone is not zone:
                _LOGGER.debug(
                    "Hot water mode changed to %s during emulated boost", mode
                )
                self.async_cancel()
            return
        self._mismatch_zone = None

        temperature = zone.get("dhwTemperature")
        comfort = zone.get("comfortSetPoint")
        if temperature is not None and comfort is not None and temperature >= comfort:
            _LOGGER.debug("Hot water reached %s C, ending the emulated boost", comfort)
            self.hass.async_create_task(self.async_stop(restore=True))


async def async_setup_boost_controllers(
    hass: HomeAssistant,
    entry_id: str,
    options: dict,
    api: RemehaHomeAPI,
    coordinator: RemehaHomeUpdateCoordinator,
) -> tuple[dict[str, DhwBoostController], Callable[[], None]]:
    """Create a boost controller for every hot water zone that supports boost."""
    store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.boost")
    stored = await store.async_load() or {}
    duration = timedelta(
        minutes=options.get(CONF_BOOST_DURATION, DEFAULT_BOOST_DURATION)
    )

    controllers: dict[str, DhwBoostController] = {}
    unloads: list[Callable[[], None]] = []
    for appliance in coordinator.data["appliances"]:
        method = options.get(CONF_BOOST_METHOD) or default_boost_method(appliance)
        for zone in appliance["hotWaterZones"]:
            if not zone.get("capabilityBoostMode") and method != BOOST_METHOD_EMULATED:
                continue
            controller = DhwBoostController(
                hass,
                api,
                coordinator,
                store,
                stored,
                zone["hotWaterZoneId"],
                method,
                duration,
            )
            unloads.append(await controller.async_setup())
            controllers[zone["hotWaterZoneId"]] = controller

    def unload_all() -> None:
        for unload in unloads:
            unload()

    return controllers, unload_all
