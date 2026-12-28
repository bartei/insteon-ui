"""Writing links when the app's saved list is older than the device's own list."""

import pytest

from insteon_ui.services import aldb_service
from insteon_ui.services.manager import InsteonManager
from insteon_ui.services.scenes import Scene, SceneMember

HUB = "11.11.11"
LAMP, FAN = "22.33.44", "55.66.77"
SLOTS = [0x0FFF - 8 * i for i in range(8)]


@pytest.fixture
async def lamp(manager, monkeypatch):
    """The lamp with one link, read by the app. Unanswered requests give up quickly."""
    mgr, sim = manager
    device = sim.devices[LAMP]
    fill(device, 1)
    request = mgr.conn.request
    monkeypatch.setattr(mgr.conn, "request",
                        lambda msg, match, timeout=5.0: request(msg, match, 0.02))
    await mgr.read_device("lamp")
    return device


def fill(device, *groups):
    """Give the device these links to the hub, then an end mark. None is a free slot."""
    for offset, group in zip(SLOTS, groups, strict=False):
        device.set_record(offset, 0xE2 if group else 0x22, group or 0, HUB, [3, 28, group or 0])
    device.set_record(SLOTS[len(groups)], 0x00, 0, "00.00.00", [0, 0, 0])


def links(device):
    """The groups in use, down to the first end mark."""
    by_offset = {r[0]: r for r in device.records}
    groups = []
    for offset in SLOTS:
        _, flags, group, _, _ = by_offset[offset]
        if not flags & 0x02:
            return groups
        if flags & 0x80:
            groups.append(group)
    raise AssertionError("no end mark")


def slot(offset, group, flags=0xE2):
    return {"offset": offset, "addr": HUB if group else "00.00.00", "group": group,
            "type": flags, "data": [3, 28, group]}


async def write_twice(mgr):
    """The second write shows whether the first left something wrong pending."""
    for _ in range(2):
        await mgr.write_device("lamp")
    assert mgr.device_pending("lamp") == 0


# --- the app's own direct writes -------------------------------------------

async def test_a_write_after_linking_keeps_the_new_link(manager, lamp):
    mgr, _ = manager
    await mgr.link("lamp", "modem", 5)
    mgr.edit_link("lamp", "modem", 9)
    await write_twice(mgr)
    assert links(lamp) == [1, 5, 9]


async def test_a_write_after_applying_a_scene_keeps_its_links(manager, lamp):
    mgr, _ = manager
    mgr.save_scene(Scene(name="evening", group=5,
                         members=[SceneMember(device="lamp", role="responder", data=[255, 28, 1])]))
    await mgr.apply_scene("evening")
    mgr.edit_link("lamp", "modem", 9)
    await write_twice(mgr)
    assert links(lamp) == [1, 5, 9]


async def test_a_hub_write_after_applying_a_scene_keeps_its_links(manager, lamp):
    mgr, sim = manager
    await mgr.read_device("modem")
    mgr.save_scene(Scene(name="evening", group=5, members=[
        SceneMember(device="lamp", role="responder", data=[255, 28, 1])]))
    await mgr.apply_scene("evening")
    mgr.edit_link("modem", "fan", 9)
    for _ in range(2):
        await mgr.write_device("modem")
    assert mgr.device_pending("modem") == 0
    assert {r.group for r in sim.modem_records} == {5, 9}


async def test_a_change_to_a_link_that_is_gone_does_not_add_it(manager, lamp):
    mgr, _ = manager
    lamp.set_record(SLOTS[0], 0xA2, 1, HUB, [255, 28, 1])
    mgr.raw_dbs.clear()
    await mgr.read_device("lamp")
    mgr.edit_level("lamp", HUB, 1, 128, 28, 1)
    lamp.set_record(SLOTS[0], 0x22, 1, HUB, [255, 28, 1])  # removed by another program
    await mgr.link("lamp", "modem", 5)
    await write_twice(mgr)
    assert links(lamp) == [5]


async def test_linking_keeps_unwritten_changes_pending(manager, lamp):
    mgr, _ = manager
    mgr.edit_link("lamp", "modem", 9)
    mgr.edit_remove_record("lamp", HUB, 1, True)
    await mgr.link("lamp", "modem", 5)
    assert mgr.device_pending("lamp") == 2
    await write_twice(mgr)
    assert links(lamp) == [5, 9]


