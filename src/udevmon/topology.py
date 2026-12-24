# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""What is plugged in where, as a tree (``present --tree``, the GUI's "Plugged in now").

USB devices nest by their port path (``2-1.3`` is on ``2-1``, which is on the root
hub ``usb2``); a filesystem goes under the USB device it is on, and the filesystems on
no USB device (internal disks, and what udev does not list) under one group at the end.
Pure data: no udev, udisks or GTK here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .events import Endpoint, describe

#: The group of the filesystems that are on no USB device listed.
OTHER_DRIVES = "Other drives"


@dataclass
class Node:
    """One line of the tree: a thing (``endpoint``), or a group (``endpoint`` None,
    ``title`` says what). ``shown`` is False for a thing that is there only to hold
    the shown things under it (a hidden hub, say)."""
    endpoint: Endpoint | None       #: the thing, or None for a group
    title: str                      #: what the line says
    children: list[Node] = field(default_factory=list)   #: what is plugged into it
    shown: bool = True              #: False when it is only there for its children

    @property
    def key(self) -> str:
        """The thing's key, or the group's title."""
        return self.endpoint.key if self.endpoint is not None else self.title


def title(endpoint: Endpoint) -> str:
    """What the tree calls a thing: as everywhere (``events.describe``), a root hub with
    its bus number first, since they all look alike."""
    bus = re.fullmatch(r"usb(\d+)", endpoint.props.get("port_path", ""))
    return f"USB bus {bus.group(1)}: {describe(endpoint)}" if bus else describe(endpoint)


def parent_port(port: str) -> str | None:
    """The port path of the hub ``port`` is on: ``2-1.3`` -> ``2-1`` -> ``usb2`` ->
    None. None too for anything that is not a USB port path."""
    if re.fullmatch(r"\d+-\d+(\.\d+)*", port):
        bus, _, rest = port.partition("-")
        return f"{bus}-{rest.rpartition('.')[0]}" if "." in rest else f"usb{bus}"
    return None


def _port_order(node: Node):
    """USB ports in their numeric order (2-1.10 after 2-1.9); others by title."""
    port = node.endpoint.props.get("port_path", "") if node.endpoint else ""
    numbers = [int(n) for n in re.findall(r"\d+", port)]
    return (not numbers, numbers, node.title.casefold())


def build(things, parents=None, keep=None, other_title: str = OTHER_DRIVES) -> list[Node]:
    """The trees of ``things`` (Endpoints): the roots, each with its children.

    ``parents`` maps a filesystem's key to the key (sysfs path) of the USB device it
    is on. ``keep(endpoint)`` says whether a thing is shown (default: all); one that is
    not stays, with ``shown`` False, when something shown is under it, and goes
    otherwise.
    """
    parents = parents or {}
    keep = keep or (lambda e: True)
    usb = [t for t in things if not t.is_filesystem]
    nodes = {t.key: Node(t, title(t)) for t in things}
    by_port = {t.props["port_path"]: nodes[t.key] for t in usb if t.props.get("port_path")}
    roots, other = [], Node(None, other_title)
    for t in usb:
        port = parent_port(t.props.get("port_path", ""))
        above = by_port.get(port) if port else None
        (above.children if above is not None else roots).append(nodes[t.key])
    for t in things:
        if t.is_filesystem:
            above = nodes.get(parents.get(t.key, ""))
            if above is not None and not above.endpoint.is_filesystem:
                above.children.append(nodes[t.key])
            else:
                other.children.append(nodes[t.key])
    if other.children:
        roots.append(other)
    return _pruned(roots, keep)


def _pruned(nodes: list[Node], keep) -> list[Node]:
    out = []
    for node in nodes:
        node.children = _pruned(node.children, keep)
        if node.endpoint is not None:
            node.shown = bool(keep(node.endpoint))
        if node.shown and node.endpoint is not None or node.children:
            out.append(node)
    out.sort(key=_port_order)
    return out


def walk(nodes: list[Node], depth: int = 0):
    """Each node with its depth, parents before their children."""
    for node in nodes:
        yield node, depth
        yield from walk(node.children, depth + 1)


def lines(nodes: list[Node], text=lambda node: node.title,
          extra=lambda node: ()) -> list[str]:
    """The tree drawn with box lines: ``text(node)`` for each node, and under it the
    lines ``extra(node)`` gives, indented where its children go."""
    out = []

    def draw(nodes, prefix, top):
        for i, node in enumerate(nodes):
            last = i == len(nodes) - 1
            out.append(text(node) if top else prefix + ("└─ " if last else "├─ ")
                       + text(node))
            inner = "" if top else prefix + ("   " if last else "│  ")
            bar = "│  " if node.children else "   "
            out.extend(inner + bar + line for line in extra(node))
            draw(node.children, inner, False)
    draw(nodes, "", True)
    return out
