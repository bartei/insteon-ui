
from insteon_ui.devices import registry
from insteon_ui.devices.dimmer import Dimmer2477D
from insteon_ui.devices.keypad import Keypad2487S
from insteon_ui.devices.linkdb import DB, LinkRecord
from insteon_ui.devices.modem import Modem
from insteon_ui.devices.switch import Switch2477S
from insteon_ui.protocol.address import InsteonAddress


def A(s):
    return InsteonAddress(s)


def test_manage_record_builders():
    m = Modem("m", "33.44.55")
    c = m.add_controller_msg("11.22.33", 1)
    assert c.get_byte("controlCode") == 0x40 and c.get_byte("recordFlags") == 0xA2
    assert c.get_byte("ALLLinkGroup") == 1
    assert c.get_address("linkAddress") == A("11.22.33")
    assert [c.get_byte(f"linkData{i}") for i in (1, 2, 3)] == [0, 0, 1]

    r = m.add_responder_msg("11.22.33", 2)
    assert r.get_byte("controlCode") == 0x41 and [r.get_byte("linkData3")] == [2]
    r2 = m.add_responder_msg("11.22.33", 2, [9, 8, 7])
    assert [r2.get_byte(f"linkData{i}") for i in (1, 2, 3)] == [9, 8, 7]

    sw = m.add_software_responder_msg("11.22.33")
    assert sw.get_byte("ALLLinkGroup") == 0xEF and sw.get_byte("linkData3") == 0xEF

    d = m.delete_first_record_msg("11.22.33", 1)
    assert d.get_byte("controlCode") == 0x80

    assert m.modify_first_or_add_msg("11.22.33", 1, 0xE2, [0, 0, 1]).get_byte("controlCode") == 0x40
    assert m.modify_first_or_add_msg("11.22.33", 1, 0xA2, [0, 0, 1]).get_byte("controlCode") == 0x41
    ctrl = m.modify_first_controller_or_add_msg("11.22.33", 1, [0, 0, 1])
    assert ctrl.get_byte("recordFlags") == 0xE2
    resp = m.modify_first_responder_or_add_msg("11.22.33", 1, [0, 0, 1])
    assert resp.get_byte("recordFlags") == 0xA2


def test_group_scene_trigger():
    # scene control uses 0x61 Send ALL-Link Command, not a 0x62 broadcast
    m = Modem("m", "33.44.55")
    on = m.send_on_msg(5)
    assert on.get_command_number() == 0x61
    assert on.get_byte("ALLLinkGroup") == 5
    assert on.get_byte("ALLLinkCommand") == 0x11
    assert on.get_byte("BroadcastCommand2") == 0xFF
    off = m.send_off_msg(5)
    assert off.get_byte("ALLLinkGroup") == 5
    assert off.get_byte("ALLLinkCommand") == 0x13 and off.get_byte("BroadcastCommand2") == 0x00


def test_all_linking_builders():
    m = Modem("m", "33.44.55")
    assert m.link_as_controller_msg(1).get_byte("LinkCode") == 0x01
    assert m.link_as_responder_msg(1).get_byte("LinkCode") == 0x00
    assert m.link_as_either_msg(1).get_byte("LinkCode") == 0x03
    assert m.unlink_as_controller_msg(1).get_byte("LinkCode") == 0xFF
    assert m.respond_to_unlink_msg(1).get_byte("LinkCode") == 0x03
    assert m.cancel_all_linking_msg().name == "CancelALLLinking"


def test_info_and_walk_msgs():
    m = Modem("m", "33.44.55")
    assert m.get_im_info_msg().name == "GetIMInfo"
    assert m.get_im_config_msg().name == "GetIMConfig"
    assert m.get_first_all_link_record_msg().name == "GetFirstALLLinkRecord"
    assert m.get_next_all_link_record_msg().name == "GetNextALLLinkRecord"
    assert m.read_memory_msg(0x1FFF).data.hex() == "02751ff8"


def _modem_with_db():
    m = Modem("m", "33.44.55")
    m.db.add_record(LinkRecord(0, A("11.22.33"), 0xE2, 1, [0, 0, 1]))
    m.db.add_record(LinkRecord(0, A("11.22.33"), 0xA2, 1, [255, 28, 1]))
    m.db.add_record(LinkRecord(0, A("99.99.99"), 0xA2, 2, [0, 0, 2]))
    return m


