"""2014+ Insteon hub transport over HTTP (port of ``InsteonHub``).

The hub exposes a fixed-length circular hex buffer; we track our own read index
and diff it against the hub's write index (the last 2 hex chars of ``<BS>``) each
poll. Endpoints: ``GET /buffstatus.xml`` (read), ``GET /1?XB=M=1`` (clear),
``GET /3?<hexmsg>=I=3`` (send). HTTP Basic auth uses the login/password on the hub.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from loguru import logger

from .iostream import IOStream

_BS_RE = re.compile(r"<BS>(.*?)</BS>", re.DOTALL)
_ALL_ZEROS = re.compile(r"^0+$")
_TRIES = 4

# The connection was never made, so the hub can't have seen the request.
_NOT_CONNECTED = (httpx.ConnectTimeout, httpx.ConnectError)
# Connected, but no answer came: the hub may or may not have acted on the request.
_NO_ANSWER = (httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.WriteError,
              httpx.RemoteProtocolError)
# Modem commands whose repeat does something else than the first one: GetNext moves
# the hub's cursor, and a ManageALLLinkRecord delete removes the first match it finds.
_NOT_REPEATABLE = frozenset({0x6A, 0x6F})


class Hub2014Stream(IOStream):
    def __init__(self, host: str, port: int = 25105, poll_ms: int = 1000,
                 user: str | None = None, password: str | None = None,
                 client: httpx.AsyncClient | None = None,
                 retry_delay: float = 1.0) -> None:
        self._host = host
        self._port = port
        self.poll_ms = poll_ms  # mutable: boosted (lowered) during ALDB reads
        self._user = user
        self._password = password
        self._client = client
        self._retry_delay = retry_delay
        self._owns_client = client is None
        self._buffer_idx = -1
        self._seen = ""  # ring contents up to _buffer_idx at the last poll
        # a send failed, so we don't know whether the hub restarted its ring
        self._restart_unknown = False
        self._inbuf = bytearray()
        self._open = False
        self._poll_task: asyncio.Task | None = None
        self._data_ready = asyncio.Event()
        # serializes polls and sends: a poll whose buffstatus response is in
        # flight across a send would diff pre-clear data with a post-send index.
        self._io_lock = asyncio.Lock()

    @property
    def is_open(self) -> bool:
        return self._open

    async def open(self) -> None:
        if self._client is None:
            auth = (self._user, self._password) if self._user else None
            self._client = httpx.AsyncClient(
                base_url=f"http://{self._host}:{self._port}", auth=auth)
        # Clear the hub ring exactly ONCE, to start from a known-zero state.
        # We never clear again during operation: a mid-session clear would
        # clobber bytes the hub has received but we haven't yet polled (the
        # tail of a streaming device, an unsolicited broadcast, a pending
        # ACK). Steady state relies purely on read-index tracking + wrap
        # handling in _diff. This mirrors pyinsteon (Home Assistant), which
        # clears only at connect and thereafter just re-indexes.
        await self._clear_buffer()
        self._open = True
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def close(self) -> None:
        self._open = False
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        if self._owns_client and self._client is not None:
            await self._client.aclose()
        self._data_ready.set()

    async def read(self) -> bytes:
        while not self._inbuf:
            if not self._open:
                return b""
            self._data_ready.clear()
            await self._data_ready.wait()
        data = bytes(self._inbuf)
        self._inbuf.clear()
        return data

    async def write(self, data: bytes) -> None:
        # Drain anything already buffered so it isn't lost, then send.
        async with self._io_lock:
            # Collecting only reads, so any failure may be retried.
            await self._retry(self._poll_once_locked,
                              (*_NOT_CONNECTED, *_NO_ANSWER, ValueError))  # a garbled page
            logger.debug("HUB send /3?{}=I=3 ({} bytes)", data.hex(), len(data))
            self._restart_unknown = True
            try:
                await self._retry(
                    lambda: self._client.get(f"/3?{data.hex()}=I=3"), _NOT_CONNECTED)
            except _NO_ANSWER as e:
                if data[1] in _NOT_REPEATABLE:
                    raise
                # The hub may have the command, so don't send it again here. The
                # caller waits for the reply as usual: it arrives if the hub did,
                # and otherwise this is one more command that got no reply.
                logger.warning("HUB did not answer a send: {!r}", e)
                return
            self._restart_unknown = False
            # The 2014 hub CLEARS its ring and restarts writing at position 0 on
            # every /3 send (observed live: replies land at 0..n regardless of
            # the previous write index). Without this reset, a reply whose
            # length lands the write pointer exactly on our stale index diffs
            # to empty and is silently swallowed — the "modem DB walk stops
            # after the first record" bug.
            self._buffer_idx = 0

    # --- internals -------------------------------------------------------
    async def _retry(self, request: Callable[[], Awaitable[Any]],
                     errors: tuple[type[Exception], ...]) -> None:
        """Run ``request``, up to ``_TRIES`` times while it fails with ``errors``."""
        for attempt in range(1, _TRIES + 1):
            try:
                await request()
                return
            except errors as e:
                if attempt == _TRIES:
                    raise
                logger.warning("HUB request failed (try {}/{}): {!r}", attempt, _TRIES, e)
                await asyncio.sleep(self._retry_delay)

    async def _clear_buffer(self) -> None:
        await self._retry(lambda: self._client.get("/1?XB=M=1"), _NOT_CONNECTED)
        self._buffer_idx = 0

    async def _buffer_status(self) -> str:
        resp = await self._client.get("/buffstatus.xml")
        m = _BS_RE.search(resp.text)
        return m.group(1).strip() if m else ""

    async def _poll_once(self) -> None:
        async with self._io_lock:
            await self._poll_once_locked()

    async def _poll_once_locked(self) -> None:
        payload = await self._buffer_status()
        if len(payload) < 2:
            return
        n_idx = int(payload[-2:], 16)
        data = payload[:-2]
        if (self._restart_unknown and n_idx >= self._buffer_idx
                and data[:self._buffer_idx] != self._seen):
            self._buffer_idx = 0  # what we had read is gone: the ring was restarted
        hexstr = self._diff(data, n_idx)
        if hexstr:
            logger.debug("HUB recv +{} bytes (ring idx {}->{}): {}",
                         len(hexstr) // 2, self._buffer_idx, n_idx, hexstr)
            self._inbuf.extend(bytes.fromhex(hexstr))
            self._data_ready.set()
        else:
            self._polled_nothing()
        self._buffer_idx = n_idx
        self._seen = data[:n_idx]

    def _diff(self, data: str, n_idx: int) -> str:
        if self._buffer_idx == -1:
            return ""  # first poll: skip stale data
        if n_idx < self._buffer_idx:  # buffer wrapped
            tail = data[self._buffer_idx:]
            if _ALL_ZEROS.match(tail):
                tail = ""  # cleared buffer
            return tail + data[:n_idx]
        return data[self._buffer_idx:n_idx]

    async def _poll_loop(self) -> None:
        failing = False
        while self._open:
            try:
                await self._poll_once()
            except (httpx.HTTPError, ValueError) as e:
                # The hub's small HTTP server times out or returns a garbled
                # page now and then. The read index is untouched, so the next
                # poll picks up from the same place; letting the error escape
                # would end this task and leave us connected but deaf.
                if not failing:
                    logger.warning("HUB poll failed, retrying: {!r}", e)
                failing = True
            else:
                if failing:
                    logger.info("HUB poll recovered")
                failing = False
            await asyncio.sleep(self.poll_ms / 1000.0)
