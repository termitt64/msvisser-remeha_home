"""Helpers for the Remeha Home integration."""

from __future__ import annotations

from datetime import datetime

import homeassistant.util.dt as dt_util

# Fields with the appliance's local wall-clock time, sent with a false "Z".
# Seen on a De Dietrich heat pump: a schedule switch at 06:00 local time comes
# as "...T06:00:00Z", while boostModeEndTime ("...T23:38:11Z" for a boost that
# ended at 00:38:11 CET) is real UTC. So the API mixes both conventions.
LOCAL_TIME_KEYS = frozenset({"nextSwitchTime"})


def parse_api_time(value: str | None, key: str) -> datetime | None:
    """Parse a time of the given dashboard field, see LOCAL_TIME_KEYS.

    The API uses 0001-01-01 as a placeholder for "no time set". Times without a
    time zone are taken as local time.
    """
    if not value:
        return None
    timestamp = dt_util.parse_datetime(value)
    if timestamp is None or timestamp.year <= 1:
        return None
    if key in LOCAL_TIME_KEYS or timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
    return timestamp
