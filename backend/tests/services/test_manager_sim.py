import pytest

from insteon_ui.config import AppConfig, HubConfig
from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.services.manager import InsteonManager


async def test_device_on_off(manager):
    mgr, sim = manager
    assert await mgr.device_on("lamp", 50)
    assert sim.devices["22.33.44"].level == 50
    assert await mgr.device_off("lamp")
    assert sim.devices["22.33.44"].level == 0


async def test_read_one_record_and_repair_read(manager):
    from insteon_ui.protocol.address import InsteonAddress
    from insteon_ui.services import aldb_service
    mgr, sim = manager
    lamp = sim.devices["22.33.44"]
    lamp.set_record(0x0FFF, 0xE2, 5, InsteonAddress("11.11.11"), [3, 28, 1])
    dev = mgr.get_device("lamp")
    rec = await aldb_service.read_one_record(mgr.conn, dev, 0x0FFF)
    assert rec is not None and rec.offset == 0x0FFF and rec.group == 5
    # a missing offset returns None after retries
    assert await aldb_service.read_one_record(mgr.conn, dev, 0x0AAA, retries=1, timeout=0.2) is None


async def test_streaming_read_accumulates_and_completes(manager):
    from insteon_ui.protocol.address import InsteonAddress
    from insteon_ui.services import aldb_service
    mgr, sim = manager
    lamp = sim.devices["22.33.44"]
    # a real controller record on top, stop record below it
    lamp.set_record(0x0FFF, 0xE2, 1, InsteonAddress("11.11.11"), [3, 28, 1])
    lamp.set_record(0x0FF7, 0x00, 0, InsteonAddress("00.00.00"), [0, 0, 0])
    dev = mgr.get_device("lamp")

    seen: list[int] = []
    db, complete = await aldb_service.read_device_db_streaming(
        mgr.conn, dev, budget=5.0, on_record=lambda n, off, stop: seen.append(off))
    assert complete is True
    assert db.get_number_of_records() == 2
    assert 0x0FFF in seen and 0x0FF7 in seen

    # a seeded re-read already has the stop record -> complete with no re-kick
    seed = {r.offset: r for r in db.get_records_as_array()}
    db2, complete2 = await aldb_service.read_device_db_streaming(
        mgr.conn, dev, budget=5.0, seed=seed)
    assert complete2 is True and db2.get_number_of_records() == 2


async def _seed_controller(mgr, sim):
    """The lamp controls the fan's first button, linked by hand: data 3 28 5."""
    sim.devices["22.33.44"].records = [
        (0x0FFF, 0xE2, 5, InsteonAddress("55.66.77"), [3, 28, 5]),
        (0x0FF7, 0x00, 0, InsteonAddress("00.00.00"), [0, 0, 0])]
    await mgr.read_device("lamp")


async def test_changed_data_of_a_controller_record_is_written(manager):
    mgr, sim = manager
    await _seed_controller(mgr, sim)
    mgr.edit_upsert_record("lamp", "55.66.77", 5, True, [0, 0, 5])
    result = await mgr.write_device("lamp")
    assert result["writes"] == 1 and mgr.device_pending("lamp") == 0
    assert sim.devices["22.33.44"].dump_order()[0] == (
        0x0FFF, 0xE2, 5, InsteonAddress("55.66.77"), [0, 0, 5])


async def test_linking_another_button_leaves_the_controller_record_alone(manager):
    mgr, sim = manager
    await _seed_controller(mgr, sim)
    mgr.edit_link("lamp", "fan", 5, responder_data=[255, 28, 3])
    assert mgr.device_pending("lamp") == 0 and mgr.device_pending("fan") == 1
    mgr.edit_link("lamp", "fan", 5, controller_data=[0, 0, 5])  # unless it is asked for
    assert mgr.device_pending("lamp") == 1


