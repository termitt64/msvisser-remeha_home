"""Tests for keeping the last data when a dashboard request fails.

Run with `python3 tests/test_failed_updates.py` (or pytest). A single timeout
used to make every entity unavailable until the next poll.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from aiohttp.client_exceptions import ClientResponseError  # noqa: E402
from homeassistant.exceptions import ConfigEntryAuthFailed  # noqa: E402
from homeassistant.helpers.update_coordinator import UpdateFailed  # noqa: E402

from test_heating_curve_pre_heat import (  # noqa: E402
    ZONE_ID,
    make_api,
    make_coordinator,
    run,
)

from remeha_home.coordinator import MAX_TOLERATED_FAILED_UPDATES  # noqa: E402


def response_error(status):
    return ClientResponseError(request_info=None, history=(), status=status)


def test_single_timeout_keeps_the_last_data():
    async def test(hass):
        api, _ = make_api()
        coordinator = await make_coordinator(hass, api)
        last = coordinator.data
        api.async_get_dashboard.side_effect = TimeoutError
        assert await coordinator._async_update_data() is last
        assert coordinator.get_by_id(ZONE_ID)["climateZoneId"] == ZONE_ID

    run(test)


def test_update_fails_after_too_many_failures_in_a_row():
    async def test(hass):
        api, _ = make_api()
        coordinator = await make_coordinator(hass, api)
        api.async_get_dashboard.side_effect = response_error(503)
        for _ in range(MAX_TOLERATED_FAILED_UPDATES):
            await coordinator._async_update_data()
        try:
            await coordinator._async_update_data()
        except UpdateFailed:
            pass
        else:
            raise AssertionError("expected UpdateFailed")

    run(test)


def test_success_resets_the_failure_count():
    async def test(hass):
        api, state = make_api()
        coordinator = await make_coordinator(hass, api)
        dashboard = api.async_get_dashboard.side_effect
        for _ in range(3):
            api.async_get_dashboard.side_effect = TimeoutError
            for _ in range(MAX_TOLERATED_FAILED_UPDATES):
                await coordinator._async_update_data()
            api.async_get_dashboard.side_effect = dashboard
            coordinator.data = await coordinator._async_update_data()
            assert coordinator.failed_dashboard_updates == 0

    run(test)


def test_first_update_fails_without_last_data():
    async def test(hass):
        api, _ = make_api()
        api.async_get_dashboard.side_effect = TimeoutError
        try:
            await make_coordinator(hass, api)
        except UpdateFailed:
            pass
        else:
            raise AssertionError("expected UpdateFailed")

    run(test)


def test_unauthorized_still_starts_reauth():
    async def test(hass):
        api, _ = make_api()
        coordinator = await make_coordinator(hass, api)
        api.async_get_dashboard.side_effect = response_error(401)
        try:
            await coordinator._async_update_data()
        except ConfigEntryAuthFailed:
            pass
        else:
            raise AssertionError("expected ConfigEntryAuthFailed")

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
