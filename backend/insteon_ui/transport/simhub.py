"""In-memory simulated Insteon hub for deterministic tests.

Implements :class:`IOStream`: bytes written to it are decoded as PLM commands and
answered with faithful reply/record frames, modelling a modem + a set of devices
each holding an ALDB. This lets the service/API layers be driven end-to-end with
no hardware. Not exhaustive — it covers the operations the app uses.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from ..protocol.address import InsteonAddress
from ..protocol.checksum import i1_checksum
from ..protocol.definitions import make_message
from ..protocol.message import Direction, Msg
from ..protocol.msg_reader import MsgReader
from .iostream import IOStream


@dataclass
class SimDevice:
    address: InsteonAddress
    dev_cat: int = 0x01
    sub_cat: int = 0x20
    firmware: int = 0x41
    hardware: int = 0x45
    level: int = 0
    top: int = 0x0FFF
    led_brightness: int = 0x40
    #: when False the device never answers the extended get (an unreachable keypad)
    answers_ext_get: bool = True
    #: when False the device leaves the checksum of its link records 0
    sends_checksum: bool = True
    #: offsets missing from every full dump; asked for alone, they do arrive
    lost_in_dump: set[int] = field(default_factory=set)
    #: seconds between the records of a full dump; a new request starts it over
    record_delay: float = 0
    # ALDB records as (offset, type, group, addr, [d1,d2,d3]); includes a stop record
    records: list[tuple] = field(default_factory=list)
    #: ALDB offsets whose writes get lost on the way: not stored and not confirmed
    lost_writes: set[int] = field(default_factory=set)

    def __post_init__(self) -> None:
        if not self.records:
            self.records = [(self.top, 0x00, 0x00, InsteonAddress("00.00.00"), [0, 0, 0])]

    def dump_order(self) -> list[tuple]:
        return sorted(self.records, key=lambda r: r[0], reverse=True)

    def set_record(self, offset, link_type, group, addr, data) -> None:
        self.records = [r for r in self.records if r[0] != offset]
        self.records.append((offset, link_type, group, InsteonAddress(addr), list(data)))


@dataclass
class _ModemRecord:
    addr: InsteonAddress
    group: int
    flags: int
    data: list[int]
    controller: bool


class SimulatedHub(IOStream):
    def __init__(self, modem_addr: str = "11.11.11") -> None:
        self.modem_addr = InsteonAddress(modem_addr)
        self.devices: dict[str, SimDevice] = {}
        self.modem_records: list[_ModemRecord] = []
        #: positions freed by deletes; like a real PLM, the next add reuses the
        #: lowest one, so a new record can sit BEFORE older ones with its address
        self._free_slots: list[int] = []
        #: a busy hub: the replies to this many writes are held back, and then
        #: delivered all at once with the reply to the write after them
        self.stalled_writes = 0
        self._held = bytearray()
        self._out = bytearray()
        self._reader = MsgReader(Direction.TO_MODEM)
        self._cursor = 0
        self._open = False
        self._data_ready = asyncio.Event()
        self._closed_evt = asyncio.Event()
        self._dumps: dict[str, asyncio.Task] = {}  # slow dumps under way, by address

    # --- test helpers ----------------------------------------------------
    def add_device(self, dev: SimDevice) -> SimDevice:
        self.devices[str(dev.address)] = dev
        return dev

    # --- IOStream --------------------------------------------------------
    @property
    def is_open(self) -> bool:
        return self._open

    async def open(self) -> None:
        self._open = True

    async def close(self) -> None:
        self._open = False
        for dump in self._dumps.values():
            dump.cancel()
        self._closed_evt.set()
        self._data_ready.set()

    async def read(self) -> bytes:
        while not self._out:
            if not self._open:
                return b""
            self._data_ready.clear()
            await self._data_ready.wait()
        data = bytes(self._out)
        self._out.clear()
        return data

    async def write(self, data: bytes) -> None:
        self._reader.add_data(data)
        while True:
            msg = self._reader.process_data()
            if msg is None:
                break
            self._handle(msg)
        if self.stalled_writes:
            self.stalled_writes -= 1

    # --- reply plumbing --------------------------------------------------
    def _emit(self, msg: Msg) -> None:
        self._held.extend(msg.data)
        if self.stalled_writes:
            return
        self._out.extend(self._held)
        self._held.clear()
        self._data_ready.set()

    def _emit_std_recv(self, from_addr, to_addr, flags, c1, c2) -> None:
        m = make_message("StandardMessageReceived")
        m.set_address("fromAddress", InsteonAddress(from_addr))
        m.set_address("toAddress", InsteonAddress(to_addr))
        m.set_byte("messageFlags", flags)
        m.set_byte("command1", c1)
        m.set_byte("command2", c2)
        self._emit(m)

    def _emit_aldb_record(self, dev: SimDevice, rec: tuple) -> None:
        offset, link_type, group, addr, data = rec
        m = make_message("ExtendedMessageReceived")
        m.set_address("fromAddress", dev.address)
        m.set_address("toAddress", self.modem_addr)
        m.set_byte("messageFlags", 0x10)
        m.set_byte("command1", 0x2F)
        m.set_byte("command2", 0x00)
        m.set_byte("userData3", (offset >> 8) & 0xFF)
        m.set_byte("userData4", offset & 0xFF)
        m.set_byte("userData6", link_type)
        m.set_byte("userData7", group)
        m.set_byte("userData8", addr.high)
        m.set_byte("userData9", addr.middle)
        m.set_byte("userData10", addr.low)
        m.set_byte("userData11", data[0])
        m.set_byte("userData12", data[1])
        m.set_byte("userData13", data[2])
        if dev.sends_checksum:
            m.set_byte("userData14", i1_checksum(0x2F, 0x00, m.get_bytes("userData1", 13)))
        self._emit(m)

    def _emit_modem_record(self, rec: _ModemRecord) -> None:
        m = make_message("ALLLinkRecordResponse")
        m.set_byte("RecordFlags", rec.flags)
        m.set_byte("ALLLinkGroup", rec.group)
        m.set_address("LinkAddr", rec.addr)
        m.set_byte("LinkData1", rec.data[0] & 0xFF)
        m.set_byte("LinkData2", rec.data[1] & 0xFF)
        m.set_byte("LinkData3", rec.data[2] & 0xFF)
        self._emit(m)

    # --- command dispatch ------------------------------------------------
    def _handle(self, msg: Msg) -> None:
        cmd = msg.get_command_number()
        handler = _DISPATCH.get(cmd)
        if handler is not None:
            handler(self, msg)

    def _h_get_im_info(self, msg: Msg) -> None:
        m = make_message("GetIMInfoReply")
        m.set_address("IMAddress", self.modem_addr)
        m.set_byte("DeviceCategory", 0x03)
        m.set_byte("DeviceSubCategory", 0x15)
        m.set_byte("FirmwareVersion", 0x9B)
        m.set_byte("ACK/NACK", 0x06)
        self._emit(m)

    def _h_get_im_config(self, msg: Msg) -> None:
        m = make_message("GetIMConfigReply")
        m.set_byte("IMConfigurationFlags", 0x00)
        m.set_byte("ACK/NACK", 0x06)
        self._emit(m)

    def _h_send_message(self, msg: Msg) -> None:
        ext = msg.is_extended()
        # 1) echo/ack of the send
        reply = make_message("SendExtendedMessageReply" if ext else "SendStandardMessageReply")
        reply.set_address("toAddress", msg.get_address("toAddress"))
        reply.set_byte("messageFlags", msg.get_byte("messageFlags"))
        reply.set_byte("command1", msg.get_byte("command1"))
        reply.set_byte("command2", msg.get_byte("command2"))
        if ext:
            for i in range(1, 15):
                reply.set_byte(f"userData{i}", msg.get_byte(f"userData{i}"))
        reply.set_byte("ACK/NACK", 0x06)
        self._emit(reply)

        # 2) device-side behaviour (skip all-link broadcasts)
        if (msg.get_byte("messageFlags") & 0xC0) == 0xC0:
            return
        to_addr = msg.get_address("toAddress")
        dev = self.devices.get(str(to_addr))
        if dev is None:
            return
        c1 = msg.get_byte("command1")
        c2 = msg.get_byte("command2")
        if not ext:
            self._device_std(dev, c1, c2)
        else:
            self._device_ext(dev, msg, c1)

    def _device_std(self, dev: SimDevice, c1: int, c2: int) -> None:
        if c1 == 0x10:  # getId -> broadcast id reply
            self._emit_std_recv(
                dev.address,
                InsteonAddress(dev.dev_cat, dev.sub_cat, dev.firmware),
                0x80, 0x01, dev.hardware)
            return
        if c1 == 0x19:  # status request -> ack carries the current on-level in command2
            self._emit_std_recv(dev.address, self.modem_addr, 0x20, c1, dev.level)
            return
        if c1 == 0x11:
            dev.level = c2
        elif c1 in (0x13, 0x14):
            dev.level = 0
        # ack of direct
        self._emit_std_recv(dev.address, self.modem_addr, 0x20, c1, c2)

    def _device_ext(self, dev: SimDevice, msg: Msg, c1: int) -> None:
        if c1 == 0x2F and msg.get_byte("userData2") == 0x02:  # poke write
            offset = (msg.get_byte("userData3") << 8) | msg.get_byte("userData4")
            if offset in dev.lost_writes:
                return
            dev.set_record(
                offset, msg.get_byte("userData6"), msg.get_byte("userData7"),
                InsteonAddress(msg.get_byte("userData8"), msg.get_byte("userData9"),
                               msg.get_byte("userData10")),
                [msg.get_byte("userData11"), msg.get_byte("userData12"),
                 msg.get_byte("userData13")])
            self._emit_std_recv(dev.address, self.modem_addr, 0x20, 0x2F, 0x00)
        elif c1 == 0x2F and msg.get_byte("userData5") == 0x01:  # read ONE record
            offset = (msg.get_byte("userData3") << 8) | msg.get_byte("userData4")
            rec = next((r for r in dev.records if r[0] == offset), None)
            if rec is not None:
                self._emit_aldb_record(dev, rec)
        elif c1 == 0x2F:  # full ALDB dump
            recs = [r for r in dev.dump_order() if r[0] not in dev.lost_in_dump]
            if dev.record_delay:
                if (running := self._dumps.get(str(dev.address))) is not None:
                    running.cancel()
                self._dumps[str(dev.address)] = asyncio.create_task(
                    self._dump_slowly(dev, recs))
            else:
                for rec in recs:
                    self._emit_aldb_record(dev, rec)
        elif c1 == 0x2E and msg.get_byte("userData2") == 0x07:  # set LED brightness
            dev.led_brightness = msg.get_byte("userData3")
            self._emit_std_recv(dev.address, self.modem_addr, 0x20, c1, 0x00)
        elif c1 == 0x2E and msg.get_byte("userData2") == 0x00:  # extended get
            if not dev.answers_ext_get:
                return
            self._emit_std_recv(dev.address, self.modem_addr, 0x20, c1, 0x00)
            m = make_message("ExtendedMessageReceived")
            m.set_address("fromAddress", dev.address)
            m.set_address("toAddress", self.modem_addr)
            m.set_byte("messageFlags", 0x10)
            m.set_byte("command1", 0x2E)
            m.set_byte("command2", 0x00)
            m.set_byte("userData1", msg.get_byte("userData1"))
            m.set_byte("userData2", 0x01)
            m.set_byte("userData7", 0x1C)
            m.set_byte("userData8", 0xFF)
            m.set_byte("userData9", dev.led_brightness)
            self._emit(m)
        else:  # generic ext command ack
            self._emit_std_recv(dev.address, self.modem_addr, 0x20, c1,
                                msg.get_byte("command2"))

    async def _dump_slowly(self, dev: SimDevice, recs: list[tuple]) -> None:
        for rec in recs:
            await asyncio.sleep(dev.record_delay)
            self._emit_aldb_record(dev, rec)

    def _h_manage_record(self, msg: Msg) -> None:
        control = msg.get_byte("controlCode")
        flags = msg.get_byte("recordFlags")
        group = msg.get_byte("ALLLinkGroup")
        addr = msg.get_address("linkAddress")
        data = [msg.get_byte(f"linkData{i}") for i in (1, 2, 3)]
        ack = 0x06
        if control == 0x80:  # delete FIRST matching (addr, group), whatever its role
            i = next((i for i, r in enumerate(self.modem_records)
                      if r.addr == addr and r.group == group), None)
            if i is None:
                ack = 0x15
            else:
                del self.modem_records[i]
                self._free_slots.append(i)
        else:  # 0x40 controller / 0x41 responder: add
            controller = control == 0x40
            existing = next((r for r in self.modem_records
                             if r.addr == addr and r.group == group
                             and r.controller == controller), None)
            if existing is not None:
                ack = 0x15  # like the real hub: an existing record is NAKed, not changed
            else:
                rec = _ModemRecord(addr, group, flags, data, controller)
                if self._free_slots:
                    slot = min(self._free_slots)
                    self._free_slots.remove(slot)
                    self.modem_records.insert(min(slot, len(self.modem_records)), rec)
                else:
                    self.modem_records.append(rec)
        reply = make_message("ManageALLLinkRecordReply")
        reply.set_byte("controlCode", control)
        reply.set_byte("recordFlags", flags)
        reply.set_byte("ALLLinkGroup", group)
        reply.set_address("linkAddress", addr)
        for i in (1, 2, 3):
            reply.set_byte(f"linkData{i}", data[i - 1] & 0xFF)
        reply.set_byte("ACK/NACK", ack)
        self._emit(reply)

    def _h_get_first(self, msg: Msg) -> None:
        self._cursor = 0
        reply = make_message("GetFirstALLLinkRecordReply")
        if not self.modem_records:
            reply.set_byte("ACK/NACK", 0x15)
            self._emit(reply)
            return
        reply.set_byte("ACK/NACK", 0x06)
        self._emit(reply)
        self._emit_modem_record(self.modem_records[0])
        self._cursor = 1

    def _h_get_next(self, msg: Msg) -> None:
        reply = make_message("GetNextALLLinkRecordReply")
        if self._cursor < len(self.modem_records):
            reply.set_byte("ACK/NACK", 0x06)
            self._emit(reply)
            self._emit_modem_record(self.modem_records[self._cursor])
            self._cursor += 1
        else:
            reply.set_byte("ACK/NACK", 0x15)
            self._emit(reply)

    def _h_read_memory(self, msg: Msg) -> None:
        reply = make_message("ReadMemoryReply")
        found = make_message("DatabaseRecordFound")
        for m in (reply, found):
            m.set_byte("memHigh", msg.get_byte("memHigh"))
            m.set_byte("memLow", msg.get_byte("memLow"))
        reply.set_byte("ACK/NACK", 0x06)
        self._emit(reply)
        bottom = msg.get_byte("memHigh") << 8 | msg.get_byte("memLow")
        slot = (0x1FF8 - bottom) // 8  # records go down from 0x1FFF; past the last: zeros
        if 0 <= slot < len(self.modem_records):
            rec = self.modem_records[slot]
            found.set_byte("RecordFlags", rec.flags | 0x82)
            found.set_byte("ALLLinkGroup", rec.group)
            found.set_address("LinkAddr", rec.addr)
            for i in (1, 2, 3):
                found.set_byte(f"LinkData{i}", rec.data[i - 1] & 0xFF)
        self._emit(found)

    def _h_start_linking(self, msg: Msg) -> None:
        reply = make_message("StartALLLinkingReply")
        reply.set_byte("LinkCode", msg.get_byte("LinkCode"))
        reply.set_byte("ALLLinkGroup", msg.get_byte("ALLLinkGroup"))
        reply.set_byte("ACK/NACK", 0x06)
        self._emit(reply)

    def _h_cancel_linking(self, msg: Msg) -> None:
        reply = make_message("CancelALLLinkingReply")
        reply.set_byte("ACK/NACK", 0x06)
        self._emit(reply)

    def _h_send_all_link_command(self, msg: Msg) -> None:
        # Group trigger (scene): echo group/command and ACK. Like the real IM's
        # 0x62 all-link broadcast, we don't fan out to responder device state.
        reply = make_message("SendALLLinkCommandReply")
        reply.set_byte("ALLLinkGroup", msg.get_byte("ALLLinkGroup"))
        reply.set_byte("ALLLinkCommand", msg.get_byte("ALLLinkCommand"))
        reply.set_byte("BroadcastCommand2", msg.get_byte("BroadcastCommand2"))
        reply.set_byte("ACK/NACK", 0x06)
        self._emit(reply)


_DISPATCH = {
    0x60: SimulatedHub._h_get_im_info,
    0x61: SimulatedHub._h_send_all_link_command,
    0x73: SimulatedHub._h_get_im_config,
    0x62: SimulatedHub._h_send_message,
    0x6F: SimulatedHub._h_manage_record,
    0x69: SimulatedHub._h_get_first,
    0x6A: SimulatedHub._h_get_next,
    0x75: SimulatedHub._h_read_memory,
    0x64: SimulatedHub._h_start_linking,
    0x65: SimulatedHub._h_cancel_linking,
}
