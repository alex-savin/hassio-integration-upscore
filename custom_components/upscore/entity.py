"""Devices and base entities.

The devices: the hub (the cluster, or the one node without a cluster) with
the cluster's own sensors, a device per UPS under it, named with the node
it is plugged into, and a device per host of the rules document. Nodes
have no device of their own (0.2.0): a UPS's node is in its name and its
Node sensor.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import DOMAIN, MANUFACTURER, MODEL_CLUSTER, MODEL_HOST, MODEL_NODE, VENDORS
from .coordinator import UpscoreCoordinator, UpscoreData
from .pyupscore import Host, Ups

if TYPE_CHECKING:
    from . import UpscoreConfigEntry


def hub_identifier(entry: ConfigEntry[Any]) -> str:
    """The hub's identifier: the entry's unique ID (the cluster, or the node)."""
    return entry.unique_id or entry.entry_id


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
    clustered = data.clustered
    return {
        "identifiers": {(DOMAIN, hub_identifier(entry))},
        "entry_type": DeviceEntryType.SERVICE,
        "manufacturer": MANUFACTURER,
        "model": MODEL_CLUSTER if clustered else MODEL_NODE,
        "name": entry.title,
        "sw_version": None if clustered else data.device.version,
        "configuration_url": url,
    }


def ups_vendor(ups: Ups) -> str | None:
    """The UPS's brand: the node's word for it, else by its USB vendor ID."""
    return ups.vendor or VENDORS.get(ups.vendor_id.lower()) or ups.manufacturer or None


def ups_device_name(ups: Ups, node: str) -> str:
    """A UPS's device name: its model, and the node it is attached to."""
    return f"{ups.model or ups.id} ({node})"


def ups_id_part(data: UpscoreData, ups: Ups) -> str:
    """The middle of a UPS entity's ID: its node, then its model.

    A node can have several UPSes: a second of the same model on it is
    numbered after the model (`srv-a cp1500pfclcd 2`), the UPSes of that
    model on the node taken in the order of their IDs.
    """
    node = data.node_of(ups)
    model = ups.model or ups.id
    twins = sorted(
        u.id
        for u in data.ups.values()
        if data.node_of(u) == node and (u.model or u.id) == model
    )
    n = twins.index(ups.id) + 1 if ups.id in twins else 1
    return f"{node} {model} {n}" if n > 1 else f"{node} {model}"


def ups_device_info(
    entry: ConfigEntry[Any], ups: Ups, node: str, hub_id: str | None
) -> DeviceInfo:
    """A UPS's device, under the hub, named with the node it is attached to."""
    return DeviceInfo(
        identifiers={(DOMAIN, ups_identifier(entry, ups.id))},
        manufacturer=ups_vendor(ups),
        model=ups.model or None,
        model_id=f"{ups.vendor_id}:{ups.product_id}"
        if ups.vendor_id and ups.product_id
        else None,
        serial_number=ups.serial or None,
        name=ups_device_name(ups, node),
        via_device_id=hub_id,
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


class UpscoreEntity(CoordinatorEntity[UpscoreCoordinator]):
    """An entity of the integration: its ID starts with `upscore_` (0.3.0)."""

    _attr_has_entity_name = True
    # The middle of its ID: a UPS's node and model, the cluster's name, a
    # host's name, as they were when the entity was made.
    id_device: str = ""


def with_upscore_ids[E: UpscoreEntity](
    domain: str, coordinator: UpscoreCoordinator, entities: Iterable[E]
) -> list[E]:
    """Each entity's ID suggested as `<domain>.upscore_<id_device>_<name>`.

    The name is the entity's in English (as Home Assistant makes IDs), from
    the integration's translations. Home Assistant takes the suggestion for
    an entity it has not registered yet, and for "Recreate entity IDs"; an
    entity it has keeps its ID.
    """
    made = list(entities)
    for entity in made:
        key = entity.translation_key or ""
        name = coordinator.entity_names.get(
            f"component.{DOMAIN}.entity.{domain}.{key}.name", key
        )
        entity.entity_id = f"{domain}.{slugify(f'{DOMAIN} {entity.id_device} {name}')}"
    return made


class UpscoreUpsEntity(UpscoreEntity):
    """An entity of one UPS."""

    def __init__(self, coordinator: UpscoreCoordinator, ups_id: str, key: str) -> None:
        """Attach the entity to the UPS's device."""
        super().__init__(coordinator)
        entry: UpscoreConfigEntry = coordinator.config_entry
        self.ups_id = ups_id
        self._attr_unique_id = f"{ups_identifier(entry, ups_id)}|{key}"
        data = coordinator.data
        ups = data.ups[ups_id]
        node = data.node_of(ups)
        self.id_device = ups_id_part(data, ups)
        self._attr_device_info = ups_device_info(
            entry, ups, node, coordinator.device_ids.get(hub_identifier(entry))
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


class UpscoreClusterEntity(UpscoreEntity):
    """An entity of the hub: the cluster's own figures."""

    def __init__(self, coordinator: UpscoreCoordinator, key: str) -> None:
        """Attach the entity to the hub's device."""
        super().__init__(coordinator)
        entry: UpscoreConfigEntry = coordinator.config_entry
        self.id_device = entry.title
        self._attr_unique_id = f"{hub_identifier(entry)}|{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, hub_identifier(entry))}
        )


class UpscoreHostEntity(UpscoreEntity):
    """An entity of one host of the rules document."""

    def __init__(self, coordinator: UpscoreCoordinator, host_id: str, key: str) -> None:
        """Attach the entity to the host's device."""
        super().__init__(coordinator)
        entry: UpscoreConfigEntry = coordinator.config_entry
        self.host_id = host_id
        self._attr_unique_id = f"{host_identifier(entry, host_id)}|{key}"
        host = coordinator.data.hosts[host_id]
        self.id_device = host.name
        self._attr_device_info = host_device_info(
            entry, host, coordinator.device_ids.get(hub_identifier(entry))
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
