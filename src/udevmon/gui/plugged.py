# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The "Plugged in now" screen and its "Name it" dialog (spec 14.3, screen 2).

The things come from the window's own watch (:mod:`udevmon.gui.presence`), daemon
or not. Naming a thing saves its device (and its filesystems', since each needs its
own name: spec 5.5), then opens the action editor for it, filled in.
"""

from __future__ import annotations

from .i18n import _

from gi.repository import GLib, Gtk, Pango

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
    """Screen 2: a tree of what is plugged in where, and the details of the thing
    selected in it."""

    #: The tree's columns (key, icon, title and state, the last two in markup).
    COLUMNS = (str, str, str, str)

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin=24)
        self.window = window
        self.selected: str | None = None      # the key of the thing selected
        self.collapsed: set[str] = set()      # the keys of branches the user closed
        self._filling = False
        self._shown = None                    # what the pane shows: (key, details, config)
        head = Gtk.Box(spacing=12)
        head.pack_start(label(_("Plugged in now"), "udevmon-big", wrap=False), False, False, 0)
        self.show_system = Gtk.CheckButton(label=_("Show system disks"))
        self.show_hubs = Gtk.CheckButton(label=_("Show USB hubs"))
        for c in (self.show_system, self.show_hubs):
            c.connect("toggled", lambda *_: self.update(self.window))
            head.pack_end(c, False, False, 0)
        self.pack_start(head, False, False, 0)
        self.pack_start(label(_("What is plugged in where: select a thing for its details. "
                                "Name a thing to make actions run for it; a USB stick's "
                                "filesystems each get their own name."),
                              "udevmon-dim"), False, False, 0)
        self.notes = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.pack_start(self.notes, False, False, 0)

        self.store = Gtk.TreeStore(*self.COLUMNS)
        self.tree = Gtk.TreeView(model=self.store, headers_visible=False,
                                 enable_tree_lines=True, enable_search=False)
        column = Gtk.TreeViewColumn()
        icon = Gtk.CellRendererPixbuf()
        column.pack_start(icon, False)
        column.add_attribute(icon, "icon-name", 1)
        text = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END)
        column.pack_start(text, True)
        column.add_attribute(text, "markup", 2)
        column.set_expand(True)
        self.tree.append_column(column)
        state = Gtk.CellRendererText(xalign=1)
        self.tree.append_column(Gtk.TreeViewColumn("", state, markup=3))
        self.tree.get_selection().connect("changed", self._picked)
        self.tree.connect("row-collapsed", self._folded, True)
        self.tree.connect("row-expanded", self._folded, False)
        frame = Gtk.Frame()
        frame.add(self.tree)
        self.pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body = Gtk.Box(spacing=18)
        body.pack_start(frame, True, True, 0)
        self.pane.set_size_request(360, -1)
        body.pack_start(self.pane, False, False, 0)
        self.pack_start(body, False, False, 0)
        self.rows: dict[str, rows.ThingRow] = {}
        self.all_rows: list[rows.ThingRow] = []

    def update(self, window) -> None:
        """List what is plugged in, keeping the selection and the closed branches."""
        from .. import topology
        clear(self.notes)
        presence = window.presence
        if presence.problem:
            self.notes.pack_start(card(label(presence.problem, "udevmon-warn")),
                                  False, False, 0)
        if window.snapshot.config is None:
            self.notes.pack_start(card(label(_("The configuration does not load, so "
                                               "nothing can be named now. See Problems."),
                                             "udevmon-error")), False, False, 0)
        self.all_rows = rows.thing_rows(window.snapshot.config, presence.things,
                                        parents=presence.parents, system=presence.system)
        self.rows = {r.endpoint.key: r for r in self.all_rows}

        def keep(e):
            r = self.rows[e.key]
            return (self.show_hubs.get_active() or not r.hub) and \
                (self.show_system.get_active() or not r.system)
        nodes = topology.build(presence.things, presence.parents, keep,
                               _("Other drives"))
        hidden = sum(1 for r in self.all_rows if not keep(r.endpoint))
        if not any(n.shown for n, _d in topology.walk(nodes)):
            self.notes.pack_start(card(label(_("Nothing is plugged in that udevmon can "
                                               "name."), "udevmon-dim")), False, False, 0)
        if hidden:
            self.notes.pack_start(label(_("{n} hub(s) and system disk(s) hidden; a hub "
                                          "that something shown is plugged into stays, "
                                          "greyed.").format(n=hidden), "udevmon-dim"),
                                  False, False, 0)
        self._filling = True
        self.store.clear()
        found = None

        def add(parent, node):
            nonlocal found
            it = self.store.append(parent, self._columns(node))
            if node.key == self.selected:
                found = it
            for child in node.children:
                add(it, child)
        for node in nodes:
            add(None, node)
        self._open(self.store.get_iter_first())
        if found is not None:
            self.tree.get_selection().select_iter(found)
        self._filling = False
        if found is None:
            self.selected = None
        self._show_details()
        self.show_all()

    def _columns(self, node) -> list[str]:
        e = node.endpoint
        if e is None:
            return [node.key, "drive-multidisk-symbolic",
                    f"<b>{_escape(node.title)}</b>", ""]
        r = self.rows[e.key]
        icon = ("drive-harddisk-symbolic" if e.is_filesystem else
                "network-wired-symbolic" if r.hub else "media-removable-symbolic")
        title = _escape(node.title)
        if not node.shown:                      # only here for what is under it
            return [e.key, icon, f"<span alpha='55%'>{title}</span>", ""]
        state = {"named": _escape(", ".join(r.names)),
                 "ignored": _("ignored"), "hub": _("hub"),
                 "unnamed": _("not named")}[r.state]
        if r.system:
            state += " · " + _("system")
        colour = "" if r.state == "named" else " alpha='65%'"
        return [e.key, icon, title, f"<small><span{colour}>{state}</span></small>"]

    def _open(self, it) -> None:
        """Open every branch but those the user closed."""
        while it is not None:
            if self.store.iter_has_child(it):
                path = self.store.get_path(it)
                if self.store[it][0] in self.collapsed:
                    self.tree.collapse_row(path)
                else:
                    self.tree.expand_row(path, False)
                self._open(self.store.iter_children(it))
            it = self.store.iter_next(it)

    def _folded(self, _tree, it, _path, closed: bool) -> None:
        if self._filling:
            return
        (self.collapsed.add if closed else self.collapsed.discard)(self.store[it][0])
        if not closed:          # GTK opens it alone: its branches as they were left
            self._filling = True
            try:
                self._open(self.store.iter_children(it))
            finally:
                self._filling = False

    def _picked(self, selection) -> None:
        if self._filling:
            return
        store, it = selection.get_selected()
        self.selected = store[it][0] if it is not None else None
        self._show_details()
        self.pane.show_all()

    def _show_details(self) -> None:
        """Fill the pane with the details of the thing selected; left as it is (an open
        expander, a selected value) when they have not changed since it was filled."""
        from .. import topology
        r = self.rows.get(self.selected or "")
        d = rows.details(self.window.snapshot.config, r, topology.title(r.endpoint)) \
            if r is not None else None
        shown = (self.selected if r is not None else None, d,
                 self.window.snapshot.config is not None)
        if shown == self._shown:
            return
        self._shown = shown
        clear(self.pane)
        if r is None:
            self.pane.pack_start(card(label(_("Select a thing in the list to see what it "
                                              "is: its vendor, model, serial number, "
                                              "where it is plugged in, and what runs for "
                                              "it."), "udevmon-dim")), False, False, 0)
            return
        top = [label(d.title, "udevmon-card-title")]
        grid = Gtk.Grid(column_spacing=12, row_spacing=4)
        for n, (what, value) in enumerate(d.facts):
            grid.attach(label(what, "udevmon-dim", wrap=False), 0, n, 1, 1)
            grid.attach(label(value, selectable=True, width=28), 1, n, 1, 1)
            copy = Gtk.Button.new_from_icon_name("edit-copy-symbolic", Gtk.IconSize.BUTTON)
            copy.set_relief(Gtk.ReliefStyle.NONE)
            copy.set_tooltip_text(_("Copy"))
            copy.connect("clicked", lambda *_a, v=value: self._copy(v))
            grid.attach(copy, 2, n, 1, 1)
        top.append(grid)
        top.append(label(_("Recognised: {level}").format(level=d.level), "udevmon-dim"))
        self.pane.pack_start(card(*top), False, False, 0)

        mine = [label(_("In udevmon"), "udevmon-card-title")]
        if d.state == "named":
            mine.append(label(_("Named {names}").format(names=", ".join(d.names))))
        elif d.state == "ignored":
            mine.append(label(_("Ignored: nothing runs for it")))
        elif d.state == "hub":
            mine.append(label(_("A USB hub: it joins other things, which you name instead")))
        elif d.runs:
            mine.append(label(_("Not named: only tag actions that allow unnamed things "
                                "run for it")))
        else:
            mine.append(label(_("Not named: nothing runs for it unless a tag's action "
                                "allows unnamed things")))
        if d.tags:
            mine.append(label(_("Tags: {tags}").format(tags=", ".join(d.tags))))
        for line in d.runs or [_("Nothing runs for it now.")]:
            mine.append(label(line, "udevmon-dim"))
        buttons = Gtk.Box(spacing=8)
        if d.state == "unnamed":
            button = Gtk.Button(label=_("Name it…"))
            button.get_style_context().add_class("suggested-action")
            button.connect("clicked", lambda *_a: self.name_it(r, self.all_rows))
        elif d.state in ("named", "ignored"):
            button = Gtk.Button(label=_("Add an action…"))
            button.connect("clicked", lambda *_a: self.window.new_action(
                r.names[0], r.endpoint.is_filesystem))
        else:
            button = None
        if button is not None:
            button.set_sensitive(self.window.snapshot.config is not None)
            buttons.pack_start(button, False, False, 0)
            mine.append(buttons)
        self.pane.pack_start(card(*mine), False, False, 0)

        everything = Gtk.Expander(label=_("Every property"))
        everything.add(label("\n".join(d.props), "udevmon-dim", selectable=True,
                             width=40))
        self.pane.pack_start(card(everything), False, False, 0)

    def _copy(self, value: str) -> None:
        from gi.repository import Gdk
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(value, -1)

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
