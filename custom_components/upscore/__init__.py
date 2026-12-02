"""The UPS Core integration: every UPS of a UPS Core cluster, pushed as it changes."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, LOGGER
from .coordinator import UpscoreCoordinator, UpscoreData
from .entity import (
    hub_device_info,
    hub_identifier,
    node_device_info,
    node_id_identifier,
    node_identifier,
    node_ids,
    node_names,
    ups_device_name,
    ups_identifier,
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

    last: list[object] = [None]

    @callback
    def sync_devices() -> None:
        """Each node's device, and each UPS's under it, as the names are now.

        A node renamed keeps its device (found by its ID), and its UPSes'
        devices take the new name; done again only when a name moved.
        """
        data = coordinator.data
        ids = node_ids(data)
        names = sorted(node_names(data))
        attached = sorted((u.id, data.node_of(u), u.model) for u in data.ups.values())
        now = (names, sorted(ids.items()), attached)
        if now == last[0]:
            return
        last[0] = now
        for name in names:
            node = _sync_node(
                registry, entry, data, name, node_id=ids.get(name), hub_id=hub.id
            )
            coordinator.device_ids[node_identifier(entry, name)] = node.id
        for ups in data.ups.values():
            device = registry.async_get_device(
                identifiers={(DOMAIN, ups_identifier(entry, ups.id))}
            )
            if device is None:
                continue  # its entities make it
            node_name = data.node_of(ups)
            name = ups_device_name(ups, node_name)
            via = coordinator.device_ids.get(node_identifier(entry, node_name))
            if device.name != name or (via is not None and device.via_device_id != via):
                registry.async_update_device(
                    device.id, name=name, via_device_id=via or device.via_device_id
                )

    sync_devices()
    entry.async_on_unload(coordinator.async_add_listener(sync_devices))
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


def _sync_node(
    registry: dr.DeviceRegistry,
    entry: UpscoreConfigEntry,
    data: UpscoreData,
    name: str,
    *,
    node_id: str | None,
    hub_id: str,
) -> DeviceEntry:
    """A node's device by its name; renamed when its ID's device has another."""
    info = node_device_info(entry, data, name, hub_id, node_id)
    by_name = (DOMAIN, node_identifier(entry, name))
    if node_id:
        by_id = (DOMAIN, node_id_identifier(entry, node_id))
        device = registry.async_get_device(identifiers={by_id})
        if device is not None and by_name not in device.identifiers:
            if registry.async_get_device(identifiers={by_name}) is None:
                LOGGER.debug("Node %s is %s now", device.name, name)
                return (
                    registry.async_update_device(
                        device.id, name=name, new_identifiers={by_name, by_id}
                    )
                    or device
                )
            # a device by the new name already (made before the ID was kept):
            # it takes the ID, the old one is left to remove
            registry.async_update_device(
                device.id, new_identifiers=device.identifiers - {by_id}
            )
    return registry.async_get_or_create(config_entry_id=entry.entry_id, **info)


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
