import asyncio

import pytest

from insteon_ui.devices import commands, parse
from insteon_ui.devices.light import Light
from insteon_ui.devices.modem import Modem
from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.transport.connection import HubConnection
from insteon_ui.transport.simhub import SimDevice, SimulatedHub

DEV = "22.33.44"


@pytest.fixture
async def conn():
    sim = SimulatedHub("11.11.11")
    sim.add_device(SimDevice(
        InsteonAddress(DEV),
        records=[
            (0x0FFF, 0xE2, 1, InsteonAddress("aa.bb.cc"), [3, 28, 1]),
            (0x0FF7, 0xA2, 1, InsteonAddress("dd.ee.ff"), [255, 28, 1]),
            (0x0FEF, 0x00, 0, InsteonAddress("00.00.00"), [0, 0, 0]),
        ],
    ))
    c = HubConnection(sim)
    await c.start()
    yield c, sim
    await c.stop()


async def test_get_im_info(conn):
    c, sim = conn
    m = Modem("m", "11.11.11")
    reply = await c.request(m.get_im_info_msg(), lambda x: x.get_command_number() == 0x60)
    assert reply is not None
    assert reply.get_address("IMAddress") == InsteonAddress("11.11.11")
    assert reply.get_byte("ACK/NACK") == 0x06


async def test_device_on_ack(conn):
    c, sim = conn
    light = Light("d", DEV)
    reply = await c.request(
        light.on(50),
        lambda x: x.get_command_number() == 0x50 and x.is_ack_of_direct())
    assert reply is not None
    assert sim.devices[DEV].level == 50


async def test_device_aldb_dump(conn):
    c, sim = conn
    msgs = await c.collect(
        commands.make_aldb_query_msg(DEV),
        match=lambda x: x.get_command_number() == 0x51,
        is_last=lambda x: parse.parse_device_aldb_record(x)[1])
    recs = [parse.parse_device_aldb_record(x)[0] for x in msgs]
    assert len(recs) == 3
    assert recs[0].offset == 0x0FFF and recs[0].addr == InsteonAddress("aa.bb.cc")


async def test_getid_broadcast(conn):
    c, sim = conn
    light = Light("d", DEV)
    reply = await c.request(
        light.get_id_msg(),
        lambda x: x.get_command_number() == 0x50 and x.is_broadcast())
    info = parse.parse_device_id(reply)
    assert info is not None and info.dev_cat == 0x01


async def test_modem_manage_and_read(conn):
    c, sim = conn
    m = Modem("m", "11.11.11")
    ack = await c.request(m.add_controller_msg("77.88.99", 5),
                          lambda x: x.get_command_number() == 0x6F)
    assert ack.get_byte("ACK/NACK") == 0x06
    assert len(sim.modem_records) == 1
    rec_msg = await c.request(m.get_first_all_link_record_msg(),
                              lambda x: x.get_command_number() == 0x57)
    rec = parse.parse_modem_aldb_record(rec_msg)
    assert rec.addr == InsteonAddress("77.88.99") and rec.group == 5


async def test_modem_record_read_by_address(conn):
    c, sim = conn
    m = Modem("m", "11.11.11")
    await c.request(m.add_controller_msg("77.88.99", 5),
                    lambda x: x.get_command_number() == 0x6F)
    replies = []
    for top in (0x1FFF, 0x1FF7):
        found = await c.request(m.read_memory_msg(top), lambda x: x.get_command_number() == 0x59)
        assert found.get_byte("memHigh") << 8 | found.get_byte("memLow") == top - 7
        replies.append(parse.parse_modem_aldb_record(found))
    link, end = replies
    assert link.addr == InsteonAddress("77.88.99") and link.group == 5 and link.is_valid()
    assert end.type == 0


async def test_stalled_hub_delivers_the_held_replies_together(conn):
    c, sim = conn
    m = Modem("m", "11.11.11")
    got = []
    c.add_listener(lambda x: got.append(x.get_command_number()))
    sim.stalled_writes = 2
    await c.send(m.get_im_info_msg())
    await c.send(m.get_im_config_msg())
    await asyncio.sleep(0.01)
    assert got == []
    await c.send(m.get_im_info_msg())
    await asyncio.sleep(0.01)
    assert got == [0x60, 0x73, 0x60]
