"""Adding a link needs the whole list: the end mark says where the link goes."""

import pytest
from fastapi.testclient import TestClient

from insteon_ui.api.app import create_app
from insteon_ui.config import AppConfig, DeviceConfig, HubConfig
from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.services import aldb_service
from insteon_ui.services.manager import InsteonManager
from insteon_ui.transport.simhub import SimulatedHub

HUB, FAN = InsteonAddress("11.11.11"), InsteonAddress("55.66.77")
END = (0x00, 0, InsteonAddress("00.00.00"), [0, 0, 0])


@pytest.fixture
def lamp(manager, monkeypatch):
    """The simulated lamp with three links. Its dump stops after the first two, and it
    doesn't answer requests for single records, except for the slots in ``sim.answers``."""
    read = aldb_service.read_device_db_streaming
    monkeypatch.setattr(aldb_service, "read_device_db_streaming", lambda conn, dev, **kw: read(
        conn, dev, **{**kw, "budget": 0.2, "silence": 0.05}))
    sim = manager[1]
    answer = sim._device_ext
    sim.deaf, sim.answers = True, set()
    monkeypatch.setattr(sim, "_device_ext", lambda dev, msg, c1: None if (
        sim.deaf and msg.get_byte("userData2") == 0 and msg.get_byte("userData5") == 1
        and msg.get_byte("userData3") << 8 | msg.get_byte("userData4") not in sim.answers
    ) else answer(dev, msg, c1))
    lamp = sim.devices["22.33.44"]
    lamp.records = [
        (0xFFF, 0xE2, 1, HUB, [3, 28, 1]), (0xFF7, 0xE2, 2, HUB, [3, 28, 2]),
        (0xFEF, 0xE2, 3, HUB, [3, 28, 3]), (0xFE7, *END)]
    lamp.dump_order = lambda: sorted(lamp.records, key=lambda r: -r[0])[:2]
    return lamp


@pytest.fixture
async def outdated(manager, lamp):
    """The app has a complete list saved with the first link only. The others were added
    since, and reading the lamp again fails."""
    mgr, _ = manager
    now = lamp.records
    lamp.records = [now[0], (0xFF7, *END)]
    assert (await mgr.read_device("lamp"))["sane"]
    lamp.records = now
    lamp.dump_order = lambda: now[1:]
    assert not (await mgr.read_device("lamp"))["sane"]
    return lamp


async def test_linking_after_an_incomplete_read_writes_nothing(manager, lamp):
    mgr, _ = manager
    before = list(lamp.records)
    with pytest.raises(ValueError, match="read"):
        await mgr.link("lamp", "fan", 9)
    assert lamp.records == before


async def test_neither_side_is_linked_if_one_can_not_be_read(manager, lamp):
    mgr, sim = manager
    fan = sim.devices["55.66.77"]
    before = list(fan.records)
    with pytest.raises(ValueError, match="read"):
        await mgr.link("fan", "lamp", 9)
    assert fan.records == before


async def test_a_new_link_stays_pending_after_an_incomplete_read(manager, lamp):
    mgr, sim = manager
    before = list(lamp.records)
    mgr.edit_link("lamp", "fan", 9)
    result = await mgr.write_device("lamp")
    assert lamp.records == before
    assert result["writes"] == 0 and result["expected"] == 1
    assert mgr.device_pending("lamp") == 1

    del lamp.dump_order  # now the whole list arrives
    sim.deaf = False
    await mgr.write_device("lamp")
    assert [r[2] for r in lamp.dump_order() if r[1] & 0x80] == [1, 2, 3, 9]
    assert lamp.dump_order()[-1][1] == 0x00


async def test_a_link_can_still_be_removed_after_an_incomplete_read(manager, lamp):
    """The record's own position is known, and the device can confirm it."""
    mgr, sim = manager
    sim.answers = {0xFF7}
    assert await mgr.remove_link_record("lamp", "11.11.11", 2, True) == 1
    assert [r[1] & 0x80 for r in lamp.records if r[0] == 0xFF7] == [0]
    assert len(lamp.records) == 4


async def test_a_new_link_stays_pending_if_the_saved_list_may_be_outdated(manager, outdated):
    mgr, _ = manager
    before = list(outdated.records)
    mgr.edit_link("lamp", "fan", 9)
    assert (await mgr.write_all())["devices"][0]["writes"] == 0
    assert outdated.records == before and mgr.device_pending("lamp") == 1


