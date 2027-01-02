"""Regression test for the 2014-hub ring-buffer restart-on-send semantics.

The real hub CLEARS its ring and rewrites from position 0 on every /3 command.
Two equal-length replies in a row land the write pointer on the same index, so
an append-model reader diffs to empty and silently swallows the second reply —
observed live as "modem DB walk stops after the first record". This fake hub
reproduces that exact behavior.
"""

import asyncio

import httpx
import pytest

from insteon_ui.transport.hub2014 import Hub2014Stream

RING = 200  # hex chars

# GetFirst reply: 02 69 06 + 0x57 record  (13 bytes = 26 hex chars)
FIRST = "0269060257a20142d712ff1c01"
# GetNext reply: 02 6a 06 + 0x57 record — SAME length, lands idx on exactly 26
NEXT = "026a060257a2013408474c0749"
# Final GetNext: NAK end-of-list
END = "026a15"


class FakeHub:
    """Emulates the 2014 hub HTTP endpoints incl. clear-and-restart-at-0."""

    def __init__(self):
        self.ring = "0" * RING
        self.idx = 0
        self.next_replies = [NEXT, END]

    def _write_at_zero(self, hexstr):
        self.ring = (hexstr + "0" * (RING - len(hexstr)))[:RING]
        self.idx = len(hexstr)

    async def get(self, url):
        if url.startswith("/1?XB=M=1"):
            self.ring, self.idx = "0" * RING, 0
        elif url.startswith("/3?"):
            cmd = url[3:url.index("=")]
            if cmd == "0269":
                self._write_at_zero(FIRST)
            elif cmd == "026a":
                self._write_at_zero(self.next_replies.pop(0))
        resp = type("R", (), {})()
        resp.text = f"<response><BS>{self.ring}{self.idx:02X}</BS></response>"
        return resp

    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_reply_after_restart_at_same_index_is_not_swallowed():
    hub = FakeHub()
    stream = Hub2014Stream("fake", poll_ms=10, client=hub)
    await stream.open()
    try:
        got = bytearray()

        async def read_until(n):
            while len(got) < n:
                got.extend(await asyncio.wait_for(stream.read(), timeout=2.0))

        await stream.write(bytes.fromhex("0269"))
        await read_until(13)
        assert got.hex() == FIRST  # GetFirst reply received

        # Equal-length reply: write pointer lands on the stale index (26).
        # Without the reset-after-send fix this swallows the reply forever.
        await stream.write(bytes.fromhex("026a"))
        await read_until(26)
        assert got.hex() == FIRST + NEXT

        await stream.write(bytes.fromhex("026a"))
        await read_until(29)
        assert got.hex() == FIRST + NEXT + END  # end-of-list NAK received
    finally:
        await stream.close()


class FlakyHub(FakeHub):
    """A hub whose buffstatus poll fails a few times, like the real one does."""

    def __init__(self, failures):
        super().__init__()
        self.failures = list(failures)

    async def get(self, url):
        if url == "/buffstatus.xml" and self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            resp = type("R", (), {})()
            resp.text = failure
            return resp
        return await super().get(url)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    httpx.ConnectTimeout("hub busy"),
    httpx.ReadTimeout("hub busy"),
    "<response><BS>not-hex-zz</BS></response>",
])
async def test_poll_loop_survives_a_failed_poll(failure):
    """One failed poll must not end polling: observed live, a single timeout left
    the app "connected" but deaf, collecting replies only on the next send."""
    hub = FlakyHub([failure])
    stream = Hub2014Stream("fake", poll_ms=10, client=hub)
    await stream.open()
    try:
        while hub.failures:
            await asyncio.sleep(0.01)
        hub._write_at_zero(FIRST)  # unsolicited: no send() to drain it for us
        got = await asyncio.wait_for(stream.read(), timeout=1.0)
        assert got.hex() == FIRST
    finally:
        await stream.close()
