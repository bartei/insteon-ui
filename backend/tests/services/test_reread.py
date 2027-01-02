"""Reading a device again: changes made elsewhere show up, a failed read loses nothing."""

import functools

import pytest

from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.services import aldb_service

HUB, FAN = InsteonAddress("11.11.11"), InsteonAddress("55.66.77")
STOP = (0x00, 0, InsteonAddress("00.00.00"), [0, 0, 0])


def link(offset, addr, group=1):
    return (offset, 0xA2, group, addr, [0xFF, 0x1F, 0x01])


@pytest.fixture
def lamp(manager, monkeypatch):
    """The simulated lamp, with one link; reads that get no answer give up quickly."""
    monkeypatch.setattr(aldb_service, "read_device_db_streaming", functools.partial(
        aldb_service.read_device_db_streaming, budget=0.2, silence=0.05))
    lamp = manager[1].devices["22.33.44"]
    lamp.records = [link(0xFFF, HUB), (0xFF7, *STOP)]
    return lamp


def linked(mgr):
    return {str(link.addr) for link in mgr.working["lamp"]}


async def test_a_link_added_elsewhere_shows_up(manager, lamp):
    mgr, _ = manager
    await mgr.read_device("lamp")
    lamp.records = [link(0xFFF, HUB), link(0xFF7, FAN), (0xFEF, *STOP)]
    res = await mgr.read_device("lamp")
    assert res["sane"] and linked(mgr) == {"11.11.11", "55.66.77"}


async def test_a_link_removed_elsewhere_goes_away(manager, lamp):
    mgr, _ = manager
    await mgr.read_device("lamp")
    lamp.records = [(0xFFF, *STOP)]
    res = await mgr.read_all()
    assert all(d["sane"] for d in res["devices"]) and linked(mgr) == set()


async def test_a_failed_read_keeps_the_saved_list_and_unsaved_edits(manager, lamp):
    mgr, sim = manager
    await mgr.read_device("lamp")
    mgr.working["lamp"].clear()  # an unsaved edit: the link is to be removed
    del sim.devices["22.33.44"]
    res = await mgr.read_device("lamp")
    assert not res["sane"] and not mgr.working_records("lamp")["complete"]
    assert mgr.aldb_rows("lamp")["count"] == 2
    assert mgr.working["lamp"] == [] and len(mgr.baseline["lamp"]) == 1


async def test_an_incomplete_list_is_continued(manager, lamp):
    mgr, _ = manager
    whole = [link(0xFFF, HUB), link(0xFF7, FAN), link(0xFEF, HUB, 2), (0xFE7, *STOP)]
    lamp.records = whole[:3]  # the end mark doesn't come through
    assert not (await mgr.read_device("lamp"))["sane"]
    lamp.records = [whole[0], *whole[2:]]  # and the next time, the second link doesn't
    res = await mgr.read_device("lamp")
    assert res["sane"] and linked(mgr) == {"11.11.11", "55.66.77"}
