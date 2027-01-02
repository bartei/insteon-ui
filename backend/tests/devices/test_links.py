import itertools

import pytest

from insteon_ui.devices import links
from insteon_ui.devices.linkdb import DB
from insteon_ui.protocol.address import InsteonAddress

from .conftest import rec


def test_add_link_already_linked(sane_db):
    assert links.plan_add_link(sane_db, "11.22.33", 1, [0, 0, 1], True) == []


def test_add_link_reuse_same_addr_group():
    db = DB()
    db.add_record(rec(0x0FFF, "11.22.33", 0x22, 1, [0, 0, 0]))  # inactive, same addr+group
    ops = links.plan_add_link(db, "11.22.33", 1, [3, 28, 1], True)
    assert len(ops) == 1 and ops[0].offset == 0x0FFF and ops[0].type == 0xE2


def test_add_link_reuse_same_addr_other_group():
    db = DB()
    db.add_record(rec(0x0FFF, "11.22.33", 0x22, 1, [0, 0, 0]))  # inactive, group 1
    ops = links.plan_add_link(db, "11.22.33", 2, [3, 28, 1], True)  # want group 2
    assert len(ops) == 1 and ops[0].offset == 0x0FFF and ops[0].group == 2


def test_add_link_reuse_any_free():
    db = DB()
    db.add_record(rec(0x0FFF, "99.99.99", 0x22, 5, [0, 0, 0]))  # inactive, other addr
    ops = links.plan_add_link(db, "11.22.33", 1, [3, 28, 1], True)
    assert len(ops) == 1 and ops[0].addr == InsteonAddress("11.22.33")


def test_add_link_append_when_full(sane_db):
    ops = links.plan_add_link(sane_db, "77.88.99", 2, [255, 28, 1], False)
    assert len(ops) == 2
    assert ops[0].addr == InsteonAddress("00.00.00") and ops[0].offset == 0x0FE7
    assert ops[1].addr == InsteonAddress("77.88.99") and ops[1].offset == 0x0FEF
    assert ops[1].type == 0xA2  # responder


def test_remove_link_found_and_missing(sane_db):
    ops = links.plan_remove_link(sane_db, "11.22.33", 1, True)
    assert len(ops) == 1 and ops[0].type == 0x22  # deactivated
    assert links.plan_remove_link(sane_db, "de.ad.00", 1, True) == []


def test_modify_onlevel_found_and_missing(sane_db):
    ops = links.plan_modify_onlevel(sane_db, "44.55.66", 1, 100, 20, 1)
    assert len(ops) == 1 and ops[0].data == [100, 20, 1] and ops[0].offset == 0x0FF7
    assert links.plan_modify_onlevel(sane_db, "de.ad.00", 1, 1, 1, 1) == []


def test_remove_device(sane_db):
    ops = links.plan_remove_device(sane_db, "11.22.33")
    assert len(ops) == 1 and ops[0].type == 0xE2 & 0x3F
    assert links.plan_remove_device(sane_db, "de.ad.00") == []


def test_remove_last_record(sane_db):
    ops = links.plan_remove_last_record(sane_db)
    assert len(ops) == 1 and ops[0].offset == 0x0FF7
    assert links.plan_remove_last_record(DB()) == []


def test_remove_last_records_and_nuke(sane_db):
    assert len(links.plan_remove_last_records(sane_db, 1)) == 1
    assert len(links.plan_remove_last_records(sane_db, -1)) == 2  # nuke
    assert links.plan_remove_last_records(DB()) == []


def test_move_record(sane_db):
    ops = links.plan_move_record(sane_db, 0x0FFF, 0x0FF7)
    assert len(ops) == 1
    assert ops[0].offset == 0x0FF7 and ops[0].addr == InsteonAddress("11.22.33")
    assert links.plan_move_record(sane_db, 0x1234, 0x0FF7) == []


def test_replace_device(sane_db):
    ops = links.plan_replace_device(sane_db, "11.22.33", "aa.bb.cc")
    assert len(ops) == 1 and ops[0].addr == InsteonAddress("aa.bb.cc")
    assert links.plan_replace_device(sane_db, "de.ad.00", "aa.bb.cc") == []


# --- keypads: one responder record per button for the same controller + group ---

