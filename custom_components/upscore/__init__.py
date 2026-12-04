"""The UPS Core integration: every UPS of a UPS Core cluster, pushed as it changes."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.typing import ConfigType

from .battery_issues import remove_battery_issues, sync_battery_issues
from .const import DOMAIN
from .coordinator import UpscoreCoordinator
from .entity import hub_device_info, hub_identifier, ups_device_name, ups_identifier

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
    coordinator.entity_names = await async_get_translations(
        hass, "en", "entity", {DOMAIN}
    )

    # The hub first: every UPS's device and every host's is under it.
    registry = dr.async_get(hass)
    hub = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        **hub_device_info(entry, coordinator.data, coordinator.client.url),
    )
    coordinator.device_ids[hub_identifier(entry)] = hub.id

    last: list[object] = [None]

    @callback
    def sync_ups_devices() -> None:
        """Each UPS's device named with its node now, under the hub.

        A node renamed, or a UPS moved to another node, renames the device;
        done again only when one of them moved.
        """
        data = coordinator.data
        now = sorted((u.id, data.node_of(u), u.model) for u in data.ups.values())
        if now == last[0]:
            return
        last[0] = now
        for ups in data.ups.values():
            device = registry.async_get_device_by_identifier(
                (DOMAIN, ups_identifier(entry, ups.id)), entry.entry_id
            )
            if device is None:
                continue  # its entities make it
            name = ups_device_name(ups, data.node_of(ups))
            if device.name != name or device.via_device_id != hub.id:
                registry.async_update_device(device.id, name=name, via_device_id=hub.id)

    sync_ups_devices()
    entry.async_on_unload(coordinator.async_add_listener(sync_ups_devices))
    # A battery worth watching or due for replacement: a repair (0.4.0).
    raised: dict[str, str] = {}

    @callback
    def battery_issues() -> None:
        sync_battery_issues(hass, entry, coordinator.data, raised)

    battery_issues()
    entry.async_on_unload(coordinator.async_add_listener(battery_issues))
    # Before 0.2.0 each node had a device, with no entities of its own: gone,
    # the UPSes' devices being under the hub now.
    node_prefixes = (
        f"{hub_identifier(entry)}|node|",
        f"{hub_identifier(entry)}|node-id|",
    )
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if any(
            i[0] == DOMAIN and i[1].startswith(node_prefixes)
            for i in device.identifiers
        ):
            registry.async_update_device(
                device.id, remove_config_entry_id=entry.entry_id
            )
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


async def async_remove_entry(hass: HomeAssistant, entry: UpscoreConfigEntry) -> None:
    """The entry is removed: its batteries' repairs go too."""
    remove_battery_issues(hass, entry)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry[UpscoreCoordinator], device: DeviceEntry
) -> bool:
    """Let people remove a UPS's or host's device once it is gone."""
    coordinator: UpscoreCoordinator = entry.runtime_data
    data = coordinator.data
    current = {(DOMAIN, hub_identifier(entry))}
    current.update((DOMAIN, ups_identifier(entry, u)) for u in data.ups)
    current.update((DOMAIN, f"{hub_identifier(entry)}|host|{h}") for h in data.hosts)
    return not device.identifiers.intersection(current)
