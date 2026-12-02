"""Event entities: what happens to each UPS (mains lost and back, the battery...)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.event import EventEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import UPS_EVENT_TYPES
from .coordinator import UpscoreCoordinator
from .entity import NewItems, UpscoreUpsEntity, with_upscore_ids
from .pyupscore import Event

if TYPE_CHECKING:
    from . import UpscoreConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UpscoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an event entity for each UPS, now and as UPSes appear."""
    coordinator = entry.runtime_data
    items = NewItems(coordinator)

    @callback
    def add() -> None:
        if fresh := items.new():
            async_add_entities(
                with_upscore_ids(
                    Platform.EVENT,
                    coordinator,
                    (UpsEventEntity(coordinator, u) for u in fresh),
                )
            )

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))


def _event_type(kind: str) -> str:
    """The API's event name as an event type (dots become underscores)."""
    return kind.replace(".", "_")


class UpsEventEntity(UpscoreUpsEntity, EventEntity):
    """The UPS's events, as they happen."""

    _attr_translation_key = "ups_event"

    def __init__(self, coordinator: UpscoreCoordinator, ups_id: str) -> None:
        """The events of one UPS."""
        super().__init__(coordinator, ups_id, "event")
        self._attr_event_types = [_event_type(k) for k in UPS_EVENT_TYPES]

    async def async_added_to_hass(self) -> None:
        """Hear the coordinator's events."""
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_event_listener(self._heard))

    @callback
    def _heard(self, event: Event) -> None:
        kind = _event_type(event.type)
        if event.ups != self.ups_id or kind not in self._attr_event_types:
            return
        attributes: dict[str, object] = {"seq": event.seq}
        if event.from_state:
            attributes["from"] = event.from_state
        if event.to_state:
            attributes["to"] = event.to_state
        attributes.update(event.detail)
        self._trigger_event(kind, attributes)
        self.async_write_ha_state()
