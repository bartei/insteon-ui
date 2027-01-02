"""When is the hub silent? Only a poll that succeeded and found nothing says so."""

import time

import httpx
import pytest

from insteon_ui.transport.hub2014 import Hub2014Stream

ACK = "02622233440F110006"


class FakeHub:
    """Its buffer holds ``received``, or polls fail while that is None."""

    received = ""

    async def get(self, url):
        if self.received is None:
            raise httpx.ConnectTimeout("")
        ring = self.received.ljust(200, "0")
        return httpx.Response(200, text=f"<BS>{ring}{len(self.received):02X}</BS>")


async def test_only_a_poll_that_found_nothing_counts_as_silence():
    hub = FakeHub()
    stream = Hub2014Stream("fake", client=hub)
    await stream._clear_buffer()
    await stream._poll_once()
    silent = stream.silent_until
    assert silent <= time.monotonic()

    hub.received = ACK
    await stream._poll_once()
    assert stream.silent_until == silent

    hub.received = None
    with pytest.raises(httpx.ConnectTimeout):
        await stream._poll_once()
    assert stream.silent_until == silent

    hub.received = ACK
    await stream._poll_once()
    assert stream.silent_until > silent
