"""Switch: a UPS's beeper (its audible alarm), where it takes beeper on and off."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import UpscoreCoordinator
from .entity import NewItems, UpscoreUpsEntity, with_upscore_ids
from .pyupscore import UpscoreConflictError, UpscoreError

if TYPE_CHECKING:
    from . import UpscoreConfigEntry

PARALLEL_UPDATES = 1

# HID's AudibleAlarmControl: 1 disabled, 2 enabled, 3 muted (for now).
ALARM_DISABLED = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UpscoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the beeper of each UPS that has one, now and as UPSes appear."""
    coordinator = entry.runtime_data
    items = NewItems(coordinator)

    async def add_for(ups_ids: list[str]) -> None:
        entities: list[UpsBeeperSwitch] = []
        for ups_id in ups_ids:
            ups = coordinator.data.ups.get(ups_id)
            commands = {
                c.id for c in await coordinator.async_commands(ups_id) if c.available
            }
            if (
                ups is not None
                and "alarm" in ups.values
                and {"beeper_on", "beeper_off"} <= commands
            ):
                entities.append(UpsBeeperSwitch(coordinator, ups_id))
        if entities:
            async_add_entities(with_upscore_ids(Platform.SWITCH, coordinator, entities))

    @callback
    def add() -> None:
        if fresh := items.new():
            entry.async_create_task(hass, add_for(fresh))

    await add_for(items.new())
    entry.async_on_unload(coordinator.async_add_listener(add))


class UpsBeeperSwitch(UpscoreUpsEntity, SwitchEntity):
    """The UPS's beeper: on (it sounds its alarms) or off."""

    _attr_translation_key = "beeper"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: UpscoreCoordinator, ups_id: str) -> None:
        """The beeper of one UPS."""
        super().__init__(coordinator, ups_id, "beeper")

    @property
    def is_on(self) -> bool | None:
        """On unless disabled (muted for now still counts as on)."""
        ups = self.ups
        alarm = ups.value("alarm") if ups is not None else None
        return None if alarm is None else int(alarm) != ALARM_DISABLED

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the beeper on."""
        await self._run("beeper_on")

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the beeper off."""
        await self._run("beeper_off")

    async def _run(self, command: str) -> None:
        try:
            await self.coordinator.async_run_command(self.ups_id, command)
        except UpscoreConflictError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_refused",
                translation_placeholders={"error": err.message},
            ) from err
        except UpscoreError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
