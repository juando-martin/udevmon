# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The "Devices and tags" screen and its dialogs (spec 14.3, screen 3), and the
Actions screen that lists every action for the editor."""

from __future__ import annotations

from .i18n import _

from gi.repository import GLib, Gtk

from ..matching import matches, strength
from . import model, rows
from .app import badge, card, clear, label
from .editor import ActionEditor
from .plugged import LEVEL_BADGES


def _escape(text: str) -> str:
    return GLib.markup_escape_text(text)


def _owned(owner: str | None) -> list[Gtk.Widget]:
    return [badge(_("managed by {owner}").format(owner=owner), "dim")] if owner else []


def _line(title: str, detail: str, badges, button: Gtk.Button | None) -> Gtk.ListBoxRow:
    box = Gtk.Box(spacing=12, margin=8)
    text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    head = Gtk.Box(spacing=8)
    head.pack_start(label(title, "udevmon-card-title", wrap=False), False, False, 0)
    for b in badges:
        head.pack_start(b, False, False, 0)
    text.pack_start(head, False, False, 0)
    if detail:
        text.pack_start(label(detail, "udevmon-dim"), False, False, 0)
    box.pack_start(text, True, True, 0)
    if button is not None:
        button.set_valign(Gtk.Align.CENTER)
        box.pack_end(button, False, False, 0)
    row = Gtk.ListBoxRow(activatable=False)
    row.add(box)
    return row


def _listing(rows_) -> Gtk.ListBox:
    box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    box.get_style_context().add_class("udevmon-card")
    for r in rows_:
        box.add(r)
    return box


def _head(title: str, button: Gtk.Button | None = None) -> Gtk.Box:
    head = Gtk.Box(spacing=12)
    head.pack_start(label(title, "udevmon-big", wrap=False), False, False, 0)
    if button is not None:
        head.pack_end(button, False, False, 0)
    return head


def _unloaded(box: Gtk.Box, window) -> bool:
    """Say so when the configuration does not load (nothing can be edited then)."""
    if window.snapshot.config is not None:
        return False
    box.pack_start(card(label(_("The configuration does not load, so nothing can be "
                                "changed here. See Problems."), "udevmon-error")),
                   False, False, 0)
    return True


class DevicesPage(Gtk.Box):
    """Screen 3."""

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin=24)
        self.window = window

    def update(self, window) -> None:
        """List the devices and tags."""
        clear(self)
        self.pack_start(_head(_("Devices")), False, False, 0)
        if _unloaded(self, window):
            self.show_all()
            return
        snap = window.snapshot
        devices = rows.device_rows(snap, window.presence.things)
        if devices:
            self.pack_start(_listing(self._device(r) for r in devices), False, False, 0)
        else:
            self.pack_start(label(_("No devices named yet: name one in Plugged in now."),
                                  "udevmon-dim"), False, False, 0)
        new_tag = Gtk.Button(label=_("New tag…"))
        new_tag.connect("clicked", lambda *_: TagDialog(window, None, "").edit())
        self.pack_start(_head(_("Tags"), new_tag), False, False, 12)
        tags = rows.tag_rows(snap)
        if tags:
            self.pack_start(_listing(self._tag(r) for r in tags), False, False, 0)
        else:
            self.pack_start(label(_("No tags yet. A tag groups devices, or picks things by "
                                    "a rule, for actions shared by all of them."),
                                  "udevmon-dim"), False, False, 0)
        self.show_all()

    def _device(self, r: rows.DeviceRow) -> Gtk.ListBoxRow:
        d = r.device
        parts = [d.description] if d.description else []
        parts.append(_("Recognised by {how}").format(how=rows.match_words(d.match)))
        if d.tags:
            parts.append(_("tags: {tags}").format(tags=", ".join(d.tags)))
        parts.append(_("actions: {names}").format(names=", ".join(r.actions))
                     if r.actions else _("no actions of its own"))
        badges = [badge(_(model.STRENGTH_WORDS[r.level]), LEVEL_BADGES[r.level])]
        if d.status != "active":
            badges.append(badge(_(model.STATUS_WORDS[d.status]), "medium"))
        if r.present:
            badges.append(badge(_("plugged in"), "ok"))
        badges += _owned(r.owner)
        button = Gtk.Button(label=_("Edit…") if not r.owner else _("Show…"))
        button.connect("clicked", lambda *_: DeviceDialog(self.window, d, r.owner).edit())
        return _line(d.name, " · ".join(parts), badges, button)

    def _tag(self, r: rows.TagRow) -> Gtk.ListBoxRow:
        parts = [r.description] if r.description else []
        parts.append(_("Rule: {rule}").format(rule=r.rule))
        if r.members:
            parts.append(_("given to: {names}").format(names=", ".join(r.members)))
        parts.append(_("actions: {names}").format(names=", ".join(r.actions))
                     if r.actions else _("no actions"))
        badges = [badge(_("runs for unnamed things"), "bad")] if r.unnamed else []
        badges += _owned(r.owner)
        button = Gtk.Button(label=_("Edit…") if not r.owner else _("Show…"))
        tag = self.window.snapshot.config.tags.get(r.name)
        button.connect("clicked", lambda *_: TagDialog(self.window, tag, r.name,
                                                       r.owner).edit())
        return _line(r.name, " · ".join(parts), badges, button)


class _Form(Gtk.Dialog):
    """A dialog of labelled fields with Cancel, an optional Remove, and Save."""

    REMOVE = 1

    def __init__(self, window, title: str, owner: str | None, removable: bool):
        super().__init__(title=title, transient_for=window, modal=True)
        self.owner_window, self.owner = window, owner
        #: the configuration it was opened from; saving is refused if it changed since
        self.snapshot = window.snapshot
        self.set_default_size(560, -1)
        self.add_button(_("Cancel"), Gtk.ResponseType.CANCEL)
        if removable and not owner:
            self.add_button(_("Remove"), self.REMOVE).get_style_context().add_class(
                "destructive-action")
        save = self.add_button(_("Save"), Gtk.ResponseType.OK)
        save.get_style_context().add_class("suggested-action")
        save.set_sensitive(not owner)
        self.grid = Gtk.Grid(column_spacing=12, row_spacing=10, margin=18)
        self.get_content_area().pack_start(self.grid, True, True, 0)
        self._row = 0
        if owner:
            self.field(None, label(_("Managed by {owner}: change it there. It is shown "
                                     "here read-only.").format(owner=owner), "udevmon-warn"))
        self.problem = label("", "udevmon-error")

    def field(self, title: str | None, widget: Gtk.Widget, note: str = "") -> Gtk.Widget:
        """Add a row."""
        if title:
            head = label(title, wrap=False)
            head.set_valign(Gtk.Align.START)
            self.grid.attach(head, 0, self._row, 1, 1)
        widget.set_hexpand(True)
        self.grid.attach(widget, 1, self._row, 1, 1)
        self._row += 1
        if note:
            self.grid.attach(label(note, "udevmon-dim"), 1, self._row, 1, 1)
            self._row += 1
        return widget

    def steps(self) -> list:
        """The steps that save it (raises ValueError with what to fix)."""
        raise NotImplementedError

    def remove_steps(self) -> list:
        """The steps that remove it."""
        raise NotImplementedError

    def edit(self) -> None:
        """Show it until saved, removed or left."""
        self.field(None, self.problem)
        self.get_content_area().show_all()
        while True:
            answer = self.run()
            if answer == Gtk.ResponseType.OK:
                try:
                    steps = self.steps()
                except ValueError as e:
                    self.problem.set_text(str(e))
                    continue
                if self.owner_window.save(steps, _("Nothing was saved"), self.snapshot):
                    break
            elif answer == self.REMOVE:
                if self.owner_window.confirm(self.get_title() + "?",
                                       _("Remove it from the configuration? A .bak copy of "
                                         "the file is kept."), _("Remove")) and \
                        self.owner_window.save(self.remove_steps(), _("Nothing was removed"),
                                               self.snapshot):
                    break
            else:
                break
        self.destroy()


class DeviceDialog(_Form):
    """Change a device's name, description, tags and status."""

    def __init__(self, window, device, owner=None):
        super().__init__(window, _("Device {name}").format(name=device.name), owner, True)
        self.device = device
        self.name = self.field(_("Name"), Gtk.Entry(text=device.name))
        self.description = self.field(_("Description"), Gtk.Entry(text=device.description))
        self.tags = self.field(_("Tags"), Gtk.Entry(text=", ".join(device.tags)),
                               _("Comma-separated. Its actions through tags run for it."))
        self.status = Gtk.ComboBoxText()
        for status, words in model.STATUS_WORDS.items():
            self.status.append(status, _(words))
        self.status.set_active_id(device.status)
        self.field(_("What runs for it"), self.status,
                   _("“Only through tags” turns off its own actions; “Nothing” ignores "
                     "it completely."))
        here = next((t for t in window.presence.things
                     if matches(device.match, t.props)), None)
        self.radios = []
        if here is None:
            self.field(_("Recognised by"), label(rows.match_words(device.match),
                                                 selectable=True),
                       _("Plug it in to change how it is recognised."))
        else:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            group = None
            choices, _best = model.identify_choices(here)
            if all(c.match != dict(device.match) for c in choices):
                choices.insert(0, model.Choice(_("As now: {how}").format(
                    how=rows.match_words(device.match)), tuple(device.match),
                    dict(device.match), strength(device.match)))
            for c in choices:
                radio = Gtk.RadioButton.new_from_widget(group)
                group = group or radio
                line = Gtk.Box(spacing=8)
                line.pack_start(label(c.label, wrap=False), False, False, 0)
                line.pack_start(badge(_(model.STRENGTH_WORDS[c.level]),
                                      LEVEL_BADGES[c.level]), False, False, 0)
                radio.add(line)
                radio.set_tooltip_text(rows.match_words(c.match))
                radio.set_active(c.match == dict(device.match))
                box.pack_start(radio, False, False, 0)
                self.radios.append((radio, c))
            self.field(_("Recognise it by"), box)

    def steps(self) -> list:
        """The steps that save what the dialog shows (raises ValueError with what to
        fix)."""
        tags = [t.strip() for t in self.tags.get_text().split(",") if t.strip()]
        choice = next((c for r, c in self.radios if r.get_active()), None)
        if choice is not None and choice.match != dict(self.device.match) and \
                rows.needs_confirmation(choice) and not self.owner_window.confirm(
                    _("Recognise it so loosely?"),
                    _("{how}: other things that look like it will count as {name} too, "
                      "and run its actions.").format(how=choice.label, name=self.device.name),
                    _("Change it anyway")):
            raise ValueError(_("Choose how to recognise it."))
        return rows.device_steps(self.device, name=self.name.get_text().strip(),
                                 description=self.description.get_text().strip(),
                                 tags=tags, status=self.status.get_active_id(),
                                 match=choice.match if choice else None)

    def remove_steps(self) -> list:
        """The steps that remove it."""
        return [["devices", "remove", self.device.name]]


