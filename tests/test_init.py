"""Setting the cluster up: devices, entities, the stream's messages, errors."""

from __future__ import annotations

import copy
from dataclasses import replace
import json
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.upscore import async_remove_config_entry_device
from custom_components.upscore.const import CONF_HOSTS, DOMAIN, EVENT_UPSCORE
from custom_components.upscore.coordinator import UpscoreData
from custom_components.upscore.entity import node_ids, ups_vendor
from custom_components.upscore.pyupscore import (
    ClusterStatus,
    SseMessage,
    Ups,
    UpscoreAuthenticationError,
    UpscoreConnectionError,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .common import (
    CLUSTER,
    NODE_A,
    NODE_B,
    UNIQUE_ID,
    UPS_DESK,
    UPS_DESK_JSON,
    UPS_RACK,
    UPS_RACK_JSON,
    URL,
    mock_cluster,
)


def _msg(event: str, data: Any, msg_id: str | None = None) -> SseMessage:
    return SseMessage(event, json.dumps(data) if data is not None else "", msg_id)


async def test_setup_devices(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    assert init_integration.state is ConfigEntryState.LOADED
    devices = dr.async_get(hass)
    hub = devices.async_get_device_by_identifier(
        (DOMAIN, UNIQUE_ID), init_integration.entry_id
    )
    assert hub is not None
    assert hub.model == "Cluster"
    node_a = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|node|rack-a"), init_integration.entry_id
    )
    node_b = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|node|rack-b"), init_integration.entry_id
    )
    assert node_a is not None
    assert node_b is not None
    assert (DOMAIN, f"{UNIQUE_ID}|node-id|{NODE_A}") in node_a.identifiers
    assert (DOMAIN, f"{UNIQUE_ID}|node-id|{NODE_B}") in node_b.identifiers
    assert node_a.via_device_id == hub.id
    assert node_b.sw_version == "0.12.1"
    rack = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|ups|{UPS_RACK}"), init_integration.entry_id
    )
    desk = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|ups|{UPS_DESK}"), init_integration.entry_id
    )
    assert rack is not None
    assert rack.via_device_id == node_a.id
    assert desk is not None
    assert desk.via_device_id == node_b.id
    assert rack.model == "OR1500LCDRT2U"
    assert rack.serial_number == "rack"
    assert rack.name == "OR1500LCDRT2U (rack-a)"
    assert rack.manufacturer == "CyberPower"  # by its USB vendor ID: it says "CPS"
    host = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|host|server-a"), init_integration.entry_id
    )
    assert host is not None
    assert host.via_device_id == hub.id


