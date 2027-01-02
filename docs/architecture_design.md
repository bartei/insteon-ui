# insteon-ui — architecture design (see architecture_todo.md for progress tracking)

## Goal
A self-hosted web application to configure and manage Insteon devices reachable through a
networked Insteon **hub**. It replaces the clunky Insteon/Home-manager experience with a
seamless, transparent tool for editing the **ALDB** (all-link database) stored inside each
device: linking controllers to responders, building scenes/groups, reading the full link
picture at a glance, and controlling devices/scenes live.

Two halves:
- **Backend** — Python 3.14, FastAPI + pydantic. Ports the proven Insteon logic from the
  reference `insteon-terminal` (public domain / Unlicense — no licensing constraint) into
  clean, native, fully-tested Python. Exposes REST + WebSocket APIs. No database; YAML for
  config and for backup/restore only.
- **Frontend** — Quasar (Vue 3). Device tables, a drag-and-drop **link graph**, scene
  editor, live control, event-trail log viewer, discovery.

## Gate goal (non-negotiable)
**100% test coverage of the ported code** — the `protocol/` and `devices/` packages. This is
enforced in CI (`--cov-fail-under=100` scoped to those packages). Everything ported from the
reference is deterministic, pure, and driven in tests by a **simulated hub** (below), so full
coverage is achievable without hardware. The IO/transport and API glue aim high but the hard
gate is the ported logic.

## Decisions taken (with rationale)

### Transports: 2014+ hub (HTTP) + legacy hub (TCP). No serial PLM.
- **2014+ hub (2245, HTTP)** is the primary target. Communication is HTTP GET polling of a
  circular hex buffer:
  - `GET /buffstatus.xml` → body contains `<BS>…idx</BS>`; the last 2 hex chars are the hub's
    write index into a fixed-length hex ring buffer; the rest is buffer data.
  - `GET /1?XB=M=1` → clear buffer, reset our read index to 0.
  - `GET /3?<hexmsg>=I=3` → send a command (outbound bytes as lowercase `%02x`, no separators).
  - HTTP Basic auth with the login/password printed on the hub (NOT the Insteon website login).
  - We track our own read index and diff it against the hub's write index each poll, handling
    wrap-around (tail + head) and the "cleared buffer looks like all-zeros tail" special case.
- **Legacy hub (pre-2014, TCP)** is transparent raw TCP on port 9761 — bytes go straight over
  the socket exactly like a serial PLM, no HTTP/poll/hex. Cheap to add because it shares the
  same PLM byte protocol; only the byte pipe differs.
- **Serial PLM: out of scope** for now (no pyserial dependency, no OS device-permission
  complications). The transport layer is an interface (`IOStream`), so serial can be added
  later without touching protocol/device code.

### Test strategy: simulated hub only (no live-hardware suite).
- A `SimulatedHub` implements the same `IOStream` byte interface and models a small in-memory
  Insteon network (modem + simulated devices, each with its own ALDB). It answers PLM commands
  (`0x60/0x62/0x69/0x6a/0x6f/0x75/0x64/0x65…`) and, for extended peek/poke (`0x2f`) and command
  queries, produces faithful `0x50/0x51/0x57/0x59` replies. This lets us drive **every** ported
  device operation — read ALDB, add/remove/modify link records, on/off, scene broadcast — end
  to end, deterministically, in unit tests.
- No physical hub is required for CI. (If real hardware is ever wired up, the same
  `IOStream`-level fake is swapped for the real hub; nothing else changes.)

### Device scope: core first, then expand.
- **Phase-1 devices:** Modem/Hub (PLM all-link DB), generic **Dimmer** (SwitchLinc 2477D),
  generic **Switch** (SwitchLinc 2477S), **KeypadLinc** (2487S). This covers the full
  ALDB/linking/scene core end-to-end and both DB-write paths (peek/poke + modem 0x6f).
- **Later phases:** Thermostat (2441TH/2441V), FanLinc, IOLinc, LED bulb, motion/leak/
  hidden-door sensors, smoke bridge, EZRain. Each is added as a self-contained module +
  its own 100%-covered test file.

