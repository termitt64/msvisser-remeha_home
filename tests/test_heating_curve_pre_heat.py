"""Tests for the heating curve and pre-heat entities.

Run with `python3 tests/test_heating_curve_pre_heat.py` (or pytest). They use the
real coordinator on a bare Home Assistant core instance with a mocked API; no
requests are sent.
"""

import asyncio
import contextlib
import copy
from datetime import datetime, timedelta
import os
import sys
import tempfile
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "custom_components")
)

from homeassistant.core import HomeAssistant  # noqa: E402

from remeha_home.binary_sensor import RemehaHomeBinarySensor  # noqa: E402
from remeha_home.const import (  # noqa: E402
    CLIMATE_ZONE_EXTRA_SENSOR_TYPES,
    CLIMATE_ZONE_PRE_HEAT_BINARY_SENSOR_TYPES,
)
from remeha_home.coordinator import RemehaHomeUpdateCoordinator  # noqa: E402
from remeha_home.number import (  # noqa: E402
    HEATING_CURVE_TYPES,
    RemehaHomeHeatingCurveNumber,
)
from remeha_home.sensor import RemehaHomeSensor  # noqa: E402
from remeha_home.switch import RemehaHomePreHeatSwitch  # noqa: E402

APPLIANCE_ID = "appliance"
ZONE_ID = "zone-1"
OTHER_ZONE_ID = "zone-2"

# Values as returned by a De Dietrich Alezio S (EHC-04)
CURVE = {
    "slope": 0.3,
    "minimumSlope": 0.0,
    "maximumSlope": 4.0,
    "incrementSlope": 0.1,
    "baseSetpoint": 21.0,
    "minimumBaseSetpoint": 15.0,
    "maximumBaseSetpoint": 45.0,
    "incrementBaseSetpoint": 0.5,
    "maxFlowTemperature": 45.0,
}


def climate_zone(zone_id, pre_heat_enabled):
    return {
        "climateZoneId": zone_id,
        "name": zone_id,
        "preHeat": {"enabled": pre_heat_enabled, "active": False},
    }


DASHBOARD = {
    "appliances": [
        {
            "applianceId": APPLIANCE_ID,
            "houseName": "Home",
            "capabilityPreHeat": True,
            "climateZones": [
                climate_zone(ZONE_ID, True),
                climate_zone(OTHER_ZONE_ID, False),
            ],
            "hotWaterZones": [],
        }
    ]
}


def make_api(dashboard=None):
    api = MagicMock()
    state = {"dashboard": dashboard or DASHBOARD}
    api.async_get_dashboard = AsyncMock(
        side_effect=lambda: copy.deepcopy(state["dashboard"])
    )
    api.async_get_appliance_technical_information = AsyncMock(
        return_value={"applianceName": "EHC-04", "internetConnectedGateways": []}
    )
    api.async_get_consumption_data_for_today = AsyncMock(return_value={"data": []})
    api.async_get_heating_curve = AsyncMock(return_value=dict(CURVE))
    api.async_set_heating_curve = AsyncMock()
    api.async_set_pre_heat = AsyncMock()
    return api, state


async def make_coordinator(hass, api):
    coordinator = RemehaHomeUpdateCoordinator(hass, None, api)
    coordinator.async_request_refresh = AsyncMock()
    coordinator.data = await coordinator._async_update_data()
    return coordinator


def run(test):
    async def wrapper():
        hass = HomeAssistant(tempfile.mkdtemp())
        try:
            await test(hass)
        finally:
            await hass.async_stop(force=True)

    asyncio.run(wrapper())


def curve_number(api, coordinator, key):
    description = next(d for d in HEATING_CURVE_TYPES if d.key == key)
    entity = RemehaHomeHeatingCurveNumber(api, coordinator, ZONE_ID, description)
    entity.async_write_ha_state = lambda: None
    return entity


def pre_heat_switch(api, coordinator, zone_id=ZONE_ID):
    entity = RemehaHomePreHeatSwitch(api, coordinator, APPLIANCE_ID, zone_id)
    entity.async_write_ha_state = lambda: None
    return entity


# --- heating curve -------------------------------------------------------------


def test_heating_curve_values_and_limits_come_from_the_api():
    async def test(hass):
        api, _ = make_api()
        coordinator = await make_coordinator(hass, api)
        slope = curve_number(api, coordinator, "heating_curve_slope")
        base = curve_number(api, coordinator, "heating_curve_base_setpoint")
        assert slope.native_value == 0.3
        assert (slope.native_min_value, slope.native_max_value) == (0.0, 4.0)
        assert slope.native_step == 0.1
        assert base.native_value == 21.0
        assert (base.native_min_value, base.native_max_value) == (15.0, 45.0)
        assert base.native_step == 0.5
        assert base.unique_id == f"remeha_home_{ZONE_ID}_heating_curve_base_setpoint"
        sensor = RemehaHomeSensor(
            coordinator, ZONE_ID, CLIMATE_ZONE_EXTRA_SENSOR_TYPES[0]
        )
        assert sensor.native_value == 45.0

    run(test)


