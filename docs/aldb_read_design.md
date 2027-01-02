# ALDB streaming read — design (see aldb_read_todo.md for progress)

## Goal
Make ALDB reads of real devices actually **complete**, especially large/slow ones
(6-button keypads). Today reads come back "incomplete" for the Hall Keypad and
similar; the diagnostic showed `bulk_received: 0`. This redesign fixes that and
retires the compensating complexity added while mis-diagnosing the cause.

## What we learned (measured against the real hub, device 33.D8.A7)
Direct probes (scratchpad `probe1..5.py`) polling the 2014 hub buffer at 50-75ms
and logging **raw bytes + parsed 0x51 records** established the ground truth:

1. **The device is NOT lossy — it is SLOW.** A patient accumulating read got the
   **entire ALDB: 65 records** (`0x0FFF` … `0x0DFF`), a **real stop record** at
   `0x0DFF` (high-water bit clear), and **zero internal gaps**. It took **~50s**.
2. **Cadence:** ~1.0-1.3 records/sec, each record **retransmitted 2-3×** (visible as
   the same offset arriving with hop-count bytes `0x11`/`0x12`/`0x17`). The bulk
   `0x2f` dump is the efficient path — many records per single request.
3. **The device sometimes drops the initial dump request** (powerline). probe5's
   first kick produced nothing for 3.5s; a **re-kick** started the stream. probe2
   got 0 records twice in a row from a single un-re-kicked query.
4. **The hub buffer / poll rate was NOT the bottleneck** once clear-on-write was
   removed (see below). At 50-75ms polling every streamed record landed cleanly.

### Root causes of "incomplete"
- **Timeout way too short.** `read_device_db` used 6-8s against a device that needs
  ~50s. Every read hung up ~40s early. This alone explains the failures.
- **No accumulation.** `read_device_db` rebuilds a fresh `DB()` each retry and keeps
  only the last attempt, discarding a partial 19-record read on the next try.
- **No re-kick.** A dropped initial request → 0 records for the whole timeout.
- (Already fixed this session) **clear-on-write.** `write()` POSTed `/1?XB=M=1` on
  every send, clobbering mid-stream bytes. Now we clear once at `open()` only, like
  pyinsteon. This removed the last real data-loss source; slow-streaming was what
  remained.

## Approach
Replace the short-timeout / fresh-DB / no-re-kick reader with a single **patient
streaming reader** that accumulates by offset and stops as soon as the work is done.

### `aldb_service.read_device_db_streaming(conn, device, *, budget, silence, seed, on_record)`
- Register a listener that parses every `0x51`, dedups by offset into `found`, and
  timestamps the last NEW offset.
- Kick the bulk `0x2f` dump. Loop until **stop record seen** (a record with the
  high-water bit clear) or **budget** exhausted. If no new record for `silence`
  seconds, **re-kick** the dump.
- Early-exit the instant the stop record arrives → small devices finish in ~1s
  (the sim dumps everything at once, so tests stay fast).
- `on_record(count, offset, is_stop)` fires on each NEW offset → per-record progress.
- `seed` lets a re-read start from records already known (cheap convergence, and
  lets a genuinely lossy device still benefit from union-across-reads).
- Completion flag = **stop record was seen** (authoritative), not `chain_ok` alone
  (a gap-free prefix without a stop can still be truncated).

### Budgets
- Default `budget` scaled from the device's known/expected size when we have it,
  else a generous fixed cap (~70s). `silence=3.5s` (probe-measured worst inter-record
  gap ~2.1s; 3.5s avoids false re-kicks while catching true drops).

### Per-device expected record count (progress + completeness)
- After a complete read (stop seen), persist `expected_records` per device in the
  worktree/config. Use it as the progress-bar **total** and ETA basis on subsequent
  reads, and as a sanity check ("got 65/65").
- First-ever read has no total → count-up progress with elapsed time.

### Manager wiring
- `_read_one` uses the streaming reader with `seed` from `raw_dbs[name]` if that list is
  incomplete. A complete list is read from scratch, so links changed elsewhere show up, and
  is kept if the new read doesn't complete.
