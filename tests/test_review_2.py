# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Fixes from the second code review of 2026-12 (of the first review's fixes)."""

import os
import resource
import signal
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from udevmon import actions as A
from udevmon import config as C
from udevmon import daemon, pause
from udevmon.actions import expand
from udevmon.engine import Engine
from udevmon.gui import model as M


class ShellTests(unittest.TestCase):
    def test_the_users_own_dollar_one_round_trips(self):
        for text in ("df {mountpoint} | awk '{print $1}'", "echo '$1}' {x}",
                     'echo "${X:-{a}}" "${Y:-{b}}"', "cat <<EOF\n{x}\nEOF\necho {y}",
                     "awk '{print ${1}}' {x}"):
            with self.subTest(text=text):
                self.assertEqual(M.shell_text(M.shell_run(text)), text)

    def test_unreadable_here_document_bodies_are_refused(self):
        for text in ("cat <<EOF\n\\{x}\nEOF", 'cat <<EOF\n$(printf "[%s]" {x})\nEOF',
                     "cat <<EOF\n`echo {x}`\nEOF", "cat <<EOF\n$(date) {x}\nEOF"):
            with self.subTest(text=text), self.assertRaises(M.ShellError):
                M.shell_run(text)

    def test_what_follows_such_a_body_is_fine(self):
        run = M.shell_run("cat <<EOF\n$(date) \\$HOME\nEOF\necho {x}")
        done = subprocess.run(expand(run, {"x": "a *"}), capture_output=True, text=True,
                              cwd="/")
        self.assertTrue(done.stdout.endswith("$HOME\na *\n"))


class KillTests(unittest.TestCase):
    def test_a_group_we_may_not_signal_is_no_crash(self):
        proc = mock.Mock(pid=12345)
        proc.poll.return_value = None
        with mock.patch.object(A.os, "killpg", side_effect=PermissionError), \
                self.assertLogs("udevmon.actions", "WARNING"):
            A._kill_group(proc, signal.SIGKILL)
        proc.send_signal.assert_called_once_with(signal.SIGKILL)

    def test_no_sigkill_for_a_group_that_is_gone(self):
        action = C.Action("t", ("d",), (), ("mounted",), ("sleep", "30"), 0.3)
        sent = []
        real = os.killpg

        def killpg(pgid, sig):
            sent.append(sig)
            return real(pgid, sig)
        from udevmon.events import MOUNTED, Endpoint, Event
        event = Event(MOUNTED, Endpoint("udisks", "k", {"mountpoint": "/m"}))
        with mock.patch.object(A.os, "killpg", killpg), \
                self.assertLogs("udevmon.actions", "INFO"):
            self.assertIsNone(A.run_action(action, event, "d"))
        self.assertNotIn(signal.SIGKILL, sent)     # sleep died of SIGTERM


class ReloadTests(unittest.TestCase):
    def test_every_reload_says_until_a_restart(self):
        pause.resume()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text("[daemon]\nmax_workers = 2\n")
            path.chmod(0o600)
            d = daemon.Daemon(path)
            d.cfg = C.load(path)
            d.started_with = d.cfg.settings
            d.runner = mock.Mock()
            d.engine = Engine(d.cfg, d.runner, paused=lambda: False)
            d.sources = []
            path.write_text("[daemon]\nmax_workers = 3\n")
            with self.assertLogs("udevmon.daemon", "INFO"):
                first, _ = d.control("reload", {})
                second, _ = d.control("reload", {})
        self.assertEqual((first["restart_needed"], second["restart_needed"]), (True, True))


class UdevTests(unittest.TestCase):
    def test_a_queued_add_completes_what_the_snapshot_read(self):
        from udevmon.events import Endpoint
        from udevmon.sources import udev as U
        src = U.UdevSource()
        src._cache["/a"] = Endpoint("udev", "/a", {"syspath": "/a", "instance": "i1"})
        src._primed.add("/a")
        self.assertIsNone(src.handle("add", {"syspath": "/a", "serial": "S"}))
        self.assertEqual(src.present()[0].props,
                         {"syspath": "/a", "serial": "S", "instance": "i1"})


class MemoryCapTests(unittest.TestCase):
    def test_many_threads_are_fine_under_the_cap(self):
        if resource.getrlimit(resource.RLIMIT_DATA)[0] == resource.RLIM_INFINITY:
            self.skipTest("no cap (UDEVMON_TESTS_MEMORY_MB=0)")
        done = threading.Event()
        threads = [threading.Thread(target=done.wait, daemon=True) for _ in range(100)]
        try:
            for t in threads:
                t.start()
        finally:
            done.set()
        for t in threads:
            t.join()
