"""Setting the cluster up: devices, entities, the stream's messages, errors."""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import UTC, datetime
import json
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.upscore import async_remove_config_entry_device
from custom_components.upscore.battery_issues import why
from custom_components.upscore.const import CONF_HOSTS, DOMAIN, EVENT_UPSCORE
from custom_components.upscore.coordinator import UpscoreData
from custom_components.upscore.entity import ups_id_part, ups_vendor
from custom_components.upscore.pyupscore import (
    BatteryHealth,
    ClusterStatus,
    SseMessage,
    Ups,
    UpscoreAuthenticationError,
    UpscoreConnectionError,
)
from custom_components.upscore.sensor import (
    UpsBatteryHealthSensor,
    UpsLearnedRuntimeSensor,
    UpsNodeSensor,
    UpsStateSensor,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from .common import (
    CLUSTER,
    NODE_A,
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
    """The hub (a service) and a device per UPS under it; no device per node."""
    assert init_integration.state is ConfigEntryState.LOADED
    devices = dr.async_get(hass)
    hub = devices.async_get_device_by_identifier(
        (DOMAIN, UNIQUE_ID), init_integration.entry_id
    )
    assert hub is not None
    assert hub.model == "Cluster"
    assert hub.entry_type is dr.DeviceEntryType.SERVICE
    mine = dr.async_entries_for_config_entry(devices, init_integration.entry_id)
    assert not any("|node" in i[1] for d in mine for i in d.identifiers)
    rack = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|ups|{UPS_RACK}"), init_integration.entry_id
    )
    desk = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|ups|{UPS_DESK}"), init_integration.entry_id
    )
    assert rack is not None
    assert rack.via_device_id == hub.id
    assert desk is not None
    assert desk.via_device_id == hub.id
    assert desk.name == "CP1500PFCLCDa (rack-b)"
    assert rack.model == "OR1500LCDRT2U"
    assert rack.serial_number == "rack"
    assert rack.name == "OR1500LCDRT2U (rack-a)"
    assert rack.manufacturer == "CyberPower"  # by its USB vendor ID: it says "CPS"
    host = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|host|server-a"), init_integration.entry_id
    )
    assert host is not None
    assert host.via_device_id == hub.id


async def test_node_devices_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
    no_stream: Any,
) -> None:
    """A node's device from before 0.2.0 goes; its UPS's moves under the hub."""
    devices = dr.async_get(hass)
    mock_config_entry.add_to_hass(hass)
    node = devices.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={
            (DOMAIN, f"{UNIQUE_ID}|node|rack-a"),
            (DOMAIN, f"{UNIQUE_ID}|node-id|{NODE_A}"),
        },
    )
    rack = devices.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{UNIQUE_ID}|ups|{UPS_RACK}")},
        via_device_id=node.id,
    )
    assert rack.via_device_id == node.id
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert devices.async_get(node.id) is None
    hub = devices.async_get_device_by_identifier(
        (DOMAIN, UNIQUE_ID), mock_config_entry.entry_id
    )
    assert devices.async_get(rack.id).via_device_id == hub.id


