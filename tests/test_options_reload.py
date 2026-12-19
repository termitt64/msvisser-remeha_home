"""Tests for reloading the integration when its options change.

Run with `python3 tests/test_options_reload.py` (or pytest). The update listener
also runs when only the OAuth token in entry.data is refreshed (about hourly), and
it must not reload the entry then.
"""

import asyncio
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "custom_components")
)

from remeha_home import _async_options_updated  # noqa: E402
from remeha_home.const import DOMAIN  # noqa: E402

ENTRY_ID = "entry"


def make(options_at_setup, options_now):
    hass = MagicMock()
    hass.config_entries.async_reload = AsyncMock()
    hass.data = {DOMAIN: {ENTRY_ID: {"options": dict(options_at_setup)}}}
    entry = SimpleNamespace(entry_id=ENTRY_ID, options=dict(options_now))
    return hass, entry


def test_token_refresh_does_not_reload():
    options = {"boost_method": "emulated", "boost_duration": 30}
    hass, entry = make(options, options)
    asyncio.run(_async_options_updated(hass, entry))
    hass.config_entries.async_reload.assert_not_awaited()


def test_options_change_reloads():
    hass, entry = make({"boost_method": "native"}, {"boost_method": "emulated"})
    asyncio.run(_async_options_updated(hass, entry))
    hass.config_entries.async_reload.assert_awaited_once_with(ENTRY_ID)


def test_reloads_when_entry_not_loaded():
    hass, entry = make({}, {"boost_method": "emulated"})
    hass.data = {DOMAIN: {}}
    asyncio.run(_async_options_updated(hass, entry))
    hass.config_entries.async_reload.assert_awaited_once_with(ENTRY_ID)


if __name__ == "__main__":
    test_token_refresh_does_not_reload()
    test_options_change_reloads()
    test_reloads_when_entry_not_loaded()
    print("All tests passed")
