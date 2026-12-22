# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The Overview screen: the daemon's state, recent results, new hardware and problems
(spec 14.3, screen 1)."""

from __future__ import annotations

import time
from .i18n import _

from gi.repository import Gtk

from .. import control
from ..events import Endpoint, describe
from ..matching import resolve
from . import model
from .app import badge, card, clear, label

#: How many recent results the screen lists.
RECENT = 8


def when(epoch: float, now: float | None = None) -> str:
    """A time of day for today's ``epoch``, else a short date and time."""
    now = time.time() if now is None else now
    t, today = time.localtime(epoch), time.localtime(now)
    if t[:3] == today[:3]:
        return time.strftime("%H:%M", t)
    return time.strftime("%d %b %H:%M", t)


def result_line(result: dict) -> tuple[str, str, str, str]:
    """(headline, detail, badge text, badge kind) for one action result (spec 8.6)."""
    who = result.get("device") or _("an unnamed thing")
    event = model.EVENT_WORDS.get(result.get("event", ""), result.get("event", ""))
    head = f"{who} {event} → {result.get('action', '?')}"
    status, failure = result.get("status"), result.get("failure")
    attempts = result.get("attempts", 1)
    tries = _(" after {n} tries").format(n=attempts) if attempts and attempts > 1 else ""
    if status == 0:
        return head, (_("finished") + tries), _("done"), "ok"
    if failure and failure.startswith(("skipped", "detached", "dry run")):
        return head, failure, _("skipped") if failure.startswith("skipped") else _("started"), \
            "dim"
    if status is None:
        return head, (failure or _("no exit status")) + tries, _("failed"), "bad"
    return head, _("exit status {s}").format(s=status) + tries, _("failed"), "bad"


def unnamed_things(cfg, things: list[dict]) -> list[Endpoint]:
    """The things (``{source, key, props}``) that no device names, hubs left out."""
    out = []
    for t in things:
        endpoint = Endpoint(t["source"], t["key"], dict(t.get("props", {})))
        if cfg is not None and not model.is_hub(endpoint) \
                and not resolve(cfg, endpoint.props).named:
            out.append(endpoint)
    return out


