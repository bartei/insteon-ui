"""A write can find links the app didn't know. Only the user's own changes are pending."""

import pytest

from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.services import aldb_service
from insteon_ui.transport.simhub import _ModemRecord

HUB, FAN = InsteonAddress("11.11.11"), InsteonAddress("55.66.77")
END = (0x00, 0, InsteonAddress("00.00.00"), [0, 0, 0])


def link(offset, group):
    return (offset, 0xE2, group, HUB, [3, 28, group])


@pytest.fixture
def lamp(manager, monkeypatch):
    """The simulated lamp, with links on groups 1, 2 and 3."""
    read = aldb_service.read_device_db_streaming
    monkeypatch.setattr(aldb_service, "read_device_db_streaming", lambda conn, dev, **kw: read(
        conn, dev, **{**kw, "budget": 0.2, "silence": 0.05}))
    lamp = manager[1].devices["22.33.44"]
    lamp.records = [link(0xFFF, 1), link(0xFF7, 2), link(0xFEF, 3), (0xFE7, *END)]
    return lamp


async def read_only_the_first_two(mgr, lamp):
    whole = lamp.records
    lamp.records = whole[:2]
    assert not (await mgr.read_device("lamp"))["sane"]
    lamp.records = whole


def groups(lamp):
    return [r[2] for r in lamp.dump_order() if r[1] & 0x80]


def pending(mgr):
    return [(e["action"], e["group"]) for e in mgr.diff() if e["device"] == "lamp"]


async def test_links_missed_by_an_incomplete_read_are_not_removed(manager, lamp):
    mgr, _ = manager
    await read_only_the_first_two(mgr, lamp)
    mgr.edit_link("lamp", "fan", 9)
    await mgr.write_device("lamp")
    assert groups(lamp) == [1, 2, 3, 9] and pending(mgr) == []
    assert [r["group"] for r in mgr.working_records("lamp")["records"]] == [1, 2, 3, 9]
    await mgr.write_device("lamp")
    assert groups(lamp) == [1, 2, 3, 9]


async def test_links_of_a_device_that_was_never_read_are_not_removed(manager, lamp):
    mgr, _ = manager
    mgr.edit_link("lamp", "fan", 9)
    await mgr.write_all()
    await mgr.write_all()
    assert groups(lamp) == [1, 2, 3, 9] and pending(mgr) == []


async def test_a_removal_by_the_user_stays_pending_until_it_is_written(
        manager, lamp, monkeypatch):
    mgr, sim = manager
    await read_only_the_first_two(mgr, lamp)
    mgr.edit_remove_record("lamp", str(HUB), 2, True)

    async def lost(*args, **kw):
        return 0

    with monkeypatch.context() as m:
        m.setattr(aldb_service, "apply_device_plan", lost)
        await mgr.write_device("lamp")
    assert groups(lamp) == [1, 2, 3] and pending(mgr) == [("remove", 2)]
    await mgr.write_device("lamp")
    assert groups(lamp) == [1, 3] and pending(mgr) == []


async def test_a_link_removed_on_the_device_does_not_come_back(manager, lamp):
    mgr, _ = manager
    await read_only_the_first_two(mgr, lamp)
    lamp.records = [link(0xFFF, 1), (0xFF7, 0x22, 2, HUB, [3, 28, 2]), *lamp.records[2:]]
    mgr.edit_link("lamp", "fan", 9)
    await mgr.write_device("lamp")
    assert pending(mgr) == []
    await mgr.write_device("lamp")
    assert sorted(groups(lamp)) == [1, 3, 9]


async def test_a_level_changed_on_the_device_is_not_set_back(manager, lamp):
    mgr, _ = manager
    await read_only_the_first_two(mgr, lamp)
    lamp.records[1] = (0xFF7, 0xE2, 2, HUB, [200, 28, 2])
    mgr.edit_link("lamp", "fan", 9)
    await mgr.write_device("lamp")
    assert pending(mgr) == [] and lamp.records[1][4] == [200, 28, 2]


async def test_links_missed_by_the_read_before_a_write_are_kept(manager, lamp):
    """That read can get less than the one before it."""
    mgr, _ = manager
    await read_only_the_first_two(mgr, lamp)
    mgr.edit_remove_record("lamp", str(HUB), 1, True)
    lamp.records = lamp.records[:1]  # only the link to remove
    await mgr.write_device("lamp")
    assert groups(lamp) == [] and pending(mgr) == []
    assert [r["group"] for r in mgr.working_records("lamp")["records"]] == [2]


async def test_links_added_with_the_slot_editor_are_not_removed(manager, lamp):
    mgr, _ = manager
    assert (await mgr.read_device("lamp"))["sane"]
    await mgr.write_aldb_slots("lamp", [
        {"offset": "0x0fe7", "addr": str(HUB), "group": 4, "type": 0xE2, "data": [3, 28, 4]},
        {"offset": "0x0fdf", "addr": "00.00.00", "group": 0, "type": 0, "data": [0, 0, 0]}])
    for group in (9, 10):
        mgr.edit_link("lamp", "fan", group)
        await mgr.write_device("lamp")
    assert groups(lamp) == [1, 2, 3, 4, 9, 10] and pending(mgr) == []


async def test_links_added_on_the_hub_are_not_removed(manager):
    mgr, sim = manager
    await mgr.read_device("modem")
    sim.modem_records.append(_ModemRecord(FAN, 5, 0xE2, [0, 0, 5], True))
    mgr.edit_link("modem", "lamp", 9)
    await mgr.write_device("modem")
    assert sorted(r.group for r in sim.modem_records) == [5, 9]
    assert mgr.device_pending("modem") == 0
