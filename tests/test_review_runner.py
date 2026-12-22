# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The runner's fixes from the code review of 2026-12: a timed-out command's whole group
is killed, nothing starts while paused or after a stop, output lines are bounded, and a
reload says when ``max_workers`` needs a restart."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from udevmon import actions as A
from udevmon import config as C
from udevmon import control, daemon, pause
from udevmon.engine import Engine, Job
from udevmon.events import MOUNTED, Endpoint, Event

from tests.test_retries import FakeStop

EVENT = Event(MOUNTED, Endpoint("udisks", "k", {"mountpoint": "/m"}))


def job(retries=0, delay=1.0):
    return Job(C.Action("a", ("d",), (), ("mounted",), ("true",), 10,
                        retries=retries, retry_delay=delay), "d", None)


class TimeoutTests(unittest.TestCase):
    def test_a_child_that_ignores_sigterm_is_killed_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp) / "pid"
            # the leader dies on SIGTERM; its child ignores it (an ignored signal stays
            # ignored across exec) and would outlive the timeout
            run = ("sh", "-c", f"(trap '' TERM; echo $$ > /dev/null; exec sh -c "
                               f"'echo $$ > {pidfile}; exec sleep 30') & sleep 30")
            action = C.Action("t", ("d",), (), ("mounted",), run, 0.5)
            with mock.patch.object(A, "KILL_GRACE", 0.5), \
                    self.assertLogs("udevmon.actions", "INFO"):
                self.assertIsNone(A.run_action(action, EVENT, "d"))
            pid = int(pidfile.read_text())
        state = Path(f"/proc/{pid}/stat")
        deadline = time.time() + 5
        while state.exists() and state.read_text().split(")")[-1].split()[0] != "Z" \
                and time.time() < deadline:
            time.sleep(0.05)
        self.assertFalse(state.exists() and
                         state.read_text().split(")")[-1].split()[0] != "Z",
                         "the child outlived the timeout")


class BoundedLinesTests(unittest.TestCase):
    def test_an_endless_line_is_logged_in_pieces(self):
        action = C.Action("t", ("d",), (), ("mounted",),
                          ("sh", "-c", "head -c 200000 /dev/zero | tr '\\0' x"), 10)
        with mock.patch.object(A, "MAX_LINE", 50000), \
                self.assertLogs("udevmon.actions", "INFO") as logs:
            self.assertEqual(A.run_action(action, EVENT, "d"), 0)
            time.sleep(0.3)                     # the reader may still be logging
        pieces = [r.getMessage() for r in logs.records if r.getMessage().startswith("[t] ")]
        self.assertEqual(len(pieces), 4)


class StartTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        patcher = mock.patch.object(A, "run_action", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.statuses = []

    def fake(self, action, event, device, tag=None, **kwargs):
        self.calls.append(action.name)
        return self.statuses[len(self.calls) - 1]

    def runner(self):
        runner = A.ActionRunner(1)
        self.addCleanup(runner.shutdown, True)
        runner._stopping = FakeStop()
        return runner

    def test_a_job_queued_before_a_pause_does_not_start(self):
        with mock.patch.object(A.pause_flag, "is_paused", return_value=True), \
                self.assertLogs("udevmon.actions", "WARNING"):
            result = self.runner()._run_one(EVENT, job(), None)
        self.assertEqual((self.calls, result.failure),
                         ([], "not started: automation is paused"))

    def test_a_pause_during_the_wait_ends_the_retries(self):
        self.statuses = [1, 0]
        # not paused for the first attempt and the check before the wait; paused after it
        answers = iter([False, False, True])
        with mock.patch.object(A.pause_flag, "is_paused", lambda: next(answers)), \
                self.assertLogs("udevmon.actions", "INFO"):
            result = self.runner()._run_one(EVENT, job(retries=2), None)
        self.assertEqual((self.calls, result.status), (["a"], 1))

    def test_a_stop_while_waiting_for_a_slot_starts_nothing(self):
        runner = self.runner()

        class Slot:                              # the stop comes while the job waits
            def __enter__(self):
                runner._cancelled.set()

            def __exit__(self, *exc):
                return False
        runner._slots = Slot()
        with mock.patch.object(A.pause_flag, "is_paused", return_value=False), \
                self.assertLogs("udevmon.actions", "WARNING"):
            result = runner._run_one(EVENT, job(), None)
        self.assertEqual((self.calls, result.failure),
                         ([], "not started: the daemon is stopping"))


class ReloadTests(unittest.TestCase):
    def test_a_new_max_workers_needs_a_restart(self):
        pause.resume()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text("[daemon]\nmax_workers = 2\n")
            path.chmod(0o600)
            d = daemon.Daemon(path)
            d.cfg = C.load(path)
            d.runner = mock.Mock()
            d.engine = Engine(d.cfg, d.runner, paused=lambda: False)
            d.sources = []
            path.write_text("[daemon]\nmax_workers = 3\n")
            with self.assertLogs("udevmon.daemon", "INFO") as logs:
                result, _ = d.control("reload", {})
        self.assertTrue(result["restart_needed"])
        self.assertIn("max_workers changed; restart the daemon to apply it",
                      [r.getMessage() for r in logs.records])
