# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The GUI's fonts: the styles that apply the fonts saved in :mod:`udevmon.gui.prefs`,
and the Fonts dialog that chooses them (spec 14.4).

Each font is set on the windows and dialogs, and the widgets inside take it from
there, so sizes given relative to it (the titles' ``1.5em``) follow it. Code (the
command boxes, the preview, output) uses the ``monospace`` style class.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk, Pango  # noqa: E402

from . import prefs  # noqa: E402
from .i18n import _  # noqa: E402

#: The nodes the text font is set on, every kind of top-level the GUI shows.
TOPLEVELS = ("window", "dialog", "messagedialog", "popover", "menu", "tooltip")

#: role -> the CSS selector its font applies to.
SELECTORS = {"text": ", ".join(TOPLEVELS), "titles": ".udevmon-big",
             "code": ".monospace, .monospace *"}

#: How far above the application's own styles (``STYLE_PROVIDER_PRIORITY_APPLICATION``)
#: the chosen fonts go, so that they win over them.
ABOVE_APPLICATION = 1

_provider: Gtk.CssProvider | None = None


def declarations(font: str) -> str:
    """The CSS for the Pango font description ``font``: only the parts it gives
    (a font without a size keeps the size it would have had)."""
    desc = Pango.FontDescription.from_string(font)
    mask = desc.get_set_fields()
    out = []
    if mask & Pango.FontMask.FAMILY and desc.get_family():
        family = desc.get_family().replace("\\", "\\\\").replace('"', '\\"')
        out.append(f'font-family: "{family}";')
    if mask & Pango.FontMask.SIZE and desc.get_size() > 0:
        size = desc.get_size() / Pango.SCALE
        unit = "px" if desc.get_size_is_absolute() else "pt"
        out.append(f"font-size: {size:g}{unit};")
    if mask & Pango.FontMask.WEIGHT:
        out.append(f"font-weight: {int(desc.get_weight())};")
    if mask & Pango.FontMask.STYLE:
        style = {Pango.Style.ITALIC: "italic", Pango.Style.OBLIQUE: "oblique"}
        out.append(f"font-style: {style.get(desc.get_style(), 'normal')};")
    return " ".join(out)


def css(fonts: dict[str, str]) -> str:
    """The style sheet for ``fonts`` (role -> font description); empty for none."""
    return "\n".join(f"{SELECTORS[role]} {{ {declarations(fonts[role])} }}"
                     for role in prefs.ROLES if fonts.get(role))


def apply(fonts: dict[str, str]) -> None:
    """Make ``fonts`` the GUI's fonts now, in every window (the desktop's fonts for
    the roles left out)."""
    global _provider
    screen = Gdk.Screen.get_default()
    if _provider is None:
        _provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            screen, _provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + ABOVE_APPLICATION)
    _provider.load_from_data(css(fonts).encode())


class FontsDialog(Gtk.Dialog):
    """Choose the GUI's fonts: each applies at once and is saved when chosen."""

    #: role -> its name in the dialog
    LABELS = {"text": _("Text"), "titles": _("Titles"), "code": _("Commands and output")}
    #: role -> what its "no choice" box says
    DEFAULTS = {"text": _("Use the desktop’s font"),
                "titles": _("Use the text font, bold and larger"),
                "code": _("Use the desktop’s monospace font")}

    def __init__(self, window, *, save=prefs.save, load=prefs.load):
        super().__init__(title=_("Fonts"), transient_for=window, modal=True)
        self.owner_window, self._save = window, save
        self.fonts = dict(load())
        self.add_button(_("Use the desktop’s fonts"), Gtk.ResponseType.REJECT)
        self.add_button(_("Close"), Gtk.ResponseType.CLOSE)
        grid = Gtk.Grid(row_spacing=10, column_spacing=16, margin=18)
        self.same, self.button = {}, {}
        settings = Gtk.Settings.get_default()
        desktop = settings.get_property("gtk-font-name") if settings else "Sans 10"
        for row, role in enumerate(prefs.ROLES):
            name = Gtk.Label(label=self.LABELS[role], xalign=0)
            name.get_style_context().add_class("udevmon-card-title")
            same = Gtk.CheckButton(label=self.DEFAULTS[role])
            button = Gtk.FontButton(use_font=True, use_size=False,
                                    font=self.fonts.get(role) or self._shown(role, desktop))
            if role == "code":
                button.set_filter_func(lambda family, face: family.is_monospace())
            same.set_active(role not in self.fonts)
            button.set_sensitive(role in self.fonts)
            same.connect("toggled", self._toggled, role)
            button.connect("font-set", self._chosen, role)
            grid.attach(name, 0, row * 2, 2, 1)
            grid.attach(same, 0, row * 2 + 1, 1, 1)
            grid.attach(button, 1, row * 2 + 1, 1, 1)
            self.same[role], self.button[role] = same, button
        sample = Gtk.Label(label=_("Changes show at once in every window and are kept "
                                   "for next time."), xalign=0, wrap=True)
        sample.get_style_context().add_class("udevmon-dim")
        grid.attach(sample, 0, len(prefs.ROLES) * 2, 2, 1)
        self.get_content_area().add(grid)
        self.problem = Gtk.Label(xalign=0, wrap=True)
        self.problem.get_style_context().add_class("udevmon-error")
        self.get_content_area().add(self.problem)

    @staticmethod
    def _shown(role: str, desktop: str) -> str:
        """What the button shows before a font is chosen for ``role``."""
        desc = Pango.FontDescription.from_string(desktop)
        if role == "code":
            desc.set_family("Monospace")
        elif role == "titles":
            desc.set_weight(Pango.Weight.BOLD)
            if desc.get_size() > 0:
                desc.set_size(int(desc.get_size() * 1.5))
        return desc.to_string()

    def _toggled(self, check, role: str) -> None:
        self.button[role].set_sensitive(not check.get_active())
        if check.get_active():
            self.fonts.pop(role, None)
        else:
            self.fonts[role] = self.button[role].get_font()
        self._changed()

    def _chosen(self, button, role: str) -> None:
        if self.same[role].get_active():            # the desktop's font is ticked
            return
        self.fonts[role] = button.get_font()
        self._changed()

    def _changed(self) -> None:
        """Apply the fonts and save them; say so if they could not be saved."""
        apply(self.fonts)
        try:
            self._save(self.fonts)
            self.problem.set_text("")
            self.problem.hide()
        except (OSError, ValueError) as e:
            self.problem.set_text(_("Shown now, but not kept for next time: {e}")
                                  .format(e=e))
            self.problem.show()

    def choose(self) -> None:
        """Show the dialog until it is closed. "Use the desktop's fonts" clears every
        choice (and saves that)."""
        self.show_all()
        self.problem.hide()
        while self.run() == Gtk.ResponseType.REJECT:
            for role in prefs.ROLES:
                self.same[role].set_active(True)     # each clears and saves
        self.destroy()