### Deploy/auth: LAN single-user, no auth, Docker.
- Ships as Docker images (backend + frontend, or one image serving both) via
  `docker-compose`. Trusted LAN, one user, no login. The WebSocket is unauthenticated on the
  LAN. Auth can be layered later without reshaping the app.

## Non-obvious facts that shape the design (state them so the reasoning survives)

1. **Checksum/CRC lives only in the Jython layer, not the Java layer.** The Java `Msg` code
   has *no* checksum/CRC — it treats the 14 extended user-data bytes as opaque. The real
   computation is in `python/message.py`:
   - `createExtendedMsg` (i1 devices): `userData14 = (~(cmd1+cmd2+sum(data)) + 1) & 0xFF` —
     two's-complement checksum.
   - `createExtendedMsg2` (i2CS devices): a **bit-by-bit CRC-16** over command1 + 14 bytes
     (taps at bits 15,14,12,3), written to userData13 (high) / userData14 (low).
   ALDB writes (`0x2f` poke) and thermostat schedule/time use these. We MUST port both,
   bit-exact, with golden-vector tests. They belong in `protocol/checksum.py`.

2. **Two completely different ALDB-write paths.** Remote devices are written with extended
   **peek/poke** messages (`0x2f`, userData2=0x02 = "write ALDB", offset hi/lo, 8-byte record).
   The **modem's** all-link DB is written with `0x6f ManageALLLinkRecord` (control codes
   0x40/0x41/0x80). The domain layer models these as one logical "write record" with two
   backend implementations selected by device kind.

3. **ALDB record + control-byte semantics are the core domain model.** A record is
   `{offset, addr, type(control byte), group, data[3]}`. Control-byte bits: bit7 = in-use/valid,
   bit6 = controller (else responder), bit5 = always 1, bit1 = high-water (not-last). Match
   masks: `0xc2` (valid+ctrl+hw), `0x82` (valid+hw, ignore direction), `0x02` (hw only). The
   three data bytes for a light responder are **data1 = on-level, data2 = ramp-rate,
   data3 = button/group**. The UI presents these as friendly fields, never raw bytes.

4. **A scene == an all-link group number.** A controller broadcasting ON to group G is
   received by every device holding a *responder* record for group G. Groups used as scene
   triggers must be **globally unique** across the network. The app provides a
   group-uniqueness checker.

5. **Both sides of a link must be edited.** A working relationship needs a controller record
   on device A *and* a matching responder record on device B (same group). The linking UX and
   services always operate on the pair.

6. **Insteon is unreliable; ALDB edits are download-then-act.** Every record edit downloads
   the full ALDB first, computes the target offset (reuse inactive slot, else append + move
   stop record), pokes one record, waits for ACK, and re-verifies. Writes are paced and
   retried. `DB.isSane()` (contiguous 8-byte-strided chain ending at a stop record at
   `topOfDatabase`, 0x0fff or 0x1fff by device) gates "complete" vs "incomplete".

7. **`createStdMsg` group rewrite quirk:** when `group != -1` it ORs `0xc0` into flags and
   rewrites the address to `00.00.<group>` (all-link broadcast form). Port faithfully.

8. **Streaming decoder resync contract:** `MsgReader.processData()` is "call until null",
   drains to the next `0x02` on bad data, handles the synthetic `PureNACK` (`0x15`), and
   disambiguates the two `0x62` templates (standard vs extended) via a `cmd + (ext?256:0)` key.

## Backend architecture

Layered so the ported logic is pure and the IO is isolated (this is what makes 100% coverage
tractable):

