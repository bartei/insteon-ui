"""Reading a device's whole link list: where it ends, lost records and long lists."""

import asyncio
import time

import pytest

from insteon_ui.devices.base import Device
from insteon_ui.devices.linkdb import LinkRecord
from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.services import aldb_service
from insteon_ui.transport.connection import HubConnection
from insteon_ui.transport.simhub import SimDevice, SimulatedHub

KEYPAD, HUB = InsteonAddress("22.33.44"), InsteonAddress("11.11.11")
LINK, END = 0xA2, 0x00


def slot(i):
    return 0xFFF - 8 * i


def rec(i, link_type=LINK, group=1):
    return (slot(i), link_type, group, HUB, [0xFF, 0x1F, 0x01])


def whole_list(n):
    """n records: links, and an end mark in the last slot."""
    return [rec(i) for i in range(n - 1)] + [rec(n - 1, END)]


@pytest.fixture(autouse=True)
async def clock(monkeypatch):
    """Time that jumps ahead whenever everything waits. The tests take no real time, and a
    slow machine doesn't change their timing."""
    now = time.monotonic()
    selector = asyncio.get_running_loop()._selector
    select = selector.select

    def jump(timeout=None):
        nonlocal now
        events = select(0 if timeout else timeout)
        if timeout and not events:
            now += timeout
        return events

    monkeypatch.setattr(time, "monotonic", lambda: now)
    monkeypatch.setattr(selector, "select", jump)


class Hub(SimulatedHub):
    """Counts the requests. ``answers`` holds what single reads of a slot get, one
    after the other, before the simulated device answers; None is no answer. Below the end
    mark it answers with zeros, like a real keypad."""

    def __init__(self, device, single_reads=True, answers=None):
        super().__init__()
        self.add_device(device)
        self.single_reads, self.answers = single_reads, answers or {}
        self.dumps = self.singles = 0
        self.dumped_at = []

    def _device_ext(self, dev, msg, c1):
        if msg.get_byte("userData5") != 1:
            self.dumps += 1
            self.dumped_at.append(time.monotonic())
            return super()._device_ext(dev, msg, c1)
        self.singles += 1
        offset = msg.get_byte("userData3") << 8 | msg.get_byte("userData4")
        planned = self.answers.get(offset)
        if planned:
            if (answer := planned.pop(0)) is not None:
                self._emit_aldb_record(dev, answer)
        elif self.single_reads and offset < min(r[0] for r in dev.records):
            self._emit_aldb_record(dev, (offset, 0, 0, InsteonAddress("00.00.00"), [0, 0, 0]))
        elif self.single_reads:
            super()._device_ext(dev, msg, c1)


