from insteon_ui.devices.linkdb import DB, LinkRecord, ctrl_to_string
from insteon_ui.protocol.address import InsteonAddress

from .conftest import rec


def test_linkrecord_predicates_and_copy():
    r = LinkRecord(0x0FFF, InsteonAddress("11.22.33"), 0xE2, 1, [3, 28, 1])
    assert r.is_valid() and r.is_controller() and r.is_high_water()
    r2 = LinkRecord(0, InsteonAddress("11.22.33"), 0xA2, 1, [0, 0, 0])
    assert not r2.is_controller()
    c = r.copy()
    assert c is not r and c.addr is not r.addr
    assert c.offset == r.offset and c.data == r.data


def test_ctrl_to_string():
    assert ctrl_to_string(0xE2) == " CTRL "  # valid controller
    assert ctrl_to_string(0xA2) == " RESP "  # valid responder
    assert ctrl_to_string(0x00) == "(STOP)"  # invalid, not ctrl/resp
    assert ctrl_to_string(0x62) == "(CTRL)"  # invalid controller


def test_clear_and_top():
    db = DB()
    db.add_record(rec(0x0FFF, "11.22.33", 0xE2, 1, [0, 0, 0]))
    assert db.get_number_of_records() == 1
    db.clear()
    assert db.get_number_of_records() == 0
    db.set_top_of_database(0x1FFF)
    assert db.top_of_database == 0x1FFF


def test_get_records_ordering():
    db = DB()
    # multiple addrs/types/groups at distinct offsets
    db.add_record(rec(0x0FF7, "44.55.66", 0xA2, 2, [0, 0, 0]))
    db.add_record(rec(0x0FFF, "11.22.33", 0xE2, 1, [0, 0, 0]))
    arr = db.get_records_as_array()
    assert [r.offset for r in arr] == [0x0FFF, 0x0FF7]  # descending


def test_has_offset(sane_db):
    assert sane_db.has_offset(0x0FFF)
    assert not sane_db.has_offset(0x1234)


def test_append_offset_empty_and_nonempty(sane_db):
    assert DB().get_append_record_offset() == 0x0FFF  # empty -> top
    assert sane_db.get_append_record_offset() == 0x0FEF - 8


def test_add_stop_and_to_end():
    db = DB()
    db.add_record(rec(0x0FFF, "11.22.33", 0xE2, 1, [0, 0, 0]))
    db.add_stop_record()
    assert db.has_offset(0x0FFF - 8)
    db.add_record_to_end(rec(0, "44.55.66", 0xA2, 3, [1, 2, 3]))
    arr = db.get_records_as_array()
    assert arr[-1].addr == InsteonAddress("44.55.66")


def test_add_record_duplicate_control():
    db = DB()
    db.add_record(rec(0x0FFF, "11.22.33", 0xE2, 1, [0, 0, 0]), allow_duplicates=True)
    db.add_record(rec(0x0FFF, "11.22.33", 0xE2, 1, [9, 9, 9]), allow_duplicates=True)
    # same offset/addr/type/group bucket -> two records
    assert len(db.records[0x0FFF][InsteonAddress("11.22.33")][0xE2][1]) == 2
    db.add_record(rec(0x0FFF, "11.22.33", 0xE2, 1, [5, 5, 5]), allow_duplicates=False)
    assert len(db.records[0x0FFF][InsteonAddress("11.22.33")][0xE2][1]) == 1


def test_is_sane_variants(sane_db):
    assert sane_db.is_sane()
    assert not DB().is_sane()  # empty


def test_is_sane_wrong_top():
    db = DB()
    db.add_record(rec(0x0FF7, "11.22.33", 0xE2, 1, [0, 0, 0]))  # not at top
    assert not db.is_sane()


def test_is_sane_gap():
    db = DB()
    db.add_record(rec(0x0FFF, "11.22.33", 0xE2, 1, [0, 0, 0]))
    db.add_record(rec(0x0FE0, "44.55.66", 0x00, 0, [0, 0, 0]))  # gap
    assert not db.is_sane()


def test_is_sane_stop_bit_set():
    db = DB()
    db.add_record(rec(0x0FFF, "11.22.33", 0xE2, 1, [0, 0, 0]))
    db.add_record(rec(0x0FF7, "44.55.66", 0xA2, 1, [0, 0, 0]))  # high-water set -> no stop
    assert not db.is_sane()


def test_find_stop_addresses_empty():
    above, stop, below = DB().find_stop_record_addresses()
    assert (above, stop, below) == (0, 0x1FFF, 0x1FF7)


