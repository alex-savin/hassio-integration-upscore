"""The UPS Core integration: every UPS of a UPS Core cluster, pushed as it changes."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import UpscoreCoordinator
from .entity import (
    hub_device_info,
    hub_identifier,
    node_device_info,
    node_identifier,
    node_names,
)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type UpscoreConfigEntry = ConfigEntry[UpscoreCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration (config entries only)."""
    return True


async def async_setup_entry(hass: HomeAssistant, entry: UpscoreConfigEntry) -> bool:
    """Set up one cluster from a config entry."""
    coordinator = UpscoreCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    # The hub first, then its nodes: every UPS's device points to its node.
    registry = dr.async_get(hass)
    hub = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        **hub_device_info(entry, coordinator.data, coordinator.client.url),
    )
    coordinator.device_ids[hub_identifier(entry)] = hub.id

    @callback
    def add_nodes() -> None:
        for name in sorted(node_names(coordinator.data)):
            key = node_identifier(entry, name)
            if key in coordinator.device_ids:
                continue
            node = registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                **node_device_info(entry, coordinator.data, name, hub.id),
            )
            coordinator.device_ids[key] = node.id

    add_nodes()
    entry.async_on_unload(coordinator.async_add_listener(add_nodes))
    if not coordinator.show_hosts:
        # Hosts not wanted (the option, off by default): their devices go.
        prefix = f"{hub_identifier(entry)}|host|"
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            if any(
                i[0] == DOMAIN and i[1].startswith(prefix) for i in device.identifiers
            ):
                registry.async_update_device(
                    device.id, remove_config_entry_id=entry.entry_id
                )
    entry.async_on_unload(entry.add_update_listener(_async_options_changed))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_start_stream()
    return True


async def _async_options_changed(
    hass: HomeAssistant, entry: UpscoreConfigEntry
) -> None:
    """The options changed: set the entry up again with them."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: UpscoreConfigEntry) -> bool:
    """Unload a config entry (its stream ends with it)."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry[UpscoreCoordinator], device: DeviceEntry
) -> bool:
    """Let people remove a UPS's, node's or host's device once it is gone."""
    coordinator: UpscoreCoordinator = entry.runtime_data
    data = coordinator.data
    current = {(DOMAIN, hub_identifier(entry))}
    current.update((DOMAIN, f"{hub_identifier(entry)}|ups|{u}") for u in data.ups)
    current.update((DOMAIN, f"{hub_identifier(entry)}|host|{h}") for h in data.hosts)
    current.update(
        (DOMAIN, f"{hub_identifier(entry)}|node|{n}") for n in node_names(data)
    )
    return not device.identifiers.intersection(current)
