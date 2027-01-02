from insteon_ui.services import worktree
from insteon_ui.services.manager import InsteonManager
from insteon_ui.services.worktree import LogicalLink


def test_diff_add_remove_modify():
    base = [LogicalLink("11.22.33", 1, True, [0, 0, 1]),
            LogicalLink("44.55.66", 2, False, [255, 28, 1])]
    work = [LogicalLink("11.22.33", 1, True, [0, 0, 1]),        # unchanged
            LogicalLink("44.55.66", 2, False, [128, 28, 1]),    # modified
            LogicalLink("77.88.99", 3, False, [255, 28, 1])]    # added
    ops = worktree.diff(work, base)
    actions = {(o["action"], o["link"].addr) for o in ops}
    assert ("modify", "44.55.66") in actions
    assert ("add", "77.88.99") in actions
    # nothing removed
    assert not any(o["action"] == "remove" for o in ops)


def test_annotate_tags_status_and_lists_removed():
    base = [LogicalLink("11.22.33", 1, True, [0, 0, 1]),      # unchanged
            LogicalLink("44.55.66", 2, False, [255, 28, 1]),  # modified below
            LogicalLink("AA.BB.CC", 4, False, [255, 28, 1])]  # removed below
    work = [LogicalLink("11.22.33", 1, True, [0, 0, 1]),
            LogicalLink("44.55.66", 2, False, [128, 28, 1]),
            LogicalLink("77.88.99", 3, False, [255, 28, 1])]  # added
    records, removed = worktree.annotate(work, base)
    assert [(r["addr"], r["status"]) for r in records] == [
        ("11.22.33", None), ("44.55.66", "modified"), ("77.88.99", "added")]
    assert [(r["addr"], r["group"], r["status"]) for r in removed] == [("AA.BB.CC", 4, "removed")]
    assert removed[0]["is_controller"] is False and removed[0]["data"] == [255, 28, 1]


def test_annotate_clean_copy_has_no_status():
    links = [LogicalLink("11.22.33", 1, True, [0, 0, 1])]
    records, removed = worktree.annotate(links, list(links))
    assert records[0]["status"] is None
    assert removed == []


def test_annotate_duplicate_keys_are_not_modified():
    # real-world: two responder records for the hub on group 0 with different data
    dup = [LogicalLink("4C.07.49", 0, False, [0, 28, 0]),
           LogicalLink("4C.07.49", 0, False, [0, 27, 0])]
    records, removed = worktree.annotate(list(dup), list(dup))
    assert [r["status"] for r in records] == [None, None]
    assert removed == []
    # editing one of them only flags that one
    work = [LogicalLink("4C.07.49", 0, False, [0, 28, 0]),
            LogicalLink("4C.07.49", 0, False, [9, 27, 0])]
    records, _ = worktree.annotate(work, list(dup))
    assert [r["status"] for r in records] == [None, "modified"]


def test_to_records_roundtrip():
    links = [LogicalLink("11.22.33", 1, True, [0, 0, 1])]
    recs = worktree.to_records(links)
    assert recs[0]["is_controller"] and recs[0]["is_valid"]
    assert recs[0]["addr"] == "11.22.33"


async def test_offline_read_edit_diff_write(config, sim):
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    await mgr.connect()
    try:
        res = await mgr.read_all()
        assert {d["name"] for d in res["devices"]} == {"lamp", "fan", "modem"}
        assert mgr.diff() == []  # fresh read: working == baseline

        # offline edit — no hardware writes, just the working copy
        mgr.edit_link("lamp", "modem", 5)
        d = mgr.diff()
        assert any(e["device"] == "lamp" and e["action"] == "add" for e in d)
        assert any(e["device"] == "modem" and e["action"] == "add" for e in d)
        wr = mgr.working_records("lamp")
        assert any(r["status"] == "added" for r in wr["records"])
        assert wr["removed"] == []
        recs = wr["records"]
        assert any(r["is_controller"] for r in recs)

        # push to hardware; diff clears and the modem really got the record
        await mgr.write_all()
        assert mgr.diff() == []
        modem_db = await mgr.read_aldb("modem")
        assert any(str(r.addr) == "22.33.44" for r in modem_db.get_records_as_array())
    finally:
        await mgr.disconnect()


async def test_write_device_and_pending(config, sim):
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    await mgr.connect()
    try:
        await mgr.read_all()
        mgr.edit_link("lamp", "modem", 5)
        assert mgr.device_pending("lamp") == 1
        assert mgr.device_pending("modem") == 1
        r = await mgr.write_device("lamp")     # sync just the lamp
        assert r["writes"] >= 1
        assert mgr.device_pending("lamp") == 0
        assert mgr.device_pending("modem") == 1  # modem still has its change
    finally:
        await mgr.disconnect()


async def test_offline_edits_allowed_in_safe_mode(config, sim):
    mgr = InsteonManager(config, stream_factory=lambda: sim)
    await mgr.connect()
    try:
        mgr.read_only = True
        await mgr.read_all()
        mgr.edit_link("lamp", "modem", 7)      # offline edit is allowed
        assert mgr.diff()
        import pytest
        with pytest.raises(PermissionError):    # but writing is blocked
            await mgr.write_all()
    finally:
        await mgr.disconnect()


def test_responder_identity_includes_the_button():
    load = LogicalLink("4C.07.49", 1, False, [255, 28, 1])
    led_b = LogicalLink("4C.07.49", 1, False, [0, 27, 4])
    ctrl = LogicalLink("4C.07.49", 1, True, [0, 0, 1])
    assert load.key() != led_b.key()
    assert ctrl.key() == ("4C.07.49", 1, True, None)
    # two buttons are two records: nothing modified, nothing removed
    records, removed = worktree.annotate([load, led_b], [load, led_b])
    assert [r["status"] for r in records] == [None, None] and removed == []
    # dropping the LED is a removal of exactly that record
    ops = worktree.diff([load], [load, led_b])
    assert [(o["action"], o["link"].data[2]) for o in ops] == [("remove", 4)]
    assert led_b.matches("4c.07.49", 1, False) and led_b.matches("4C.07.49", 1, False, 4)
    assert not led_b.matches("4C.07.49", 1, False, 1)


def test_missed_counts_copies():
    a, b, c = (LogicalLink("11.22.33", 1, False, [level, 28, 1]) for level in (255, 100, 0))
    other = LogicalLink("44.55.66", 2, True, [0, 0, 2])
    assert worktree.missed([a, b, b, other], [b]) == [a, b, other]
    assert worktree.missed([a, b, other], [other, b, a]) == []
    assert worktree.missed([a, b], [b, c]) == []  # one was changed on the device
    assert worktree.missed([a, b], [b, b, b]) == []
