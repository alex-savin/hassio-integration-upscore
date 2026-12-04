"""Sensors: the cluster's figures, each UPS's readings, state and node, each host's power."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    Platform,
    UnitOfApparentPower,
    UnitOfElectricPotential,
    UnitOfFrequency,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .const import UPS_STATES
from .coordinator import UpscoreCoordinator, UpscoreData
from .entity import (
    NewItems,
    UpscoreClusterEntity,
    UpscoreEntity,
    UpscoreHostEntity,
    UpscoreUpsEntity,
    with_upscore_ids,
)
from .pyupscore import BATTERY_VERDICTS, ClusterMember, Ups

if TYPE_CHECKING:
    from . import UpscoreConfigEntry

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class UpsValueDescription(SensorEntityDescription):
    """A reading of a UPS, by the API's name for it."""

    value_key: str
    convert: Callable[[float], float] = lambda v: v


def _celsius(kelvin: float) -> float:
    """The API's temperature is in kelvin, as the UPS reports it."""
    return round(kelvin - 273.15, 2)


def _measure(
    key: str,
    unit: str,
    device_class: SensorDeviceClass | None,
    *,
    diagnostic: bool = False,
    enabled: bool = True,
    precision: int | None = None,
    suggested_unit: str | None = None,
) -> UpsValueDescription:
    return UpsValueDescription(
        key=key,
        translation_key=key,
        value_key=key,
        native_unit_of_measurement=unit,
        device_class=device_class,
        state_class=None if diagnostic else SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC if diagnostic else None,
        entity_registry_enabled_default=enabled,
        suggested_display_precision=precision,
        suggested_unit_of_measurement=suggested_unit,
    )


UPS_VALUES: tuple[UpsValueDescription, ...] = (
    _measure("charge", PERCENTAGE, SensorDeviceClass.BATTERY, precision=0),
    _measure(
        "runtime",
        UnitOfTime.SECONDS,
        SensorDeviceClass.DURATION,
        suggested_unit=UnitOfTime.MINUTES,
        precision=0,
    ),
    _measure("load", PERCENTAGE, None, precision=0),
    _measure("active_w", UnitOfPower.WATT, SensorDeviceClass.POWER, precision=0),
    _measure(
        "apparent_va",
        UnitOfApparentPower.VOLT_AMPERE,
        SensorDeviceClass.APPARENT_POWER,
        precision=0,
    ),
    _measure("input_v", UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE),
    _measure("output_v", UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE),
    _measure("battery_v", UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE),
    _measure("input_hz", UnitOfFrequency.HERTZ, SensorDeviceClass.FREQUENCY),
    _measure("output_hz", UnitOfFrequency.HERTZ, SensorDeviceClass.FREQUENCY),
    replace(
        _measure(
            "temperature",
            UnitOfTemperature.CELSIUS,
            SensorDeviceClass.TEMPERATURE,
            precision=1,
        ),
        convert=_celsius,
    ),
    _measure(
        "transfer_low",
        UnitOfElectricPotential.VOLT,
        SensorDeviceClass.VOLTAGE,
        diagnostic=True,
    ),
    _measure(
        "transfer_high",
        UnitOfElectricPotential.VOLT,
        SensorDeviceClass.VOLTAGE,
        diagnostic=True,
    ),
    _measure("nominal_w", UnitOfPower.WATT, SensorDeviceClass.POWER, diagnostic=True),
    _measure(
        "nominal_va",
        UnitOfApparentPower.VOLT_AMPERE,
        SensorDeviceClass.APPARENT_POWER,
        diagnostic=True,
    ),
    _measure("charge_low", PERCENTAGE, SensorDeviceClass.BATTERY, diagnostic=True),
    _measure(
        "runtime_low", UnitOfTime.SECONDS, SensorDeviceClass.DURATION, diagnostic=True
    ),
)


def _members(data: UpscoreData) -> tuple[ClusterMember, ...]:
    return data.cluster.members if data.cluster is not None else ()


def _leader(data: UpscoreData) -> str | None:
    return next((m.name for m in _members(data) if m.leader), None)