async def test_revert_device_discards_edits(manager):
    mgr, sim = manager
    mgr.edit_link("lamp", "modem", 7)  # offline edit -> pending on lamp
    assert mgr.device_pending("lamp") > 0
    res = mgr.revert_device("lamp")
    assert res["discarded"] > 0 and res["pending"] == 0
    assert mgr.device_pending("lamp") == 0


async def test_revert_all_discards_every_edit(manager):
    mgr, sim = manager
    mgr.edit_link("lamp", "modem", 3)
    assert len(mgr.diff()) > 0
    r = mgr.revert_all()
    assert r["discarded"] > 0
    assert mgr.diff() == []


async def test_diagnose_emits_progress_events(manager):
    from insteon_ui.protocol.address import InsteonAddress
    from insteon_ui.services import aldb_service
    mgr, sim = manager
    lamp = sim.devices["22.33.44"]
    lamp.set_record(0x0FFF, 0xE2, 1, InsteonAddress("11.11.11"), [3, 28, 1])
    lamp.set_record(0x0FF7, 0x00, 0, InsteonAddress("00.00.00"), [0, 0, 0])
    dev = mgr.get_device("lamp")
    events: list[dict] = []
    result = await aldb_service.diagnose(mgr.conn, dev, on_event=events.append)
    assert result["complete"] is True
    phases = {e["phase"] for e in events}
    assert {"stream", "walk", "done"} <= phases
    # stream events carry a growing record count
    assert max(e.get("count", 0) for e in events if e["phase"] == "stream") >= 1


async def test_beep_sends_and_skips_modem(manager):
    mgr, sim = manager
    assert (await mgr.beep("lamp"))["sent"] is True
    assert (await mgr.beep("modem"))["sent"] is False  # modem has no speaker


async def _seed_sane_lamp(mgr, sim):
    from insteon_ui.protocol.address import InsteonAddress
    lamp = sim.devices["22.33.44"]
    lamp.set_record(0x0FFF, 0xE2, 1, InsteonAddress("11.11.11"), [0, 0, 1])    # hub link
    lamp.set_record(0x0FF7, 0xA2, 5, InsteonAddress("55.66.77"), [255, 28, 1])  # other
    lamp.set_record(0x0FEF, 0x00, 0, InsteonAddress("00.00.00"), [0, 0, 0])     # stop
    await mgr.read_device("lamp")


async def test_aldb_rows_from_cache(manager):
    mgr, sim = manager
    assert mgr.aldb_rows("lamp")["loaded"] is False  # nothing read yet
    await _seed_sane_lamp(mgr, sim)
    rows = mgr.aldb_rows("lamp")
    assert rows["loaded"] and rows["complete"] and rows["count"] == 3
    assert rows["rows"][0]["type"] == 0xE2  # top slot carries the raw control byte


async def test_slot_write_orders_hub_first_stop_last(manager, monkeypatch):
    from insteon_ui.services import aldb_service
    mgr, sim = manager
    await _seed_sane_lamp(mgr, sim)  # modem address in the sim config is 11.11.11
    order = []

    async def rec_order(conn, device, ops, **kw):
        order.append((str(ops[0].addr).upper(), ops[0].type))
        return 1

    monkeypatch.setattr(aldb_service, "apply_device_plan", rec_order)
    changes = [
        {"offset": 0x0FE7, "addr": "55.66.77", "group": 5, "type": 0xA2, "data": [255, 28, 1]},
        {"offset": 0x0FDF, "addr": "00.00.00", "group": 0, "type": 0x00, "data": [0, 0, 0]},  # stop
        {"offset": 0x0FD7, "addr": "11.11.11", "group": 1, "type": 0xE2, "data": [0, 0, 1]},  # hub
    ]
    res = await mgr.write_aldb_slots("lamp", changes)
    assert res["written"] == 3 and res["failed"] == []
    assert order[0][0] == "11.11.11"          # hub destination written first
    assert (order[-1][1] & 0x02) == 0         # stop record written last


