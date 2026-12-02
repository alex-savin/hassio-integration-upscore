"""An async client for one UPS Core node's HTTP API.

The client talks to one node at `http://<host>:<port>/` (UPS Core serves
plain HTTP for now). It authenticates with an API token
(`Authorization: Bearer upc_...`); the admin's calls that make the token
take a session cookie from `login()`, which the caller passes along and
ends with `logout()`. The client keeps neither the password nor the
cookie.

The caller owns the aiohttp session: the client neither creates nor closes
one. A member of the node's cluster is reached through the node's relay
(`GET /api/peer?node=...&path=...`) by passing `node`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
import json
from typing import Any, Final

import aiohttp
from yarl import URL

from .exceptions import (
    UpscoreAuthenticationError,
    UpscoreBadRequestError,
    UpscoreConflictError,
    UpscoreConnectionError,
    UpscoreForbiddenError,
    UpscoreHostNotAllowedError,
    UpscoreInvalidResponseError,
    UpscoreNotFoundError,
    UpscoreRateLimitedError,
    UpscoreResponseError,
    UpscoreUnavailableError,
)
from .models import (
    AuthStatus,
    ClusterStatus,
    Command,
    Device,
    Host,
    Ups,
    command_list,
    host_list,
    ups_list,
)
from .sse import SseMessage, sse_messages

DEFAULT_PORT: Final = 8551
DEFAULT_TIMEOUT: Final = 10.0
# The stream sends a comment every 15 s of quiet: three missed is a dead link.
STREAM_QUIET_TIMEOUT: Final = 45.0


def build_url(host: str, port: int = DEFAULT_PORT) -> str:
    """The base URL of a node's API, such as `http://192.0.2.10:8551/`."""
    name = host.strip().rstrip("/")
    if ":" in name and not name.startswith("["):
        name = f"[{name}]"  # an IPv6 address
    return f"http://{name}:{port}/"


def _message(body: Any, text: str) -> str:
    if isinstance(body, Mapping) and isinstance(body.get("error"), str):
        return str(body["error"])
    return text.strip()[:200] or "no message"


def _response_error(
    status: int, body: Any, text: str, path: str, headers: Mapping[str, str]
) -> UpscoreResponseError:
    message = _message(body, text)
    if status == 429:
        retry = headers.get("Retry-After")
        return UpscoreRateLimitedError(
            status,
            message,
            path=path,
            retry_after=int(retry) if retry and retry.isdigit() else None,
        )
    by_status: dict[int, type[UpscoreResponseError]] = {
        400: UpscoreBadRequestError,
        401: UpscoreAuthenticationError,
        403: UpscoreForbiddenError,
        404: UpscoreNotFoundError,
        409: UpscoreConflictError,
        421: UpscoreHostNotAllowedError,
        502: UpscoreUnavailableError,
        503: UpscoreUnavailableError,
        504: UpscoreUnavailableError,
    }
    return by_status.get(status, UpscoreResponseError)(status, message, path=path)