def _attached(data: UpscoreData) -> list[Ups]:
    return [u for u in data.ups.values() if u.conn != "absent"]


@dataclass(frozen=True, kw_only=True)
class ClusterSensorDescription(SensorEntityDescription):
    """A figure of the cluster as a whole."""

    value_fn: Callable[[UpscoreData], StateType]
    available_fn: Callable[[UpscoreData], bool] = lambda _: True


CLUSTER_SENSORS: tuple[ClusterSensorDescription, ...] = (
    ClusterSensorDescription(
        key="ups_on_battery",
        translation_key="ups_on_battery",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: sum(1 for u in _attached(d) if u.flags.get("on_battery")),
    ),
    ClusterSensorDescription(
        key="ups_count",
        translation_key="ups_count",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: len(_attached(d)),
    ),
    ClusterSensorDescription(
        key="members_alive",
        translation_key="members_alive",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: sum(1 for m in _members(d) if m.alive),
        available_fn=lambda d: d.clustered,
    ),
    ClusterSensorDescription(
        key="members",
        translation_key="members",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: sum(1 for m in _members(d) if m.state != "left"),
        available_fn=lambda d: d.clustered,
    ),
    ClusterSensorDescription(
        key="leader",
        translation_key="leader",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_leader,
        available_fn=lambda d: d.clustered,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UpscoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the cluster's sensors, each UPS's and each host's, as they appear."""
    coordinator = entry.runtime_data
    ups_items = NewItems(coordinator)
    host_items = NewItems(coordinator, hosts=True)
    with_battery: set[str] = set()  # UPSes whose battery health sensor is added
    with_learned: set[str] = set()  # and whose learned runtime sensor is
    async_add_entities(
        with_upscore_ids(
            Platform.SENSOR,
            coordinator,
            (ClusterSensor(coordinator, d) for d in CLUSTER_SENSORS),
        )
    )

    @callback
    def add() -> None:
        entities: list[UpscoreEntity] = []
        for ups_id in ups_items.new():
            ups = coordinator.data.ups[ups_id]
            entities.append(UpsStateSensor(coordinator, ups_id))
            entities.append(UpsNodeSensor(coordinator, ups_id))
            entities.extend(
                UpsValueSensor(coordinator, ups_id, d)
                for d in UPS_VALUES
                if d.value_key in ups.values
            )
        # The battery's health once the node reports it (UPS Core 0.15.0): a
        # node upgraded while Home Assistant runs adds it then.
        for ups_id, ups in coordinator.data.ups.items():
            if ups.battery is not None and ups_id not in with_battery:
                with_battery.add(ups_id)
                entities.append(UpsBatteryHealthSensor(coordinator, ups_id))
            # the learned runtime too (0.16.0), unknown until a deep discharge
            if ups.learns and ups_id not in with_learned:
                with_learned.add(ups_id)
                entities.append(UpsLearnedRuntimeSensor(coordinator, ups_id))
        entities.extend(
            HostPowerSensor(coordinator, host_id) for host_id in host_items.new()
        )
        if entities:
            async_add_entities(with_upscore_ids(Platform.SENSOR, coordinator, entities))

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))


class ClusterSensor(UpscoreClusterEntity, SensorEntity):
    """A figure of the cluster: its members, its UPSes."""

    entity_description: ClusterSensorDescription

    def __init__(
        self, coordinator: UpscoreCoordinator, description: ClusterSensorDescription
    ) -> None:
        """The figure the description names."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """The node answers, and the figure has a meaning (members: a cluster)."""
        return super().available and self.entity_description.available_fn(
            self.coordinator.data
        )

    @property
    def native_value(self) -> StateType:
        """The figure now."""
        return self.entity_description.value_fn(self.coordinator.data)


class UpsNodeSensor(UpscoreUpsEntity, SensorEntity):
    """The node the UPS is plugged into."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "node"

    def __init__(self, coordinator: UpscoreCoordinator, ups_id: str) -> None:
        """The UPS's node."""
        super().__init__(coordinator, ups_id, "node")

    @property
    def available(self) -> bool:
        """Known while the cluster lists the UPS, its node down or not."""
        return self.coordinator.last_update_success and self.ups is not None

    @property
    def native_value(self) -> str | None:
        """The node's name."""
        ups = self.ups
        return self.coordinator.data.node_of(ups) if ups is not None else None


