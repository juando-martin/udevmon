# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""What is plugged in now, watched by the GUI itself (spec 14.4): the daemon's own
sources (udev for USB devices, udisks2 for filesystems) on the GUI's main loop, as
``scan`` does, so the "Plugged in now" screen works with or without a daemon. GLib
only, no GTK.
"""

from __future__ import annotations

from ..events import Endpoint, Event
from .i18n import _

#: Milliseconds after an event to list the things again.
SETTLE_MS = 1500


class Presence:
    """Keeps the things present now and calls ``changed()`` when they change.

    ``things`` lists them all, system filesystems included; ``system`` holds the keys
    of those; ``parents`` maps a filesystem's key to the sysfs path of the USB device
    it is on, when it is on one. ``problem`` says why a source could not start.
    """

    def __init__(self, changed, udev_filters=("usb/usb_device",)):
        self.changed = changed
        self.udev_filters = tuple(udev_filters)
        self.things: list[Endpoint] = []
        self.system: set[str] = set()
        self.parents: dict[str, str] = {}
        self.problem = ""
        self._udev = None
        self._udisks = None
        self._later = None
        self._looked_up: dict[str, str | None] = {}

    def start(self) -> None:
        """Start watching, and list what is there now."""
        from ..sources.udev import UdevSource
        from ..sources.udisks import UdisksSource
        problems = []
        try:
            self._udev = UdevSource(self.udev_filters)
            self._udev.start(self._event)
        except Exception as e:                  # pyudev missing, no netlink
            self._udev = None
            problems.append(_("USB devices cannot be watched ({e})").format(e=e))
        try:
            # announcing what is there says when udisks2 has been read
            self._udisks = UdisksSource(announce_present=True, include_system=True)
            self._udisks.start(self._event)
        except Exception as e:                  # no system bus
            self._udisks = None
            problems.append(_("drives cannot be watched ({e})").format(e=e))
        self.problem = "; ".join(problems)
        self.refresh()

    def stop(self) -> None:
        """Stop watching."""
        from gi.repository import GLib
        if self._later is not None:
            GLib.source_remove(self._later)
            self._later = None
        for source in (self._udev, self._udisks):
            if source is not None:
                source.stop()
        self._udev = self._udisks = None

    def _event(self, event: Event) -> None:
        """Something changed: list again now, and once more a moment later (udisks2
        shows a new stick's filesystems after udev shows the stick, and sends no
        event for one that is not mounted)."""
        from gi.repository import GLib
        self.refresh()
        if self._later is not None:
            GLib.source_remove(self._later)
        self._later = GLib.timeout_add(SETTLE_MS, self._settled)

    def _settled(self) -> bool:
        self._later = None
        self.refresh()
        return False

    def refresh(self) -> None:
        """List the things again from the sources and call ``changed()``."""
        from ..sources.udisks import usb_parent
        usb = self._udev.present() if self._udev else []
        fs = self._udisks.present(include_system=True) if self._udisks else []
        plain = {e.key for e in self._udisks.present(include_system=False)} \
            if self._udisks else set()
        self.system = {e.key for e in fs if e.key not in plain}
        for e in fs:                            # looked up once per filesystem
            if e.key not in self._looked_up and e.props.get("devnode"):
                self._looked_up[e.key] = usb_parent(e.props["devnode"])
        keys = {e.key for e in fs}
        self._looked_up = {k: v for k, v in self._looked_up.items() if k in keys}
        self.parents = {k: v for k, v in self._looked_up.items() if v}
        self.things = [*usb, *fs]
        self.changed()
