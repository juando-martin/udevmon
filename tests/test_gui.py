# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""``udevmon gui``: the launcher, the commands, and the screens' helpers."""

import contextlib
import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from udevmon import cli
from udevmon.gui import launcher

try:
    from gi.repository import GLib  # noqa: F401
    HAVE_GLIB = True
except ImportError:
    HAVE_GLIB = False
try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk  # noqa: F401
    HAVE_GTK = True
except (ImportError, ValueError):
    HAVE_GTK = False


def run_cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(list(args))
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue(), err.getvalue()


class LauncherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        patcher = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.data)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_install_and_uninstall(self):
        rc, out, _ = run_cli("gui", "install")
        self.assertEqual(rc, 0)
        desktop = self.data / "applications" / f"{launcher.APP_ID}.desktop"
        icon = self.data / "icons" / "hicolor" / "scalable" / "apps" / "udevmon.svg"
        self.assertIn(str(desktop), out)
        text = desktop.read_text()
        self.assertIn(" gui\n", text)
        self.assertIn("Icon=udevmon", text)
        self.assertNotIn("--config", text)
        self.assertTrue(icon.read_bytes().startswith(b"<svg"))
        rc, out, _ = run_cli("gui", "uninstall")
        self.assertEqual(rc, 0)
        self.assertFalse(desktop.exists() or icon.exists())
        rc, out, _ = run_cli("gui", "uninstall")
        self.assertIn("Nothing to remove", out)

    def test_an_explicit_config_goes_into_the_launcher(self):
        run_cli("--config", "/some/where/config.toml", "gui", "install")
        text = launcher.desktop_path().read_text()
        self.assertIn('"--config" "/some/where/config.toml" gui', text)

    def test_a_foreign_launcher_is_left_alone(self):
        path = launcher.desktop_path()
        path.parent.mkdir(parents=True)
        path.write_text("[Desktop Entry]\nExec=something-else\n")
        rc, _, err = run_cli("gui", "uninstall")
        self.assertEqual(rc, 1)
        self.assertIn("not written by udevmon", err)
        self.assertTrue(path.exists())

    def test_without_gtk_it_says_what_to_install(self):
        with mock.patch.object(launcher, "gtk_problem", return_value="needs GTK 3: x"):
            rc, _, err = run_cli("gui")
        self.assertEqual(rc, 1)
        self.assertIn("error: needs GTK 3", err)

    def test_the_gtk_problem_names_the_packages(self):
        real_import = __import__

        def no_gi(name, *a, **kw):
            if name == "gi":
                raise ImportError("no gi")
            return real_import(name, *a, **kw)
        with mock.patch("builtins.__import__", side_effect=no_gi):
            problem = launcher.gtk_problem()
        self.assertIn("gir1.2-gtk-3.0", problem)


