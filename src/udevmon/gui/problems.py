# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The Problems screen: what ``udevmon check`` says, each with what it is about
(spec 14.3, screen 5)."""

from __future__ import annotations

from .i18n import _

from gi.repository import GLib, Gtk

from .. import config as cfgmod
from .app import card, clear, label

#: Level -> (heading, style class), in the order they are listed.
LEVELS = {"error": (_("Errors: the configuration does not load"), "udevmon-error"),
          "warning": (_("Warnings"), "udevmon-warn"),
          "note": (_("Notes"), "udevmon-dim")}

#: Subject kind -> its name in words.
KIND_WORDS = {"device": _("device"), "tag": _("tag"), "action": _("action"),
              "daemon": _("daemon settings"), "file": _("file")}


def about(main, finding) -> str:
    """What ``finding`` concerns, in words ("" for the whole configuration)."""
    parts = []
    for s in finding.subjects:
        what = KIND_WORDS.get(s.kind, s.kind)
        where = ""
        if s.file is not None and main is not None and s.file != main:
            where = _(" in {f}").format(f=cfgmod.file_label(main, s.file))
        parts.append(f"{what} “{s.name}”{where}" if s.name else f"{what}{where}")
    return ", ".join(parts)


class ProblemsPage(Gtk.Box):
    """Screen 5."""

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin=24)

    def update(self, window) -> None:
        """List the findings of the window's snapshot."""
        clear(self)
        snap = window.snapshot
        findings = snap.errors if snap.config is None else snap.findings
        self.pack_start(label(_("Problems"), "udevmon-big"), False, False, 0)
        if not findings:
            self.pack_start(label(_("None: the configuration loads and udevmon has "
                                    "nothing to point out."), "udevmon-dim"),
                            False, False, 0)
            self.show_all()
            return
        for level, (heading, cls) in LEVELS.items():
            mine = [f for f in findings if f.level == level]
            if not mine:
                continue
            rows = [label(f"{heading} ({len(mine)})", "udevmon-card-title", cls)]
            for f in mine:
                subject = about(snap.main, f)
                text = GLib.markup_escape_text(f.message)
                if subject:
                    text += "\n<small>" + GLib.markup_escape_text(
                        _("About: ") + subject) + "</small>"
                rows.append(label(text, markup=True, selectable=True))
            self.pack_start(card(*rows, spacing=12), False, False, 0)
        self.show_all()
