# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The "Plugged in now" screen and its "Name it" dialog (spec 14.3, screen 2).

The things come from the window's own watch (:mod:`udevmon.gui.presence`), daemon
or not. Naming a thing saves its device (and its filesystems', since each needs its
own name: spec 5.5), then opens the action editor for it, filled in.
"""

from __future__ import annotations

from .i18n import _

from gi.repository import GLib, Gtk

from .. import config as cfgmod
from ..events import Endpoint, describe
from ..matching import lacks_identity
from . import model, rows
from .app import badge, card, clear, label
from .editor import ActionEditor

#: Strength -> badge kind.
LEVEL_BADGES = {"strong": "ok", "medium": "medium", "weak": "bad"}


def _escape(text: str) -> str:
    return GLib.markup_escape_text(text)


class PluggedPage(Gtk.Box):
    """Screen 2."""

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin=24)
        self.window = window
        head = Gtk.Box(spacing=12)
        head.pack_start(label(_("Plugged in now"), "udevmon-big", wrap=False), False, False, 0)
        self.show_system = Gtk.CheckButton(label=_("Show system disks"))
        self.show_hubs = Gtk.CheckButton(label=_("Show USB hubs"))
        for c in (self.show_system, self.show_hubs):
            c.connect("toggled", lambda *_: self.update(self.window))
            head.pack_end(c, False, False, 0)
        self.pack_start(head, False, False, 0)
        self.pack_start(label(_("Name a thing to make actions run for it. A USB stick shows "
                                "with the filesystems on it; each gets its own name."),
                              "udevmon-dim"), False, False, 0)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.pack_start(self.body, False, False, 0)

    def update(self, window) -> None:
        """List what is plugged in."""
        clear(self.body)
        presence = window.presence
        if presence.problem:
            self.body.pack_start(card(label(presence.problem, "udevmon-warn")),
                                 False, False, 0)
        if window.snapshot.config is None:
            self.body.pack_start(card(label(_("The configuration does not load, so "
                                              "nothing can be named now. See Problems."),
                                            "udevmon-error")), False, False, 0)
        all_rows = rows.thing_rows(window.snapshot.config, presence.things,
                                   parents=presence.parents, system=presence.system)
        shown = [r for r in all_rows
                 if (self.show_hubs.get_active() or not r.hub)
                 and (self.show_system.get_active() or not r.system)]
        hidden = len(all_rows) - len(shown)
        if not shown:
            self.body.pack_start(card(label(_("Nothing is plugged in that udevmon can "
                                              "name."), "udevmon-dim")), False, False, 0)
        listing = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listing.get_style_context().add_class("udevmon-card")
        for r in shown:
            listing.add(self._row(r, all_rows))
        if shown:
            self.body.pack_start(listing, False, False, 0)
        if hidden:
            self.body.pack_start(label(_("{n} system disk(s) and hub(s) not shown.")
                                       .format(n=hidden), "udevmon-dim"), False, False, 0)
        self.show_all()

    def _row(self, r: rows.ThingRow, all_rows) -> Gtk.ListBoxRow:
        line = Gtk.Box(spacing=12, margin=8, margin_start=36 if r.parent else 8)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        icon = "drive-harddisk-symbolic" if r.endpoint.is_filesystem else "media-removable-symbolic"
        line.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.LARGE_TOOLBAR),
                        False, False, 0)
        text.pack_start(label(r.title), False, False, 0)
        if r.state == "named":
            what = _("Named {names}").format(names=", ".join(r.names))
        elif r.state == "ignored":
            what = _("Ignored: nothing runs for it")
        elif r.state == "hub":
            what = _("A USB hub")
        else:
            what = _("Not named: nothing runs for it unless a tag's action allows "
                     "unnamed things")
        if r.tags:
            what += " · " + _("tags: {tags}").format(tags=", ".join(r.tags))
        text.pack_start(label(what, "udevmon-dim"), False, False, 0)
        line.pack_start(text, True, True, 0)
        if r.state == "unnamed":
            button = Gtk.Button(label=_("Name it…"), valign=Gtk.Align.CENTER)
            button.get_style_context().add_class("suggested-action")
            button.connect("clicked", lambda *_: self.name_it(r, all_rows))
            line.pack_end(button, False, False, 0)
        elif r.state in ("named", "ignored"):
            button = Gtk.Button(label=_("Add an action…"), valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda *_: self.window.new_action(
                r.names[0], r.endpoint.is_filesystem))
            line.pack_end(button, False, False, 0)
        if r.state in ("unnamed", "named", "ignored"):
            button.set_sensitive(self.window.snapshot.config is not None)
        if r.system:
            line.pack_end(badge(_("system"), "dim"), False, False, 0)
        row = Gtk.ListBoxRow(activatable=False)
        row.add(line)
        return row

    def name_it(self, r: rows.ThingRow, all_rows) -> None:
        """Open "Name it" for ``r``; once saved, the action editor for it."""
        filesystems = [] if r.endpoint.is_filesystem else \
            [f for f in rows.filesystems_on(all_rows, r.endpoint.key) if f.state == "unnamed"]
        dialog = NameDialog(self.window, r.endpoint, [f.endpoint for f in filesystems])
        named = dialog.ask()
        if named:
            name, is_fs = named
            self.window.new_action(name, is_fs, first=True)


class _Naming:
    """The fields that name one thing: its name and how to recognise it."""

    def __init__(self, dialog, endpoint: Endpoint, taken, *, optional: bool):
        self.endpoint = endpoint
        self.choices, default = model.identify_choices(endpoint)
        self.include = Gtk.CheckButton(label=_("Name it too"), active=True) if optional else None
        self.name = Gtk.Entry(text=model.suggest_name(endpoint, taken), width_chars=24)
        self.radios = []
        group = None
        for i, c in enumerate(self.choices):
            radio = Gtk.RadioButton.new_from_widget(group)
            group = group or radio
            box = Gtk.Box(spacing=8)
            box.pack_start(label(c.label, wrap=False), False, False, 0)
            box.pack_start(badge(_(model.STRENGTH_WORDS[c.level]), LEVEL_BADGES[c.level]),
                           False, False, 0)
            radio.add(box)
            radio.set_tooltip_text(rows.match_words(c.match))
            self.radios.append(radio)
        # a hidden radio holds "nothing chosen" when no choice is pre-selected
        self.none = Gtk.RadioButton.new_from_widget(group)
        if default is None:
            self.none.set_active(True)
        elif self.radios:
            self.radios[default].set_active(True)
        # only now: setting the default must not call a dialog that is not built yet
        for radio in self.radios:
            radio.connect("toggled", lambda *_: dialog.changed())
        self.name.connect("changed", lambda *_: dialog.changed())
        if self.include:
            self.include.connect("toggled", lambda *_: dialog.changed())

    def widget(self, title: str, note: str | None = None) -> Gtk.Box:
        """Its part of the dialog."""
        rows_ = [label(title, "udevmon-card-title")]
        if self.include:
            rows_.append(self.include)
        grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        grid.attach(label(_("Name"), wrap=False), 0, 0, 1, 1)
        grid.attach(self.name, 1, 0, 1, 1)
        grid.attach(label(_("Recognise it by"), wrap=False, ), 0, 1, 1, 1)
        choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for r in self.radios:
            choices.pack_start(r, False, False, 0)
        if not self.radios:
            choices.pack_start(label(_("Nothing to recognise it by."), "udevmon-error"),
                               False, False, 0)
        grid.attach(choices, 1, 1, 1, 1)
        rows_.append(grid)
        if note:
            rows_.append(label(note, "udevmon-dim"))
        return card(*rows_)

    @property
    def wanted(self) -> bool:
        """Whether it is to be named."""
        return self.include is None or self.include.get_active()

    @property
    def choice(self) -> model.Choice | None:
        """The way chosen to recognise it, or None."""
        return next((c for c, r in zip(self.choices, self.radios) if r.get_active()), None)


class NameDialog(Gtk.Dialog):
    """Name ``endpoint`` (and, optionally, the unnamed ``filesystems`` on it)."""

    def __init__(self, window, endpoint: Endpoint, filesystems=()):
        super().__init__(title=_("Name it"), transient_for=window, modal=True)
        self.owner_window = window
        #: the configuration it was opened from; saving is refused if it changed since
        self.snapshot = window.snapshot
        self.cfg = window.snapshot.config or cfgmod.Config()
        self.set_default_size(680, 720)
        self.add_button(_("Cancel"), Gtk.ResponseType.CANCEL)
        self.save = self.add_button(_("Save"), Gtk.ResponseType.OK)
        self.save.get_style_context().add_class("suggested-action")
        taken = set(self.cfg.devices)
        self.main = _Naming(self, endpoint, taken, optional=False)
        taken.add(self.main.name.get_text())
        self.parts = [self.main]
        for fs in filesystems:
            part = _Naming(self, fs, taken, optional=True)
            taken.add(part.name.get_text())
            self.parts.append(part)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin=18)
        box.pack_start(label(describe(endpoint), "udevmon-big"), False, False, 0)
        if lacks_identity(endpoint):
            box.pack_start(label(_("It has no serial number, so nothing tells this unit "
                                   "from another of the same model: choose what to tie "
                                   "it to."), "udevmon-warn"), False, False, 0)
        box.pack_start(self.main.widget(_("This device") if not endpoint.is_filesystem
                                        else _("This filesystem")), False, False, 0)
        for part in self.parts[1:]:
            box.pack_start(part.widget(
                _("Its filesystem: {what}").format(what=describe(part.endpoint)),
                _("Name the filesystem for actions when it is mounted; the USB device "
                  "is for when it is plugged in.")), False, False, 0)
        details = Gtk.Grid(column_spacing=12, row_spacing=6)
        self.description = Gtk.Entry(width_chars=30, placeholder_text=_("optional"))
        self.tags = Gtk.Entry(width_chars=30, placeholder_text=_("comma-separated"))
        known = [r.name for r in rows.tag_rows(window.snapshot)]
        details.attach(label(_("Description"), wrap=False), 0, 0, 1, 1)
        details.attach(self.description, 1, 0, 1, 1)
        details.attach(label(_("Tags"), wrap=False), 0, 1, 1, 1)
        details.attach(self.tags, 1, 1, 1, 1)
        if known:
            details.attach(label(_("Tags in use: {tags}").format(tags=", ".join(known)),
                                 "udevmon-dim"), 1, 2, 1, 1)
        box.pack_start(card(details), False, False, 0)
        self.preview = label("", markup=True)
        box.pack_start(card(label(_("Then"), "udevmon-card-title"), self.preview),
                       False, False, 0)
        self.problem = label("", "udevmon-error")
        box.pack_start(self.problem, False, False, 0)
        self.tags.connect("changed", lambda *_: self.changed())
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.add(box)
        self.get_content_area().pack_start(scroller, True, True, 0)
        self.get_content_area().show_all()
        self.changed()

    def _tags(self) -> list[str]:
        return [t.strip() for t in self.tags.get_text().split(",") if t.strip()]

    def _problems(self) -> list[str]:
        out, names = [], []
        for part in self.parts:
            if not part.wanted:
                continue
            name = part.name.get_text().strip()
            if not cfgmod.NAME_RE.match(name):
                out.append(_("A name may have only letters, digits and _ . -"))
            elif name in self.cfg.devices or name in names:
                out.append(_("The name {name} is taken.").format(name=name))
            names.append(name)
            if part.choice is None:
                out.append(_("Choose how to recognise {name}.").format(name=name or "it"))
        return out

    def changed(self) -> None:
        """Check the fields and say what would then run."""
        problems = self._problems()
        self.problem.set_text(" ".join(dict.fromkeys(problems)))
        self.save.set_sensitive(not problems)
        if problems:
            self.preview.set_text("")
            return
        cfg = self.cfg
        for part in self.parts:
            if part.wanted:
                cfg = rows.with_device(cfg, part.name.get_text().strip(), part.choice.match,
                                       tags=self._tags())
        lines = []
        for part in self.parts:
            if part.wanted:
                runs = rows.would_run(cfg, part.endpoint)
                lines.append(f"<b>{_escape(part.name.get_text().strip())}</b>: " +
                             (_escape("; ".join(runs)) if runs else
                              _escape(_("nothing runs yet; you add an action next"))))
        self.preview.set_markup("\n".join(lines))

    def ask(self) -> tuple[str, bool] | None:
        """Show it until saved or left; the name and is-filesystem of the device to add
        an action to (the filesystem, if one was named), or None."""
        while True:
            answer = self.run()
            if answer != Gtk.ResponseType.OK:
                self.destroy()
                return None
            weak = [p for p in self.parts if p.wanted and rows.needs_confirmation(p.choice)]
            if weak and not self.owner_window.confirm(
                    _("Recognise it so loosely?"),
                    _("{how}: other things that look like it will count as {name} too, "
                      "and run its actions.").format(how=weak[0].choice.label,
                                                     name=weak[0].name.get_text().strip()),
                    _("Name it anyway")):
                continue
            steps = []
            for part in self.parts:
                if part.wanted:
                    # the description is the one thing's; tags go on each part named
                    steps += model.name_steps(part.name.get_text().strip(), part.choice.match,
                                              self.description.get_text().strip()
                                              if part is self.main else "", self._tags())
            chosen = [p for p in self.parts if p.wanted]
            target = next((p for p in chosen if p.endpoint.is_filesystem), chosen[0])
            result = target.name.get_text().strip(), target.endpoint.is_filesystem
            if self.owner_window.save(steps, _("It was not named"), self.snapshot):
                self.destroy()
                return result