@pytest.mark.parametrize("remove", [
    lambda mgr: mgr.unlink("lamp", "modem", 1),
    lambda mgr: mgr.remove_device_links("lamp", HUB),
    lambda mgr: mgr.remove_link_record("lamp", HUB, 1, True),
], ids=["unlink", "remove_device_links", "remove_link_record"])
async def test_a_removed_link_is_gone_from_the_saved_list(manager, lamp, remove):
    mgr, _ = manager
    await remove(mgr)
    assert mgr.working_records("lamp")["records"] == []
    assert [row["in_use"] for row in mgr.aldb_rows("lamp")["rows"]] == [False, False]
    mgr.edit_link("lamp", "modem", 9)
    await write_twice(mgr)
    assert links(lamp) == [9]


async def test_a_new_level_is_in_the_saved_list(manager, lamp):
    mgr, _ = manager
    lamp.set_record(SLOTS[0], 0xA2, 1, HUB, [255, 28, 1])
    await mgr.set_link_level("lamp", HUB, 1, 128)
    assert mgr.working_records("lamp")["records"][0]["data"] == [128, 28, 1]
    assert mgr.aldb_rows("lamp")["rows"][0]["data"] == [128, 28, 1]


def cut_reads(monkeypatch, *missing):
    """Full reads of a device don't get these slots."""
    read = aldb_service.read_device_db_streaming

    async def cut(conn, device, **kw):
        db, _ = await read(conn, device, **kw)
        for offset in missing:
            db.records.pop(offset, None)
        device.last_aldb_complete = False
        return db, False

    monkeypatch.setattr(aldb_service, "read_device_db_streaming", cut)


async def test_linking_after_an_incomplete_read_overwrites_nothing(manager, lamp, monkeypatch):
    mgr, _ = manager
    fill(lamp, 1, 2)
    cut_reads(monkeypatch, SLOTS[2])  # without the end mark, link 2 looks like the last slot
    with pytest.raises(ValueError):
        await mgr.link("lamp", "modem", 9)
    assert links(lamp) == [1, 2]


async def test_a_write_after_an_incomplete_read_overwrites_nothing(manager, lamp, monkeypatch):
    mgr, _ = manager
    fill(lamp, 1, 2, 3)
    mgr.raw_dbs.clear()
    with monkeypatch.context() as m:
        cut_reads(m, SLOTS[3])
        mgr.edit_link("lamp", "modem", 9)
        assert (await mgr.write_device("lamp"))["writes"] == 0
        assert links(lamp) == [1, 2, 3]
    assert len(mgr.raw_dbs["lamp"].records) == 3
    lamp.records = [r for r in lamp.records if r[0] != SLOTS[1]]  # not sent this time
    assert (await mgr.read_device("lamp"))["sane"]  # with the records it already had


async def test_an_incomplete_read_does_not_replace_the_saved_list(manager, lamp, monkeypatch):
    mgr, _ = manager
    fill(lamp, 1, 2)
    mgr.raw_dbs.clear()
    await mgr.read_device("lamp")
    cut_reads(monkeypatch, SLOTS[2])
    assert await mgr.remove_link_record("lamp", HUB, 1, True) == 1
    assert [row["in_use"] for row in mgr.aldb_rows("lamp")["rows"]] == [False, True, False]


@pytest.mark.parametrize("change", [
    lambda mgr: mgr.remove_link_record("lamp", HUB, 2, False),
    lambda mgr: mgr.set_link_level("lamp", HUB, 2, 128),
], ids=["remove", "level"])
@pytest.mark.parametrize("now", [2, 7])
async def test_the_last_link_of_an_incomplete_read_is_checked(manager, lamp, monkeypatch,
                                                              change, now):
    """The read breaks off after link 2, and another program can use its slot right then."""
    mgr, _ = manager
    fill(lamp, 1, 2, 3)
    lamp.set_record(SLOTS[1], 0xA2, 2, HUB, [255, 28, 1])
    cut_reads(monkeypatch, *SLOTS[2:])
    read = aldb_service.read_device_db_streaming

    async def read_then_change(*args, **kw):
        result = await read(*args, **kw)
        lamp.set_record(SLOTS[1], 0xA2, now, HUB, [255, 28, 1])
        return result

    monkeypatch.setattr(aldb_service, "read_device_db_streaming", read_then_change)
    if now == 2:
        assert await change(mgr) == 1
        return
    with pytest.raises(ValueError, match="make the change again"):
        await change(mgr)
    assert links(lamp) == [1, 7, 3]


async def test_a_write_behind_the_saved_list_makes_it_outdated(manager, lamp, monkeypatch):
    """The app only knows link 1, and the incomplete read finds link 3 behind its end mark."""
    mgr, _ = manager
    fill(lamp, 1, 2, 3)
    with monkeypatch.context() as m:
        cut_reads(m, SLOTS[3])
        assert await mgr.remove_link_record("lamp", HUB, 3, True) == 1
    assert (await mgr.read_device("lamp"))["sane"]
    assert [r["group"] for r in mgr.working_records("lamp")["records"]] == [1, 2]