async def test_entities(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    assert hass.states.get("sensor.upscore_rack_a_or1500lcdrt2u_charge").state == "100"
    assert (
        hass.states.get("sensor.upscore_rack_a_or1500lcdrt2u_state").state == "on_mains"
    )
    power = hass.states.get("sensor.upscore_rack_a_or1500lcdrt2u_power")
    assert power.state == "459"
    assert power.attributes["estimated"] is True
    assert (
        "estimated"
        not in hass.states.get("sensor.upscore_rack_b_cp1500pfclcda_power").attributes
    )
    temp = hass.states.get("sensor.upscore_rack_a_or1500lcdrt2u_temperature")
    assert float(temp.state) == pytest.approx(28.0)  # kelvin, shown in Celsius
    assert (
        hass.states.get("sensor.upscore_rack_b_cp1500pfclcda_input_voltage") is None
    )  # not reported
    assert (
        hass.states.get("binary_sensor.upscore_rack_a_or1500lcdrt2u_mains").state
        == STATE_ON
    )
    assert (
        hass.states.get("binary_sensor.upscore_rack_b_cp1500pfclcda_charging").state
        == STATE_ON
    )
    assert (
        hass.states.get("binary_sensor.upscore_rack_b_cp1500pfclcda_low_battery")
        is None
    )
    # the host's power from the member that reads it; its state from this node
    assert hass.states.get("sensor.upscore_server_a_power").state == "199"
    assert (
        hass.states.get("binary_sensor.upscore_server_a_power_state").state == STATE_ON
    )
    # the commands each UPS takes: all on rack, the quick test alone on desk
    assert (
        hass.states.get("button.upscore_rack_a_or1500lcdrt2u_quick_self_test")
        is not None
    )
    assert (
        hass.states.get("button.upscore_rack_b_cp1500pfclcda_quick_self_test")
        is not None
    )
    assert (
        hass.states.get("button.upscore_rack_b_cp1500pfclcda_silence_this_alarm")
        is None
    )
    assert (
        hass.states.get("switch.upscore_rack_a_or1500lcdrt2u_beeper").state == STATE_ON
    )
    assert hass.states.get("switch.upscore_rack_b_cp1500pfclcda_beeper") is None
    entities = er.async_get(hass)
    deep = entities.async_get("button.upscore_rack_a_or1500lcdrt2u_deep_self_test")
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
    assert (
        hass.states.get("sensor.upscore_rack_a_or1500lcdrt2u_state").state
        == "on_battery"
    )
    assert hass.states.get("sensor.upscore_rack_a_or1500lcdrt2u_charge").state == "97"
    assert (
        hass.states.get("binary_sensor.upscore_rack_a_or1500lcdrt2u_mains").state
        == STATE_OFF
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
    state = hass.states.get("event.upscore_rack_a_or1500lcdrt2u_events")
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
    assert (
        hass.states.get("event.upscore_rack_b_cp1500pfclcda_events").state
        == STATE_UNKNOWN
    )
    # a desk unplugged on its node: unavailable; the snapshot brings it back
    gone = dict(UPS_DESK_JSON, conn="absent")
    coordinator.async_handle_message(_msg("ups", gone))
    await hass.async_block_till_done()
    assert (
        hass.states.get("sensor.upscore_rack_b_cp1500pfclcda_charge").state
        == STATE_UNAVAILABLE
    )
    assert (
        hass.states.get("binary_sensor.upscore_rack_b_cp1500pfclcda_connection").state
        == STATE_OFF
    )
    coordinator.async_handle_message(
        _msg("status", {"api": 1, "ups": [UPS_RACK_JSON, UPS_DESK_JSON]})
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.upscore_rack_b_cp1500pfclcda_charge").state == "98"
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
    assert hass.states.get("sensor.upscore_rack_c_back_ups_charge").state == "98"
    assert hass.states.get("sensor.upscore_rack_c_back_ups_node").state == "rack-c"
    assert hass.states.get("sensor.upscore_home_power_upses").state == "3"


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
    """A node renamed: its UPS's device takes the name, under the hub still."""
    devices = dr.async_get(hass)
    entry_id = init_integration.entry_id
    _renamed(init_integration.runtime_data, "rack-z")
    await hass.async_block_till_done()
    desk = devices.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}|ups|{UPS_DESK}"), entry_id
    )
    hub = devices.async_get_device_by_identifier((DOMAIN, UNIQUE_ID), entry_id)
    assert desk.name == "CP1500PFCLCDa (rack-z)"
    assert desk.via_device_id == hub.id
    # its entities keep their IDs; their names follow the device's
    state = hass.states.get("sensor.upscore_rack_b_cp1500pfclcda_charge")
    assert state.attributes["friendly_name"] == "CP1500PFCLCDa (rack-z) Charge"
    assert hass.states.get("sensor.upscore_rack_b_cp1500pfclcda_node").state == "rack-z"
    assert hass.states.get("sensor.upscore_home_power_leader").state == "rack-a"


async def test_cluster_entities(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The hub's figures: UPSes, those on battery, members, leader, settings."""
    coordinator = init_integration.runtime_data
    assert hass.states.get("sensor.upscore_home_power_upses").state == "2"
    assert hass.states.get("sensor.upscore_home_power_upses_on_battery").state == "0"
    assert hass.states.get("sensor.upscore_home_power_members_alive").state == "2"
    assert hass.states.get("sensor.upscore_home_power_members").state == "2"
    assert hass.states.get("sensor.upscore_home_power_leader").state == "rack-a"
    settings = hass.states.get("binary_sensor.upscore_home_power_shared_settings")
    assert settings.state == STATE_OFF
    assert "members" not in settings.attributes
    # a UPS on battery, another unplugged: one on battery, one UPS
    on_battery = json.loads(json.dumps(UPS_RACK_JSON))
    on_battery["flags"]["on_battery"] = True
    coordinator.async_handle_message(_msg("ups", on_battery))
    coordinator.async_handle_message(_msg("ups", dict(UPS_DESK_JSON, conn="absent")))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.upscore_home_power_upses_on_battery").state == "1"
    assert hass.states.get("sensor.upscore_home_power_upses").state == "1"
    # a member that diverged, one gone dead: settings a problem, one alive
    cluster = copy.deepcopy(CLUSTER)
    cluster["members"][1]["config"] = "diverged"
    data = coordinator.data
    coordinator.async_set_updated_data(
        replace(data, cluster=ClusterStatus.from_dict(cluster))
    )
    await hass.async_block_till_done()
    settings = hass.states.get("binary_sensor.upscore_home_power_shared_settings")
    assert settings.state == STATE_ON
    assert settings.attributes["members"] == ["rack-b"]
    cluster["members"][1]["state"] = "dead"
    coordinator.async_set_updated_data(
        replace(data, cluster=ClusterStatus.from_dict(cluster))
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.upscore_home_power_members_alive").state == "1"
    assert hass.states.get("sensor.upscore_home_power_members").state == "2"
    assert (
        hass.states.get("binary_sensor.upscore_home_power_shared_settings").state
        == STATE_OFF
    )
    # no cluster: the members mean nothing, the UPSes still count
    alone = copy.deepcopy(CLUSTER)
    alone["running"] = False
    coordinator.async_set_updated_data(
        replace(data, cluster=ClusterStatus.from_dict(alone))
    )
    await hass.async_block_till_done()
    for entity_id in (
        "sensor.upscore_home_power_members_alive",
        "sensor.upscore_home_power_members",
        "sensor.upscore_home_power_leader",
        "binary_sensor.upscore_home_power_shared_settings",
    ):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE, entity_id
    assert hass.states.get("sensor.upscore_home_power_upses").state == "1"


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
        {"entity_id": "button.upscore_rack_a_or1500lcdrt2u_quick_self_test"},
        blocking=True,
    )
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.upscore_rack_a_or1500lcdrt2u_beeper"},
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
            {"entity_id": "button.upscore_rack_a_or1500lcdrt2u_quick_self_test"},
            blocking=True,
        )
    mock_api.clear_requests()
    mock_api.post(f"{URL}/api/ups/{UPS_RACK}/commands", exc=TimeoutError())
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.upscore_rack_a_or1500lcdrt2u_beeper"},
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
        hass.states.get("sensor.upscore_rack_a_or1500lcdrt2u_charge").state
        == STATE_UNAVAILABLE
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


async def test_ups_gone_values(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A UPS no longer listed: its state and node are not known."""
    coordinator = init_integration.runtime_data
    state = UpsStateSensor(coordinator, UPS_RACK)
    node = UpsNodeSensor(coordinator, UPS_RACK)
    battery = UpsBatteryHealthSensor(coordinator, UPS_RACK)
    learned = UpsLearnedRuntimeSensor(coordinator, UPS_RACK)
    assert node.available
    coordinator.data.ups.pop(UPS_RACK)
    assert state.native_value is None
    assert node.native_value is None
    assert not node.available
    assert battery.native_value is None
    assert battery.extra_state_attributes is None
    assert learned.native_value is None
    assert learned.extra_state_attributes is None


async def test_entity_ids(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
    no_stream: Any,
) -> None:
    """New entities: `upscore_`, the device, the English name. Known ones: kept."""
    entities = er.async_get(hass)
    mock_config_entry.add_to_hass(hass)
    kept = entities.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{UNIQUE_ID}|ups|{UPS_RACK}|charge",
        config_entry=mock_config_entry,
        suggested_object_id="rack_charge",
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(kept.entity_id).state == "100"
    assert kept.entity_id == "sensor.rack_charge"
    for entity_id in (
        "sensor.upscore_rack_a_or1500lcdrt2u_power",  # active_w: "Power"
        "binary_sensor.upscore_rack_a_or1500lcdrt2u_self_test",
        "event.upscore_rack_a_or1500lcdrt2u_events",
        "sensor.upscore_home_power_upses_on_battery",
        "binary_sensor.upscore_server_a_power_state",
    ):
        assert hass.states.get(entity_id) is not None, entity_id


def test_ups_id_part(init_integration: MockConfigEntry) -> None:
    """Node, then model; a second UPS of that model on the node is numbered."""
    data = init_integration.runtime_data.data
    assert ups_id_part(data, data.ups[UPS_RACK]) == "rack-a OR1500LCDRT2U"
    twin = Ups.from_dict(dict(UPS_RACK_JSON, id="0764-0601-zzz"))
    with_twin = replace(data, ups={**data.ups, twin.id: twin})
    assert ups_id_part(with_twin, data.ups[UPS_RACK]) == "rack-a OR1500LCDRT2U"
    assert ups_id_part(with_twin, twin) == "rack-a OR1500LCDRT2U 2"


async def test_battery_health(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The verdict as a sensor (its node 0.15.0 or later), and a repair while
    it is watch or replace, saying why; gone when it is good again."""
    coordinator = init_integration.runtime_data
    issues = ir.async_get(hass)
    desk_issue = f"battery_{init_integration.entry_id}_{UPS_DESK}"
    state = hass.states.get("sensor.upscore_rack_a_or1500lcdrt2u_battery_health")
    assert state.state == "good"
    assert state.attributes["reasons"] == []
    assert state.attributes["wear_pct"] == -3
    assert state.attributes["replaced_at"] is None
    assert state.attributes["options"] == ["unknown", "good", "watch", "replace"]
    # an older node: no verdict, no sensor, no repair
    assert hass.states.get("sensor.upscore_rack_b_cp1500pfclcda_battery_health") is None
    assert issues.async_get_issue(DOMAIN, desk_issue) is None
    # its node upgraded: the sensor appears; a self-test's warning: watch
    watch = {"verdict": "watch", "reasons": ["self_test_warning"], "wear_pct": None}
    coordinator.async_handle_message(
        _msg("ups", dict(UPS_DESK_JSON, battery_health=watch))
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.upscore_rack_b_cp1500pfclcda_battery_health")
    assert state.state == "watch"
    issue = issues.async_get_issue(DOMAIN, desk_issue)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "battery_watch"
    assert issue.translation_placeholders == {
        "ups": "CP1500PFCLCDa (rack-b)",
        "why": "its last self-test ended with a warning",
    }
    # worse: replace, with the wear too
    replace = {
        "verdict": "replace",
        "reasons": ["ups_says_replace", "wear"],
        "wear_pct": -24.4,
    }
    coordinator.async_handle_message(
        _msg("ups", dict(UPS_DESK_JSON, battery_health=replace))
    )
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, desk_issue)
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.translation_key == "battery_replace"
    assert issue.translation_placeholders["why"] == (
        "the UPS asks for a new battery; a full charge gives 24 % less energy "
        "than in the first outages measured"
    )
    # the same again: the issue is left as it is
    coordinator.async_handle_message(
        _msg("ups", dict(UPS_DESK_JSON, battery_health=replace))
    )
    await hass.async_block_till_done()
    # a new battery marked fitted (UPS Core 0.17.0): when, as an attribute
    fitted = dict(watch, replaced_at=1764547200.5)
    coordinator.async_handle_message(
        _msg("ups", dict(UPS_DESK_JSON, battery_health=fitted))
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.upscore_rack_b_cp1500pfclcda_battery_health")
    assert state.attributes["replaced_at"] == datetime(
        2025, 12, 1, 0, 0, 0, 500000, UTC
    )
    # an unknown verdict from a newer node reads as unknown; a new battery: good
    odd = {"verdict": "sparkling", "reasons": "not a list"}
    coordinator.async_handle_message(
        _msg("ups", dict(UPS_DESK_JSON, battery_health=odd))
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.upscore_rack_b_cp1500pfclcda_battery_health")
    assert state.state == "unknown"
    assert state.attributes["reasons"] == []
    assert issues.async_get_issue(DOMAIN, desk_issue) is None
    # raised again, then the entry removed: its repairs go with it
    coordinator.async_handle_message(
        _msg("ups", dict(UPS_DESK_JSON, battery_health=watch))
    )
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, desk_issue) is not None
    ir.async_create_issue(  # another entry's: left alone
        hass,
        DOMAIN,
        "battery_other_x",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="battery_watch",
    )
    assert await hass.config_entries.async_remove(init_integration.entry_id)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, desk_issue) is None
    assert issues.async_get_issue(DOMAIN, "battery_other_x") is not None


async def test_learned_runtime(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The runtime learned from the battery (its node 0.16.0 or later), in
    minutes, with the discharge it came from; unknown until one is learned."""
    coordinator = init_integration.runtime_data
    state = hass.states.get("sensor.upscore_rack_a_or1500lcdrt2u_learned_runtime")
    assert float(state.state) == 42  # 2520 s
    assert state.attributes["unit_of_measurement"] == "min"
    assert state.attributes["self_test"] is True
    assert state.attributes["learned_at"] == datetime(2025, 12, 1, 0, 0, 0, 500000, UTC)
    assert state.attributes["load_w"] == 31.7
    # an older node: no sensor
    desk = "sensor.upscore_rack_b_cp1500pfclcda_learned_runtime"
    assert hass.states.get(desk) is None
    # its node upgraded, nothing learned yet: the sensor, unknown
    coordinator.async_handle_message(
        _msg("ups", dict(UPS_DESK_JSON, runtime_learned=None))
    )
    await hass.async_block_till_done()
    assert hass.states.get(desk).state == STATE_UNKNOWN
    # learned, but the load not known now; the node's clock not set then
    later = {"s": None, "outage": 2, "self_test": False, "start": None, "load_w": 55}
    coordinator.async_handle_message(
        _msg("ups", dict(UPS_DESK_JSON, runtime_learned=later))
    )
    await hass.async_block_till_done()
    state = hass.states.get(desk)
    assert state.state == STATE_UNKNOWN
    assert state.attributes["self_test"] is False
    assert state.attributes["learned_at"] is None
    # what is not a learned runtime is none
    assert Ups.from_dict(dict(UPS_DESK_JSON, runtime_learned={"s": 5})).learned is None
    assert Ups.from_dict(dict(UPS_DESK_JSON, runtime_learned=[1])).learned is None


def test_why() -> None:
    """The reasons in words; none it knows: the verdict alone."""
    assert why(BatteryHealth("watch", ("wear",), -12.0)) == (
        "a full charge gives 12 % less energy than in the first outages measured"
    )
    assert why(BatteryHealth("watch", ("wear",), None)) == "UPS Core's verdict"
    assert why(BatteryHealth("replace", ("self_test_failed",))) == (
        "its last self-test failed"
    )
    assert why(BatteryHealth("replace", ("no_battery",))) == (  # UPS Core 0.17.0
        "the UPS reports no battery connected"
    )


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
    assert hass.states.get("sensor.upscore_server_a_power") is None
    assert devices.async_get(old.id) is None
    assert not any("/api/hosts" in str(c[1]) for c in mock_api.mock_calls)
    assert mock_config_entry.runtime_data.data.hosts == {}
    # turned on: the entry is set up again, with the hosts
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_HOSTS: True}
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.upscore_server_a_power").state == "199"