async def test_a_slot_write_that_stops_can_be_repeated(manager, monkeypatch):
    """Swapping the last link with the end mark: the device always has an end mark."""
    from insteon_ui.services import aldb_service
    mgr, sim = manager
    await _seed_sane_lamp(mgr, sim)
    write, sent = aldb_service.apply_device_plan, []

    async def second_is_lost(conn, device, ops, **kw):
        sent.append(ops[0].offset)
        return await write(conn, device, ops, **kw) if len(sent) != 2 else 0

    monkeypatch.setattr(aldb_service, "apply_device_plan", second_is_lost)
    changes = [
        {"offset": "0x0ff7", "addr": "00.00.00", "group": 0, "type": 0x00, "data": [0, 0, 0]},
        {"offset": "0x0fef", "addr": "55.66.77", "group": 5, "type": 0xA2, "data": [255, 28, 1]}]
    res = await mgr.write_aldb_slots("lamp", changes)
    assert res["written"] == 1 and res["failed"] == ["0x0fef"]
    assert [r[1] for r in sim.devices["22.33.44"].dump_order()] == [0xE2, 0x00, 0x00]
    assert mgr.aldb_rows("lamp")["complete"]  # the page lets the user write again

    res = await mgr.write_aldb_slots("lamp", changes[1:])
    assert res["written"] == 1 and res["failed"] == []
    assert [r[1] for r in sim.devices["22.33.44"].dump_order()] == [0xE2, 0x00, 0xA2]
    assert mgr.aldb_rows("lamp")["count"] == 2 and mgr.aldb_rows("lamp")["complete"]
    assert (await mgr.read_device("lamp"))["sane"]


async def test_a_slot_write_stops_at_the_first_failure(manager, monkeypatch):
    from insteon_ui.services import aldb_service
    mgr, sim = manager
    await _seed_sane_lamp(mgr, sim)
    before = sim.devices["22.33.44"].dump_order()
    write, sent = aldb_service.apply_device_plan, []

    async def first_is_lost(conn, device, ops, **kw):
        sent.append(ops[0].offset)
        return await write(conn, device, ops, **kw) if len(sent) != 1 else 0

    monkeypatch.setattr(aldb_service, "apply_device_plan", first_is_lost)
    res = await mgr.write_aldb_slots("lamp", [
        {"offset": 0x0FFF, "addr": "55.66.77", "group": 5, "type": 0xA2, "data": [255, 28, 1]},
        {"offset": 0x0FF7, "addr": "11.11.11", "group": 1, "type": 0xE2, "data": [0, 0, 1]}])
    assert sent == [0x0FF7]  # the hub's link is stored twice before the other one goes
    assert res["written"] == 0 and res["failed"] == [0x0FF7, 0x0FFF]
    assert sim.devices["22.33.44"].dump_order() == before


async def test_slot_write_refuses_without_sane_read(manager):
    import pytest
    mgr, sim = manager
    with pytest.raises(ValueError):
        await mgr.write_aldb_slots("lamp", [
            {"offset": 0x0FFF, "addr": "11.11.11", "group": 1, "type": 0xE2, "data": [0, 0, 1]}])


async def test_start_and_cancel_linking(manager):
    mgr, sim = manager
    assert (await mgr.start_linking(1, "controller"))["ok"] is True
    assert (await mgr.start_linking(1, "auto"))["ok"] is True
    assert (await mgr.cancel_linking())["ok"] is True


async def test_key_beep_get_and_set(manager):
    mgr, sim = manager
    r = await mgr.get_key_beep("lamp")
    assert r["supported"] is True and r["on"] in (True, False)
    s = await mgr.set_key_beep("lamp", True)
    assert s["ok"] is True and s["on"] is True
    # the modem has no key-beep flag
    assert (await mgr.get_key_beep("modem"))["supported"] is False


