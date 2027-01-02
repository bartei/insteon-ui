"""Reading the hub's own links by memory address."""

import asyncio
import functools

import pytest

from insteon_ui.config import AppConfig, DeviceConfig, HubConfig
from insteon_ui.devices.modem import Modem
from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.services import aldb_service, worktree
from insteon_ui.services.manager import InsteonManager
from insteon_ui.transport.connection import HubConnection
from insteon_ui.transport.iostream import IOStream
from insteon_ui.transport.simhub import SimulatedHub, _ModemRecord

FIRST, NEXT = "0269", "026a"
END = "026a15"
EMPTY = FIRST + "15"


class ScriptedHub(IOStream):
    """Answers the n-th write with the n-th scripted reply ("" = silence)."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent = []
        self._queue = asyncio.Queue()
        self._open = False

    @property
    def is_open(self):
        return self._open

    async def open(self):
        self._open = True

    async def close(self):
        self._open = False
        self._queue.put_nowait(b"")

    async def read(self):
        return await self._queue.get()

    async def write(self, data):
        self.sent.append(data.hex())
        reply = self.replies.pop(0) if self.replies else ""
        if reply:
            self._queue.put_nowait(bytes.fromhex(reply))


def walked(group, cmd=FIRST):
    """The hub's answer to GetFirst or GetNext."""
    return cmd + "06" + f"0257e2{group:02x}112233000000"


def ask(top):
    return f"0275{top - 7:04x}"


def mem(top, group=0, flags="e2"):
    """The hub's answer to a read of the record at ``top`` (group 0 = the end mark)."""
    body = f"{flags}{group:02x}112233000000" if group else "00" * 8
    return f"{ask(top)}06" + f"0259{top - 7:04x}{body}"


def refuse(top):
    return ask(top) + "15"


async def read(*replies, top=None, modem=None, read_db="read_modem_memory"):
    """One of the reads of aldb_service, with little patience."""
    hub, modem = ScriptedHub(*replies), modem or Modem("m", "11.11.11")
    if top is not None:
        modem.memory_top = top
    conn = HubConnection(hub)
    await conn.start()
    try:
        with pytest.MonkeyPatch.context() as m:
            for name in ("read_modem_memory", "walk_modem_db"):
                m.setattr(aldb_service, name, functools.partial(
                    getattr(aldb_service, name), timeout=0.02, retries=2))
            db = await getattr(aldb_service, read_db)(conn, modem)
    finally:
        await conn.stop()
    groups = None if db is None else [link.group for link in worktree.links_from_db(db)]
    return groups, hub, modem


# --- one read ------------------------------------------------------------

async def test_a_stall_does_not_lose_links(manager, monkeypatch):
    """A retried GetNext moves the hub to its next link, so a walk loses the replies that
    come late and together. A retry by address asks for the same link again."""
    mgr, sim = manager
    sim.modem_records = [_ModemRecord(InsteonAddress("22.33.44"), g, 0xE2, [0, 0, g], True)
                         for g in range(1, 7)]
    request, sent = mgr.conn.request, []
    monkeypatch.setattr(mgr.conn, "request",
                        lambda msg, match, timeout=5.0: request(msg, match, 0.02))

    def on_send(msg):
        sent.append(msg)
        if len(sent) == 3:
            sim.stalled_writes = 1

    mgr.conn.on_send = on_send
    db = await aldb_service.read_modem_db(mgr.conn, mgr.modem)
    assert [r.group for r in db.get_records_as_array()] == [1, 2, 3, 4, 5, 6]


async def test_reads_down_to_the_end_mark_and_skips_deleted_records():
    groups, hub, modem = await read(
        mem(0x1FFF, 9, "62"), mem(0x1FF7, 1), walked(1), mem(0x1FEF, 2), mem(0x1FE7))
    assert groups == [1, 2] and modem.memory_top == 0x1FFF
    assert hub.sent == [ask(0x1FFF), ask(0x1FF7), FIRST, ask(0x1FEF), ask(0x1FE7)]


async def test_a_reply_for_another_address_is_not_taken():
    """A late repeat of the previous record must not fill in for the next one."""
    groups, hub, _ = await read(mem(0x1FFF, 1), mem(0x1FFF, 1), mem(0x1FF7, 2), mem(0x1FEF),
                                top=0x1FFF)
    assert groups == [1, 2]
    assert hub.sent == [ask(0x1FFF), ask(0x1FF7), ask(0x1FF7), ask(0x1FEF)]


