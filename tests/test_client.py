"""The vendored client: the stream's parser, the models, the calls and their errors."""

from __future__ import annotations

from typing import Any

import aiohttp
import pytest
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.upscore.pyupscore import (
    ClusterStatus,
    Event,
    SseParser,
    Ups,
    UpscoreAuthenticationError,
    UpscoreBadRequestError,
    UpscoreClient,
    UpscoreConflictError,
    UpscoreConnectionError,
    UpscoreForbiddenError,
    UpscoreHostNotAllowedError,
    UpscoreInvalidResponseError,
    UpscoreNotFoundError,
    UpscoreRateLimitedError,
    UpscoreResponseError,
    UpscoreUnavailableError,
    build_url,
)
from custom_components.upscore.pyupscore.models import Host, command_list, host_list
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .common import (
    CLUSTER,
    HOSTS_B,
    NEW_TOKEN,
    NODE_B,
    TOKEN,
    UPS_DESK_JSON,
    UPS_RACK,
    UPS_RACK_JSON,
    URL,
)


def test_build_url() -> None:
    assert build_url("192.0.2.10") == "http://192.0.2.10:8551/"
    assert build_url(" ups.example.org/ ", 8000) == "http://ups.example.org:8000/"
    assert build_url("2001:db8::1") == "http://[2001:db8::1]:8551/"
    assert build_url("[2001:db8::1]") == "http://[2001:db8::1]:8551/"


def test_sse_parser() -> None:
    p = SseParser()
    lines = [
        ": upscore 0.12.2",
        "retry: 3000",
        "",
        "event: status",
        'data: {"api":1,"ups":[]}',
        "",
        "id: 42",
        'data: {"seq":42',
        'data: ,"type":"power.lost"}',
        "",
        ": hb",
        "",
        "event: gap",
        "data:{}",
        "",
    ]
    out = [m for line in lines if (m := p.feed(line)) is not None]
    assert p.retry_ms == 3000
    assert [(m.event, m.id) for m in out] == [
        ("status", None),
        ("", "42"),
        ("gap", None),
    ]
    assert out[1].data == '{"seq":42\n,"type":"power.lost"}'
    assert out[2].data == "{}"
    # an empty line between messages is nothing; an unknown field is ignored
    assert p.feed("") is None
    assert p.feed("foo: bar") is None
    assert p.feed("id: 9") is None
    assert p.feed("") is None  # an id alone is no message


