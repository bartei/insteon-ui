"""Device discovery: walk the modem DB, list addresses, optionally enrich via getId."""

from __future__ import annotations

from ..devices import parse
from ..devices.base import Device
from ..devices.modem import Modem
from ..protocol.message import MsgType
from ..transport.connection import HubConnection
from . import aldb_service


async def discover(conn: HubConnection, modem: Modem,
                   known: dict[str, str] | None = None) -> list[dict]:
    """Return the distinct device addresses referenced by the modem's ALDB."""
    known = known or {}
    db = await aldb_service.read_modem_db_stable(conn, modem)
    addrs = sorted({str(r.addr) for r in db.get_active_records_as_array()})
    return [{"address": a, "name": known.get(a)} for a in addrs]


async def identify(conn: HubConnection, device: Device, timeout: float = 5.0):
    """Query a device's category/subcategory/firmware/hardware (getId).

    Only the device's own ID broadcast counts, not a late one from the previously
    probed device, nor the group broadcast of someone pressing a button."""
    reply = await conn.request(
        device.get_id_msg(),
        lambda m: (m.get_command_number() == 0x50 and m.is_of_type(MsgType.BROADCAST)
                   and m.get_byte("command1") in parse.ID_BROADCASTS
                   and m.get_addr("fromAddress") == device.address),
        timeout)
    return None if reply is None else parse.parse_device_id(reply)
