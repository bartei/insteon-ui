"""Async ALDB download + write execution over a hub connection.

This is the IO half of the ALDB story: the pure planners in
``insteon_ui.devices.links`` decide WHAT to write; here we download the current
DB and execute the write-plan (poke for remote devices, 0x6f for the modem) with
ACK waiting and retries.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from loguru import logger

from ..devices import commands, parse
from ..devices.base import Device
from ..devices.linkdb import DB, LinkRecord
from ..devices.modem import Modem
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

#: Where the first link record can be, depending on the modem's memory size.
MODEM_DB_TOPS = (0x1FFF, 0x3FFF)
#: Reads that must fail before a modem counts as one that can't be read by address.
MODEM_MEMORY_MISSES = 3
#: Deleted records to skip in search of the first link before giving up.
MODEM_DB_MAX_DELETED = 64


class ModemReadError(RuntimeError):
    """The modem's link DB could not be read reliably."""


def _is_ack_of_direct(m: Msg) -> bool:
    # 0x50 only: the hub's 0x5C failure report mimics ACK flags but means
    # the device did NOT answer.
    return m.get_command_number() == 0x50 and m.is_ack_of_direct()


async def read_device_db_streaming(
    conn: HubConnection, device: Device, *, budget: float = 70.0,
    silence: float = 3.5, seed: dict[int, LinkRecord] | None = None,
    on_record: RecordCB | None = None,
) -> tuple[DB, bool]:
    """Patiently stream a device's ALDB via the bulk ``0x2f`` dump.

    Real devices — especially large 6-button keypads — stream ALDB records
    SLOWLY (~1/sec) with 2-3x retransmits, and a full dump of a 65-record keypad
    takes ~50s (measured against real hardware, see docs/aldb_read_design.md).
    They also sometimes drop the initial dump request entirely. So instead of a
    short fixed timeout we:

    * accumulate records by offset (deduping the retransmits) into ``found``,
      seeded with any records a prior read already got;
    * **re-kick** the dump whenever the device goes quiet for ``silence`` seconds
      (a dropped request otherwise yields zero records for the whole budget);
    * stop the instant the terminating **stop record** (high-water bit clear)
      arrives — so small devices finish in ~1s and the simulated hub, which dumps
      everything at once, completes immediately.

    Returns ``(db, complete)`` where ``complete`` means the accumulated records form
    a **gap-free chain from the top (0x0FFF) down to a real stop record** — i.e.
    ``DB.is_sane()``. We deliberately do NOT trust a lone "stop bit": over-the-air
    corruption can splice a garbage frame that parses as a stop at a bogus offset
    (observed: a false stop at 0x010e). We defend against that two ways — dropping
    frames whose offset isn't 8-aligned (real ALDB offsets always end in 7 or F),
    and requiring the whole chain to be sane before declaring completion.
    """
    found: dict[int, LinkRecord] = dict(seed or {})
    woke = asyncio.Event()
    nack: dict[str, int] = {}
    unreachable = 0  # hub 0x5C failure reports for our 0x2F request
    device.last_aldb_nack = None  # set below if the device refuses the request
    device.last_aldb_unreachable = False

    def complete() -> bool:
        return _db_from(found).is_sane()

    def listener(m: Msg) -> None:
        nonlocal unreachable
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
        if m.get_command_number() != 0x51:
            return
        try:
            rec, is_last = parse.parse_device_aldb_record(m)
        except Exception as e:
            logger.debug("ALDB {}: unparseable 0x51 frame dropped: {}", device.address, e)
            return
        # real ALDB records sit at 8-aligned offsets (…7/…F) within [0, 0x0FFF];
        # anything else is a corrupted/spliced frame — drop it.
        if not (0 <= rec.offset <= 0x0FFF and rec.offset & 0x07 == 0x07):
            logger.debug("ALDB {}: dropped misaligned/out-of-range offset {:#06x}",
                         device.address, rec.offset)
            return
        if rec.offset not in found:
            found[rec.offset] = rec
            logger.debug("ALDB {}: +record {:#06x} type={:02X} grp={} {} data={} "
                         "{} ({} total)", device.address, rec.offset, rec.type,
                         rec.group, rec.addr, rec.data,
                         "STOP" if is_last else "cont", len(found))
            if on_record is not None:
                on_record(len(found), rec.offset, is_last)
            woke.set()
        else:
            logger.debug("ALDB {}: dup {:#06x} (retransmit)", device.address, rec.offset)

    conn.add_listener(listener)
    try:
        deadline = time.monotonic() + budget
        if not complete():
            logger.debug("ALDB {}: sending bulk dump request (budget={}s)",
                         device.address, budget)
            await conn.send(device.aldb_query_msg())
            while not complete() and not nack and time.monotonic() < deadline:
                if unreachable >= 3 and not found:
                    break  # hub gave up 3x, nothing received — device is dead/absent
                woke.clear()
                try:
                    # wake early on any new record; time out -> device went silent
                    await asyncio.wait_for(woke.wait(), timeout=silence)
                except TimeoutError:
                    if not complete():
                        logger.debug("ALDB {}: silent {}s, re-kicking dump "
                                     "({} records so far)", device.address, silence,
                                     len(found))
                        await conn.send(device.aldb_query_msg())  # re-kick dropped dump
    finally:
        conn.remove_listener(listener)

    if nack:
        code = nack["cmd2"]
        device.last_aldb_nack = code
        logger.warning("ALDB {}: device NAKed the request (cmd2={:#04x}: {})",
                       device.address, code,
                       NACK_REASONS.get(code, "unknown NAK code"))
    elif unreachable >= 3 and not found:
        device.last_aldb_unreachable = True
        logger.warning("ALDB {}: hub reports device unreachable ({}x 0x5C failure "
                       "reports, no records) — unplugged, failed, or a stale entry",
                       device.address, unreachable)

    db = _db_from(found)
    device.db = db
    sane = db.is_sane()
    logger.debug("ALDB {}: read done — {} records, sane={} (offsets {})",
                 device.address, db.get_number_of_records(), sane,
                 [f"{o:#06x}" for o in sorted(found, reverse=True)])
    return db, sane


