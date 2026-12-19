"""Tests for the time zones of the times in the Remeha API.

Run with `python3 tests/test_time_zones.py` (or pytest). The samples are real
values from a De Dietrich heat pump in the Europe/Prague time zone: schedule
times are local wall-clock time with a false "Z", the boost end time is UTC.
"""

from datetime import datetime, timezone
import os
import sys
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "custom_components")
)

import homeassistant.util.dt as dt_util  # noqa: E402

from remeha_home.const import (  # noqa: E402
    CLIMATE_ZONE_SENSOR_TYPES,
    HOT_WATER_ZONE_EXTRA_SENSOR_TYPES,
)
from remeha_home.sensor import RemehaHomeSensor  # noqa: E402
from remeha_home.util import parse_api_time  # noqa: E402
from remeha_home.water_heater import RemehaHomeWaterHeaterEntity  # noqa: E402

PRAGUE = ZoneInfo("Europe/Prague")
ZONE_ID = "zone"


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


def sensor(descriptions, key, data):
    coordinator = MagicMock()
    coordinator.get_by_id.return_value = data
    description = next(d for d in descriptions if d.key == key)
    return RemehaHomeSensor(coordinator, ZONE_ID, description)


def setup_module(_module=None):
    dt_util.set_default_time_zone(PRAGUE)


def test_schedule_time_is_local_time():
    # DHW switched to comfort at 06:00 CET (05:00 UTC)
    value = parse_api_time("2026-12-19T06:00:00Z", "nextSwitchTime")
    assert value == utc(2026, 12, 19, 5, 0)
    assert value.tzinfo is PRAGUE


def test_schedule_time_in_summer_time():
    value = parse_api_time("2026-07-01T06:00:00Z", "nextSwitchTime")
    assert value == utc(2026, 7, 1, 4, 0)


def test_boost_end_time_is_utc():
    # Boost seen from 00:08:40 CET, ended 30 minutes after it started
    value = parse_api_time("2026-12-10T23:38:11Z", "boostModeEndTime")
    assert value == utc(2026, 12, 10, 23, 38, 11)


def test_placeholder_and_missing_times():
    for value in (None, "", "0001-01-01T00:00:00Z"):
        assert parse_api_time(value, "nextSwitchTime") is None
        assert parse_api_time(value, "boostModeEndTime") is None


def test_time_without_zone_is_local_time():
    value = parse_api_time("2026-12-19T06:00:00", "boostModeEndTime")
    assert value == utc(2026, 12, 19, 5, 0)


def test_sensors():
    climate = sensor(
        CLIMATE_ZONE_SENSOR_TYPES,
        "nextSwitchTime",
        {"nextSwitchTime": "2026-12-19T08:00:00Z"},
    )
    assert climate.native_value == utc(2026, 12, 19, 7, 0)
    dhw = sensor(
        HOT_WATER_ZONE_EXTRA_SENSOR_TYPES,
        "nextSwitchTime",
        {"nextSwitchTime": "2026-12-19T06:00:00Z"},
    )
    assert dhw.native_value == utc(2026, 12, 19, 5, 0)
    boost = sensor(
        HOT_WATER_ZONE_EXTRA_SENSOR_TYPES,
        "boostModeEndTime",
        {"boostModeEndTime": "2026-12-10T23:38:11Z"},
    )
    assert boost.native_value == utc(2026, 12, 10, 23, 38, 11)


def test_water_heater_next_switch_time_attribute():
    coordinator = MagicMock()
    coordinator.get_by_id.return_value = {
        "dhwZoneMode": "Scheduling",
        "nextSwitchTime": "2026-12-19T06:00:00Z",
    }
    entity = RemehaHomeWaterHeaterEntity(MagicMock(), coordinator, ZONE_ID)
    attribute = entity.extra_state_attributes["next_switch_time"]
    assert attribute == "2026-12-19T06:00:00+01:00"


if __name__ == "__main__":
    setup_module()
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