class DaemonLinkTests(unittest.TestCase):
    """What the link keeps from notifications (no socket needed)."""

    def setUp(self):
        from udevmon.gui.daemonlink import DaemonLink
        self.listener = mock.Mock()
        self.link = DaemonLink(Path("/x/config.toml"), self.listener)

    def event(self, kind, key, **props):
        self.link._notified("event", {"kind": kind, "source": "udev", "key": key,
                                      "props": props, "time": 1.0})

    def test_arrivals_follow_plugs_and_unplugs(self):
        self.event("connected", "/a", model="A")
        self.event("connected", "/b", model="B")
        self.event("disconnected", "/a")
        self.assertEqual([t["key"] for t in self.link.state.arrivals], ["/b"])
        self.assertEqual([t["key"] for t in self.link.state.present], ["/b"])
        self.assertEqual(self.listener.daemon_event.call_count, 3)

    def test_results_are_kept_newest_first(self):
        self.link._notified("result", {"action": "one"})
        self.link._notified("result", {"action": "two"})
        self.assertEqual([r["action"] for r in self.link.state.results], ["two", "one"])

    def test_a_reconnect_while_draining_leaves_the_new_connection_alone(self):
        old, new = mock.Mock(), mock.Mock()
        old.notification.return_value = ("lost", {})
        old.has_buffered.side_effect = OSError("closed")
        self.link._conn = old

        def reconnect():
            self.link._conn = new
        with mock.patch("udevmon.control.call", side_effect=OSError("gone")), \
                mock.patch.object(self.link, "_connect", side_effect=reconnect):
            self.assertFalse(self.link._drain(read=True))
        self.assertIs(self.link._conn, new)
        new.close.assert_not_called()

    @unittest.skipUnless(HAVE_GLIB, "PyGObject is not installed")
    def test_a_timed_pause_is_checked_again_when_it_ends(self):
        self.link._conn = mock.Mock()
        with mock.patch("gi.repository.GLib.timeout_add_seconds",
                        side_effect=[11, 12]) as add, \
                mock.patch("udevmon.gui.daemonlink.time.time", return_value=1000.0):
            self.link._set(state="paused", status={"paused": True, "until": 1060})
        delays = sorted(call.args[0] for call in add.call_args_list)
        self.assertEqual(delays, [15, 61])
        self.assertEqual((self.link._poll, self.link._wake), (11, 12))

    def test_same_file(self):
        from udevmon.gui.daemonlink import same_file
        self.assertTrue(same_file("/tmp/../tmp/x", "/tmp/x"))
        self.assertFalse(same_file("/tmp/x", "/tmp/y"))


@unittest.skipUnless(HAVE_GLIB, "PyGObject is not installed")
class HelloTests(unittest.TestCase):
    """The link starts each connection with ``hello``, on a real control socket whose
    ``hello`` is the daemon's own."""

    def setUp(self):
        from tests.test_control_protocol import Server
        from udevmon import control, daemon
        self.control = control
        self.speaks = control.PROTOCOL              # the protocol the daemon answers in
        self.calls = []

        def handler(method, params):
            self.calls.append(method)
            if method == "hello":
                with mock.patch.object(control, "PROTOCOL", self.speaks):
                    return daemon.Daemon._hello(daemon.Daemon, params)
            if method == "status":
                return {"config": "/x/config.toml", "paused": False, "version": "9"}, None
            if method == "results":
                return {"results": []}, None
            if method == "subscribe":
                return {"present": []}, control.Subscription()
            raise control.UnknownMethod(method)
        server = Server()
        server.calls, server.subs = [], []
        server.server = control.ControlServer(handler)   # swapped in before it starts
        with mock.patch.object(control, "ControlServer", lambda h: server.server):
            Server.setUp(server)
        self.addCleanup(server.doCleanups)
        from udevmon.gui.daemonlink import DaemonLink
        self.listener = mock.Mock()
        self.link = DaemonLink(Path("/x/config.toml"), self.listener, path=server.server.path)
        self.addCleanup(self.link.stop)

    def connect(self):
        with mock.patch.object(self.link, "_retry_later") as retry:
            self.link._connect()
        return retry

    def test_the_same_protocol_connects(self):
        self.connect()
        self.assertEqual(self.calls[:2], ["hello", "status"])
        self.assertEqual(self.link.state.state, "running")
        self.assertEqual(self.link.state.hello["protocol"], self.control.PROTOCOL)
        self.assertIn("dropin-owner", self.link.state.hello["features"])

    def test_another_protocol_is_refused_at_once_and_said(self):
        self.speaks = self.control.PROTOCOL + 1
        retry = self.connect()
        self.assertEqual(self.calls, ["hello"])     # nothing else is tried
        self.assertEqual(self.link.state.state, "incompatible")
        self.assertIn(f"speaks protocol {self.speaks} and this window protocol "
                      f"{self.control.PROTOCOL}", self.link.state.message)
        self.assertIsNone(self.link._conn)
        retry.assert_called_once()                  # a restarted service is found again

    def test_what_counts_as_another_protocol(self):
        from udevmon.gui.daemonlink import incompatible
        c = self.control
        self.assertTrue(incompatible(c.ProtocolError("not JSON")))
        self.assertTrue(incompatible(c.Refused("protocol-mismatch", "x", protocol=2)))
        self.assertTrue(incompatible(c.UnknownMethod("hello")))
        self.assertFalse(incompatible(c.Refused("internal", "boom",
                                                code=c.INTERNAL_ERROR)))

    def test_an_answer_this_window_does_not_understand(self):
        from udevmon.gui.daemonlink import incompatible_message
        text = incompatible_message(self.control.ProtocolError(
            "the daemon speaks an older protocol; restart it"))
        self.assertIn("does not understand (the daemon speaks an older protocol", text)


