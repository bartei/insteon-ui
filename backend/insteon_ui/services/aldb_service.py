"""Async ALDB download + write execution over a hub connection.

This is the IO half of the ALDB story: the pure planners in
``insteon_ui.devices.links`` decide WHAT to write; here we download the current
DB and execute the write-plan (poke for remote devices, 0x6f for the modem) with
ACK waiting and retries.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from dataclasses import replace

from loguru import logger

from ..devices import commands, parse
from ..devices.base import Device
from ..devices.linkdb import DB, LinkRecord
from ..devices.modem import Modem
from ..protocol.checksum import i1_checksum
from ..protocol.definitions import FAILURE_REPORT_CMD
from ..protocol.message import Msg
from ..transport.connection import HubConnection

#: called as ``on_record(unique_count, offset, is_stop)`` on each NEW record.
RecordCB = Callable[[int, int, bool], None]

#: i2CS NACK-of-direct cmd2 codes (Insteon i2CS spec).
NACK_REASONS = {
    0xFF: "sender not in device's database — link the hub to this device first",
    0xFE: "no load detected",
    0xFD: "incorrect checksum",
    0xFB: "illegal value",
}


def _is_ack_of_direct(m: Msg) -> bool:
    # 0x50 only: the hub's 0x5C failure report mimics ACK flags but means
    # the device did NOT answer.
    return m.get_command_number() == 0x50 and m.is_ack_of_direct()


def _checksum_ok(m: Msg) -> bool:
    return m.get_byte("userData14") == i1_checksum(
        0x2F, m.get_byte("command2"), m.get_bytes("userData1", 13))


def _record_from(m: Msg, device: Device) -> tuple[LinkRecord, bool] | None:
    """The ALDB record in ``m`` and whether it ends the list, or ``None`` if ``m``
    isn't a sound record sent by ``device``.

    Late records from the previously read device keep arriving while the next one
    is read, so the sender has to be checked.

    A device may leave the checksum 0, so a 0 that is wrong is accepted until the
    device has sent a real one.
    """
    if (m.get_command_number() != 0x51 or m.get_byte("command1") != 0x2F
            or m.get_addr("fromAddress") != device.address):
        return None
    check = m.get_byte("userData14")
    if _checksum_ok(m):
        # a right 0 proves nothing: it is also what a device without checksums sends
        device.sends_checksum = device.sends_checksum or check != 0
    elif check != 0 or device.sends_checksum:
        logger.debug("ALDB {}: dropped a record with a wrong checksum", device.address)
        return None
    rec, is_last = parse.parse_device_aldb_record(m)
    # real ALDB records sit at 8-aligned offsets (…7/…F) within [0, 0x0FFF];
    # anything else is a corrupted/spliced frame — drop it.
    if not (rec.offset <= 0x0FFF and rec.offset & 0x07 == 0x07):
        logger.debug("ALDB {}: dropped misaligned/out-of-range offset {:#06x}",
                     device.address, rec.offset)
        return None
    return rec, is_last


#: Missing records to ask for one at a time before requesting the whole list again.
#: Each takes 0.4 to 2 s, so this is less than half of a read's default budget. With a
#: saved list it is twice as many as were saved, if that is more and they are fast enough
#: (``LIST_PACE``): a new list would repeat those first.
MAX_SINGLE_READS = 20

#: Seconds per slot that single reads may take before the list is the better choice. A real
#: keypad sends 0.35 s per record, but long lists tend to break off, so twice that.
LIST_PACE = 0.7

#: How many times ``silence`` a dump may pause (14 s by default) while something missing is
#: still ahead of it. More than two polls that time out after 5 s.
DUMP_PAUSE = 4

#: Bits 3 and 4 of a record's flags, the "smart hop count". A device changes it by itself in
#: controller records, so 0xE2, 0xEA, 0xF2 and 0xFA are the same link.
HOP_COUNT = 0x18


def _same_link(a: LinkRecord, b: LinkRecord) -> bool:
    return replace(a, type=a.type & ~HOP_COUNT) == replace(b, type=b.type & ~HOP_COUNT)


async def read_device_db_streaming(
    conn: HubConnection, device: Device, *, budget: float = 70.0,
    silence: float = 3.5, limit: float = 600.0,
    seed: dict[int, LinkRecord] | None = None, on_record: RecordCB | None = None,
) -> tuple[DB, bool]:
    """Patiently stream a device's ALDB via the bulk ``0x2f`` dump.

    Real devices — especially large 6-button keypads — stream ALDB records
    SLOWLY (~1/sec) with 2-3x retransmits, and a full dump of a 65-record keypad
    takes ~50s (measured against real hardware, see docs/aldb_read_design.md).
    They also sometimes drop the initial dump request entirely. So instead of a
    short fixed timeout we:

    * accumulate records by offset (deduping the retransmits) into ``found``,
      seeded with any records a prior read already got;
    * when the device goes quiet for ``silence`` seconds, ask for the missing records
      one at a time (a long dump tends to lose records in the same places again), and
      if that isn't enough **re-kick** the dump. A read with a ``seed`` starts with
      the missing records too;
    * leave a dump alone for ``DUMP_PAUSE`` times as long if something missing is still
      ahead of it. A new request starts it over from the top, which costs minutes on a
      long list, and every send makes the hub drop what it has buffered;
    * don't take a hub that can't be polled for a silent device: only time up to
      ``IOStream.silent_until`` counts;
    * wait twice as long after each silence, until a new record arrives: a keypad that
      got many dump requests in a row only sent bare ACKs for a while;
    * give up once the device is quiet and ``budget`` seconds have passed without a new
      record, or after ``limit`` seconds in all. The time in which a dump repeats known
      records doesn't count. A dump that is under way is not cut short: a full list has
      512 records, which take more than 8 minutes at ~1/sec;
    * stop as soon as the list is whole down to its **stop record** (high-water bit
      clear), so small devices finish in ~1s.

    Returns ``(db, complete)`` where ``complete`` means the accumulated records form
    a **gap-free chain from the top (0x0FFF) down to the first stop record**. Slots
    below that are not part of the list and are left out.

    A wrong stop record (garbled, or saved before links were added) would cut off real
    links, so the device is asked for that slot once more. If it doesn't answer, the
    stop counts unless there are records below it.

    A saved list can be from before the device was linked anew. Its old links would even
    end properly, because devices send zeros for the slots below their list. So the first
    and the last of them are asked for again. If a saved link turns out to be wrong, none
    counts before the device has sent it again.

    Only sound records sent by this device count (see :func:`_record_from`). Records
    without a checksum are held as ``unproven``: they are dropped if the device turns
    out to send checksums, and accepted if it goes quiet without having sent one.
    """
    found: dict[int, LinkRecord] = dict(seed or {})
    saved = set(found)  # those the device hasn't sent in this read
    disputed: dict[int, LinkRecord] = {}  # what it sent instead, but without a checksum
    checked = False  # the first and the last of them are still right
    outdated = False  # one of them was wrong: the others count as missing
    unproven: set[int] = set()
    quiet = False  # nothing has arrived for ``wait`` seconds
    wait = silence
    woke = asyncio.Event()
    nack: dict[str, int] = {}
    asked: int | None = None  # the stop record's slot, once asked for again
    confirmed: int | None = None  # the same, once the device has sent it again
    requested = False  # a dump, in this read
    dumping = False  # a requested dump may still be sending
    position = 0x1007  # the last slot it sent; above the top if it hasn't started
    asked_alone: set[int] = set()  # a record from these slots doesn't have to be the dump
    alone, alone_time = 0, 0.0  # how many single reads so far, and the seconds they took
    started = last_new = since = time.monotonic()  # since: last record or request
    unreachable = 0  # hub 0x5C failure reports for our 0x2F request
    device.last_aldb_nack = None  # set below if the device refuses the request
    device.last_aldb_unreachable = False

    def missing(offset: int) -> bool:
        return (offset not in found or offset in disputed
                or (outdated and offset in saved))

    def first_gap() -> int | None:
        """The highest slot still missing, or ``None`` once every slot from the top down
        to the first stop record is there."""
        offset = 0x0FFF
        while not missing(offset):
            if not found[offset].is_high_water():
                return None
            offset -= 8
        return offset

    def stop() -> int | None:
        return max((o for o, r in found.items() if not r.is_high_water() and not missing(o)),
                   default=None)

    def complete() -> bool:
        if first_gap() is not None or (unproven and not quiet):
            return False
        end = stop()
        if any(o > end for o in saved) and not (checked or (requested and quiet)):
            return False
        if end in saved and end != confirmed and not quiet:
            return False
        # Saved records don't speak against a stop that the device has sent now.
        sent_now = end not in saved and end not in unproven
        return end == confirmed or (end == asked and not any(
            o < end and not (sent_now and o in saved) for o in found))

    def something_ahead() -> bool:
        """Will the dump, if it goes on, get to a slot that is still missing?"""
        end = stop()
        if end is None or (end in saved and end != confirmed and end < position):
            return True  # the end mark; a saved one may be a link by now
        return any(missing(o) for o in range(end, position, 8))

    def patience() -> float:
        """How long the device may be silent from ``since`` on."""
        normal = min(wait, max(silence, last_new + budget - since))
        # With nothing found yet there is nothing to lose: the request often gets lost.
        if found and dumping and something_ahead():
            return max(normal, DUMP_PAUSE * silence)
        return normal

    async def request_dump() -> None:
        nonlocal requested, dumping, position, since
        requested = dumping = True
        position = 0x1007
        await conn.send(device.aldb_query_msg())
        since = time.monotonic()

    def drop_saved(offset: int) -> None:
        """The device has something else in this slot."""
        nonlocal outdated
        saved.discard(offset)
        disputed.pop(offset, None)
        # a link in place of the end mark only means that the list has grown
        outdated |= found.pop(offset).is_high_water()

    def listener(m: Msg) -> None:
        nonlocal unreachable, last_new, quiet, wait, dumping, position, since
        # i2CS devices NAK the 0x2F request outright when the requester isn't
        # linked (cmd2=0xFF) — retrying is pointless, so abort with the reason.
        if (m.get_command_number() == 0x50 and m.is_nack_of_direct()
                and m.get_addr("fromAddress") == device.address
                and m.get_byte("command1") == 0x2F):
            nack["cmd2"] = m.get_byte("command2")
            woke.set()
            return
        # hub 0x5C: its retry engine gave up on our request — device unreachable.
        # Late replies can still arrive (RF is slow), so only count it here; the
        # main loop aborts after several reports with zero records.
        if (m.get_command_number() == FAILURE_REPORT_CMD
                and m.get_addr("fromAddress") == device.address
                and m.get_byte("command1") == 0x2F):
            unreachable += 1
            woke.set()
            return
        parsed = _record_from(m, device)
        if parsed is None:
            return
        rec, is_last = parsed
        now = time.monotonic()
        if dumping and not quiet:
            last_new += now - since  # the budget waits while the dump goes on
        quiet = False
        since = now  # known records count too: the device is still sending
        woke.set()
        if rec.offset not in asked_alone:
            dumping, position = True, rec.offset
        if device.sends_checksum:
            for offset in unproven:
                del found[offset]
            unproven.clear()
            disputed.clear()
        if rec.offset in saved:
            if _same_link(found[rec.offset], rec):
                found[rec.offset] = rec
                saved.discard(rec.offset)
                disputed.pop(rec.offset, None)
                if outdated:  # it was in doubt until now
                    last_new, wait = now, silence
            elif _checksum_ok(m):
                drop_saved(rec.offset)
            else:  # a garbled one must not replace it
                disputed[rec.offset] = rec
        if rec.offset not in found:
            found[rec.offset] = rec
            last_new, wait = now, silence
            if not _checksum_ok(m):
                unproven.add(rec.offset)
            logger.debug("ALDB {}: +record {:#06x} type={:02X} grp={} {} data={} "
                         "{} ({} total)", device.address, rec.offset, rec.type,
                         rec.group, rec.addr, rec.data,
                         "STOP" if is_last else "cont", len(found))
            if on_record is not None:
                on_record(len(found), rec.offset, is_last)
        else:
            logger.debug("ALDB {}: dup {:#06x} (retransmit)", device.address, rec.offset)

    async def read_slot(offset: int) -> LinkRecord | None:
        """Ask for one record. The listener stores it if the slot is still missing."""
        nonlocal since, alone, alone_time
        begun = time.monotonic()
        asked_alone.add(offset)
        rec, was_dumping, before = None, dumping, disputed.get(offset)
        for _ in range(3):
            rec = await read_one_record(conn, device, offset, retries=1,
                                        timeout=min(silence, 2.0))
            since = time.monotonic()
            if rec is not None or dumping > was_dumping:
                break
        alone, alone_time = alone + 1, alone_time + since - begun
        if rec is not None and rec == before == disputed.get(offset):
            drop_saved(offset)  # the same again, so it isn't garbled
            found[offset] = rec
            unproven.add(offset)
        return rec

    def too_slow() -> bool:
        """Would the slots still missing take longer one by one than the list?"""
        slots = range(min(found), 0x1000, 8)
        left = sum(missing(o) for o in slots)
        return alone_time * (1 + left / alone) > LIST_PACE * len(slots)

    async def ask_for_missing() -> None:
        """Until one doesn't come in time, or a dump that seemed to have ended goes on."""
        for n in range(max(MAX_SINGLE_READS, 2 * len(seed or {}))):
            gap = first_gap()
            if gap is None or nack or time.monotonic() >= started + limit:
                break
            if n >= MAX_SINGLE_READS and too_slow():
                break
            if await read_slot(gap) is None or dumping:
                break

    async def check_saved() -> None:
        nonlocal checked
        for pick in (max, min):
            left = [o for o in saved if o > stop()]
            if left:
                await read_slot(pick(left))
                if nack or first_gap() is not None:
                    return
                if pick(left) in saved:  # no answer: the whole list will show it
                    if not requested:
                        await request_dump()
                    return
        checked = True

    async def ask_for_stop() -> None:
        nonlocal asked, confirmed
        asked = offset = stop()
        rec = await read_slot(offset)
        if rec is not None and rec.is_high_water():
            # A link: one of the two is wrong, and a third answer decides. Without one
            # the slot stays missing.
            found.pop(offset, None)
            for slots in (unproven, saved):
                slots.discard(offset)
            disputed.pop(offset, None)
            rec = await read_slot(offset)
        if rec is not None and not rec.is_high_water():
            confirmed = offset
        if first_gap() is None and not nack:
            await check_saved()

    conn.add_listener(listener)
    try:
        if found:
            await ask_for_missing()
        if first_gap() is not None and not nack:
            logger.debug("ALDB {}: sending bulk dump request (budget={}s)",
                         device.address, budget)
            await request_dump()
        while not complete() and not nack and (now := time.monotonic()) < started + limit:
            if unreachable >= 3 and not found:
                break  # hub gave up 3x, nothing received — device is dead/absent
            if first_gap() is None and stop() not in (asked, confirmed):
                await ask_for_stop()
                continue
            silent_until, until = conn.stream.silent_until, since + patience()
            if silent_until < until:
                if now >= max(silent_until, since) + budget:
                    break  # the hub itself doesn't answer
                woke.clear()  # wake early on any record
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(woke.wait(), timeout=min(
                        max(until - now, silence / 10), started + limit - now))
                continue
            quiet, dumping = True, False
            if complete():
                break
            if not unreachable:  # else the requests don't even get there
                wait *= 2
            if first_gap() is not None and found:
                await ask_for_missing()
                if dumping or first_gap() is None:
                    continue
            if time.monotonic() >= last_new + budget:
                break
            if first_gap() is None:
                asked = None  # records below an unconfirmed stop: ask again
            elif not nack:
                logger.debug("ALDB {}: silent, re-kicking dump ({} records so far)",
                             device.address, len(found))
                await request_dump()
    finally:
        conn.remove_listener(listener)

    if nack:
        code = nack["cmd2"]
        device.last_aldb_nack = code
        logger.warning("ALDB {}: device NAKed the request (cmd2={:#04x}: {})",
                       device.address, code,
                       NACK_REASONS.get(code, "unknown NAK code"))
    elif unreachable and not found:
        device.last_aldb_unreachable = True
        logger.warning("ALDB {}: hub reports device unreachable ({}x 0x5C failure "
                       "reports, no records) — unplugged, failed, or a stale entry",
                       device.address, unreachable)

    sane = complete()
    if sane:
        end = stop()
        found = {o: r for o, r in found.items() if o >= end}
    db = _db_from(found)
    device.db = db
    logger.debug("ALDB {}: read done — {} records, sane={} (offsets {})",
                 device.address, db.get_number_of_records(), sane,
                 [f"{o:#06x}" for o in sorted(found, reverse=True)])
    return db, sane


