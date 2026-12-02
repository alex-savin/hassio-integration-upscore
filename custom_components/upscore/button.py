"""Buttons: a UPS's self-tests, and silencing its alarm."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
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

UPS_BUTTONS: tuple[ButtonEntityDescription, ...] = (
    ButtonEntityDescription(
        key="quick_test",
        translation_key="quick_test",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ButtonEntityDescription(
        key="deep_test",
        translation_key="deep_test",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    ButtonEntityDescription(
        key="abort_test",
        translation_key="abort_test",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ButtonEntityDescription(key="beeper_mute", translation_key="beeper_mute"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UpscoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the commands each UPS takes, now and as UPSes appear."""
    coordinator = entry.runtime_data
    items = NewItems(coordinator)

    async def add_for(ups_ids: list[str]) -> None:
        entities: list[UpsCommandButton] = []
        for ups_id in ups_ids:
            available = {
                c.id for c in await coordinator.async_commands(ups_id) if c.available
            }
            entities.extend(
                UpsCommandButton(coordinator, ups_id, d)
                for d in UPS_BUTTONS
                if d.key in available
            )
        if entities:
            async_add_entities(with_upscore_ids(Platform.BUTTON, coordinator, entities))

    @callback
    def add() -> None:
        if fresh := items.new():
            entry.async_create_task(hass, add_for(fresh))

    await add_for(items.new())
    entry.async_on_unload(coordinator.async_add_listener(add))


class UpsCommandButton(UpscoreUpsEntity, ButtonEntity):
    """One command of the UPS."""

    def __init__(
        self,
        coordinator: UpscoreCoordinator,
        ups_id: str,
        description: ButtonEntityDescription,
    ) -> None:
        """The command the description names."""
        super().__init__(coordinator, ups_id, description.key)
        self.entity_description = description

    async def async_press(self) -> None:
        """Run it on the UPS; its result comes as an event."""
        try:
            await self.coordinator.async_run_command(
                self.ups_id, self.entity_description.key
            )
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
