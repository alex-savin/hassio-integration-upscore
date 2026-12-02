"""Diagnostics: the data, with the token, addresses and serials left out."""

from __future__ import annotations

from pytest_homeassistant.common import MockConfigEntry

from custom_components.upscore.diagnostics import async_get_config_entry_diagnostics
from homeassistant.core import HomeAssistant

from .common import HOST, NODE_A, TOKEN


async def test_diagnostics(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    diag = await async_get_config_entry_diagnostics(hass, init_integration)
    text = str(diag)
    assert TOKEN not in text
    assert HOST not in text
    assert "192.0.2.11" not in text
    assert NODE_A not in text
    assert "'serial': 'rack'" not in text
    assert diag["device"]["version"] == "0.12.2"
    assert len(diag["ups"]) == 2
    assert len(diag["hosts"]) == 1
    assert diag["cluster"]["cluster"] == "home-power"
    assert diag["stream_up"] is False
