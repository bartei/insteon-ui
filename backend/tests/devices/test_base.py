from insteon_ui.devices.dimmer import Dimmer2477D
from insteon_ui.devices.linkdb import LinkRecord
from insteon_ui.protocol.address import InsteonAddress


def _dev(db):
    d = Dimmer2477D("d", "aa.bb.cc")
    d.db = db
    return d


def test_command_builders(sane_db):
    d = _dev(sane_db)
    assert (d.ping_msg().get_byte("command1"), d.ping_msg().get_byte("command2")) == (0x0F, 0x01)
    assert d.get_id_msg().get_byte("command1") == 0x10
    q = d.aldb_query_msg()
    assert q.get_byte("command1") == 0x2F and q.is_extended()
    sr = d.set_record_msg(0x0FFF, "11.22.33", 1, 0xE2, [3, 28, 1])
    assert sr.get_byte("userData2") == 0x02
    r = LinkRecord(0x0FF7, InsteonAddress("11.22.33"), 0xA2, 3, [255, 28, 1])
    assert d.set_record_msg_for(r).get_byte("userData4") == 0xF7
    assert d.enter_linking_mode_msg(5).get_byte("command1") == 0x09
    assert d.enter_linking_mode_ext_msg(5).is_extended()
    assert d.exit_linking_mode_msg().get_byte("command1") == 0x08
    assert d.enter_unlinking_mode_msg(5).get_byte("command1") == 0x0A


def test_std_ext_addressing_and_repr(sane_db):
    d = _dev(sane_db)
    assert d.ping_msg().get_address("toAddress") == InsteonAddress("aa.bb.cc")
    assert d._ext(0x2E, 0x02, [0, 0, 0]).is_extended()
    assert "Dimmer2477D" in repr(d) and "AA.BB.CC" in repr(d)


def test_planner_wrappers(sane_db):
    d = _dev(sane_db)
    assert d.plan_add_controller("11.22.33", 1) == []  # already linked
    assert len(d.plan_add_controller("77.88.99", 2)) == 2  # append
    assert len(d.plan_add_responder("77.88.99", 2)) == 2
    assert len(d.plan_add_responder("77.88.99", 2, [1, 2, 3])) == 2
    assert len(d.plan_remove_controller("11.22.33", 1)) == 1
    assert d.plan_remove_responder("de.ad.00", 1) == []
    assert len(d.plan_remove_device("11.22.33")) == 1
    assert len(d.plan_replace_device("11.22.33", "aa.bb.cc")) == 1
    assert len(d.plan_move_record(0x0FFF, 0x0FF7)) == 1
    assert len(d.plan_remove_last_record()) == 1
    assert len(d.plan_remove_last_records(1)) == 1
    assert len(d.plan_nuke()) == 2
    assert len(d.plan_set_onlevel_responder("44.55.66", 1, 100)) == 1
    assert [r.data for r in d.plan_set_controller_data("11.22.33", 1, [0, 0, 1])] == [[0, 0, 1]]
