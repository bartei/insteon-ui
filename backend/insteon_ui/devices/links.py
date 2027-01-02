"""Pure ALDB write-planners.

Given a fully-downloaded :class:`DB` and an intent, each function returns the
ordered list of records to poke (each :class:`LinkRecord` corresponds to one
``setRecord(offset, addr, group, type, data)`` write). No IO happens here; the
services layer executes the plan with ACK waits, pacing and retries.

Faithful port of the ``DBBuilderListener`` subclasses in ``python/device.py``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from ..protocol.address import InsteonAddress
from .linkdb import DB, LinkRecord

DEFAULT_LINK_DATA = [0x03, 0x1F, 0xEF]
_STOP = InsteonAddress("00.00.00")


def _link_type(is_controller: bool, valid: bool = True) -> int:
    t = (1 << 6) if is_controller else 0
    t |= (1 << 1)  # high-water mark
    t |= (1 << 5)  # unused, but always 1
    if valid:
        t |= (1 << 7)
    return t


def _search(addr: InsteonAddress, link_type: int, group: int,
            data: Sequence[int]) -> LinkRecord:
    return LinkRecord(0, InsteonAddress(addr), link_type, group, list(data))


def _active_matches(db: DB, addr: InsteonAddress, link_type: int, group: int,
                    button: int | None) -> list[LinkRecord]:
    """Active records with this address/role/group; for responders (``button`` not
    None) only the one whose data3 is that button — a keypad holds one responder
    record per button for the same controller + group."""
    search = _search(addr, link_type, group, [0, 0, 0])
    search.type |= 0x80
    found = db.find_record(search, 0xC2, True, True, False, True) or []
    return [r for r in found if button is None or r.data[2] == button]


def plan_add_link(db: DB, link_addr: InsteonAddress | str, group: int,
                  data: Sequence[int], is_controller: bool) -> list[LinkRecord]:
    """Add a controller/responder link, reusing an inactive slot or appending."""
    addr = InsteonAddress(link_addr)
    data = list(data)
    link_type = _link_type(is_controller)

    if _active_matches(db, addr, link_type, group, None if is_controller else data[2]):
        return []  # already linked (responders: this very button)

    rec = db.find_inactive_record(_search(addr, link_type, group, data), True, True, False)
    if rec is None:
        rec = db.find_inactive_record(_search(addr, link_type, group, data), True, False, False)
    if rec is None:
        rec = db.find_inactive_record(_search(addr, link_type, group, data), False, False, False)

    if rec is not None:
        return [LinkRecord(rec.offset, addr, link_type, group, data)]

    # No unused record: write a new stop record one slot down, reuse the old stop.
    _above, stop, below = db.find_stop_record_addresses()
    return [
        LinkRecord(below, InsteonAddress(_STOP), 0x00, 0x00, [0, 0, 0]),
        LinkRecord(stop, addr, link_type, group, data),
    ]


def plan_remove_link(db: DB, link_addr: InsteonAddress | str, group: int,
                     is_controller: bool, button: int | None = None) -> list[LinkRecord]:
    """Deactivate the matching active link record (clears valid + controller bits).
    For responders ``button`` (data3) picks which button's record; None = the first."""
    addr = InsteonAddress(link_addr)
    found = _active_matches(db, addr, _link_type(is_controller), group,
                            None if is_controller else button)
    if not found:
        return []
    rec = found[0]
    return [LinkRecord(rec.offset, rec.addr, rec.type & 0x3F, rec.group, list(rec.data))]


def plan_modify_onlevel(db: DB, link_addr: InsteonAddress | str, group: int,
                        level: int, ramprate: int, button: int,
                        is_controller: bool = False) -> list[LinkRecord]:
    """Rewrite the data (on-level, ramp-rate, button) of a matching active record."""
    addr = InsteonAddress(link_addr)
    data = [level, ramprate, button]
    found = _active_matches(db, addr, _link_type(is_controller), group,
                            None if is_controller else button)
    if not found:
        return []
    rec = found[0]
    return [LinkRecord(rec.offset, rec.addr, rec.type, rec.group, data)]


