# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The action editor (spec 14.3, screen 4): "When ... is ..., run ...", with the
command as a program or as shell text, its values from a menu, the command it would
run, Test now and the advanced options. What it saves is
:class:`udevmon.gui.model.ActionDraft`'s steps."""

from __future__ import annotations

import dataclasses
from .i18n import _

from gi.repository import Gtk

from .. import config as cfgmod
from .. import control
from ..events import VALID_KINDS, describe
from ..explain import simulated
from ..matching import matches, resolve
from . import model, rows
from .app import label

#: The events in the order the editor offers them.
EVENTS = ("connected", "disconnected", "mounted", "unmounted", "removed", "startup",
          "shutdown")
assert set(EVENTS) == set(VALID_KINDS)

#: The dialog's answer for its Remove button.
REMOVE = 1
#: The dialog's answer for its Test now button.
TEST = 2


def _flow(children) -> Gtk.FlowBox:
    box = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=4,
                      column_spacing=6, row_spacing=2, homogeneous=False)
    for c in children:
        box.add(c)
    return box


def _spin(value, low, high, step, digits=0) -> Gtk.SpinButton:
    """A spin button that holds ``value`` as it is: the range widens to take it in, and
    it shows as many decimals as it has (up to 3), so saving unchanged changes nothing."""
    if digits:
        while digits < 3 and round(value, digits) != value:
            digits += 1
    spin = Gtk.SpinButton.new_with_range(min(low, value), max(high, value), step)
    spin.set_digits(digits)
    spin.set_value(value)
    return spin


