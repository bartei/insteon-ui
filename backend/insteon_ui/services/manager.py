"""InsteonManager — the application-level façade the API talks to.

Owns the hub connection, the device inventory (from config), the event bus and
event log, and exposes the high-level async operations (control, ALDB read,
link/unlink, discovery). Composes the smaller service modules.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import yaml
from loguru import logger

from ..config import AppConfig, DeviceConfig
from ..devices import registry
from ..devices.base import Device
from ..devices.linkdb import DB, LinkRecord
from ..devices.links import order_slot_writes
from ..devices.modem import Modem
from ..logging_setup import audit
from ..protocol.address import InsteonAddress
from ..transport.connection import HubConnection
from ..transport.eventbus import EventBus
from ..transport.iostream import IOStream
from . import aldb_service, control, discovery, store, worktree
from .eventlog import EventLog
from .hub_access import HubAccess, hub_op
from .scenes import Scene
from .worktree import LogicalLink


class IncompleteRead(ValueError):
    """A write that needs a device's whole link list, and the last read didn't get it."""


def _busy_setting(name: str, field: str) -> dict:
    """A device-setting read skipped because the hub is busy: value unknown."""
    return {"name": name, "supported": True, field: None, "busy": True}


class InsteonManager:
    def __init__(self, config: AppConfig,
                 stream_factory: Callable[[], IOStream] | None = None,
                 clock: Callable[[], float] | None = None,
                 config_path: str | None = None) -> None:
        self.config = config
        self.config_path = config_path
        self.eventbus = EventBus()
        self.eventlog = EventLog(clock=clock)
        self.eventlog.on_entry = lambda e: self.eventbus.publish(
            {"type": "log", "entry": e.as_dict()})
        self.devices: dict[str, Device] = {}
        self.modem: Modem | None = None
        self.conn: HubConnection | None = None
        self._stream_factory = stream_factory
        self.hub_access = HubAccess()  # one operation on the hub at a time
        self._poll_depth = 0        # nested _fast_poll count (reentrancy guard)
        self._poll_base: int = 0    # true configured poll rate, captured on outermost entry
        self._build_devices()
        self.scenes: list[Scene] = self._load_scenes()
        # user names for network scenes, keyed "<controller address>|<group>"
        self.scene_names: dict[str, str] = self._load_scene_names()
        # offline working copy of every device's links + the last-read baseline
        self.working: dict[str, list[LogicalLink]] = {}
        self.baseline: dict[str, list[LogicalLink]] = {}
        self.read_status: dict[str, bool] = {}  # name -> last read was complete
        self.raw_dbs: dict[str, DB] = {}  # accumulated raw ALDB records per device
        # name -> record count from the last COMPLETE read; drives the read
        # progress bar total + ETA and acts as a "did we get everything?" hint.
        self.expected_records: dict[str, int] = {}
        self._load_worktree()
        self._load_read_status()
        self._load_hints()
        self._load_raw_dbs()
        # SAFETY: on real hardware, block all ALDB writes until the user opts in.
        self.read_only: bool = config.hub.kind != "sim"

    def _guard_writable(self) -> None:
        if self.read_only:
            raise PermissionError(
                "safe mode is on — enable edits before changing device links")

    def _autosnapshot(self, dbs: dict[str, DB]) -> None:
        """Save the pre-change ALDB(s) so any write is reversible."""
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
        store.save_backup(self._backup_dir() / f"auto-{stamp}.yaml", dbs)

    def _build_devices(self) -> None:
        self.devices = {}
        self.modem = None
        for dc in self.config.devices:
            dev = registry.device_for_model(dc.model, dc.name, dc.address)
            self.devices[dc.name] = dev
            if isinstance(dev, Modem):
                self.modem = dev
        if self.modem is None:
            self.modem = Modem("modem", self.config.modem_address)
            self.devices.setdefault("modem", self.modem)

    def build_sim_factory(self) -> Callable[[], IOStream]:
        """A stream factory backed by an in-memory network mirroring config devices."""
        from ..protocol.address import InsteonAddress
        from ..transport.simhub import SimDevice, SimulatedHub

        addr = self.config.modem_address if self.config.modem_address != "00.00.00" \
            else "11.11.11"
        hub = SimulatedHub(addr)
        for dc in self.config.devices:
            if dc.model in ("2413U", "2448A7"):
                continue
            hub.add_device(SimDevice(InsteonAddress(dc.address)))
        return lambda: hub

    def _make_stream(self) -> IOStream:
        if self._stream_factory is not None:
            return self._stream_factory()
        hub = self.config.hub
        if hub.kind == "hub2014":
            from ..transport.hub2014 import Hub2014Stream
            return Hub2014Stream(hub.host, hub.port, hub.poll_ms, hub.user, hub.password)
        if hub.kind == "legacy":
            from ..transport.hub_legacy import LegacyHubStream
            return LegacyHubStream(hub.host, hub.port)
        raise ValueError(f"cannot build stream for hub kind {hub.kind!r}")

    # --- lifecycle -------------------------------------------------------
    async def connect(self) -> None:
        self.conn = HubConnection(self._make_stream())
        for dev in (self.modem, *self.devices.values()):
            if isinstance(dev, Modem):  # it can be another hub now
                dev.memory_top, dev.memory_misses = None, 0
        self.conn.add_listener(self.eventlog.record)  # inbound
        self.conn.on_send = self.eventlog.record       # outbound
        self.conn.add_listener(
            lambda m: self.eventbus.publish({"type": "msg", "name": m.name}))
        await self.conn.start()

    async def disconnect(self) -> None:
        if self.conn is not None:
            await self.conn.stop()
            self.conn = None

    @property
    def connected(self) -> bool:
        return self.conn is not None

    # --- lookups ---------------------------------------------------------
    def get_device(self, name: str) -> Device:
        try:
            return self.devices[name]
        except KeyError:
            raise KeyError(f"unknown device: {name}") from None

    def _require_conn(self) -> HubConnection:
        if self.conn is None:
            raise RuntimeError("not connected to hub")
        return self.conn

    # --- control ---------------------------------------------------------
    @hub_op("action")
    async def device_on(self, name: str, level: int = 0xFF) -> bool:
        async with self._fast_poll():
            return await control.turn_on(self._require_conn(), self.get_device(name), level)

    @hub_op("action")
    async def device_off(self, name: str) -> bool:
        async with self._fast_poll():
            return await control.turn_off(self._require_conn(), self.get_device(name))

    @hub_op("action")
    async def beep(self, name: str) -> dict:
        """Make a device chirp — audible confirmation / "find this device" (ported
        from insteon-terminal). Retried + ACK-checked under fast poll so a lossy
        keypad actually chirps. The modem has no speaker."""
        dev = self.get_device(name)
        if isinstance(dev, Modem):
            return {"name": name, "sent": False}
        conn = self._require_conn()
        sent = False
        async with self._fast_poll():
            for _ in range(3):
                if await conn.request(
                        dev.beep(), aldb_service._is_ack_of_direct, timeout=3.0) is not None:
                    sent = True
                    break
        return {"name": name, "sent": sent}

    @hub_op("poll", fallback=lambda self, name, *a, **k: _busy_setting(name, "on"))
    async def get_key_beep(self, name: str) -> dict:
        """Read whether the device chirps on key press (bit 5 of operating flags).
        Best-effort: ``on`` is None if the device didn't answer."""
        from ..devices.keypad import Keypad2487S
        from ..devices.light import Light
        dev = self.get_device(name)
        if not isinstance(dev, Light):
            return {"name": name, "supported": False, "on": None}
        sub = 0x01 if isinstance(dev, Keypad2487S) else 0x00
        async with self._fast_poll():
            reply = await self._require_conn().request(
                dev.get_op_flags1_msg(sub), aldb_service._is_ack_of_direct, timeout=3.0)
        on = None if reply is None else bool(reply.get_byte("command2") & Light.KEY_BEEP_BIT)
        return {"name": name, "supported": True, "on": on}

    @hub_op("action")
    async def set_key_beep(self, name: str, on: bool) -> dict:
        """Enable/disable beep-on-key-press on the device."""
        from ..devices.light import Light
        dev = self.get_device(name)
        if not isinstance(dev, Light):
            return {"name": name, "supported": False, "ok": False}
        async with self._fast_poll():
            ack = await self._require_conn().request(
                dev.set_key_beep_msg(on), aldb_service._is_ack_of_direct, timeout=3.0)
        return {"name": name, "on": on, "ok": ack is not None}

    @hub_op("poll", fallback=lambda self, name, *a, **k: _busy_setting(name, "level"))
    async def get_led_brightness(self, name: str, timeout: float = 3.0) -> dict:
        """Read the status-LED / keypad backlight brightness (0-127) with the
        "extended get". ``level`` is None if the device didn't answer."""
        from ..devices.light import Light
        dev = self.get_device(name)
        if not isinstance(dev, Light):
            return {"name": name, "supported": False, "level": None}
        target = str(dev.address).upper()

        def is_reply(m) -> bool:
            return (m.get_command_number() == 0x51
                    and str(m.get_address("fromAddress")).upper() == target
                    and Light.parse_ext_status(m) is not None)

        level = raw = None
        async with self._fast_poll():
            for _ in range(3):
                reply = await self._require_conn().request(
                    dev.get_ext_status_msg(), is_reply, timeout=timeout)
                if reply is not None:
                    status = Light.parse_ext_status(reply)
                    level, raw = status["led_brightness"], status["raw"]
                    break
        logger.debug("extended get {}: {}", name, raw)
        return {"name": name, "supported": True, "level": level, "raw": raw,
                "min": Light.LED_MIN, "max": Light.LED_MAX}

    @hub_op("action")
    async def set_led_brightness(self, name: str, level: int, timeout: float = 3.0) -> dict:
        """Set the status-LED / keypad backlight brightness (0-127). Retried; ``ok``
        means the device acknowledged it."""
        from ..devices.light import Light
        dev = self.get_device(name)
        if not isinstance(dev, Light):
            return {"name": name, "supported": False, "ok": False}
        if not Light.LED_MIN <= level <= Light.LED_MAX:
            raise ValueError(f"LED brightness must be {Light.LED_MIN}-{Light.LED_MAX}")
        target = str(dev.address).upper()

        def is_ack(m) -> bool:
            return (m.get_command_number() == 0x50 and m.is_ack_of_direct()
                    and str(m.get_address("fromAddress")).upper() == target
                    and m.get_byte("command1") == 0x2E)

        ok = False
        async with self._fast_poll():
            for _ in range(3):
                if await self._require_conn().request(
                        dev.set_led_brightness_msg(level), is_ack, timeout=timeout) is not None:
                    ok = True
                    break
        logger.info("LED brightness {} -> {}: {}", name, level, "ok" if ok else "no ack")
        return {"name": name, "level": level, "ok": ok}

    @hub_op("action")
    async def start_linking(self, group: int = 1, mode: str = "controller") -> dict:
        """Put the hub/modem into all-linking mode. Then press the SET button on the
        device to (re)create a link — the reliable way to link an i2CS device that
        won't accept remote commands. ``mode``: controller (hub controls device),
        responder (hub responds to device), or auto (device's SET button decides)."""
        if self.modem is None:
            return {"ok": False, "error": "no modem configured"}
        builder = {
            "controller": self.modem.link_as_controller_msg,
            "responder": self.modem.link_as_responder_msg,
            "auto": self.modem.link_as_either_msg,
        }.get(mode, self.modem.link_as_controller_msg)
        async with self._fast_poll():
            reply = await self._require_conn().request(
                builder(group), lambda m: m.get_command_number() == 0x64, timeout=5.0)
        ok = reply is not None and reply.get_byte("ACK/NACK") == 0x06
        return {"ok": ok, "group": group, "mode": mode}

    @hub_op("long")
    async def remote_link(self, name: str, group: int = 1, reply_timeout: float = 8.0,
                          link_timeout: float = 25.0) -> dict:
        """Try to link a device to the hub WITHOUT its set button.

        The hub enters all-linking mode as controller, then the extended "enter
        linking mode" command (0x09, cmd2 = group) asks the device to act as if its
        set button were pressed. i2CS devices accept 0x09 only from a sender already
        in their link database and otherwise NAK it with reason 0xFF. Reports the
        device's reply (ack / nak + code / none) and whether the link completed
        (0x53). Always leaves the hub out of linking mode.
        """
        self._guard_writable()
        dev = self.get_device(name)
        result: dict = {"name": name, "group": group, "hub_linking": False,
                        "reply": None, "nak_code": None, "linked": False}
        if self.modem is None:
            return {**result, "error": "no modem configured"}
        conn = self._require_conn()
        loop = asyncio.get_event_loop()
        reply_fut: asyncio.Future = loop.create_future()
        done_fut: asyncio.Future = loop.create_future()
        target = str(dev.address).upper()

        def listener(m) -> None:
            n = m.get_command_number()
            if (n == 0x50 and not reply_fut.done()
                    and str(m.get_address("fromAddress")).upper() == target
                    and m.get_byte("command1") == 0x09):
                reply_fut.set_result(m)
            elif n == 0x53 and not done_fut.done():
                done_fut.set_result(m)

        conn.add_listener(listener)
        try:
            async with self._fast_poll():
                start = await self.start_linking(group, "controller")
                result["hub_linking"] = bool(start.get("ok"))
                if not result["hub_linking"]:
                    return result
                await conn.send(dev.enter_linking_mode_ext_msg(group))
                try:
                    rep = await asyncio.wait_for(reply_fut, reply_timeout)
                except TimeoutError:
                    rep = None
                if rep is None:
                    result["reply"] = "none"
                elif rep.is_nack_of_direct():
                    result["reply"] = "nak"
                    result["nak_code"] = f"{rep.get_byte('command2'):02X}"
                else:
                    result["reply"] = "ack"
                    try:
                        await asyncio.wait_for(done_fut, link_timeout)
                        result["linked"] = True
                    except TimeoutError:
                        pass
        finally:
            conn.remove_listener(listener)
            if not result["linked"]:
                with contextlib.suppress(Exception):
                    await self.cancel_linking()
        logger.info("remote link {}: {}", name, result)
        return result

    @hub_op("action")
    async def cancel_linking(self) -> dict:
        """Take the hub/modem back out of all-linking mode."""
        if self.modem is None:
            return {"ok": False, "error": "no modem configured"}
        async with self._fast_poll():
            reply = await self._require_conn().request(
                self.modem.cancel_all_linking_msg(),
                lambda m: m.get_command_number() == 0x65, timeout=5.0)
        return {"ok": reply is not None and reply.get_byte("ACK/NACK") == 0x06}

    @hub_op("poll")
    async def device_level(self, name: str) -> int | None:
        """Current on-level (0-255) of a light/switch/keypad, or None."""
        from ..devices.light import Light
        dev = self.get_device(name)
        if not isinstance(dev, Light):
            return None
        async with self._fast_poll():
            return await control.get_level(self._require_conn(), dev)

    @hub_op("action")
    async def scene_on(self, group: int) -> bool:
        return await control.scene_on(self._require_conn(), self.modem, group)

    @hub_op("action")
    async def scene_off(self, group: int) -> bool:
        return await control.scene_off(self._require_conn(), self.modem, group)

    # --- ALDB ------------------------------------------------------------
    async def _read_modem(self, modem: Modem) -> DB:
        """The hub's own links, read until two reads agree: a single one can be wrong."""
        async with self._fast_poll():
            return await aldb_service.read_modem_db_stable(self._require_conn(), modem)

    @hub_op("long")
    async def read_aldb(self, name: str) -> DB:
        dev = self.get_device(name)
        conn = self._require_conn()
        if isinstance(dev, Modem):
            return await self._read_modem(dev)
        return await aldb_service.read_device_db(conn, dev)

    async def _read_before_adding(self, dev: Device) -> None:
        """Read a remote device's whole list, or raise. A new link goes where the list
        ends, and after an incomplete read that place can hold a real link."""
        if isinstance(dev, Modem):
            return  # adds by itself, wherever it has room
        _, complete = await aldb_service.read_device_db_streaming(self._require_conn(), dev)
        if not complete:
            raise IncompleteRead(f"no link added: the read of {dev.name} was incomplete, "
                                 "try again")

    async def _add_side(self, dev: Device, other: Device, group: int,
                        controller: bool, data) -> int:
        conn = self._require_conn()
        if isinstance(dev, Modem):
            # a garbled read would mis-count the deletes plan_write sends
            dev.db = await self._read_modem(dev)
            self._autosnapshot({dev.name: dev.db})
            msg = (dev.add_controller_msg(other.address, group) if controller
                   else dev.add_responder_msg(other.address, group, data))
            return await aldb_service.apply_modem_msgs(conn, [msg])
        ops = (dev.plan_add_controller(other.address, group, data) if controller
               else dev.plan_add_responder(other.address, group, data))
        if ops:
            self._autosnapshot({dev.name: dev.db})
        return await aldb_service.apply_device_plan(conn, dev, ops)

    async def _remove_side(self, dev: Device, other: Device, group: int,
                           controller: bool) -> int:
        conn = self._require_conn()
        if isinstance(dev, Modem):
            dev.db = await self._read_modem(dev)
            msgs = dev.plan_remove_device(other.address)
            if msgs:
                self._autosnapshot({dev.name: dev.db})
            return await aldb_service.apply_modem_msgs(conn, msgs)
        await aldb_service.read_device_db(conn, dev)
        ops = (dev.plan_remove_controller(other.address, group) if controller
               else dev.plan_remove_responder(other.address, group))
        if ops:
            self._autosnapshot({dev.name: dev.db})
        return await aldb_service.apply_device_plan(conn, dev, ops)

    @hub_op("long")
    async def link(self, controller: str, responder: str, group: int,
                   controller_data=None, responder_data=None) -> dict:
        self._guard_writable()
        ctrl = self.get_device(controller)
        resp = self.get_device(responder)
        for dev in (ctrl, resp):  # both, before writing to either
            await self._read_before_adding(dev)
        c = await self._add_side(ctrl, resp, group, True, controller_data)
        r = await self._add_side(resp, ctrl, group, False, responder_data)
        return {"controller_writes": c, "responder_writes": r}

    @hub_op("long")
    async def set_link_level(self, responder: str, controller_address: str, group: int,
                             level: int, ramp: int = 28, button: int = 1) -> int:
        """Change the on-level/ramp of an existing responder record (no relink)."""
        self._guard_writable()
        dev = self.get_device(responder)
        conn = self._require_conn()
        await aldb_service.read_device_db(conn, dev)
        ops = dev.plan_set_onlevel_responder(controller_address, group, level, ramp, button)
        if ops:
            self._autosnapshot({dev.name: dev.db})
        return await aldb_service.apply_device_plan(conn, dev, ops)

    @hub_op("long")
    async def remove_device_links(self, device: str, address: str) -> int:
        """Remove EVERY record for an address from a device's ALDB (both
        directions, all groups). Only touches ``device``'s own database, so it
        works for dead/removed devices too."""
        self._guard_writable()
        dev = self.get_device(device)
        conn = self._require_conn()
        if isinstance(dev, Modem):
            dev.db = await self._read_modem(dev)
            msgs = dev.plan_remove_device(address)
            if msgs:
                self._autosnapshot({dev.name: dev.db})
            return await aldb_service.apply_modem_msgs(conn, msgs)
        await aldb_service.read_device_db(conn, dev)
        ops = dev.plan_remove_device(address)
        if ops:
            self._autosnapshot({dev.name: dev.db})
        return await aldb_service.apply_device_plan(conn, dev, ops)

    @hub_op("long")
    async def unlink(self, controller: str, responder: str, group: int) -> dict:
        self._guard_writable()
        ctrl = self.get_device(controller)
        resp = self.get_device(responder)
        c = await self._remove_side(ctrl, resp, group, True)
        r = await self._remove_side(resp, ctrl, group, False)
        return {"controller_removes": c, "responder_removes": r}

    @hub_op("long")
    async def remove_link_record(self, device: str, address: str, group: int,
                                 is_controller: bool) -> int:
        """Remove ONE record from a device's ALDB, keyed by address.

        Works even when the other end no longer exists (e.g. a dead old hub):
        we only touch ``device``'s own database.
        """
        self._guard_writable()
        dev = self.get_device(device)
        conn = self._require_conn()
        if isinstance(dev, Modem):
            dev.db = await self._read_modem(dev)
            msgs = [dev.delete_first_record_msg(address, group)]
            self._autosnapshot({dev.name: dev.db})
            return await aldb_service.apply_modem_msgs(conn, msgs)
        await aldb_service.read_device_db(conn, dev)
        ops = (dev.plan_remove_controller(address, group) if is_controller
               else dev.plan_remove_responder(address, group))
        if ops:
            self._autosnapshot({dev.name: dev.db})
        return await aldb_service.apply_device_plan(conn, dev, ops)

    # --- discovery -------------------------------------------------------
    @hub_op("long")
    async def discover(self) -> list[dict]:
        known = {str(d.address): name for name, d in self.devices.items()}
        async with self._fast_poll():
            return await discovery.discover(self._require_conn(), self.modem, known)

    @hub_op("long")
    async def autodiscover(self) -> dict:
        """Walk the hub DB, identify each unknown device's type via the product
        catalog, and create a card for it (auto-named ``Unknown N``). Read-only
        against the hardware."""
        from ..devices import catalog
        from ..devices.base import Device
        conn = self._require_conn()
        db = await self._read_modem(self.modem)
        candidates = sorted({str(r.addr) for r in db.get_active_records_as_array()})
        existing = {str(d.address).upper() for d in self.config.devices}
        logger.info("autodiscover: modem DB has {} record(s), {} distinct address(es); "
                    "{} already configured", db.get_number_of_records(), len(candidates),
                    len(existing))
        added = []
        for addr in candidates:
            if addr == "00.00.00" or addr.upper() in existing:
                continue
            logger.debug("autodiscover: probing {}", addr)
            info = await discovery.identify(conn, Device("probe", addr), timeout=3.0)
            if info is not None:
                prod = catalog.identify(info.dev_cat, info.sub_cat)
            else:
                prod = catalog.Product("", "Unknown (no reply)", catalog.UNKNOWN)
            model = catalog.functional_model(prod)
            self.upsert_device("", addr, model, product=prod.model or None,
                               description=prod.description)
            existing.add(addr.upper())
            added.append({"address": addr, "model": model, "product": prod.model,
                          "description": prod.description, "identified": info is not None})
        logger.info("autodiscover: added {} new device(s)", len(added))
        return {"added": added}

    # --- backup / restore ------------------------------------------------
    def _backup_dir(self) -> Path:
        p = Path(self.config.data_dir) / "backups"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @hub_op("long")
    async def snapshot(self) -> dict[str, DB]:
        """Read the modem ALDB fresh; include each device's last-read ALDB."""
        dbs: dict[str, DB] = {}
        if self.modem is not None:
            dbs[self.modem.name] = await self._read_modem(self.modem)
        for name, dev in self.devices.items():
            if dev is self.modem:
                continue
            dbs[name] = dev.db
        return dbs

    @hub_op("long")
    async def create_backup(self, stamp: str) -> str:
        dbs = await self.snapshot()
        name = f"backup-{stamp}.yaml"
        store.save_backup(self._backup_dir() / name, dbs)
        return name

    def list_backups(self) -> list[str]:
        return sorted(f.name for f in self._backup_dir().glob("*.yaml"))

    @hub_op("long")
    async def restore_modem(self, filename: str) -> int:
        """Rebuild the modem all-link DB from a backup (adds missing records).

        ``filename`` comes from the URL: only a plain file name inside the backups
        folder is accepted (FileNotFoundError otherwise -> 404)."""
        self._guard_writable()
        base = os.path.realpath(self._backup_dir())
        path = os.path.realpath(os.path.join(base, filename))
        if not path.startswith(base + os.sep) or not os.path.isfile(path):
            raise FileNotFoundError(f"no backup named {filename!r}")
        dbs = store.load_backup(path)
        modem_db = dbs.get(self.modem.name)
        if modem_db is None:
            return 0
        conn = self._require_conn()
        self.modem.db = await self._read_modem(self.modem)  # snapshot current first
        self._autosnapshot({self.modem.name: self.modem.db})
        msgs = self.modem.plan_restore(modem_db)
        return await aldb_service.apply_modem_msgs(conn, msgs)

    # --- config (editable from the UI, persisted to YAML) ----------------
    @staticmethod
    def _redact_hub(hub: dict) -> dict:
        """The hub password never leaves the server: report only whether one is set."""
        out = dict(hub)
        out["password_set"] = bool(out.pop("password", None))
        return out

    def config_dict(self) -> dict:
        """The config as the API shows it: everything except secrets."""
        data = self.config.model_dump()
        data["hub"] = self._redact_hub(data["hub"])
        return data

    def save_config(self) -> None:
        if self.config_path:
            self.config.to_yaml(self.config_path)

    @hub_op("long")
    async def reconnect(self) -> None:
        if self.connected:
            await self.disconnect()
        await self.connect()

    async def update_hub(self, **fields) -> dict:
        """Update hub connection settings, persist to YAML, and reconnect.

        Switching kind to/from ``sim`` also swaps the transport so the change
        actually takes effect on a running server (the sim is no longer sticky).
        """
        # None or "" = keep the current value (the UI never receives the stored
        # password, so a blank field means "unchanged", not "clear it")
        hub = self.config.hub.model_copy(update={k: v for k, v in fields.items()
                                                 if v is not None and v != ""})
        self.config.hub = hub
        self.save_config()
        self._stream_factory = self.build_sim_factory() if hub.kind == "sim" else None
        # re-arm safe mode when moving onto real hardware
        self.read_only = hub.kind != "sim"
        with contextlib.suppress(Exception):
            await self.reconnect()
        return self._redact_hub(hub.model_dump())

    @hub_op("long")
    async def detect_modem_address(self) -> str | None:
        """Query the hub's PLM address (GetIMInfo) and store it as modem_address."""
        from ..protocol.address import InsteonAddress
        conn = self._require_conn()
        reply = await conn.request(self.modem.get_im_info_msg(),
                                   lambda m: m.get_command_number() == 0x60)
        if reply is None:
            return None
        addr = str(reply.get_address("IMAddress"))
        self.config.modem_address = addr
        self.modem.address = InsteonAddress(addr)
        for dc in self.config.devices:
            if dc.model in ("2413U", "2448A7"):
                dc.address = addr
        self.save_config()
        return addr

    # --- device inventory (editable from the UI, persisted to YAML) ------
    def _resync_sim(self) -> None:
        if self.config.hub.kind == "sim":
            self._stream_factory = self.build_sim_factory()

    def _next_unknown_name(self) -> str:
        n = 1
        names = {d.name for d in self.config.devices}
        while f"Unknown {n}" in names:
            n += 1
        return f"Unknown {n}"

    def upsert_device(self, name: str, address: str, model: str,
                      product: str | None = None, description: str | None = None) -> None:
        name = (name or "").strip() or self._next_unknown_name()
        self.config.devices = [d for d in self.config.devices if d.name != name]
        self.config.devices.append(DeviceConfig(
            name=name, address=address, model=model,
            product=product, description=description))
        self._build_devices()
        self._resync_sim()
        self.save_config()

    def rename_device(self, old: str, new: str) -> None:
        new = new.strip()
        if not new:
            return
        for dc in self.config.devices:
            if dc.name == old:
                dc.name = new
        for scene in self.scenes:
            for member in scene.members:
                if member.device == old:
                    member.device = new
        self._build_devices()
        self._resync_sim()
        self.save_config()
        store.save_scenes(self._scenes_path(), self.scenes)

    def remove_device(self, name: str) -> None:
        self.config.devices = [d for d in self.config.devices if d.name != name]
        self._build_devices()
        self._resync_sim()
        self.save_config()

    @hub_op("long")
    async def sync_devices(self, timeout: float = 3.0) -> dict:
        """Re-identify every configured device and prune the missing ones.

        For each device we run getId: a reply confirms it exists AND gives its
        type, so we refresh model/product/description from the catalog. If getId
        is silent we fall back to a ping — a reply keeps it (type unchanged), no
        reply removes it. Read-only against the hardware; the modem is kept.
        """
        from ..devices import catalog
        conn = self._require_conn()
        removed, kept, updated = [], [], []
        for dc in list(self.config.devices):
            if dc.model in ("2413U", "2448A7"):
                kept.append(dc.name)
                continue
            dev = self.get_device(dc.name)
            info = await discovery.identify(conn, dev, timeout)
            if info is not None:
                prod = catalog.identify(info.dev_cat, info.sub_cat)
                model = catalog.functional_model(prod)
                product, desc = prod.model or None, prod.description
                if (dc.model, dc.product, dc.description) != (model, product, desc):
                    dc.model, dc.product, dc.description = model, product, desc
                    updated.append(dc.name)
                kept.append(dc.name)
                continue
            # 0x50 only — a 0x5C failure report would mean the ping went
            # unanswered, i.e. the device is absent, not present.
            reply = await conn.request(
                dev.ping_msg(),
                lambda m, addr=dev.address: (m.get_command_number() == 0x50
                                             and m.get_addr("fromAddress") == addr),
                timeout)
            (kept if reply is not None else removed).append(dc.name)
        self.config.devices = [d for d in self.config.devices if d.name not in removed]
        self._build_devices()
        self._resync_sim()
        self.save_config()
        return {"removed": removed, "kept": kept, "updated": updated}

    # --- scenes ----------------------------------------------------------
    def _scenes_path(self) -> Path:
        p = Path(self.config.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p / "scenes.yaml"

    def _load_scenes(self) -> list[Scene]:
        path = self._scenes_path()
        return store.load_scenes(path) if path.exists() else []

    def _scene_names_path(self) -> Path:
        p = Path(self.config.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p / "scene_names.yaml"

    def _load_scene_names(self) -> dict[str, str]:
        path = self._scene_names_path()
        if not path.exists():
            return {}
        raw = yaml.safe_load(path.read_text()) or {}
        return {str(k): str(v) for k, v in raw.items()}

    def set_scene_name(self, key: str, name: str) -> None:
        """Name a network scene (controller address + group); empty name clears it."""
        name = name.strip()
        if name:
            self.scene_names[key] = name
        else:
            self.scene_names.pop(key, None)
        self._scene_names_path().write_text(yaml.safe_dump(self.scene_names, sort_keys=True))

    def list_scenes(self) -> list[Scene]:
        return self.scenes

    def save_scene(self, scene: Scene) -> None:
        self.scenes = [s for s in self.scenes if s.name != scene.name]
        self.scenes.append(scene)
        store.save_scenes(self._scenes_path(), self.scenes)

    def delete_scene(self, name: str) -> None:
        self.scenes = [s for s in self.scenes if s.name != name]
        store.save_scenes(self._scenes_path(), self.scenes)

    @hub_op("long")
    async def apply_scene(self, name: str) -> dict:
        """Wire a scene up: modem controls the group, each member responds."""
        self._guard_writable()
        scene = next((s for s in self.scenes if s.name == name), None)
        if scene is None:
            raise KeyError(f"unknown scene: {name}")
        results = []
        # the modem always controls the scene group (so the app can trigger it)
        for member in scene.members:
            res = await self.link(self.modem.name, member.device, scene.group,
                                  responder_data=member.data)
            results.append({"device": member.device, **res})
        # optionally bind the scene to a keypad button (button press triggers it)
        if scene.keypad and scene.keypad in self.devices:
            for member in scene.members:
                await self.link(scene.keypad, member.device, scene.button,
                                controller_data=[0, 0, scene.button],
                                responder_data=member.data)
        return {"scene": name, "group": scene.group,
                "keypad": scene.keypad, "button": scene.button, "members": results}

    # --- offline working copy (read all -> edit -> diff -> write all) -----
    def _wt_path(self, which: str) -> Path:
        p = Path(self.config.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p / f"aldb_{which}.yaml"

    def _load_worktree(self) -> None:
        for which in ("working", "baseline"):
            path = self._wt_path(which)
            data: dict[str, list[LogicalLink]] = {}
            if path.exists():
                raw = yaml.safe_load(path.read_text()) or {}
                data = {name: [LogicalLink.from_dict(d) for d in links]
                        for name, links in raw.items()}
            setattr(self, which, data)

    def _save_worktree(self) -> None:
        for which in ("working", "baseline"):
            obj = {name: [link.to_dict() for link in links]
                   for name, links in getattr(self, which).items()}
            self._wt_path(which).write_text(yaml.safe_dump(obj, sort_keys=False))
        # persisted so an incomplete/refused read stays "incomplete" across restarts
        # (otherwise it reads back as a complete, empty link database)
        self._read_status_path().write_text(yaml.safe_dump(self.read_status, sort_keys=True))

    def _read_status_path(self) -> Path:
        p = Path(self.config.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p / "aldb_read_status.yaml"

    def _load_read_status(self) -> None:
        path = self._read_status_path()
        if path.exists():
            raw = yaml.safe_load(path.read_text()) or {}
            self.read_status = {str(k): bool(v) for k, v in raw.items()}

    def _hints_path(self) -> Path:
        p = Path(self.config.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p / "aldb_hints.yaml"

    def _load_hints(self) -> None:
        path = self._hints_path()
        if path.exists():
            raw = yaml.safe_load(path.read_text()) or {}
            self.expected_records = {k: int(v) for k, v in raw.items()}

    def _save_hints(self) -> None:
        self._hints_path().write_text(yaml.safe_dump(self.expected_records, sort_keys=True))

    def _raw_path(self) -> Path:
        p = Path(self.config.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p / "aldb_raw.yaml"

    def _load_raw_dbs(self) -> None:
        """Load the persisted raw ALDBs (records WITH offsets). These survive
        restarts so a write can plan against real offsets without a slow re-read."""
        path = self._raw_path()
        if path.exists():
            self.raw_dbs = store.load_backup(path)

    def _save_raw_dbs(self) -> None:
        store.save_backup(self._raw_path(), self.raw_dbs)

    def _publish_read_progress(self, current: int, total: int, device: str | None,
                               start: float, *, done: bool = False) -> None:
        """Publish fine-grained read progress (per ALDB record). ``total`` is the
        expected record count; it's bumped if a device turns out larger so the bar
        never exceeds 100%."""
        total = max(total, current, 1)
        elapsed = time.monotonic() - start
        eta = (elapsed / current * (total - current)) if current > 0 and not done else None
        self.eventbus.publish({
            "type": "progress", "op": "read", "current": current, "total": total,
            "device": device, "elapsed": round(elapsed, 1),
            "eta": round(eta, 1) if eta is not None else None, "done": done,
        })

    @staticmethod
    def _copy_links(links: list[LogicalLink]) -> list[LogicalLink]:
        return [LogicalLink(link.addr, link.group, link.controller, list(link.data))
                for link in links]

    @contextlib.asynccontextmanager
    async def _fast_poll(self, ms: int = 75):
        """Temporarily poll the hub much faster so streamed ALDB records aren't lost
        to buffer wrap-around; restore the configured rate afterwards.

        REENTRANT/CONCURRENCY-SAFE: several reads can overlap (e.g. a per-node key-beep
        read while an ALDB read runs). A naive save/restore corrupts the "original"
        rate when calls overlap and leaves polling stuck fast, flooding the hub. We
        track nesting depth and capture the TRUE base rate only on the outermost
        entry, restoring it only when the last overlapping user exits."""
        stream = getattr(self.conn, "stream", None) if self.conn else None
        if stream is None or getattr(stream, "poll_ms", None) is None:
            yield
            return
        if self._poll_depth == 0:
            self._poll_base = stream.poll_ms
        self._poll_depth += 1
        stream.poll_ms = ms
        try:
            yield
        finally:
            self._poll_depth -= 1
            if self._poll_depth <= 0:
                self._poll_depth = 0
                stream.poll_ms = self._poll_base

    def _publish_progress(self, op: str, current: int, total: int,
                          device: str | None, start: float) -> None:
        elapsed = time.monotonic() - start
        eta = (elapsed / current * (total - current)) if current > 0 else None
        self.eventbus.publish({
            "type": "progress", "op": op, "current": current, "total": total,
            "device": device, "elapsed": round(elapsed, 1),
            "eta": round(eta, 1) if eta is not None else None,
            "done": current >= total,
        })

    async def _read_one(self, name: str, on_record=None) -> dict:
        """Read a device's ALDB and accumulate it into the persistent picture.

        Uses the patient streaming reader (see docs/aldb_read_design.md): it re-kicks
        the dump on silence and stops on the stop record, so a large slow keypad
        reads to completion instead of hanging up early. An incomplete list is continued
        from its saved records (seed). A complete one is read from scratch, or changes
        made elsewhere would never show, and is only replaced by another complete one.
        ``on_record(count, offset, is_stop)`` fires per new record for progress."""
        conn = self._require_conn()
        dev = self.devices[name]
        try:
            if isinstance(dev, Modem):
                db = await self._read_modem(dev)
                self.raw_dbs[name] = db
                complete = True
            else:
                prev = self.raw_dbs.get(name)
                saved = prev is not None and prev.is_sane()
                seed = ({r.offset: r for r in prev.get_records_as_array()}
                        if prev is not None and not saved else None)
                db, complete = await aldb_service.read_device_db_streaming(
                    conn, dev, seed=seed, on_record=on_record)
                if saved and not complete:  # keep the saved list and any edits to it
                    dev.db = prev
                    self.read_status[name] = False
                    return {"name": name, "links": len(self.working.get(name, [])),
                            "sane": False, "records": prev.get_number_of_records()}
                self.raw_dbs[name] = db  # with the records of an incomplete prior read
            if complete:  # remember the size for next time's progress + as a hint
                self.expected_records[name] = db.get_number_of_records()
                self._save_hints()
            self._save_raw_dbs()  # persist offsets so writes survive a restart
            links = worktree.links_from_db(db)
            self.working[name] = self._copy_links(links)
            self.baseline[name] = self._copy_links(links)
            self.read_status[name] = complete
            return {"name": name, "links": len(links), "sane": complete,
                    "records": db.get_number_of_records()}
        except Exception as e:
            self.read_status[name] = False
            return {"name": name, "links": len(self.working.get(name, [])),
                    "sane": False, "records": 0, "error": str(e)}

    @hub_op("long")
    async def read_all(self, only: list[str] | None = None) -> dict:
        """Download device + modem ALDBs into the working copy + baseline.

        Progress is fine-grained (per ALDB record) with a global bar + ETA, using
        each device's remembered record count where known (a generous default
        otherwise), so a long multi-device read stays lively.

        ``only`` restricts to a subset (e.g. re-reading just the incomplete ones).
        """
        names = only if only is not None else list(self.devices.keys())
        names = [n for n in names if n in self.devices]
        total_expected = sum(self.expected_records.get(n, 8) for n in names) or 1
        start = time.monotonic()
        done = 0
        results = []
        async with self._fast_poll():
            for name in names:
                def cb(count, offset, is_stop, _n=name, _base=done):
                    self._publish_read_progress(_base + count, total_expected, _n, start)
                res = await self._read_one(name, on_record=cb)
                results.append(res)
                done += res.get("records", 0)
        self._publish_read_progress(done, total_expected, None, start, done=True)
        self._save_worktree()
        return {"devices": results}

    @hub_op("long")
    async def read_device(self, name: str) -> dict:
        """Re-read one device to completion, accumulating into the working copy.
        Publishes per-record progress with an ETA from the device's known size."""
        self.get_device(name)
        start = time.monotonic()
        expected = self.expected_records.get(name, 8)
        async with self._fast_poll():
            def cb(count, offset, is_stop):
                self._publish_read_progress(count, expected, name, start)
            result = await self._read_one(name, on_record=cb)
        self._publish_read_progress(result.get("records", 0),
                                    result.get("records", 0) or 1, name, start, done=True)
        self._save_worktree()
        return result

    @hub_op("long")
    async def diagnose_device(self, name: str) -> dict:
        """Run a deep ALDB read diagnostic on one device, publishing live progress
        events (type='diagnose') so the UI can show activity instead of a blind
        spinner."""
        dev = self.get_device(name)

        def on_event(ev: dict) -> None:
            self.eventbus.publish({"type": "diagnose", "device": name, **ev})

        async with self._fast_poll():
            return await aldb_service.diagnose(
                self._require_conn(), dev, on_event=on_event)

    @staticmethod
    def _row_from_record(r: LinkRecord, source: str = "cache") -> dict:
        return {
            "offset": f"{r.offset:#06x}", "source": source, "type": r.type,
            "in_use": r.is_valid(), "controller": r.is_controller(),
            "high_water": r.is_high_water(), "group": r.group,
            "addr": str(r.addr), "data": list(r.data),
        }

    def aldb_rows(self, name: str) -> dict:
        """Raw ALDB slots for the interactive editor, from the last stored read —
        NO device read. ``loaded`` is False if we have no cached DB yet."""
        self.get_device(name)
        db = self.raw_dbs.get(name)
        if db is None:
            return {"device": name, "loaded": False, "complete": False,
                    "count": 0, "stop_offset": None, "rows": []}
        recs = db.get_records_as_array()  # sorted by offset, descending
        stop = next((r.offset for r in recs if not r.is_high_water()), None)
        return {
            "device": name, "loaded": True,
            "complete": db.is_sane() and self.read_status.get(name, True),
            "count": len(recs),
            "stop_offset": f"{stop:#06x}" if stop is not None else None,
            "rows": [self._row_from_record(r) for r in recs],
        }

    @hub_op("long")
    async def write_aldb_slots(self, name: str, slots: list[dict]) -> dict:
        """Write raw ALDB slot changes safely (interactive editor / compaction).

        Each slot is ``{offset, addr, group, type, data}``. ``order_slot_writes`` picks
        an order that is safe to stop in, and the first slot that isn't confirmed stops
        it: the rest is returned as failed, to be written again. Backs up first, refuses
        to run without a complete (sane) read, honours safe mode."""
        self._guard_writable()
        dev = self.get_device(name)
        conn = self._require_conn()
        db = self.raw_dbs.get(name)
        if db is None or not db.is_sane() or not self.read_status.get(name, True):
            raise IncompleteRead(
                "refusing to edit the ALDB: no complete (sane) read for this device — "
                "Read it fully first")
        self._autosnapshot({dev.name: db})
        names, recs = {}, []  # the offsets as the caller wrote them
        for s in slots:
            offset = int(s["offset"], 16) if isinstance(s["offset"], str) else int(s["offset"])
            names[offset] = s["offset"]
            recs.append(LinkRecord(offset, InsteonAddress(s["addr"]), int(s["type"]),
                                   int(s["group"]), [int(x) for x in s["data"]]))
        ordered = order_slot_writes(db, recs, self.config.modem_address)
        written, failed = 0, []
        start = time.monotonic()
        async with self._fast_poll():
            for i, rec in enumerate(ordered):
                if not failed and await aldb_service.apply_device_plan(
                        conn, dev, [rec], retries=5, timeout=3.0):
                    db.put_record(rec)
                    written += 1
                else:
                    failed.append(names[rec.offset])
                self._publish_progress("write", i + 1, len(ordered), name, start)
        self._publish_progress("write", len(ordered), len(ordered), None, start)
        if not failed:
            db.drop_below_end()
        dev.db = db
        self.raw_dbs[name] = db
        self._save_raw_dbs()
        return {"name": name, "written": written, "expected": len(slots), "failed": failed}

    def working_records(self, name: str) -> dict:
        records, removed = worktree.annotate(self.working.get(name, []),
                                             self.baseline.get(name, []))
        return {"device": name, "loaded": name in self.working,
                "complete": self.read_status.get(name, True),
                "pending": self.device_pending(name),
                "records": records,
                "removed": removed}

    def _name_for_addr(self, addr: str) -> str | None:
        for n, d in self.devices.items():
            if str(d.address).upper() == addr.upper():
                return n
        return None

    # --- offline edits (mutate the working copy only) --------------------
    def _offline_add(self, name: str, addr: str, group: int,
                     controller: bool, data) -> None:
        links = self.working.setdefault(name, [])
        key = LogicalLink(addr, group, controller, list(data)).key()
        for link in links:
            if link.key() == key:
                link.data = list(data)
                return
        links.append(LogicalLink(addr, group, controller, list(data)))

    def edit_link(self, controller: str, responder: str, group: int,
                  controller_data=None, responder_data=None) -> None:
        caddr = str(self.get_device(controller).address)
        raddr = str(self.get_device(responder).address)
        # one controller record serves every button of the responder: leave its data alone
        if controller_data or not any(link.matches(raddr, group, True)
                                      for link in self.working.get(controller, [])):
            self._offline_add(controller, raddr, group, True, controller_data or [0, 0, group])
        self._offline_add(responder, caddr, group, False, responder_data or [255, 28, 1])
        audit.info("EDIT link {} -> {} g{}", controller, responder, group)
        self._save_worktree()

    def edit_upsert_record(self, name: str, addr: str, group: int, controller: bool,
                           data, original: tuple | None = None) -> None:
        """Add or change ONE record in a device's working copy (record-level edit).

        ``original`` is the record's current (addr, group, controller) key when
        editing; a different new key moves the record (remove + add). Moving onto a
        key another record already holds raises ``ValueError`` rather than merging.
        Without ``original`` an existing key is updated in place (upsert).
        """
        self.get_device(name)  # KeyError -> 404
        links = self.working.setdefault(name, [])
        new_key = LogicalLink(addr, group, controller, list(data)).key()
        if original is not None:
            # original = (addr, group, controller[, button]); a responder without a
            # button matches any button (older clients)
            o_addr, o_group, o_ctrl = original[0], original[1], original[2]
            o_button = original[3] if len(original) > 3 else None
            moving = [link for link in links if link.matches(o_addr, o_group, o_ctrl, o_button)]
            if not any(link.key() == new_key for link in moving):
                if any(link.key() == new_key for link in links):
                    what = "controller" if controller else f"responder (button {new_key[3]})"
                    raise ValueError(
                        f"{name} already has a {what} record for {addr.upper()} on group {group}")
                self.working[name] = [link for link in links if link not in moving[:1]]
        self._offline_add(name, addr.upper(), group, controller, list(data))
        audit.info("EDIT upsert {}: {} {} g{} data={} original={}", name,
                   "ctrl" if controller else "resp", addr.upper(), group, list(data), original)
        self._save_worktree()

    def edit_remove_record(self, name: str, addr: str, group: int, is_controller: bool,
                           button: int | None = None) -> None:
        """Remove a record; for responders only the given button's record (all buttons
        when ``button`` is None)."""
        self.working[name] = [link for link in self.working.get(name, [])
                              if not link.matches(addr, group, is_controller, button)]
        audit.info("EDIT remove {}: {} {} g{} button={}", name,
                   "ctrl" if is_controller else "resp", addr.upper(), group, button)
        self._save_worktree()

    def edit_remove_device(self, name: str, addr: str) -> None:
        self.working[name] = [link for link in self.working.get(name, [])
                              if link.addr.upper() != addr.upper()]
        audit.info("EDIT remove-device {}: every record for {}", name, addr.upper())
        self._save_worktree()

    def edit_level(self, name: str, addr: str, group: int,
                   level: int, ramp: int, button: int) -> None:
        for link in self.working.get(name, []):
            if link.matches(addr, group, False, button):
                link.data = [level, ramp, button]
        audit.info("EDIT level {}: {} g{} button={} -> {} ramp {}", name, addr.upper(), group,
                   button, level, ramp)
        self._save_worktree()

    def diff(self) -> list[dict]:
        entries = []
        for name in self.devices:
            ops = worktree.diff(self.working.get(name, []), self.baseline.get(name, []))
            for op in ops:
                link = op["link"]
                entries.append({
                    "device": name, "action": op["action"],
                    "controller": link.controller, "group": link.group,
                    "address": link.addr, "target": self._name_for_addr(link.addr),
                    "level": round(link.data[0] / 255 * 100),
                    "ramp": link.data[1], "button": link.data[2],
                    "old_level": round(op["old"].data[0] / 255 * 100) if op.get("old") else None,
                })
        return entries

    def revert_device(self, name: str) -> dict:
        """Discard one device's un-written edits, restoring its working copy to the
        last-read device state (the baseline). Local-only — allowed in safe mode."""
        self.get_device(name)
        discarded = self.device_pending(name)
        self.working[name] = self._copy_links(self.baseline.get(name, []))
        audit.info("EDIT revert {}: {} change(s) discarded", name, discarded)
        self._save_worktree()
        return {"name": name, "discarded": discarded, "pending": 0}

    def revert_all(self) -> dict:
        """Discard ALL un-written edits across every device, restoring each working
        copy to its last-read baseline. Local-only — allowed in safe mode."""
        discarded = len(self.diff())
        for name in self.devices:
            self.working[name] = self._copy_links(self.baseline.get(name, []))
        audit.info("EDIT revert-all: {} change(s) discarded", discarded)
        self._save_worktree()
        return {"discarded": discarded}

    @hub_op("long")
    async def write_all(self) -> dict:
        """Push the working-copy changes to the devices (diff-driven).

        Runs under _fast_poll so poke ACKs (and any offset re-read) don't stall at
        the slow idle poll rate. Progress is per pending change across all devices.
        """
        self._guard_writable()
        pending = {n: self.device_pending(n) for n in self.devices}
        names = [n for n in self.devices if pending[n]]
        grand_total = sum(pending[n] for n in names) or 1
        start = time.monotonic()
        done = 0
        summary = []
        failed = None

        async def write(name: str, on_progress) -> int:
            nonlocal failed
            try:
                return await self._write_device_links(name, on_progress)
            except aldb_service.ModemReadError as e:  # the other devices can still be written
                failed = e
                return 0

        async with self._fast_poll():
            for name in names:
                self._publish_progress("write", done, grand_total, name, start)
                n = await write(
                    name, on_progress=lambda i, _t, _b=done, _n=name:
                        self._publish_progress("write", _b + i, grand_total, _n, start))
                summary.append({"name": name, "writes": n, "expected": pending[name]})
                audit.info("WRITE {}: {}/{} applied, {} still pending", name, n, pending[name],
                           self.device_pending(name))
                done += pending[name]
        self._publish_progress("write", grand_total, grand_total, None, start)
        self._save_worktree()
        if failed is not None:
            others = [n for n in names if not isinstance(self.devices[n], Modem)]
            written = sum(not self.device_pending(n) for n in others)
            raise aldb_service.ModemReadError(
                f"{failed} ({written} of {len(others)} other devices were written)") from failed
        return {"devices": summary}

    @hub_op("long")
    async def write_device(self, name: str) -> dict:
        """Push just one device's pending changes to hardware (under _fast_poll,
        with per-record progress)."""
        self._guard_writable()
        self.get_device(name)
        expected = self.device_pending(name)
        start = time.monotonic()
        self._publish_progress("write", 0, max(expected, 1), name, start)
        try:
            async with self._fast_poll():
                n = await self._write_device_links(
                    name, on_progress=lambda i, _t: self._publish_progress(
                        "write", i, max(expected, 1), name, start))
        finally:  # the UI shows the progress until it is done
            self._publish_progress("write", max(expected, 1), max(expected, 1), None, start)
        audit.info("WRITE {}: {}/{} applied, {} still pending", name, n, expected,
                   self.device_pending(name))
        self._save_worktree()
        return {"name": name, "writes": n, "expected": expected}

    def device_pending(self, name: str) -> int:
        """How many un-written changes this device has."""
        return len(worktree.diff(self.working.get(name, []), self.baseline.get(name, [])))

    def _rebase(self, name: str, links: list[LogicalLink]) -> None:
        """The device holds ``links`` now: only the user's own changes stay pending."""
        self.working[name] = self._copy_links(worktree.rebase(
            self.working.get(name, []), self.baseline.get(name, []), links))
        self.baseline[name] = self._copy_links(links)

    async def _write_device_links(self, name: str, on_progress=None) -> int:
        dev = self.get_device(name)
        conn = self._require_conn()
        ops = worktree.diff(self.working.get(name, []), self.baseline.get(name, []))
        if not ops:
            return 0
        total = len(ops)
        written = 0
        if isinstance(dev, Modem):
            # a garbled read would mis-count the deletes plan_write sends
            dev.db = await self._read_modem(dev)
            self._autosnapshot({dev.name: dev.db})
            # diff against what the hub holds NOW, not the stored baseline (which may
            # be stale or from an earlier garbled read)
            self._rebase(name, worktree.links_from_db(dev.db))
            ops = worktree.diff(self.working[name], self.baseline[name])
            total = len(ops)
            # Planned as a whole: the modem's delete can't target a role (see
            # Modem.plan_write), so ops on one (address, group) can't run one by one.
            msgs = dev.plan_write(
                [(op["action"], op["link"].addr, op["link"].group, op["link"].controller,
                  op["link"].data) for op in ops],
                [(w.addr, w.group, w.controller, w.data) for w in self.working.get(name, [])])
            for i, msg in enumerate(msgs):
                await aldb_service.apply_modem_msgs(conn, [msg])
                if on_progress:
                    on_progress(round((i + 1) * total / len(msgs)), total)
            # Re-read the modem so the baseline reflects its ACTUAL state, not an
            # optimistic copy of the working set; what still differs stays pending,
            # and only the changes that really landed count as written.
            dev.db = await self._read_modem(dev)
            self.raw_dbs[name] = dev.db
            self.baseline[name] = self._copy_links(worktree.links_from_db(dev.db))
            self._save_raw_dbs()
            remaining = worktree.diff(self.working.get(name, []), self.baseline[name])
            return max(0, total - len(remaining))
        # Remote device: writes need each record's real ALDB offset. Reuse the last
        # complete read (persisted across restarts) so we DON'T re-read ~50s every
        # write; only read now if we have no sane copy, or if reading it again failed: a
        # slot can hold another link by now. (Caller runs us under _fast_poll, so any
        # read here polls fast and actually completes.)
        prev = self.raw_dbs.get(name)
        missed = []
        saved = prev is not None and prev.is_sane()
        if saved and self.read_status.get(name, True):
            dev.db = prev
        else:
            dev.db, self.read_status[name] = await aldb_service.read_device_db_streaming(
                conn, dev)
            if self.read_status[name] or not saved:
                self.raw_dbs[name] = dev.db
            if not self.read_status[name]:  # it says nothing about links it didn't get
                missed = worktree.missed(self.baseline.get(name, []),
                                         worktree.links_from_db(dev.db))
        before = {rec.offset: rec for rec in dev.db.get_records_as_array()}
        self._rebase(name, worktree.links_from_db(dev.db) + missed)
        ops = worktree.diff(self.working[name], self.baseline[name])
        total = len(ops)
        self._autosnapshot({dev.name: dev.db})
        for i, op in enumerate(ops):
            link, act = op["link"], op["action"]
            if act == "add" and not self.read_status.get(name, True):
                # It would go where the list we know ends. That can be a real link by now.
                logger.warning("ALDB {}: link to {} not added, the last read was incomplete",
                               name, link.addr)
                if on_progress:
                    on_progress(i + 1, total)
                continue
            if act == "add":
                plan = (dev.plan_add_controller(link.addr, link.group, link.data)
                        if link.controller
                        else dev.plan_add_responder(link.addr, link.group, link.data))
            elif act == "modify":
                plan = (dev.plan_set_controller_data(link.addr, link.group, link.data)
                        if link.controller
                        else dev.plan_set_onlevel_responder(
                            link.addr, link.group, link.data[0], link.data[1], link.data[2]))
            else:
                plan = (dev.plan_remove_controller(link.addr, link.group)
                        if link.controller
                        else dev.plan_remove_responder(link.addr, link.group, link.data[2]))
            # COMMIT only the records the device confirmed. A failed poke must NOT be
            # absorbed into dev.db/baseline — it has to stay pending so the user sees it
            # didn't apply and can retry. Short timeout + more retries: a poke ACK arrives
            # in ~1-2s at fast poll or is lost, so waiting 10s per miss just made writes
            # crawl; 3s x 5 finds failures fast AND gives a lossy keypad more chances in
            # the same budget.
            n = await aldb_service.apply_device_plan(conn, dev, plan, retries=5, timeout=3.0)
            for rec in plan[:n]:
                dev.db.put_record(rec)
            written += n
            if on_progress:
                on_progress(i + 1, total)
        if written:
            # Audible confirmation, like insteon-terminal: chirp the device once
            # after its records are updated. Fire-and-forget — never block/fail a
            # write on the beep.
            with contextlib.suppress(Exception):
                await conn.send(dev.beep())
        # Baseline = the device's real state now (last read + successfully-written
        # records). Anything that failed still differs from working and stays pending.
        self.baseline[name] = self._copy_links(worktree.links_from_db(dev.db) + missed)
        kept = self.raw_dbs[name]
        end = kept.find_stop_record_addresses()[1]
        for rec in dev.db.get_records_as_array():
            # written: also in a saved list that we kept, but behind its end mark it would
            # make the next read go on from that outdated list
            if rec != before.get(rec.offset) and rec.offset > end:
                kept.put_record(rec)
        self._save_raw_dbs()
        # changes, not records: an append is two, and would hide one that failed
        return max(0, total - self.device_pending(name))
