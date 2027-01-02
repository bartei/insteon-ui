# Interactive ALDB slot editor — todo (see aldb_editor_design.md)

## Backend (done)
- [x] `type` (raw control byte) added to diagnostic/row dicts
- [x] `manager.aldb_rows(name)` — cached rows, NO read; `GET /devices/{name}/aldb/rows`
- [x] `manager.write_aldb_slots(name, slots)` — safe write; `POST /devices/{name}/aldb/slots`
- [x] Safe ordering: always an end mark, a record is stored before it is overwritten, hub link kept
- [x] Stop at the first failed slot; forget the slots below STOP after a complete write
- [x] Backup first · sane-read gate · safe-mode guard · fast-poll · verify each ACK
- [x] Schemas `AldbSlot` / `AldbSlotWrite`
- [x] Tests: cache rows, safe-ordering (every rearrangement, stopped anywhere), refuse-without-sane-read

## Frontend (done)
- [x] `api.aldbRows` / `api.writeAldbSlots` + store actions
- [x] Diagnose opens from cache instantly; "Read from device" forces a read
- [x] Live-read view only during an actual read
- [x] Editable table: drag handle per row, swap two records by drag-drop
- [x] Changed rows highlighted (green); pending count in header; hub/STOP marked
- [x] "Write N change(s)" — disabled unless edits on + sane read; partial-write warning
- [x] Unwritten rows stay after a partial write, to be written again
- [x] Reset button; refresh from cache + working view after write

## Verify (done)
- [x] pytest 197 / 100% gated coverage · ruff clean · vite build clean
- [x] Cached-rows endpoint returns instantly (Kitchen Keypad: 40 slots, stop 0x0ec7)

## User verification (pending)
- [ ] Diagnose opens instantly from cache; Read from device re-reads with live log
- [ ] Drag-swap two rows → both highlight green, header shows pending count
- [ ] Enable edits → Write → pokes apply, diff resets
- [ ] Compaction: drag active records up, drag STOP up, Write → shorter future reads