class TagDialog(_Form):
    """Declare a tag, or change its rule, description and name."""

    def __init__(self, window, tag, name: str, owner=None):
        title = _("New tag") if not name else _("Tag {name}").format(name=name)
        super().__init__(window, title, owner, tag is not None)
        self.tag = tag
        self.name = self.field(_("Name"), Gtk.Entry(text=name))
        self.description = self.field(_("Description"),
                                      Gtk.Entry(text=tag.description if tag else ""))
        self.rule = Gtk.TextView(monospace=True, top_margin=4, left_margin=4)
        self.rule.get_buffer().set_text(rows.rule_text(tag.match) if tag else "")
        frame = Gtk.Frame()
        frame.add(self.rule)
        frame.set_size_request(-1, 70)
        self.field(_("Rule"), frame,
                   _("Things that match it get the tag without being named, one "
                     "“key = value” per line (several values: a, b; wildcards * ?). "
                     "Empty: only the devices given the tag."))

    def steps(self) -> list:
        """The steps that save what the dialog shows (raises ValueError with what to
        fix)."""
        buf = self.rule.get_buffer()
        name = self.name.get_text().strip()
        if not name:
            raise ValueError(_("Give the tag a name."))
        return rows.tag_steps(self.tag, name=name,
                              description=self.description.get_text().strip(),
                              rule=buf.get_text(buf.get_start_iter(), buf.get_end_iter(),
                                                False))

    def remove_steps(self) -> list:
        """The steps that remove it."""
        return [["tags", "remove", self.tag.name]]


