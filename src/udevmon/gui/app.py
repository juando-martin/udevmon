# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The GUI's application and main window (GTK 3, spec 14).

One window with a sidebar of screens. The window holds the configuration as last
read (:class:`udevmon.gui.model.Snapshot`, read again when a file changes) and the
link to the daemon (:class:`udevmon.gui.daemonlink.DaemonLink`); each screen draws
itself from those in ``update()``.
"""

from __future__ import annotations

import sys
from .i18n import _
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

from .. import __version__  # noqa: E402
from . import model  # noqa: E402
from .daemonlink import DaemonLink  # noqa: E402
from .presence import Presence  # noqa: E402
from .launcher import APP_ID  # noqa: E402

#: The icon that comes with the package, used when no icon theme has udevmon's
#: (``udevmon gui install`` puts it in the user's theme).
LOGO = Path(__file__).parent / "data" / "udevmon.svg"

#: The application's own styles, on top of the user's GTK theme.
CSS = b"""
.udevmon-card { background-color: @theme_base_color; border: 1px solid @borders;
                border-radius: 8px; padding: 14px 16px; }
.udevmon-card-title { font-weight: bold; }
.udevmon-dim { opacity: 0.75; }
.udevmon-big { font-size: 1.5em; font-weight: bold; }
.udevmon-dot { font-size: 1.4em; }
.udevmon-ok { color: #26a269; }
.udevmon-warn { color: #c68400; }
.udevmon-off { color: #9a9996; }
.udevmon-error { color: #c01c28; }
.udevmon-badge { border-radius: 9px; padding: 1px 8px; font-size: smaller;
                 font-weight: bold; }
.udevmon-badge-ok { background-color: #dff3e7; color: #135c35; }
.udevmon-badge-bad { background-color: #fbe0e2; color: #9b1420; }
.udevmon-badge-medium { background-color: #fdf0cf; color: #6b4600; }
.udevmon-badge-dim { background-color: #ececea; color: #3d3846; }
.udevmon-banner-paused { background-color: #fdf3d8; border-color: #e5c470; }
"""

#: The screens in sidebar order, each as (name, title).
PAGES = (("overview", _("Overview")), ("plugged", _("Plugged in now")),
         ("devices", _("Devices and tags")), ("actions", _("Actions")),
         ("problems", _("Problems")), ("service", _("Background service")))


def card(*children, spacing: int = 8) -> Gtk.Box:
    """A framed box holding ``children`` one under the other."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
    box.get_style_context().add_class("udevmon-card")
    for child in children:
        box.pack_start(child, False, False, 0)
    return box


def label(text: str, *classes: str, wrap: bool = True, markup: bool = False,
          selectable: bool = False, width: int = 40) -> Gtk.Label:
    """A left-aligned label (wrapping by default) with the given style classes. A
    wrapping label asks for about ``width`` characters and takes more if there is
    room."""
    widget = Gtk.Label(xalign=0, wrap=wrap, selectable=selectable)
    if wrap:
        widget.set_max_width_chars(width)
    if markup:
        widget.set_markup(text)
    else:
        widget.set_text(text)
    if wrap:
        widget.set_line_wrap_mode(2)          # Pango.WrapMode.WORD_CHAR
    for c in classes:
        widget.get_style_context().add_class(c)
    return widget


def badge(text: str, kind: str) -> Gtk.Label:
    """A small rounded label: ``kind`` is ``ok``, ``bad``, ``medium`` or ``dim``."""
    widget = Gtk.Label(label=text, valign=Gtk.Align.CENTER)
    ctx = widget.get_style_context()
    ctx.add_class("udevmon-badge")
    ctx.add_class(f"udevmon-badge-{kind}")
    return widget


def clear(box: Gtk.Container) -> None:
    """Remove every child of ``box``."""
    for child in box.get_children():
        box.remove(child)


class Window(Gtk.ApplicationWindow):
    """The main window: header bar, sidebar, and the screens."""

    def __init__(self, app: "Application"):
        super().__init__(application=app, title="udevmon")
        self.set_default_size(1100, 720)
        if Gtk.IconTheme.get_default().has_icon("udevmon"):
            self.set_icon_name("udevmon")
        else:                                   # no menu entry installed: the package's
            self.set_icon_from_file(str(LOGO))
        self.main = app.main
        #: the configuration file to pass on to the service and the launcher, if any
        self.config_option = app.main if app.explicit else None
        self.snapshot = model.load(self.main)
        self.link = DaemonLink(self.main, self)
        self.presence = Presence(self._presence_changed, self._udev_filters())
        self._reload_timer = None
        self._monitors = []

        header = Gtk.HeaderBar(show_close_button=True, title="udevmon")
        menu = Gio.Menu()
        menu.append(_("Read the configuration again"), "win.reread")
        menu.append(_("Fonts…"), "win.fonts")
        button = Gtk.MenuButton(menu_model=menu, tooltip_text=_("Main menu"))
        button.add(Gtk.Image.new_from_icon_name("open-menu-symbolic", Gtk.IconSize.BUTTON))
        header.pack_end(button)
        helps = Gio.Menu()
        pages = Gio.Menu()
        pages.append(_("User guide"), "win.guide")
        pages.append(_("What’s new"), "win.news")
        pages.append(_("Report a problem"), "win.problem")
        helps.append_section(None, pages)
        about = Gio.Menu()
        about.append(_("About udevmon"), "win.about")
        helps.append_section(None, about)
        self.help_button = Gtk.MenuButton(menu_model=helps, tooltip_text=_("Help"))
        self.help_button.add(Gtk.Image.new_from_icon_name("dialog-question-symbolic",
                                                          Gtk.IconSize.BUTTON))
        header.pack_end(self.help_button)
        self.set_titlebar(header)
        for name, handler in (("reread", lambda *_: self.reread(report=True)),
                              ("fonts", lambda *_: self.choose_fonts()),
                              ("guide", lambda *_: self.open_help("guide")),
                              ("news", lambda *_: self.open_help("news")),
                              ("problem", lambda *_: self.open_help("problem")),
                              ("about", lambda *_: self.about())):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)

        from .devicespage import ActionsPage, DevicesPage
        from .overview import OverviewPage
        from .plugged import PluggedPage
        from .problems import ProblemsPage
        from .servicepage import ServicePage
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        built = {"overview": OverviewPage, "plugged": PluggedPage, "devices": DevicesPage,
                 "actions": ActionsPage, "problems": ProblemsPage, "service": ServicePage}
        self.pages = {}
        for name, title in PAGES:
            page = built[name](self)
            scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
            scroller.add(page)
            self.stack.add_titled(scroller, name, title)
            self.pages[name] = page
        sidebar = Gtk.StackSidebar(stack=self.stack)
        sidebar.set_size_request(200, -1)
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        body.pack_start(sidebar, False, False, 0)
        body.pack_start(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL), False, False, 0)
        body.pack_start(self.stack, True, True, 0)
        self.add(body)
        self.stack.connect("notify::visible-child-name", lambda *_: self._shown())
        self._watch_files()
        self.connect("destroy", lambda *_: (self.link.stop(), self.presence.stop()))
        self.update()
        self.link.start()
        self.presence.start()

    # -- state ----------------------------------------------------------------------
    def update(self) -> None:
        """Draw every screen again from the snapshot and the daemon's state."""
        for page in self.pages.values():
            page.update(self)

    def _shown(self) -> None:
        """A screen was chosen: the service screen asks ``systemctl`` afresh, since the
        unit may have been changed outside the GUI."""
        if self.stack.get_visible_child_name() == "service":
            page = self.pages["service"]
            page.refresh_unit()
            page.update(self)

    def _udev_filters(self) -> tuple:
        """The udev filters the hardware watch uses: the configuration's (its
        ``[daemon] udev_filters``), or USB devices when it does not load."""
        cfg = self.snapshot.config
        return tuple(cfg.settings.udev_filters) if cfg else ("usb/usb_device",)

    def _presence_changed(self) -> None:
        page = self.pages.get("plugged")
        if page is not None:
            page.update(self)
        devices = self.pages.get("devices")
        if devices is not None:
            devices.update(self)

    def save(self, steps: list, what: str, snapshot: model.Snapshot | None = None) -> bool:
        """Make the change ``steps`` (``model.save``) and read the configuration again;
        on failure tell the user, with ``what`` as the title (nothing was written).
        ``snapshot`` is the configuration the change was made from (a dialog's, as it
        was when it opened; default the window's): if the files changed since, nothing
        is written. Whether it was saved."""
        if not steps:
            return True
        try:
            model.save(snapshot or self.snapshot, steps)
        except model.apply.ApplyError as e:
            detail = e.message + ("\n\n" + e.stderr.strip() if e.stderr.strip() else "")
            self.error(what, detail)
            self.reread()
            return False
        self.reread()
        return True

    def new_action(self, device: str, is_filesystem: bool, *, first: bool = False) -> None:
        """Open the action editor for a new action of ``device``, its event guessed
        (``first``: the device was just named; spec 14.3)."""
        from .editor import ActionEditor
        if self.snapshot.config is None or device not in self.snapshot.config.devices:
            return
        ActionEditor(self, model.ActionDraft.for_device(device, is_filesystem),
                     first=first).edit()

    def info(self, title: str, text: str) -> None:
        """Tell the user something, with an OK button."""
        dialog = Gtk.MessageDialog(transient_for=self, modal=True,
                                   message_type=Gtk.MessageType.INFO,
                                   buttons=Gtk.ButtonsType.OK, text=title)
        dialog.format_secondary_text(text)
        dialog.run()
        dialog.destroy()

    def confirm(self, title: str, text: str, yes: str) -> bool:
        """Ask before doing something; ``yes`` is the button that goes ahead."""
        dialog = Gtk.MessageDialog(transient_for=self, modal=True,
                                   message_type=Gtk.MessageType.QUESTION,
                                   buttons=Gtk.ButtonsType.NONE, text=title)
        dialog.format_secondary_text(text)
        dialog.add_button(_("Cancel"), Gtk.ResponseType.CANCEL)
        dialog.add_button(yes, Gtk.ResponseType.OK)
        answer = dialog.run()
        dialog.destroy()
        return answer == Gtk.ResponseType.OK

    def show_page(self, name: str) -> None:
        """Switch to the screen ``name`` (one of :data:`PAGES`)."""
        self.stack.set_visible_child_name(name)

    def reread(self, *, report: bool = False) -> None:
        """Read the configuration again and redraw. With ``report`` (the menu's "Read
        the configuration again"), say how it went: its errors, with the Problems
        screen shown, or what was read."""
        self.snapshot = model.load(self.main)
        filters = self._udev_filters()
        if self.snapshot.config is not None and filters != self.presence.udev_filters:
            # watch what the configuration now says (a broken one changes nothing)
            self.presence.stop()
            self.presence = Presence(self._presence_changed, filters)
            self.presence.start()
        self.update()
        if not report:
            return
        snap = self.snapshot
        if snap.config is None:
            self.show_page("problems")
            self.error(_("The configuration has errors"),
                       "\n".join(f.message for f in snap.errors[:5])
                       + (_("\n… and {n} more.").format(n=len(snap.errors) - 5)
                          if len(snap.errors) > 5 else "")
                       + _("\n\nNothing can be changed here until they are fixed."))
            return
        cfg = snap.config
        text = _("{d} device(s), {t} tag(s), {a} action(s).").format(
            d=len(cfg.devices), t=len(cfg.tags), a=len(cfg.actions))
        if snap.findings:
            text += " " + _("{n} warning(s) or note(s): see Problems.").format(
                n=len(snap.findings))
        self.info(_("The configuration was read again"), text)

    def _watch_files(self) -> None:
        """Read the configuration again shortly after its folder changes (an edit by
        hand, another program, or the GUI's own save)."""
        for folder in (self.main.parent, self.main.with_suffix(".d")):
            try:
                monitor = Gio.File.new_for_path(str(folder)).monitor_directory(
                    Gio.FileMonitorFlags.NONE, None)
            except GLib.Error:
                continue
            monitor.connect("changed", lambda *_: self._soon())
            self._monitors.append(monitor)

    def _soon(self) -> None:
        if self._reload_timer is not None:
            GLib.source_remove(self._reload_timer)
        self._reload_timer = GLib.timeout_add(300, self._reload_now)

    def _reload_now(self) -> bool:
        self._reload_timer = None
        try:
            texts = model.apply.texts(self.main)
        except (OSError, UnicodeDecodeError):
            texts = None                        # unreadable now: load says why
        if texts is None or texts != self.snapshot.texts:
            self.reread()
        return False

    # -- the daemon's listener ------------------------------------------------------
    def daemon_changed(self, state) -> None:
        """The daemon's state changed (DaemonLink listener)."""
        self.update()

    def daemon_event(self, params: dict) -> None:
        """An event came (DaemonLink listener)."""
        self.update()

    def daemon_handled(self, params: dict) -> None:
        """The daemon handled an event (DaemonLink listener)."""

    def daemon_result(self, params: dict) -> None:
        """An action ended (DaemonLink listener)."""
        self.update()

    # -- dialogs --------------------------------------------------------------------
    def choose_fonts(self) -> None:
        """The Fonts dialog (:class:`udevmon.gui.fonts.FontsDialog`)."""
        from .fonts import FontsDialog
        FontsDialog(self).choose()

    def open_help(self, page: str) -> None:
        """Open a page of :data:`udevmon.gui.model.HELP_URLS` in the web browser."""
        url = model.HELP_URLS[page]
        try:
            Gtk.show_uri_on_window(self, url, Gdk.CURRENT_TIME)
        except GLib.Error as e:
            self.error(_("The page could not be opened"),
                       _("Open {url} in your web browser. ({e})").format(url=url,
                                                                        e=e.message))

    def about(self) -> None:
        """Show the About dialog until it is closed."""
        dialog = self.about_dialog()
        dialog.run()
        dialog.destroy()

    def about_dialog(self) -> Gtk.AboutDialog:
        """The About dialog: this version, and the background service's when it
        differs (:func:`udevmon.gui.model.about_text`)."""
        state = self.link.state
        dialog = Gtk.AboutDialog(transient_for=self, modal=True, program_name="udevmon",
                                 version=__version__,
                                 comments=model.about_text(__version__, state.state,
                                                           state.status.get("version")),
                                 website=model.HELP_URLS["home"],
                                 license_type=Gtk.License.GPL_3_0)
        if Gtk.IconTheme.get_default().has_icon("udevmon"):
            dialog.set_logo_icon_name("udevmon")
        else:
            dialog.set_logo(GdkPixbuf.Pixbuf.new_from_file_at_size(str(LOGO), 128, 128))
        return dialog

    def error(self, title: str, text: str) -> None:
        """Tell the user something went wrong."""
        dialog = Gtk.MessageDialog(transient_for=self, modal=True,
                                   message_type=Gtk.MessageType.ERROR,
                                   buttons=Gtk.ButtonsType.CLOSE, text=title)
        dialog.format_secondary_text(text)
        dialog.run()
        dialog.destroy()


class Application(Gtk.Application):
    """The GUI: one window, one instance (a second start shows the first)."""

    def __init__(self, main: Path, explicit: bool = False):
        """``explicit``: ``main`` was given with ``--config`` (the service and the
        launcher the GUI installs then use it too)."""
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.main = Path(main)
        self.explicit = explicit
        self.window = None

    def do_startup(self):
        """Load the styles and the fonts chosen in the Fonts dialog."""
        Gtk.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        from . import fonts, prefs
        fonts.apply(prefs.load())                 # the fonts chosen last time

    def do_activate(self):
        """Show the window, making it first if needed."""
        if self.window is None:
            self.set_accels_for_action("win.guide", ["F1"])
            self.window = Window(self)
            self.window.show_all()
        self.window.present()


def run(main: Path, explicit: bool = False) -> int:
    """Run the GUI for the configuration ``main`` (``explicit``: given with
    ``--config``) until its window is closed; the exit status."""
    return Application(main, explicit).run(sys.argv[:1])