def test_find_stop_addresses_takes_the_first_end_mark():
    """An append that was cut short leaves two; the device stops at the first."""
    db = DB()
    db.add_record(rec(0x0FFF, "11.22.33", 0xE2, 1, [0, 0, 0]))
    db.add_record(rec(0x0FF7, "00.00.00", 0x00, 0, [0, 0, 0]))
    db.add_record(rec(0x0FEF, "00.00.00", 0x00, 0, [0, 0, 0]))
    assert db.find_stop_record_addresses() == (0x0FFF, 0x0FF7, 0x0FEF)


def test_remove_address(sane_db):
    sane_db.remove_address("11.22.33")
    assert not sane_db.has_offset(0x0FFF)


def test_record_present(sane_db):
    # search type must carry controller + high-water bits (0x42); record_present ORs 0x80.
    present = LinkRecord(0, InsteonAddress("11.22.33"), 0x42, 1, [3, 28, 1])
    assert sane_db.record_present(present, match_data=True)
    absent = LinkRecord(0, InsteonAddress("11.22.33"), 0x42, 1, [9, 9, 9])
    assert not sane_db.record_present(absent, match_data=True)


def test_active_records_array(sane_db):
    active = sane_db.get_active_records_as_array()
    assert {str(r.addr) for r in active} == {"11.22.33", "44.55.66"}


def test_find_active_records_controller_filter(sane_db):
    # to match controllers, the search type must carry the controller bit (0x40)
    search = LinkRecord(0, InsteonAddress("11.22.33"), 0x40, 1, [0, 0, 0])
    got = sane_db.find_active_records(search, True, False, False, match_controller=True)
    assert len(got) == 1 and got[0].is_controller()


def test_find_inactive_and_free():
    db = DB()
    db.add_record(rec(0x0FFF, "11.22.33", 0x22, 1, [0, 0, 0]))  # inactive (bit7 clear)
    search = LinkRecord(0, InsteonAddress("11.22.33"), 0xE2, 1, [0, 0, 0])
    assert db.find_inactive_record(search, True, True, False) is not None
    free = LinkRecord(0x0FFF, InsteonAddress("00.00.00"), 0x22, 0, [0, 0, 0])
    assert db.find_free_record(free) is not None


def test_find_all_records(sane_db):
    search = LinkRecord(0, InsteonAddress("00.00.00"), 0, 0, [0, 0, 0])
    allrecs = sane_db.find_all_records(search, False, False, False)
    # all non-stop (high-water set) records
    assert len(allrecs) == 2


def test_find_record_data_mismatch_early_return(sane_db):
    # match_data with a non-matching first record returns None (faithful quirk)
    search = LinkRecord(0, InsteonAddress("11.22.33"), 0xC2, 1, [9, 9, 9])
    assert sane_db.find_record(search, 0xC2, True, True, True, False) is None


def test_find_record_return_all_with_data_match(sane_db):
    search = LinkRecord(0, InsteonAddress("11.22.33"), 0xC2, 1, [3, 28, 1])
    got = sane_db.find_record(search, 0xC2, True, True, True, True)
    assert len(got) == 1 and got[0].offset == 0x0FFF


def test_record_at(sane_db):
    r = sane_db.record_at(0x0FFF)
    assert r is not None and r.addr == InsteonAddress("11.22.33")
    assert sane_db.record_at(0x1234) is None


def test_put_record_replaces_at_offset(sane_db):
    # replace the record at 0x0FFF with a different one
    sane_db.put_record(rec(0x0FFF, "77.88.99", 0xA2, 2, [1, 2, 3]))
    at = [r for r in sane_db.get_records_as_array() if r.offset == 0x0FFF]
    assert len(at) == 1
    assert at[0].addr == InsteonAddress("77.88.99") and at[0].group == 2
    # putting at a brand-new offset adds it
    sane_db.put_record(rec(0x0FE7, "aa.bb.cc", 0xE2, 3, [0, 0, 3]))
    assert sane_db.has_offset(0x0FE7)


def test_drop_below_end(sane_db):
    records = sane_db.get_records_as_array()
    sane_db.put_record(rec(0x0FE7, "aa.bb.cc", 0x22, 3, [0, 0, 3]))
    assert not sane_db.is_sane()
    sane_db.drop_below_end()
    assert sane_db.is_sane() and sane_db.get_records_as_array() == records


def test_save_and_load(tmp_path, sane_db):
    path = tmp_path / "db.txt"
    n = sane_db.save(str(path))
    assert n == 3
    loaded = DB()
    loaded.load(str(path))
    assert loaded.get_number_of_records() == 3
    assert loaded.is_sane()