async def test_a_link_without_the_used_before_flag_is_still_a_link():
    """It isn't the end mark, and the rest of the app sees it like any other link."""
    groups, _, _ = await read(mem(0x1FFF, 1), mem(0x1FF7, 2, "e0"), mem(0x1FEF, 3, "a0"),
                              mem(0x1FE7), top=0x1FFF)
    assert groups == [1, 2, 3]


async def test_the_last_link_was_deleted():
    groups, _, _ = await read(mem(0x1FFF), top=0x1FFF)
    assert groups == []


async def test_a_known_hub_that_goes_silent_is_not_walked():
    modem = Modem("m", "11.11.11")
    with pytest.raises(aldb_service.ModemReadError, match="after 1 link"):
        await read(mem(0x1FFF, 1), "", "", walked(1), END, top=0x1FFF, modem=modem,
                   read_db="read_modem_db")
    assert modem.memory_top == 0x1FFF


# --- finding the list ----------------------------------------------------

async def test_larger_memory():
    """It also answers at the smaller memory's top, with an empty record."""
    for at_1fff in (["", ""], [mem(0x1FFF)]):
        groups, _, modem = await read(*at_1fff, mem(0x3FFF, 1), walked(1), mem(0x3FF7))
        assert groups == [1] and modem.memory_top == 0x3FFF


async def test_a_lost_first_reply_is_asked_for_again():
    groups, _, modem = await read("", mem(0x1FFF, 1), walked(1), mem(0x1FF7))
    assert groups == [1] and modem.memory_top == 0x1FFF


async def test_all_links_deleted():
    groups, _, modem = await read(mem(0x1FFF, 9, "62"), mem(0x1FF7), EMPTY)
    assert groups == [] and modem.memory_top == 0x1FFF


@pytest.mark.parametrize("replies", [
    [],                                                  # no answer at all
    [refuse(0x1FFF)] * 2,                                # refused once, then no answer
    [mem(0x1FFF, 1), ""],                                # no answer to GetFirst
    [mem(0x1FFF), mem(0x3FFF)],                          # an empty list
    [refuse(0x1FFF)] * 2 + [refuse(0x3FFF)] * 2,         # not supported, or just busy
    [mem(0x1FFF, 1), walked(5)],                         # another link comes first
    [mem(0x1FFF, 1), EMPTY],                             # the hub says it has no links
])
async def test_the_list_is_not_found(replies):
    groups, _, modem = await read(*replies)
    assert groups is None and modem.memory_top is None


@pytest.mark.parametrize("replies", [
    [""] * 4,                                            # it ignores the command
    [refuse(0x1FFF)] * 2 + [refuse(0x3FFF)] * 2,
    [mem(0x1FFF, 1), walked(5)],
])
async def test_only_repeated_misses_turn_reading_by_address_off(replies):
    modem = Modem("m", "11.11.11")
    for expected in (None, None, 0):
        groups, _, _ = await read(*replies, walked(1), END, modem=modem, read_db="read_modem_db")
        assert groups == [1] and modem.memory_top == expected


async def test_a_busy_or_empty_hub_is_asked_by_address_again():
    modem = Modem("m", "11.11.11")
    with pytest.raises(aldb_service.ModemReadError):     # the walk gets no answer either
        await read(modem=modem, read_db="read_modem_db")
    groups, _, _ = await read(mem(0x1FFF), mem(0x3FFF), EMPTY, modem=modem,
                              read_db="read_modem_db")
    assert groups == [] and modem.memory_misses == 0


async def test_one_miss_is_forgotten_after_a_good_read():
    """For example a late reply to an earlier walk."""
    _, _, modem = await read(mem(0x1FFF, 1), walked(5), walked(1), END, read_db="read_modem_db")
    assert modem.memory_misses == 1
    groups, _, _ = await read(mem(0x1FFF, 1), walked(1), mem(0x1FF7), modem=modem)
    assert groups == [1] and modem.memory_misses == 0