async def test_an_incomplete_read_of_an_unknown_device_is_not_saved(manager, lamp, monkeypatch):
    mgr, _ = manager
    mgr.raw_dbs.clear()
    cut_reads(monkeypatch, SLOTS[1])
    assert await mgr.remove_link_record("lamp", HUB, 1, True) == 1
    assert "lamp" not in mgr.raw_dbs


async def test_an_incomplete_read_is_not_taken_for_a_complete_one(manager, lamp, monkeypatch):
    """The reader can know better, even if the records look like a whole list."""
    mgr, _ = manager
    mgr.read_status["lamp"] = False
    cut_reads(monkeypatch)
    assert await mgr.remove_link_record("lamp", HUB, 1, True) == 1
    assert mgr.read_status["lamp"] is False
    assert [row["in_use"] for row in mgr.aldb_rows("lamp")["rows"]] == [False, False]


# --- links added on the device, or by another program ----------------------

@pytest.mark.parametrize("now", [[1, 7], [1, 7, 8], [1, None, 8]])
async def test_a_link_the_app_has_not_read_is_not_overwritten(manager, lamp, now):
    mgr, _ = manager
    fill(lamp, *now)
    before = list(lamp.records)
    mgr.edit_link("lamp", "modem", 9)
    mgr.edit_remove_record("lamp", HUB, 1, True)
    for _ in range(2):  # trying again doesn't help, reading the device does
        result = await mgr.write_device("lamp")
        assert result["writes"] == 0 and "make the change again" in result["error"]
        assert lamp.records == before
        assert mgr.device_pending("lamp") == 2

    assert (await mgr.read_device("lamp"))["sane"]
    mgr.edit_link("lamp", "modem", 9)
    result = await mgr.write_device("lamp")
    assert "error" not in result
    await write_twice(mgr)
    assert sorted(links(lamp)) == sorted([*filter(None, now), 9])


@pytest.mark.parametrize("change", [
    lambda mgr: mgr.edit_remove_record("lamp", HUB, 1, False),
    lambda mgr: mgr.edit_level("lamp", HUB, 1, 128, 28, 1),
], ids=["remove", "level"])
async def test_a_link_that_took_the_slot_of_a_known_one_is_kept(manager, lamp, change):
    mgr, _ = manager
    lamp.set_record(SLOTS[0], 0xA2, 1, HUB, [255, 28, 1])
    mgr.raw_dbs.clear()
    await mgr.read_device("lamp")
    lamp.set_record(SLOTS[0], 0xA2, 7, HUB, [255, 28, 1])
    before = list(lamp.records)
    change(mgr)
    result = await mgr.write_device("lamp")
    assert lamp.records == before
    assert result["writes"] == 0 and "make the change again" in result["error"]


async def fails(conn, device, **kw):
    raise OSError("the hub is gone")


@pytest.mark.parametrize("missing", [SLOTS[1:], SLOTS, None],
                         ids=["incomplete", "no answer", "error"])
async def test_a_failed_read_keeps_an_outdated_list_and_the_changes(manager, lamp, monkeypatch,
                                                                    missing):
    mgr, _ = manager
    fill(lamp, 1, 7)
    before = list(lamp.records)
    mgr.edit_link("lamp", "modem", 9)
    await mgr.write_device("lamp")
    rows = mgr.aldb_rows("lamp")["rows"]
    with monkeypatch.context() as m:
        if missing:
            cut_reads(m, *missing)
        else:
            m.setattr(aldb_service, "read_device_db_streaming", fails)
        result = await mgr.read_device("lamp")
    assert not result["sane"] and result["error"]
    for saved in (mgr, InsteonManager(mgr.config)):  # also after a restart
        assert saved.aldb_rows("lamp")["rows"] == rows
        assert saved.device_pending("lamp") == 1

    result = await mgr.write_device("lamp")  # still outdated
    assert result["writes"] == 0 and "make the change again" in result["error"]
    assert lamp.records == before

    assert (await mgr.read_device("lamp"))["sane"]
    assert [r["group"] for r in mgr.working_records("lamp")["records"]] == [1, 7]
    mgr.edit_link("lamp", "modem", 9)
    await write_twice(mgr)
    assert links(lamp) == [1, 7, 9]


async def test_a_free_slot_that_was_filled_is_not_overwritten(manager, lamp):
    mgr, _ = manager
    fill(lamp, 1, None, 3)
    mgr.raw_dbs.clear()
    await mgr.read_device("lamp")
    fill(lamp, 1, 7, 3)
    mgr.edit_link("lamp", "modem", 9)
    assert (await mgr.write_device("lamp"))["writes"] == 0
    assert links(lamp) == [1, 7, 3]