def test_models() -> None:
    ups = Ups.from_dict(UPS_RACK_JSON)
    assert ups.id == UPS_RACK
    assert ups.node == ""
    assert ups.node_up
    assert ups.value("charge") == 100
    assert ups.value("nothing") is None
    assert ups.values["active_w"].derived
    assert not ups.values["charge"].derived
    desk = Ups.from_dict(UPS_DESK_JSON)
    assert desk.node == "rack-b"
    # the model: the node's (0.13.3), else the product without APC's firmware
    assert ups.model == "OR1500LCDRT2U"
    apc = "Back-UPS XS 1500G FW:866.L8 .D USB FW:L8"
    assert Ups.from_dict(dict(UPS_DESK_JSON, product=apc)).model == "Back-UPS XS 1500G"
    assert (
        Ups.from_dict(dict(UPS_DESK_JSON, product=apc, model="BX1500G")).model
        == "BX1500G"
    )
    # odd members are left out, not refused
    odd = Ups.from_dict(
        {
            "id": "x",
            "flags": {"a": 1, "b": True},
            "values": {"c": 5, "d": {"value": "x"}},
        }
    )
    assert odd.flags == {"b": True}
    assert odd.values == {}
    assert Ups.from_dict({"id": "x", "flags": [], "values": []}).flags == {}
    with pytest.raises(UpscoreInvalidResponseError):
        Ups.from_dict({"product": "no id"})
    with pytest.raises(UpscoreInvalidResponseError):
        Ups.from_dict([])
    event = Event.from_dict(
        {
            "seq": 3,
            "type": "power.lost",
            "ups": UPS_RACK,
            "ts_unix": 1800000000,
            "from": "online",
            "to": "on_battery",
            "detail": {"x": 1},
        }
    )
    assert event.from_state == "online"
    assert event.node == ""
    assert Event.from_dict({"seq": 4, "type": "rule.notify", "detail": []}).detail == {}
    with pytest.raises(UpscoreInvalidResponseError):
        Event.from_dict({"seq": "4", "type": "x"})
    cluster = ClusterStatus.from_dict(CLUSTER)
    assert cluster.running
    assert cluster.cluster == "home-power"
    assert [m.alive for m in cluster.members] == [True, True]
    alone = ClusterStatus.from_dict(
        {"config": {"node_id": "ab"}, "running": False, "members": [{"name": "no id"}]}
    )
    assert alone.cluster == ""
    assert alone.node_id == "ab"
    assert alone.members == ()
    with pytest.raises(UpscoreInvalidResponseError):
        ClusterStatus.from_dict({"running": True})
    hosts = host_list(HOSTS_B)
    assert hosts[0].power is not None
    assert hosts[0].power.watts == 199
    assert Host.from_dict({"id": "h", "power": {"source": "dcmi"}}).power is None
    assert Host.from_dict({"id": "h"}).name == "h"
    with pytest.raises(UpscoreInvalidResponseError):
        host_list({"hosts": "x"})
    with pytest.raises(UpscoreInvalidResponseError):
        Host.from_dict({})
    assert command_list({"commands": [{"id": "quick_test"}, {"label": "x"}, 5]})[
        0
    ].id == ("quick_test")
    with pytest.raises(UpscoreInvalidResponseError):
        command_list({})


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, UpscoreBadRequestError),
        (401, UpscoreAuthenticationError),
        (403, UpscoreForbiddenError),
        (404, UpscoreNotFoundError),
        (409, UpscoreConflictError),
        (421, UpscoreHostNotAllowedError),
        (502, UpscoreUnavailableError),
        (500, UpscoreResponseError),
    ],
)
async def test_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    status: int,
    error: type[Exception],
) -> None:
    aioclient_mock.get(f"{URL}/api/device", status=status, json={"error": "No."})
    client = UpscoreClient(async_get_clientsession(hass), f"{URL}/", token=TOKEN)
    with pytest.raises(error) as caught:
        await client.get_device()
    assert isinstance(caught.value, UpscoreResponseError)
    assert caught.value.message == "No."


