"""Insteon message templates + lookup registry.

Port of ``resources/msg_definitions.xml`` + the static template/registry logic in
``Msg.java``. Each message is defined as an ordered list of fields (unnamed byte
constants + named typed fields); offsets are computed cumulatively and asserted
against the wire length, exactly as ``XMLMessageReader`` did.

The single command byte ``0x62`` maps to two templates (standard vs extended);
they are disambiguated by a ``cmd + (256 if extended else 0)`` key.
"""

from __future__ import annotations

from .datatype import DataType
from .field import Field
from .message import Direction, Msg, MsgDefinition

# A field spec is (kind, name_or_None, default). kind: "b" byte, "a" address.
_Field = tuple[str, str | None, int]

# name -> (direction, header_length, wire_length, [field specs])
# Transcribed from resources/msg_definitions.xml (ordered by command number).
_SPECS: dict[str, tuple[Direction, int, int, list[_Field]]] = {
    # ---- FROM_MODEM ----
    "PureNACK": (Direction.FROM_MODEM, 2, 2, [
        ("b", None, 0x02), ("b", None, 0x15),
    ]),
    "StandardMessageReceived": (Direction.FROM_MODEM, 9, 11, [
        ("b", None, 0x02), ("b", "Cmd", 0x50),
        ("a", "fromAddress", 0), ("a", "toAddress", 0),
        ("b", "messageFlags", 0), ("b", "command1", 0), ("b", "command2", 0),
    ]),
    # Hub-only, undocumented: the 2242/2245 hub synthesizes 0x5C in the SHAPE
    # of the expected reply (0x50 layout; flags look ACK-of-direct with
    # hops-left 0) when its retry engine gave up without hearing the device.
    # It is a delivery-FAILURE report, never a real ACK. insteon-mqtt names it
    # "Unreachable", openHAB "MessageFailureReport". command1 echoes the
    # command that went unanswered. Serial PLMs never emit it.
    "MessageFailureReport": (Direction.FROM_MODEM, 9, 11, [
        ("b", None, 0x02), ("b", "Cmd", 0x5C),
        ("a", "fromAddress", 0), ("a", "toAddress", 0),
        ("b", "messageFlags", 0), ("b", "command1", 0), ("b", "command2", 0),
    ]),
    "ExtendedMessageReceived": (Direction.FROM_MODEM, 9, 25, [
        ("b", None, 0x02), ("b", "Cmd", 0x51),
        ("a", "fromAddress", 0), ("a", "toAddress", 0),
        ("b", "messageFlags", 0x10), ("b", "command1", 0), ("b", "command2", 0),
        *[("b", f"userData{i}", 0) for i in range(1, 15)],
    ]),
    "X10Received": (Direction.FROM_MODEM, 2, 4, [
        ("b", None, 0x02), ("b", "Cmd", 0x52),
        ("b", "rawX10", 0), ("b", "X10Flag", 0),
    ]),
    "ALLLinkingCompleted": (Direction.FROM_MODEM, 2, 10, [
        ("b", None, 0x02), ("b", "Cmd", 0x53),
        ("b", "linkCode", 0), ("b", "ALLLinkGroup", 0), ("a", "address", 0),
        ("b", "deviceCategory", 0), ("b", "subCategory", 0),
        ("b", "firmwareVersion", 0),
    ]),
    "ButtonEventReport": (Direction.FROM_MODEM, 2, 3, [
        ("b", None, 0x02), ("b", "Cmd", 0x54), ("b", "buttonEvent", 0),
    ]),
    "UserResetDetected": (Direction.FROM_MODEM, 2, 2, [
        ("b", None, 0x02), ("b", "Cmd", 0x55),
    ]),
    "ALLLinkCleanupFailureReport": (Direction.FROM_MODEM, 2, 7, [
        ("b", None, 0x02), ("b", "Cmd", 0x56),
        ("b", "indicator", 0x01), ("b", "ALLLinkGroup", 0), ("a", "address", 0),
    ]),
    "ALLLinkRecordResponse": (Direction.FROM_MODEM, 2, 10, [
        ("b", None, 0x02), ("b", "Cmd", 0x57),
        ("b", "RecordFlags", 0), ("b", "ALLLinkGroup", 0), ("a", "LinkAddr", 0),
        ("b", "LinkData1", 0), ("b", "LinkData2", 0), ("b", "LinkData3", 0),
    ]),
    "ALLLinkCleanupStatusReport": (Direction.FROM_MODEM, 2, 3, [
        ("b", None, 0x02), ("b", "Cmd", 0x58), ("b", "statusByte", 0),
    ]),
    "DatabaseRecordFound": (Direction.FROM_MODEM, 2, 12, [
        ("b", None, 0x02), ("b", "Cmd", 0x59),
        ("b", "memHigh", 0), ("b", "memLow", 0),
        ("b", "RecordFlags", 0), ("b", "ALLLinkGroup", 0), ("a", "LinkAddr", 0),
        ("b", "LinkData1", 0), ("b", "LinkData2", 0), ("b", "LinkData3", 0),
    ]),
    "GetIMInfoReply": (Direction.FROM_MODEM, 2, 9, [
        ("b", None, 0x02), ("b", "Cmd", 0x60), ("a", "IMAddress", 0),
        ("b", "DeviceCategory", 0), ("b", "DeviceSubCategory", 0),
        ("b", "FirmwareVersion", 0), ("b", "ACK/NACK", 0),
    ]),
    "SendALLLinkCommandReply": (Direction.FROM_MODEM, 2, 6, [
        ("b", None, 0x02), ("b", "Cmd", 0x61),
        ("b", "ALLLinkGroup", 0x00), ("b", "ALLLinkCommand", 0x00),
        ("b", "BroadcastCommand2", 0x00), ("b", "ACK/NACK", 0),
    ]),
    "SendStandardMessageReply": (Direction.FROM_MODEM, 6, 9, [
        ("b", None, 0x02), ("b", "Cmd", 0x62), ("a", "toAddress", 0),
        ("b", "messageFlags", 0), ("b", "command1", 0), ("b", "command2", 0),
        ("b", "ACK/NACK", 0),
    ]),
    "SendExtendedMessageReply": (Direction.FROM_MODEM, 6, 23, [
        ("b", None, 0x02), ("b", "Cmd", 0x62), ("a", "toAddress", 0),
        ("b", "messageFlags", 0x10), ("b", "command1", 0), ("b", "command2", 0),
        *[("b", f"userData{i}", 0) for i in range(1, 15)],
        ("b", "ACK/NACK", 0),
    ]),
    "SendX10MessageReply": (Direction.FROM_MODEM, 2, 5, [
        ("b", None, 0x02), ("b", "Cmd", 0x63),
        ("b", "rawX10", 0), ("b", "X10Flag", 0x00), ("b", "ACK/NACK", 0),
    ]),
    "StartALLLinkingReply": (Direction.FROM_MODEM, 2, 5, [
        ("b", None, 0x02), ("b", "Cmd", 0x64),
        ("b", "LinkCode", 0), ("b", "ALLLinkGroup", 0x00), ("b", "ACK/NACK", 0),
    ]),
    "CancelALLLinkingReply": (Direction.FROM_MODEM, 2, 3, [
        ("b", None, 0x02), ("b", "Cmd", 0x65), ("b", "ACK/NACK", 0),
    ]),
    "SetHostDeviceCategoryReply": (Direction.FROM_MODEM, 2, 6, [
        ("b", None, 0x02), ("b", "Cmd", 0x66),
        ("b", "DeviceCategory", 0), ("b", "DeviceSubcategory", 0),
        ("b", "FirmwareVersion", 0), ("b", "ACK/NACK", 0),
    ]),
    "ResetIMReply": (Direction.FROM_MODEM, 2, 3, [
        ("b", None, 0x02), ("b", "Cmd", 0x67), ("b", "ACK/NACK", 0),
    ]),
    "SetAckMessageByteReply": (Direction.FROM_MODEM, 2, 4, [
        ("b", None, 0x02), ("b", "Cmd", 0x68), ("b", "Command2", 0),
        ("b", "ACK/NACK", 0),
    ]),
    "GetFirstALLLinkRecordReply": (Direction.FROM_MODEM, 2, 3, [
        ("b", None, 0x02), ("b", "Cmd", 0x69), ("b", "ACK/NACK", 0),
    ]),
    "GetNextALLLinkRecordReply": (Direction.FROM_MODEM, 2, 3, [
        ("b", None, 0x02), ("b", "Cmd", 0x6A), ("b", "ACK/NACK", 0),
    ]),
    "ManageALLLinkRecordReply": (Direction.FROM_MODEM, 2, 12, [
        ("b", None, 0x02), ("b", "Cmd", 0x6F),
        ("b", "controlCode", 0), ("b", "recordFlags", 0), ("b", "ALLLinkGroup", 0),
        ("a", "linkAddress", 0), ("b", "linkData1", 0), ("b", "linkData2", 0),
        ("b", "linkData3", 0), ("b", "ACK/NACK", 0),
    ]),
    "ReadMemoryReply": (Direction.FROM_MODEM, 2, 5, [
        ("b", None, 0x02), ("b", "Cmd", 0x75), ("b", "memHigh", 0), ("b", "memLow", 0),
        ("b", "ACK/NACK", 0),
    ]),
    "GetIMConfigReply": (Direction.FROM_MODEM, 2, 6, [
        ("b", None, 0x02), ("b", "Cmd", 0x73),
        ("b", "IMConfigurationFlags", 0), ("b", "Spare1", 0), ("b", "Spare2", 0),
        ("b", "ACK/NACK", 0),
    ]),
    "BeepReply": (Direction.FROM_MODEM, 2, 3, [
        ("b", None, 0x02), ("b", "Cmd", 0x77), ("b", "ACK/NACK", 0),
    ]),
    "UnknownMessage7F": (Direction.FROM_MODEM, 2, 4, [
        ("b", None, 0x02), ("b", "Cmd", 0x7F), ("b", "Command2", 0),
        ("b", "ACK/NACK", 0),
    ]),
    # ---- TO_MODEM ----
    "GetIMInfo": (Direction.TO_MODEM, 2, 2, [
        ("b", None, 0x02), ("b", "Cmd", 0x60),
    ]),
    "SendALLLinkCommand": (Direction.TO_MODEM, 2, 5, [
        ("b", None, 0x02), ("b", "Cmd", 0x61),
        ("b", "ALLLinkGroup", 0x00), ("b", "ALLLinkCommand", 0x00),
        ("b", "BroadcastCommand2", 0x00),
    ]),
    "SendStandardMessage": (Direction.TO_MODEM, 6, 8, [
        ("b", None, 0x02), ("b", "Cmd", 0x62), ("a", "toAddress", 0),
        ("b", "messageFlags", 0), ("b", "command1", 0), ("b", "command2", 0),
    ]),
    "SendExtendedMessage": (Direction.TO_MODEM, 6, 22, [
        ("b", None, 0x02), ("b", "Cmd", 0x62), ("a", "toAddress", 0),
        ("b", "messageFlags", 0x10), ("b", "command1", 0), ("b", "command2", 0),
        *[("b", f"userData{i}", 0) for i in range(1, 15)],
    ]),
    "SendX10Message": (Direction.TO_MODEM, 2, 4, [
        ("b", None, 0x02), ("b", "Cmd", 0x63),
        ("b", "rawX10", 0), ("b", "X10Flag", 0x00),
    ]),
    "StartALLLinking": (Direction.TO_MODEM, 2, 4, [
        ("b", None, 0x02), ("b", "Cmd", 0x64),
        ("b", "LinkCode", 0), ("b", "ALLLinkGroup", 0x00),
    ]),
    "CancelALLLinking": (Direction.TO_MODEM, 2, 2, [
        ("b", None, 0x02), ("b", "Cmd", 0x65),
    ]),
    "SetHostDeviceCategory": (Direction.TO_MODEM, 2, 5, [
        ("b", None, 0x02), ("b", "Cmd", 0x66),
        ("b", "DeviceCategory", 0), ("b", "DeviceSubcategory", 0),
        ("b", "FirmwareVersion", 0),
    ]),
    "ResetIM": (Direction.TO_MODEM, 2, 2, [
        ("b", None, 0x02), ("b", "Cmd", 0x67),
    ]),
    "SetAckMessageByte": (Direction.TO_MODEM, 2, 3, [
        ("b", None, 0x02), ("b", "Cmd", 0x68), ("b", "Command2", 0),
    ]),
    "GetFirstALLLinkRecord": (Direction.TO_MODEM, 2, 2, [
        ("b", None, 0x02), ("b", "Cmd", 0x69),
    ]),
    "GetNextALLLinkRecord": (Direction.TO_MODEM, 2, 2, [
        ("b", None, 0x02), ("b", "Cmd", 0x6A),
    ]),
    "ManageALLLinkRecord": (Direction.TO_MODEM, 2, 11, [
        ("b", None, 0x02), ("b", "Cmd", 0x6F),
        ("b", "controlCode", 0), ("b", "recordFlags", 0), ("b", "ALLLinkGroup", 0),
        ("a", "linkAddress", 0), ("b", "linkData1", 0), ("b", "linkData2", 0),
        ("b", "linkData3", 0),
    ]),
    "ReadMemory": (Direction.TO_MODEM, 2, 4, [
        ("b", None, 0x02), ("b", "Cmd", 0x75), ("b", "memHigh", 0), ("b", "memLow", 0),
    ]),
    "GetIMConfig": (Direction.TO_MODEM, 2, 2, [
        ("b", None, 0x02), ("b", "Cmd", 0x73),
    ]),
    "Beep": (Direction.TO_MODEM, 2, 2, [
        ("b", None, 0x02), ("b", "Cmd", 0x77),
    ]),
}