async def test_write_device_applies_and_clears_pending(manager):
    mgr, sim = manager
    await mgr.read_device("lamp")
    mgr.edit_link("lamp", "modem", 4)
    assert mgr.device_pending("lamp") > 0
    res = await mgr.write_device("lamp")
    assert res["writes"] >= 1
    assert mgr.device_pending("lamp") == 0  # applied -> baseline caught up


async def test_failed_write_keeps_change_pending(manager, monkeypatch):
    """A poke the device never ACKs must NOT be absorbed into the baseline — the
    change has to stay pending so the user knows it didn't apply."""
    from insteon_ui.services import aldb_service
    mgr, sim = manager
    await mgr.read_device("lamp")
    mgr.edit_link("lamp", "modem", 9)
    before = mgr.device_pending("lamp")
    assert before > 0

    async def no_ack(conn, device, ops, **kw):
        return 0  # simulate the device NAKing / not answering every poke

    monkeypatch.setattr(aldb_service, "apply_device_plan", no_ack)
    res = await mgr.write_device("lamp")
    assert res["writes"] == 0
    assert mgr.device_pending("lamp") == before  # still pending, not silently lost


async def test_read_device_records_expected_hint(manager):
    from insteon_ui.protocol.address import InsteonAddress
    mgr, sim = manager
    lamp = sim.devices["22.33.44"]
    lamp.set_record(0x0FFF, 0xE2, 1, InsteonAddress("11.11.11"), [3, 28, 1])
    lamp.set_record(0x0FF7, 0x00, 0, InsteonAddress("00.00.00"), [0, 0, 0])
    res = await mgr.read_device("lamp")
    assert res["sane"] is True and res["records"] == 2
    # a complete read remembers the size for progress/ETA next time
    assert mgr.expected_records["lamp"] == 2
    assert mgr.working_records("lamp")["complete"] is True


async def test_read_device_reread(manager):
    mgr, sim = manager
    res = await mgr.read_device("lamp")
    assert res["name"] == "lamp"
    assert "lamp" in mgr.working
    assert mgr.working_records("lamp")["complete"] in (True, False)


async def test_device_level(manager):
    mgr, sim = manager
    await mgr.device_on("lamp", 128)
    assert await mgr.device_level("lamp") == 128
    await mgr.device_off("lamp")
    assert await mgr.device_level("lamp") == 0
    # non-light returns None
    assert await mgr.device_level("modem") is None


async def test_read_device_aldb(manager):
    mgr, sim = manager
    db = await mgr.read_aldb("lamp")
    # a fresh sim device has just its stop record
    assert db.get_number_of_records() == 1


async def test_link_and_discover(manager):
    mgr, sim = manager
    result = await mgr.link("lamp", "modem", 5)
    assert result["controller_writes"] >= 1
    assert result["responder_writes"] == 1
    # modem now has a responder record pointing at the lamp
    modem_db = await mgr.read_aldb("modem")
    assert any(str(r.addr) == "22.33.44" for r in modem_db.get_records_as_array())
    # lamp's device ALDB now holds a controller record for the modem
    lamp_db = await mgr.read_aldb("lamp")
    assert any(r.is_controller() for r in lamp_db.get_active_records_as_array())
    found = await mgr.discover()
    assert {"address": "22.33.44", "name": "lamp"} in found


async def test_remove_link_record_by_address(manager):
    mgr, sim = manager
    await mgr.link("lamp", "modem", 5)  # lamp gets a controller record for the modem addr
    modem_addr = str(mgr.modem.address)
    # remove that record from the lamp keyed only by address (other end need not exist)
    n = await mgr.remove_link_record("lamp", modem_addr, 5, is_controller=True)
    assert n >= 1
    db = await mgr.read_aldb("lamp")
    assert not any(r.is_controller() and str(r.addr) == modem_addr
                   for r in db.get_active_records_as_array())


