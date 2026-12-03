"""A small async client for UPS Core's HTTP API (vendored in the integration)."""

from __future__ import annotations

from .client import DEFAULT_PORT, UpscoreClient, build_url
from .exceptions import (
    UpscoreAuthenticationError,
    UpscoreBadRequestError,
    UpscoreConflictError,
    UpscoreConnectionError,
    UpscoreError,
    UpscoreForbiddenError,
    UpscoreHostNotAllowedError,
    UpscoreInvalidResponseError,
    UpscoreNotFoundError,
    UpscoreRateLimitedError,
    UpscoreResponseError,
    UpscoreUnavailableError,
)
from .models import (
    BATTERY_VERDICTS,
    AuthStatus,
    BatteryHealth,
    ClusterMember,
    ClusterStatus,
    Command,
    Device,
    Event,
    Host,
    HostPower,
    Ups,
    Value,
    ups_list,
)
from .sse import SseMessage, SseParser, sse_messages

__all__ = [
    "BATTERY_VERDICTS",
    "DEFAULT_PORT",
    "AuthStatus",
    "BatteryHealth",
    "ClusterMember",
    "ClusterStatus",
    "Command",
    "Device",
    "Event",
    "Host",
    "HostPower",
    "SseMessage",
    "SseParser",
    "Ups",
    "UpscoreAuthenticationError",
    "UpscoreBadRequestError",
    "UpscoreClient",
    "UpscoreConflictError",
    "UpscoreConnectionError",
    "UpscoreError",
    "UpscoreForbiddenError",
    "UpscoreHostNotAllowedError",
    "UpscoreInvalidResponseError",
    "UpscoreNotFoundError",
    "UpscoreRateLimitedError",
    "UpscoreResponseError",
    "UpscoreUnavailableError",
    "Value",
    "build_url",
    "sse_messages",
    "ups_list",
]