class ActionsPage(Gtk.Box):
    """The Actions screen: every action as a sentence, to open in the editor."""

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin=24)
        self.window = window

    def update(self, window) -> None:
        """List the actions."""
        clear(self)
        add = Gtk.Button(label=_("New action…"))
        add.get_style_context().add_class("suggested-action")
        add.connect("clicked", lambda *_: ActionEditor(
            window, model.ActionDraft(on=["mounted"])).edit())
        self.pack_start(_head(_("Actions"), add), False, False, 0)
        if _unloaded(self, window):
            add.set_sensitive(False)
            self.show_all()
            return
        cfg = window.snapshot.config
        if not cfg.actions:
            self.pack_start(label(_("No actions yet. Name a device in Plugged in now and "
                                    "say what should happen with it."), "udevmon-dim"),
                            False, False, 0)
        else:
            self.pack_start(_listing(self._action(a) for a in cfg.actions), False, False, 0)
        self.show_all()

    def _action(self, action) -> Gtk.ListBoxRow:
        owner = self.window.snapshot.owner_of("action", action.name)
        badges = []
        if not action.enabled:
            badges.append(badge(_("off"), "medium"))
        if action.allow_unnamed:
            badges.append(badge(_("runs for unnamed things"), "bad"))
        badges += _owned(owner)
        button = Gtk.Button(label=_("Edit…") if not owner else _("Show…"))
        old = model.ActionDraft.from_action(action)
        button.connect("clicked", lambda *_: ActionEditor(self.window, old, old).edit())
        return _line(action.name, rows.action_sentence(action), badges, button)