async def test_remove_device_links(manager):
    mgr, sim = manager
    await mgr.link("lamp", "modem", 5)
    await mgr.link("lamp", "modem", 6)
    modem_addr = str(mgr.modem.address)
    n = await mgr.remove_device_links("lamp", modem_addr)
    assert n >= 2
    db = await mgr.read_aldb("lamp")
    assert not any(str(r.addr) == modem_addr for r in db.get_active_records_as_array())


async def test_unlink(manager):
    mgr, sim = manager
    await mgr.link("lamp", "modem", 7)
    res = await mgr.unlink("lamp", "modem", 7)
    assert res["responder_removes"] == 1
    modem_db = await mgr.read_aldb("modem")
    assert all(str(r.addr) != "22.33.44" for r in modem_db.get_records_as_array())


async def test_scene_on_off(manager):
    mgr, sim = manager
    assert await mgr.scene_on(5)
    assert await mgr.scene_off(5)


async def test_event_log_records_traffic(manager):
    mgr, sim = manager
    await mgr.device_on("lamp")
    assert len(mgr.eventlog) > 0
    outs = mgr.eventlog.query(direction="OUT")
    ins = mgr.eventlog.query(direction="IN")
    assert outs and ins


async def test_unknown_device_raises(manager):
    mgr, sim = manager
    with pytest.raises(KeyError):
        mgr.get_device("nope")


def test_require_conn_when_disconnected(config, sim):
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    assert not mgr.connected
    with pytest.raises(RuntimeError):
        mgr._require_conn()


async def test_backup_and_restore_modem(config, sim, tmp_path):
    config.data_dir = str(tmp_path)
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    await mgr.connect()
    try:
        await mgr.link("lamp", "modem", 9)
        name = await mgr.create_backup("test")
        assert name in mgr.list_backups()
        # wipe the modem link, then restore it from the backup
        await mgr.unlink("lamp", "modem", 9)
        assert sim.modem_records == []
        written = await mgr.restore_modem(name)
        assert written >= 1
        modem_db = await mgr.read_aldb("modem")
        assert any(str(r.addr) == "22.33.44" for r in modem_db.get_records_as_array())
    finally:
        await mgr.disconnect()


async def test_safe_mode_blocks_writes_and_autosnapshots(config, sim, tmp_path):
    config.data_dir = str(tmp_path)
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    await mgr.connect()
    try:
        mgr.read_only = True
        with pytest.raises(PermissionError):
            await mgr.link("lamp", "modem", 5)
        # reads are always allowed
        assert await mgr.read_aldb("lamp") is not None
        # enabling edits allows the write AND leaves an auto-backup behind
        mgr.read_only = False
        await mgr.link("lamp", "modem", 5)
        autos = list((tmp_path / "backups").glob("auto-*.yaml"))
        assert autos
    finally:
        await mgr.disconnect()


async def test_sync_removes_unresponsive(config, sim, tmp_path):
    config.data_dir = str(tmp_path)
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    await mgr.connect()
    try:
        mgr.upsert_device("ghost", "de.ad.00", "2477D")  # not present in the live sim
        res = await mgr.sync_devices(timeout=0.4)
        assert "ghost" in res["removed"]
        assert "lamp" in res["kept"] and "modem" in res["kept"]
        assert "ghost" not in mgr.devices
    finally:
        await mgr.disconnect()


async def test_autodiscover_creates_cards(config, sim, tmp_path):
    from insteon_ui.protocol.address import InsteonAddress
    from insteon_ui.transport.simhub import SimDevice, _ModemRecord
    config.data_dir = str(tmp_path)
    # a device present on the hub but not in the config
    sim.add_device(SimDevice(InsteonAddress("aa.bb.cc"), dev_cat=0x01))
    sim.modem_records.append(_ModemRecord(InsteonAddress("aa.bb.cc"), 1, 0xA2, [0, 0, 1], False))
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    await mgr.connect()
    try:
        res = await mgr.autodiscover()
        assert any(a["address"] == "AA.BB.CC" for a in res["added"])
        assert any(d.address == InsteonAddress("aa.bb.cc") for d in mgr.devices.values())
        assert any(n.startswith("Unknown") for n in mgr.devices)
    finally:
        await mgr.disconnect()


