"""Binary sensors: the cluster's shared settings, each UPS's flags, each host's power."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import UpscoreCoordinator
from .entity import (
    NewItems,
    UpscoreClusterEntity,
    UpscoreEntity,
    UpscoreHostEntity,
    UpscoreUpsEntity,
    with_upscore_ids,
)
from .pyupscore import Ups

if TYPE_CHECKING:
    from . import UpscoreConfigEntry

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class UpsFlagDescription(BinarySensorEntityDescription):
    """A binary sensor of a UPS: which flag it needs, and how it reads."""

    flag: str | None  # the flag it needs reported (None: always there)
    is_on: Callable[[Ups], bool]


UPS_FLAGS: tuple[UpsFlagDescription, ...] = (
    UpsFlagDescription(
        key="mains",
        translation_key="mains",
        device_class=BinarySensorDeviceClass.POWER,
        flag="on_battery",
        is_on=lambda u: not u.flags.get("on_battery", False),
    ),
    UpsFlagDescription(
        key="low_battery",
        translation_key="low_battery",
        device_class=BinarySensorDeviceClass.BATTERY,
        flag="low_battery",
        is_on=lambda u: u.flags.get("low_battery", False),
    ),
    UpsFlagDescription(
        key="charging",
        translation_key="charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        flag="charging",
        is_on=lambda u: u.flags.get("charging", False),
    ),
    UpsFlagDescription(
        key="replace_battery",
        translation_key="replace_battery",
        device_class=BinarySensorDeviceClass.PROBLEM,
        flag="replace_battery",
        is_on=lambda u: u.flags.get("replace_battery", False),
    ),
    UpsFlagDescription(
        key="overload",
        translation_key="overload",
        device_class=BinarySensorDeviceClass.PROBLEM,
        flag="overload",
        is_on=lambda u: u.flags.get("overload", False),
    ),
    UpsFlagDescription(
        key="testing",
        translation_key="testing",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
        flag="testing",
        is_on=lambda u: u.flags.get("testing", False),
    ),
    UpsFlagDescription(
        key="connected",
        translation_key="connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        flag=None,
        is_on=lambda u: u.conn == "ok" and u.node_up,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UpscoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the cluster's binary sensor, each UPS's and each host's, as they appear."""
    coordinator = entry.runtime_data
    ups_items = NewItems(coordinator)
    host_items = NewItems(coordinator, hosts=True)
    async_add_entities(
        with_upscore_ids(
            Platform.BINARY_SENSOR, coordinator, [SharedSettingsSensor(coordinator)]
        )
    )

    @callback
    def add() -> None:
        entities: list[UpscoreEntity] = []
        for ups_id in ups_items.new():
            ups = coordinator.data.ups[ups_id]
            entities.extend(
                UpsFlagSensor(coordinator, ups_id, d)
                for d in UPS_FLAGS
                if d.flag is None or d.flag in ups.flags
            )
        entities.extend(
            HostOnSensor(coordinator, host_id) for host_id in host_items.new()
        )
        if entities:
            async_add_entities(
                with_upscore_ids(Platform.BINARY_SENSOR, coordinator, entities)
            )

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))


# A member's shared settings that will not come right by themselves; "syncing"
# will, and an isolated member keeps its own on purpose.
SETTINGS_PROBLEMS = frozenset({"out-of-sync", "diverged"})


class SharedSettingsSensor(UpscoreClusterEntity, BinarySensorEntity):
    """A live member whose shared settings are not the cluster's."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "shared_settings"

    def __init__(self, coordinator: UpscoreCoordinator) -> None:
        """The cluster's shared settings."""
        super().__init__(coordinator, "shared_settings")

    @property
    def available(self) -> bool:
        """A cluster runs."""
        return super().available and self.coordinator.data.clustered

    @property
    def is_on(self) -> bool:
        """A live member is out of sync or has diverged."""
        cluster = self.coordinator.data.cluster
        return cluster is not None and any(
            m.alive and m.config in SETTINGS_PROBLEMS for m in cluster.members
        )

    @property
    def extra_state_attributes(self) -> dict[str, list[str]] | None:
        """The members it is about."""
        cluster = self.coordinator.data.cluster
        names = [
            m.name
            for m in (cluster.members if cluster is not None else ())
            if m.alive and m.config in SETTINGS_PROBLEMS
        ]
        return {"members": names} if names else None


class UpsFlagSensor(UpscoreUpsEntity, BinarySensorEntity):
    """A flag of the UPS, or its connection."""

    entity_description: UpsFlagDescription

    def __init__(
        self,
        coordinator: UpscoreCoordinator,
        ups_id: str,
        description: UpsFlagDescription,
    ) -> None:
        """The flag the description names."""
        super().__init__(coordinator, ups_id, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """The connection is known even while the UPS is not; flags are not."""
        if self.entity_description.flag is None:
            return self.coordinator.last_update_success and self.ups is not None
        return super().available

    @property
    def is_on(self) -> bool | None:
        """The flag as it is now."""
        ups = self.ups
        return self.entity_description.is_on(ups) if ups is not None else None


class HostOnSensor(UpscoreHostEntity, BinarySensorEntity):
    """Whether the host is on, as its BMC says."""

    _attr_device_class = BinarySensorDeviceClass.POWER
    _attr_translation_key = "host_on"

    def __init__(self, coordinator: UpscoreCoordinator, host_id: str) -> None:
        """The host's power state."""
        super().__init__(coordinator, host_id, "on")

    @property
    def available(self) -> bool:
        """Known: a rule on the node asks its BMC."""
        host = self.host
        return super().available and host is not None and host.state != "unknown"

    @property
    def is_on(self) -> bool | None:
        """On, as its BMC said last."""
        host = self.host
        return host.state == "on" if host is not None else None
