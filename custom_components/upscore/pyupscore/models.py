"""What UPS Core's API answers, as typed objects.

Every model is built from the node's JSON with `from_dict`, which takes what
it knows and ignores the rest (the API adds fields, never repurposes them),
and raises `UpscoreInvalidResponseError` for something that is not the API.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .exceptions import UpscoreInvalidResponseError


def _obj(data: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(data, Mapping):
        raise UpscoreInvalidResponseError(f"{what}: not a JSON object")
    return data


def _str(data: Mapping[str, Any], key: str, default: str = "") -> str:
    value = data.get(key)
    return value if isinstance(value, str) else default


def model_name(product: str) -> str:
    """The model as a person reads it: without the firmware APC appends.

    "Back-UPS XS 1500G FW:866.L8 .D USB FW:L8" is "Back-UPS XS 1500G"; UPS
    Core 0.13.3 gives this as `model`, an older node only the product.
    """
    return product.split(" FW:", 1)[0].strip()


def _int(data: Mapping[str, Any], key: str) -> int | None:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value)


def _num(data: Mapping[str, Any], key: str) -> float | None:
    """A number as the node wrote it (an integer stays one: 100, not 100.0)."""
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value


def _bool(data: Mapping[str, Any], key: str, default: bool = False) -> bool:
    value = data.get(key)
    return value if isinstance(value, bool) else default


@dataclass(frozen=True, slots=True)
class AuthStatus:
    """GET /api/auth/status: whether the node is claimed, and the caller in."""

    claimed: bool
    signed_in: bool
    https: bool

    @classmethod
    def from_dict(cls, data: Any) -> AuthStatus:
        """Build it from the node's answer."""
        d = _obj(data, "auth status")
        if "claimed" not in d:
            raise UpscoreInvalidResponseError("auth status: no 'claimed'")
        return cls(
            claimed=_bool(d, "claimed"),
            signed_in=_bool(d, "signed_in"),
            https=_bool(d, "https"),
        )


@dataclass(frozen=True, slots=True)
class Device:
    """GET /api/device: the node answering."""

    name: str
    host_name: str
    version: str
    build: str
    ha_app: bool

    @classmethod
    def from_dict(cls, data: Any) -> Device:
        """Build it from the node's answer."""
        d = _obj(data, "device")
        if not isinstance(d.get("version"), str):
            raise UpscoreInvalidResponseError("device: no version")
        return cls(
            name=_str(d, "name"),
            host_name=_str(d, "host_name"),
            version=_str(d, "version"),
            build=_str(d, "build"),
            ha_app=_bool(d, "ha_app"),
        )


@dataclass(frozen=True, slots=True)
class Value:
    """One reading of a UPS: its value, unit, and where it came from."""

    value: float
    unit: str
    source: str  # pushed, polled or derived (an estimate)

    @property
    def derived(self) -> bool:
        """An estimate (load x rating), not the UPS's own figure."""
        return self.source == "derived"


BATTERY_VERDICTS = ("unknown", "good", "watch", "replace")


@dataclass(frozen=True, slots=True)
class BatteryHealth:
    """The battery's verdict (UPS Core 0.15.0): good, watch or replace, and why.

    The worst of the UPS's replace flag, its last self-test's result and the
    wear its node measured over outages; `wear_pct` is that wear (None
    until two outages gave a capacity).
    """

    verdict: str  # unknown, good, watch, replace
    reasons: tuple[str, ...] = ()
    wear_pct: float | None = None
    replaced_at: float | None = (
        None  # unix s, the battery last marked new (UPS Core 0.17.0)
    )

    @classmethod
    def from_dict(cls, data: Any) -> BatteryHealth | None:
        """Build it from a UPS's `battery_health`; None when there is none."""
        if not isinstance(data, Mapping):
            return None
        verdict = _str(data, "verdict", "unknown")
        reasons = data.get("reasons")
        return cls(
            verdict=verdict if verdict in BATTERY_VERDICTS else "unknown",
            reasons=tuple(r for r in reasons if isinstance(r, str))
            if isinstance(reasons, list)
            else (),
            wear_pct=_num(data, "wear_pct"),
            replaced_at=_num(data, "replaced_at"),
        )


