"""Shared test data: a two-node UPS Core cluster as its API answers."""

from __future__ import annotations

import copy
from typing import Any

from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.upscore.const import CONF_NODE_IDS, CONF_TOKEN_NAME
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN

HOST = "192.0.2.10"
PORT = 8551
URL = f"http://{HOST}:{PORT}"
NODE_A = "77000000000000000000000000000001"
NODE_B = "77000000000000000000000000000002"
TOKEN = "upc_" + "T" * 43
NEW_TOKEN = "upc_" + "N" * 43
TOKEN_NAME = "home-assistant-0123abcd"
PASSWORD = "correct horse battery"
UNIQUE_ID = "cluster:home-power"
UPS_RACK = "0764-0601-rack"
UPS_DESK = "0764-0601-desk"

ENTRY_DATA: dict[str, Any] = {
    CONF_HOST: HOST,
    CONF_PORT: PORT,
    CONF_TOKEN: TOKEN,
    CONF_TOKEN_NAME: TOKEN_NAME,
    CONF_NODE_IDS: [NODE_A, NODE_B],
}

AUTH_STATUS = {
    "api": 1,
    "claimed": True,
    "user": None,
    "signed_in": False,
    "trusted": False,
    "https": False,
}

DEVICE = {
    "api": 1,
    "name": "rack-a",
    "host_name": "rack-a",
    "version": "0.12.2",
    "build": "4f97f4ce1234",
    "uptime_s": 120,
    "clock_set": True,
    "ups_count": 1,
    "listen": "0.0.0.0:8551",
    "https": False,
    "hotplug": "kernel",
    "console": True,
    "ha_app": False,
}

CLUSTER = {
    "api": 1,
    "config": {
        "node_id": NODE_A,
        "enabled": True,
        "name": "home-power",
        "seeds": [],
        "secret_set": True,
    },
    "running": True,
    "cluster": "home-power",
    "node_id": NODE_A,
    "name": "rack-a",
    "joined": True,
    "members": [
        {
            "node_id": NODE_A,
            "name": "rack-a",
            "self": True,
            "state": "alive",
            "address": "192.0.2.10",
            "http_port": 8551,
            "version": "0.12.2",
            "leader": True,
        },
        {
            "node_id": NODE_B,
            "name": "rack-b",
            "self": False,
            "state": "alive",
            "address": "192.0.2.11",
            "http_port": 8551,
            "version": "0.12.1",
            "leader": False,
        },
    ],
}


def _v(value: float, unit: str, source: str = "polled") -> dict[str, Any]:
    return {"value": value, "unit": unit, "source": source, "age_ms": 500}


UPS_RACK_JSON: dict[str, Any] = {
    "id": UPS_RACK,
    "manufacturer": "CPS",
    "product": "OR1500LCDRT2U",
    "serial": "rack",
    "vendor_id": "0764",
    "product_id": "0601",
    "path": "/dev/hidraw0",
    "conn": "ok",
    "state": "on mains",
    "since_s": 300,
    "flags": {
        "online": True,
        "on_battery": False,
        "charging": False,
        "fully_charged": True,
        "low_battery": False,
        "replace_battery": False,
        "overload": False,
        "testing": False,
    },
    "values": {
        "charge": _v(100, "%", "pushed"),
        "runtime": _v(1373, "s", "pushed"),
        "load": _v(31, "%"),
        "active_w": _v(459, "W", "derived"),
        "input_v": _v(121, "V"),
        "output_v": _v(121, "V"),
        "battery_v": _v(27.1, "V"),
        "temperature": _v(301.15, "K"),
        "nominal_w": _v(1500, "W"),
        "transfer_low": _v(88, "V"),
        "alarm": _v(2, ""),
    },
    "battery_health": {"verdict": "good", "reasons": [], "wear_pct": -3},
    "runtime_learned": {
        "s": 2520,
        "outage": 4,
        "self_test": True,
        "start": 1764547200.5,
        "load_w": 31.7,
    },
}

UPS_DESK_JSON: dict[str, Any] = {
    "id": UPS_DESK,
    "node": "rack-b",
    "node_up": True,
    "manufacturer": "CPS",
    "product": "CP1500PFCLCDa",
    "serial": "desk",
    "vendor_id": "0764",
    "product_id": "0601",
    "conn": "ok",
    "state": "on mains",
    "flags": {"online": True, "on_battery": False, "charging": True},
    "values": {
        "charge": _v(98, "%", "pushed"),
        "runtime": _v(5900, "s", "pushed"),
        "load": _v(6, "%"),
        "active_w": _v(57, "W", "pushed"),
    },
}

UPS_LIST = {"api": 1, "ups": [UPS_RACK_JSON, UPS_DESK_JSON]}

HOSTS = {
    "api": 1,
    "node": "rack-a",
    "hosts": [
        {
            "id": "server-a",
            "name": "Server A",
            "fed_by": UPS_DESK,
            "watts": 220,
            "state": "on",
            "reads_power": False,
            "power": None,
        }
    ],
}

HOSTS_B = {
    "api": 1,
    "node": "rack-b",
    "hosts": [
        {
            "id": "server-a",
            "name": "Server A",
            "fed_by": UPS_DESK,
            "watts": 220,
            "state": "unknown",
            "reads_power": True,
            "power": {
                "w": 199,
                "min_w": 12,
                "max_w": 378,
                "avg_w": 212,
                "source": "dcmi",
                "age_s": 14,
                "failing": False,
            },
        }
    ],
}

COMMANDS_ALL = {
    "api": 1,
    "read_only": False,
    "commands": [
        {"id": c, "label": c, "available": True}
        for c in (
            "quick_test",
            "deep_test",
            "abort_test",
            "beeper_off",
            "beeper_on",
            "beeper_mute",
        )
    ],
}

COMMANDS_FEW = {
    "api": 1,
    "read_only": False,
    "commands": [
        {"id": "quick_test", "label": "Quick self-test", "available": True},
        {"id": "deep_test", "label": "Deep self-test", "available": False},
    ],
}


def mock_cluster(
    aioclient_mock: AiohttpClientMocker,
    *,
    ups: dict[str, Any] | None = None,
    device: dict[str, Any] | None = None,
) -> None:
    """Every read the integration makes, answered as the example cluster would."""
    aioclient_mock.get(f"{URL}/api/device", json=device or DEVICE)
    aioclient_mock.get(f"{URL}/api/cluster", json=CLUSTER)
    aioclient_mock.get(f"{URL}/api/ups", json=copy.deepcopy(ups or UPS_LIST))
    aioclient_mock.get(
        f"{URL}/api/peer?node={NODE_B}&path=/api/hosts", json=copy.deepcopy(HOSTS_B)
    )
    aioclient_mock.get(
        f"{URL}/api/peer?node=rack-b&path=/api/ups/{UPS_DESK}/commands",
        json=COMMANDS_FEW,
    )
    aioclient_mock.get(f"{URL}/api/hosts", json=copy.deepcopy(HOSTS))
    aioclient_mock.get(f"{URL}/api/ups/{UPS_RACK}/commands", json=COMMANDS_ALL)
    aioclient_mock.post(
        f"{URL}/api/ups/{UPS_RACK}/commands", status=202, json={"api": 1, "action": 7}
    )
