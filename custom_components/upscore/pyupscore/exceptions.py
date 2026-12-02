"""Errors of the UPS Core API client."""

from __future__ import annotations


class UpscoreError(Exception):
    """Any failure talking to a UPS Core node."""


class UpscoreConnectionError(UpscoreError):
    """The node could not be reached, or did not answer in time."""


class UpscoreInvalidResponseError(UpscoreError):
    """The node answered with something that is not UPS Core's API."""


class UpscoreResponseError(UpscoreError):
    """The node answered with an error status."""

    def __init__(self, status: int, message: str, *, path: str = "") -> None:
        """Keep the status, the node's sentence and the path asked."""
        super().__init__(f"{status} {path}: {message}")
        self.status = status
        self.message = message
        self.path = path


class UpscoreBadRequestError(UpscoreResponseError):
    """400: the request was refused; the message says why."""


class UpscoreAuthenticationError(UpscoreResponseError):
    """401: not signed in, or the token is unknown or expired."""


class UpscoreForbiddenError(UpscoreResponseError):
    """403: signed in, but not allowed (the token's scopes, an unclaimed node)."""


class UpscoreNotFoundError(UpscoreResponseError):
    """404: no such route or object."""


class UpscoreConflictError(UpscoreResponseError):
    """409: the node is read-only, or the object cannot take it now."""


class UpscoreHostNotAllowedError(UpscoreResponseError):
    """421: the node does not answer to the name it was asked by."""


class UpscoreRateLimitedError(UpscoreResponseError):
    """429: too many wrong passwords from this address."""

    def __init__(
        self,
        status: int,
        message: str,
        *,
        path: str = "",
        retry_after: int | None = None,
    ) -> None:
        """Keep how long to wait, when the node said."""
        super().__init__(status, message, path=path)
        self.retry_after = retry_after


class UpscoreUnavailableError(UpscoreResponseError):
    """502, 503, 504: the node, or a member behind its relay, cannot answer now."""