async def read_device_db(conn: HubConnection, device: Device, timeout: float = 70.0,
                         retries: int = 1) -> DB:
    """Download a remote device's ALDB (patient streaming read).

    Thin wrapper over :func:`read_device_db_streaming`; ``timeout`` is how long to go
    on without a new record. ``retries`` is accepted for backwards compatibility but
    ignored — the streaming reader re-kicks internally on silence rather than
    restarting from scratch and discarding partial progress.
    """
    db, _ = await read_device_db_streaming(conn, device, budget=timeout)
    return db


async def read_one_record(conn: HubConnection, device: Device, offset: int,
                          retries: int = 8, timeout: float = 1.3,
                          confirm: int = 1) -> LinkRecord | None:
    """Read a single ALDB record at ``offset``.

    With ``confirm > 1`` the slot must return identical data that many times
    before it's trusted (a double-check); with ``confirm == 1`` the first good
    reply wins. Returns ``None`` if no acceptable reply arrives within ``retries``."""
    msg = commands.make_aldb_read_record_msg(device.address, offset)

    def match(m: Msg) -> bool:
        parsed = _record_from(m, device)
        return parsed is not None and parsed[0].offset == offset

    seen: list[LinkRecord] = []
    for _ in range(retries):
        reply = await conn.request(msg, match, timeout)
        if reply is not None:
            rec = parse.parse_device_aldb_record(reply)[0]
            seen.append(rec)
            if sum(1 for s in seen if s == rec) >= confirm:
                return rec
    return None


