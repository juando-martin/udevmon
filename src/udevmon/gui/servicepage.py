# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The Background service screen: start, stop and autostart the daemon, the menu
launcher, and what this computer offers (spec 14.3, screen 6)."""

from __future__ import annotations

from .i18n import _

import time

from gi.repository import Gtk

from .. import __version__
from . import launcher, system
from .app import card, clear, label


#: While the screen is shown, ask ``systemctl`` again after this many seconds (a
#: change made outside the GUI then shows at the next redraw, such as the status poll).
STALE_SECONDS = 10


class ServicePage(Gtk.Box):
    """Screen 6."""

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin=36)
        self.window = window
        self._checks = None
        self._busy = False
        self._unit = None           # the unit's state as last asked (systemctl)
        self._seen = None           # the daemon's state then
        self._asked = 0.0           # when (time.monotonic)
        self._want_at_login = True  # the box's state before the service is installed

    def refresh_unit(self) -> None:
        """Ask ``systemctl`` about the unit again at the next draw (the screen is shown,
        or the user changed it)."""
        self._unit = None

    def update(self, window) -> None:
        """Draw the screen from the unit's and the daemon's state. ``systemctl`` is
        asked only when the daemon's state changed, :meth:`refresh_unit` was called,
        or the screen is shown and its answer is :data:`STALE_SECONDS` old; not on
        every redraw (which events and the status poll cause)."""
        if self._busy:
            return
        clear(self)
        daemon = window.link.state.state
        stack = getattr(window, "stack", None)
        shown = stack is not None and stack.get_visible_child_name() == "service"
        if self._unit is None or daemon != self._seen or \
                (shown and time.monotonic() - self._asked > STALE_SECONDS):
            self._unit, self._seen = system.service_state(), daemon
            self._asked = time.monotonic()
        state = self._unit
        link = window.link.state
        running = daemon in ("running", "paused", "incompatible")
        # the service runs another udevmon than this window: a restart picks up this one
        other = daemon == "incompatible" or (
            running and link.status.get("version") not in (None, __version__))
        title = (_("udevmon is running") if running
                 else _("udevmon isn’t running yet") if not state.installed
                 else _("udevmon is stopped"))
        lead = (_("It watches your USB devices and drives in the background, and runs "
                  "your actions even when this window is closed.") if running else
                _("udevmon needs a small background service to notice devices and run "
                  "your actions. You can set things up first; nothing runs until the "
                  "service is started."))
        self.pack_start(label(title, "udevmon-big"), False, False, 0)
        self.pack_start(label(lead, "udevmon-dim"), False, False, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        dot = "udevmon-ok" if running else "udevmon-off"
        row.pack_start(label("●", "udevmon-dot", dot, wrap=False), False, False, 0)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        if state.installed:
            head = (_("Background service: running") if state.active
                    else _("Background service: installed, not running"))
        else:
            head = _("Background service: not installed")
        if daemon == "incompatible":
            sub = link.message
        elif running and not state.active:
            sub = _("A udevmon started some other way is running (not the service).")
        elif other:
            sub = _("Version {v}; this window is {mine}: restart it to use {mine}.").format(
                v=link.status.get("version", "?"), mine=__version__)
        elif running:
            sub = _("Version {v}").format(v=link.status.get("version", "?"))
        else:
            sub = _("Nothing will run for devices you plug in.")
        words.pack_start(label(head, "udevmon-card-title"), False, False, 0)
        words.pack_start(label(sub, "udevmon-dim"), False, False, 0)
        row.pack_start(words, True, True, 0)
        if state.active:
            button = Gtk.Button(label=_("Stop and remove"))
            button.connect("clicked", lambda *_: self._run(system.stop_and_remove))
        else:
            button = Gtk.Button(label=_("Start udevmon"))
            button.get_style_context().add_class("suggested-action")
            button.connect("clicked", lambda *_: self._run(
                system.start, self.at_login.get_active(), window.config_option))
            button.set_sensitive(not running)
        button.set_valign(Gtk.Align.CENTER)
        row.pack_end(button, False, False, 0)
        if state.active and other:
            restart = Gtk.Button(label=_("Restart"), valign=Gtk.Align.CENTER)
            restart.get_style_context().add_class("suggested-action")
            restart.connect("clicked", lambda *_: self._run(system.restart))
            row.pack_end(restart, False, False, 0)

        self.at_login = Gtk.CheckButton(label=_("Start automatically when I log in"))
        self.at_login.set_active(state.enabled if state.installed else self._want_at_login)
        if state.installed:
            self.at_login.connect("toggled", lambda b: self._run(system.set_at_login,
                                                                 b.get_active()))
        else:                       # only remembered (a redraw must not undo it) until Start
            self.at_login.connect("toggled", lambda b: setattr(
                self, "_want_at_login", b.get_active()))
        menu = Gtk.CheckButton(label=_("Show udevmon in the applications menu"))
        menu.set_active(launcher.desktop_path().exists())
        menu.connect("toggled", self._launcher)
        self.pack_start(card(row, self.at_login, menu, spacing=12), False, False, 0)

        if self._checks is None:
            self._checks = system.checks()
        rows = [label(_("Checked on this computer"), "udevmon-card-title")]
        for fine, text in self._checks:
            mark = "✓" if fine else "–"
            rows.append(label(f"{mark}  {text}", "udevmon-ok" if fine else "udevmon-dim"))
        self.pack_start(card(*rows), False, False, 0)

        expander = Gtk.Expander(label=_("What this does"))
        expander.add(label(_("It installs a systemd user service that runs as you, never "
                             "as root. It is the same as running:\n"
                             "    udevmon service install --now"), "udevmon-dim",
                           selectable=True))
        self.pack_start(expander, False, False, 0)
        self.show_all()

    def _run(self, fn, *args) -> None:
        self._busy = True
        try:
            fn(*args)
        except (OSError, ValueError) as e:      # ValueError: a path a unit cannot hold
            self.window.error(_("That did not work"), str(e))
        finally:
            self._busy = False
        self.refresh_unit()
        self.window.link.refresh()
        self.window.update()

    def _launcher(self, button) -> None:
        try:
            if button.get_active():
                launcher.install(self.window.config_option)
            else:
                launcher.uninstall()
        except (OSError, ValueError) as e:      # ValueError: a path it cannot hold
            self.window.error(_("The menu entry could not be changed"), str(e))
            self.window.update()                # the box shows what is really there