class OverviewPage(Gtk.Box):
    """Screen 1."""

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                         margin=24)
        self.window = window
        self.banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self.banner.get_style_context().add_class("udevmon-card")
        self.pack_start(self.banner, False, False, 0)

        columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        self.pack_start(columns, True, True, 0)
        self.activity = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.activity.connect("row-activated", self._show_output)
        activity_card = card(label(_("Recent activity"), "udevmon-card-title"),
                             self.activity)
        columns.pack_start(activity_card, True, True, 0)
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        side.set_size_request(340, -1)
        columns.pack_start(side, False, False, 0)
        self.hardware = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.problems = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        side.pack_start(card(self.hardware), False, False, 0)
        side.pack_start(card(self.problems), False, False, 0)

    # -- drawing --------------------------------------------------------------------
    def update(self, window) -> None:
        """Draw the screen from the window's state."""
        state = window.link.state
        self._banner(state, window.snapshot)
        self._activity(state.results)
        self._hardware(window.snapshot, state)
        self._problems(window.snapshot)
        self.show_all()

    def _banner(self, state, snapshot) -> None:
        clear(self.banner)
        ctx = self.banner.get_style_context()
        ctx.remove_class("udevmon-banner-paused")
        cfg = snapshot.config
        counts = _("watching {d} device(s) and {a} action(s)").format(
            d=len(cfg.devices), a=len(cfg.actions)) if cfg else ""
        button = None
        if state.state == "running":
            dot, title = "udevmon-ok", _("Running: ") + counts
            sub = _("Settings in {path}").format(path=snapshot.main)
            button = self._pause_button()
        elif state.state == "paused":
            ctx.add_class("udevmon-banner-paused")
            until = state.status.get("until")
            dot = "udevmon-warn"
            title = (_("Paused until {t}: no actions will run").format(t=when(until))
                     if until else _("Paused until you resume: no actions will run"))
            sub = _("Devices are still watched; nothing runs for what you plug in "
                    "meanwhile.")
            button = Gtk.Button(label=_("Resume now"))
            button.get_style_context().add_class("suggested-action")
            button.connect("clicked", lambda *_: self._call(self.window.link.resume))
        elif state.state == "incompatible":
            dot = "udevmon-warn"
            title = _("udevmon is running, but this window cannot talk to it")
            sub = state.message
            button = Gtk.Button(label=_("Background service…"))
            button.connect("clicked", lambda *_: self.window.show_page("service"))
        elif state.state == "other-config":
            dot = "udevmon-warn"
            title = _("udevmon is running with another configuration")
            sub = _("It uses {other}; this window shows {mine}.").format(
                other=state.status.get("config", "?"), mine=snapshot.main)
        else:
            dot, title = "udevmon-off", _("udevmon isn't running")
            sub = _("Nothing runs for devices you plug in until the background service "
                    "is started.")
            button = Gtk.Button(label=_("Set it up…"))
            button.connect("clicked", lambda *_: self.window.show_page("service"))
        self.banner.pack_start(label("●", "udevmon-dot", dot, wrap=False),
                               False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.pack_start(label(title, "udevmon-card-title"), False, False, 0)
        text.pack_start(label(sub, "udevmon-dim"), False, False, 0)
        self.banner.pack_start(text, True, True, 0)
        if button is not None:
            button.set_valign(Gtk.Align.CENTER)
            self.banner.pack_end(button, False, False, 0)

    def _pause_button(self) -> Gtk.MenuButton:
        button = Gtk.MenuButton(label=_("Pause actions…"))
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin=6)
        for text, seconds in ((_("For 15 minutes"), 900), (_("For 1 hour"), 3600),
                              (_("For 4 hours"), 4 * 3600), (_("Until I resume"), None)):
            item = Gtk.ModelButton(text=text)
            item.connect("clicked", lambda _b, s=seconds: self._call(self.window.link.pause, s))
            box.pack_start(item, False, False, 0)
        box.show_all()
        popover.add(box)
        button.set_popover(popover)
        return button

    def _call(self, fn, *args) -> None:
        try:
            fn(*args)
        except (control.NotRunning, control.Refused, control.ProtocolError, OSError) as e:
            self.window.error(_("The daemon did not do it"), str(getattr(e, "message", e)))

    def _activity(self, results: list) -> None:
        clear(self.activity)
        if not results:
            row = Gtk.ListBoxRow(activatable=False)
            row.add(label(_("Nothing has run yet. Results appear here as your actions "
                            "run."), "udevmon-dim", ))
            self.activity.add(row)
            return
        for result in results[:RECENT]:
            head, detail, text, kind = result_line(result)
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12,
                           margin_top=6, margin_bottom=6)
            line.pack_start(label(when(result.get("time", 0)), "udevmon-dim", wrap=False),
                            False, False, 0)
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            words.pack_start(label(head), False, False, 0)
            if result.get("output") and kind == "bad":
                detail += " · " + _("show output")
            words.pack_start(label(detail, "udevmon-dim"), False, False, 0)
            line.pack_start(words, True, True, 0)
            line.pack_end(badge(text, kind), False, False, 0)
            row = Gtk.ListBoxRow(activatable=bool(result.get("output")))
            row.result = result
            row.add(line)
            self.activity.add(row)

    def _show_output(self, _box, row) -> None:
        result = getattr(row, "result", None)
        if not result:
            return
        dialog = Gtk.Dialog(title=_("Output of {a}").format(a=result.get("action")),
                            transient_for=self.window, modal=True)
        dialog.add_button(_("Close"), Gtk.ResponseType.CLOSE)
        dialog.set_default_size(640, 360)
        view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.CHAR)
        view.get_buffer().set_text("\n".join(result.get("output") or ()))
        scroller = Gtk.ScrolledWindow(vexpand=True)
        scroller.add(view)
        dialog.get_content_area().pack_start(scroller, True, True, 0)
        dialog.show_all()
        dialog.run()
        dialog.destroy()

    def _hardware(self, snapshot, state) -> None:
        clear(self.hardware)
        self.hardware.pack_start(label(_("New hardware"), "udevmon-card-title"),
                                 False, False, 0)
        if state.state not in ("running", "paused"):
            self.hardware.pack_start(label(_("Things you plug in show here while "
                                             "udevmon runs."), "udevmon-dim"),
                                     False, False, 0)
            return
        new = unnamed_things(snapshot.config, state.arrivals)
        if not new:
            self.hardware.pack_start(label(_("Nothing new without a name since this "
                                             "window opened."), "udevmon-dim"),
                                     False, False, 0)
            return
        names = ", ".join(describe(e) for e in new[-3:])
        more = _(" and {n} more").format(n=len(new) - 3) if len(new) > 3 else ""
        self.hardware.pack_start(label(_("Plugged in and not named yet: {names}{more}. "
                                         "Only a tag's action that allows unnamed things "
                                         "runs for them until you name them.")
                                       .format(names=names, more=more), "udevmon-dim"),
                                 False, False, 0)
        button = Gtk.Button(label=_("Name it\u2026"), halign=Gtk.Align.START)
        button.get_style_context().add_class("suggested-action")
        button.connect("clicked", lambda *_: self.window.show_page("plugged"))
        self.hardware.pack_start(button, False, False, 0)

    def _problems(self, snapshot) -> None:
        clear(self.problems)
        self.problems.pack_start(label(_("Problems"), "udevmon-card-title"), False, False, 0)
        if snapshot.config is None:
            shown = [("error", f.message) for f in snapshot.errors]
        else:
            shown = [(f.level, f.message) for f in snapshot.findings]
        if not shown:
            self.problems.pack_start(label(_("None: the configuration is fine."),
                                           "udevmon-dim"), False, False, 0)
            return
        words = {"error": (_("Error"), "udevmon-error"), "warning": (_("Warning"),
                                                                   "udevmon-warn"),
                 "note": (_("Note"), "udevmon-dim")}
        for level, message in shown[:2]:
            title, cls = words.get(level, (level, "udevmon-dim"))
            text = escape(message)
            self.problems.pack_start(label(f"<b>{title}</b> · {text}", markup=True),
                                     False, False, 0)
        if len(shown) > 2:
            button = Gtk.Button(label=_("Show all {n}").format(n=len(shown)),
                                halign=Gtk.Align.START)
            button.connect("clicked", lambda *_: self.window.show_page("problems"))
            self.problems.pack_start(button, False, False, 0)


def escape(text: str) -> str:
    """``text`` made safe for Pango markup."""
    from gi.repository import GLib
    return GLib.markup_escape_text(text)