async def test_no_answer_writes_nothing_and_can_be_tried_again(manager, lamp, monkeypatch):
    mgr, _ = manager
    read = aldb_service.read_one_record

    async def silent(*args, **kw):
        return None

    monkeypatch.setattr(aldb_service, "read_one_record", silent)
    before = list(lamp.records)
    mgr.edit_link("lamp", "modem", 9)
    result = await mgr.write_device("lamp")
    assert result["writes"] == 0 and "error" not in result
    assert lamp.records == before

    monkeypatch.setattr(aldb_service, "read_one_record", read)
    await write_twice(mgr)
    assert links(lamp) == [1, 9]


@pytest.mark.parametrize(("added", "after"), [
    ([], [1, 9]),
    ([7], [1, 9, 7]),  # not ours, and just where the new end mark would go
])
async def test_an_unconfirmed_link_can_be_written_again(manager, lamp, monkeypatch, added, after):
    """The link arrived, but its ACK got lost."""
    mgr, sim = manager
    ack = sim._emit_std_recv
    monkeypatch.setattr(sim, "_emit_std_recv",
                        lambda *a: None if links(lamp) == [1, 9] else ack(*a))
    mgr.edit_link("lamp", "modem", 9)
    await mgr.write_device("lamp")
    assert links(lamp) == [1, 9] and mgr.device_pending("lamp") == 1

    monkeypatch.setattr(sim, "_emit_std_recv", ack)
    for offset, group in zip(SLOTS[2:], added, strict=False):
        lamp.set_record(offset, 0xE2, group, HUB, [3, 28, group])
    lamp.set_record(SLOTS[2 + len(added)], 0x00, 0, "00.00.00", [0, 0, 0])
    await mgr.write_device("lamp")
    assert links(lamp) == after
    assert mgr.device_pending("lamp") == len(added)


async def test_write_all_goes_on_with_the_other_devices(manager, lamp):
    mgr, sim = manager
    await mgr.read_device("fan")
    fill(lamp, 1, 7)
    mgr.edit_link("lamp", "fan", 9)
    result = {d["name"]: d for d in (await mgr.write_all())["devices"]}
    assert links(lamp) == [1, 7]
    assert result["lamp"]["writes"] == 0 and "read" in result["lamp"]["error"]
    assert links(sim.devices[FAN]) == [9]
    assert "error" not in result["fan"]


async def test_linking_finds_the_current_list_itself(manager, lamp):
    """It reads the device first. That also ends an earlier 'read it again'."""
    mgr, _ = manager
    fill(lamp, 1, 7)
    mgr.edit_link("lamp", "modem", 9)
    await mgr.write_device("lamp")
    await mgr.link("lamp", "modem", 5)
    await write_twice(mgr)
    assert links(lamp) == [1, 7, 5, 9]


# --- the slot editor -------------------------------------------------------

@pytest.mark.parametrize("slots", [
    [slot(SLOTS[3], 9), slot(SLOTS[4], 0, 0x00)],                        # add at the end
    [slot(SLOTS[1], 3), slot(SLOTS[2], 0, 0x00)],                        # close the gap
], ids=["add", "compact"])
async def test_slot_editor_stops_if_the_list_got_longer(manager, lamp, slots):
    mgr, _ = manager
    fill(lamp, 1, None, 3)
    mgr.raw_dbs.clear()
    await mgr.read_device("lamp")
    fill(lamp, 1, None, 3, 7)
    before = list(lamp.records)
    # once it is known to be outdated, changing a slot in use is refused too
    for change in (slots, [slot(SLOTS[0], 2)]):
        with pytest.raises(ValueError, match="make the change again"):
            await mgr.write_aldb_slots("lamp", change)
        assert lamp.records == before


async def test_slot_editor_writes_nothing_without_an_answer(manager, lamp, monkeypatch):
    mgr, _ = manager

    async def silent(*args, **kw):
        return None

    monkeypatch.setattr(aldb_service, "read_one_record", silent)
    before = list(lamp.records)
    result = await mgr.write_aldb_slots("lamp", [slot(SLOTS[1], 9), slot(SLOTS[2], 0, 0x00)])
    assert result["written"] == 0 and len(result["failed"]) == 2
    assert lamp.records == before


async def test_slot_editor_still_adds_and_compacts(manager, lamp):
    mgr, _ = manager
    result = await mgr.write_aldb_slots("lamp", [slot(SLOTS[1], 9), slot(SLOTS[2], 0, 0x00)])
    assert result["written"] == 2 and result["failed"] == []
    assert links(lamp) == [1, 9]
    await mgr.write_aldb_slots("lamp", [slot(SLOTS[0], 9), slot(SLOTS[1], 0, 0x00)])
    assert links(lamp) == [9]