def test_plan_remove_device():
    m = _modem_with_db()
    msgs = m.plan_remove_device("11.22.33")
    assert len(msgs) == 2 and all(x.get_byte("controlCode") == 0x80 for x in msgs)
    assert m.plan_remove_device("de.ad.00") == []


def test_plan_nuke_and_restore():
    m = _modem_with_db()
    assert len(m.plan_nuke()) == 3
    loaded = DB()
    loaded.add_record(LinkRecord(0, A("11.22.33"), 0xE2, 1, [0, 0, 1]))
    restore = m.plan_restore(loaded)
    assert len(restore) == 1 and restore[0].get_byte("controlCode") == 0x40


def test_registry():
    assert isinstance(registry.device_for_model("2477D", "x", "aa.bb.cc"), Dimmer2477D)
    assert isinstance(registry.device_for_model("2477S", "x", "aa.bb.cc"), Switch2477S)
    assert isinstance(registry.device_for_model("2487S", "x", "aa.bb.cc"), Keypad2487S)
    assert isinstance(registry.device_for_model("2413U", "x", "aa.bb.cc"), Modem)
    assert isinstance(registry.device_for_model("2448A7", "x", "aa.bb.cc"), Modem)
    # unknown/unsupported models fall back to a generic base Device
    from insteon_ui.devices.base import Device
    assert type(registry.device_for_model("9999", "x", "aa.bb.cc")) is Device
    assert type(registry.device_for_model("generic", "x", "aa.bb.cc")) is Device
    assert registry.model_for_devcat(0x01) == "2477D"
    assert registry.model_for_devcat(0x02) == "2477S"
    assert registry.model_for_devcat(0x03) == "2413U"
    assert registry.model_for_devcat(0xFF) is None


def test_plan_write_rebuilds_an_address_group_with_a_removal():
    m = Modem("m", "33.44.55")
    m.db = DB()
    m.db.add_record(LinkRecord(0, A("11.22.33"), 0xA2, 1, [255, 28, 1]))  # responder g1
    m.db.add_record(LinkRecord(0, A("11.22.33"), 0xE2, 1, [0, 0, 1]))     # controller g1
    m.db.add_record(LinkRecord(0, A("44.55.66"), 0xE2, 3, [0, 0, 3]))
    ops = [("modify", "11.22.33", 1, True, [3, 0, 1]),      # changed controller...
           ("remove", "11.22.33", 1, False, [255, 28, 1]),  # ...and the responder goes
           ("modify", "44.55.66", 3, True, [9, 9, 3]),      # a modify alone rebuilds too
           ("add", "77.88.99", 2, False, [255, 28, 2])]
    working = [("11.22.33", 1, True, [3, 0, 1]), ("44.55.66", 3, True, [9, 9, 3]),
               ("77.88.99", 2, False, [255, 28, 2])]
    msgs = m.plan_write(ops, working)
    seq = [(x.get_byte("controlCode"), x.get_byte("recordFlags"),
            str(x.get_address("linkAddress")), x.get_byte("ALLLinkGroup"),
            [x.get_byte(f"linkData{i}") for i in (1, 2, 3)]) for x in msgs]
    assert seq == [
        (0x80, 0x00, "11.22.33", 1, [0, 0, 0]),   # both records on (11.22.33, 1) deleted
        (0x80, 0x00, "11.22.33", 1, [0, 0, 0]),
        (0x40, 0xE2, "11.22.33", 1, [3, 0, 1]),   # the working one re-added, with its data
        (0x80, 0x00, "44.55.66", 3, [0, 0, 0]),   # the hub NAKs an add over an existing record
        (0x40, 0xE2, "44.55.66", 3, [9, 9, 3]),
        (0x41, 0xA2, "77.88.99", 2, [255, 28, 2]),
    ]
    # a removal the modem no longer holds: nothing to delete, nothing to re-add
    assert m.plan_write([("remove", "aa.bb.cc", 5, True, [0, 0, 5])], []) == []
