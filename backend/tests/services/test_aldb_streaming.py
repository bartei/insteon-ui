"""Reading a device's ALDB from a network that is late, lossy and noisy."""

import asyncio

from insteon_ui.devices.base import Device
from insteon_ui.protocol.checksum import i1_checksum
from insteon_ui.services import aldb_service
from insteon_ui.transport.connection import HubConnection
from insteon_ui.transport.iostream import IOStream

LAMP, KEYPAD = "445566", "112233"
USED, STOP = 0xA2, 0x00


def frame(sender, offset, flags=USED, group=1):
    data = [0, 1, offset >> 8, offset & 0xFF, 0, flags, group,
            0xAA, 0xBB, 0xCC, 0xFF, 0x1F, 0x01]
    check = i1_checksum(0x2F, 0, data)
    return bytes.fromhex(f"0251{sender}AABBCC112f00") + bytes([*data, check])


class Hub(IOStream):
    """``dump`` answers every bulk request; ``slots`` answers single-record reads."""

    def __init__(self, dump, slots=()):
        self.dump, self.slots = dump, dict(slots)
        self.single_reads = []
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
        if data[12] == 1:  # userData5: read ONE record
            offset = data[10] << 8 | data[11]
            self.single_reads.append(offset)
            if offset in self.slots:
                self._queue.put_nowait(self.slots[offset])
        else:
            for f in self.dump:
                self._queue.put_nowait(f)


async def read(hub, **kw):
    conn = HubConnection(hub)
    await conn.start()
    try:
        kw = {"budget": 1.0, "silence": 0.05, **kw}
        db, complete = await aldb_service.read_device_db_streaming(
            conn, Device("lamp", "44.55.66"), **kw)
    finally:
        await conn.stop()
    return {r.offset: r.group for r in db.get_records_as_array()}, complete


async def test_records_from_another_device_are_not_mixed_in():
    """Observed live: a slow keypad's late records were stored as the links of the
    lamp module read after it (61 of its 66)."""
    got, complete = await read(Hub([
        frame(KEYPAD, 0xFFF, group=9), frame(KEYPAD, 0xE07, group=9),
        frame(LAMP, 0xFFF), frame(LAMP, 0xFF7, STOP, group=0)]))
    assert got == {0xFFF: 1, 0xFF7: 0} and complete


async def test_single_read_ignores_another_devices_record():
    hub = Hub([], slots={0xFFF: frame(KEYPAD, 0xFFF)})
    conn = HubConnection(hub)
    await conn.start()
    try:
        assert await aldb_service.read_one_record(
            conn, Device("lamp", "44.55.66"), 0xFFF, retries=1, timeout=0.05) is None
    finally:
        await conn.stop()
