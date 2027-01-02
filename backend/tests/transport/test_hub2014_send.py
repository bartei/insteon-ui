"""Sending to a 2014 hub that is too busy to take the connection or to answer."""

import asyncio

import httpx
import pytest

from insteon_ui.devices.registry import device_for_model
from insteon_ui.services import control
from insteon_ui.transport.connection import HubConnection
from insteon_ui.transport.hub2014 import Hub2014Stream

from .test_hub2014 import END, FIRST, NEXT, RING, FakeHub

ADDR = "AA.AA.AA"
# reply to an "on" command: the hub's echo, then the device's ACK
ON = "0262aaaaaa0f11ff"
ON_REPLY = ON + "06" + "0250aaaaaabbbbbb2f11ff"


class BusyHub(FakeHub):
    """Fails requests with the given errors.

    ``sends``: one entry per send, ``(error, received)``; ``received`` says whether
    the hub got the command although the client saw an error. ``polls``: errors or
    garbled pages for the buffstatus requests made while ``fail_polls`` is set.
    ``clears``: errors for the clear done when opening.
    """

    def __init__(self, sends=(), polls=(), clears=()):
        super().__init__()
        self.sends = list(sends)
        self.polls = list(polls)
        self.clears = list(clears)
        self.fail_polls = False
        self.tries = 0
        self.received = []

    def _append(self, hexstr):
        """The hub writes on from where it is, wrapping at the end of the ring."""
        for c in hexstr:
            i = self.idx % RING
            self.ring = self.ring[:i] + c + self.ring[i + 1:]
            self.idx = i + 1

    async def get(self, url):
        if url.startswith("/1?") and self.clears:
            raise self.clears.pop(0)
        if url == "/buffstatus.xml" and self.fail_polls and self.polls:
            failure = self.polls.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return httpx.Response(200, text=failure)
        if not url.startswith("/3?"):
            return await super().get(url)
        self.tries += 1
        error, received = self.sends.pop(0) if self.sends else (None, True)
        resp = None
        if received:
            cmd = url[3:url.index("=")]
            self.received.append(cmd)
            if cmd == ON:
                self._write_at_zero(ON_REPLY)
            else:
                resp = await super().get(url)
        if error is not None:
            raise error
        return resp


def _stream(hub, poll_ms=10):
    return Hub2014Stream("fake", poll_ms=poll_ms, client=hub, retry_delay=0)


async def _read(stream, n):
    got = b""
    while len(got) < n:
        got += await asyncio.wait_for(stream.read(), timeout=1.0)
    return got.hex()


@pytest.mark.asyncio
async def test_send_retries_when_the_connection_was_not_made():
    """Observed live: one connect timeout aborted a two-minute discovery."""
    hub = BusyHub([(httpx.ConnectTimeout("busy"), False),
                   (httpx.ConnectError("refused"), False)])
    stream = _stream(hub)
    await stream.open()
    try:
        await stream.write(bytes.fromhex("0269"))
        assert await _read(stream, 13) == FIRST
        assert hub.received == ["0269"]
    finally:
        await stream.close()


@pytest.mark.asyncio
async def test_send_gives_up_when_the_hub_is_gone():
    hub = BusyHub([(httpx.ConnectTimeout("down"), False)] * 10)
    stream = _stream(hub)
    await stream.open()
    try:
        with pytest.raises(httpx.ConnectTimeout):
            await stream.write(bytes.fromhex("0269"))
        assert hub.tries == 4
    finally:
        await stream.close()


@pytest.mark.asyncio
async def test_open_retries_when_the_connection_was_not_made():
    hub = BusyHub(clears=[httpx.ConnectTimeout("busy"), httpx.ConnectError("refused")])
    stream = _stream(hub)
    await stream.open()
    try:
        assert hub.clears == []
        assert stream.is_open
    finally:
        await stream.close()


