# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The background service and the computer, as the GUI's service screen shows them
(spec 14.3). No GTK; ``systemctl --user`` and D-Bus are asked, nothing else.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass

from .. import service
from .i18n import _


@dataclass(frozen=True)
class ServiceState:
    """The systemd user unit ``udevmon.service``."""
    installed: bool                 #: the unit file exists in the user's unit folder
    active: bool                    #: it is running
    enabled: bool                   #: it starts when the user logs in


def _systemctl(*args: str) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True,
                              text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


def service_state() -> ServiceState:
    """The unit's state now (``systemctl --user is-active`` and ``is-enabled``)."""
    installed = (service.unit_dir() / "udevmon.service").exists()
    if not installed:
        return ServiceState(False, False, False)
    active = _systemctl("is-active", "udevmon.service")
    enabled = _systemctl("is-enabled", "udevmon.service")
    return ServiceState(True, bool(active and active.stdout.strip() == "active"),
                        bool(enabled and enabled.stdout.strip() == "enabled"))


def start(at_login: bool, config=None) -> None:
    """Install the unit (``service install``, with ``--config config`` when given),
    start it, and make it start at login or not."""
    service.install(None, now=True, config=config)
    if not at_login:
        _systemctl("disable", "udevmon.service")


def stop_and_remove() -> str:
    """Stop, disable and remove the unit (``service uninstall``); its outcome
    (``removed``, ``absent`` or ``foreign``)."""
    return service.uninstall(None)[0]


def restart() -> None:
    """Restart the running unit (``systemctl --user restart``), so it runs the udevmon
    installed now."""
    _systemctl("restart", "udevmon.service")


def set_at_login(on: bool) -> None:
    """Make the installed unit start at login, or not (``systemctl --user enable`` or
    ``disable``), without starting or stopping it now."""
    _systemctl("enable" if on else "disable", "udevmon.service")


def _bus_has(bus_type, name: str) -> bool:
    from gi.repository import Gio, GLib
    try:
        bus = Gio.bus_get_sync(bus_type, None)
        reply = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                              "org.freedesktop.DBus", "NameHasOwner",
                              GLib.Variant("(s)", (name,)), GLib.VariantType("(b)"),
                              Gio.DBusCallFlags.NONE, 2000, None)
        if reply.unpack()[0]:
            return True
        reply = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                              "org.freedesktop.DBus", "ListActivatableNames", None,
                              GLib.VariantType("(as)"), Gio.DBusCallFlags.NONE, 2000, None)
        return name in reply.unpack()[0]
    except GLib.Error:
        return False


def checks() -> list[tuple[bool, str]]:
    """What the computer offers udevmon, as (fine, sentence): a systemd user session,
    udisks2 (mounted drives) and desktop notifications."""
    from gi.repository import Gio
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    systemd = bool(runtime) and os.path.isdir(os.path.join(runtime, "systemd"))
    udisks = _bus_has(Gio.BusType.SYSTEM, "org.freedesktop.UDisks2")
    notes = _bus_has(Gio.BusType.SESSION, "org.freedesktop.Notifications")
    return [
        (systemd, _("systemd user session available") if systemd else
         _("no systemd user session: start udevmon some other way (udevmon run)")),
        (udisks, _("udisks2 available: mounted drives can be watched") if udisks else
         _("udisks2 not found: only USB devices can be watched, not mounted drives")),
        (notes, _("desktop notifications available") if notes else
         _("no desktop notifications: failures are only shown here")),
    ]