def _db_from(records: dict[int, LinkRecord]) -> DB:
    db = DB()
    for rec in records.values():
        db.add_record(rec)
    return db


async def diagnose(conn: HubConnection, device: Device, timeout: float = 70.0,
                   max_slots: int = 80, on_event=None) -> dict:
    """Deep ALDB read diagnostic: patient bulk stream + slot-by-slot walk.

    Uses the same patient streaming read as the real reader, then walks the chain
    from the top peeking anything the stream still missed, so we can see exactly
    which offsets streamed, which needed a peek, which are MISSING, and whether the
    terminating stop record was reached.

    ``on_event(dict)`` (optional) fires with live progress so the UI can show the
    diagnostic happening instead of a blind spinner: ``{"phase": "stream", count,
    offset, stop}`` per streamed record, then ``{"phase": "walk", offset, source}``
    per slot walked, then ``{"phase": "done"}``.
    """
    def emit(ev: dict) -> None:
        if on_event is not None:
            on_event(ev)

    top = 0x0FFF
    # 1) patient bulk stream — collect every record it streams (re-kicks on silence)
    emit({"phase": "stream", "count": 0, "offset": None, "stop": False})
    bulk_db, _ = await read_device_db_streaming(
        conn, device, budget=timeout,
        on_record=lambda n, off, stop: emit(
            {"phase": "stream", "count": n, "offset": f"{off:#06x}", "stop": stop}))
    bulk: dict[int, LinkRecord] = {r.offset: r for r in bulk_db.get_records_as_array()}
    stop_offset = next((off for off, r in bulk.items() if not r.is_high_water()), None)

    # Device refused (NAK) or never answered (hub 0x5C failure reports):
    # walking/peeking would just collect the same failures — report the cause.
    nack = getattr(device, "last_aldb_nack", None)
    if nack is not None:
        reason = NACK_REASONS.get(nack, "unknown NAK code")
        emit({"phase": "nack", "code": f"{nack:#04x}", "reason": reason})
        emit({"phase": "done"})
        return {
            "device": device.name, "address": str(device.address),
            "bulk_received": len(bulk), "bulk_offsets": [],
            "stop_found_in_bulk": False, "stop_offset": None,
            "peeked": 0, "misses": 0, "complete": False, "rows": [],
            "nack": f"{nack:#04x}", "nack_reason": reason,
        }
    if getattr(device, "last_aldb_unreachable", False):
        reason = ("hub reports device unreachable (no reply after max retries) — "
                  "unplugged, failed, or a stale entry")
        emit({"phase": "unreachable", "reason": reason})
        emit({"phase": "done"})
        return {
            "device": device.name, "address": str(device.address),
            "bulk_received": len(bulk), "bulk_offsets": [],
            "stop_found_in_bulk": False, "stop_offset": None,
            "peeked": 0, "misses": 0, "complete": False, "rows": [],
            "unreachable": True, "unreachable_reason": reason,
        }

    # 2) walk the chain from the top; peek anything the bulk dump missed
    emit({"phase": "walk", "offset": None, "source": "start", "streamed": len(bulk)})
    rows: list[dict] = []
    misses = 0
    peeked = 0
    offset = top
    while offset > 0 and len(rows) < max_slots:
        rec = bulk.get(offset)
        source = "bulk"
        if rec is None:
            rec = await read_one_record(conn, device, offset, retries=2, timeout=2.5)
            if rec is not None:
                source = "peek"
                peeked += 1
        if rec is None:
            misses += 1
            rows.append({"offset": f"{offset:#06x}", "source": "MISS"})
            emit({"phase": "walk", "offset": f"{offset:#06x}", "source": "MISS"})
            if misses >= 5:
                break  # 5 consecutive dead slots — give up
            offset -= 8
            continue
        misses = 0
        rows.append({
            "offset": f"{offset:#06x}", "source": source, "type": rec.type,
            "in_use": rec.is_valid(), "controller": rec.is_controller(),
            "high_water": rec.is_high_water(), "group": rec.group,
            "addr": str(rec.addr), "data": rec.data,
        })
        emit({"phase": "walk", "offset": f"{offset:#06x}", "source": source})
        if not rec.is_high_water():  # reached the stop record
            break
        offset -= 8
    emit({"phase": "done"})

    complete = bool(rows) and rows[-1].get("high_water") is False
    return {
        "device": device.name, "address": str(device.address),
        "bulk_received": len(bulk),
        "bulk_offsets": [f"{o:#06x}" for o in sorted(bulk, reverse=True)],
        "stop_found_in_bulk": stop_offset is not None,
        "stop_offset": f"{stop_offset:#06x}" if stop_offset is not None else None,
        "peeked": peeked, "misses": sum(1 for r in rows if r["source"] == "MISS"),
        "complete": complete, "rows": rows,
    }