- Its `on_record` calls `_publish_progress` with `current=count`,
  `total=expected_records or count`, `device=name`.
- Keep outer per-device progress (device i of N) for `read_all`.
- The modem's own links are read by memory address (next section).

### The modem's own links: by memory address
GetFirst/GetNext (`0x69`/`0x6A`) turned out not to be reliable. The modem moves its cursor on
every GetNext, retries included, and a reply doesn't say which record it is. When the hub stalls
and then answers the retries together, records get lost, and a late reply can be taken for the
answer to a later request.

- `02 75 hi lo` asks for the 8 bytes at an address, and the `02 59` reply repeats that address.
  A late or repeated reply can't be mistaken for another record, and a retry asks for the same
  one again. pyinsteon reads modems this way too.
- Records go down from `0x1FFF`, or from `0x3FFF` in a modem with more memory. `0x3FFF` is tried
  when `0x1FFF` is empty.
- The end mark is a record with `type & 0x82 == 0`: not in use and not used before.
- The first time, the first link found must be the one that GetFirst returns. That proves the
  address is right. `Modem.memory_top` remembers it until the next connect, which can be to
  another hub.
- Only the role is kept from the flags. The lowest bits can differ from what GetNext reports, and
  a link in use without the used-before bit (never seen so far) would be ignored by the app.
- **Fallback:** the GetFirst/GetNext walk, if the list isn't found by address. After three such
  reads, reading by address is given up until the next connect. A read only counts if the walk
  then finds links: if it gets no answer either, the hub is just busy.
- **Silence is an error.** A modem that answered by address and then stops isn't walked, and a
  walk that gets no answer doesn't return the links it has so far: `ModemReadError`.
- **Two reads must agree** (`read_modem_db_stable`), everywhere. `02 59` has no checksum, and a
  real hub once sent one with an extra byte inside the link's address. It passed for a link to
  another device. If no two reads agree, nothing is shown, saved or written. If that happens
  after a write, the changes stay pending, and the next write compares them with a fresh read.
  Writing all devices goes on with the others, and reports the error at the end.

### Retire / simplify
- `read_device_db_robust` and `read_device_db_sequential` (bulk-vs-peek juggling,
  `confirm=`, dead-run heuristics) were compensating for the misdiagnosis. Replace
  their use in the manager with the streaming reader. Keep `read_one_record` for
  targeted **gap repair** (rare now) and `diagnose` for the diagnostic dialog, but
  base diagnose on the same patient stream so it stops reporting false `bulk: 0`.

## Files touched
- `backend/insteon_ui/services/aldb_service.py` — new streaming reader; simplify.
- `backend/insteon_ui/services/manager.py` — `_read_one` wiring + per-record progress;
  persist `expected_records`.
- `backend/insteon_ui/transport/hub2014.py` — (done) clear-once-at-open, no
  clear-on-write.
- `backend/tests/services/test_manager_sim.py` — adapt to new reader; add a
  streaming-reader test (sim: instant full dump + stop → completes fast).
- Frontend progress display already consumes `current/total/eta`; may add a
  record-count label.

## Deploy / blast radius
Backend restart only (`INSTEON_UI_CONFIG=config.sim.yaml uv run python -m
insteon_ui.server`). Real-hardware reads only; no writes changed. Safe mode stays on.

## Verification
1. `pytest` green, 100% on protocol/ + devices/ (services/ not gated but keep tests
   passing).
2. Probe/real read of Hall Keypad (33.D8.A7) returns **65 records + stop**, marked
   complete, in one patient read (~50s).
3. A small device (e.g. a SwitchLinc) completes in a few seconds and is marked
   complete.
4. Re-reading a complete list asks the device again and shows links changed elsewhere;
   re-reading an incomplete one only needs the missing records.
5. Progress events advance per record with a moving ETA once `expected_records` known.
6. `diagnose` reports the real record count, not 0.
