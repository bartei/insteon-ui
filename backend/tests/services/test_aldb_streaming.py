"""Reading a device's ALDB from a network that is late, lossy and noisy."""

import asyncio

import pytest

from insteon_ui.devices.base import Device
from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.protocol.checksum import i1_checksum
from insteon_ui.services import aldb_service
from insteon_ui.transport.connection import HubConnection
from insteon_ui.transport.iostream import IOStream
from insteon_ui.transport.simhub import SimDevice, SimulatedHub

LAMP, KEYPAD = "445566", "112233"
USED, STOP = 0xA2, 0x00


def frame(sender, offset, flags=USED, group=1, check=None, data3=0x01):
    data = [0, 1, offset >> 8, offset & 0xFF, 0, flags, group,
            0xAA, 0xBB, 0xCC, 0xFF, 0x1F, data3]
    if check is None:
        check = i1_checksum(0x2F, 0, data)
    return bytes.fromhex(f"0251{sender}AABBCC112f00") + bytes([*data, check])


def shifted(sender, offset):
    """A record that arrived one byte late, so it ends in its last data byte, 0,
    where the checksum belongs. It reads as an end mark at 0x010F."""
    good = frame(sender, offset, data3=0x00)
    return good[:11] + b"\x00" + good[11:-1]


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
            for i, f in enumerate(self.dump):  # one at a time, 10 ms apart
                asyncio.get_running_loop().call_later(i / 100, self._queue.put_nowait, f)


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


async def test_a_record_with_a_wrong_checksum_is_dropped():
    got, complete = await read(Hub([
        frame(LAMP, 0xFFF, group=7, check=0x55),
        frame(LAMP, 0xFFF), frame(LAMP, 0xFF7, STOP, group=0)]))
    assert got == {0xFFF: 1, 0xFF7: 0} and complete


@pytest.mark.parametrize("garbled_at", [0, 1])
async def test_a_garbled_record_that_ends_in_0_is_dropped(garbled_at):
    """0 can mean "no checksum", but not from a device that sends them, whether
    that shows before or after the garbled record."""
    dump = [frame(LAMP, 0xFFF), frame(LAMP, 0xFF7, STOP, group=0)]
    dump.insert(garbled_at, shifted(LAMP, 0xFFF))
    got, complete = await read(Hub(dump))
    assert got == {0xFFF: 1, 0xFF7: 0} and complete


async def test_a_garbled_first_record_does_not_end_the_read():
    """It passes for a whole list of one record until the next one arrives."""
    got, complete = await read(Hub([
        frame(LAMP, 0xFFF, STOP, group=7, check=0), frame(LAMP, 0xFFF),
        frame(LAMP, 0xFF7, STOP, group=0)]))
    assert got == {0xFFF: 1, 0xFF7: 0} and complete


async def test_a_garbled_record_is_dropped_even_after_a_silence():
    hub = Hub([shifted(LAMP, 0xFFF)])
    asyncio.get_running_loop().call_later(0.12, hub.dump.extend, [
        frame(LAMP, 0xFFF), frame(LAMP, 0xFF7, STOP, group=0)])
    got, complete = await read(hub)
    assert got == {0xFFF: 1, 0xFF7: 0} and complete


async def test_a_right_checksum_can_be_0():
    data3 = next(d for d in range(256)
                 if frame(LAMP, 0xFF7, STOP, data3=d)[-1] == 0)
    got, complete = await read(Hub([
        frame(LAMP, 0xFFF), frame(LAMP, 0xFF7, STOP, data3=data3)]))
    assert got == {0xFFF: 1, 0xFF7: 1} and complete


async def test_a_device_without_checksums_can_still_be_read():
    sim = SimulatedHub()
    sim.add_device(SimDevice(InsteonAddress("44.55.66"), sends_checksum=False, records=[
        (0xFFF, USED, 1, InsteonAddress("AA.BB.CC"), [0xFF, 0x1F, 0x01]),
        (0xFF7, STOP, 0, InsteonAddress("00.00.00"), [0, 0, 0])]))
    got, complete = await read(sim)
    assert got == {0xFFF: 1, 0xFF7: 0} and complete


async def test_single_read_ignores_a_garbled_record_that_ends_in_0():
    hub = Hub([frame(LAMP, 0xFFF, STOP)], slots={0xFFF: frame(LAMP, 0xFFF, group=7, check=0)})
    conn = HubConnection(hub)
    lamp = Device("lamp", "44.55.66")
    await conn.start()
    try:
        await aldb_service.read_device_db_streaming(conn, lamp, budget=1.0, silence=0.05)
        assert await aldb_service.read_one_record(
            conn, lamp, 0xFFF, retries=1, timeout=0.05) is None
    finally:
        await conn.stop()


async def test_single_read_ignores_another_devices_record():
    hub = Hub([], slots={0xFFF: frame(KEYPAD, 0xFFF)})
    conn = HubConnection(hub)
    await conn.start()
    try:
        assert await aldb_service.read_one_record(
            conn, Device("lamp", "44.55.66"), 0xFFF, retries=1, timeout=0.05) is None
    finally:
        await conn.stop()
