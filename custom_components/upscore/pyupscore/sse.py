"""Server-Sent Events, as UPS Core's GET /api/events/stream writes them.

A message is `event:`, `data:` and `id:` lines ended by an empty line;
comment lines (`:` first) keep the connection alive and carry nothing. The
parser takes lines as they come, from any reader, so it is tested without
a socket.
"""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SseMessage:
    """One message: its event name ("" for an unnamed one), data and id."""

    event: str
    data: str
    id: str | None


class SseParser:
    """Lines in, messages out; a message ends at its empty line."""

    def __init__(self) -> None:
        """Start between messages."""
        self._event = ""
        self._data: list[str] = []
        self._id: str | None = None
        self.retry_ms: int | None = None

    def feed(self, line: str) -> SseMessage | None:
        """One line (without its end); the message it completes, if any."""
        if line == "":
            if not self._data and not self._event:
                self._id = None
                return None
            message = SseMessage(self._event, "\n".join(self._data), self._id)
            self._event = ""
            self._data = []
            self._id = None
            return message
        if line.startswith(":"):
            return None  # a comment: the heartbeat, or the node's banner
        name, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if name == "event":
            self._event = value
        elif name == "data":
            self._data.append(value)
        elif name == "id":
            self._id = value
        elif name == "retry" and value.isdigit():
            self.retry_ms = int(value)
        return None


async def sse_messages(lines: AsyncIterable[bytes]) -> AsyncIterator[SseMessage]:
    """The messages in a stream of raw lines (each with its line end)."""
    parser = SseParser()
    async for raw in lines:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if (message := parser.feed(line)) is not None:
            yield message
