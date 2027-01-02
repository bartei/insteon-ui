"""Writing links over a network that loses writes and delivers other devices' replies."""

import pytest

from insteon_ui.devices.linkdb import LinkRecord
from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.services import aldb_service

HUB = "11.11.11"
LAMP, FAN = "22.33.44", "55.66.77"
TOP, SECOND, THIRD = 0x0FFF, 0x0FF7, 0x0FEF


@pytest.fixture
async def lamp(manager, monkeypatch):
    """The lamp with one link, read by the app. Unanswered requests give up quickly."""
    mgr, sim = manager
    device = sim.devices[LAMP]
    device.set_record(TOP, 0xE2, 1, HUB, [3, 28, 1])
    device.set_record(SECOND, 0x00, 0, "00.00.00", [0, 0, 0])
    request = mgr.conn.request
    monkeypatch.setattr(mgr.conn, "request",
                        lambda msg, match, timeout=5.0: request(msg, match, 0.02))
    await mgr.read_device("lamp")
    return device


def links(device):
    """The groups the device itself sees: down to its first end mark."""
    by_offset = {r[0]: r for r in device.records}
    groups, offset = [], TOP
    while True:
        assert offset in by_offset, "the list runs on without an end mark"
        _, flags, group, _, _ = by_offset[offset]
        if not flags & 0x02:
            return groups
        groups.append(group)
        offset -= 8


async def test_write_keeps_the_end_mark_if_the_new_one_is_lost(manager, lamp):
    mgr, _ = manager
    lamp.lost_writes = {THIRD}
    mgr.edit_link("lamp", "modem", 9)
    result = await mgr.write_device("lamp")
    assert links(lamp) == [1]
    assert result["writes"] == 0 and mgr.device_pending("lamp") == 1

    lamp.lost_writes = set()
    await mgr.write_device("lamp")
    assert links(lamp) == [1, 9]
    assert mgr.device_pending("lamp") == 0


async def test_a_link_that_was_not_written_is_not_counted(manager, lamp):
    """The first append is two records. They must not make up for the second one."""
    mgr, _ = manager
    lamp.lost_writes = {THIRD - 8}
    for group in (9, 10):
        mgr.edit_link("lamp", "modem", group)
    result = await mgr.write_device("lamp")
    assert links(lamp) == [1, 9]
    assert result["writes"] == 1 and result["expected"] == 2


async def test_linking_keeps_the_end_mark_if_the_new_one_is_lost(manager, lamp):
    mgr, _ = manager
    lamp.lost_writes = {THIRD}
    result = await mgr.link("lamp", "modem", 9)
    assert links(lamp) == [1]
    assert result["controller_writes"] == 0


async def test_a_half_done_append_is_finished_by_the_next_write(manager, lamp):
    """The new end mark arrived but the link didn't, so the old end mark still ends the
    list. A link written below it would never be seen by the device."""
    mgr, _ = manager
    lamp.lost_writes = {SECOND}
    mgr.edit_link("lamp", "modem", 9)
    await mgr.write_device("lamp")
    assert links(lamp) == [1]
    assert mgr.device_pending("lamp") == 1

    lamp.lost_writes = set()
    await mgr.write_device("lamp")
    assert links(lamp) == [1, 9]
    assert mgr.device_pending("lamp") == 0


@pytest.mark.parametrize(("sender", "command"), [(FAN, 0x2F), (LAMP, 0x19)])
async def test_only_the_written_device_confirms_a_write(manager, lamp, monkeypatch,
                                                        sender, command):
    mgr, sim = manager
    lamp.lost_writes = {SECOND}
    handle = sim._handle

    def late_ack(msg):
        handle(msg)
        sim._emit_std_recv(sender, sim.modem_addr, 0x20, command, 0x00)

    monkeypatch.setattr(sim, "_handle", late_ack)
    record = LinkRecord(SECOND, InsteonAddress(HUB), 0xE2, 9, [3, 28, 9])
    assert await aldb_service.apply_device_plan(
        mgr.conn, mgr.get_device("lamp"), [record]) == 0


def late_acks(sim, monkeypatch, *kinds):
    """A device confirms reads and writes with the same ACK. Here the ACK for each request
    of the given kinds ("read", "write") also arrives late: just after the next write."""
    handle, owed = sim._handle, []

    def handle_and_ack(msg):
        handle(msg)
        if msg.get_command_number() != 0x62 or msg.get_byte("command1") != 0x2F:
            return
        kind = "write" if msg.get_byte("userData2") == 0x02 else "read"
        device = msg.get_address("toAddress")
        if kind == "write":
            for sender in owed:
                sim._emit_std_recv(sender, sim.modem_addr, 0x20, 0x2F, 0x00)
            owed.clear()
        if kind in kinds:
            owed.append(device)

    monkeypatch.setattr(sim, "_handle", handle_and_ack)