def plan_remove_device(db: DB, link_addr: InsteonAddress | str) -> list[LinkRecord]:
    """Deactivate every active record for an address."""
    addr = InsteonAddress(link_addr)
    search = LinkRecord(0, addr, 0, 0, [0, 0, 0])
    records = db.find_active_records(search, True, False, False)
    return [
        LinkRecord(r.offset, r.addr, r.type & 0x3F, r.group, list(r.data))
        for r in records
    ]


def plan_remove_last_record(db: DB) -> list[LinkRecord]:
    """Null out the record just above the stop record (removes the last link)."""
    above, _stop, _below = db.find_stop_record_addresses()
    if above == 0:
        return []  # db already empty
    return [LinkRecord(above, InsteonAddress(_STOP), 0x00, 0x00, [0, 0, 0])]


def plan_remove_last_records(db: DB, num: int = -1) -> list[LinkRecord]:
    """Null the last ``num`` records (``num == -1`` nukes the whole database)."""
    search = LinkRecord(0, InsteonAddress(_STOP), 0, 0, [0, 0, 0])
    records = db.find_all_records(search, False, False, False)
    ops: list[LinkRecord] = []
    for i, rec in enumerate(reversed(records)):
        if num > 0 and i >= num:
            break
        ops.append(LinkRecord(rec.offset, InsteonAddress(_STOP), 0, 0, [0, 0, 0]))
    return ops


def plan_move_record(db: DB, from_offset: int, to_offset: int) -> list[LinkRecord]:
    """Copy a record's content from one offset to another."""
    by_offset = {r.offset: r for r in db.get_records_as_array()}
    old = by_offset.get(from_offset)
    new = by_offset.get(to_offset)
    if old is None or new is None:
        return []
    return [LinkRecord(new.offset, old.addr, old.type, old.group, list(old.data))]


def order_slot_writes(db: DB, recs: Sequence[LinkRecord],
                      hub: InsteonAddress | str) -> list[LinkRecord]:
    """Order raw slot changes so that it does the least harm if they stop halfway.

    There is always an end mark, or the device reads on through whatever lies below. The old
    one goes last: without it the saved list looks incomplete, and can't be written again.
    A record is overwritten once it is stored in its new slot. If records only trade places,
    one has to go first: never the last one to the hub, or the device stops obeying the app."""
    hub = InsteonAddress(hub)
    slots = {r.offset: r for r in db.get_records_as_array()}

    def content(rec: LinkRecord) -> tuple:
        return rec.addr, rec.type, rec.group, tuple(rec.data)

    def harm(rec: LinkRecord) -> tuple[bool, ...]:
        old = slots.get(rec.offset)
        is_end = old is not None and not old.is_high_water()
        lost = old is not None and old.is_valid() and stored[content(old)] == 1
        return (is_end and rec.is_high_water() and end_marks == 1,
                lost and old.addr == hub and hub_links == 1, is_end, lost,
                not rec.is_high_water(), rec.addr != hub)

    left, ordered = list(recs), []
    while left:
        stored = Counter(content(r) for r in slots.values())
        end_marks = sum(not r.is_high_water() for r in slots.values())
        hub_links = sum(r.is_valid() and r.addr == hub for r in slots.values())
        rec = min(left, key=harm)
        left.remove(rec)
        ordered.append(rec)
        slots[rec.offset] = rec
    return ordered


def plan_replace_device(db: DB, old_addr: InsteonAddress | str,
                        new_addr: InsteonAddress | str) -> list[LinkRecord]:
    """Rewrite every record for ``old_addr`` to point at ``new_addr``."""
    old = InsteonAddress(old_addr)
    new = InsteonAddress(new_addr)
    search = LinkRecord(0, old, (1 << 1), 0, [])
    recs = db.find_record(search, 0x02, True, False, False, True)
    return [LinkRecord(r.offset, new, r.type, r.group, list(r.data)) for r in recs]