@dataclass(frozen=True, slots=True)
class LearnedRuntime:
    """The runtime learned from the battery's last deep discharge (UPS Core 0.16.0).

    The energy the battery gave from the charge now, over the load now: the
    UPS's own estimate assumes a new battery. `s` is None while the node
    knows neither; the rest names the discharge (an outage or a deep
    self-test) and its mean load.
    """

    s: int | None
    outage: int
    self_test: bool = False
    start: float | None = None  # unix seconds; None when the node's clock was not set
    load_w: float | None = None

    @classmethod
    def from_dict(cls, data: Any) -> LearnedRuntime | None:
        """Build it from a UPS's `runtime_learned`; None when nothing is learned."""
        if not isinstance(data, Mapping):
            return None
        outage = _int(data, "outage")
        if outage is None:
            return None
        return cls(
            s=_int(data, "s"),
            outage=outage,
            self_test=_bool(data, "self_test"),
            start=_num(data, "start"),
            load_w=_num(data, "load_w"),
        )


@dataclass(frozen=True, slots=True)
class Ups:
    """One UPS, as GET /api/ups and the event stream show it.

    `node` is the member it is attached to ("" for the node answering);
    `node_up` is false while the link to that member is down (the state is
    then the last one known).
    """

    id: str
    node: str
    node_up: bool
    manufacturer: str
    vendor: str  # the brand (UPS Core 0.12.3); "" from an older node
    product: str
    model: str  # the product without APC's firmware (UPS Core 0.13.3)
    serial: str
    vendor_id: str
    product_id: str
    conn: str  # ok, comm_lost or absent
    state: str  # on mains, on battery, low battery, ...
    flags: Mapping[str, bool] = field(default_factory=dict)
    values: Mapping[str, Value] = field(default_factory=dict)
    battery: BatteryHealth | None = None  # UPS Core 0.15.0; None from an older node
    learns: bool = False  # its node learns a runtime (UPS Core 0.16.0)
    learned: LearnedRuntime | None = None  # what it learned; None: nothing yet

    @classmethod
    def from_dict(cls, data: Any) -> Ups:
        """Build it from one UPS of the node's answer."""
        d = _obj(data, "ups")
        ups_id = _str(d, "id")
        if not ups_id:
            raise UpscoreInvalidResponseError("ups: no id")
        flags_raw = d.get("flags")
        flags = (
            {k: v for k, v in flags_raw.items() if isinstance(v, bool)}
            if isinstance(flags_raw, Mapping)
            else {}
        )
        values: dict[str, Value] = {}
        values_raw = d.get("values")
        if isinstance(values_raw, Mapping):
            for name, v in values_raw.items():
                if not isinstance(v, Mapping):
                    continue
                number = _num(v, "value")
                if number is None:
                    continue
                values[name] = Value(
                    value=number, unit=_str(v, "unit"), source=_str(v, "source")
                )
        return cls(
            id=ups_id,
            node=_str(d, "node"),
            node_up=_bool(d, "node_up", default=True),
            manufacturer=_str(d, "manufacturer"),
            vendor=_str(d, "vendor"),
            product=_str(d, "product"),
            model=_str(d, "model") or model_name(_str(d, "product")),
            serial=_str(d, "serial"),
            vendor_id=_str(d, "vendor_id"),
            product_id=_str(d, "product_id"),
            conn=_str(d, "conn", "ok"),
            state=_str(d, "state", "unknown"),
            flags=flags,
            values=values,
            battery=BatteryHealth.from_dict(d.get("battery_health")),
            learns="runtime_learned" in d,
            learned=LearnedRuntime.from_dict(d.get("runtime_learned")),
        )

    def value(self, name: str) -> float | None:
        """A reading's value, or None when the UPS does not report it."""
        v = self.values.get(name)
        return v.value if v is not None else None


def ups_list(data: Any) -> list[Ups]:
    """GET /api/ups and the stream's `status`: {"api":1,"ups":[...]}."""
    d = _obj(data, "ups list")
    items = d.get("ups")
    if not isinstance(items, list):
        raise UpscoreInvalidResponseError("ups list: no 'ups'")
    return [Ups.from_dict(item) for item in items]


@dataclass(frozen=True, slots=True)
class Event:
    """One event, as GET /api/events and the event stream give it."""

    seq: int
    type: str  # power.lost, power.restored, battery.low, ...
    ups: str
    node: str  # "" for the node answering
    ts_unix: float | None
    from_state: str
    to_state: str
    detail: Mapping[str, Any]

    @classmethod
    def from_dict(cls, data: Any) -> Event:
        """Build it from the node's JSON."""
        d = _obj(data, "event")
        seq = _int(d, "seq")
        kind = _str(d, "type")
        if seq is None or not kind:
            raise UpscoreInvalidResponseError("event: no seq or type")
        detail = d.get("detail")
        return cls(
            seq=seq,
            type=kind,
            ups=_str(d, "ups"),
            node=_str(d, "node"),
            ts_unix=_num(d, "ts_unix"),
            from_state=_str(d, "from"),
            to_state=_str(d, "to"),
            detail=detail if isinstance(detail, Mapping) else {},
        )


