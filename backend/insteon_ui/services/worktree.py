"""Offline working copy of the whole network's links.

We model each device's ALDB as a set of *logical links* (address, group,
controller?, data) rather than raw offset records. Editing happens on this
working copy (instant, no hardware); a diff against the last-read *baseline*
drives what gets written back to the devices.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..devices.linkdb import DB


@dataclass
class LogicalLink:
    addr: str
    group: int
    controller: bool
    data: list[int]

    def key(self) -> tuple[str, int, bool, int | None]:
        """Identity of a logical record. A responder's data3 selects which local
        button reacts (keypads hold one responder record per button for the same
        controller + group), so it is part of a responder's identity; a controller
        record is one per (address, group)."""
        button = None if self.controller else (self.data[2] if len(self.data) > 2 else None)
        return (self.addr.upper(), self.group, self.controller, button)

    def matches(self, addr: str, group: int, controller: bool, button: int | None = None) -> bool:
        """Same address/group/role; for responders also the button when given."""
        k = self.key()
        return (k[0] == addr.upper() and k[1] == group and k[2] == controller
                and (controller or button is None or k[3] == button))

    def to_dict(self) -> dict:
        return {"addr": self.addr, "group": self.group,
                "controller": self.controller, "data": list(self.data)}

    @classmethod
    def from_dict(cls, d: dict) -> LogicalLink:
        return cls(d["addr"], int(d["group"]), bool(d["controller"]), list(d["data"]))


def links_from_db(db: DB) -> list[LogicalLink]:
    """Extract the active logical links from a downloaded ALDB."""
    return [LogicalLink(str(r.addr), r.group, r.is_controller(), list(r.data))
            for r in db.get_active_records_as_array()]


def to_records(links: list[LogicalLink]) -> list[dict]:
    """Render logical links as record dicts the graph/UI understands."""
    out = []
    for link in links:
        out.append({
            "offset": 0,
            "addr": link.addr,
            "type": 0xE2 if link.controller else 0xA2,
            "group": link.group,
            "data": link.data,
            "is_controller": link.controller,
            "is_valid": True,
        })
    return out


def annotate(
    working: list[LogicalLink], baseline: list[LogicalLink]
) -> tuple[list[dict], list[dict]]:
    """Records for the graph, tagged with their un-written status.

    Returns ``(records, removed)``: every working link as a record with
    ``status`` = ``"added"`` / ``"modified"`` / ``None`` (unchanged), and the baseline
    links missing from the working copy as records with ``status="removed"`` (they
    will be deleted from the device on the next write).
    """
    # Match on key AND data, consuming baseline entries: a device can hold
    # duplicate records with the same key (e.g. two responder records for the hub
    # on group 0 with different data), so indexing the baseline by key alone made
    # an unchanged duplicate look "modified".
    unmatched = [(link.key(), list(link.data)) for link in baseline]
    bkeys = {link.key() for link in baseline}
    wkeys = {link.key() for link in working}
    records = []
    for link, rec in zip(working, to_records(working), strict=True):
        exact = (link.key(), list(link.data))
        if exact in unmatched:
            unmatched.remove(exact)
            rec["status"] = None
        else:
            rec["status"] = "modified" if link.key() in bkeys else "added"
        records.append(rec)
    seen: set = set()
    gone = []
    for bl in baseline:
        if bl.key() not in wkeys and bl.key() not in seen:
            seen.add(bl.key())
            gone.append(bl)
    removed = [{**rec, "status": "removed"} for rec in to_records(gone)]
    return records, removed


def diff(working: list[LogicalLink], baseline: list[LogicalLink]) -> list[dict]:
    """Return add/remove/modify ops turning ``baseline`` into ``working``."""
    wmap = {link.key(): link for link in working}
    bmap = {link.key(): link for link in baseline}
    ops: list[dict] = []
    for k, wl in wmap.items():
        bl = bmap.get(k)
        if bl is None:
            ops.append({"action": "add", "link": wl})
        elif wl.data != bl.data:
            ops.append({"action": "modify", "link": wl, "old": bl})
    for k, bl in bmap.items():
        if k not in wmap:
            ops.append({"action": "remove", "link": bl})
    return ops


def missed(known: list[LogicalLink], got: list[LogicalLink]) -> list[LogicalLink]:
    """The links in ``known`` that an incomplete read didn't get. A device can hold copies of
    a link, so each one it got stands for one only: the same, or else one with its key."""
    left = [(link.key(), link.data) for link in got]
    changed = []
    for link in known:
        if (link.key(), link.data) in left:
            left.remove((link.key(), link.data))
        else:
            changed.append(link)
    keys = [key for key, _ in left]
    gone = []
    for link in changed:
        if link.key() in keys:
            keys.remove(link.key())
        else:
            gone.append(link)
    return gone


def rebase(working: list[LogicalLink], old: list[LogicalLink],
           new: list[LogicalLink]) -> list[LogicalLink]:
    """The device holds ``new``, not ``old``: carry the user's changes over to it.

    Without this, a link the user has never seen would count as one to remove, and one
    that is gone from the device as one to add. A change to a link that is gone is dropped."""
    if new == old:
        return working
    edits = {op["link"].key(): op for op in diff(working, old)}
    held = {link.key() for link in new}
    return ([link for link in new if link.key() not in edits]
            + [op["link"] for key, op in edits.items()
               if op["action"] == "add" or (op["action"] == "modify" and key in held)])