```
backend/insteon_ui/
  config.py            pydantic-settings; loads YAML (hub creds, devices, poll, log, data dir)
  protocol/            ── PORTED, 100% coverage gate ──
    address.py         InsteonAddress (parse "AB.CD.EF", X10, equality/hash)
    datatype.py        DataType sizes (BYTE/INT/FLOAT/ADDRESS)
    field.py           Field: typed, offset-checked read/write over a bytearray
    definitions.py     message templates (the ported msg_definitions.xml as Python data)
    message.py         Msg: build/encode/decode, predicates (isExtended/isNackOfDirect/…),
                       builders createStdMsg/createExtendedMsg/createExtendedMsg2
    msg_reader.py      streaming byte decoder (resync, PureNACK, 256-key disambiguation)
    msg_type.py        MsgType flags enum (& 0xe0 mask)
    checksum.py        i1 checksum + i2CS CRC-16 (bit-exact, golden-tested)
  devices/             ── PORTED, 100% coverage gate ──
    linkdb.py          DB, LinkRecord store, find/match by mask, isSane, save/load
    links.py           pure write-PLANNERS: given a downloaded DB + intent, return an
                       ordered list of poke ops (offset+record). Ports the reference
                       DBBuilderListener algorithms (LinkRecordAdder/Remover, OnLevel,
                       DeviceRemover, MoveRecord, AddressReplacer, LastN) as pure functions.
    parse.py           parse inbound Msgs -> LinkRecord/state (device 0x51, modem
                       0x57/0x59, getId, status); end-of-list completeness predicate.
    commands.py        message builders: peek/poke ALDB write (0x2f) + ALDB query;
                       shared std/ext command helpers.
    light.py dimmer.py switch.py keypad.py   Phase-1 device classes (build Msgs + planners)
    modem.py           PLM all-link DB via 0x6f builders; group broadcast; all-linking
    registry.py        devcat/subcat + model-name → device class

  BOUNDARY (refined during implementation): the reference intertwines the ALDB *algorithm*
  with the *IO* (download DB, then fire sequential pokes with ACK waits + sleeps). We split
  them: devices/ computes WHAT to write (pure, gated 100%); the async download-then-write
  executor (ACK/retry/pacing) lives in services/aldb_service.py (Phase 5), tested vs the
  SimulatedHub.
  transport/           ── IO, high (not gate) coverage; tested via SimulatedHub ──
    iostream.py        IOStream interface
    ioport.py          async reader/writer tasks, ACK/NACK flow control, retransmit
    hub2014.py         HTTP circular-buffer poller (2014+ hub)
    hub_legacy.py      raw TCP (legacy hub)
    simhub.py          SimulatedHub: in-memory Insteon network for tests
  services/
    connection.py      manages the live hub connection + async request/response correlation
    eventbus.py        in-process pub/sub of all sent/received Msgs
    aldb_service.py    high-level: read ALDB, link/unlink pair, build/apply scene, verify
    control.py         on/off/scene live control, status polling
    eventlog.py        rolling event trail (bounded, queryable, filter/sort)
    discovery.py       device discovery (modem DB walk + ping/getId enrichment)
    store.py           YAML persistence: device inventory, ALDB backups, scene defs
  api/
    app.py             FastAPI app factory, lifespan (connect hub, start poller)
    schemas.py         pydantic request/response DTOs
    routes/            devices, aldb, links, scenes, control, events, backup, system
    ws.py              WebSocket: push status + event-trail; receive control commands
```

### Async model (how the threaded reference maps to asyncio)
The reference uses JVM threads + `Condition` waits. We keep the **pure protocol/ALDB
algorithms synchronous and side-effect-free** (fully unit-testable), and move all IO into an
**asyncio** transport:
- `IOPort` runs a reader task (decode inbound bytes → publish Msg on the event bus) and a
  writer task (serialize sends, handle ACK/NACK + retransmit, pacing/quiet-time).
- The reference `Querier` (register listener → send → block on Condition with timeout) becomes
  an **async request/response**: `await connection.request(msg, match=…, timeout=…)` resolves a
  Future when a matching reply arrives, else times out. Unsolicited broadcasts flow to the
  event bus (status updates, button presses).
- Multi-step flows (ALDB download; download-then-poke edits) are `async` orchestrations over
  those primitives, with the same pacing/retry the reference uses.