class UpsBatteryHealthSensor(UpscoreUpsEntity, SensorEntity):
    """The battery's verdict: good, watch or replace (UPS Core 0.15.0)."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_translation_key = "battery_health"

    def __init__(self, coordinator: UpscoreCoordinator, ups_id: str) -> None:
        """The UPS's battery health."""
        super().__init__(coordinator, ups_id, "battery_health")
        self._attr_options = list(BATTERY_VERDICTS)

    @property
    def native_value(self) -> str | None:
        """The verdict."""
        ups = self.ups
        return ups.battery.verdict if ups is not None and ups.battery else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Why, and the wear the node measured."""
        ups = self.ups
        if ups is None or ups.battery is None:
            return None
        replaced = ups.battery.replaced_at
        return {
            "reasons": list(ups.battery.reasons),
            "wear_pct": ups.battery.wear_pct,
            "replaced_at": dt_util.utc_from_timestamp(replaced) if replaced else None,
        }


class UpsLearnedRuntimeSensor(UpscoreUpsEntity, SensorEntity):
    """The runtime learned from the battery's last deep discharge (UPS Core 0.16.0)."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_suggested_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 0
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "runtime_learned"

    def __init__(self, coordinator: UpscoreCoordinator, ups_id: str) -> None:
        """The UPS's learned runtime."""
        super().__init__(coordinator, ups_id, "runtime_learned")

    @property
    def native_value(self) -> int | None:
        """Seconds at the present load; None until something is learned."""
        ups = self.ups
        return ups.learned.s if ups is not None and ups.learned else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The discharge it was learned from, and its load."""
        ups = self.ups
        learned = ups.learned if ups is not None else None
        if learned is None:
            return None
        return {
            "self_test": learned.self_test,
            "learned_at": dt_util.utc_from_timestamp(learned.start)
            if learned.start is not None
            else None,
            "load_w": learned.load_w,
        }


class UpsStateSensor(UpscoreUpsEntity, SensorEntity):
    """What the UPS is doing: on mains, on battery, a self-test..."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_translation_key = "state"

    def __init__(self, coordinator: UpscoreCoordinator, ups_id: str) -> None:
        """The UPS's state."""
        super().__init__(coordinator, ups_id, "state")
        self._attr_options = list(dict.fromkeys(UPS_STATES.values()))

    @property
    def native_value(self) -> str | None:
        """The state as an option."""
        ups = self.ups
        if ups is None:
            return None
        return UPS_STATES.get(ups.state, "unknown")


class UpsValueSensor(UpscoreUpsEntity, SensorEntity):
    """One reading of the UPS."""

    entity_description: UpsValueDescription

    def __init__(
        self,
        coordinator: UpscoreCoordinator,
        ups_id: str,
        description: UpsValueDescription,
    ) -> None:
        """The reading the description names."""
        super().__init__(coordinator, ups_id, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | None:
        """The reading, or None when the UPS stopped reporting it."""
        ups = self.ups
        value = ups.value(self.entity_description.value_key) if ups else None
        return None if value is None else self.entity_description.convert(value)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Whether the figure is the UPS's own, or an estimate."""
        ups = self.ups
        value = ups.values.get(self.entity_description.value_key) if ups else None
        return {"estimated": True} if value is not None and value.derived else None


class HostPowerSensor(UpscoreHostEntity, SensorEntity):
    """What the host draws, as its BMC reads it."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "host_power"
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: UpscoreCoordinator, host_id: str) -> None:
        """The host's power."""
        super().__init__(coordinator, host_id, "power")

    @property
    def available(self) -> bool:
        """A member reads it, and the reading is not stale."""
        host = self.host
        return super().available and host is not None and host.power is not None

    @property
    def native_value(self) -> float | None:
        """The last reading."""
        host = self.host
        return host.power.watts if host and host.power else None
