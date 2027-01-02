"""Parsers turning inbound modem messages into ALDB records / device state.

Ports the message decoding in the ``DBBuilder`` variants and ``IdMsgHandler`` of
insteon-terminal. Pure functions: given a :class:`Msg`, return records/state.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..protocol.address import InsteonAddress
from ..protocol.message import Msg
from .linkdb import LinkRecord


@dataclass
class DeviceInfo:
    dev_cat: int
    sub_cat: int
    firmware: int
    hardware: int


def parse_device_aldb_record(msg: Msg) -> tuple[LinkRecord, bool]:
    """Parse an ExtendedMessageReceived (0x51) ALDB record from a remote device.

    Returns ``(record, is_last)`` where ``is_last`` is the end-of-list marker
    (high-water bit clear).
    """
    offset = ((msg.get_byte("userData3") & 0xFF) << 8) | (msg.get_byte("userData4") & 0xFF)
    rb = msg.get_bytes("userData6", 8)  # ctrl, group, addr(3), data(3)
    link_type = rb[0] & 0xFF
    group = rb[1] & 0xFF
    addr = InsteonAddress(rb[2] & 0xFF, rb[3] & 0xFF, rb[4] & 0xFF)
    data = [rb[5] & 0xFF, rb[6] & 0xFF, rb[7] & 0xFF]
    rec = LinkRecord(offset, addr, link_type, group, data)
    is_last = (link_type & 0x02) == 0
    return rec, is_last


def parse_modem_aldb_record(msg: Msg) -> LinkRecord:
    """Parse a record of the modem's own DB (0x57 or 0x59)."""
    link_type = msg.get_byte("RecordFlags") & 0xFF
    group = msg.get_byte("ALLLinkGroup") & 0xFF
    addr = msg.get_address("LinkAddr")
    data = [msg.get_byte("LinkData1") & 0xFF, msg.get_byte("LinkData2") & 0xFF,
            msg.get_byte("LinkData3") & 0xFF]
    # Modem records have no meaningful offset.
    return LinkRecord(0, addr, link_type, group, data)


#: command1 of an ID reply. Devices that only control others, like remotes, send 0x02.
ID_BROADCASTS = (0x01, 0x02)


def parse_device_id(msg: Msg) -> DeviceInfo | None:
    """Parse a broadcast device-ID reply (getId): devcat/subcat/firmware/hardware.

    Returns ``None`` if this message is not the broadcast ID reply.
    """
    if not (msg.is_broadcast() and msg.get_byte("command1") in ID_BROADCASTS):
        return None
    addr = msg.get_address("toAddress")
    return DeviceInfo(dev_cat=addr.high, sub_cat=addr.middle,
                      firmware=addr.low, hardware=msg.get_byte("command2") & 0xFF)