async def test_sync_updates_type(config, sim, tmp_path):
    config.data_dir = str(tmp_path)
    for d in config.devices:  # mis-label the lamp as a switch
        if d.name == "lamp":
            d.model = "2477S"
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    await mgr.connect()
    try:
        res = await mgr.sync_devices(timeout=1.0)
        assert "lamp" in res["updated"]
        lamp = next(d for d in mgr.config.devices if d.name == "lamp")
        assert lamp.model == "2477D" and lamp.product == "2477D"  # sim reports cat 0x01/0x20
    finally:
        await mgr.disconnect()


def test_rename_and_autoname(config, sim, tmp_path):
    config.data_dir = str(tmp_path)
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    mgr.upsert_device("", "de.ad.01", "2477D")
    assert any(d.name == "Unknown 1" for d in mgr.config.devices)
    mgr.rename_device("Unknown 1", "porch")
    assert "porch" in mgr.devices
    assert not any(d.name == "Unknown 1" for d in mgr.config.devices)


def test_real_hub_defaults_to_read_only(sim):
    from insteon_ui.config import AppConfig, HubConfig
    real = AppConfig(hub=HubConfig(kind="hub2014", host="x"))
    assert InsteonManager(real, stream_factory=lambda: sim).read_only is True
    demo = AppConfig(hub=HubConfig(kind="sim"))
    assert InsteonManager(demo, stream_factory=lambda: sim).read_only is False


def test_make_stream_selection():
    from insteon_ui.transport.hub2014 import Hub2014Stream
    from insteon_ui.transport.hub_legacy import LegacyHubStream

    m2014 = InsteonManager(AppConfig(hub=HubConfig(kind="hub2014")))
    assert isinstance(m2014._make_stream(), Hub2014Stream)
    mleg = InsteonManager(AppConfig(hub=HubConfig(kind="legacy")))
    assert isinstance(mleg._make_stream(), LegacyHubStream)
    msim = InsteonManager(AppConfig(hub=HubConfig(kind="sim")))
    with pytest.raises(ValueError):
        msim._make_stream()


async def test_hub_write_flips_a_record_role(manager):
    """Regression (2026-12-14): editing a hub record from responder to controller
    (same address + group) never reached the hub. The PLM's delete removes the FIRST
    record matching (address, group) whatever its role, and the hub reuses freed
    slots, so "add controller, then delete responder" deleted the new controller."""
    from insteon_ui.protocol.address import InsteonAddress
    from insteon_ui.transport.simhub import _ModemRecord
    mgr, sim = manager
    mgr.read_only = False
    lamp, fan = InsteonAddress("22.33.44"), InsteonAddress("55.66.77")
    sim.modem_records += [
        _ModemRecord(fan, 9, 0xE2, [0, 0, 9], True),           # removed first -> frees slot 0
        _ModemRecord(lamp, 1, 0xA2, [255, 28, 1], False),      # flipped to controller
        _ModemRecord(lamp, 0, 0xA2, [1, 53, 73], False),       # flipped, data kept
        _ModemRecord(lamp, 4, 0xE2, [3, 0, 4], True),          # untouched
    ]
    await mgr.read_device("modem")
    mgr.edit_remove_record("modem", "55.66.77", 9, True)
    assert (await mgr.write_device("modem"))["writes"] == 1
    assert sim._free_slots == [0]

    mgr.edit_upsert_record("modem", "22.33.44", 1, True, [3, 0, 1], ("22.33.44", 1, False, 1))
    mgr.edit_upsert_record("modem", "22.33.44", 0, True, [1, 53, 73], ("22.33.44", 0, False, 73))
    mgr.edit_upsert_record("modem", "77.88.99", 2, False, [255, 28, 2])  # plain add, elsewhere
    assert mgr.device_pending("modem") == 5
    res = await mgr.write_device("modem")
    assert res == {"name": "modem", "writes": 5, "expected": 5}
    assert mgr.device_pending("modem") == 0
    held = {(str(r.addr), r.group, r.controller, tuple(r.data)) for r in sim.modem_records}
    assert held == {("22.33.44", 1, True, (3, 0, 1)), ("22.33.44", 0, True, (1, 53, 73)),
                    ("22.33.44", 4, True, (3, 0, 4)), ("77.88.99", 2, False, (255, 28, 2))}
    # controllers are written with the controller flag (bit 6), not 0xA2
    assert all(r.flags & 0x40 for r in sim.modem_records if r.controller)


