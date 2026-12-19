"""Tests for the emulated hot water boost (custom_components/remeha_home/boost.py).

Run with `python3 tests/test_emulated_boost.py` (or pytest). They use a bare Home
Assistant core instance with a mocked API and coordinator; no requests are sent.
"""

import asyncio
from datetime import timedelta
import os
import sys
import tempfile
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "custom_components")
)

from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers.storage import Store  # noqa: E402
import homeassistant.util.dt as dt_util  # noqa: E402

from remeha_home.boost import (  # noqa: E402
    STORAGE_VERSION,
    async_setup_boost_controllers,
)
from remeha_home.water_heater import RemehaHomeWaterHeaterEntity  # noqa: E402

ZONE_ID = "hot-water-zone"


def make_dashboard(mode="Scheduling", temperature=28.0):
    return {
        "appliances": [
            {
                "applianceId": "appliance",
                "applianceType": "HeatPump",
                "hotWaterZones": [
                    {
                        "hotWaterZoneId": ZONE_ID,
                        "dhwZoneMode": mode,
                        "dhwTemperature": temperature,
                        "comfortSetPoint": 47.0,
                        "reducedSetpoint": 33.0,
                        "targetSetpoint": 33.0,
                        "capabilityBoostMode": True,
                        "setPointRanges": {
                            "comfortSetpointMin": 40.0,
                            "comfortSetpointMax": 65.0,
                            "reducedSetpointMin": 10.0,
                            "reducedSetpointMax": 60.0,
                        },
                    }
                ],
                "climateZones": [],
            }
        ]
    }


class FakeCoordinator:
    """Just enough of the update coordinator for the boost controller."""

    def __init__(self):
        self.data = make_dashboard()
        self._listeners = []

    def get_by_id(self, item_id):
        return self.data["appliances"][0]["hotWaterZones"][0]

    def async_add_listener(self, listener):
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def async_update_listeners(self):
        for listener in list(self._listeners):
            listener()

    async def async_request_refresh(self):
        pass

    def poll(self, **zone_values):
        """Simulate a dashboard poll: new zone data, like the real coordinator."""
        zones = self.data["appliances"][0]["hotWaterZones"]
        zones[0] = {**zones[0], **zone_values}
        self.async_update_listeners()


def make_api():
    api = MagicMock()
    for name in (
        "async_set_dhw_mode_continuous_comfort",
        "async_set_dhw_mode_schedule",
        "async_set_dhw_mode_anti_frost",
        "async_activate_dhw_boost",
    ):
        setattr(api, name, AsyncMock())
    return api


async def setup(hass, api, coordinator, options=None):
    controllers, unload = await async_setup_boost_controllers(
        hass, "entry", options or {}, api, coordinator
    )
    return controllers[ZONE_ID], unload


async def settle(hass):
    await hass.async_block_till_done()


def run(test):
    """Run an async test with a fresh Home Assistant instance."""

    async def wrapper():
        hass = HomeAssistant(tempfile.mkdtemp())
        try:
            await test(hass)
        finally:
            await hass.async_stop(force=True)

    asyncio.run(wrapper())


# --- tests ---------------------------------------------------------------------


def test_heat_pump_defaults_to_emulated_and_native_stays_available():
    async def test(hass):
        controller, _ = await setup(hass, make_api(), FakeCoordinator())
        assert controller.method == "emulated"
        controller, _ = await setup(
            hass, make_api(), FakeCoordinator(), {"boost_method": "native"}
        )
        api = controller.api
        await controller.async_start()
        api.async_activate_dhw_boost.assert_awaited_once_with(ZONE_ID)
        api.async_set_dhw_mode_continuous_comfort.assert_not_awaited()

    run(test)


