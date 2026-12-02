"""Constants for the UPS Core integration."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Final

DOMAIN: Final = "upscore"
LOGGER = logging.getLogger(__package__)

MANUFACTURER: Final = "UPS Core"
DEFAULT_PORT: Final = 8551
DEFAULT_USER: Final = "admin"

# Config entry data (the admin's password is never among them).
CONF_TOKEN_NAME: Final = "token_name"
CONF_NODE_IDS: Final = "node_ids"

# Options: the hosts the UPSes feed, as devices of their own (off: the UPSes
# alone).
CONF_HOSTS: Final = "hosts"
DEFAULT_HOSTS: Final = False

# USB vendor IDs of UPS makers: the brand where the node does not say it
# (UPS Core before 0.12.3 gives only what the UPS reports, "CPS" for a
# CyberPower).
VENDORS: Final[dict[str, str]] = {
    "03f0": "HP",
    "0463": "Eaton",
    "047c": "Dell",
    "04b3": "IBM",
    "050d": "Belkin",
    "051d": "APC",
    "0592": "Eaton",
    "06da": "Phoenixtec",
    "0764": "CyberPower",
    "09ae": "Tripp Lite",
    "0d9f": "Powercom",
    "10af": "Liebert",
    "1cb0": "Legrand",
    "3746": "EcoFlow",
}

# The token the flow makes: the UPSes, hosts and events (status read); the
# self-tests and the beeper (ups write); the cluster's members (system read).
TOKEN_NAME_PREFIX: Final = "home-assistant"
TOKEN_SCOPES: Final[dict[str, str]] = {
    "status": "read",
    "ups": "write",
    "system": "read",
}

# A token made through a follower reaches that follower with the shared
# settings, about a second later: the flow tries it a few times.
TOKEN_VERIFY_ATTEMPTS: Final = 15
TOKEN_VERIFY_DELAY: Final = 1.0

# Everything read again every minute (hosts, members); the UPSes and the
# events come over the event stream as they happen.
SCAN_INTERVAL: Final = timedelta(seconds=60)
STREAM_BACKOFF_MIN: Final = 1.0
STREAM_BACKOFF_MAX: Final = 60.0

# Fired on Home Assistant's bus for every event of the cluster.
EVENT_UPSCORE: Final = "upscore_event"

# The events an event entity of a UPS reports.
UPS_EVENT_TYPES: Final = (
    "power.lost",
    "power.restored",
    "power.blip",
    "battery.low",
    "battery.runtime_low",
    "battery.replace",
    "ups.overload",
    "ups.comm_lost",
    "ups.comm_restored",
    "ups.test.started",
    "ups.test.result",
    "output.off.scheduled",
    "output.off.cancelled",
)

# A UPS's state (the API's words) as the state sensor's options.
UPS_STATES: Final[dict[str, str]] = {
    "on mains": "on_mains",
    "on battery": "on_battery",
    "low battery": "low_battery",
    "overload": "overload",
    "self-test": "self_test",
    "charging": "charging",
    "comm lost": "comm_lost",
    "absent": "absent",
    "unknown": "unknown",
}

MODEL_CLUSTER: Final = "Cluster"
MODEL_NODE: Final = "Node"
MODEL_HOST: Final = "Host"
