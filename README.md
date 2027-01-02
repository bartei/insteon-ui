<div align="center">

# insteon-ui

**See, fix and manage your Insteon network from your browser.**

A self-hosted web app that talks to your Insteon hub on your LAN: no cloud, no account, no
subscription. It reads every device's link database, shows you what is actually linked to what,
finds what is broken, and writes the fixes back safely.

[![CI](https://github.com/bartei/insteon-ui/actions/workflows/ci.yml/badge.svg)](https://github.com/bartei/insteon-ui/actions/workflows/ci.yml)
[![Release](https://github.com/bartei/insteon-ui/actions/workflows/release.yml/badge.svg)](https://github.com/bartei/insteon-ui/actions/workflows/release.yml)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Image](https://img.shields.io/badge/ghcr.io-bartei%2Finsteon--ui-2496ED?logo=docker&logoColor=white)](https://github.com/bartei/insteon-ui/pkgs/container/insteon-ui)
![Python](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
![Vue](https://img.shields.io/badge/vue-3-42b883?logo=vue.js&logoColor=white)

<img src="docs/screenshots/scenes.png" alt="Scenes discovered from the network, with their health and members" width="900">

</div>

---

## Why

Insteon devices keep their links (who controls whom, at what level) in a small database
inside each device, the **ALDB**. Over the years those databases drift. You end up with
one-sided links, dead scenes, devices the hub can't hear, and records for devices you replaced
long ago. The vendor apps never showed you any of this.

insteon-ui reads those databases directly and shows them to you as they are:
- as a **graph**;
- as **tables**;
- as **scenes**;
- as a **health check against the hub**.

You can fix what you find in an offline working copy, review the changes, and only then write
them to the devices.

## Features

### Devices at a glance
Every device with its links, its state and what needs attention. You can switch devices,
dim them, and run a keypad's buttons.

<img src="docs/screenshots/devices.png" alt="Devices page" width="900">

### Device details, link by link, and device settings
- **Link table:** every link record a device holds, with its direction, its partner, the
  button, the on-level and ramp, and whether the other end has the matching record.
- **Record editing:** add, edit or delete records at the lowest level, and fix a one-sided
  link with one click.
- **Device settings:** set the LED / button-backlight brightness and the key beep.

<img src="docs/screenshots/device-detail.png" alt="Device details: settings, summary tiles and link table" width="900">

### Link graph
An interactive map of your links. Keypad buttons have their own connection points, and the
routing keeps lines off the device boxes. To link two devices, drag between them; to edit a
link, click it.

<img src="docs/screenshots/link-graph.png" alt="Link graph centred on a keypad" width="900">

### Scenes
- **Discovered** from the link databases, never typed in. Each scene shows its health
  (working / partly working / dead) and every member's state.
- **Edited** in place, including **keypad button LEDs**: you choose which buttons light up
  or go dark when a scene runs.
- **Run from the app:** "Make runnable" creates a hub copy of a keypad scene, so the app can
  trigger it, and the keypad's own button follows.

<img src="docs/screenshots/scene-editor.png" alt="Scene editor" width="900">

### Hub check
The hub should **hear** every device, so that it sees button presses, and **control** every
device. Hub check shows exactly which records are missing on either end, fixes one device, or
links **everything** to the hub in one go.

<img src="docs/screenshots/hub-check.png" alt="Hub check" width="900">

### Safe by design
- **Read-only by default.** Nothing is written until you turn Read-only off.
- **Offline working copy.** Every edit is staged locally. The **Write** dialog shows each
  record change before it goes out, and **Revert** throws edits away.
- **Automatic backups.** A snapshot of the link databases is saved before every write.
- **Verified writes.** After writing, the app re-reads the device; anything that didn't
  land stays pending, and the counts reflect what was actually confirmed.
- **One operation on the hub at a time.** The hub clears its reply buffer on every command,
  so status polls never interleave with reads or writes.
- **Audit log.** Every hub operation, every byte sent to and from the hub, every edit and every
  write result goes to `data/logs/hub-audit.log`, and it survives restarts.

<img src="docs/screenshots/write-dialog.png" alt="The write dialog lists every pending record change" width="900">

### Works on your phone too

<img src="docs/screenshots/phone-scenes.png" alt="Scenes on a phone" width="300">

## Quick start

### Try the demo: no hub needed
The image ships with a demo: a simulated hub with a real house's devices, links and scenes.

```bash
docker run --rm -p 8000:8000 \
  -e INSTEON_UI_CONFIG=/app/demo/config.yaml \
  ghcr.io/bartei/insteon-ui:latest
```

Then open <http://localhost:8000>. Everything works against the simulated hub, and nothing
persists after the container stops. Avoid **Read** in the demo: the simulated devices start
empty, so a read replaces the demo's links with nothing.

### Use it with your hub

```bash
mkdir -p insteon-ui/config insteon-ui/data && cd insteon-ui
curl -fsSL -o config/config.yaml \
  https://raw.githubusercontent.com/bartei/insteon-ui/master/backend/config.example.yaml
$EDITOR config/config.yaml          # hub IP, hub login/password, your devices
```

```yaml
# docker-compose.yml
services:
  insteon-ui:
    image: ghcr.io/bartei/insteon-ui:latest    # or a pinned release, e.g. :0.4.0
    container_name: insteon-ui
    ports: ["8000:8000"]
    environment:
      INSTEON_UI_LOG_LEVEL: INFO               # DEBUG prints every hub message
    volumes:
      - ./config:/config                       # config.yaml
      - ./data:/app/data                       # link databases, backups, audit log
    restart: unless-stopped
```

```bash
docker compose up -d     # then open http://<host>:8000
```

Images are multi-arch (**linux/amd64** and **linux/arm64**), so a Raspberry Pi works.

**First steps**
1. Press **Read** to download every device's link database. This takes a few minutes for a
   whole house; keypads are slow.
2. Look at **Hub check** and **Scenes** to see what is broken.
3. Fix things. Edits stay offline until you open **Write**.
4. Turn **Read-only** off, review the changes in **Write**, and write them to the devices.

## Configuration

`config/config.yaml`, from [`backend/config.example.yaml`](backend/config.example.yaml):

```yaml
hub:
  kind: hub2014          # hub2014 (2245 hub, port 25105) | legacy (port 9761) | sim
  host: "192.168.1.50"   # your hub's LAN address
  port: 25105
  poll_ms: 1000
  user: "YOUR_HUB_LOGIN"       # printed on the back of the hub,
  password: "YOUR_HUB_PASSWORD" # not your Insteon account
modem_address: "AA.BB.CC"     # the hub's own Insteon address (label on the hub)
devices:
  - { name: modem, address: "AA.BB.CC", model: "2413U" }
  - { name: Kitchen, address: "20.AB.26", model: "2477D" }
data_dir: ./data
log_level: INFO
```

You don't have to list every device by hand. **Discover** on the Devices page finds devices
from the hub's link database, and **Settings** edits the hub connection from the UI.

| Environment variable | Default | Meaning |
|---|---|---|
| `INSTEON_UI_CONFIG` | `/config/config.yaml` | config file |
| `INSTEON_UI_LOG_LEVEL` | config `log_level` | `INFO`, or `DEBUG` for the protocol trace |
| `INSTEON_UI_PORT` / `INSTEON_UI_HOST` | `8000` / `0.0.0.0` | listen address |

### Supported hardware

| | Models | Notes |
|---|---|---|
| Hub | Insteon Hub 2245 (2014+, HTTP on port 25105); legacy hub (TCP on port 9761) | the 2245 is tested daily on a real network; the legacy transport is ported but untested. No USB/serial PLM support yet |
| Dimmers | SwitchLinc Dimmer 2477D (and dimmer-compatible modules such as LampLinc 2457D2) | on/off/level, links, LED brightness, key beep |
| Switches | SwitchLinc Relay 2477S | on/off, links, LED brightness, key beep |
| Keypads | KeypadLinc 2487S / 2334-232 (6-button) | per-button links, scenes, button LEDs, backlight |

Other device types (thermostats, FanLinc, IOLinc, sensors…) aren't modelled yet. They still
appear, and their links can be read and edited, but there are no controls for them.
Contributions are welcome.

## How it works

```mermaid
flowchart LR
  UI["Browser<br/>Vue 3 + Quasar"] -- REST + WebSocket --> API["FastAPI"]
  API --> M["Manager<br/>working copy · baseline · planners"]
  M --> L["Hub access lock<br/>+ audit log"]
  L --> T["Transport<br/>2245 HTTP / legacy TCP / simulator"]
  T -- LAN --> H(("Insteon hub"))
  H -. powerline / RF .- D["Devices<br/>(link databases)"]
```

- **Backend** (Python 3.13, FastAPI, pydantic): the Insteon protocol layer is a faithful port
  of the public-domain [insteon-terminal](https://github.com/pfrommerd/insteon-terminal), with
  **100% test coverage** of the protocol and device code. A **simulated hub** stands in for
  hardware in tests and in the demo.
- **Frontend** (Vue 3, Quasar, Vue Flow, Pinia): scene and link logic lives in plain, unit-tested
  modules (`src/lib`).
- **Working copy vs baseline**: the baseline is what the devices hold, as last read; the
  working copy is what you want. Writes apply only the difference, then re-read the device to
  confirm it.

Design notes for every feature are in [`docs/`](docs). Each feature has a `*_design.md`
(decisions and why) and a `*_todo.md` (progress).

## Development

```bash
# backend
cd backend
uv sync
uv run pytest                    # 100% coverage gate on protocol/ + devices/
uv run ruff check .
INSTEON_UI_CONFIG=demo/config.yaml uv run python -m insteon_ui.server   # API on :8000

# frontend (second terminal)
cd frontend
npm ci
npm run dev                      # :9000, proxies /api and /ws to :8000
npm test                         # Vitest
npx playwright install chromium
npm run test:e2e                 # Playwright: mocked API + the real backend in sim mode
```

README screenshots are generated from the test fixture, so they can always be redone:
`cd frontend && SCREENSHOTS=1 npx playwright test readme-shots --project=chromium`.

### CI/CD
- **[CI](.github/workflows/ci.yml)** runs on every push and pull request: ruff, pytest with
  the coverage gate, Vitest, the full Playwright suite (mocked API plus the real backend in sim
  mode), and a Docker build.
- **[Release](.github/workflows/release.yml)** runs on `v*` tags. It repeats the test gate,
  then publishes `ghcr.io/bartei/insteon-ui` for amd64 and arm64, and creates a GitHub
  Release.

| Image tag | Points to |
|---|---|
| `latest`, `X.Y.Z`, `X.Y` | the latest release / a given release |
| `edge` | the tip of `master` |
| `sha-<commit>` | one exact build |

## Contributing

Issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Bug reports about
the hub are much easier to act on with the relevant lines from `data/logs/hub-audit.log`.

## License

[GPL-3.0-or-later](LICENSE) © Stefano Bertelli.

The protocol layer is derived from [insteon-terminal](https://github.com/pfrommerd/insteon-terminal)
(public domain). The product table comes from [pyinsteon](https://github.com/pyinsteon/pyinsteon)
(MIT). Insteon is a trademark of its respective owner; this project is not affiliated
with or endorsed by Insteon.