async def test_entities(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    assert hass.states.get("sensor.or1500lcdrt2u_rack_a_charge").state == "100"
    assert hass.states.get("sensor.or1500lcdrt2u_rack_a_state").state == "on_mains"
    power = hass.states.get("sensor.or1500lcdrt2u_rack_a_power")
    assert power.state == "459"
    assert power.attributes["estimated"] is True
    assert (
        "estimated"
        not in hass.states.get("sensor.cp1500pfclcda_rack_b_power").attributes
    )
    temp = hass.states.get("sensor.or1500lcdrt2u_rack_a_temperature")
    assert float(temp.state) == pytest.approx(28.0)  # kelvin, shown in Celsius
    assert (
        hass.states.get("sensor.cp1500pfclcda_rack_b_input_voltage") is None
    )  # not reported
    assert hass.states.get("binary_sensor.or1500lcdrt2u_rack_a_mains").state == STATE_ON
    assert (
        hass.states.get("binary_sensor.cp1500pfclcda_rack_b_charging").state == STATE_ON
    )
    assert hass.states.get("binary_sensor.cp1500pfclcda_rack_b_low_battery") is None
    # the host's power from the member that reads it; its state from this node
    assert hass.states.get("sensor.server_a_power").state == "199"
    assert hass.states.get("binary_sensor.server_a_power_state").state == STATE_ON
    # the commands each UPS takes: all on rack, the quick test alone on desk
    assert hass.states.get("button.or1500lcdrt2u_rack_a_quick_self_test") is not None
    assert hass.states.get("button.cp1500pfclcda_rack_b_quick_self_test") is not None
    assert hass.states.get("button.cp1500pfclcda_rack_b_silence_this_alarm") is None
    assert hass.states.get("switch.or1500lcdrt2u_rack_a_beeper").state == STATE_ON
    assert hass.states.get("switch.cp1500pfclcda_rack_b_beeper") is None
    entities = er.async_get(hass)
    deep = entities.async_get("button.or1500lcdrt2u_rack_a_deep_self_test")
    assert deep is not None
    assert deep.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_stream_messages(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    coordinator = init_integration.runtime_data
    events = async_capture_events(hass, EVENT_UPSCORE)
    # a UPS's state as it changes
    on_battery = json.loads(json.dumps(UPS_RACK_JSON))
    on_battery["state"] = "on battery"
    on_battery["flags"]["on_battery"] = True
    on_battery["values"]["charge"]["value"] = 97
    coordinator.async_handle_message(_msg("ups", on_battery))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.or1500lcdrt2u_rack_a_state").state == "on_battery"
    assert hass.states.get("sensor.or1500lcdrt2u_rack_a_charge").state == "97"
    assert (
        hass.states.get("binary_sensor.or1500lcdrt2u_rack_a_mains").state == STATE_OFF
    )
    # an event: on the bus and on the UPS's event entity
    coordinator.async_handle_message(
        _msg(
            "",
            {
                "seq": 12,
                "type": "power.lost",
                "ups": UPS_RACK,
                "from": "online",
                "to": "on_battery",
                "detail": {},
            },
            "12",
        )
    )
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["type"] == "power.lost"
    assert events[0].data["node"] == "rack-a"
    state = hass.states.get("event.or1500lcdrt2u_rack_a_events")
    assert state.attributes["event_type"] == "power_lost"
    assert state.attributes["seq"] == 12
    assert state.attributes["to"] == "on_battery"
    assert coordinator._last_event_id == "12"
    # another UPS's event, and one no entity takes: only the bus
    coordinator.async_handle_message(
        _msg("", {"seq": 13, "type": "rule.notify", "ups": UPS_DESK, "node": "rack-b"})
    )
    await hass.async_block_till_done()
    assert len(events) == 2
    assert events[1].data["node"] == "rack-b"
    assert hass.states.get("event.cp1500pfclcda_rack_b_events").state == STATE_UNKNOWN
    # a desk unplugged on its node: unavailable; the snapshot brings it back
    gone = dict(UPS_DESK_JSON, conn="absent")
    coordinator.async_handle_message(_msg("ups", gone))
    await hass.async_block_till_done()
    assert (
        hass.states.get("sensor.cp1500pfclcda_rack_b_charge").state == STATE_UNAVAILABLE
    )
    assert (
        hass.states.get("binary_sensor.cp1500pfclcda_rack_b_connection").state
        == STATE_OFF
    )
    coordinator.async_handle_message(
        _msg("status", {"api": 1, "ups": [UPS_RACK_JSON, UPS_DESK_JSON]})
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.cp1500pfclcda_rack_b_charge").state == "98"
    # what the integration does not read is left alone
    coordinator.async_handle_message(SseMessage("ups", "{not json", None))
    coordinator.async_handle_message(_msg("ups", {"no": "id"}))
    coordinator.async_handle_message(_msg("whatever", {"x": 1}))
    coordinator.async_handle_message(_msg("", None))
    assert len(events) == 2


async def test_new_ups_appears(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    coordinator = init_integration.runtime_data
    mock_api.get(
        f"{URL}/api/peer?node=rack-c&path=/api/ups/051d-0002-apc/commands",
        json={"api": 1, "commands": []},
    )
    third = dict(UPS_DESK_JSON, id="051d-0002-apc", node="rack-c", product="Back-UPS")
    coordinator.async_handle_message(_msg("ups", third))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.back_ups_rack_c_charge").state == "98"
    node_c = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|node|rack-c"), init_integration.entry_id
    )
    assert node_c is not None


def _renamed(coordinator: Any, name: str) -> None:
    """The cluster as it is once rack-b is called `name`: its member, its UPS."""
    cluster = copy.deepcopy(CLUSTER)
    cluster["members"][1]["name"] = name
    data = coordinator.data
    coordinator.async_set_updated_data(
        UpscoreData(
            device=data.device,
            cluster=ClusterStatus.from_dict(cluster),
            ups={
                UPS_RACK: data.ups[UPS_RACK],
                UPS_DESK: Ups.from_dict(dict(UPS_DESK_JSON, node=name)),
            },
            hosts=data.hosts,
        )
    )


async def test_node_renamed(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A member renamed keeps its device; its UPS's device takes the name."""
    devices = dr.async_get(hass)
    entry_id = init_integration.entry_id
    node_b = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|node|rack-b"), entry_id
    )
    _renamed(init_integration.runtime_data, "rack-z")
    await hass.async_block_till_done()
    renamed = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|node|rack-z"), entry_id
    )
    assert renamed is not None
    assert renamed.id == node_b.id
    assert renamed.name == "rack-z"
    assert (
        devices.async_get_device_by_identifier(
            (DOMAIN, f"{UNIQUE_ID}|node|rack-b"), entry_id
        )
        is None
    )
    desk = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|ups|{UPS_DESK}"), entry_id
    )
    assert desk.name == "CP1500PFCLCDa (rack-z)"
    assert desk.via_device_id == node_b.id
    # its entities keep their IDs; their names follow the device's
    state = hass.states.get("sensor.cp1500pfclcda_rack_b_charge")
    assert state.attributes["friendly_name"] == "CP1500PFCLCDa (rack-z) Charge"


async def test_node_renamed_onto_a_device(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A device by the new name already (an older release made it): it takes
    the node's ID, and the old one is left for people to remove."""
    devices = dr.async_get(hass)
    entry_id = init_integration.entry_id
    node_b = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|node|rack-b"), entry_id
    )
    made = devices.async_get_or_create(
        config_entry_id=entry_id, identifiers={(DOMAIN, f"{UNIQUE_ID}|node|rack-z")}
    )
    _renamed(init_integration.runtime_data, "rack-z")
    await hass.async_block_till_done()
    made = devices.async_get(made.id)
    assert (DOMAIN, f"{UNIQUE_ID}|node-id|{NODE_B}") in made.identifiers
    old = devices.async_get(node_b.id)
    assert old.identifiers == {(DOMAIN, f"{UNIQUE_ID}|node|rack-b")}
    desk = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|ups|{UPS_DESK}"), entry_id
    )
    assert desk.via_device_id == made.id
    assert await async_remove_config_entry_device(hass, init_integration, old)
    assert not await async_remove_config_entry_device(hass, init_integration, made)


