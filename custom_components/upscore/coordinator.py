"""The data of one UPS Core cluster: read once a minute, pushed in between.

The coordinator reads the node, its cluster, every UPS and every host over
the API once a minute. In between, the event stream pushes each UPS's state
as it changes and every event of the cluster: those update the data in place
and tell the entities, without moving the minute's refresh (which reads the
hosts and members the stream does not carry). The stream resumes from its
last event after a reconnect; when the node's ring no longer holds what was
missed (`gap`), everything is read again at once.

Each event is fired on Home Assistant's bus as `upscore_event` and handed to
the event entities.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass, field, replace
import json
from typing import TYPE_CHECKING, Any, override

from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_HOSTS,
    DEFAULT_HOSTS,
    DOMAIN,
    EVENT_UPSCORE,
    LOGGER,
    SCAN_INTERVAL,
    STREAM_BACKOFF_MAX,
    STREAM_BACKOFF_MIN,
)
from .pyupscore import (
    ClusterStatus,
    Command,
    Device,
    Event,
    Host,
    SseMessage,
    Ups,
    UpscoreAuthenticationError,
    UpscoreClient,
    UpscoreError,
    UpscoreForbiddenError,
    build_url,
    ups_list,
)

if TYPE_CHECKING:
    from . import UpscoreConfigEntry


@dataclass(slots=True)
class UpscoreData:
    """What the integration knows of the cluster now."""

    device: Device
    cluster: ClusterStatus | None
    ups: dict[str, Ups] = field(default_factory=dict)
    hosts: dict[str, Host] = field(default_factory=dict)
    stream_up: bool = False

    @property
    def clustered(self) -> bool:
        """A cluster runs: its members are known."""
        return self.cluster is not None and self.cluster.running

    @property
    def self_name(self) -> str:
        """The answering node's name, as the cluster names its members."""
        if self.cluster is not None:
            for member in self.cluster.members:
                if member.is_self and member.name:
                    return member.name
            if self.cluster.name:
                return self.cluster.name
        return self.device.name or self.device.host_name

    def node_of(self, ups: Ups) -> str:
        """The member a UPS is attached to."""
        return ups.node or self.self_name


type EventListener = Callable[[Event], None]