@pytest.mark.asyncio
async def test_failed_read_before_a_send_is_repeated():
    """write() first collects what is waiting. That only reads, so it can be repeated."""
    hub = BusyHub(polls=[httpx.ReadTimeout("busy"), httpx.ConnectTimeout("busy"),
                         "<response><BS>not-hex-zz</BS></response>"])
    stream = _stream(hub, poll_ms=60_000)  # keep the poll loop out of the way
    await stream.open()
    await asyncio.sleep(0.01)
    hub.fail_polls = True
    try:
        await stream.write(bytes.fromhex("0269"))
        assert hub.polls == []
        assert hub.received == ["0269"]
    finally:
        await stream.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    httpx.ReadTimeout("no answer"),
    httpx.ReadError("dropped"),
    httpx.RemoteProtocolError("closed without answering"),
])
@pytest.mark.parametrize(("received", "sent"), [
    (True, 1),  # the hub had the command: its reply is used, nothing is sent again
    (False, 2),  # it didn't: the caller hears nothing and its own retry sends it
])
async def test_send_without_an_answer_is_left_to_the_callers_retry(error, received, sent):
    hub = BusyHub([(error, received)])
    conn = HubConnection(_stream(hub))
    await conn.start()
    try:
        dev = device_for_model("2477D", "lamp", ADDR)
        assert await control.turn_on(conn, dev, timeout=0.3)
        assert hub.tries == sent
        assert hub.received == [ON]
    finally:
        await conn.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("received", [True, False])
async def test_no_old_or_lost_bytes_after_a_send_without_an_answer(received):
    """The hub restarts its ring only if it got the command. If it did, a reply as
    long as the last one must not be missed; if not, the last one is not new."""
    hub = BusyHub([(None, True), (httpx.ReadTimeout("no answer"), received)])
    stream = _stream(hub)
    await stream.open()
    try:
        await stream.write(bytes.fromhex("0269"))
        assert await _read(stream, 13) == FIRST
        await stream.write(bytes.fromhex("0273"))
        if received:
            hub._write_at_zero(NEXT)
            assert await _read(stream, 13) == NEXT
        else:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(stream.read(), timeout=0.1)
    finally:
        await stream.close()


@pytest.mark.asyncio
async def test_shorter_reply_after_a_send_without_an_answer():
    hub = BusyHub([(None, True), (httpx.ReadTimeout("no answer"), True)])
    stream = _stream(hub)
    await stream.open()
    try:
        await stream.write(bytes.fromhex("0269"))
        assert await _read(stream, 13) == FIRST
        await stream.write(bytes.fromhex("0273"))
        hub._write_at_zero(END)
        assert await _read(stream, 3) == END
    finally:
        await stream.close()


@pytest.mark.asyncio
async def test_reply_in_two_parts_across_the_wrap():
    """The hub never got the send, so its ring goes on and wraps inside a message."""
    hub = BusyHub([(httpx.ReadTimeout("no answer"), False)])
    stream = _stream(hub)
    await stream.open()
    try:
        old = "0250" + "11" * 93
        hub._append(old)
        assert await _read(stream, 95) == old
        await stream.write(bytes.fromhex("0273"))
        hub._append(NEXT[:6])
        assert await _read(stream, 3) == NEXT[:6]
        hub._append(NEXT[6:])  # 4 characters fit, the rest starts again at 0
        assert hub.idx == 16
        assert await _read(stream, 10) == NEXT[6:]
    finally:
        await stream.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [
    "026a",  # next link record: a repeat skips one
    "026f8000aaaaaa000000",  # delete a link record: a repeat can delete another
])
async def test_send_that_is_not_safe_to_repeat_still_fails(command):
    hub = BusyHub([(httpx.ReadTimeout("no answer"), True)])
    stream = _stream(hub)
    await stream.open()
    try:
        with pytest.raises(httpx.ReadTimeout):
            await stream.write(bytes.fromhex(command))
        assert hub.tries == 1
    finally:
        await stream.close()
