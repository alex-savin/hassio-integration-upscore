"""Devices and base entities.

The devices: the hub (the cluster, or the one node without a cluster), a
device per member node pointing to it, a device per UPS pointing to the
node it is attached to, and a device per host of the rules document.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL_CLUSTER, MODEL_HOST, MODEL_NODE, VENDORS
from .coordinator import UpscoreCoordinator, UpscoreData
from .pyupscore import Host, Ups

if TYPE_CHECKING:
    from . import UpscoreConfigEntry


def hub_identifier(entry: ConfigEntry[Any]) -> str:
    """The hub's identifier: the entry's unique ID (the cluster, or the node)."""
    return entry.unique_id or entry.entry_id


def node_identifier(entry: ConfigEntry[Any], name: str) -> str:
    """A member node's identifier, by its name: what its UPSes' devices point to."""
    return f"{hub_identifier(entry)}|node|{name}"


def node_id_identifier(entry: ConfigEntry[Any], node_id: str) -> str:
    """A member node's identifier by its ID, which a rename keeps."""
    return f"{hub_identifier(entry)}|node-id|{node_id}"


def ups_identifier(entry: ConfigEntry[Any], ups_id: str) -> str:
    """A UPS's identifier."""
    return f"{hub_identifier(entry)}|ups|{ups_id}"


def host_identifier(entry: ConfigEntry[Any], host_id: str) -> str:
    """A host's identifier."""
    return f"{hub_identifier(entry)}|host|{host_id}"


def hub_device_info(
    entry: ConfigEntry[Any], data: UpscoreData, url: str
) -> dict[str, Any]:
    """The hub device's registry arguments."""
    clustered = data.cluster is not None and data.cluster.running
    return {
        "identifiers": {(DOMAIN, hub_identifier(entry))},
        "manufacturer": MANUFACTURER,
        "model": MODEL_CLUSTER if clustered else MODEL_NODE,
        "name": entry.title,
        "sw_version": None if clustered else data.device.version,
        "configuration_url": url,
    }


def node_names(data: UpscoreData) -> set[str]:
    """Every node a device stands for: the members, and each UPS's node."""
    names = set(data.node_names())
    names.update(data.node_of(u) for u in data.ups.values())
    return names


def node_ids(data: UpscoreData) -> dict[str, str]:
    """The node ID of each node known by one: the members, or this node alone."""
    if data.cluster is None:
        return {}
    if not data.cluster.running:
        return {data.self_name: data.cluster.node_id} if data.cluster.node_id else {}
    return {m.name: m.node_id for m in data.cluster.members if m.name and m.node_id}


def node_device_info(
    entry: ConfigEntry[Any],
    data: UpscoreData,
    name: str,
    hub_id: str | None,
    node_id: str | None = None,
) -> DeviceInfo:
    """A member node's device, under the hub: by its name, and its ID when known."""
    version = data.device.version if name == data.self_name else None
    if data.cluster is not None:
        for member in data.cluster.members:
            if member.name == name and member.version:
                version = member.version
    identifiers = {(DOMAIN, node_identifier(entry, name))}
    if node_id:
        identifiers.add((DOMAIN, node_id_identifier(entry, node_id)))
    return DeviceInfo(
        identifiers=identifiers,
        manufacturer=MANUFACTURER,
        model=MODEL_NODE,
        name=name,
        sw_version=version,
        via_device_id=hub_id,
    )


def ups_vendor(ups: Ups) -> str | None:
    """The UPS's brand: the node's word for it, else by its USB vendor ID."""
    return ups.vendor or VENDORS.get(ups.vendor_id.lower()) or ups.manufacturer or None


def ups_device_name(ups: Ups, node: str) -> str:
    """A UPS's device name: its model, and the node it is attached to."""
    return f"{ups.model or ups.id} ({node})"


def ups_device_info(
    entry: ConfigEntry[Any], ups: Ups, node: str, node_id: str | None
) -> DeviceInfo:
    """A UPS's device, under the node it is attached to, named with it."""
    return DeviceInfo(
        identifiers={(DOMAIN, ups_identifier(entry, ups.id))},
        manufacturer=ups_vendor(ups),
        model=ups.model or None,
        model_id=f"{ups.vendor_id}:{ups.product_id}"
        if ups.vendor_id and ups.product_id
        else None,
        serial_number=ups.serial or None,
        name=ups_device_name(ups, node),
        via_device_id=node_id,
    )


def host_device_info(
    entry: ConfigEntry[Any], host: Host, hub_id: str | None
) -> DeviceInfo:
    """A host's device, under the hub."""
    return DeviceInfo(
        identifiers={(DOMAIN, host_identifier(entry, host.id))},
        manufacturer=MANUFACTURER,
        model=MODEL_HOST,
        name=host.name,
        via_device_id=hub_id,
    )


class UpscoreUpsEntity(CoordinatorEntity[UpscoreCoordinator]):
    """An entity of one UPS."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: UpscoreCoordinator, ups_id: str, key: str) -> None:
        """Attach the entity to the UPS's device."""
        super().__init__(coordinator)
        entry: UpscoreConfigEntry = coordinator.config_entry
        self.ups_id = ups_id
        self._attr_unique_id = f"{ups_identifier(entry, ups_id)}|{key}"
        data = coordinator.data
        ups = data.ups[ups_id]
        node = data.node_of(ups)
        self._attr_device_info = ups_device_info(
            entry, ups, node, coordinator.device_ids.get(node_identifier(entry, node))
        )

    @property
    def ups(self) -> Ups | None:
        """The UPS as it is now; None once it is gone."""
        return self.coordinator.data.ups.get(self.ups_id)

    @property
    def available(self) -> bool:
        """Attached, talking, and its node reachable."""
        ups = self.ups
        return (
            super().available
            and ups is not None
            and ups.conn != "absent"
            and ups.node_up
        )


class UpscoreHostEntity(CoordinatorEntity[UpscoreCoordinator]):
    """An entity of one host of the rules document."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: UpscoreCoordinator, host_id: str, key: str) -> None:
        """Attach the entity to the host's device."""
        super().__init__(coordinator)
        entry: UpscoreConfigEntry = coordinator.config_entry
        self.host_id = host_id
        self._attr_unique_id = f"{host_identifier(entry, host_id)}|{key}"
        self._attr_device_info = host_device_info(
            entry,
            coordinator.data.hosts[host_id],
            coordinator.device_ids.get(hub_identifier(entry)),
        )

    @property
    def host(self) -> Host | None:
        """The host as it is now; None once the rules no longer name it."""
        return self.coordinator.data.hosts.get(self.host_id)

    @property
    def available(self) -> bool:
        """Still in the rules document."""
        return super().available and self.host is not None


class NewItems:
    """Calls `add` once for each UPS (or host) that appears, now and later."""

    def __init__(self, coordinator: UpscoreCoordinator, hosts: bool = False) -> None:
        """Track the UPSes, or the hosts."""
        self._coordinator = coordinator
        self._hosts = hosts
        self.seen: set[str] = set()

    def new(self) -> list[str]:
        """The ids not seen before."""
        data = self._coordinator.data
        ids = list(data.hosts if self._hosts else data.ups)
        fresh = [i for i in ids if i not in self.seen]
        self.seen.update(fresh)
        return fresh