async def test_the_ack_of_a_read_does_not_confirm_the_new_end_mark(manager, lamp, monkeypatch):
    mgr, sim = manager
    late_acks(sim, monkeypatch, "read")
    lamp.lost_writes = {THIRD}
    result = await mgr.link("lamp", "modem", 9)  # reads the lamp, then writes at once
    assert links(lamp) == [1]
    assert result["controller_writes"] == 0


async def test_an_old_link_in_the_new_slot_is_not_an_end_mark(manager, lamp, monkeypatch):
    mgr, sim = manager
    lamp.set_record(THIRD, 0xA2, 7, HUB, [3, 28, 7])  # left over from a longer list
    late_acks(sim, monkeypatch, "read")
    await aldb_service.read_one_record(mgr.conn, mgr.get_device("lamp"), TOP)
    lamp.lost_writes = {THIRD}
    mgr.edit_link("lamp", "modem", 9)
    await mgr.write_device("lamp")
    assert links(lamp) == [1]
    assert mgr.device_pending("lamp") == 1


@pytest.mark.parametrize("kinds", [["write"], ["read"], ["read", "write"]])
async def test_a_repeated_ack_does_not_confirm_the_link(manager, lamp, monkeypatch, kinds):
    """The end mark arrived, the link got lost, and an earlier request is confirmed again."""
    mgr, sim = manager
    late_acks(sim, monkeypatch, *kinds)
    lamp.lost_writes = {SECOND}
    mgr.edit_link("lamp", "modem", 9)
    await mgr.write_device("lamp")
    assert links(lamp) == [1]
    assert mgr.device_pending("lamp") == 1

    lamp.lost_writes = set()
    await mgr.write_device("lamp")
    assert links(lamp) == [1, 9]
    assert mgr.device_pending("lamp") == 0


@pytest.mark.parametrize("change", [
    lambda mgr: mgr.edit_remove_record("lamp", HUB, 1, False),
    lambda mgr: mgr.edit_level("lamp", HUB, 1, 128, 28, 1),
], ids=["remove", "level"])
async def test_a_repeated_ack_does_not_confirm_a_change(manager, lamp, monkeypatch, change):
    """The write got lost, and the read before it is confirmed again."""
    mgr, sim = manager
    lamp.set_record(TOP, 0xA2, 1, HUB, [255, 28, 1])
    mgr.raw_dbs.clear()
    await mgr.read_device("lamp")
    before = list(lamp.records)
    late_acks(sim, monkeypatch, "read")
    await aldb_service.read_one_record(mgr.conn, mgr.get_device("lamp"), TOP)
    lamp.lost_writes = {TOP}
    change(mgr)
    assert (await mgr.write_device("lamp"))["writes"] == 0
    assert lamp.records == before and mgr.device_pending("lamp") == 1


async def test_a_repeated_ack_does_not_confirm_a_slot(manager, lamp, monkeypatch):
    mgr, sim = manager
    late_acks(sim, monkeypatch, "read")
    await aldb_service.read_one_record(mgr.conn, mgr.get_device("lamp"), TOP)
    lamp.lost_writes = {TOP}
    result = await mgr.write_aldb_slots("lamp", [
        {"offset": TOP, "addr": HUB, "group": 9, "type": 0xE2, "data": [3, 28, 9]}])
    assert result["written"] == 0 and result["failed"] == [TOP]
    assert mgr.aldb_rows("lamp")["rows"][0]["group"] == 1


async def test_a_removal_without_an_answer_to_the_read_stays_pending(manager, lamp, monkeypatch):
    """It arrived, but the app can't know. Writing again finds that out."""
    mgr, _ = manager
    read = aldb_service.read_one_record

    async def silent_once_written(*args, **kw):
        return None if lamp.dump_order()[0][1] == 0x22 else await read(*args, **kw)

    mgr.edit_remove_record("lamp", HUB, 1, True)
    with monkeypatch.context() as m:
        m.setattr(aldb_service, "read_one_record", silent_once_written)
        assert (await mgr.write_device("lamp"))["writes"] == 0
    assert lamp.dump_order()[0][1] == 0x22 and mgr.device_pending("lamp") == 1

    assert (await mgr.write_device("lamp"))["writes"] == 1
    assert mgr.device_pending("lamp") == 0


async def test_removing_several_links_stops_at_the_first_unconfirmed_one(manager, lamp):
    mgr, _ = manager
    lamp.set_record(SECOND, 0xA2, 2, HUB, [255, 28, 1])
    lamp.set_record(THIRD, 0x00, 0, "00.00.00", [0, 0, 0])
    lamp.lost_writes = {TOP}
    assert await mgr.remove_device_links("lamp", HUB) == 0
    assert [r[1] for r in lamp.dump_order()] == [0xE2, 0xA2, 0x00]

    lamp.lost_writes = set()
    assert await mgr.remove_device_links("lamp", HUB) == 2
    assert [r[1] & 0x80 for r in lamp.dump_order()] == [0, 0, 0]
