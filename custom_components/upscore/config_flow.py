"""Config flow for UPS Core.

The flow takes one node's address (or finds it: zeroconf's `_upscore._tcp`,
or the Home Assistant app through the Supervisor), then the admin's user and
password once: with them it signs in, learns who the node and its cluster
are, and makes an API token for Home Assistant (`POST /api/agents`: status
read, ups write, system read). It signs out again; the password is never
stored. One entry per cluster: its unique ID is the cluster's name, else
the node's ID.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, override

import aiohttp
import probatio

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import config_validation as cv, instance_id
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    CONF_HOSTS,
    CONF_NODE_IDS,
    CONF_TOKEN_NAME,
    DEFAULT_HOSTS,
    DEFAULT_PORT,
    DEFAULT_USER,
    DOMAIN,
    LOGGER,
    TOKEN_NAME_PREFIX,
    TOKEN_SCOPES,
    TOKEN_VERIFY_ATTEMPTS,
    TOKEN_VERIFY_DELAY,
)
from .pyupscore import (
    ClusterStatus,
    Device,
    UpscoreAuthenticationError,
    UpscoreBadRequestError,
    UpscoreClient,
    UpscoreConnectionError,
    UpscoreError,
    UpscoreForbiddenError,
    UpscoreHostNotAllowedError,
    UpscoreInvalidResponseError,
    UpscoreNotFoundError,
    UpscoreRateLimitedError,
    build_url,
)

USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): cv.port,
    }
)

CREDENTIALS_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME, default=DEFAULT_USER): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
        ),
    }
)


class FlowError(Exception):
    """A step failed with an error the form shows."""

    def __init__(
        self, code: str, placeholders: Mapping[str, str] | None = None
    ) -> None:
        """Keep the error code (a key under `config.error`) and its placeholders."""
        super().__init__(code)
        self.code = code
        self.placeholders = dict(placeholders or {})


def cluster_unique_id(cluster: ClusterStatus) -> str:
    """The identity of a cluster, the same whichever member is asked."""
    if cluster.running and cluster.cluster:
        return f"cluster:{cluster.cluster}"
    return f"node:{cluster.node_id}"


def _error_code(err: UpscoreError) -> str:
    """The form error for a failed call made while signing in."""
    if isinstance(err, UpscoreRateLimitedError):
        return "too_many_attempts"
    if isinstance(err, UpscoreAuthenticationError):
        return "invalid_auth"
    if isinstance(err, UpscoreForbiddenError):
        return "not_allowed"
    if isinstance(err, UpscoreHostNotAllowedError):
        return "host_not_allowed"
    if isinstance(err, UpscoreInvalidResponseError | UpscoreNotFoundError):
        return "not_upscore"
    return "cannot_connect"


class UpscoreConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a cluster from one of its nodes."""

    VERSION = 1
    MINOR_VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> UpscoreOptionsFlow:
        """What the entry shows: the UPSes, and the hosts if wanted."""
        return UpscoreOptionsFlow()

    def __init__(self) -> None:
        """Start with nothing known."""
        self._host: str | None = None
        self._port: int = DEFAULT_PORT
        self._app_name: str | None = None
        self._session: aiohttp.ClientSession | None = None

    # ---- helpers ------------------------------------------------------------------------

    def _client(self, token: str | None = None) -> UpscoreClient:
        if self._session is None:
            # Its own session, with no cookie jar: the admin's session cookie
            # goes along by hand and is never kept for anything else.
            self._session = async_create_clientsession(
                self.hass, cookie_jar=aiohttp.DummyCookieJar()
            )
        return UpscoreClient(
            self._session, build_url(self._host or "", self._port), token=token
        )

    async def _async_probe(self) -> str | None:
        """Check that a claimed UPS Core node answers; the error code if not."""
        try:
            status = await self._client().get_auth_status()
        except UpscoreConnectionError:
            return "cannot_connect"
        except UpscoreError as err:
            return _error_code(err)
        if not status.claimed:
            return "not_claimed"
        return None

    async def _async_token_name(self) -> str:
        if self.source == SOURCE_REAUTH:
            name = self._get_reauth_entry().data.get(CONF_TOKEN_NAME)
            if isinstance(name, str) and name:
                return name
        iid = await instance_id.async_get(self.hass)
        return f"{TOKEN_NAME_PREFIX}-{iid.replace('-', '')[:8]}"

    async def _async_token_works(self, token: str) -> bool:
        """Use the new token once; a follower learns it about a second later."""
        client = self._client(token)
        for attempt in range(TOKEN_VERIFY_ATTEMPTS):
            try:
                await client.get_device()
            except (UpscoreAuthenticationError, UpscoreConnectionError) as err:
                LOGGER.debug(
                    "The new token is not taken yet (%s): %s", attempt + 1, err
                )
                await asyncio.sleep(TOKEN_VERIFY_DELAY)
                continue
            except UpscoreError as err:
                LOGGER.debug("The new token was refused: %s", err)
                return False
            return True
        return False

    async def _async_identify(
        self, client: UpscoreClient, cookie: str
    ) -> tuple[Device, ClusterStatus]:
        """Who the node and its cluster are, as the admin sees them."""
        device = await client.get_device(cookie=cookie)
        cluster = await client.get_cluster(cookie=cookie)
        await self.async_set_unique_id(
            cluster_unique_id(cluster), raise_on_progress=False
        )
        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_cluster")
        else:
            self._abort_if_unique_id_configured(
                updates={CONF_HOST: self._host, CONF_PORT: self._port}
            )
        return device, cluster

    async def _async_make_token(
        self, client: UpscoreClient, cookie: str, name: str
    ) -> str:
        """The token, made anew (an old one by the same name revoked first)."""
        if name in await client.token_names(cookie):
            await client.revoke_token(cookie, name)
        try:
            return await client.create_token(cookie, name, TOKEN_SCOPES)
        except UpscoreBadRequestError as err:
            raise FlowError("token_refused", {"error": err.message}) from err

    async def _async_mint(self, user: str, password: str) -> ConfigFlowResult:
        """Sign in, identify the cluster, make the token, sign out, finish."""
        client = self._client()
        try:
            cookie = await client.login(user, password)
        except UpscoreError as err:
            raise FlowError(_error_code(err)) from err
        try:
            device, cluster = await self._async_identify(client, cookie)
            name = await self._async_token_name()
            token = await self._async_make_token(client, cookie, name)
        except UpscoreError as err:
            raise FlowError(_error_code(err)) from err
        finally:
            try:
                await client.logout(cookie)
            except UpscoreError as err:
                LOGGER.debug("Signing out failed: %s", err)

        if not await self._async_token_works(token):
            raise FlowError("token_not_accepted")

        node_ids = sorted(
            {m.node_id for m in cluster.members if m.node_id} | {cluster.node_id}
        )
        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(),
                data_updates={
                    CONF_TOKEN: token,
                    CONF_TOKEN_NAME: name,
                    CONF_NODE_IDS: node_ids,
                },
            )
        title = cluster.cluster if cluster.running else device.name or self._host
        return self.async_create_entry(
            title=title or "UPS Core",
            data={
                CONF_HOST: self._host,
                CONF_PORT: self._port,
                CONF_TOKEN: token,
                CONF_TOKEN_NAME: name,
                CONF_NODE_IDS: node_ids,
            },
        )

    async def _async_credentials_step(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Ask for the admin's user and password, and finish."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {"host": self._host or "", "error": ""}
        if user_input is not None:
            try:
                return await self._async_mint(
                    user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
                )
            except FlowError as err:
                errors["base"] = err.code
                placeholders.update(err.placeholders)
            except AbortFlow:
                raise
            except Exception:  # noqa: BLE001 (a form error, never a stack trace)
                LOGGER.exception("Unexpected error while making the API token")
                errors["base"] = "unknown"
        suggested = {CONF_USERNAME: (user_input or {}).get(CONF_USERNAME, DEFAULT_USER)}
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                CREDENTIALS_SCHEMA, suggested
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    # ---- user ---------------------------------------------------------------------------

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a node's address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._host = user_input[CONF_HOST].strip()
            self._port = user_input[CONF_PORT]
            if (error := await self._async_probe()) is None:
                return await self.async_step_credentials()
            errors["base"] = error
        suggested = {CONF_HOST: self._host or "", CONF_PORT: self._port}
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, suggested),
            errors=errors,
        )

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Make the API token with the admin's password."""
        return await self._async_credentials_step("credentials", user_input)

    # ---- discovery ----------------------------------------------------------------------

    def _abort_if_node_known(self, node_id: str) -> None:
        """A node any entry already reaches (by its member list) is no new cluster."""
        for entry in self._async_current_entries(include_ignore=False):
            if node_id in entry.data.get(CONF_NODE_IDS, []):
                raise AbortFlow("already_configured")

    @override
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """A node announced `_upscore._tcp` (TXT: id, v, path)."""
        node_id = str(discovery_info.properties.get("id") or "").strip().lower()
        if not node_id:
            return self.async_abort(reason="invalid_discovery_info")
        self._abort_if_node_known(node_id)
        await self.async_set_unique_id(f"node:{node_id}")
        self._abort_if_unique_id_configured()
        self._async_abort_entries_match({CONF_HOST: discovery_info.host})
        self._host = discovery_info.host
        self._port = discovery_info.port or DEFAULT_PORT
        name = discovery_info.name.split(".", 1)[0]
        self.context["title_placeholders"] = {"name": name or self._host}
        return await self.async_step_user()

    @override
    async def async_step_hassio(
        self, discovery_info: HassioServiceInfo
    ) -> ConfigFlowResult:
        """The UPS Core app announced itself to the Supervisor (UPS Core 0.12.2).

        Its payload (host/supervisor.c): `host`, this node's address, and
        `port`, its API's.
        """
        config = discovery_info.config
        host = str(config.get(CONF_HOST) or "").strip()
        if not host:
            return self.async_abort(reason="invalid_discovery_info")
        try:
            port = int(config.get(CONF_PORT) or DEFAULT_PORT)
        except TypeError, ValueError:
            return self.async_abort(reason="invalid_discovery_info")
        self._async_abort_entries_match({CONF_HOST: host})
        self._host = host
        self._port = port
        self._app_name = discovery_info.name or "UPS Core"
        self.context["title_placeholders"] = {"name": self._app_name}
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the app's node, then ask for the admin's password."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if (error := await self._async_probe()) is None:
                return await self.async_step_credentials()
            errors["base"] = error
        return self.async_show_form(
            step_id="hassio_confirm",
            errors=errors,
            description_placeholders={"addon": self._app_name or "UPS Core"},
        )

    # ---- reauth -------------------------------------------------------------------------

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """The token no longer works: make a new one."""
        self._host = entry_data[CONF_HOST]
        self._port = entry_data[CONF_PORT]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the admin's password again."""
        return await self._async_credentials_step("reauth_confirm", user_input)


OPTIONS_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_HOSTS, default=DEFAULT_HOSTS): bool}
)


class UpscoreOptionsFlow(OptionsFlow):
    """Whether the hosts the UPSes feed are devices too (off: the UPSes alone)."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """One switch; the entry is set up again with it."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = {CONF_HOSTS: self.config_entry.options.get(CONF_HOSTS, DEFAULT_HOSTS)}
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(OPTIONS_SCHEMA, current),
        )