def _build_template(
    name: str, direction: Direction, header_length: int, wire_length: int,
    specs: list[_Field],
) -> Msg:
    data = bytearray()
    definition = MsgDefinition(name)
    offset = 0
    for kind, fname, default in specs:
        dtype = DataType.ADDRESS if kind == "a" else DataType.BYTE
        if kind == "a":
            data.extend(b"\x00\x00\x00")
        else:
            data.append(default & 0xFF)
        if fname is not None:
            definition.add_field(Field(fname, dtype, offset))
        offset += dtype.size
    if offset != wire_length:
        raise AssertionError(f"{name}: computed length {offset} != {wire_length}")
    return Msg(header_length, bytes(data), direction, definition)


def _cmd_to_key(cmd: int, is_extended: bool) -> int:
    return cmd + (256 if is_extended else 0)


# Build all templates + lookup maps once at import time.
_MSG_MAP: dict[str, Msg] = {}
_REPLY_MAP: dict[int, Msg] = {}
_SEND_MAP: dict[int, Msg] = {}
_REPLY_HEADER_MAP: dict[int, int] = {}
_SEND_HEADER_MAP: dict[int, int] = {}

for _name, (_dir, _hlen, _wlen, _fspecs) in _SPECS.items():
    _tpl = _build_template(_name, _dir, _hlen, _wlen, _fspecs)
    _MSG_MAP[_name] = _tpl
    _cmd = _tpl.get_command_number()
    _key = _cmd_to_key(_cmd, _tpl.is_extended())
    if _dir is Direction.FROM_MODEM:
        _REPLY_MAP[_key] = _tpl
        _REPLY_HEADER_MAP[_cmd] = _hlen
    else:
        _SEND_MAP[_key] = _tpl
        _SEND_HEADER_MAP[_cmd] = _hlen