def test_heating_curve_is_fetched_every_15_minutes_only():
    async def test(hass):
        api, _ = make_api()
        coordinator = await make_coordinator(hass, api)
        await coordinator._async_update_data()
        # One request per climate zone for the first poll, none for the second
        assert api.async_get_heating_curve.await_count == 2
        for zone_id in (ZONE_ID, OTHER_ZONE_ID):
            coordinator.heating_curve_last_update[zone_id] -= timedelta(minutes=15)
        await coordinator._async_update_data()
        assert api.async_get_heating_curve.await_count == 4

    run(test)


def test_setting_one_value_sends_the_other_unchanged():
    async def test(hass):
        api, _ = make_api()
        coordinator = await make_coordinator(hass, api)
        base = curve_number(api, coordinator, "heating_curve_base_setpoint")
        await base.async_set_native_value(21.5)
        api.async_set_heating_curve.assert_awaited_once_with(ZONE_ID, 0.3, 21.5)
        assert base.native_value == 21.5
        slope = curve_number(api, coordinator, "heating_curve_slope")
        await slope.async_set_native_value(0.4)
        api.async_set_heating_curve.assert_awaited_with(ZONE_ID, 0.4, 21.5)
        # The curve is fetched again on the next poll
        assert ZONE_ID not in coordinator.heating_curve_last_update

    run(test)


def test_failed_heating_curve_request_keeps_the_last_curve():
    async def test(hass):
        api, _ = make_api()
        coordinator = await make_coordinator(hass, api)
        api.async_get_heating_curve.side_effect = TimeoutError
        coordinator.heating_curve_last_update.clear()
        await coordinator._async_update_data()
        assert coordinator.get_by_id(ZONE_ID)["heatingCurve"]["slope"] == 0.3

    run(test)


def test_zone_without_heating_curve_gets_no_curve_data():
    async def test(hass):
        api, _ = make_api()
        api.async_get_heating_curve.side_effect = TimeoutError
        coordinator = await make_coordinator(hass, api)
        assert "heatingCurve" not in coordinator.get_by_id(ZONE_ID)

    run(test)


# --- pre-heat ------------------------------------------------------------------


def test_pre_heat_switch_and_active_sensor_follow_the_dashboard():
    async def test(hass):
        api, _ = make_api()
        coordinator = await make_coordinator(hass, api)
        assert pre_heat_switch(api, coordinator).is_on is True
        assert pre_heat_switch(api, coordinator, OTHER_ZONE_ID).is_on is False
        description, transform = CLIMATE_ZONE_PRE_HEAT_BINARY_SENSOR_TYPES[0]
        sensor = RemehaHomeBinarySensor(coordinator, ZONE_ID, description, transform)
        assert sensor.is_on is False

    run(test)


def test_turning_pre_heat_off_sends_all_zones():
    async def test(hass):
        api, _ = make_api()
        coordinator = await make_coordinator(hass, api)
        switch = pre_heat_switch(api, coordinator)
        await switch.async_turn_off()
        api.async_set_pre_heat.assert_awaited_once_with(
            APPLIANCE_ID, {ZONE_ID: False, OTHER_ZONE_ID: False}
        )
        assert switch.is_on is False
        # The other zone is sent with its own current setting
        await pre_heat_switch(api, coordinator, OTHER_ZONE_ID).async_turn_on()
        api.async_set_pre_heat.assert_awaited_with(
            APPLIANCE_ID, {ZONE_ID: False, OTHER_ZONE_ID: True}
        )

    run(test)


def test_stale_dashboard_does_not_flip_the_switch_back():
    async def test(hass):
        api, _ = make_api()  # the dashboard keeps reporting pre-heat on
        coordinator = await make_coordinator(hass, api)
        switch = pre_heat_switch(api, coordinator)
        await switch.async_turn_off()
        await coordinator._async_update_data()
        assert switch.is_on is False

    run(test)


def test_dashboard_wins_once_it_agrees_or_the_override_expires():
    async def test(hass):
        api, state = make_api()
        coordinator = await make_coordinator(hass, api)
        switch = pre_heat_switch(api, coordinator)
        await switch.async_turn_off()

        # The dashboard catches up: the override is dropped
        state["dashboard"] = copy.deepcopy(DASHBOARD)
        state["dashboard"]["appliances"][0]["climateZones"][0]["preHeat"][
            "enabled"
        ] = False
        await coordinator._async_update_data()
        assert ZONE_ID not in coordinator.pre_heat_overrides
        assert switch.is_on is False

        # A later change elsewhere (e.g. the app) is shown again
        state["dashboard"] = DASHBOARD
        await coordinator._async_update_data()
        assert switch.is_on is True

        # An override that never gets confirmed expires
        await switch.async_turn_off()
        coordinator.pre_heat_overrides[ZONE_ID] = (
            False,
            datetime.now() - timedelta(seconds=1),
        )
        await coordinator._async_update_data()
        assert switch.is_on is True

    run(test)


def test_failed_pre_heat_request_changes_nothing():
    async def test(hass):
        api, _ = make_api()
        coordinator = await make_coordinator(hass, api)
        api.async_set_pre_heat.side_effect = RuntimeError("refused")
        switch = pre_heat_switch(api, coordinator)
        with contextlib.suppress(RuntimeError):
            await switch.async_turn_off()
        assert switch.is_on is True
        assert ZONE_ID not in coordinator.pre_heat_overrides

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
