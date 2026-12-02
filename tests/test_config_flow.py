"""The config flow: by address, by zeroconf, through the app, and reauth."""

from __future__ import annotations

from ipaddress import ip_address
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.upscore.const import (
    CONF_HOSTS,
    CONF_NODE_IDS,
    CONF_TOKEN_NAME,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_HASSIO, SOURCE_USER, SOURCE_ZEROCONF
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .common import (
    AUTH_STATUS,
    CLUSTER,
    DEVICE,
    HOST,
    NEW_TOKEN,
    NODE_A,
    NODE_B,
    PASSWORD,
    PORT,
    TOKEN_NAME,
    UNIQUE_ID,
    URL,
)

pytestmark = pytest.mark.usefixtures(
    "mock_setup_entry", "mock_instance_id", "no_token_delay"
)


def mock_node(
    aioclient_mock: AiohttpClientMocker,
    *,
    auth: dict[str, Any] | None = None,
    login_status: int = 200,
    cluster: dict[str, Any] | None = None,
    tokens: list[str] | None = None,
    agents_status: int = 200,
    device_status: list[int] | None = None,
) -> list[str]:
    """A claimed node that takes the admin's password; the agents' requests."""
    sent: list[str] = []
    aioclient_mock.get(f"{URL}/api/auth/status", json=auth or AUTH_STATUS)
    aioclient_mock.post(
        f"{URL}/api/auth/login",
        status=login_status,
        json={"api": 1} if login_status == 200 else {"error": "No."},
        cookies={"sid": "s1"} if login_status == 200 else None,
        headers={"Retry-After": "4"},
    )
    aioclient_mock.post(f"{URL}/api/auth/logout", json={"api": 1})
    aioclient_mock.get(f"{URL}/api/cluster", json=cluster or CLUSTER)
    aioclient_mock.get(
        f"{URL}/api/agents",
        json={"api": 1, "tokens": [{"name": n} for n in tokens or []]},
    )

    async def agents(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        sent.append(data)
        if agents_status != 200:
            return AiohttpClientMockResponse(
                method, url, status=agents_status, json={"error": "name: too long."}
            )
        return AiohttpClientMockResponse(
            method, url, json={"api": 1, "token": NEW_TOKEN}
        )

    aioclient_mock.post(f"{URL}/api/agents", side_effect=agents)
    statuses = list(device_status or [200])

    async def device(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        status = statuses.pop(0) if len(statuses) > 1 else statuses[0]
        return AiohttpClientMockResponse(
            method, url, status=status, json=DEVICE if status == 200 else {"error": "x"}
        )

    aioclient_mock.get(f"{URL}/api/device", side_effect=device)
    return sent


async def _to_credentials(hass: HomeAssistant) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST, CONF_PORT: PORT}
    )


async def test_user_flow(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: AsyncMock,
) -> None:
    sent = mock_node(aioclient_mock, tokens=[TOKEN_NAME])
    result = await _to_credentials(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "home-power"
    assert result["result"].unique_id == UNIQUE_ID
    assert result["data"] == {
        CONF_HOST: HOST,
        CONF_PORT: PORT,
        CONF_TOKEN: NEW_TOKEN,
        CONF_TOKEN_NAME: TOKEN_NAME,
        CONF_NODE_IDS: [NODE_A, NODE_B],
    }
    # the old token by that name revoked, the new one made, signed out
    assert '"revoke"' in sent[0]
    assert '"create"' in sent[1]
    assert '"ups": "write"' in sent[1]
    assert any(
        str(c[1]).endswith("/api/auth/logout") for c in aioclient_mock.mock_calls
    )
    assert PASSWORD not in str(result["data"])
    assert len(mock_setup_entry.mock_calls) == 1


async def test_single_node(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    alone = {"api": 1, "config": {"node_id": NODE_A}, "running": False}
    mock_node(aioclient_mock, cluster=alone)
    result = await _to_credentials(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "rack-a"
    assert result["result"].unique_id == f"node:{NODE_A}"
    assert result["data"][CONF_NODE_IDS] == [NODE_A]


@pytest.mark.parametrize(
    ("auth", "error"),
    [({**AUTH_STATUS, "claimed": False}, "not_claimed"), ({"api": 1}, "not_upscore")],
)
async def test_probe_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    auth: dict[str, Any],
    error: str,
) -> None:
    mock_node(aioclient_mock, auth=auth)
    result = await _to_credentials(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}


async def test_probe_connection_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{URL}/api/auth/status", exc=TimeoutError())
    result = await _to_credentials(hass)
    assert result["errors"] == {"base": "cannot_connect"}
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/auth/status", status=421, json={"error": "x"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST, CONF_PORT: PORT}
    )
    assert result["errors"] == {"base": "host_not_allowed"}


@pytest.mark.parametrize(
    ("login_status", "error"),
    [
        (401, "invalid_auth"),
        (429, "too_many_attempts"),
        (403, "not_allowed"),
        (500, "cannot_connect"),
    ],
)
async def test_login_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    login_status: int,
    error: str,
) -> None:
    mock_node(aioclient_mock, login_status=login_status)
    result = await _to_credentials(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": error}


async def test_token_refused(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_node(aioclient_mock, agents_status=400)
    result = await _to_credentials(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: PASSWORD}
    )
    assert result["errors"] == {"base": "token_refused"}
    assert result["description_placeholders"]["error"] == "name: too long."


async def test_token_slow_then_taken(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    # a follower learns the token a moment later: refused once, then taken
    mock_node(aioclient_mock, device_status=[200, 401, 200])
    result = await _to_credentials(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("status", "error"), [(401, "token_not_accepted"), (403, "token_not_accepted")]
)
async def test_token_never_taken(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int, error: str
) -> None:
    mock_node(aioclient_mock, device_status=[200, status])
    result = await _to_credentials(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: PASSWORD}
    )
    assert result["errors"] == {"base": error}


async def test_unexpected_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{URL}/api/auth/login", exc=ValueError("boom"))  # first match
    mock_node(aioclient_mock)
    result = await _to_credentials(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: PASSWORD}
    )
    assert result["errors"] == {"base": "unknown"}


async def test_already_configured(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_HOST: "192.0.2.99"}
    )
    mock_node(aioclient_mock)
    result = await _to_credentials(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == HOST  # the address it was reached at


def _zeroconf(node_id: str | None) -> ZeroconfServiceInfo:
    return ZeroconfServiceInfo(
        ip_address=ip_address(HOST),
        ip_addresses=[ip_address(HOST)],
        hostname="rack-a.local.",
        name="rack-a._upscore._tcp.local.",
        port=PORT,
        type="_upscore._tcp.local.",
        properties={"path": "/", "v": "0.12.2"} | ({"id": node_id} if node_id else {}),
    )


async def test_zeroconf(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_node(aioclient_mock)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf(NODE_A)
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST, CONF_PORT: PORT}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == UNIQUE_ID


async def test_zeroconf_known_or_odd(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf(None)
    )
    assert result["reason"] == "invalid_discovery_info"
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf(NODE_B)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


def _hassio(config: dict[str, Any]) -> HassioServiceInfo:
    return HassioServiceInfo(
        config=config, name="UPS Core", slug="upscore", uuid="0f0f"
    )


async def test_hassio(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    mock_node(aioclient_mock)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_HASSIO},
        data=_hassio({"host": HOST, "port": PORT}),
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"
    assert result["description_placeholders"] == {"addon": "UPS Core"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "credentials"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_hassio_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    for config in ({}, {"host": HOST, "port": "x"}):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_HASSIO}, data=_hassio(config)
        )
        assert result["reason"] == "invalid_discovery_info"
    aioclient_mock.get(f"{URL}/api/auth/status", exc=TimeoutError())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_HASSIO}, data=_hassio({"host": HOST})
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "hassio_confirm"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    mock_config_entry.add_to_hass(hass)
    mock_node(aioclient_mock)
    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_TOKEN] == NEW_TOKEN
    assert mock_config_entry.data[CONF_TOKEN_NAME] == TOKEN_NAME


async def test_reauth_other_cluster(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    mock_config_entry.add_to_hass(hass)
    mock_node(aioclient_mock, cluster={**CLUSTER, "cluster": "elsewhere"})
    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_cluster"


async def test_options(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_HOSTS: False}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_HOSTS: False}