@unittest.skipUnless(HAVE_GTK, "GTK 3 is not installed")
class OverviewHelperTests(unittest.TestCase):
    def setUp(self):
        from udevmon.gui import overview
        self.o = overview

    def test_result_lines(self):
        line = self.o.result_line
        self.assertEqual(line({"action": "copy", "device": "stick", "event": "mounted",
                               "status": 0})[2:], ("done", "ok"))
        head, detail, text, kind = line({"action": "copy", "event": "mounted", "status": 2,
                                         "attempts": 3})
        self.assertEqual((text, kind), ("failed", "bad"))
        self.assertIn("exit status 2 after 3 tries", detail)
        self.assertIn("an unnamed thing mounted → copy", head)
        self.assertEqual(line({"action": "x", "status": None,
                               "failure": "timed out after 60 s"})[1:],
                         ("timed out after 60 s", "failed", "bad"))
        self.assertEqual(line({"action": "x", "status": None,
                               "failure": "skipped: no mountpoint"})[2:],
                         ("skipped", "dim"))

    def test_when(self):
        now = time.mktime((2026, 12, 11, 15, 0, 0, 0, 0, -1))
        self.assertEqual(self.o.when(now - 3600, now), "14:00")
        self.assertIn("Dec", self.o.when(now - 86400 * 3, now))

    def test_unnamed_things(self):
        from udevmon import config as C
        cfg = C.parse({"devices": {"stick": {"match": {"fs_uuid": "A"}}}})
        things = [{"source": "udisks", "key": "/a", "props": {"fs_uuid": "A"}},
                  {"source": "udisks", "key": "/b", "props": {"fs_uuid": "B"}},
                  {"source": "udev", "key": "/h",
                   "props": {"udev_id_usb_interfaces": ":090000:"}}]
        self.assertEqual([e.key for e in self.o.unnamed_things(cfg, things)], ["/b"])


if __name__ == "__main__":
    unittest.main()


class DialogTests(unittest.TestCase):
    """The dialogs (tests/gui_dialog_cases.py), run in a child process on a private
    broadwayd, GTK's off-screen backend: GTK picks its display once, when it is first
    imported, and the suite hides the real screen (tests/__init__.py)."""

    def test_dialogs(self):
        import shutil
        import subprocess
        import sys
        if not HAVE_GTK or not shutil.which("broadwayd"):
            self.skipTest("GTK 3 or broadwayd is missing")
        env = {k: v for k, v in os.environ.items() if k != "DISPLAY"}
        for n in range(41, 60):                 # its port, 8080 + n, must be free
            daemon = subprocess.Popen(["broadwayd", f":{n}"], env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.5)
            if daemon.poll() is None:
                break
        else:
            self.skipTest("no free display for broadwayd")
        self.addCleanup(lambda: (daemon.terminate(), daemon.wait()))
        env.update(GDK_BACKEND="broadway", BROADWAY_DISPLAY=f":{n}",
                   PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
        cases = Path(__file__).with_name("gui_dialog_cases.py")
        run = subprocess.run([sys.executable, str(cases)], env=env, capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr[-3000:])
        self.assertRegex(run.stderr, r"Ran [1-9]\d* tests")
        self.assertNotIn("skipped", run.stderr)
