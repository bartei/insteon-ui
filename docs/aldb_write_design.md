# ALDB write path — design (see aldb_write_todo.md for progress)

## Goal
Make "Write to device" actually apply offline edits to real hardware, with visible
progress and honest success/failure reporting. Reported symptom: writing removed
links to the Hall Keypad did nothing — progress stuck at 0, no logs, and the pending
changes silently disappeared.

## Root causes (five compounding bugs)
1. **Writes ran at the idle poll rate.** `write_all`/`write_device` were NOT wrapped in
   `_fast_poll`, so the offset-read inside `_write_device_links` polled at 1500ms and hit
   the same buffer-wrap failure we fixed for reads → incomplete DB → `plan_remove_link`
   found nothing → empty plan → 0 pokes. (And poke ACKs polled slowly too.)
2. **Re-read the whole ALDB every write** (~50s for the keypad) even when we already had it.
3. **`raw_dbs` (records WITH offsets) was in-memory only** → lost on restart, forcing the
   slow, failing re-read.
4. **No per-record progress** during writes → the bar sat at 0 with no feedback.
5. **Baseline advanced unconditionally.** `write_*` did `baseline = copy(working)` AFTER
   the write regardless of what actually succeeded. So a write that poked 0 records still
   marked every change "synced" — the user's removes vanished from the pending list while
   the stale links remained on the device. THE most damaging bug.

## Fixes
- Wrap `write_all` and `write_device` in `_fast_poll` (75ms) — same as reads.
- `_write_device_links` **reuses `self.raw_dbs[name]`** when `is_sane()`; only reads if we
  have no good copy (and that read now completes under fast poll).
- **Persist `raw_dbs`** to `data/aldb_raw.yaml` (reusing `store.save_backup`/`load_backup`),
  loaded on init and saved after every read/write. Offsets survive restarts → fast writes.
- **Per-record write progress** via an `on_progress` callback → `_publish_read_progress`
  ("write" op) with a global bar + ETA across all pending changes.
- **Truthful baseline:** apply each poke individually; `put_record` (commit) ONLY records
  the device ACKed; after the loop set `baseline = links_from_db(dev.db)` — the device's
  real state. Failed pokes stay different from `working` and remain **pending**. Modem path
  re-reads after writing and derives baseline the same way.
- Return `{writes, expected}`; the UI warns when `writes < expected` (partial write).

## Order and confirmation
An append is two writes: the new end mark one slot down, then the link over the old end mark.
- **Stop at the first write that isn't confirmed.** If the new end mark got lost and the link
  is written anyway, the list has no end mark left.
- **`writes` counts changes, not records.** The two records of one append would otherwise make up
  for another change that failed.
- **Only the written device can confirm a write**: a `0x50` ACK for command `0x2F` from its
  address. Late ACKs from other devices or for other commands don't count.
- **Every record is read back.** `0x2F` is also the read command, and its ACK is the same frame. It
  doesn't say which request or record it is for. So a late ACK of the read before the write, or
  a repeated ACK, can hide a lost write. A removal would then count as done while the device still
  reacts to the link. So a record only counts once its slot really holds it, and in an append the
  link is only written once the slot below holds an end mark. No answer means no: the change stays
  pending, and writing it again does no harm. This costs one more round trip per record.
- **The first end mark ends the list.** If only the link got lost, the list has two end marks.
  The next append starts from the first one; below it the device would never see the link.

## The saved list can be outdated
A write plans with the saved list, which can be older than the device's own: a link was added with
the Set button or by another program. What the app has as the end mark can be a link by now.
- **Look before overwriting** (`check_slots`): the slot is read first, whether the app has it as
  free, as the end mark or as the link to change or remove. If it holds something else, nothing is
  written there and the device must be read again. Until then the app writes nothing more with that
  list, and the next Read starts from scratch. Like every Read it drops the unwritten changes, so
  the message says to make them again. If that read fails, the list and the unwritten changes are
  kept, and the list still counts as outdated. No answer writes nothing either, but can simply be
  tried again. A slot that already holds the very link to be written is fine: its ACK got lost the
  last time. After a read that broke off, the last link it got is checked like any other.
- New links are written before changes and removals, so an outdated list is noticed early. The slot
  editor checks all its slots before the first write.
- **Direct writes update the saved list**: link, unlink, remove, set level and applying a scene
  read the device, write, and save the result. The working copy and the baseline follow, and the
  user's unwritten changes stay pending (`worktree.rebase`), except a change to a link that is gone
  from the device: writing that would add the link again. If that read was incomplete, only
  slots above the end mark of the older saved list are updated. A write at or below it shows that
  the device's list is longer, so the saved one counts as outdated.
- **The hub** picks its own slots, and its list is read before every write. The user's changes are
  carried over to that list, so links the app didn't know aren't deleted. Direct writes don't
  update its saved list: the next Read or Write does.

## Error visibility (user request)
- Backend: catch-all `Exception` handler returns `{"detail": "<Type>: <msg>"}` (500) and
  logs a traceback, instead of an opaque "Internal Server Error".
- Frontend: a global axios error interceptor raises a **debug toast** on every failed
  request — `[status] METHOD /url` + the backend message as caption, grouped per endpoint
  so a flurry collapses instead of spamming. Removed the now-redundant local error toasts
  so failures show once, richly. Nothing fails silently anymore.

## Files touched
- `backend/insteon_ui/services/manager.py` — fast_poll on writes; reuse+persist raw_dbs;
  per-record progress; truthful baseline; `_raw_path/_load_raw_dbs/_save_raw_dbs`.
- `backend/insteon_ui/api/app.py` — catch-all exception handler.
- `frontend/src/api.js` — global error toast interceptor.
- `frontend/src/layouts/MainLayout.vue`, `pages/LinkGraphPage.vue` — partial-write warnings;
  dropped redundant local error toasts.
- `backend/tests/services/test_manager_sim.py` — write-applies-and-clears-pending;
  failed-write-keeps-change-pending.

## Recovery for the already-corrupted working copy
Because bug #5 absorbed the user's removes into the baseline without applying them, the
working copy wrongly showed "no stale links". Fix: re-read the device (done) → working/
baseline now reflect the real 65 records including the 22 stale links to 70.8C.FA,
4C.15.7D, 39.17.AF. Redo the removals, then Write.

## Verification
1. `pytest` green (190), 100% on protocol/ + devices/, ruff clean.
2. Failed-poke test proves a change stays pending (not silently absorbed).
3. Real hub: Hall Keypad read = 65 records, persisted to aldb_raw.yaml.
4. User-driven (safe mode): enable edits → Write → per-record progress + ETA; any failure
   raises a toast; partial writes warned; successful removes clear pending.