class UpscoreClient:
    """One node's API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        *,
        token: str | None = None,
        request_timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        """Talk to the node at `url` (its base URL) over `session`."""
        self._session = session
        self._base = URL(url)
        self._token = token
        self._timeout = aiohttp.ClientTimeout(total=request_timeout)

    @property
    def url(self) -> str:
        """The node's base URL."""
        return str(self._base)

    def _headers(self, cookie: str | None) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if cookie is not None:
            headers["Cookie"] = cookie
        elif self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _path(self, path: str, node: str | None) -> tuple[str, dict[str, str]]:
        """The route to ask, through the relay for another member."""
        if node is None:
            return path, {}
        return "/api/peer", {"node": node, "path": path}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        cookie: str | None = None,
        node: str | None = None,
        params: Mapping[str, str] | None = None,
    ) -> tuple[Any, aiohttp.ClientResponse]:
        route, query = self._path(path, node)
        query.update(params or {})
        headers = self._headers(cookie)
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body)
        try:
            async with self._session.request(
                method,
                self._base.with_path(route).with_query(query or None),
                headers=headers,
                data=data,
                timeout=self._timeout,
                allow_redirects=False,
            ) as resp:
                text = await resp.text()
        except TimeoutError as err:
            raise UpscoreConnectionError(f"{path}: no answer in time") from err
        except aiohttp.ClientError as err:
            raise UpscoreConnectionError(f"{path}: {err}") from err
        parsed: Any = None
        if text:
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
        if resp.status >= 400:
            raise _response_error(resp.status, parsed, text, path, resp.headers)
        if parsed is None and text:
            raise UpscoreInvalidResponseError(f"{path}: not JSON")
        return parsed, resp

    async def _get(self, path: str, **kwargs: Any) -> Any:
        body, _ = await self._request("GET", path, **kwargs)
        return body

    # ---- signing in (the admin, once, to make the token) -------------------------------

    async def get_auth_status(self) -> AuthStatus:
        """Whether the node is claimed (open: no sign-in)."""
        return AuthStatus.from_dict(await self._get("/api/auth/status"))

    async def login(self, user: str, password: str) -> str:
        """Sign in as the admin; the session's cookie (`sid=...`) to pass along."""
        _, resp = await self._request(
            "POST", "/api/auth/login", body={"user": user, "password": password}
        )
        morsel = resp.cookies.get("sid")
        if morsel is None or not morsel.value:
            raise UpscoreInvalidResponseError("login: no session cookie")
        return f"sid={morsel.value}"

    async def logout(self, cookie: str) -> None:
        """End the session the cookie names."""
        await self._request("POST", "/api/auth/logout", body={}, cookie=cookie)

    async def create_token(
        self, cookie: str, name: str, scopes: Mapping[str, str]
    ) -> str:
        """Make an API token as the admin; the token, shown once."""
        answer, _ = await self._request(
            "POST",
            "/api/agents",
            body={"action": "create", "name": name, "scopes": dict(scopes)},
            cookie=cookie,
        )
        token = answer.get("token") if isinstance(answer, Mapping) else None
        if not isinstance(token, str) or not token.startswith("upc_"):
            raise UpscoreInvalidResponseError("agents: no token in the answer")
        return token

    async def revoke_token(self, cookie: str, name: str) -> None:
        """Remove the API token by that name, as the admin."""
        await self._request(
            "POST",
            "/api/agents",
            body={"action": "revoke", "name": name},
            cookie=cookie,
        )

    async def token_names(self, cookie: str) -> list[str]:
        """The names of the node's API tokens, as the admin."""
        body = await self._get("/api/agents", cookie=cookie)
        tokens = body.get("tokens") if isinstance(body, Mapping) else None
        if not isinstance(tokens, list):
            raise UpscoreInvalidResponseError("agents: no 'tokens'")
        return [
            t["name"]
            for t in tokens
            if isinstance(t, Mapping) and isinstance(t.get("name"), str)
        ]

    # ---- reading (the token) ----------------------------------------------------------

    async def get_device(
        self, *, cookie: str | None = None, node: str | None = None
    ) -> Device:
        """The node: its name, version, and whether it is the Home Assistant app."""
        return Device.from_dict(
            await self._get("/api/device", cookie=cookie, node=node)
        )

    async def get_cluster(
        self, *, cookie: str | None = None, node: str | None = None
    ) -> ClusterStatus:
        """The node's cluster and its members (system read)."""
        return ClusterStatus.from_dict(
            await self._get("/api/cluster", cookie=cookie, node=node)
        )

    async def get_ups(self) -> list[Ups]:
        """Every UPS of the cluster, the node's own and its members'."""
        return ups_list(await self._get("/api/ups"))

    async def get_hosts(self, *, node: str | None = None) -> list[Host]:
        """The rules' hosts as the node (or a member) sees them."""
        return host_list(await self._get("/api/hosts", node=node))

    async def get_commands(
        self, ups_id: str, *, node: str | None = None
    ) -> list[Command]:
        """The commands a UPS takes (its own node answers for it)."""
        return command_list(await self._get(f"/api/ups/{ups_id}/commands", node=node))

    async def run_command(
        self, ups_id: str, command: str, *, node: str | None = None
    ) -> int:
        """Run a command on a UPS; its audit entry's number."""
        answer, _ = await self._request(
            "POST", f"/api/ups/{ups_id}/commands", body={"command": command}, node=node
        )
        action = answer.get("action") if isinstance(answer, Mapping) else None
        return action if isinstance(action, int) else 0

    # ---- the event stream -------------------------------------------------------------

    async def stream(
        self, *, last_event_id: str | None = None
    ) -> AsyncIterator[SseMessage]:
        """GET /api/events/stream: its messages, until the connection ends.

        With `last_event_id`, the node first sends what came after it (or a
        `gap` message when its ring no longer holds it). The connection is
        treated as dead after 45 s without a byte (the node sends a comment
        every 15 s).
        """
        headers = self._headers(None)
        headers["Accept"] = "text/event-stream"
        if last_event_id:
            headers["Last-Event-ID"] = last_event_id
        timeout = aiohttp.ClientTimeout(
            total=None, connect=self._timeout.total, sock_read=STREAM_QUIET_TIMEOUT
        )
        try:
            async with self._session.get(
                self._base.with_path("/api/events/stream"),
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
            ) as resp:
                if resp.status >= 400:
                    text = await resp.text()
                    try:
                        parsed = json.loads(text)
                    except ValueError:
                        parsed = None
                    raise _response_error(
                        resp.status, parsed, text, "/api/events/stream", resp.headers
                    )
                if not resp.headers.get("Content-Type", "").startswith(
                    "text/event-stream"
                ):
                    raise UpscoreInvalidResponseError("stream: not an event stream")
                async for message in sse_messages(resp.content):
                    yield message
        except TimeoutError as err:
            raise UpscoreConnectionError("stream: quiet too long") from err
        except aiohttp.ClientError as err:
            raise UpscoreConnectionError(f"stream: {err}") from err