async def read_modem_db(conn: HubConnection, modem: Modem, timeout: float = 5.0,
                        retries: int = 3) -> DB:
    """Walk the modem's all-link DB via GetFirst/GetNext.

    A real hub is lossy: a dropped GetNext (or its 0x57 reply) would otherwise
    truncate the whole walk on the first miss — the classic "discovery only found
    one device" symptom. So each step is retried up to ``retries`` times on
    silence before we accept end-of-list. The modem advances its own record
    cursor per processed GetNext, so a retry at worst re-requests / skips a single
    record rather than stopping the walk.
    """
    db = DB()

    def is_record_or_end(m: Msg) -> bool:
        c = m.get_command_number()
        if c == 0x57:
            return True
        if c in (0x69, 0x6A):
            return m.get_byte("ACK/NACK") == 0x15
        return False

    msg = modem.get_first_all_link_record_msg()
    step = "GetFirst"
    while True:
        reply = None
        for attempt in range(1, retries + 1):
            reply = await conn.request(msg, is_record_or_end, timeout)
            if reply is not None:
                break
            logger.debug("modem DB walk: {} silent (try {}/{}), retrying",
                         step, attempt, retries)
        if reply is None:
            logger.warning("modem DB walk: {} gave up after {} silent tries — "
                           "list may be TRUNCATED at {} record(s)",
                           step, retries, db.get_number_of_records())
            break
        if reply.get_command_number() != 0x57:
            logger.debug("modem DB walk: end-of-list (NAK) after {} record(s)",
                         db.get_number_of_records())
            break
        rec = parse.parse_modem_aldb_record(reply)
        db.add_record(rec)
        logger.debug("modem DB walk: +record {} grp={} flags={:02X} data={}",
                     rec.addr, rec.group, rec.type, rec.data)
        msg = modem.get_next_all_link_record_msg()
        step = "GetNext"
    modem.db = db
    n_addr = len({str(r.addr) for r in db.get_active_records_as_array()})
    logger.info("modem DB: {} record(s), {} distinct device address(es)",
                db.get_number_of_records(), n_addr)
    return db


