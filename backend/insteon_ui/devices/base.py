"""Base device: command-message builders + ALDB write-planners.

Port of the ``Device`` base class in ``python/device.py``. Every method is pure:
command methods return a :class:`Msg` to send; ``plan_*`` methods return an
ordered list of :class:`LinkRecord` pokes computed from the device's downloaded
ALDB (``self.db``). The async execution (send, wait, retry, download) lives in
the services layer.
"""

from __future__ import annotations

from collections.abc import Sequence

from ..protocol import builders
from ..protocol.address import InsteonAddress
from ..protocol.message import Msg
from . import commands, links
from .linkdb import DB, LinkRecord


class Device:
    #: human-readable model label, overridden by subclasses
    model = "generic"

    def __init__(self, name: str, addr: InsteonAddress | str) -> None:
        self.name = name
        self.address = InsteonAddress(addr)
        self.db = DB()
        #: cmd2 of the device's last ALDB NACK-of-direct (e.g. 0xFF = requester
        #: not in its database), or None. Set by the ALDB read service.
        self.last_aldb_nack: int | None = None
        #: True when the hub reported the device unreachable (0x5C failure
        #: reports), or nothing at all came from it, on the last ALDB read.
        self.last_aldb_unreachable: bool = False
        #: True once the device has sent a link record with a right, non-zero
        #: checksum. From then on a 0 there means a garbled record.
        self.sends_checksum: bool = False

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.name} {self.address}>"

    # --- low-level command builders --------------------------------------
    def _std(self, cmd1: int, cmd2: int, group: int = -1) -> Msg:
        return builders.create_std_msg(self.address, 0x0F, cmd1, cmd2, group)

    def _ext(self, cmd1: int, cmd2: int, data: Sequence[int]) -> Msg:
        return builders.create_ext_msg(self.address, cmd1, cmd2, list(data))

    # --- identity / diagnostics ------------------------------------------
    def ping_msg(self) -> Msg:
        return self._std(0x0F, 0x01)

    def get_id_msg(self) -> Msg:
        return self._std(0x10, 0x00)

    # --- ALDB access ------------------------------------------------------
    def aldb_query_msg(self) -> Msg:
        return commands.make_aldb_query_msg(self.address)

    def set_record_msg(self, offset: int, laddr: InsteonAddress | str, group: int,
                       link_type: int, data: Sequence[int]) -> Msg:
        return commands.make_set_record_msg(self.address, offset, laddr, group,
                                            link_type, data)

    def set_record_msg_for(self, rec: LinkRecord) -> Msg:
        return commands.make_set_record_msg_for(self.address, rec)

    # --- linking mode -----------------------------------------------------
    def enter_linking_mode_msg(self, group: int) -> Msg:
        return self._std(0x09, group)

    def enter_linking_mode_ext_msg(self, group: int) -> Msg:
        return self._ext(0x09, group, [])

    def exit_linking_mode_msg(self) -> Msg:
        return self._std(0x08, 0x01)

    def enter_unlinking_mode_msg(self, group: int) -> Msg:
        return self._std(0x0A, group)

    # --- ALDB write-planners (operate on the downloaded self.db) ----------
    def plan_add_controller(self, addr: InsteonAddress | str, group: int,
                            data: Sequence[int] | None = None) -> list[LinkRecord]:
        return links.plan_add_link(self.db, addr, group,
                                   data if data is not None else [0, 0, group], True)

    def plan_add_responder(self, addr: InsteonAddress | str, group: int,
                           data: Sequence[int] | None = None) -> list[LinkRecord]:
        return links.plan_add_link(self.db, addr, group,
                                   data if data is not None else [0, 0, group], False)

    def plan_remove_controller(self, addr: InsteonAddress | str, group: int) -> list[LinkRecord]:
        return links.plan_remove_link(self.db, addr, group, True)

    def plan_remove_responder(self, addr: InsteonAddress | str, group: int,
                              button: int | None = None) -> list[LinkRecord]:
        return links.plan_remove_link(self.db, addr, group, False, button)

    def plan_remove_device(self, addr: InsteonAddress | str) -> list[LinkRecord]:
        return links.plan_remove_device(self.db, addr)

    def plan_replace_device(self, old_addr: InsteonAddress | str,
                            new_addr: InsteonAddress | str) -> list[LinkRecord]:
        return links.plan_replace_device(self.db, old_addr, new_addr)

    def plan_move_record(self, from_offset: int, to_offset: int) -> list[LinkRecord]:
        return links.plan_move_record(self.db, from_offset, to_offset)

    def plan_remove_last_record(self) -> list[LinkRecord]:
        return links.plan_remove_last_record(self.db)

    def plan_remove_last_records(self, num: int) -> list[LinkRecord]:
        return links.plan_remove_last_records(self.db, num)

    def plan_nuke(self) -> list[LinkRecord]:
        return links.plan_remove_last_records(self.db, -1)

    def plan_set_controller_data(self, addr: InsteonAddress | str, group: int,
                                 data: Sequence[int]) -> list[LinkRecord]:
        return links.plan_modify_onlevel(self.db, addr, group, *data, is_controller=True)

    def plan_set_onlevel_responder(self, addr: InsteonAddress | str, group: int,
                                   level: int, ramprate: int = 28,
                                   button: int = 1) -> list[LinkRecord]:
        return links.plan_modify_onlevel(self.db, addr, group, level, ramprate,
                                         button, is_controller=False)