### Event trail
Every Msg in/out is published to the event bus. `eventlog` keeps a bounded, timestamped,
decoded ring (direction, type, from/to, cmd, human summary, raw hex) exposed over REST (paged,
filter by device/type/direction/time, sort) and streamed live over WebSocket.

### Persistence (YAML, no DB)
- `config.yaml` — hub connection + creds, poll interval, log level, data dir, device inventory
  (name, address, model/type).
- `data/backups/<name>-<stamp>.yaml` — ALDB snapshots (modem + device DBs) for backup/restore.
- `data/scenes.yaml` — named scene definitions (group + member controller/responder records).
No runtime state is persisted; device state is always read live from the network.

## Frontend architecture (Quasar / Vue 3)
- Vite + Quasar, Pinia stores, single reconnecting WebSocket client, Axios for REST.
- **Pages:** Devices table (discovery + status), **Link graph** (drag-and-drop linking; select
  a device → its ALDB renders as a graph of controller/responder edges; drag another device on
  to create a link; click an edge to edit on-level/ramp-rate/button in a friendly panel; a
  whole-network view when feasible), Scenes editor, Event-log viewer (sort/filter), Backup/
  restore, Settings.
- **Graph library:** Vue Flow (`@vue-flow/core`) — Vue-native, drag-and-drop, custom nodes/
  edges, good fit for the controller→responder wiring metaphor. (Cytoscape.js is the fallback
  if we need heavy auto-layout of large networks.)
- Live control (device/scene on/off) and status reflection go over the WebSocket for snappiness.

## Testing approach (how we reach the gate)
- **pytest + pytest-cov + pytest-asyncio.** `--cov=insteon_ui.protocol --cov=insteon_ui.devices
  --cov-fail-under=100` in CI.
- **Golden-vector tests** for message encode/decode, checksum, CRC, address parsing, streaming
  decoder resync — byte-exact against hand-verified frames.
- **SimulatedHub-driven behavior tests** for every device operation and ALDB edit: read DB,
  add/remove controller/responder, modify on-level, remove device, move record, modem 0x6f
  add/remove, group broadcast, discovery.
- **Property tests** (hypothesis) for round-trips (encode∘decode, save∘load, address parse).
- Transport (`hub2014` buffer diffing/wrap, legacy TCP, ioport ACK/NACK/retransmit) tested
  against fakes; API tested with FastAPI TestClient + fake connection.
- Frontend: Vitest unit tests + a small Playwright smoke of the link-graph flow.

## Deployment
- `backend/Dockerfile` (uv-based), `frontend/Dockerfile` (build → static, served by backend or
  nginx), `docker-compose.yml`. Config via mounted `config.yaml` + `data/` volume. Single-user
  LAN, no auth.

## Blast radius / safety
- ALDB edits are genuinely destructive (you can brick a device's linking or wipe the modem DB).
  Mandatory: auto-backup before any destructive op (nuke/remove-last/bulk), read-before-write,
  post-write verify + retry, explicit UI confirmation for destructive actions, and a visible
  "unsaved/last-backup" indicator.

## Open questions deferred (not blocking Phase 0/1)
- Frontend graph lib final pick (Vue Flow vs Cytoscape) — confirm during Phase 4.
- Whole-network graph performance target (how many devices) — revisit when discovery lands.
- Device model auto-detection vs manual declaration — reference declares manually; we can
  auto-detect via getId (devcat/subcat) and confirm in UI.

## Verification checklist (per phase, expanded in the todo)
1. Protocol golden vectors pass; `protocol/` at 100% coverage.
2. `devices/` (linkdb, dbbuilder, modifiers, base, phase-1 devices) at 100% coverage.
3. SimulatedHub drives a full read-modify-verify ALDB cycle for a device and for the modem.
4. Link a controller/responder pair end-to-end via the service layer against SimulatedHub.
5. REST + WS exercised via TestClient; event trail records the exchange.
6. Frontend link-graph creates a link and it appears in both simulated ALDBs.
7. `docker-compose up` serves the app on the LAN.