async def read_device_db(conn: HubConnection, device: Device, timeout: float = 70.0,
                         retries: int = 1) -> DB:
    """Download a remote device's ALDB (patient streaming read).

    Thin wrapper over :func:`read_device_db_streaming`; ``timeout`` is the overall
    budget. ``retries`` is accepted for backwards compatibility but ignored — the
    streaming reader re-kicks internally on silence rather than restarting from
    scratch and discarding partial progress.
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
        if m.get_command_number() != 0x51:
            return False
        try:
            return parse.parse_device_aldb_record(m)[0].offset == offset
        except Exception:
            return False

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


async def read_modem_db(conn: HubConnection, modem: Modem) -> DB:
    """Read the modem's link DB once: by memory address, or by walking it if the modem
    can't do that. Use :func:`read_modem_db_stable` for a result to rely on.

    By address, every reply names the record it answers, so a late, lost or repeated
    reply can't skip a record or count it twice, as it can in a GetFirst/GetNext walk.
    """
    if modem.memory_top != 0:
        db = await read_modem_memory(conn, modem)
        if db is not None:
            return db
    return await walk_modem_db(conn, modem)


async def read_modem_memory(conn: HubConnection, modem: Modem, timeout: float = 2.0,
                            retries: int = 4) -> DB | None:
    """Read the link DB from the modem's memory, from the top down to the end mark.

    The first time, the first link found must be the one that GetFirst returns, which
    proves that this is where the DB is. ``modem.memory_top`` then remembers it.

    Returns None if the DB wasn't found: the caller then walks it. Raises
    :class:`ModemReadError` if a modem that does answer stops answering."""
    top, first = modem.memory_top, None
    if top is None:
        top, first = await _find_modem_db(conn, modem, timeout)
        if first is None:
            return None
    db = DB()
    for addr in range(top, 0, -8):
        rec, first = first, None
        for _ in range(retries):
            if rec is not None:
                break
            rec = await _read_modem_record(conn, modem, addr, timeout)
        if rec is None:
            raise ModemReadError(f"the hub stopped answering after "
                                 f"{db.get_number_of_records()} link(s); try again")
        is_end = _is_end_mark(rec)
        if modem.memory_top is None and (is_end or rec.is_valid()):
            starts_here = await _is_first_record(conn, modem, None if is_end else rec, timeout)
            if starts_here is None:
                return None  # no answer: ask again next time
            if not starts_here:
                break
            modem.memory_top, modem.memory_misses = top, 0
        if is_end:
            logger.info("modem DB: {} record(s) read by address", db.get_number_of_records())
            return db
        if rec.is_valid():  # else a deleted record, which GetNext skips too
            # The lowest flag bits can differ from what GetNext reports, so only keep the
            # role. A link in use without the used-before flag would be ignored later on.
            rec.type = 0xE2 if rec.is_controller() else 0xA2
            db.add_record(rec)
        elif modem.memory_top is None and top - addr >= 8 * MODEM_DB_MAX_DELETED:
            break
    logger.info("modem DB: not found at {:#06x}, walking it instead", top)
    _count_memory_miss(modem)
    return None


def _is_end_mark(rec: LinkRecord) -> bool:
    """Neither in use nor used before."""
    return not rec.type & 0x82


def _count_memory_miss(modem: Modem) -> None:
    """Stop trying to read by address after several misses. One can be a coincidence: a
    late reply to an earlier request, or a refusal because the modem is busy."""
    modem.memory_misses += 1
    if modem.memory_misses >= MODEM_MEMORY_MISSES:
        modem.memory_top = 0


async def _find_modem_db(conn: HubConnection, modem: Modem,
                         timeout: float) -> tuple[int, LinkRecord | None]:
    """The address of the first link record, and that record (None if not found)."""
    refused: set[int] = set()

    def listener(m: Msg) -> None:
        if m.get_command_number() == 0x75 and m.get_byte("ACK/NACK") == 0x15:
            refused.add(m.get_byte("memHigh"))

    conn.add_listener(listener)
    try:
        for top in MODEM_DB_TOPS:
            rec = (await _read_modem_record(conn, modem, top, timeout)
                   or await _read_modem_record(conn, modem, top, timeout))
            # A bigger memory should answer at the smaller one's top too, with an empty record.
            if rec is not None and not _is_end_mark(rec):
                return top, rec
    finally:
        conn.remove_listener(listener)
    if len(refused) == len(MODEM_DB_TOPS):
        _count_memory_miss(modem)
    logger.info("modem DB: not found in memory, walking it instead")
    return 0, None  # an empty DB, no answer (a busy hub?) or a refusal


async def _read_modem_record(conn: HubConnection, modem: Modem, top: int,
                             timeout: float) -> LinkRecord | None:
    msg = modem.read_memory_msg(top)
    where = (msg.get_byte("memHigh"), msg.get_byte("memLow"))
    reply = await conn.request(
        msg, lambda m: (m.get_command_number() == 0x59
                        and (m.get_byte("memHigh"), m.get_byte("memLow")) == where), timeout)
    return parse.parse_modem_aldb_record(reply) if reply is not None else None


async def _is_first_record(conn: HubConnection, modem: Modem, head: LinkRecord | None,
                           timeout: float) -> bool | None:
    """Whether GetFirst returns ``head`` too (None = no answer)."""
    reply = await conn.request(
        modem.get_first_all_link_record_msg(),
        lambda m: (m.get_command_number() == 0x57
                   or m.get_command_number() == 0x69 and m.get_byte("ACK/NACK") == 0x15),
        timeout)
    if reply is None:
        return None
    if reply.get_command_number() == 0x69:
        return head is None  # it has no links
    want = parse.parse_modem_aldb_record(reply)
    return head is not None and (
        (head.addr, head.group, head.is_controller(), head.data)
        == (want.addr, want.group, want.is_controller(), want.data))


async def walk_modem_db(conn: HubConnection, modem: Modem, timeout: float = 5.0,
                        retries: int = 3) -> DB:
    """Walk the modem's all-link DB via GetFirst/GetNext.

    A real hub is lossy: a dropped GetNext (or its 0x57 reply) would otherwise
    truncate the whole walk on the first miss — the classic "discovery only found
    one device" symptom. So each step is retried up to ``retries`` times on
    silence, and then the walk fails with :class:`ModemReadError`: the list so far
    could be short. The modem advances its own record cursor per processed GetNext,
    so a retry can skip a record (see :func:`read_modem_db_stable`).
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
            raise ModemReadError(f"the hub stopped answering after "
                                 f"{db.get_number_of_records()} link(s); try again")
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
    n_addr = len({str(r.addr) for r in db.get_active_records_as_array()})
    logger.info("modem DB: {} record(s), {} distinct device address(es)",
                db.get_number_of_records(), n_addr)
    return db


def _modem_signature(db: DB) -> list[tuple]:
    # Without the lowest flag bits: a walk reports them, a read by address doesn't.
    return sorted((r.type & 0xC2, str(r.addr), r.group, tuple(r.data))
                  for r in db.get_records_as_array())


async def read_modem_db_stable(conn: HubConnection, modem: Modem, attempts: int = 4,
                               read=None) -> DB:
    """Read the modem DB until two consecutive reads agree (at most ``attempts``).

    A single read can be wrong. In a walk, other traffic on the hub (e.g. the UI's status
    polls) can make a step drop or skip a record (seen on the real hub 2026-12-14). By
    address, a garbled reply can pass for a record, as it has no checksum (also seen on a
    real hub). Nothing should be shown, saved or planned from such a read, so
    :class:`ModemReadError` is raised if no two reads agreed."""
    read = read or read_modem_db
    prev = None
    for i in range(attempts):
        db = await read(conn, modem)
        sig = _modem_signature(db)
        if prev is not None and sig == prev:
            if i > 1:
                logger.info("modem DB: stable after {} reads", i + 1)
            modem.db = db
            return db
        prev = sig
    raise ModemReadError(
        f"the hub's link database read differently {attempts} times in a row; try again")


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
