# ALDB write path — todo (see aldb_write_design.md for detail)

## Fixes (done)
- [x] Wrap write_all / write_device in _fast_poll
- [x] Reuse raw_dbs (is_sane) instead of re-reading every write
- [x] Persist raw_dbs to data/aldb_raw.yaml (load on init, save after read/write)
- [x] Per-record write progress + ETA
- [x] Truthful baseline: commit only ACKed pokes; baseline = links_from_db(dev.db)
- [x] Return {writes, expected}; UI warns on partial writes
- [x] Stop a write-plan at the first unconfirmed record; accept only the written device's ACK
- [x] Read an append back: the new end mark before the link is written, then the link
- [x] Append from the first end mark, so a half-done append is finished by the next write
- [x] Read a free slot or the end mark before overwriting it; an outdated list writes nothing
- [x] Save the list after link, unlink, remove, set level and applying a scene

## Error visibility (done)
- [x] Backend catch-all Exception handler -> real message in detail (+ logged)
- [x] Frontend global axios error toast (status + endpoint + message, grouped)
- [x] Remove redundant local error toasts

## Tests (done)
- [x] write applies and clears pending
- [x] failed write keeps change pending
- [x] pytest green (190), 100% gated coverage, ruff clean

## User-driven verification (pending)
- [ ] Re-read Hall Keypad (done server-side) — stale links visible again in UI
- [ ] Remove links to 70.8C.FA / 4C.15.7D / 39.17.AF
- [ ] Enable edits -> Write: progress + ETA move, pokes ACK, pending clears
- [ ] Confirm a re-read shows the stale links gone from the device
