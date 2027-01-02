import pytest

from insteon_ui.devices import parse
from insteon_ui.protocol.address import InsteonAddress
from insteon_ui.protocol.definitions import make_message


def _ext_record(offset, link_type, group, addr, data):
    m = make_message("ExtendedMessageReceived")
    m.set_byte("userData3", (offset >> 8) & 0xFF)
    m.set_byte("userData4", offset & 0xFF)
    m.set_byte("userData6", link_type)
    m.set_byte("userData7", group)
    a = InsteonAddress(addr)
    m.set_byte("userData8", a.high)
    m.set_byte("userData9", a.middle)
    m.set_byte("userData10", a.low)
    m.set_byte("userData11", data[0])
    m.set_byte("userData12", data[1])
    m.set_byte("userData13", data[2])
    return m


def test_parse_device_aldb_record_not_last():
    m = _ext_record(0x0FFF, 0xE2, 1, "11.22.33", [3, 28, 1])
    r, is_last = parse.parse_device_aldb_record(m)
    assert r.offset == 0x0FFF
    assert r.addr == InsteonAddress("11.22.33")
    assert r.type == 0xE2 and r.group == 1 and r.data == [3, 28, 1]
    assert is_last is False  # high-water bit set


def test_parse_device_aldb_record_last():
    m = _ext_record(0x0FEF, 0x00, 0, "00.00.00", [0, 0, 0])
    r, is_last = parse.parse_device_aldb_record(m)
    assert is_last is True  # end-of-list marker


def test_parse_modem_aldb_record():
    m = make_message("ALLLinkRecordResponse")
    m.set_byte("RecordFlags", 0xA2)
    m.set_byte("ALLLinkGroup", 5)
    m.set_address("LinkAddr", InsteonAddress("11.22.33"))
    m.set_byte("LinkData1", 1)
    m.set_byte("LinkData2", 2)
    m.set_byte("LinkData3", 3)
    r = parse.parse_modem_aldb_record(m)
    assert r.offset == 0 and r.type == 0xA2 and r.group == 5
    assert r.addr == InsteonAddress("11.22.33") and r.data == [1, 2, 3]


@pytest.mark.parametrize("command", [0x01, 0x02])  # 0x02: from a remote or a sensor
def test_parse_device_id_ok(command):
    m = make_message("StandardMessageReceived")
    m.set_byte("messageFlags", 0x80)  # broadcast
    m.set_byte("command1", command)
    m.set_address("toAddress", InsteonAddress("01.20.41"))  # devcat.subcat.fw
    m.set_byte("command2", 0x45)  # hardware
    info = parse.parse_device_id(m)
    assert info is not None
    assert (info.dev_cat, info.sub_cat, info.firmware, info.hardware) == (
        0x01, 0x20, 0x41, 0x45)


def test_parse_device_id_not_broadcast():
    m = make_message("StandardMessageReceived")
    m.set_byte("messageFlags", 0x00)  # direct
    m.set_byte("command1", 0x01)
    assert parse.parse_device_id(m) is None


def test_parse_device_id_wrong_cmd():
    m = make_message("StandardMessageReceived")
    m.set_byte("messageFlags", 0x80)
    m.set_byte("command1", 0x04)  # not the ID broadcast
    assert parse.parse_device_id(m) is None