def test_start_switches_to_continuous_comfort():
    async def test(hass):
        api, coordinator = make_api(), FakeCoordinator()
        controller, _ = await setup(hass, api, coordinator)
        await controller.async_start()
        api.async_set_dhw_mode_continuous_comfort.assert_awaited_once_with(ZONE_ID)
        api.async_activate_dhw_boost.assert_not_awaited()
        assert controller.is_active
        remaining = controller.end_time - dt_util.utcnow()
        assert timedelta(minutes=59) < remaining <= timedelta(minutes=60)
        # The API still reports the old mode until the next poll: not a cancel
        coordinator.poll(dhwZoneMode="Scheduling")
        assert controller.is_active

    run(test)


def test_timer_end_restores_previous_mode():
    async def test(hass):
        api, coordinator = make_api(), FakeCoordinator()
        coordinator.poll(dhwZoneMode="Off")  # eco before the boost
        controller, _ = await setup(
            hass, api, coordinator, {"boost_duration": 60}
        )
        controller.duration = timedelta(seconds=1)  # shorten for the test
        await controller.async_start()
        coordinator.poll(dhwZoneMode="ContinuousComfort")
        await asyncio.sleep(1.5)
        await settle(hass)
        assert not controller.is_active
        api.async_set_dhw_mode_anti_frost.assert_awaited_once_with(ZONE_ID)

    run(test)


def test_reaching_comfort_setpoint_ends_boost():
    async def test(hass):
        api, coordinator = make_api(), FakeCoordinator()
        controller, _ = await setup(hass, api, coordinator)
        await controller.async_start()
        coordinator.poll(dhwZoneMode="ContinuousComfort", dhwTemperature=40.0)
        await settle(hass)
        assert controller.is_active
        coordinator.poll(dhwTemperature=47.0)
        await settle(hass)
        assert not controller.is_active
        api.async_set_dhw_mode_schedule.assert_awaited_once_with(ZONE_ID)

    run(test)


def test_switch_off_restores_previous_mode():
    async def test(hass):
        api, coordinator = make_api(), FakeCoordinator()
        controller, _ = await setup(hass, api, coordinator)
        await controller.async_start()
        coordinator.poll(dhwZoneMode="ContinuousComfort")
        await controller.async_stop(restore=True)
        assert not controller.is_active
        api.async_set_dhw_mode_schedule.assert_awaited_once_with(ZONE_ID)

    run(test)


def test_mode_change_in_home_assistant_cancels_without_restore():
    async def test(hass):
        api, coordinator = make_api(), FakeCoordinator()
        controller, _ = await setup(hass, api, coordinator)
        entity = RemehaHomeWaterHeaterEntity(api, coordinator, ZONE_ID, controller)
        entity.async_write_ha_state = lambda: None
        await controller.async_start()
        coordinator.poll(dhwZoneMode="ContinuousComfort")
        assert entity.current_operation == "boost"
        await entity.async_set_operation_mode("eco")
        await settle(hass)
        assert not controller.is_active
        api.async_set_dhw_mode_anti_frost.assert_awaited_once_with(ZONE_ID)
        # The previous mode (schedule) must not be restored afterwards
        api.async_set_dhw_mode_schedule.assert_not_awaited()
        assert entity.current_operation == "eco"

    run(test)


def test_mode_change_outside_home_assistant_cancels_without_restore():
    async def test(hass):
        api, coordinator = make_api(), FakeCoordinator()
        controller, _ = await setup(hass, api, coordinator)
        await controller.async_start()
        coordinator.poll(dhwZoneMode="ContinuousComfort")
        coordinator.poll(dhwZoneMode="Off")  # e.g. changed in the app
        await settle(hass)
        assert controller.is_active  # one poll could be stale
        coordinator.poll(dhwZoneMode="Off")
        await settle(hass)
        assert not controller.is_active
        api.async_set_dhw_mode_schedule.assert_not_awaited()
        api.async_set_dhw_mode_anti_frost.assert_not_awaited()

    run(test)