async def test_unrelated_memory_is_left_quickly():
    """An empty list at 0x1FFF, and something else at 0x3FFF."""
    for flags, limit in (("ff", 3), ("62", 70)):
        groups, hub, _ = await read(
            mem(0x1FFF), *(mem(top, 1, flags) for top in range(0x3FFF, 0, -8)))
        assert groups is None and len(hub.sent) <= limit


async def test_a_list_without_an_end_mark_is_not_used():
    groups, _, _ = await read(*(mem(top, 1) for top in range(0x1FFF, 0, -8)), top=0x1FFF)
    assert groups is None


async def test_another_hub_can_have_its_list_elsewhere(manager):
    """At the old address a hub with more memory answers with an empty record, which would
    pass for an empty list."""
    mgr, sim = manager
    sim.modem_records = [_ModemRecord(InsteonAddress("22.33.44"), 1, 0xE2, [0, 0, 1], True)]
    assert (await mgr.read_device("modem"))["links"] == 1

    larger = ScriptedHub(*[mem(0x1FFF), mem(0x3FFF, 1), walked(1), mem(0x3FF7, 2), mem(0x3FEF),
                           mem(0x3FFF, 1), mem(0x3FF7, 2), mem(0x3FEF)])
    mgr._stream_factory = lambda: larger
    await mgr.reconnect()
    result = await mgr.read_device("modem")
    assert result["links"] == 2 and mgr.modem.memory_top == 0x3FFF


async def test_the_address_is_forgotten_even_if_another_device_is_called_modem(tmp_path):
    """Then the hub's own entry isn't in the list of devices."""
    sim = SimulatedHub("11.11.11")
    mgr = InsteonManager(AppConfig(
        hub=HubConfig(kind="sim"), modem_address="11.11.11", data_dir=str(tmp_path),
        devices=[DeviceConfig(name="modem", address="22.33.44", model="2477D")]),
        stream_factory=lambda: sim)
    mgr.modem.memory_top = 0x1FFF
    await mgr.connect()
    assert mgr.modem.memory_top is None
    await mgr.disconnect()


# --- with the walk as the fallback ---------------------------------------

async def test_unsupported_modem_is_walked():
    groups, hub, _ = await read(walked(1), END, top=0, read_db="read_modem_db")
    assert groups == [1] and hub.sent == [FIRST, NEXT]


async def test_a_walk_without_an_answer_does_not_return_a_short_list():
    with pytest.raises(aldb_service.ModemReadError, match="after 2 link"):
        await read(walked(1), walked(2, NEXT), top=0, read_db="read_modem_db")


async def test_supported_modem_is_not_walked():
    groups, hub, _ = await read(mem(0x1FFF, 1), mem(0x1FF7), top=0x1FFF,
                                read_db="read_modem_db")
    assert groups == [1] and hub.sent == [ask(0x1FFF), ask(0x1FF7)]


async def test_a_walk_and_a_read_by_address_can_agree():
    """The lowest flag bits can differ between the two."""
    groups, hub, _ = await read(
        "", "", "", "", walked(1), END,                  # no answer by address: walked
        mem(0x1FFF, 1, "ea"), walked(1), mem(0x1FF7),
        read_db="read_modem_db_stable")
    assert groups == [1] and hub.replies == []


async def test_a_garbled_reply_does_not_become_a_device(manager, monkeypatch):
    """Observed live: an extra 02 inside the address of a 02 59 reply. It still parses, as
    a link to a device that doesn't exist, and there is no checksum to tell."""
    mgr, sim = manager
    sim.modem_records = [_ModemRecord(InsteonAddress(a), 1, 0xE2, [0, 0, 1], True)
                         for a in ("22.33.44", "55.66.77")]
    emit, garble = sim._emit, []

    def emit_garbled(msg):
        if garble and msg.data[6:9] == garble[0]:  # the address in a 02 59 reply
            garble.pop()
            msg.data.insert(8, 0x02)
        emit(msg)

    monkeypatch.setattr(sim, "_emit", emit_garbled)

    garble.append(bytes.fromhex("556677"))
    once = await aldb_service.read_modem_db(mgr.conn, mgr.modem)
    assert {str(r.addr) for r in once.get_records_as_array()} == {"22.33.44", "55.66.02"}

    garble.append(bytes.fromhex("556677"))
    assert [d["address"] for d in await mgr.discover()] == ["22.33.44", "55.66.77"]
    assert not garble