@dataclass(frozen=True, slots=True)
class HostPower:
    """What a host's BMC reads."""

    watts: float
    source: str
    age_s: int | None
    failing: bool


@dataclass(frozen=True, slots=True)
class Host:
    """One host of the rules document, as GET /api/hosts shows it."""

    id: str
    name: str
    fed_by: str
    state: str  # on, off or unknown
    reads_power: bool
    power: HostPower | None

    @classmethod
    def from_dict(cls, data: Any) -> Host:
        """Build it from one host of the node's answer."""
        d = _obj(data, "host")
        host_id = _str(d, "id")
        if not host_id:
            raise UpscoreInvalidResponseError("host: no id")
        power = None
        p = d.get("power")
        if isinstance(p, Mapping) and (w := _num(p, "w")) is not None:
            power = HostPower(
                watts=w,
                source=_str(p, "source"),
                age_s=_int(p, "age_s"),
                failing=_bool(p, "failing"),
            )
        return cls(
            id=host_id,
            name=_str(d, "name") or host_id,
            fed_by=_str(d, "fed_by"),
            state=_str(d, "state", "unknown"),
            reads_power=_bool(d, "reads_power"),
            power=power,
        )


def host_list(data: Any) -> list[Host]:
    """GET /api/hosts: {"api":1,"node":...,"hosts":[...]}."""
    d = _obj(data, "hosts")
    items = d.get("hosts")
    if not isinstance(items, list):
        raise UpscoreInvalidResponseError("hosts: no 'hosts'")
    return [Host.from_dict(item) for item in items]


@dataclass(frozen=True, slots=True)
class ClusterMember:
    """A member of the cluster, as GET /api/cluster lists it."""

    node_id: str
    name: str
    is_self: bool
    state: str  # alive, suspect, dead, left
    address: str
    http_port: int | None
    version: str
    leader: bool
    config: str = ""  # its shared settings against this node's: in-sync, diverged...

    @property
    def alive(self) -> bool:
        """It answers gossip."""
        return self.state == "alive"


@dataclass(frozen=True, slots=True)
class ClusterStatus:
    """GET /api/cluster: whether a cluster runs, its name and members."""

    running: bool
    cluster: str
    node_id: str
    name: str
    members: tuple[ClusterMember, ...]

    @classmethod
    def from_dict(cls, data: Any) -> ClusterStatus:
        """Build it from the node's answer."""
        d = _obj(data, "cluster")
        config = d.get("config")
        if not isinstance(config, Mapping):
            raise UpscoreInvalidResponseError("cluster: no config")
        members: list[ClusterMember] = []
        raw = d.get("members")
        for m in raw if isinstance(raw, list) else []:
            if not isinstance(m, Mapping) or not _str(m, "node_id"):
                continue
            members.append(
                ClusterMember(
                    node_id=_str(m, "node_id"),
                    name=_str(m, "name"),
                    is_self=_bool(m, "self"),
                    state=_str(m, "state"),
                    address=_str(m, "address"),
                    http_port=_int(m, "http_port"),
                    version=_str(m, "version"),
                    leader=_bool(m, "leader"),
                    config=_str(m, "config"),
                )
            )
        running = _bool(d, "running")
        return cls(
            running=running,
            cluster=_str(d, "cluster") if running else "",
            node_id=_str(d, "node_id") or _str(config, "node_id"),
            name=_str(d, "name"),
            members=tuple(members),
        )


@dataclass(frozen=True, slots=True)
class Command:
    """A command a UPS takes (GET /api/ups/{id}/commands)."""

    id: str
    label: str
    available: bool


def command_list(data: Any) -> list[Command]:
    """GET /api/ups/{id}/commands: {"api":1,"read_only","commands":[...]}."""
    d = _obj(data, "commands")
    items = d.get("commands")
    if not isinstance(items, list):
        raise UpscoreInvalidResponseError("commands: no 'commands'")
    return [
        Command(
            id=_str(c, "id"), label=_str(c, "label"), available=_bool(c, "available")
        )
        for c in items
        if isinstance(c, Mapping) and _str(c, "id")
    ]