#: hub-only "device didn't answer" report (see MessageFailureReport above).
#: NEVER treat as an ACK — it means delivery FAILED.
FAILURE_REPORT_CMD = 0x5C


# --- public factory / lookup API -----------------------------------------
def make_message(name: str) -> Msg:
    """Return a fresh copy of the named message template."""
    try:
        template = _MSG_MAP[name]
    except KeyError:
        raise KeyError(f"unknown message type: {name}") from None
    return template.copy()


def cmd_to_key(cmd: int, is_extended: bool) -> int:
    return _cmd_to_key(cmd, is_extended)


def get_reply_header_length(cmd: int) -> int:
    return _REPLY_HEADER_MAP.get(cmd & 0xFF, -1)


def get_send_header_length(cmd: int) -> int:
    return _SEND_HEADER_MAP.get(cmd & 0xFF, -1)


def get_reply_message_length(cmd: int, is_extended: bool) -> int:
    tpl = _REPLY_MAP.get(_cmd_to_key(cmd & 0xFF, is_extended))
    return tpl.length if tpl is not None else -1


def get_send_message_length(cmd: int, is_extended: bool) -> int:
    tpl = _SEND_MAP.get(_cmd_to_key(cmd & 0xFF, is_extended))
    return tpl.length if tpl is not None else -1


def is_extended(buf: bytes | bytearray, length: int, header_length: int) -> bool:
    if header_length <= 2:
        return False
    if length < header_length:
        return False
    return (buf[header_length - 1] & 0x10) == 0x10


def create_reply_message(
    buf: bytes | bytearray, msg_len: int, is_extended: bool
) -> Msg | None:
    if buf is None or len(buf) < 2:
        return None
    tpl = _REPLY_MAP.get(_cmd_to_key(buf[1] & 0xFF, is_extended))
    if tpl is None or msg_len != tpl.length:
        return None
    return Msg(tpl.header_length, bytes(buf[:msg_len]), Direction.FROM_MODEM,
               tpl.definition.copy())


def create_send_message(
    buf: bytes | bytearray, msg_len: int, is_extended: bool
) -> Msg | None:
    if buf is None or len(buf) < 2:
        return None
    tpl = _SEND_MAP.get(_cmd_to_key(buf[1] & 0xFF, is_extended))
    if tpl is None or msg_len != tpl.length:
        return None
    return Msg(tpl.header_length, bytes(buf[:msg_len]), Direction.TO_MODEM,
               tpl.definition.copy())
