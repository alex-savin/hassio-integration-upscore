"""Repairs: a battery UPS Core judges worth watching or due for replacement.

Each UPS whose battery verdict is `watch` or `replace` (UPS Core 0.15.0)
raises an issue in Home Assistant's Repairs, saying why; it changes with the
verdict and goes once the battery is judged good again (or the UPS is gone).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN
from .entity import ups_device_name
from .pyupscore import BatteryHealth

if TYPE_CHECKING:
    from . import UpscoreConfigEntry
    from .coordinator import UpscoreData

REASONS: dict[str, str] = {
    "ups_says_replace": "the UPS asks for a new battery",
    "self_test_failed": "its last self-test failed",
    "self_test_warning": "its last self-test ended with a warning",
    "no_battery": "the UPS reports no battery connected",
}
SEVERITY: dict[str, ir.IssueSeverity] = {
    "watch": ir.IssueSeverity.WARNING,
    "replace": ir.IssueSeverity.ERROR,
}


def issue_id(entry: UpscoreConfigEntry, ups_id: str) -> str:
    """The issue of one UPS's battery."""
    return f"battery_{entry.entry_id}_{ups_id}"


def why(battery: BatteryHealth) -> str:
    """The verdict's reasons, in words."""
    parts = [REASONS[r] for r in battery.reasons if r in REASONS]
    if "wear" in battery.reasons and battery.wear_pct is not None:
        parts.append(
            f"a full charge gives {abs(round(battery.wear_pct))} % less energy "
            "than in the first outages measured"
        )
    return "; ".join(parts) or "UPS Core's verdict"


@callback
def sync_battery_issues(
    hass: HomeAssistant,
    entry: UpscoreConfigEntry,
    data: UpscoreData,
    raised: dict[str, str],
) -> None:
    """Raise, change or remove each UPS's issue as its verdict is now.

    `raised` holds what each raised issue says, so an unchanged one is left
    alone.
    """
    current: dict[str, tuple[str, str, str]] = {}
    for ups in data.ups.values():
        battery = ups.battery
        if battery is not None and battery.verdict in SEVERITY:
            name = ups_device_name(ups, data.node_of(ups))
            current[ups.id] = (battery.verdict, why(battery), name)
    for ups_id, (verdict, text, name) in current.items():
        said = f"{verdict}|{text}|{name}"
        if raised.get(ups_id) == said:
            continue
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id(entry, ups_id),
            is_fixable=False,
            severity=SEVERITY[verdict],
            translation_key=f"battery_{verdict}",
            translation_placeholders={"ups": name, "why": text},
        )
        raised[ups_id] = said
    for ups_id in [u for u in raised if u not in current]:
        ir.async_delete_issue(hass, DOMAIN, issue_id(entry, ups_id))
        del raised[ups_id]


@callback
def remove_battery_issues(hass: HomeAssistant, entry: UpscoreConfigEntry) -> None:
    """The entry is removed: its UPSes' issues go with it."""
    prefix = f"battery_{entry.entry_id}_"
    for domain, issue in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue.startswith(prefix):
            ir.async_delete_issue(hass, DOMAIN, issue)
