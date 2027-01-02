"""In-memory Insteon link database (ALDB).

Faithful port of ``python/linkdb.py`` of insteon-terminal. Records are stored in
a nested map keyed ``offset -> addr -> type -> group -> [records]`` and searched
by masking the control byte. The control byte (``type``) bits are:

    bit7 = record in use / valid
    bit6 = controller (else responder)
    bit5 = unused, but always 1 in practice
    bit1 = high-water mark (clear on the terminating "stop" record)

The three ``data`` bytes for a light responder are (on-level, ramp-rate, button).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..protocol.address import InsteonAddress


def _addr_key(a: InsteonAddress) -> tuple[int, int, int, bool]:
    return (a.high, a.middle, a.low, a.x10)


@dataclass
class LinkRecord:
    offset: int
    addr: InsteonAddress
    type: int
    group: int
    data: list[int] = field(default_factory=lambda: [0, 0, 0])

    def is_valid(self) -> bool:
        return bool(self.type & (1 << 7))

    def is_controller(self) -> bool:
        return bool(self.type & (1 << 6))

    def is_high_water(self) -> bool:
        return bool(self.type & (1 << 1))

    def copy(self) -> LinkRecord:
        return LinkRecord(self.offset, InsteonAddress(self.addr), self.type,
                          self.group, list(self.data))


def ctrl_to_string(ctrl: int) -> str:
    """Render the controller/responder/stop label with validity brackets."""
    valid = ctrl & (0x01 << 7)
    open_b = " " if valid else "("
    close_b = " " if valid else ")"
    inner = "CTRL" if (ctrl & (0x01 << 6)) else ("RESP" if (ctrl & (1 << 1)) else "STOP")
    return open_b + inner + close_b


class DB:
    def __init__(self) -> None:
        self.records: dict = {}
        self.top_of_database = 0x0FFF

    def clear(self) -> None:
        self.records = {}

    def set_top_of_database(self, custom_delimiter: int) -> None:
        self.top_of_database = custom_delimiter

    # --- record enumeration ---------------------------------------------
    def get_records_as_array(self) -> list[LinkRecord]:
        arr: list[LinkRecord] = []
        for off in sorted(self.records, reverse=True):
            by_addr = self.records[off]
            for addr in sorted(by_addr, key=_addr_key):
                by_type = by_addr[addr]
                for typ in sorted(by_type):
                    by_group = by_type[typ]
                    for group in sorted(by_group):
                        arr.extend(by_group[group])
        return arr

    def get_number_of_records(self) -> int:
        return len(self.get_records_as_array())

    def has_offset(self, off: int) -> bool:
        return off in self.records

    # --- appending -------------------------------------------------------
    def get_append_record_offset(self) -> int:
        append_offset = int(self.top_of_database)
        if len(self.records) > 0:
            last_key = sorted(self.records.keys(), reverse=True)[-1]
            append_offset = int(last_key) - 0x08  # remove null record
        return append_offset

    def add_stop_record(self) -> None:
        self.add_record(
            LinkRecord(self.get_append_record_offset(), InsteonAddress("00.00.00"),
                       0, 0, [0, 0, 0]),
            allow_duplicates=True,
        )

    def add_record_to_end(self, rec: LinkRecord) -> None:
        """May overwrite the stop record."""
        self.add_record(
            LinkRecord(self.get_append_record_offset(), rec.addr, rec.type,
                       rec.group, rec.data),
            allow_duplicates=True,
        )

    def add_record(self, rec: LinkRecord, allow_duplicates: bool = True) -> None:
        by_addr = self.records.setdefault(rec.offset, {})
        by_type = by_addr.setdefault(rec.addr, {})
        by_group = by_type.setdefault(rec.type, {})
        if (rec.group not in by_group) or (not allow_duplicates):
            by_group[rec.group] = []
        by_group[rec.group].append(rec)

    def record_at(self, offset: int) -> LinkRecord | None:
        """Return the record stored at ``offset`` (or ``None``)."""
        bucket = self.records.get(offset)
        if not bucket:
            return None
        for by_type in bucket.values():
            for by_group in by_type.values():
                for recs in by_group.values():
                    if recs:
                        return recs[0]
        return None  # pragma: no cover - a present offset always holds a record

    def put_record(self, rec: LinkRecord) -> None:
        """Replace whatever is at ``rec.offset`` with ``rec`` (keeps a DB in sync
        with pokes we've just applied)."""
        self.records.pop(rec.offset, None)
        self.add_record(rec, allow_duplicates=False)

    def drop_below_end(self) -> None:
        """Forget what lies below the first end mark. The device doesn't look there, and
        with it the list would never count as complete again."""
        end = next((r.offset for r in self.get_records_as_array() if not r.is_high_water()), 0)
        self.records = {off: recs for off, recs in self.records.items() if off >= end}

    def remove_address(self, addr: InsteonAddress | str) -> None:
        search = LinkRecord(0, InsteonAddress(addr), 0, 0, [0, 0, 0])
        for rec in self.find_active_records(search, match_address=True,
                                            match_group=False, match_data=False):
            del self.records[rec.offset]

    # --- sanity ----------------------------------------------------------
    def is_sane(self) -> bool:
        records = self.get_records_as_array()
        if len(records) == 0:
            return False
        if records[0].offset != self.top_of_database:
            return False
        last_val = records[0].offset + 8
        for rec in records:
            if rec.offset + 8 != last_val:
                return False
            last_val = rec.offset
        if records[-1].type & (1 << 1):
            return False  # last record must have the stop bit set (high-water clear)
        return True

    def find_stop_record_addresses(self) -> tuple[int, int, int]:
        above_stop = 0
        stop = 0x1FFF
        records = self.get_records_as_array()
        if len(records) > 0:
            # The first end mark ends the list for the device. An append that was cut
            # short leaves a second one below it.
            stop = next((r.offset for r in records if not r.is_high_water()),
                        records[-1].offset)
        if stop < 0x1FFF:
            above_stop = stop + 8
        below_stop = stop - 8
        return above_stop, stop, below_stop

    # --- searches --------------------------------------------------------
    def record_present(self, rec: LinkRecord, match_address: bool = True,
                       match_group: bool = True, match_data: bool = True) -> bool:
        rec.type |= (1 << 7)
        mask = 0xC2
        return self.find_record(rec, mask, match_address, match_group, match_data) is not None

    def get_active_records_as_array(self) -> list[LinkRecord]:
        search = LinkRecord(0, InsteonAddress("00.00.00"), 0, 0, [0, 0, 0])
        return self.find_active_records(search, False, False, False)

    def find_all_records(self, rec: LinkRecord, match_address: bool = True,
                         match_group: bool = True, match_data: bool = False) -> list[LinkRecord]:
        rec.type = (1 << 1)
        mask = 0x02
        return self.find_record(rec, mask, match_address, match_group, match_data, True)

    def find_active_records(self, rec: LinkRecord, match_address: bool = True,
                            match_group: bool = True, match_data: bool = False,
                            match_controller: bool = False) -> list[LinkRecord]:
        rec.type |= (1 << 7)
        rec.type |= (1 << 1)
        mask = 0x82
        mask |= (1 << 6) if match_controller else 0
        return self.find_record(rec, mask, match_address, match_group, match_data, True)

    def find_active_record(self, rec: LinkRecord, match_address: bool = True,
                           match_group: bool = True, match_data: bool = False):
        rec.type |= (1 << 7)
        mask = 0xC2
        return self.find_record(rec, mask, match_address, match_group, match_data)

    def find_inactive_record(self, rec: LinkRecord, match_address: bool = True,
                             match_group: bool = True, match_data: bool = False):
        rec.type &= 0x7F
        mask = 0x82
        return self.find_record(rec, mask, match_address, match_group, match_data)

    def find_free_record(self, rec: LinkRecord, match_address: bool = False,
                         match_group: bool = False, match_data: bool = False):
        rec.offset &= 0x7F
        mask = 0xC2
        return self.find_record(rec, mask, match_address, match_group, match_data)

    def find_record(self, rec: LinkRecord, mask: int, match_address: bool = True,
                    match_group: bool = True, match_data: bool = True,
                    return_all: bool = False):
        recs: list[LinkRecord] = []
        for off in sorted(self.records, reverse=True):
            a = rec.addr
            recs_by_addr = {a: self.records[off].get(a, {})} if match_address \
                else self.records[off]
            for _addr, all_by_type in recs_by_addr.items():
                for rt, all_by_group in all_by_type.items():
                    if (rt & mask) != (rec.type & mask):
                        continue
                    recs_by_group = {rec.group: all_by_group.get(rec.group, [])} \
                        if match_group else all_by_group
                    for _group, rec_list in recs_by_group.items():
                        for tmprec in rec_list:
                            if not match_data:
                                if return_all:
                                    recs.append(tmprec)
                                    continue
                                return tmprec
                            if tmprec.data == rec.data:
                                if return_all:
                                    recs.append(tmprec)
                                else:
                                    return tmprec
                            elif not return_all:
                                return None
        return recs if return_all else None

    # --- file persistence (text format, as used by modem backup) ---------
    def save(self, filename: str) -> int:
        arr = self.get_records_as_array()
        with open(filename, "w") as f:
            for r in arr:
                d = r.data
                f.write(
                    f"{r.offset:04x} {str(r.addr):>8} {r.type:02x} {r.group:02x} "
                    f"{d[0] & 0xFF:02x} {d[1] & 0xFF:02x} {d[2] & 0xFF:02x}\n"
                )
        return len(arr)

    def load(self, filename: str) -> None:
        splitter = re.compile(r"[ \t\n\r:]+")
        with open(filename) as f:
            for line in f:
                parts = [p for p in splitter.split(line) if p != ""]
                offset, addr, typ, group, d1, d2, d3 = parts[:7]
                self.add_record(LinkRecord(
                    int(offset, 16), InsteonAddress(addr), int(typ, 16),
                    int(group, 16), [int(d1, 16), int(d2, 16), int(d3, 16)]),
                    True)