async def read(hub, seed=(), budget=0.4, silence=0.05, db=None, keypad=None, **kw):
    """The slots read, as {number: type}, and whether that is the whole list. ``db`` gets
    the records."""
    records = {} if db is None else db
    conn = HubConnection(hub)
    await conn.start()
    try:
        db, complete = await aldb_service.read_device_db_streaming(
            conn, keypad or Device("keypad", KEYPAD), budget=budget, silence=silence,
            seed={r[0]: LinkRecord(r[0], r[3], *r[1:3], r[4]) for r in seed}, **kw)
    finally:
        await conn.stop()
    records.update({(0xFFF - r.offset) // 8: r for r in db.get_records_as_array()})
    return {i: r.type for i, r in records.items()}, complete


def device(records, **kw):
    return SimDevice(KEYPAD, records=records, **kw)


def types(records):
    return {(0xFFF - r[0]) // 8: r[1] for r in records}


# --- where the list ends -------------------------------------------------

@pytest.mark.parametrize("sends_checksum", [True, False])
async def test_a_stray_record_below_the_end_mark_is_left_out(sends_checksum):
    """It kept the device incomplete on every later read."""
    hub = Hub(device([*whole_list(2), rec(14)], sends_checksum=sends_checksum))
    assert await read(hub) == ({0: LINK, 1: END}, True)
    assert hub.dumps == 1 and hub.singles == 1


async def test_a_saved_list_with_a_stray_record_is_repaired_without_a_new_dump():
    hub = Hub(device(whole_list(2)))
    assert await read(hub, seed=[*whole_list(2), rec(14)]) == ({0: LINK, 1: END}, True)
    assert hub.dumps == 0


async def test_links_below_a_wrong_end_mark_are_kept():
    dev = device(whole_list(4))
    dev.dump_order = lambda: [rec(0), rec(1, END), *whole_list(4)[2:]]
    assert await read(Hub(dev)) == (types(whole_list(4)), True)


async def test_a_wrong_end_mark_does_not_end_a_slow_dump():
    """The records below it haven't arrived yet when it does."""
    dev = device(whole_list(6), record_delay=0.02)
    dev.dump_order = lambda: [rec(0), rec(1, END), *whole_list(6)[2:]]
    hub = Hub(dev)
    assert await read(hub) == (types(whole_list(6)), True)
    assert hub.dumps == 1


async def test_one_wrong_answer_does_not_replace_a_right_end_mark():
    hub = Hub(device(whole_list(2)), answers={slot(1): [rec(1)]})
    assert await read(hub) == ({0: LINK, 1: END}, True)
    assert hub.singles == 2


async def test_the_end_mark_is_believed_if_single_records_are_not_answered():
    hub = Hub(device(whole_list(3)), single_reads=False)
    assert await read(hub) == (types(whole_list(3)), True)
    assert hub.dumps == 1 and hub.singles == 3  # one question, with its retries


async def test_nothing_is_left_out_if_an_end_mark_in_doubt_is_not_confirmed():
    records = [rec(0), rec(1, END), rec(2), rec(3, END)]
    got, complete = await read(Hub(device(records), single_reads=False))
    assert got == types(records) and not complete


# --- lost records --------------------------------------------------------

async def test_records_that_every_dump_loses_are_asked_for_alone():
    hub = Hub(device(whole_list(8), lost_in_dump={slot(2), slot(5), slot(7)}))
    assert await read(hub) == (types(whole_list(8)), True)
    assert hub.dumps == 1


async def test_a_nearly_whole_saved_list_is_continued_without_a_dump():
    hub = Hub(device(whole_list(8)))
    assert await read(hub, seed=whole_list(8)[:5]) == (types(whole_list(8)), True)
    assert hub.dumps == 0


async def test_a_list_with_much_missing_is_not_asked_for_record_by_record():
    hub = Hub(device(whole_list(100)))
    assert await read(hub, seed=whole_list(100)[:3]) == (types(whole_list(100)), True)
    assert hub.dumps == 1 and hub.singles <= 21


@pytest.mark.parametrize("sends_checksum", [True, False])
async def test_what_the_device_sends_now_replaces_a_saved_record(sends_checksum):
    """A level was changed, and the list has grown."""
    hub = Hub(device([rec(0), rec(1, group=7), *whole_list(5)[2:]],
                     sends_checksum=sends_checksum))
    assert await read(hub, seed=[rec(0), rec(1), rec(2, END), rec(3)]) == (
        types(whole_list(5)), True)


@pytest.mark.parametrize("saved", [
    [0, 1, 2, 3, 4],     # links only: the slot below them reads as an end mark, too
    [0, 1, 3, 4, 5, 6],  # with a gap that the device still fills
    range(100),
    [0, 1],              # the new list is longer
])
@pytest.mark.parametrize("single_reads, sends_checksum", [
    (True, True), (False, True), (True, False)])
async def test_old_links_are_not_kept_in_a_new_list(saved, single_reads, sends_checksum):
    """The device was reset and linked again after its list was saved incomplete. It sends
    zeros for the slots below its end mark, and they look like an end mark."""
    now = [rec(0, group=5), rec(1, group=6), rec(2, group=7), rec(3, END)]
    hub = Hub(device(now, sends_checksum=sends_checksum), single_reads=single_reads)
    db = {}
    assert await read(hub, seed=[rec(i) for i in saved], db=db) == (types(now), True)
    assert [db[i].group for i in range(3)] == [5, 6, 7]


@pytest.mark.parametrize("sends_checksum", [True, False])
async def test_a_changed_hop_count_is_not_another_link(sends_checksum):
    """A device changes bits 3 and 4 of a controller record by itself. The other saved links
    are not in doubt then, and what the device sent is kept."""
    now = [rec(0, 0xEA), *whole_list(50)[1:39], rec(39, 0xF2), *whole_list(50)[40:]]
    hub = Hub(device(now, sends_checksum=sends_checksum))
    saved = [rec(0, 0xE2), *whole_list(50)[1:39], rec(39, 0xFA)]
    assert await read(hub, seed=saved) == (types(now), True)
    # the 10 missing, the end mark once more, the first and the last saved link
    assert hub.dumps == 0 and hub.singles == 13


async def test_a_link_with_another_role_is_a_wrong_one():
    """The first one was a controller, and the second is out of date too."""
    hub, db = Hub(device(whole_list(5))), {}
    saved = [rec(0, 0xE2), rec(1, group=7), rec(2)]
    assert await read(hub, seed=saved, db=db) == (types(whole_list(5)), True)
    assert db[1].group == 1


async def test_a_saved_end_mark_does_not_end_a_list_that_is_still_running():
    """The list has grown, and the device answers no single reads. Its list fills the gap at
    the top first; the link that replaced the end mark comes later."""
    hub = Hub(device(whole_list(40), record_delay=1 / 3), single_reads=False)
    saved = [*whole_list(40)[1:22], rec(22, END)]
    assert await read(hub, seed=saved, silence=3.5, budget=70.0) == (types(whole_list(40)), True)


async def test_old_links_that_are_still_in_the_memory_are_not_kept():
    """Below its new end mark the device still has the links from before."""
    now = [rec(0, group=5), rec(1, END), rec(2), rec(3)]
    hub = Hub(device(now))
    assert await read(hub, seed=[rec(i) for i in range(4)]) == (types(now[:2]), True)


async def test_the_last_saved_link_is_checked_with_the_list_if_it_does_not_answer():
    now = [rec(0), rec(1, END)]
    hub = Hub(device(now), answers={slot(2): [None] * 3})
    assert await read(hub, seed=[rec(i) for i in range(3)]) == (types(now), True)
    assert hub.dumps == 1


@pytest.mark.parametrize("missing", [{slot(1)}, {slot(1), slot(2)}])
async def test_a_saved_end_mark_does_not_count_if_the_device_does_not_send_it(missing):
    """The list has grown. The device doesn't answer for the old end mark's slot alone. If its
    list doesn't show it either, that is no proof that the list ends there."""
    dev = device(whole_list(6))
    hub = Hub(dev, answers={o: [None] * 100 for o in missing})
    saved = [rec(0), rec(1, END)]
    assert await read(hub, seed=saved) == (types(whole_list(6)), True)

    dev.dump_order = lambda: [rec(0)]
    got, complete = await read(hub, seed=saved)
    assert got == types(saved) and not complete


@pytest.mark.parametrize("changed", [0, 2])  # the first and the last saved link
@pytest.mark.parametrize("single_reads", [True, False])
async def test_a_saved_link_that_nothing_confirms_does_not_count(changed, single_reads):
    """The device doesn't answer for that slot alone, and its list loses it. The last saved
    link isn't the last one for the next read, which must not take it for checked."""
    now = [rec(i, group=7) if i == changed else r for i, r in enumerate(whole_list(5))]
    dev, saved, db = device(now, lost_in_dump={slot(changed)}), [rec(0), rec(1), rec(2)], {}
    hub = Hub(dev, single_reads=single_reads, answers={slot(changed): [None] * 100})
    _, complete = await read(hub, seed=saved, db=db)
    assert not complete

    saved = [(r.offset, r.type, r.group, r.addr, r.data) for r in db.values()]
    assert await read(Hub(dev), seed=saved, db=db) == (types(now), True)
    assert db[changed].group == 7


async def test_a_lost_reply_does_not_leave_a_saved_list_incomplete():
    """The list shows the end mark and the links that didn't answer alone."""
    hub = Hub(device(whole_list(65), record_delay=0.35), single_reads=False)
    assert await read(hub, seed=whole_list(65), silence=3.5, budget=70.0) == (
        types(whole_list(65)), True)
    assert hub.dumps == 1


async def test_a_garbled_record_does_not_replace_a_saved_link():
    """The first reply lost a byte, so it reads as an end mark, and ends in 0: until the
    device has sent a checksum, that could mean it sends none. Then nothing more comes. It
    could also be right, and the other saved links wrong, so none of them is kept."""
    dev = device([rec(0), rec(1, END)], sends_checksum=False)
    dumps = iter([[rec(1, END)]])
    dev.dump_order = lambda: next(dumps, [])
    got = await read(Hub(dev, single_reads=False), seed=[rec(0), rec(1), rec(2)])
    assert got == ({}, False)


async def test_a_hop_count_that_changes_again_is_the_same_record():
    """Without a checksum, the device has to send a changed link twice."""
    dev = device([rec(0, 0xE2, group=7), rec(1, END)], sends_checksum=False)
    dumps = iter([[rec(0, 0xEA, group=7)], [rec(0, 0xE2, group=7), rec(1, END)]])
    dev.dump_order = lambda: next(dumps, [])
    got = await read(Hub(dev, single_reads=False), seed=[rec(0, 0xE2)], budget=2)
    assert got == ({0: 0xE2, 1: END}, True)


async def test_a_doubtful_record_below_the_end_mark_does_not_matter():
    now = [*whole_list(3), rec(4, group=7)]
    hub = Hub(device(now, sends_checksum=False), single_reads=False)
    assert await read(hub, seed=[*whole_list(3), rec(4)]) == (types(whole_list(3)), True)


@pytest.mark.parametrize("sends_checksum", [True, False])
async def test_a_read_that_breaks_off_leaves_no_links_in_doubt(sends_checksum):
    """The first saved link was wrong, so the one in slot 5 can be, too, but the device didn't
    send it. The next read would only check the first and the last one."""
    now = [rec(0, group=5), *whole_list(13)[1:5], rec(5, group=6), *whole_list(13)[6:]]
    dev, db = device(now, lost_in_dump={slot(5)}, sends_checksum=sends_checksum), {}
    got, complete = await read(Hub(dev, single_reads=False), seed=whole_list(13)[:10], db=db)
    assert 5 not in got and not complete

    saved = [(r.offset, r.type, r.group, r.addr, r.data) for r in db.values()]
    assert await read(Hub(dev), seed=saved, db=db) == (types(now), True)
    assert db[0].group == 5 and db[5].group == 6


async def test_one_doubtful_record_is_enough_to_forget_the_saved_links():
    """Without a checksum it can be garbled, but then the next read just takes longer."""
    now = [rec(0, group=5), *whole_list(13)[1:5], rec(5, group=6), *whole_list(13)[6:]]
    dev, db = device(now, sends_checksum=False), {}
    dumps = iter([now[:1]])
    dev.dump_order = lambda: next(dumps, [])
    assert await read(Hub(dev, single_reads=False), seed=whole_list(13)[:10], db=db) == (
        {}, False)


# --- slow and silent devices ---------------------------------------------

async def test_a_read_goes_on_while_new_records_arrive():
    hub = Hub(device(whole_list(30), record_delay=0.02))  # 0.6 s
    assert await read(hub, budget=0.2, silence=0.1) == (types(whole_list(30)), True)
    assert hub.dumps == 1


async def test_a_dump_of_known_records_is_not_cut_short():
    """The first dump loses a record near its end. The second one needs longer than the
    budget to get there, and sends only known records until then."""
    dev = device(whole_list(30), record_delay=0.02)
    dumps = iter([[r for r in whole_list(30) if r[0] != slot(25)]])
    dev.dump_order = lambda: next(dumps, whole_list(30))
    hub = Hub(dev, single_reads=False)
    assert await read(hub, budget=0.4) == (types(whole_list(30)), True)
    assert hub.dumps == 2


async def test_a_read_stops_at_the_limit():
    hub = Hub(device(whole_list(100), record_delay=0.02))
    got, complete = await read(hub, budget=0.2, silence=0.1, limit=0.3)
    assert 5 < len(got) < 25 and not complete


async def test_a_silent_device_is_asked_less_and_less_often():
    """After many requests for its list, a real keypad only sent bare ACKs."""
    dev = device(whole_list(2))
    dev.dump_order = lambda: []
    hub = Hub(dev)
    assert await read(hub, budget=0.6, silence=0.02) == ({}, False)
    assert 3 <= hub.dumps <= 6  # every 0.02 s would be 30


# --- pauses in a running list --------------------------------------------
# A keypad with 283 links, three records a second, on a 2245 whose polls time out every 10
# to 60 s. The last link and the end mark are missing.

KEYPAD_LIST = whole_list(284)
REAL = {"silence": 3.5, "budget": 70.0}


class PausingHub(Hub):
    """Its list pauses after ``pause_after`` records. The first ``losses`` lists lose the
    last two slots. A single read of those is never answered."""

    def __init__(self, pause_after, pause, losses=1, hanging_poll=False):
        super().__init__(device(KEYPAD_LIST, record_delay=1 / 3), single_reads=False)
        self.pause_after, self.pause, self.losses = pause_after, pause, losses
        self.hanging_poll = hanging_poll
        self.hangs_since = None

    @property
    def silent_until(self):
        return self.hangs_since or time.monotonic()

    async def _dump_slowly(self, dev, recs):
        if self.dumps <= self.losses:
            return await super()._dump_slowly(dev, recs[:-2])
        await super()._dump_slowly(dev, recs[:self.pause_after])
        if self.hanging_poll:
            self.hangs_since = time.monotonic()
        await asyncio.sleep(self.pause)
        self.hangs_since = None
        await super()._dump_slowly(dev, recs[self.pause_after:])


@pytest.mark.parametrize("pause_after, pause, hanging_poll", [
    (178, 6.5, False),  # at 0A77, when there was no new record for longer than the budget
    (178, 20, True),    # however long a poll hangs, it isn't silence
    (0, 9, False),      # the list takes long to start
    (178, 17, False),   # taken for dead, but it goes on while single records are asked for
])
async def test_a_running_list_is_not_ended_or_requested_again(pause_after, pause, hanging_poll):
    hub = PausingHub(pause_after, pause, hanging_poll=hanging_poll)
    assert await read(hub, **REAL) == (types(KEYPAD_LIST), True)
    assert hub.dumps == 2


async def test_requests_for_the_list_are_far_apart():
    hub = PausingHub(0, 1000, losses=0)
    got, complete = await read(hub, seed=KEYPAD_LIST[:-2], **REAL)
    assert not complete and len(got) == 282
    assert 2 <= hub.dumps <= 4
    gaps = [b - a for a, b in zip(hub.dumped_at, hub.dumped_at[1:], strict=False)]
    assert min(gaps) >= 14


async def test_a_hub_that_stops_answering_ends_the_read():
    hub = PausingHub(10, 1000, losses=0, hanging_poll=True)
    start = time.monotonic()
    got, complete = await read(hub, **REAL)
    assert len(got) == 10 and not complete
    assert time.monotonic() - start < 80  # not the limit of 600


async def test_single_records_are_asked_for_once_more_before_giving_up():
    """The second list takes longer than the budget and loses the same record again. While
    it was running, the device didn't answer a single read; now it does."""
    dev = device(KEYPAD_LIST, record_delay=1 / 3, lost_in_dump={slot(282)})
    hub = Hub(dev, answers={slot(282): [None] * 3})
    assert await read(hub, **REAL) == (types(KEYPAD_LIST), True)


# --- continuing a long list ----------------------------------------------
# As it went on a real keypad: 224 of its 284 slots were saved. It answers a single read in
# half a second, and its list breaks off before it gets to the missing records.

SAVED = [KEYPAD_LIST[i] for i in (*range(214), *range(249, 258), 281)]


class BreakingHub(Hub):
    """Its first ``breaks`` lists lose slots 43 to 64 and end at 210. For 10 s after that
    the hub is busy with another program, and single reads get no answer."""

    def __init__(self, breaks=1, records=KEYPAD_LIST, answers_after=0.5, **kw):
        super().__init__(device(records, record_delay=0.35), **kw)
        self.breaks, self.busy_until, self.answers_after = breaks, 0, answers_after

    def _emit_aldb_record(self, dev, record):
        if asyncio.current_task() is self._dumps.get(str(dev.address)):
            return super()._emit_aldb_record(dev, record)
        if time.monotonic() >= self.busy_until:  # a single read
            asyncio.get_running_loop().call_later(
                self.answers_after, super()._emit_aldb_record, dev, record)

    async def _dump_slowly(self, dev, recs):
        if self.dumps > self.breaks:
            return await super()._dump_slowly(dev, recs)
        self.busy_until = float("inf")
        await super()._dump_slowly(dev, recs[:43] + recs[65:211])
        self.busy_until = time.monotonic() + 18 + 10  # a pause, then the requests


async def test_single_reads_go_on_as_long_as_they_are_answered():
    hub = BreakingHub()
    start = time.monotonic()
    assert await read(hub, seed=SAVED, **REAL) == (types(KEYPAD_LIST), True)
    assert hub.dumps == 0
    assert time.monotonic() - start < 40


async def test_the_list_is_requested_if_single_reads_are_slow():
    """The first saved link is wrong, so all 452 have to be asked for again. At almost 2 s
    each that would take longer than the limit; the list takes 3 minutes."""
    records = whole_list(512)
    hub = BreakingHub(breaks=0, records=records, answers_after=1.95)
    start = time.monotonic()
    assert await read(hub, seed=[rec(0, group=7), *records[1:452]], **REAL) == (
        types(records), True)
    assert hub.dumps == 1
    assert time.monotonic() - start < 400


@pytest.mark.parametrize("wrong", [[], [23]])  # after a wrong one, no saved link counts
async def test_a_list_of_known_records_does_not_use_up_the_time(wrong):
    """One single read gets no answer, so the list is requested. It takes longer than the
    budget to repeat what is known, and then breaks off."""
    hub = BreakingHub(answers={slot(234): [None] * 3})
    saved = [rec(i, group=7) if i in wrong else r for i, r in enumerate(SAVED)]
    db = {}
    assert await read(hub, seed=saved, db=db, **REAL) == (types(KEYPAD_LIST), True)
    assert db[23].group == 1


async def test_a_list_can_be_read_from_scratch_by_single_reads():
    """A saved link was wrong, and the list ends after 10. The others are asked for one by one,
    which takes longer than the budget. Before and after that, some requests get no answer."""
    dev = device(KEYPAD_LIST, record_delay=0.35)
    dev.dump_order = lambda: KEYPAD_LIST[:10]
    hub = BreakingHub(breaks=0, answers={slot(214): [None] * 6})
    hub.devices[str(KEYPAD)] = dev
    saved = [rec(0, group=7), *KEYPAD_LIST[1:214]]
    assert await read(hub, seed=saved, **REAL) == (types(KEYPAD_LIST), True)


async def test_a_device_that_only_repeats_what_is_known_ends_the_read():
    dev = device(KEYPAD_LIST, record_delay=0.35)
    dev.dump_order = lambda: KEYPAD_LIST[:211]
    hub = Hub(dev, single_reads=False)
    start = time.monotonic()
    got, complete = await read(hub, seed=SAVED, **REAL)
    assert len(got) == 224 and not complete
    assert time.monotonic() - start < 450  # not the limit of 600


async def test_a_silent_device_ends_the_read_of_a_saved_list():
    hub = Hub(device([rec(0)]), single_reads=False)
    hub.devices[str(KEYPAD)].dump_order = lambda: []
    start = time.monotonic()
    got, complete = await read(hub, seed=SAVED, **REAL)
    assert len(got) == 224 and not complete
    assert time.monotonic() - start < 120


@pytest.mark.parametrize("saved", [whole_list(3), whole_list(3)[:2]])
async def test_a_silent_device_is_unreachable_and_keeps_its_saved_list(saved):
    dev, keypad = device(whole_list(3)), Device("keypad", KEYPAD)
    dev.dump_order = lambda: []
    got = await read(Hub(dev, single_reads=False), seed=saved, keypad=keypad)
    assert got == (types(saved), False) and keypad.last_aldb_unreachable

    got = await read(Hub(device(whole_list(3))), seed=saved, keypad=keypad)
    assert got == (types(whole_list(3)), True) and not keypad.last_aldb_unreachable