def test_boost_survives_restart():
    async def test(hass):
        api, coordinator = make_api(), FakeCoordinator()
        controller, unload = await setup(hass, api, coordinator)
        await controller.async_start()
        end = controller.end_time
        unload()  # Home Assistant stops

        # Start again with the stored state
        api2, coordinator2 = make_api(), FakeCoordinator()
        coordinator2.poll(dhwZoneMode="ContinuousComfort")
        controller2, _ = await setup(hass, api2, coordinator2)
        assert controller2.is_active
        assert controller2.end_time == end
        assert controller2._unsub_timer is not None
        api2.async_set_dhw_mode_continuous_comfort.assert_not_awaited()

    run(test)


def test_boost_that_ended_during_restart_restores_mode():
    async def test(hass):
        store = Store(hass, STORAGE_VERSION, "remeha_home.entry.boost")
        past = dt_util.utcnow() - timedelta(minutes=5)
        await store.async_save(
            {
                ZONE_ID: {
                    "previous_mode": "Scheduling",
                    "start_time": (past - timedelta(hours=1)).isoformat(),
                    "end_time": past.isoformat(),
                    "confirmed": True,
                }
            }
        )
        api, coordinator = make_api(), FakeCoordinator()
        coordinator.poll(dhwZoneMode="ContinuousComfort")
        controller, _ = await setup(hass, api, coordinator)
        assert not controller.is_active
        api.async_set_dhw_mode_schedule.assert_awaited_once_with(ZONE_ID)

    run(test)


def test_starting_twice_extends_and_keeps_original_previous_mode():
    async def test(hass):
        api, coordinator = make_api(), FakeCoordinator()
        controller, _ = await setup(hass, api, coordinator)
        await controller.async_start()
        coordinator.poll(dhwZoneMode="ContinuousComfort")
        await controller.async_start()
        api.async_set_dhw_mode_continuous_comfort.assert_awaited_once()
        await controller.async_stop(restore=True)
        api.async_set_dhw_mode_schedule.assert_awaited_once_with(ZONE_ID)

    run(test)


def test_native_boost_from_app_is_shown_and_can_be_stopped():
    async def test(hass):
        api, coordinator = make_api(), FakeCoordinator()
        controller, _ = await setup(hass, api, coordinator)
        assert controller.method == "emulated"
        coordinator.poll(dhwZoneMode="Boost")  # started in the app
        assert controller.is_active
        await controller.async_stop(restore=True)
        api.async_set_dhw_mode_schedule.assert_awaited_once_with(ZONE_ID)

    run(test)


def test_single_stale_poll_after_confirmation_does_not_cancel():
    async def test(hass):
        api, coordinator = make_api(), FakeCoordinator()
        controller, _ = await setup(hass, api, coordinator)
        await controller.async_start()
        coordinator.poll(dhwZoneMode="ContinuousComfort")
        coordinator.poll(dhwZoneMode="Scheduling")  # stale
        await settle(hass)
        assert controller.is_active
        # Listener updates without a new poll must not count as a second poll
        coordinator.async_update_listeners()
        await settle(hass)
        assert controller.is_active
        coordinator.poll(dhwZoneMode="ContinuousComfort")
        coordinator.poll(dhwZoneMode="Scheduling")  # stale again, counter reset
        await settle(hass)
        assert controller.is_active
        api.async_set_dhw_mode_schedule.assert_not_awaited()

    run(test)


def test_water_heater_shows_comfort_setpoint_during_emulated_boost():
    async def test(hass):
        api, coordinator = make_api(), FakeCoordinator()
        controller, _ = await setup(hass, api, coordinator)
        entity = RemehaHomeWaterHeaterEntity(api, coordinator, ZONE_ID, controller)
        assert entity.native_target_temperature == 33.0  # schedule, reduced period
        await controller.async_start()
        # Right after the start the API still reports schedule and target 33
        assert entity.current_operation == "boost"
        assert entity.native_target_temperature == 47.0
        assert (entity.min_temp, entity.max_temp) == (40.0, 65.0)
        coordinator.poll(dhwZoneMode="ContinuousComfort")
        assert entity.native_target_temperature == 47.0

    run(test)


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    for name, func in tests:
        try:
            func()
            print(f"PASS {name}")
        except Exception as err:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {err!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