class UpscoreCoordinator(DataUpdateCoordinator[UpscoreData]):
    """One cluster, through one of its nodes."""

    config_entry: UpscoreConfigEntry

    def __init__(self, hass: HomeAssistant, entry: UpscoreConfigEntry) -> None:
        """Talk to the node the entry names, with its token."""
        super().__init__(
            hass, LOGGER, config_entry=entry, name=DOMAIN, update_interval=SCAN_INTERVAL
        )
        self.client = UpscoreClient(
            async_get_clientsession(hass),
            build_url(entry.data[CONF_HOST], entry.data[CONF_PORT]),
            token=entry.data[CONF_TOKEN],
        )
        self.show_hosts: bool = entry.options.get(CONF_HOSTS, DEFAULT_HOSTS)
        self._last_event_id: str | None = None
        self._event_listeners: list[EventListener] = []
        self._commands: dict[str, list[Command]] = {}
        self._stream_task: asyncio.Task[None] | None = None
        # The registry IDs of the hub's and the nodes' devices, by identifier:
        # what a UPS's or host's device points to.
        self.device_ids: dict[str, str] = {}
        # The entities' names in English, for their IDs (entity.with_upscore_ids).
        self.entity_names: dict[str, str] = {}

    # ---- the minute's read ------------------------------------------------------------

    @override
    async def _async_update_data(self) -> UpscoreData:
        try:
            device = await self.client.get_device()
            try:
                cluster: ClusterStatus | None = await self.client.get_cluster()
            except UpscoreForbiddenError:
                cluster = None  # a token without system read: no members
            ups = await self.client.get_ups()
            hosts = await self._async_hosts(cluster) if self.show_hosts else {}
        except UpscoreAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="token_refused"
            ) from err
        except UpscoreError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        stream_up = self.data.stream_up if self.data is not None else False
        return UpscoreData(
            device=device,
            cluster=cluster,
            ups={u.id: u for u in ups},
            hosts=hosts,
            stream_up=stream_up,
        )

    async def _async_hosts(self, cluster: ClusterStatus | None) -> dict[str, Host]:
        """The hosts, each with its power from the member that reads it.

        One member reads each host's BMC (where its UPS is attached, or the
        leader): this node's view first, then each live member's for the
        power it alone has.
        """
        hosts = {h.id: h for h in await self.client.get_hosts()}
        if cluster is None or not cluster.running:
            return hosts
        for member in cluster.members:
            if member.is_self or not member.alive:
                continue
            if all(h.power is not None for h in hosts.values()):
                break
            try:
                theirs = await self.client.get_hosts(node=member.node_id)
            except UpscoreAuthenticationError:
                raise
            except UpscoreError as err:
                LOGGER.debug("Member %s did not give its hosts: %s", member.name, err)
                continue
            for host in theirs:
                mine = hosts.get(host.id)
                if mine is not None and host.reads_power and host.power is not None:
                    hosts[host.id] = replace(mine, power=host.power, reads_power=True)
        return hosts

    # ---- commands -----------------------------------------------------------------------

    def _relay_node(self, ups: Ups) -> str | None:
        """Where a UPS's command goes: its own node, through the relay."""
        return ups.node or None

    async def async_commands(self, ups_id: str) -> list[Command]:
        """The commands a UPS takes (read once)."""
        if ups_id in self._commands:
            return self._commands[ups_id]
        ups = self.data.ups.get(ups_id)
        if ups is None:
            return []
        try:
            commands = await self.client.get_commands(
                ups_id, node=self._relay_node(ups)
            )
        except UpscoreError as err:
            LOGGER.debug("No commands for %s: %s", ups_id, err)
            return []
        self._commands[ups_id] = commands
        return commands

    async def async_run_command(self, ups_id: str, command: str) -> None:
        """Run a command on a UPS; raises UpscoreError when it is refused."""
        ups = self.data.ups.get(ups_id)
        node = self._relay_node(ups) if ups is not None else None
        await self.client.run_command(ups_id, command, node=node)

    # ---- the event stream ---------------------------------------------------------------

    @callback
    def async_add_event_listener(self, listener: EventListener) -> CALLBACK_TYPE:
        """Call `listener` with every event; returns the call that stops it."""
        self._event_listeners.append(listener)

        @callback
        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._event_listeners.remove(listener)

        return remove

    @callback
    def async_start_stream(self) -> None:
        """Follow the event stream until the entry unloads."""
        self._stream_task = self.config_entry.async_create_background_task(
            self.hass, self._async_run_stream(), f"{DOMAIN} event stream"
        )

    async def _async_run_stream(self) -> None:
        backoff = STREAM_BACKOFF_MIN
        while True:
            try:
                async for message in self.client.stream(
                    last_event_id=self._last_event_id
                ):
                    if not self.data.stream_up:
                        LOGGER.debug("The event stream is up")
                        self.data.stream_up = True
                        backoff = STREAM_BACKOFF_MIN
                    self.async_handle_message(message)
                LOGGER.debug("The event stream ended")
            except UpscoreAuthenticationError:
                self._stream_down()
                self.config_entry.async_start_reauth(self.hass)
                return
            except UpscoreError as err:
                LOGGER.debug("The event stream failed: %s", err)
            self._stream_down()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, STREAM_BACKOFF_MAX)

    def _stream_down(self) -> None:
        if self.data is not None and self.data.stream_up:
            self.data.stream_up = False
            self.async_update_listeners()

    @callback
    def async_handle_message(self, message: SseMessage) -> None:
        """One message of the stream: the snapshot, a UPS, an event, a gap."""
        try:
            payload: Any = json.loads(message.data) if message.data else None
        except ValueError:
            LOGGER.debug("A stream message that is not JSON: %s", message.event)
            return
        try:
            if message.event == "status":
                self.data.ups = {u.id: u for u in ups_list(payload)}
                self.async_update_listeners()
            elif message.event == "ups":
                ups = Ups.from_dict(payload)
                self.data.ups[ups.id] = ups
                self.async_update_listeners()
            elif message.event == "gap":
                LOGGER.debug("The stream missed events: everything read again")
                self.config_entry.async_create_task(
                    self.hass, self.async_request_refresh()
                )
            elif message.event == "" and payload is not None:
                event = Event.from_dict(payload)
                if message.id is not None:
                    self._last_event_id = message.id
                self._fire(event)
        except UpscoreError as err:
            LOGGER.debug("A stream message the integration does not read: %s", err)

    def _fire(self, event: Event) -> None:
        self.hass.bus.async_fire(
            EVENT_UPSCORE,
            {
                "entry_id": self.config_entry.entry_id,
                "seq": event.seq,
                "type": event.type,
                "ups": event.ups,
                "node": event.node or self.data.self_name,
                "from": event.from_state,
                "to": event.to_state,
                "detail": dict(event.detail),
            },
        )
        for listener in list(self._event_listeners):
            listener(event)
