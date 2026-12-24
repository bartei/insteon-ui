# ALDB streaming read — todo (see aldb_read_design.md for detail)

## Phase 1 — transport (done)
- [x] Clear hub ring once at open; never clear on write
- [x] Verify pyinsteon parity (clears only at connect)

## Phase 2 — patient streaming reader (done)
- [x] Add `read_device_db_streaming(conn, device, *, budget, silence, seed, on_record)`
- [x] Dedup by offset; re-kick on silence
- [x] Drop misaligned/corrupted frames (offset & 7 == 7)
- [x] Completion = `DB.is_sane()` (gap-free chain to real stop), not a lone stop bit
- [x] Early-exit on completion so sim/small devices finish fast

## Phase 3 — manager wiring (done)
- [x] `_read_one` uses streaming reader with seed + on_record progress
- [x] Per-record progress publish (`_publish_read_progress`, global bar in read_all)
- [x] Persist `expected_records` per device after a complete read (aldb_hints.yaml)
- [x] Use `expected_records` for progress total + ETA
- [x] Point `diagnose` at the patient stream

## Phase 4 — simplify (done)
- [x] Retire `read_device_db_robust` / `_sequential` / `chain_ok`
- [x] Keep `read_one_record` for gap repair; keep `diagnose` dialog

## Phase 5 — tests + verify (done)
- [x] Existing manager sim tests pass with new reader
- [x] Add streaming-reader tests (accumulate+complete, seeded re-read, expected hint)
- [x] `pytest` green (186), 100% on protocol/ + devices/, ruff clean
- [x] Real hub: Hall Keypad reads 65 records + stop, complete=sane=True, ~54s
- [x] Real hub: seeded re-read converges instantly (0s)
- [ ] Real hub via UI: read_all progress bar + ETA advances per record (user to confirm)

## Phase 6 — the modem's own links (done)
- [x] A read that gave up, or reads that never agree, are an error (`ModemReadError`)
- [x] Discovery, backup, unlink, remove and the link table use the agreed read
- [x] `0x75`/`0x59` messages; the simulated hub answers them and can stall
- [x] `read_modem_memory`, with the GetFirst/GetNext walk as the fallback
- [x] Real hub (2245), earlier version: four reads of 302 records by address were identical