class ActionEditor(Gtk.Dialog):
    """Edit ``draft`` (``old``: the action as loaded, None for a new one).

    ``first``: it is the first action of a device just named, so the title asks what
    should happen and Cancel says "Not now". :meth:`edit` runs it until it is saved,
    removed or left.
    """

    def __init__(self, window, draft: model.ActionDraft, old: model.ActionDraft | None = None,
                 *, first: bool = False):
        title = (_("What should happen with {name}?").format(name=", ".join(draft.devices))
                 if first else _("New action") if old is None
                 else _("Action {name}").format(name=old.name))
        super().__init__(title=title, transient_for=window, modal=True)
        self.owner_window, self.old = window, old
        #: the configuration it was opened from; saving is refused if it changed since
        self.snapshot = window.snapshot
        self.cfg = window.snapshot.config or cfgmod.Config()
        self.set_default_size(760, 680)
        self.owner = window.snapshot.owner_of("action", old.name) if old else None
        self.add_button(_("Not now") if first else _("Cancel"), Gtk.ResponseType.CANCEL)
        if old is not None and not self.owner:
            self.add_button(_("Remove"), REMOVE).get_style_context().add_class(
                "destructive-action")
        if old is not None and old.devices:
            self.add_button(_("Test now"), TEST)
        save = self.add_button(_("Save"), Gtk.ResponseType.OK)
        save.get_style_context().add_class("suggested-action")
        save.set_sensitive(not self.owner)
        self._build(draft)
        self._changed()

    # -- building ------------------------------------------------------------------
    def _build(self, d: model.ActionDraft) -> None:
        grid = Gtk.Grid(column_spacing=14, row_spacing=12, margin=18)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.add(grid)
        self.get_content_area().pack_start(scroller, True, True, 0)
        row = 0

        def put(title, widget):
            nonlocal row
            if title:
                head = label(title, "udevmon-card-title", wrap=False)
                head.set_valign(Gtk.Align.START)
                grid.attach(head, 0, row, 1, 1)
            grid.attach(widget, 1, row, 1, 1)
            widget.set_hexpand(True)
            row += 1

        if self.owner:
            put(None, label(_("Managed by {owner}: change it there. It is shown here "
                              "read-only.").format(owner=self.owner), "udevmon-warn"))

        # for whom
        self.by_device = Gtk.RadioButton.new_with_label(None, _("These devices"))
        self.by_tag = Gtk.RadioButton.new_with_label_from_widget(
            self.by_device, _("Anything with these tags"))
        self.by_tag.set_active(bool(d.tags))
        self.device_checks = {n: Gtk.CheckButton(label=n, active=n in d.devices)
                              for n in self.cfg.devices}
        tag_names = [r.name for r in rows.tag_rows(self.owner_window.snapshot)]
        tag_names += [t for t in d.tags if t not in tag_names]
        self.tag_checks = {n: Gtk.CheckButton(label=n, active=n in d.tags)
                           for n in tag_names}
        self.new_tag = Gtk.Entry(placeholder_text=_("another tag"), width_chars=14)
        self.tag_mode = Gtk.ComboBoxText()
        self.tag_mode.append("any", _("with any of them"))
        self.tag_mode.append("all", _("with all of them"))
        self.tag_mode.set_active_id(d.tag_mode)
        self.unnamed = Gtk.CheckButton(label=_("Also for things you have not named"),
                                       active=bool(d.allow_unnamed))
        self.unnamed.connect("toggled", self._unnamed_toggled)
        self.device_box = _flow(self.device_checks.values())
        tag_line = Gtk.Box(spacing=8)
        tag_line.pack_start(self.new_tag, False, False, 0)
        tag_line.pack_start(self.tag_mode, False, False, 0)
        self.tag_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.tag_box.pack_start(_flow(self.tag_checks.values()), False, False, 0)
        self.tag_box.pack_start(tag_line, False, False, 0)
        self.tag_box.pack_start(self.unnamed, False, False, 0)
        who = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for w in (self.by_device, self.device_box, self.by_tag, self.tag_box):
            who.pack_start(w, False, False, 0)
        if not self.cfg.devices:
            self.device_box.add(label(_("No devices named yet."), "udevmon-dim"))
        put(_("For"), who)

        # when
        self.event_checks = {k: Gtk.CheckButton(label=_(model.EVENT_WORDS[k]),
                                                active=k in d.on) for k in EVENTS}
        self.first_on = tuple(d.on)       # the order written: kept, new ones after it
        for k, c in self.event_checks.items():
            c.set_tooltip_text(k)
        put(_("When it is"), _flow(self.event_checks.values()))

        # what
        shell = model.shell_text(d.run) if d.run else None
        self.as_program = Gtk.RadioButton.new_with_label(None, _("a program"))
        self.as_shell = Gtk.RadioButton.new_with_label_from_widget(
            self.as_program, _("a shell command"))
        self.as_shell.set_active(shell is not None)
        self.program = Gtk.Entry(text=rows.join_words(d.run) if shell is None else "",
                                 placeholder_text=_("program and its arguments, "
                                                    "e.g. notify-send {fs_label}"))
        self.program.get_style_context().add_class("monospace")
        self.shell = Gtk.TextView(monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                  top_margin=6, bottom_margin=6, left_margin=6)
        self.shell.get_buffer().set_text(shell or "")
        self.shell.set_size_request(-1, 70)
        shell_frame = Gtk.Frame()
        shell_frame.add(self.shell)
        self.values = Gtk.MenuButton(label=_("Insert a value"))
        self.values.set_popover(Gtk.Popover())
        self.values.connect("toggled", self._values_menu)
        kind = Gtk.Box(spacing=12)
        kind.pack_start(self.as_program, False, False, 0)
        kind.pack_start(self.as_shell, False, False, 0)
        kind.pack_end(self.values, False, False, 0)
        self.program_note = label(_("Words are separated by spaces; quote a word that "
                                    "has spaces. No shell is involved."), "udevmon-dim")
        self.shell_note = label(_("Run by sh. Values such as {mountpoint} are passed "
                                  "safely as arguments, never pasted into the text."),
                                "udevmon-dim")
        what = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for w in (kind, self.program, shell_frame, self.program_note, self.shell_note):
            what.pack_start(w, False, False, 0)
        self.shell_frame = shell_frame
        put(_("Run"), what)

        self.preview = label("", "udevmon-dim", selectable=True)
        self.preview.get_style_context().add_class("monospace")
        put(_("It would run"), self.preview)

        # name and switch
        names = Gtk.Box(spacing=12)
        self.name = Gtk.Entry(text=d.name, placeholder_text=_("made up from its target"),
                              width_chars=24)
        self.enabled = Gtk.CheckButton(label=_("On"), active=d.enabled)
        names.pack_start(self.name, False, False, 0)
        names.pack_start(self.enabled, False, False, 0)
        put(_("Name"), names)

        # advanced
        adv = Gtk.Grid(column_spacing=10, row_spacing=8, margin_top=8)
        self.timeout = _spin(d.timeout, 1, 86400, 1, 1)
        self.retries = _spin(d.retries, 0, 100, 1)
        self.retry_delay = _spin(d.retry_delay, 0.1, 3600, 0.5, 1)
        self.retry_backoff = _spin(d.retry_backoff, 1, 10, 0.5, 1)
        self.order = _spin(d.order, -10000, 10000, 1)
        self.detach = Gtk.CheckButton(label=_("Start it and don't wait (detach)"),
                                      active=d.detach)
        self.notify = Gtk.CheckButton(label=_("Notify me when it fails"),
                                      active=d.notify_on_failure)
        self.lock = Gtk.Entry(text=d.lock or "", placeholder_text=_("none"))
        self.cwd = Gtk.Entry(text=d.cwd or "", placeholder_text=_("home folder"))
        self.env = Gtk.TextView(monospace=True, top_margin=4, left_margin=4)
        self.env.get_buffer().set_text("\n".join(f"{k}={v}" for k, v in d.env.items()))
        env_frame = Gtk.Frame()
        env_frame.add(self.env)
        env_frame.set_size_request(-1, 50)
        for i, (text, w) in enumerate((
                (_("Stop it after (seconds)"), self.timeout),
                (_("Try again after a failure (times)"), self.retries),
                (_("Wait between tries (seconds)"), self.retry_delay),
                (_("Each wait is longer by (times)"), self.retry_backoff),
                (_("Order (lower runs first)"), self.order),
                (_("Never at the same time as others with lock"), self.lock),
                (_("Start in folder"), self.cwd),
                (_("Environment (NAME=VALUE, one per line)"), env_frame))):
            adv.attach(label(text, wrap=False), 0, i, 1, 1)
            adv.attach(w, 1, i, 1, 1)
        adv.attach(self.detach, 0, 8, 2, 1)
        adv.attach(self.notify, 0, 9, 2, 1)
        expander = Gtk.Expander(label=_("Advanced"))
        expander.add(adv)
        expander.set_expanded(d != dataclasses.replace(
            model.ActionDraft(), name=d.name, devices=d.devices, tags=d.tags,
            tag_mode=d.tag_mode, on=d.on, run=d.run, allow_unnamed=d.allow_unnamed,
            enabled=d.enabled))
        put(None, expander)

        self.problem = label("", "udevmon-error")
        put(None, self.problem)

        for w in (self.by_device, self.by_tag, self.as_program, self.as_shell):
            w.connect("toggled", lambda *_: self._changed())
        for c in [*self.device_checks.values(), *self.tag_checks.values(),
                  *self.event_checks.values()]:
            c.connect("toggled", lambda *_: self._changed())
        for e in (self.program, self.name, self.new_tag):
            e.connect("changed", lambda *_: self._changed())
        self.shell.get_buffer().connect("changed", lambda *_: self._changed())
        self.tag_mode.connect("changed", lambda *_: self._changed())
        self.get_content_area().show_all()

    # -- reading it back -----------------------------------------------------------
    def draft(self) -> model.ActionDraft:
        """The action as the dialog stands.

        Raises:
            ValueError: something cannot be read (an unclosed quote, a value where
                the shell would not use it, an environment line); the message says
                what.
        """
        tags = [n for n, c in self.tag_checks.items() if c.get_active()]
        extra = self.new_tag.get_text().strip()
        if extra and extra not in tags:
            tags.append(extra)
        by_tag = self.by_tag.get_active()
        if self.as_shell.get_active():
            buf = self.shell.get_buffer()
            text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
            try:
                run = model.shell_run(text) if text.strip() else []
            except model.ShellError as e:
                raise ValueError(str(e)) from None
        else:
            try:
                run = rows.split_words(self.program.get_text())
            except ValueError:
                raise ValueError(_("A quote in the command is not closed.")) from None
        buf = self.env.get_buffer()
        env = {}
        for line in buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).splitlines():
            if line.strip():
                k, sep, v = line.partition("=")
                if not sep or not k.strip():
                    raise ValueError(_("Write each environment variable as NAME=VALUE."))
                env[k.strip()] = v
        return model.ActionDraft(
            name=self.name.get_text().strip(),
            devices=[] if by_tag else [n for n, c in self.device_checks.items()
                                       if c.get_active()],
            tags=tags if by_tag else [],
            tag_mode=self.tag_mode.get_active_id() or "any",
            on=[k for k in dict.fromkeys((*self.first_on, *EVENTS))
                if k in self.event_checks and self.event_checks[k].get_active()],
            run=run,
            timeout=self.timeout.get_value(),
            allow_unnamed=(self.unnamed.get_active() or
                           (None if self.old is None or self.old.allow_unnamed is None
                            else False)) if by_tag else None,
            enabled=self.enabled.get_active(),
            detach=self.detach.get_active(),
            lock=self.lock.get_text().strip() or None,
            retries=self.retries.get_value_as_int(),
            retry_delay=self.retry_delay.get_value(),
            retry_backoff=self.retry_backoff.get_value(),
            order=self.order.get_value_as_int(),
            notify_on_failure=self.notify.get_active(),
            env=env,
            cwd=self.cwd.get_text().strip() or None)

    # -- reacting ------------------------------------------------------------------
    def _changed(self) -> None:
        by_tag = self.by_tag.get_active()
        self.device_box.set_sensitive(not by_tag)
        self.tag_box.set_sensitive(by_tag)
        shell = self.as_shell.get_active()
        for w, show in ((self.program, not shell), (self.program_note, not shell),
                        (self.shell_frame, shell), (self.shell_note, shell)):
            w.set_no_show_all(not show)
            w.set_visible(show)
        try:
            d = self.draft()
            problems = d.problems()
        except ValueError as e:
            d, problems = None, [str(e)]
        self.problem.set_text(" ".join(problems))
        self.preview.set_text(self._preview(d) if d and d.run else "")

    def _preview(self, d: model.ActionDraft) -> str:
        """The command for a thing it is for (one plugged in if there is one), filled in."""
        event = d.on[0] if d.on else None
        device = tag = None
        props = None
        cfg = self.cfg
        if d.devices:
            device = d.devices[0]
            match = cfg.devices[device].match if device in cfg.devices else {}
            here = next((t for t in self.owner_window.presence.things
                         if match and matches(match, t.props)), None)
            props = dict(here.props) if here else \
                dict(simulated(cfg, device if device in cfg.devices else None, {},
                               event).props)
            who = _("for {name}, plugged in now").format(name=device) if here else \
                _("for {name} (not plugged in: only what its name tells)").format(name=device)
        elif d.tags:
            here = next((t for t in self.owner_window.presence.things
                         if self._for_tags(d, resolve(cfg, t.props).tags)), None)
            if here is None:
                joiner = _(" and ") if d.tag_mode == "all" else _(" or ")
                return _("Plug in something with tag {tag} to see the command it would "
                         "run.").format(tag=joiner.join(d.tags))
            have = set(resolve(cfg, here.props).tags)
            tag = next(t for t in d.tags if t in have)      # the tag it is selected by
            props = dict(here.props)
            who = _("for {thing}").format(thing=describe(here))
        else:
            return ""
        try:
            argv = model.preview(cfg, d, props, device, tag, event)
        except KeyError as e:
            return _("{who}: would be skipped, as {missing} has no value yet "
                     "(it is known when the event comes)").format(
                who=who.capitalize(), missing=e.args[0])
        return f"{who}:\n{rows.join_words(argv)}"

    @staticmethod
    def _for_tags(d: model.ActionDraft, tags) -> bool:
        """Whether a thing with ``tags`` is one the action ``d`` runs for, by its tags
        (all of them, or any, as ``d.tag_mode`` says)."""
        have = set(tags)
        return set(d.tags) <= have if d.tag_mode == "all" else bool(have & set(d.tags))

    def _unnamed_toggled(self, check) -> None:
        if not check.get_active() or (self.old and self.old.allow_unnamed):
            return
        if not self.owner_window.confirm(
                _("Also run it for things you have not named?"),
                _("A tag's rule can match drives you have never seen, such as a "
                  "stranger's stick. With this on, the action runs for them too, and "
                  "its command gets their labels and names, which whoever made the "
                  "drive chose. Leave it off unless the command is safe for any "
                  "drive."), _("Run it for them too")):
            check.set_active(False)

    def _values_menu(self, button) -> None:
        if not button.get_active():
            return
        try:
            d = self.draft()
        except ValueError:
            d = model.ActionDraft(on=[k for k in EVENTS if self.event_checks[k].get_active()])
        variables = []
        for name in d.devices:
            if name in self.cfg.devices:
                variables += [v for v in self.cfg.devices[name].vars if v not in variables]
        for name in d.tags:
            if name in self.cfg.tags:
                variables += [v for v in self.cfg.tags[name].vars if v not in variables]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin=6)
        for name in model.placeholders_for(d.on, by_tag=bool(d.tags), variables=variables):
            item = Gtk.ModelButton(text=f"{{{name}}}  {model.placeholder_words(name)}")
            item.connect("clicked", lambda _b, n=name: self._insert(f"{{{n}}}"))
            box.pack_start(item, False, False, 0)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                      propagate_natural_height=True, max_content_height=420)
        scroller.add(box)
        popover = button.get_popover()
        for child in popover.get_children():
            popover.remove(child)
        popover.add(scroller)
        scroller.show_all()

    def _insert(self, text: str) -> None:
        if self.as_shell.get_active():
            self.shell.get_buffer().insert_at_cursor(text)
            self.shell.grab_focus()
        else:
            pos = self.program.get_position()
            self.program.insert_text(text, pos)
            self.program.set_position(pos + len(text))
            self.program.grab_focus()

    # -- running -------------------------------------------------------------------
    def edit(self) -> bool:
        """Show the dialog until the action is saved or removed (True) or left."""
        while True:
            answer = self.run()
            if answer == Gtk.ResponseType.OK and self._save():
                break
            if answer == REMOVE and self._remove():
                break
            if answer == TEST:
                self._test()
                continue
            if answer in (Gtk.ResponseType.CANCEL, Gtk.ResponseType.DELETE_EVENT):
                self.destroy()
                return False
        self.destroy()
        return True

    def _file(self) -> str | None:
        """The drop-in that holds the action, as ``--file`` takes it; None for the main
        file."""
        if self.old is None:
            return None
        path = self.cfg.source("action", self.old.name)
        return path.stem if path is not None and path != self.snapshot.main else None

    def _save(self) -> bool:
        try:
            d = self.draft()
        except ValueError as e:
            self.problem.set_text(str(e))
            return False
        if d.problems():
            self.problem.set_text(" ".join(d.problems()))
            return False
        try:
            steps = d.add_steps() if self.old is None else d.update_steps(self.old,
                                                                          self._file())
        except ValueError:
            self.problem.set_text(_("Give it a name to save it switched off."))
            return False
        return self.owner_window.save(steps, _("The action was not saved"), self.snapshot)

    def _remove(self) -> bool:
        if not self.owner_window.confirm(_("Remove action {name}?").format(name=self.old.name),
                                   _("It stops running. A .bak copy of the file is kept."),
                                   _("Remove")):
            return False
        return self.owner_window.save([["actions", "remove", self.old.name]],
                                      _("The action was not removed"), self.snapshot)

    def _test(self) -> None:
        try:
            d = self.draft()
        except ValueError:
            d = None
        if d is None or dataclasses.replace(d, name=d.name or self.old.name) != self.old:
            self.owner_window.info(_("Save it first"),
                             _("Test now runs the action as saved; save your changes "
                               "first."))
            return
        event = self.old.on[0]
        try:
            self.owner_window.link.trigger(self.old.devices[0], event)
        except control.NotRunning:
            self.owner_window.error(_("udevmon isn't running"),
                              _("Test now needs the background service."))
            return
        except control.Refused as e:
            self.owner_window.error(_("It did not run"), str(getattr(e, "message", e)))
            return
        self.owner_window.info(_("Started"),
                         _("{device}'s actions for “{event}” are running; the result "
                           "shows in the Overview.").format(device=self.old.devices[0],
                                                           event=_(model.EVENT_WORDS[event])))
