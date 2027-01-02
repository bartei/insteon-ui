"""Probing a device must only accept that device's own reply."""

import asyncio

from insteon_ui.devices.base import Device
from insteon_ui.services import discovery
from insteon_ui.services.manager import InsteonManager
from insteon_ui.transport.connection import HubConnection
from insteon_ui.transport.iostream import IOStream

KEYPAD_ID = "02501122330141458b0100"  # 11.22.33: devcat 01, subcat 41
RELAY_ID = "0250223344022a458b0100"  # 22.33.44: devcat 02, subcat 2A
REMOTE_ID = "02502233440010368b0200"  # 22.33.44: devcat 00, subcat 10, only controls others
RELAY_PRESSED = "0250223344000001cf1100"  # 22.33.44: its button was pressed


class ReplyStream(IOStream):
    """Answers every write with the given frames."""

    def __init__(self, *frames):
        self._frames = frames
        self._queue = asyncio.Queue()
        self._open = False

    @property
    def is_open(self):
        return self._open

    async def open(self):
        self._open = True

    async def close(self):
        self._open = False
        self._queue.put_nowait(b"")

    async def read(self):
        return await self._queue.get()

    async def write(self, data):
        for frame in self._frames:
            self._queue.put_nowait(bytes.fromhex(frame))


async def _identify(*frames):
    conn = HubConnection(ReplyStream(*frames))
    await conn.start()
    try:
        return await discovery.identify(conn, Device("probe", "22.33.44"), timeout=0.1)
    finally:
        await conn.stop()


async def test_late_broadcast_from_another_device_is_ignored():
    info = await _identify(KEYPAD_ID, RELAY_ID)
    assert (info.dev_cat, info.sub_cat) == (0x02, 0x2A)


async def test_only_another_devices_broadcast_is_no_reply():
    assert await _identify(KEYPAD_ID) is None


async def test_button_press_on_the_probed_device_is_not_its_id():
    info = await _identify(RELAY_PRESSED, RELAY_ID)
    assert (info.dev_cat, info.sub_cat) == (0x02, 0x2A)


async def test_a_remote_is_identified():
    info = await _identify(REMOTE_ID)
    assert (info.dev_cat, info.sub_cat) == (0x00, 0x10)


async def test_sync_removes_an_absent_device_when_another_one_answers(
        config, sim, tmp_path, monkeypatch):
    config.data_dir = str(tmp_path)
    handle = sim._handle

    def late_reply(msg):
        handle(msg)
        if msg.get_command_number() == 0x62 and str(msg.get_address("toAddress")) == "DE.AD.00":
            sim._emit_std_recv("22.33.44", sim.modem_addr, 0x20, 0x0F, 0x00)

    monkeypatch.setattr(sim, "_handle", late_reply)
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    await mgr.connect()
    try:
        mgr.upsert_device("ghost", "de.ad.00", "2477D")
        assert "ghost" in (await mgr.sync_devices(timeout=0.2))["removed"]
    finally:
        await mgr.disconnect()
