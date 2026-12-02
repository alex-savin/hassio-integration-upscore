"""Diagnostics: what the integration knows of the cluster, the token left out."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_TOKEN
from homeassistant.core import HomeAssistant

from .const import CONF_NODE_IDS

if TYPE_CHECKING:
    from . import UpscoreConfigEntry

TO_REDACT = {CONF_TOKEN, CONF_HOST, CONF_NODE_IDS, "serial", "address", "node_id"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: UpscoreConfigEntry
) -> dict[str, Any]:
    """The entry's settings (redacted) and the data as the integration holds it."""
    data = entry.runtime_data.data
    cluster = None
    if data.cluster is not None:
        cluster = asdict(data.cluster)
        cluster["members"] = list(cluster["members"])  # redaction walks lists only
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "device": asdict(data.device),
        "cluster": async_redact_data(cluster, TO_REDACT) if cluster else None,
        "ups": [async_redact_data(asdict(u), TO_REDACT) for u in data.ups.values()],
        "hosts": [asdict(h) for h in data.hosts.values()],
        "stream_up": data.stream_up,
    }