async def test_a_write_behind_the_saved_list_does_not_spoil_it(manager, outdated):
    """The read before the write only gets link 3, behind the end mark of the saved list."""
    mgr, sim = manager
    outdated.dump_order = lambda: outdated.records[2:3]
    sim.answers = {0xFEF}
    mgr.edit_link("lamp", "fan", 9)
    await mgr.write_device("lamp")
    mgr.edit_remove_record("lamp", str(HUB), 3, True)
    assert (await mgr.write_device("lamp"))["writes"] == 1

    del outdated.dump_order  # now the whole list arrives
    sim.deaf = False
    assert (await mgr.read_device("lamp"))["sane"]
    assert [r["group"] for r in mgr.working_records("lamp")["records"]] == [1, 2]


async def test_the_slot_editor_refuses_a_list_that_may_be_outdated(manager, outdated):
    mgr, _ = manager
    before = list(outdated.records)
    assert not mgr.aldb_rows("lamp")["complete"]
    with pytest.raises(ValueError, match="read"):
        await mgr.write_aldb_slots("lamp", [{
            "offset": "0x0ff7", "addr": str(FAN), "group": 9, "type": 0xE2,
            "data": [3, 28, 9]}])
    assert outdated.records == before


def test_the_api_answers_409(tmp_path, monkeypatch):
    async def incomplete(conn, dev, **kw):
        return dev.db, False

    monkeypatch.setattr(aldb_service, "read_device_db_streaming", incomplete)
    config = AppConfig(
        hub=HubConfig(kind="sim"), modem_address="11.11.11", data_dir=str(tmp_path),
        devices=[DeviceConfig(name="lamp", address="22.33.44", model="2477D"),
                 DeviceConfig(name="modem", address="11.11.11", model="2413U")])
    mgr = InsteonManager(config, stream_factory=SimulatedHub)
    with TestClient(create_app(mgr)) as client:
        r = client.post("/api/links", json={
            "controller": "lamp", "responder": "modem", "group": 9})
    assert r.status_code == 409 and "incomplete" in r.json()["detail"]


@pytest.fixture
async def reused(manager, lamp):
    """The app has two links saved. The second was deleted elsewhere since and its slot
    used for another one, and reading the lamp again failed. The user removes the second."""
    mgr, sim = manager
    lamp.dump_order = lambda: lamp.records
    lamp.records = [(0xFFF, 0xE2, 1, HUB, [3, 28, 1]), (0xFF7, 0xE2, 5, FAN, [3, 28, 5]),
                    (0xFEF, *END)]
    assert (await mgr.read_device("lamp"))["sane"]
    lamp.records[1] = (0xFF7, 0xE2, 7, FAN, [3, 28, 7])
    lamp.dump_order = lambda: []
    assert not (await mgr.read_device("lamp"))["sane"]
    mgr.edit_remove_record("lamp", str(FAN), 5, True)
    return lamp


async def test_a_removal_does_not_hit_a_link_that_took_the_slot(manager, reused):
    mgr, _ = manager
    before = list(reused.records)
    reused.dump_order = lambda: reused.records  # it answers again
    assert (await mgr.write_device("lamp"))["writes"] == 0
    assert reused.records == before
    assert mgr.device_pending("lamp") == 0
    assert [r["group"] for r in mgr.working_records("lamp")["records"]] == [1, 7]


async def test_the_saved_list_is_kept_if_it_can_not_be_read_before_a_write(manager, reused):
    mgr, _ = manager
    before = list(reused.records)
    assert (await mgr.write_device("lamp"))["writes"] == 0
    assert reused.records == before
    assert mgr.device_pending("lamp") == 1 and mgr.aldb_rows("lamp")["count"] == 3


async def test_what_was_written_is_saved_after_an_incomplete_read(manager, reused):
    """The read before the write gets only the record to remove."""
    mgr, sim = manager
    sim.answers = {0xFF7}
    reused.records[1] = (0xFF7, 0xE2, 5, FAN, [3, 28, 5])
    reused.dump_order = lambda: reused.records[1:2]
    assert (await mgr.write_device("lamp"))["writes"] == 1
    assert mgr.device_pending("lamp") == 0
    rows = mgr.aldb_rows("lamp")
    assert rows["count"] == 3 and not rows["complete"]
    assert not mgr.raw_dbs["lamp"].record_at(0xFF7).is_valid()