async def test_rate_limit_and_odd_answers(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    client = UpscoreClient(async_get_clientsession(hass), f"{URL}/")
    aioclient_mock.post(
        f"{URL}/api/auth/login",
        status=429,
        text="slow down",
        headers={"Retry-After": "8"},
    )
    with pytest.raises(UpscoreRateLimitedError) as caught:
        await client.login("admin", "x")
    assert caught.value.retry_after == 8
    assert caught.value.message == "slow down"
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/auth/status", text="<html>")
    with pytest.raises(UpscoreInvalidResponseError):
        await client.get_auth_status()
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/auth/status", exc=aiohttp.ClientError("refused"))
    with pytest.raises(UpscoreConnectionError):
        await client.get_auth_status()
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/auth/status", exc=TimeoutError())
    with pytest.raises(UpscoreConnectionError):
        await client.get_auth_status()
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/auth/status", json={"api": 1})
    with pytest.raises(UpscoreInvalidResponseError):
        await client.get_auth_status()
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/device", status=500, text="")
    with pytest.raises(UpscoreResponseError) as err:
        await client.get_device()
    assert err.value.message == "no message"


async def test_admin_calls(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    client = UpscoreClient(async_get_clientsession(hass), f"{URL}/")
    aioclient_mock.post(f"{URL}/api/auth/login", json={"api": 1}, cookies={"sid": "s1"})
    cookie = await client.login("admin", "pw")
    assert cookie == "sid=s1"
    assert aioclient_mock.mock_calls[-1][2] == '{"user": "admin", "password": "pw"}'
    sent: list[Any] = []

    async def agents(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        sent.append(data)
        return AiohttpClientMockResponse(
            method, url, json={"api": 1, "token": NEW_TOKEN}
        )

    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{URL}/api/agents", side_effect=agents)
    aioclient_mock.get(
        f"{URL}/api/agents", json={"api": 1, "tokens": [{"name": "a"}, {"x": 1}]}
    )
    aioclient_mock.post(f"{URL}/api/auth/logout", json={"api": 1})
    assert await client.create_token(cookie, "ha", {"status": "read"}) == NEW_TOKEN
    await client.revoke_token(cookie, "ha")
    assert await client.token_names(cookie) == ["a"]
    await client.logout(cookie)
    assert '"action": "create"' in sent[0]
    assert '"action": "revoke"' in sent[1]
    for call in aioclient_mock.mock_calls:
        assert call[3]["Cookie"] == "sid=s1"
        assert "Authorization" not in call[3]
    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{URL}/api/agents", json={"api": 1})
    aioclient_mock.get(f"{URL}/api/agents", json={"api": 1})
    with pytest.raises(UpscoreInvalidResponseError):
        await client.create_token(cookie, "ha", {})
    with pytest.raises(UpscoreInvalidResponseError):
        await client.token_names(cookie)
    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{URL}/api/auth/login", json={"api": 1})
    with pytest.raises(UpscoreInvalidResponseError):
        await client.login("admin", "pw")


async def test_token_calls(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    client = UpscoreClient(async_get_clientsession(hass), f"{URL}/", token=TOKEN)
    assert client.url == f"{URL}/"
    aioclient_mock.get(f"{URL}/api/peer?node={NODE_B}&path=/api/hosts", json=HOSTS_B)
    aioclient_mock.post(
        f"{URL}/api/peer?node=rack-b&path=/api/ups/x/commands",
        status=202,
        json={"api": 1, "action": 3},
    )
    aioclient_mock.post(f"{URL}/api/ups/y/commands", status=202, json={"api": 1})
    hosts = await client.get_hosts(node=NODE_B)
    assert hosts[0].reads_power
    assert await client.run_command("x", "quick_test", node="rack-b") == 3
    assert await client.run_command("y", "quick_test") == 0
    for call in aioclient_mock.mock_calls:
        assert call[3]["Authorization"] == f"Bearer {TOKEN}"


async def test_stream(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    client = UpscoreClient(async_get_clientsession(hass), f"{URL}/", token=TOKEN)
    body = (
        ': upscore 0.12.2\nretry: 3000\n\nevent: status\ndata: {"api":1,"ups":[]}\n\n'
        'id: 5\ndata: {"seq":5,"type":"power.lost"}\n\n'
    )
    aioclient_mock.get(
        f"{URL}/api/events/stream",
        text=body,
        headers={"Content-Type": "text/event-stream"},
    )
    got = [m async for m in client.stream(last_event_id="4")]
    assert [(m.event, m.id) for m in got] == [("status", None), ("", "5")]
    assert aioclient_mock.mock_calls[-1][3]["Last-Event-ID"] == "4"
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/events/stream", status=401, json={"error": "Who?"})
    with pytest.raises(UpscoreAuthenticationError):
        [m async for m in client.stream()]
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/events/stream", status=503, text="busy")
    with pytest.raises(UpscoreUnavailableError):
        [m async for m in client.stream()]
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/events/stream", json={"api": 1})
    with pytest.raises(UpscoreInvalidResponseError):
        [m async for m in client.stream()]
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/events/stream", exc=TimeoutError())
    with pytest.raises(UpscoreConnectionError):
        [m async for m in client.stream()]
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/events/stream", exc=aiohttp.ClientError("gone"))
    with pytest.raises(UpscoreConnectionError):
        [m async for m in client.stream()]
