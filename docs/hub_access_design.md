# Hub access lock (design)

Status: in progress on `feat/v0.4.0-scenes`.

## Goal

Make every conversation with the hub exclusive. A status poll, a light switch or a
setting change must never interleave with an ALDB read, a write or a linking
session.

## The fact this rests on

The 2014 hub (2245) **clears its reply ring on every `/3` send**; see
`transport/hub2014.py`, where `write()` resets `_buffer_idx` to 0 after each send
that got an answer (after one that didn't, the next poll works out whether the ring
was cleared).
So any send while another operation is waiting for replies destroys those
replies, or truncates them mid-message. Observed on 2026-12-14:

- A post-write hub read ran while the UI polled device status (`0x19`). It came
  back with a missing record and wrong data, and that garbled read became the
  baseline, so 3 pending changes became 9.
- During the same write, some hub records were stored with the controller bit
  cleared (`0xAA`/`0xA2` instead of `0xE2`/`0xEA`). Whether the overlapping sends
  caused this is unproven. Two of the flipped records were never written by the
  app, which overlap alone doesn't explain. The lock removes the variable;
  `read_modem_db_stable` (two agreeing reads) stays as defence in depth.

The per-request `_io_lock` in the transport only makes single HTTP calls atomic.
An operation is a *sequence* of sends and replies, so it needs a lock one level
up, in the manager.

## Approach

`services/hub_access.py`: `HubAccess`, an asyncio lock that is **re-entrant per
task** (an operation calling another, e.g. `remote_link` → `start_linking`, must
not deadlock), plus the `HubBusy` exception. Each hub-touching manager method is
decorated with one of three modes:

| Mode | Waits | When busy | Used for |
|---|---|---|---|
| `long` | until free | queues | ALDB reads/writes, link/unlink, discovery, sync, backups, restore, linking sessions, reconnect |
| `action` | up to 10 s | `HubBusy` → HTTP **409** "hub busy: <op>" | on/off, scenes, beep, key beep / LED set, start/cancel linking |
| `poll` | no | returns "unknown" (`None`) at once | device status, key beep / LED reads |

Decisions:
- **Polls never wait.** The devices page polls status for every device in a
  loop; queuing those behind a 2-minute sync would pile up requests and hold
  the UI. "Unknown" is the honest answer while the hub is busy.
- **Actions wait briefly, then fail loudly.** A light click during a sync
  shouldn't hang for minutes or silently do nothing. 10 s covers short
  operations ending; the 409 names what is running.
- **Re-entrant by task**, not a plain `asyncio.Lock`: nested calls in the same
  task pass through. Nothing in the manager spawns child tasks that call back in
  (checked: no `gather`/`create_task` in services).
- `connect`/`disconnect` are not locked (startup/shutdown); `reconnect` is
  `long`, so a hub-settings change waits for a running sync.
- The label of the running operation is kept so the 409 can say what is
  running (e.g. "write HUB").

## Audit log

The 2026-12-14 investigation was limited by evidence: container logs are lost on
every redeploy, and the working-copy edits that started the cascade ("I don't
recall configuring it") weren't recorded anywhere. So there is a separate,
persistent audit log, **`<data_dir>/logs/hub-audit.log`**: 20 MB files, 10 kept,
UTC timestamps, always written whatever `log_level` is. It records:

- every hub operation: `BEGIN <op>` / `END <op> (<s>)`, plus refused ones
  (`BUSY <op> — <running> is running`), from `HubAccess`;
- every message sent to and received from the hub (`TX`/`RX`, full decode with
  raw hex) and decode errors, from `HubConnection`;
- every working-copy edit (`EDIT upsert|remove|remove-device|level|link|revert`,
  with device, key and data), and every write result (`WRITE <device>: n/m`).

Rejected: putting the audit trail in the stderr/DEBUG log. DEBUG is too noisy to
leave on, and it dies with the container. Rejected: a database. A greppable text
file is enough for post-mortems.

## Files touched

- `backend/insteon_ui/services/hub_access.py` (new)
- `backend/insteon_ui/services/manager.py`: decorators on the hub methods
- `backend/insteon_ui/api/app.py`: `HubBusy` → 409
- `backend/insteon_ui/logging_setup.py`: `audit` logger + `add_audit_sink`;
  `server.py` adds the sink under `data_dir`
- `backend/insteon_ui/transport/connection.py`: TX/RX audit lines
- Tests: `tests/services/test_hub_access.py` covers re-entrancy, the three
  modes, an action during a long op → busy, and a poll during a long op →
  `None` without sending anything.

## Deploy

Rebuild the container. Blast radius: requests that used to overlap now queue or
answer "busy"/"unknown"; no data changes.

## Verification

1. Unit: re-entrant hold; `poll` returns its fallback and doesn't wait; `action`
   raises `HubBusy` after its timeout; `long` waits its turn.
2. Sim: a status request fired during a hub write returns `level: null`, and the
   write's re-read is unaffected.
3. Real hub: run a write with the devices page open (status polling). The log
   shows no `0x62` sends between the write's `0x6F`/`0x75`/`0x69`/`0x6A` commands.
4. Real hub: Kitchen Counter g2 — rewrite with nothing else running and check
   whether the controller flag sticks.