def _modem_signature(db: DB) -> list[tuple]:
    return sorted((r.type, str(r.addr), r.group, tuple(r.data))
                  for r in db.get_records_as_array())


async def read_modem_db_stable(conn: HubConnection, modem: Modem, attempts: int = 4,
                               read=None) -> DB:
    """Read the modem DB until two consecutive walks agree (at most ``attempts``).

    The walk is one GetNext per record, and other traffic on the hub (e.g. the UI's
    status polls) can make a step drop or skip a record, so a single walk can come
    back short or garbled (seen on the real hub 2026-12-14). Write planning and the
    post-write baseline must not trust such a read. Returns the agreed DB, or the
    last one with a warning if no two walks agreed."""
    read = read or read_modem_db
    prev = None
    for i in range(attempts):
        db = await read(conn, modem)
        sig = _modem_signature(db)
        if prev is not None and sig == prev:
            if i > 1:
                logger.info("modem DB: stable after {} walks", i + 1)
            return db
        prev = sig
    logger.warning("modem DB: {} walks never agreed — using the last one", attempts)
    return db


async def apply_device_plan(conn: HubConnection, device: Device,
                            ops: list[LinkRecord], retries: int = 3,
                            timeout: float = 10.0) -> int:
    """Execute a poke write-plan; returns the number of records written."""
    written = 0
    for rec in ops:
        for _ in range(retries):
            ack = await conn.request(device.set_record_msg_for(rec),
                                     _is_ack_of_direct, timeout)
            if ack is not None:
                written += 1
                break
    return written


async def apply_modem_msgs(conn: HubConnection, msgs: list[Msg],
                           retries: int = 3, timeout: float = 5.0) -> int:
    """Execute a list of 0x6f ManageALLLinkRecord messages, waiting for ACK."""
    written = 0
    for msg in msgs:
        for _ in range(retries):
            ack = await conn.request(
                msg, lambda m: m.get_command_number() == 0x6F, timeout)
            if ack is not None and ack.get_byte("ACK/NACK") == 0x06:
                written += 1
                break
    return written