async def test_hub_write_reports_what_did_not_land(manager, monkeypatch):
    from insteon_ui.protocol.address import InsteonAddress
    from insteon_ui.services import aldb_service
    from insteon_ui.transport.simhub import _ModemRecord
    mgr, sim = manager
    mgr.read_only = False
    sim.modem_records.append(_ModemRecord(InsteonAddress("22.33.44"), 1, 0xA2, [0, 0, 1], False))
    await mgr.read_device("modem")
    mgr.edit_remove_record("modem", "22.33.44", 1, False)

    async def drop(conn, msgs, **kw):  # the hub never answers
        return 0
    monkeypatch.setattr(aldb_service, "apply_modem_msgs", drop)
    res = await mgr.write_device("modem")
    assert res["writes"] == 0 and res["expected"] == 1
    assert mgr.device_pending("modem") == 1


async def test_hub_write_changes_data_of_an_existing_record(manager):
    """Regression (2026-12-14): the real hub NAKs 0x40 for an existing controller
    record, so a data change on the hub never landed. Both records on that address +
    group are rebuilt, and the responder sharing them survives."""
    from insteon_ui.protocol.address import InsteonAddress
    from insteon_ui.transport.simhub import _ModemRecord
    mgr, sim = manager
    mgr.read_only = False
    kp = InsteonAddress("22.33.44")
    sim.modem_records += [_ModemRecord(kp, 1, 0xA2, [0, 0, 0], False),
                          _ModemRecord(kp, 1, 0xE2, [1, 66, 69], True)]
    await mgr.read_device("modem")
    mgr.edit_upsert_record("modem", "22.33.44", 1, True, [0, 0, 1])
    assert mgr.device_pending("modem") == 1
    res = await mgr.write_device("modem")
    assert res["writes"] == 1 and mgr.device_pending("modem") == 0
    held = {(r.group, r.controller, tuple(r.data)) for r in sim.modem_records}
    assert held == {(1, False, (0, 0, 0)), (1, True, (0, 0, 1))}


async def test_modem_read_waits_for_two_agreeing_walks():
    """Regression (2026-12-14): a hub walk interleaved with status polls came back
    garbled and became the baseline, turning 3 pending changes into 9."""
    from insteon_ui.devices.linkdb import DB, LinkRecord
    from insteon_ui.devices.modem import Modem
    from insteon_ui.protocol.address import InsteonAddress
    from insteon_ui.services import aldb_service

    def db(*groups):
        d = DB()
        for g in groups:
            d.add_record(LinkRecord(0, InsteonAddress("11.22.33"), 0xE2, g, [0, 0, g]))
        return d

    walks = [db(1, 2), db(1, 3), db(1, 2), db(1, 2)]   # garbled, garbled, then agreeing
    calls = []

    async def fake_read(conn, modem):
        calls.append(1)
        return walks[len(calls) - 1]
    got = await aldb_service.read_modem_db_stable(None, Modem("m", "33.44.55"), read=fake_read)
    assert len(calls) == 4 and [r.group for r in got.get_records_as_array()] == [1, 2]