def _keypad_db():
    db = DB()
    db.add_record(rec(0x0FFF, "4C.07.49", 0xA2, 1, [255, 28, 1]))  # Load responds to hub g1
    db.add_record(rec(0x0FF7, "4C.07.49", 0xA2, 1, [0, 27, 4]))    # button B LED, same hub g1
    db.add_record(rec(0x0FEF, "00.00.00", 0x00, 0, [0, 0, 0]))     # stop
    return db


def test_add_responder_for_another_button_is_not_already_linked():
    db = _keypad_db()
    # button C (data3 5) for the same hub group: a NEW record, not "already linked"
    ops = links.plan_add_link(db, "4C.07.49", 1, [255, 28, 5], False)
    assert ops and ops[-1].data == [255, 28, 5] and ops[-1].type == 0xA2
    # the same button again is already linked
    assert links.plan_add_link(db, "4C.07.49", 1, [9, 9, 4], False) == []


def test_remove_responder_picks_the_button():
    db = _keypad_db()
    ops = links.plan_remove_link(db, "4C.07.49", 1, False, button=4)
    assert [(o.offset, o.data[2]) for o in ops] == [(0x0FF7, 4)]
    assert ops[0].type & 0x80 == 0  # deactivated
    assert links.plan_remove_link(db, "4C.07.49", 1, False, button=6) == []
    # no button: the first matching record (old behaviour)
    assert len(links.plan_remove_link(db, "4C.07.49", 1, False)) == 1


def test_modify_onlevel_targets_the_button():
    db = _keypad_db()
    ops = links.plan_modify_onlevel(db, "4C.07.49", 1, 255, 27, 4)
    assert [(o.offset, o.data) for o in ops] == [(0x0FF7, [255, 27, 4])]
    assert links.plan_modify_onlevel(db, "4C.07.49", 1, 255, 27, 6) == []


def test_find_active_record_still_available(sane_db):
    from insteon_ui.devices.linkdb import LinkRecord
    search = LinkRecord(0, InsteonAddress("11.22.33"), 0xE2, 1, [0, 0, 0])
    found = sane_db.find_active_record(search)
    assert found is not None and found.group == 1


HUB, END, FREE = "4C.07.49", ("00.00.00", 0x00, 0, [0, 0, 0]), ("11.22.33", 0x22, 7, [0, 0, 0])


def _link(group, addr="11.22.33"):
    return (addr, 0xE2, group, [0, 0, group])


@pytest.mark.parametrize("rows", [
    [_link(1, HUB), _link(2), _link(3), END],
    [_link(2), _link(1, HUB), FREE, _link(3), END],
    [_link(1, HUB), FREE, _link(2), END, END],  # an append that was cut short
    [_link(1, HUB), _link(2, HUB), _link(3), _link(4), _link(5), END],
])
def test_slot_writes_can_stop_anywhere(rows):
    """Every way to rearrange the rows, stopped after every write."""
    top = 0x0FFF
    for wanted in itertools.permutations(rows):
        db = DB()
        for i, row in enumerate(rows):
            db.add_record(rec(top - 8 * i, *row))
        now = list(rows)
        changes = [rec(top - 8 * i, *row) for i, row in enumerate(wanted) if row != rows[i]]
        ordered = links.order_slot_writes(db, changes, HUB)
        assert len(ordered) == len(changes)
        for r in ordered:
            now[(top - r.offset) // 8] = (str(r.addr), r.type, r.group, r.data)
            assert END in now
            # still complete, so it can go on, unless the only hub link has to be saved first
            if r is not ordered[-1] and wanted[-1] != END and wanted[-1] != _link(1, HUB):
                assert now[-1] == END
            in_use = wanted[:wanted.index(END)]  # the device doesn't see the others
            assert sum(row[1] & 0x80 > 0 and row not in now for row in in_use) <= 1
            if not any(row[0] == HUB for row in now):  # only if the user moved it below the end
                assert not any(row[0] == HUB for row in in_use)
        assert now == list(wanted)


def test_slot_writes_close_a_gap_without_losing_a_link():
    db = DB()
    for i, row in enumerate([_link(1), FREE, _link(3), END]):
        db.add_record(rec(0x0FFF - 8 * i, *row))
    changes = [rec(0x0FE7, *FREE), rec(0x0FEF, *END), rec(0x0FF7, *_link(3))]
    assert links.order_slot_writes(db, changes, HUB) == changes[::-1]
