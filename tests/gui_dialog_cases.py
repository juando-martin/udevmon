# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The GUI's dialogs, driven without showing them. Run by tests/test_gui.py
(DialogTests) in a child process on a private broadwayd; not collected by test
discovery, as it needs that display from the start."""

import unittest
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402


class DialogTests(unittest.TestCase):
    """The dialogs read back what they show, refuse what cannot be stored, and save
    through the window (a stand-in that records the steps)."""

    CONFIG = """\
[devices.stick]
match = { fs_uuid = "AB12-CD34" }

[tags.storage]
match = { fs_type = ["exfat"] }

[[actions]]
name = "copy"
device = "stick"
on = ["mounted", "unmounted"]
run = ["sh", "-c", "cp -r \\"${1}\\" ~/in", "sh", "{mountpoint}"]
retries = 2
lock = "disk"
env = { LANG = "C" }

[[actions]]
name = "note"
tag = "storage"
on = ["mounted"]
allow_unnamed = false
run = ["notify-send", "a b", "{fs_label}"]
"""

    def setUp(self):
        import tempfile
        from types import SimpleNamespace
        from udevmon.gui import model
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        main = Path(tmp.name) / "config.toml"
        main.write_text(self.CONFIG)
        main.chmod(0o600)
        self.saved, self.saved_from = [], []
        snap = model.load(main)

        class Win(Gtk.Window):
            snapshot = snap
            presence = SimpleNamespace(things=[])

            def save(win, steps, what, snapshot=None):
                self.saved.append(steps)
                self.saved_from.append(snapshot)
                return True

            def confirm(win, *args):
                return True
        self.win = Win()
        self.cfg = snap.config

    def test_an_action_reads_back_as_it_was(self):
        from udevmon.gui import model
        from udevmon.gui.editor import ActionEditor
        for action in self.cfg.actions:
            old = model.ActionDraft.from_action(action)
            editor = ActionEditor(self.win, old, old)
            with self.subTest(action=action.name):
                self.assertEqual(editor.draft(), old)
                self.assertEqual(editor.draft().update_steps(old), [])
            editor.destroy()

    def test_unsafe_shell_text_is_refused_with_the_reason(self):
        from udevmon.gui import model
        from udevmon.gui.editor import ActionEditor
        editor = ActionEditor(self.win, model.ActionDraft.for_device("stick", True))
        editor.as_shell.set_active(True)
        editor.shell.get_buffer().set_text("echo '{fs_label}'")
        self.assertIn("single quotes", editor.problem.get_text())
        editor.shell.get_buffer().set_text('echo "{fs_label}"')
        self.assertEqual(editor.problem.get_text(), "")
        self.assertEqual(editor.draft().run,
                         ["sh", "-c", 'echo "${1}"', "sh", "{fs_label}"])
        editor.destroy()

    def test_saving_a_changed_action_sends_its_steps(self):
        from udevmon.gui import model
        from udevmon.gui.editor import ActionEditor
        old = model.ActionDraft.from_action(self.cfg.actions[1])
        editor = ActionEditor(self.win, old, old)
        editor.program.set_text("notify-send 'it is in' {fs_label}")
        self.assertTrue(editor._save())
        self.assertEqual(self.saved, [[["actions", "set", "note", "--",
                                        "notify-send", "it is in", "{fs_label}"]]])
        editor.destroy()

    def test_naming_a_stick_and_its_filesystem(self):
        from udevmon.events import Endpoint
        from udevmon.gui.plugged import NameDialog
        usb = Endpoint("udev", "/sys/u", {"vendor_id": "0781", "product_id": "5581",
                                          "serial": "4C530001230719114313"})
        fs = Endpoint("udisks", "/org/f", {"fs_uuid": "EF56-7890", "fs_label": "PICS"})
        dialog = NameDialog(self.win, usb, [fs])
        dialog.main.name.set_text("cam")
        dialog.tags.set_text("photos, storage")
        dialog.run = lambda: Gtk.ResponseType.OK
        self.assertEqual(dialog.ask(), ("pics", True))
        self.assertEqual(self.saved, [[
            ["devices", "add", "cam", "--match=vendor_id=0781", "--match=product_id=5581",
             "--match=serial=4C530001230719114313", "--tag=photos", "--tag=storage"],
            ["devices", "add", "pics", "--match=fs_uuid=EF56-7890", "--tag=photos",
             "--tag=storage"]]])

    def test_a_stick_without_a_serial_opens_without_an_error(self):
        import sys
        from unittest import mock
        from udevmon.events import Endpoint
        from udevmon.gui.plugged import NameDialog
        usb = Endpoint("udev", "/sys/u", {"vendor_id": "0781", "product_id": "5581",
                                          "port_path": "1-2"})
        raised = []
        with mock.patch.object(sys, "excepthook", lambda *a: raised.append(a[1])):
            dialog = NameDialog(self.win, usb)
        self.assertEqual(raised, [])            # a handler that ran too early
        self.assertIsNone(dialog.main.choice)   # no serial: the user must choose
        self.assertFalse(dialog.save.get_sensitive())
        dialog.destroy()

    def test_dialogs_save_against_the_configuration_they_opened_with(self):
        from udevmon.gui import model
        from udevmon.gui.devicespage import DeviceDialog
        from udevmon.gui.editor import ActionEditor
        opened = self.win.snapshot
        old = model.ActionDraft.from_action(self.cfg.actions[0])
        editor = ActionEditor(self.win, old, old)
        device = DeviceDialog(self.win, self.cfg.devices["stick"])
        type(self.win).snapshot = model.load(opened.main)   # a file changed: read again
        editor.name.set_text("copy2")
        self.assertTrue(editor._save())
        device.run = lambda: device.REMOVE
        device.edit()
        self.assertEqual(self.saved[-1], [["devices", "remove", "stick"]])
        self.assertEqual(len(self.saved_from), 2)
        self.assertTrue(all(s is opened for s in self.saved_from))
        type(self.win).snapshot = opened
        editor.destroy()

    def test_the_preview_uses_a_thing_the_tags_really_select(self):
        from udevmon.gui import model
        from udevmon.gui.editor import ActionEditor
        d = model.ActionDraft(tags=["storage", "photos"], tag_mode="all", on=["mounted"],
                              run=["echo", "{fs_label}"])
        self.assertFalse(ActionEditor._for_tags(d, ["storage"]))
        self.assertTrue(ActionEditor._for_tags(d, ["photos", "storage", "x"]))
        d.tag_mode = "any"
        self.assertTrue(ActionEditor._for_tags(d, ["storage"]))
        self.assertFalse(ActionEditor._for_tags(d, ["other"]))

    def test_new_udev_filters_restart_the_hardware_watch(self):
        from types import SimpleNamespace
        from unittest import mock
        from udevmon.gui import app
        main = self.win.snapshot.main
        old = SimpleNamespace(udev_filters=("usb/usb_device",), stop=mock.Mock())
        win = SimpleNamespace(main=main, update=lambda: None, presence=old,
                              _presence_changed=lambda: None)
        win._udev_filters = lambda: app.Window._udev_filters(win)
        with mock.patch.object(app, "Presence") as made:
            app.Window.reread(win)                  # same filters: kept
            self.assertIs(win.presence, old)
            main.write_text(self.CONFIG.replace("[devices.stick]",
                            '[daemon]\nudev_filters = ["usb/usb_device", "block"]\n\n'
                            "[devices.stick]"))
            app.Window.reread(win)
            old.stop.assert_called_once()
            made.assert_called_once_with(win._presence_changed, ("usb/usb_device", "block"))
            made.return_value.start.assert_called_once()
            main.write_text("[devices.x]\nmatch = {}\n")       # broken: changes nothing
            app.Window.reread(win)
            self.assertEqual(made.call_count, 1)

    def test_a_taken_name_cannot_be_saved(self):
        from udevmon.events import Endpoint
        from udevmon.gui.plugged import NameDialog
        fs = Endpoint("udisks", "/org/f", {"fs_uuid": "EF56-7890"})
        dialog = NameDialog(self.win, fs)
        dialog.main.name.set_text("stick")
        self.assertFalse(dialog.save.get_sensitive())
        self.assertIn("taken", dialog.problem.get_text())
        dialog.destroy()


    def test_the_service_screen_asks_systemctl_only_when_needed(self):
        from types import SimpleNamespace
        from unittest import mock
        from udevmon.gui import servicepage, system
        self.win.link = SimpleNamespace(state=SimpleNamespace(state="stopped", status={}))
        self.win.config_option = None
        unit = system.ServiceState(True, False, True)
        with mock.patch.object(system, "service_state", return_value=unit) as asked, \
                mock.patch.object(system, "checks", return_value=[]):
            page = servicepage.ServicePage(self.win)
            page.update(self.win)
            page.update(self.win)                   # a redraw: an event, the status poll
            self.assertEqual(asked.call_count, 1)
            page.refresh_unit()                     # the screen shown again
            page.update(self.win)
            self.assertEqual(asked.call_count, 2)
            self.win.link.state.state = "running"   # the daemon started or stopped
            page.update(self.win)
            self.assertEqual(asked.call_count, 3)
            self.win.stack = SimpleNamespace(get_visible_child_name=lambda: "service")
            page.update(self.win)                   # shown, but asked just now
            self.assertEqual(asked.call_count, 3)
            page._asked -= servicepage.STALE_SECONDS + 1
            page.update(self.win)                   # shown, and the answer is old
            self.assertEqual(asked.call_count, 4)
            self.win.stack = SimpleNamespace(get_visible_child_name=lambda: "overview")
            page._asked -= servicepage.STALE_SECONDS + 1
            page.update(self.win)                   # not shown: no need
            self.assertEqual(asked.call_count, 4)


    def test_reading_again_from_the_menu_says_how_it_went(self):
        from types import SimpleNamespace
        from udevmon.gui.app import Window
        said, shown = [], []
        watch = SimpleNamespace(udev_filters=("usb/usb_device",))
        win = SimpleNamespace(main=self.win.snapshot.main, update=lambda: None,
                              info=lambda *a: said.append(("info", *a)),
                              error=lambda *a: said.append(("error", *a)),
                              show_page=shown.append, presence=watch)
        win._udev_filters = lambda: Window._udev_filters(win)
        Window.reread(win, report=True)
        self.assertEqual(said[-1][:2], ("info", "The configuration was read again"))
        self.assertIn("1 device(s), 1 tag(s), 2 action(s).", said[-1][2])
        win.main.write_text("[devices.x]\nmatch = {}\n")
        Window.reread(win, report=True)
        self.assertEqual(said[-1][:2], ("error", "The configuration has errors"))
        self.assertEqual(shown, ["problems"])
        Window.reread(win)                          # the file watcher: says nothing
        self.assertEqual(len(said), 2)


    def test_a_font_becomes_the_css_for_what_it_gives(self):
        from udevmon.gui import fonts
        self.assertEqual(fonts.declarations("Serif Bold Italic 13"),
                         'font-family: "Serif"; font-size: 13pt; font-weight: 700; '
                         'font-style: italic;')
        self.assertEqual(fonts.declarations("Sans 12px"),     # regular, as chosen
                         'font-family: "Sans"; font-size: 12px; font-weight: 400; '
                         'font-style: normal;')
        self.assertNotIn("font-size", fonts.declarations("Monospace"))
        self.assertEqual(fonts.css({}), "")
        sheet = fonts.css({"text": "Serif 13", "code": "DejaVu Sans Mono 12"})
        self.assertIn("messagedialog", sheet.splitlines()[0])
        self.assertTrue(sheet.splitlines()[1].startswith(".monospace, .monospace *"))
        provider = Gtk.CssProvider()
        provider.load_from_data(sheet.encode())        # GTK takes it

    def test_the_fonts_dialog_applies_and_saves_each_choice(self):
        from unittest import mock
        from udevmon.gui import fonts
        saved = []
        with mock.patch.object(fonts, "apply") as applied:
            dialog = fonts.FontsDialog(self.win, load=lambda: {"code": "Monospace 11"},
                                       save=lambda f: saved.append(dict(f)))
            self.assertFalse(dialog.same["code"].get_active())
            self.assertTrue(dialog.same["text"].get_active())
            self.assertFalse(dialog.button["text"].get_sensitive())
            dialog.button["text"].set_font("Serif 14")
            dialog.same["text"].set_active(False)
            self.assertEqual(saved[-1], {"code": "Monospace 11", "text": "Serif 14"})
            dialog.button["titles"].set_font("Sans Bold 22")
            dialog.button["titles"].emit("font-set")        # while "use the text font"
            self.assertNotIn("titles", saved[-1])
            dialog.same["titles"].set_active(False)
            dialog.button["titles"].emit("font-set")
            self.assertEqual(saved[-1]["titles"], "Sans Bold 22")
            for role in ("text", "titles", "code"):         # "Use the desktop's fonts"
                dialog.same[role].set_active(True)
            self.assertEqual(saved[-1], {})
            self.assertEqual(applied.call_args.args[0], {})
            dialog.destroy()

    def test_a_font_that_cannot_be_saved_still_shows_and_says_so(self):
        from unittest import mock
        from udevmon.gui import fonts

        def refuse(f):
            raise OSError("read-only folder")
        with mock.patch.object(fonts, "apply") as applied:
            dialog = fonts.FontsDialog(self.win, load=dict, save=refuse)
            dialog.same["text"].set_active(False)
            self.assertTrue(applied.called)
            self.assertIn("not kept for next time: read-only folder",
                          dialog.problem.get_text())
            dialog.destroy()


    def test_another_udevmon_running_is_offered_a_restart(self):
        from types import SimpleNamespace
        from unittest import mock
        from udevmon import __version__
        from udevmon.gui import model, servicepage, system

        def buttons(widget):
            if isinstance(widget, Gtk.Button) and not isinstance(widget, Gtk.ToggleButton):
                yield widget
            if isinstance(widget, Gtk.Container):
                for child in widget.get_children():
                    yield from buttons(child)
        self.win.config_option = None
        active = system.ServiceState(True, True, True)
        cases = (("incompatible", {}, "cannot talk", True),
                 ("running", {"version": "0.10.1"}, "restart it to use", True),
                 ("running", {"version": __version__}, None, False))
        for state, status, says, offered in cases:
            with self.subTest(state=state, status=status), \
                    mock.patch.object(system, "service_state", return_value=active), \
                    mock.patch.object(system, "checks", return_value=[]), \
                    mock.patch.object(system, "restart") as restart:
                self.win.link = SimpleNamespace(
                    state=SimpleNamespace(state=state, status=status,
                                          message="cannot talk"),
                    refresh=lambda: None)
                self.win.update = lambda: None
                page = servicepage.ServicePage(self.win)
                page.update(self.win)
                found = [b for b in buttons(page) if b.get_label() == "Restart"]
                self.assertEqual(bool(found), offered)
                if found:
                    found[0].clicked()
                    restart.assert_called_once()
                text = model.about_text(__version__, state, status.get("version"))
                if state == "incompatible":
                    self.assertIn("cannot talk to: restart it", text)

    def test_unusual_values_and_the_event_order_read_back_as_they_were(self):
        # review 2026-12: the spin buttons clamped order to 0..1000 and rounded the
        # timeout, and the events came back in the GUI's own order
        import dataclasses
        from udevmon.gui import model
        from udevmon.gui.editor import ActionEditor
        old = dataclasses.replace(model.ActionDraft.from_action(self.cfg.actions[0]),
                                  order=-5, timeout=2.5, retry_delay=0.25,
                                  on=["unmounted", "mounted"])
        editor = ActionEditor(self.win, old, old)
        self.assertEqual(editor.draft(), old)
        self.assertEqual(editor.draft().update_steps(old), [])
        for value in (5000, 20000):
            editor.destroy()
            big = dataclasses.replace(old, order=value)
            editor = ActionEditor(self.win, big, big)
            self.assertEqual(editor.draft().order, value)
        editor.destroy()

    def test_the_autostart_choice_survives_a_redraw(self):
        from types import SimpleNamespace
        from unittest import mock
        from udevmon.gui import servicepage, system
        self.win.link = SimpleNamespace(state=SimpleNamespace(state="stopped", status={}))
        self.win.config_option = None
        unit = system.ServiceState(False, False, False)        # not installed yet
        with mock.patch.object(system, "service_state", return_value=unit), \
                mock.patch.object(system, "checks", return_value=[]):
            page = servicepage.ServicePage(self.win)
            page.update(self.win)
            self.assertTrue(page.at_login.get_active())
            page.at_login.set_active(False)
            page.update(self.win)                   # an event or the status poll
            self.assertFalse(page.at_login.get_active())

    def test_an_installer_refusal_is_an_error_dialog(self):
        from types import SimpleNamespace
        from unittest import mock
        from udevmon.gui import launcher, servicepage, system
        self.win.link = SimpleNamespace(state=SimpleNamespace(state="stopped", status={}),
                                        refresh=lambda: None)
        self.win.config_option = None
        errors = []
        self.win.error = lambda title, text: errors.append(text)
        self.win.update = lambda: None
        unit = system.ServiceState(False, False, False)
        refuse = mock.Mock(side_effect=ValueError("systemd refuses that path"))
        with mock.patch.object(system, "service_state", return_value=unit), \
                mock.patch.object(system, "checks", return_value=[]), \
                mock.patch.object(launcher, "install", refuse):
            page = servicepage.ServicePage(self.win)
            page.update(self.win)
            page._run(refuse)
            button = mock.Mock(get_active=lambda: True)
            page._launcher(button)
        self.assertEqual(errors, ["systemd refuses that path"] * 2)

    def test_the_plugged_tree_keeps_its_place_and_shows_details(self):
        from types import SimpleNamespace
        from udevmon.events import Endpoint
        from udevmon.gui.plugged import PluggedPage

        def usb(port, model, serial=None, hub=False):
            props = {"port_path": port, "model": model, "vendor_id": "1234",
                     "product_id": "5678", "syspath": f"/sys/{port}"}
            if serial:
                props["serial"] = serial
            if hub:
                props["udev_bdeviceclass"] = "09"
            return Endpoint("udev", f"/sys/{port}", props)
        hub, stick, other = usb("2-1", "Hub", hub=True), usb("2-1.2", "Stick", "SER1"), \
            usb("2-3", "Mouse", "M1")
        dock, keyboard = usb("2-4", "Dock", hub=True), usb("2-4.1", "Keyboard", "K1")
        self.win.presence = SimpleNamespace(things=[hub, stick, dock, keyboard], parents={},
                                            system=set(), problem="")
        self.win.new_action = lambda *a, **k: None
        page = PluggedPage(self.win)
        page.update(self.win)
        root = page.store.get_iter_first()
        self.assertIn("Hub", page.store[root][2])
        self.assertIn("alpha", page.store[root][2])            # hidden hub, greyed
        page.tree.get_selection().select_iter(page.store.iter_children(root))
        self.assertEqual(page.selected, stick.key)

        def texts(widget):
            if isinstance(widget, Gtk.Label):
                yield widget.get_text()
            elif isinstance(widget, Gtk.Button) and widget.get_label():
                yield widget.get_label()
            if isinstance(widget, Gtk.Container):
                for child in widget.get_children():
                    yield from texts(child)
        shown = list(texts(page.pane))
        self.assertIn("SER1", shown)
        self.assertIn("Name it…", shown)
        docked = page.store.iter_next(root)
        page.tree.collapse_row(page.store.get_path(docked))      # the dock's branch
        self.win.presence.things = [hub, stick, dock, keyboard, other]   # a mouse arrives
        page.update(self.win)
        self.assertEqual(page.selected, stick.key)               # still selected
        self.assertIn("SER1", list(texts(page.pane)))
        it = page.store.get_iter_first()
        while it is not None and "Dock" not in page.store[it][2]:
            it = page.store.iter_next(it)
        self.assertFalse(page.tree.row_expanded(page.store.get_path(it)))   # still closed
        self.win.presence.things = [hub, dock, keyboard, other]  # the stick is gone
        page.update(self.win)
        self.assertIsNone(page.selected)

    def plugged(self, things):
        from types import SimpleNamespace
        from udevmon.gui.plugged import PluggedPage
        self.win.presence = SimpleNamespace(things=things, parents={}, system=set(),
                                            problem="")
        self.win.new_action = lambda *a, **k: None
        page = PluggedPage(self.win)
        page.update(self.win)
        return page

    @staticmethod
    def usb(port, model, hub=False):
        from udevmon.events import Endpoint
        props = {"port_path": port, "model": model, "vendor_id": "1", "product_id": "2",
                 "serial": model}
        if hub:
            props["udev_bdeviceclass"] = "09"
        return Endpoint("udev", f"/sys/{port}", props)

    def test_the_details_pane_stays_as_it_is_across_updates(self):
        hub, nic = self.usb("2-1", "hub", True), self.usb("2-1.1", "nic")
        page = self.plugged([hub, nic])
        page.tree.get_selection().select_iter(
            page.store.iter_children(page.store.get_iter_first()))

        def expander():
            return next(w for card in page.pane.get_children()
                        for w in card.get_children() if isinstance(w, Gtk.Expander))
        expander().set_expanded(True)
        page.update(self.win)                           # an event, a result
        self.assertTrue(expander().get_expanded())
        self.win.presence.things = [hub, nic, self.usb("2-3", "mouse")]
        page.update(self.win)                           # something else plugged in
        self.assertTrue(expander().get_expanded())

    def test_branches_inside_a_closed_one_come_back_as_they_were(self):
        page = self.plugged([self.usb("usb2", "root", True), self.usb("2-1", "hub", True),
                             self.usb("2-1.1", "nic")])

        def path(depth):
            it = page.store.get_iter_first()
            for _ in range(depth):
                it = page.store.iter_children(it)
            return page.store.get_path(it)
        page.tree.collapse_row(path(0))
        page.update(self.win)
        page.tree.expand_row(path(0), False)            # the user opens the bus again
        self.assertTrue(page.tree.row_expanded(path(1)))       # its hub as it was: open
        page.tree.collapse_row(path(1))                 # the user closes the hub
        page.tree.collapse_row(path(0))
        page.tree.expand_row(path(0), False)
        self.assertFalse(page.tree.row_expanded(path(1)))      # closed, as left
        page.update(self.win)
        self.assertFalse(page.tree.row_expanded(path(1)))


if __name__ == "__main__":
    unittest.main()
