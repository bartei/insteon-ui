"""Abstract byte pipe to an Insteon modem/hub.

An :class:`IOStream` is the seam between the wire and the protocol code: the
2014+ hub (HTTP), the legacy hub (TCP), and the SimulatedHub all implement it,
so nothing above this line knows how bytes travel.
"""

from __future__ import annotations

import abc
import time


class IOStream(abc.ABC):
    _empty_poll: float | None = None  # when a poll last found nothing new

    @property
    def silent_until(self) -> float:
        """Up to when we know that everything the hub has received was delivered
        (``time.monotonic``). A stream that is pushed to us is always up to date. One
        that polls is as old as its last empty poll: a failed one proves nothing."""
        return time.monotonic() if self._empty_poll is None else self._empty_poll

    def _polled_nothing(self) -> None:
        self._empty_poll = time.monotonic()

    @abc.abstractmethod
    async def open(self) -> None:
        ...

    @abc.abstractmethod
    async def close(self) -> None:
        ...

    @abc.abstractmethod
    async def read(self) -> bytes:
        """Return the next chunk of inbound bytes (waits until some arrive).

        Returns ``b""`` when the stream is closed.
        """

    @abc.abstractmethod
    async def write(self, data: bytes) -> None:
        ...

    @property
    @abc.abstractmethod
    def is_open(self) -> bool:
        ...