async def test_gap_reads_again(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    before = mock_api.call_count
    init_integration.runtime_data.async_handle_message(
        _msg("gap", {"from": 1, "to": 9})
    )
    await hass.async_block_till_done()
    assert mock_api.call_count > before


async def test_button_and_switch(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    await async_setup_component(hass, "button", {})
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.or1500lcdrt2u_rack_a_quick_self_test"},
        blocking=True,
    )
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.or1500lcdrt2u_rack_a_beeper"},
        blocking=True,
    )
    posts = [c for c in mock_api.mock_calls if c[0] == "POST"]
    assert [json.loads(c[2])["command"] for c in posts] == ["quick_test", "beeper_off"]


async def test_command_refused(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    mock_api.clear_requests()
    mock_api.post(
        f"{URL}/api/ups/{UPS_RACK}/commands",
        status=409,
        json={"error": "This node runs with --read-only."},
    )
    with pytest.raises(HomeAssistantError, match="read-only"):
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.or1500lcdrt2u_rack_a_quick_self_test"},
            blocking=True,
        )
    mock_api.clear_requests()
    mock_api.post(f"{URL}/api/ups/{UPS_RACK}/commands", exc=TimeoutError())
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.or1500lcdrt2u_rack_a_beeper"},
            blocking=True,
        )


