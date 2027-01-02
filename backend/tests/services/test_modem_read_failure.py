"""The hub stalls, goes silent or garbles a reply while its own links are read."""

import pytest

from insteon_ui.devices.linkdb import DB, LinkRecord
from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.services import aldb_service, store
from insteon_ui.services.manager import InsteonManager
from insteon_ui.transport.simhub import _ModemRecord

LAMP = "22.33.44"


def hold_replies(mgr, sim, monkeypatch, count):
    """The hub answers two requests, then holds back its replies to the next ``count`` and
    delivers them together. Unanswered requests give up quickly."""
    request, sent = mgr.conn.request, []
    monkeypatch.setattr(mgr.conn, "request",
                        lambda msg, match, timeout=5.0: request(msg, match, 0.02))

    def on_send(msg):
        sent.append(msg)
        if len(sent) == 3:
            sim.stalled_writes = count

    mgr.conn.on_send = on_send


def hub_links(*links):
    return [_ModemRecord(InsteonAddress(addr), group, 0xE2, [0, 0, group], True)
            for addr, group in links]


async def test_discovery_finds_every_device_when_the_hub_stalls(manager, monkeypatch):
    mgr, sim = manager
    addresses = [f"22.22.0{i}" for i in range(1, 7)]
    sim.modem_records = hub_links(*((a, 1) for a in addresses))
    hold_replies(mgr, sim, monkeypatch, 2)
    assert [d["address"] for d in await mgr.discover()] == addresses


async def test_a_backup_is_complete_when_the_hub_stalls(manager, monkeypatch):
    mgr, sim = manager
    sim.modem_records = hub_links(*((LAMP, g) for g in range(1, 7)))
    hold_replies(mgr, sim, monkeypatch, 2)
    saved = store.load_backup(mgr._backup_dir() / await mgr.create_backup("test"))
    groups = [r.group for r in saved["modem"].get_records_as_array()]
    assert sorted(groups) == [1, 2, 3, 4, 5, 6]


async def test_every_link_is_removed_when_the_hub_stalls(manager, monkeypatch):
    mgr, sim = manager
    sim.modem_records = hub_links(*((LAMP, g) for g in range(1, 7)))
    hold_replies(mgr, sim, monkeypatch, 2)
    assert await mgr.remove_device_links("modem", LAMP) == 6
    assert sim.modem_records == []


async def test_a_hub_that_goes_silent_is_an_error(manager, monkeypatch):
    mgr, sim = manager
    sim.modem_records = hub_links(*((LAMP, g) for g in range(1, 7)))
    hold_replies(mgr, sim, monkeypatch, 1000)
    with pytest.raises(RuntimeError, match="stopped answering"):
        await mgr.discover()
    with pytest.raises(RuntimeError, match="stopped answering"):
        await mgr.remove_device_links("modem", LAMP)
    assert len(sim.modem_records) == 6


def never_agree(monkeypatch):
    groups = iter(range(1, 100))

    async def garbled(conn, modem):
        db = DB()
        db.add_record(LinkRecord(0, InsteonAddress(LAMP), 0xE2, next(groups), [0, 0, 0]))
        return db

    monkeypatch.setattr(aldb_service, "read_modem_db", garbled)


async def test_the_last_good_links_are_kept(manager, monkeypatch):
    mgr, sim = manager
    sim.modem_records = [_ModemRecord(InsteonAddress(LAMP), 1, 0xE2, [0, 0, 1], True)]
    assert (await mgr.read_device("modem"))["sane"] is True
    before = mgr.raw_dbs["modem"]

    never_agree(monkeypatch)
    result = await mgr.read_device("modem")
    assert result["sane"] is False and "try again" in result["error"]
    assert mgr.working_records("modem")["complete"] is False
    assert mgr.raw_dbs["modem"] is before
    assert [r["group"] for r in mgr.working_records("modem")["records"]] == [1]


async def test_nothing_is_written(manager, monkeypatch):
    mgr, sim = manager
    await mgr.read_device("modem")
    mgr.edit_upsert_record("modem", LAMP, 1, True, [0, 0, 1])

    with monkeypatch.context() as m:
        never_agree(m)
        with pytest.raises(aldb_service.ModemReadError, match="try again"):
            await mgr.write_device("modem")
        assert sim.modem_records == [] and mgr.device_pending("modem") == 1

    await mgr.write_device("modem")
    assert len(sim.modem_records) == 1 and mgr.device_pending("modem") == 0


@pytest.mark.parametrize("write", ["write_all", "write_device"])
async def test_a_failed_read_ends_the_progress(manager, monkeypatch, write):
    """The UI shows it until it is done."""
    mgr, _ = manager
    mgr.edit_upsert_record("modem", LAMP, 1, True, [0, 0, 1])
    progress = []
    monkeypatch.setattr(mgr.eventbus, "publish", progress.append)
    never_agree(monkeypatch)
    with pytest.raises(aldb_service.ModemReadError):
        await (mgr.write_all() if write == "write_all" else mgr.write_device("modem"))
    assert [e["done"] for e in progress if e["type"] == "progress"][-1]


async def test_the_other_devices_are_still_written(manager, monkeypatch):
    """And what was written doesn't show up as pending again after a restart."""
    mgr, sim = manager
    names = ("lamp", "modem", "fan")
    mgr.devices = {name: mgr.devices[name] for name in names}
    await mgr.read_all()
    for name in names:
        mgr.edit_upsert_record(name, "77.88.99", 1, True, [0, 0, 1])
    never_agree(monkeypatch)
    with pytest.raises(aldb_service.ModemReadError,
                       match=r"try again \(2 of 2 other devices were written\)"):
        await mgr.write_all()
    for addr in (LAMP, "55.66.77"):
        assert str(sim.devices[addr].dump_order()[0][3]) == "77.88.99"
    restarted = InsteonManager(mgr.config)
    assert {name: restarted.device_pending(name) for name in names} == {
        "lamp": 0, "modem": 1, "fan": 0}


async def test_the_error_does_not_count_a_device_that_did_not_answer(manager, monkeypatch):
    mgr, sim = manager
    await mgr.read_all()
    for name in ("lamp", "fan", "modem"):
        mgr.edit_upsert_record(name, "77.88.99", 1, True, [0, 0, 1])
    never_agree(monkeypatch)
    apply = aldb_service.apply_device_plan

    async def fan_is_silent(conn, dev, plan, **kw):
        return 0 if dev.name == "fan" else await apply(conn, dev, plan, **kw)

    monkeypatch.setattr(aldb_service, "apply_device_plan", fan_is_silent)
    with pytest.raises(aldb_service.ModemReadError, match="1 of 2 other devices"):
        await mgr.write_all()


async def test_a_failed_check_after_a_write_is_settled_by_the_next_write(manager, monkeypatch):
    mgr, sim = manager
    await mgr.read_device("modem")
    mgr.edit_upsert_record("modem", LAMP, 1, True, [0, 0, 1])

    apply = aldb_service.apply_modem_msgs
    with monkeypatch.context() as m:
        async def then_never_agree(conn, msgs, **kw):
            never_agree(m)
            return await apply(conn, msgs, **kw)

        m.setattr(aldb_service, "apply_modem_msgs", then_never_agree)
        with pytest.raises(aldb_service.ModemReadError, match="try again"):
            await mgr.write_device("modem")
        assert len(sim.modem_records) == 1 and mgr.device_pending("modem") == 1

    await mgr.write_device("modem")
    assert len(sim.modem_records) == 1 and mgr.device_pending("modem") == 0
