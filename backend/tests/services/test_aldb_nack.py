"""ALDB read aborts early with a reason when the device NAKs the request.

An unlinked i2CS device answers every 0x2F ALDB request with NACK-of-direct
cmd2=0xFF ("sender not in my database"). The read must abort immediately and
record the cause instead of re-kicking for the whole budget (observed live:
China Cabinet 35.48.43, 22 NAKs over 70s reported as just "0 records").
"""

import contextlib

from insteon_ui.devices.base import Device
from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.protocol.definitions import make_message
from insteon_ui.services import aldb_service
from insteon_ui.transport.simhub import SimulatedHub


class NakConn:
    """Fake HubConnection: every send is answered with a 0x2F NACK cmd2=0xFF."""

    def __init__(self, device_addr: str):
        self._addr = device_addr
        self._listeners = []
        self.stream = SimulatedHub()

    def add_listener(self, cb):
        self._listeners.append(cb)

    def remove_listener(self, cb):
        with contextlib.suppress(ValueError):
            self._listeners.remove(cb)

    async def send(self, msg):
        m = make_message("StandardMessageReceived")
        m.set_address("fromAddress", InsteonAddress(self._addr))
        m.set_address("toAddress", InsteonAddress("4c.07.49"))
        m.set_byte("messageFlags", 0xA5)  # NACK of direct
        m.set_byte("command1", 0x2F)
        m.set_byte("command2", 0xFF)
        for cb in list(self._listeners):
            cb(m)


async def test_read_aborts_on_nack_with_reason():
    dev = Device("cabinet", "35.48.43")
    db, sane = await aldb_service.read_device_db_streaming(
        NakConn("35.48.43"), dev, budget=30.0, silence=0.2)
    assert sane is False and db.get_number_of_records() == 0
    assert dev.last_aldb_nack == 0xFF  # cause captured, not just "0 records"


async def test_diagnose_reports_nack_and_skips_walk():
    dev = Device("cabinet", "35.48.43")
    events = []
    res = await aldb_service.diagnose(NakConn("35.48.43"), dev, timeout=5.0,
                                      on_event=events.append)
    assert res["nack"] == "0xff"
    assert "not in device's database" in res["nack_reason"]
    assert res["rows"] == [] and res["complete"] is False
    assert any(e.get("phase") == "nack" for e in events)


class UnreachableConn(NakConn):
    """Fake HubConnection: hub answers every send with a 0x5C failure report."""

    async def send(self, msg):
        m = make_message("MessageFailureReport")
        m.set_address("fromAddress", InsteonAddress(self._addr))
        m.set_address("toAddress", InsteonAddress("4c.07.49"))
        m.set_byte("messageFlags", 0x23)  # ACK-shaped, hops exhausted
        m.set_byte("command1", 0x2F)
        for cb in list(self._listeners):
            cb(m)


async def test_read_aborts_when_hub_reports_unreachable():
    dev = Device("ghost", "21.05.19")
    db, sane = await aldb_service.read_device_db_streaming(
        UnreachableConn("21.05.19"), dev, budget=30.0, silence=0.1)
    assert sane is False and db.get_number_of_records() == 0
    assert dev.last_aldb_unreachable is True
    assert dev.last_aldb_nack is None  # distinct cause from an i2CS refusal


async def test_diagnose_reports_unreachable_and_skips_walk():
    dev = Device("ghost", "21.05.19")
    events = []
    res = await aldb_service.diagnose(UnreachableConn("21.05.19"), dev,
                                      timeout=5.0, on_event=events.append)
    assert res["unreachable"] is True and "unreachable" in res["unreachable_reason"]
    assert res["rows"] == [] and res["complete"] is False
    assert any(e.get("phase") == "unreachable" for e in events)