async def test_refresh_errors(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    coordinator = init_integration.runtime_data
    mock_api.clear_requests()
    mock_api.get(f"{URL}/api/device", exc=TimeoutError())
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert not coordinator.last_update_success
    assert (
        hass.states.get("sensor.or1500lcdrt2u_rack_a_charge").state == STATE_UNAVAILABLE
    )
    mock_api.clear_requests()
    mock_api.get(f"{URL}/api/device", status=401, json={"error": "Who?"})
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)


async def test_setup_retry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    aioclient_mock.get(f"{URL}/api/device", exc=TimeoutError())
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_no_system_read(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    no_stream: Any,
) -> None:
    aioclient_mock.get(f"{URL}/api/cluster", status=403, json={"error": "No."})
    mock_cluster(aioclient_mock)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    data = mock_config_entry.runtime_data.data
    assert data.cluster is None
    assert data.self_name == "rack-a"
    assert data.hosts["server-a"].power is None  # no members to ask


async def test_stream_task(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    """The real stream loop: messages in, a failure and a retry, then reauth."""
    calls: list[str | None] = []

    async def fake_stream(*, last_event_id: str | None = None) -> Any:
        calls.append(last_event_id)
        if len(calls) == 1:
            yield _msg("status", {"api": 1, "ups": [UPS_RACK_JSON, UPS_DESK_JSON]})
            yield _msg("", {"seq": 3, "type": "power.blip", "ups": UPS_RACK}, "3")
            raise UpscoreConnectionError("dropped")
        raise UpscoreAuthenticationError(401, "Who?")

    mock_config_entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.upscore.coordinator.UpscoreClient.stream",
            side_effect=fake_stream,
        ),
        patch("custom_components.upscore.coordinator.STREAM_BACKOFF_MIN", 0),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert calls == [None, "3"]  # resumed from the last event
    assert not mock_config_entry.runtime_data.data.stream_up
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)


async def test_unload_and_remove_device(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    devices = dr.async_get(hass)
    rack = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|ups|{UPS_RACK}"), init_integration.entry_id
    )
    stale = devices.async_get_or_create(
        config_entry_id=init_integration.entry_id,
        identifiers={(DOMAIN, f"{UNIQUE_ID}|ups|gone")},
    )
    assert not await async_remove_config_entry_device(hass, init_integration, rack)
    assert await async_remove_config_entry_device(hass, init_integration, stale)
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    assert init_integration.state is ConfigEntryState.NOT_LOADED


def test_node_ids(init_integration: MockConfigEntry) -> None:
    """Each member's ID; out of a cluster, this node's alone; no read, none."""
    data = init_integration.runtime_data.data
    assert node_ids(data) == {"rack-a": NODE_A, "rack-b": NODE_B}
    alone = copy.deepcopy(CLUSTER)
    alone["running"] = False
    assert node_ids(replace(data, cluster=ClusterStatus.from_dict(alone))) == {
        "rack-a": NODE_A
    }
    assert node_ids(replace(data, cluster=None)) == {}


def test_vendor() -> None:
    """The node's brand first, else by the USB vendor ID, else what the UPS says."""
    assert ups_vendor(Ups.from_dict(dict(UPS_DESK_JSON, vendor="APC"))) == "APC"
    assert ups_vendor(Ups.from_dict(UPS_DESK_JSON)) == "CyberPower"  # 0764
    odd = dict(UPS_DESK_JSON, vendor_id="ffff", manufacturer="Acme")
    assert ups_vendor(Ups.from_dict(odd)) == "Acme"
    assert ups_vendor(Ups.from_dict(dict(odd, manufacturer=""))) is None


async def test_hosts_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
    no_stream: Any,
) -> None:
    """Off (the default): no host entities, no host reads, old host devices gone."""
    devices = dr.async_get(hass)
    mock_config_entry.add_to_hass(hass)
    old = devices.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{UNIQUE_ID}|host|server-a")},
    )
    hass.config_entries.async_update_entry(mock_config_entry, options={})
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.server_a_power") is None
    assert devices.async_get(old.id) is None
    assert not any("/api/hosts" in str(c[1]) for c in mock_api.mock_calls)
    assert mock_config_entry.runtime_data.data.hosts == {}
    # turned on: the entry is set up again, with the hosts
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_HOSTS: True}
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.server_a_power").state == "199"
