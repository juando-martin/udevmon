# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The CLI's and the socket's fixes from the code review of 2026-12: trigger's JSON has
every field on every outcome, socket lines are bounded, deep JSON is a parse error, a
subscription's reply comes before its notifications, and Exec lines are quoted by the
rules of systemd and of desktop entries."""

import json
import os
import shlex
import socket
import threading
import unittest
from unittest import mock

from udevmon import control, service
from udevmon.control import Subscription
from udevmon.gui import launcher

from tests import test_trigger

FIELDS = {"exit_status", "ok", "error", "message", "event", "device", "things", "statuses"}


class TriggerJsonTests(unittest.TestCase):
    run_cli = test_trigger.CliTests.run_cli

    def test_every_outcome_has_every_field(self):
        for kwargs in ({"running": None}, {"error": ValueError("bad")},
                       {"reply": {"ok": False, "error": "unknown-device", "message": "no"}},
                       {"reply": {"statuses": "nonsense"}}):
            with self.subTest(kwargs=kwargs):
                rc, out, _, _ = self.run_cli("trigger", "key", "mounted", "--json", **kwargs)
                answer = json.loads(out)
                self.assertEqual(set(answer), FIELDS)
                self.assertEqual((answer["ok"], answer["device"], answer["event"],
                                  answer["things"], answer["statuses"]),
                                 (False, "key", "mounted", [], None))
                self.assertNotEqual(rc, 0)


class LinesTests(unittest.TestCase):
    def lines(self, data, limit):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        a.sendall(data)
        a.shutdown(socket.SHUT_WR)
        return control._Lines(b, limit)

    def test_a_long_line_ending_in_the_crossing_chunk_is_refused(self):
        lines = self.lines(b"x" * 150 + b"\nok\n", 100)
        with self.assertRaises(ValueError):
            lines.next()

    def test_lines_within_the_limit(self):
        lines = self.lines(b"x" * 100 + b"\nok\n", 100)
        self.assertEqual((len(lines.next()), lines.next(), lines.next()), (100, b"ok", None))


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.server = control.ControlServer.__new__(control.ControlServer)

    def test_deep_json_is_a_parse_error(self):
        reply = self.server._answer(b"[" * 100000 + b"]" * 100000, None, None, [])
        self.assertEqual(reply["error"]["code"], control.PARSE_ERROR)

    def test_a_subscription_is_answered_before_it_notifies(self):
        sent, sub = [], Subscription()
        server = self.server
        server._mutex, server._connections, server._subscriptions = \
            threading.Lock(), set(), set()
        server.on_main_loop = lambda method, params: ({"subscribed": True}, sub)
        server._send = lambda conn, mutex, message: sent.append(message) or True

        def notify(conn, mutex, s):
            sent.append("notifying")
        server._notify = notify
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        a.sendall(b'{"jsonrpc": "2.0", "id": 1, "method": "subscribe"}\n')
        a.shutdown(socket.SHUT_WR)
        with mock.patch.object(control, "_peer_uid", return_value=os.getuid()):
            server._serve(b)
        for _ in range(100):
            if len(sent) == 2:
                break
            threading.Event().wait(0.01)
        self.assertEqual(sent[0]["id"], 1)
        self.assertEqual(sent[1], "notifying")


class ExecTests(unittest.TestCase):
    PATH = "/x/a b$c%d/udevmon"

    def exe(self, module, config):
        with mock.patch("shutil.which", return_value=self.PATH):
            return module._exe(config)

    def test_systemd(self):
        line = self.exe(service, "rel/c\\f%g $h\"i.toml")
        cwd = os.getcwd()
        self.assertEqual(line, '"/x/a b$c%%d/udevmon" "--config" '
                               f'"{cwd}/rel/c\\\\f%%g $$h\\"i.toml"')

    def test_systemd_refuses_what_it_cannot_run(self):
        with mock.patch("shutil.which", return_value='/x/a"b/udevmon'), \
                self.assertRaises(ValueError):
            service._exe(None)

    def test_desktop_entry(self):
        line = self.exe(launcher, "/c\\f%g $h\"i`j.toml")
        self.assertEqual(line, '"/x/a b\\\\$c%%d/udevmon" "--config" '
                               '"/c\\\\\\\\f%%g \\\\$h\\\\"i\\\\`j.toml"')
        # undoing the two layers gives the words back
        unescaped = line.replace("%%", "%").replace("\\\\", "\\")
        for c in "$`":                          # (shlex leaves these escapes alone)
            unescaped = unescaped.replace("\\" + c, c)
        self.assertEqual(shlex.split(unescaped),
                         [self.PATH, "--config", "/c\\f%g $h\"i`j.toml"])

    def test_line_breaks_are_refused(self):
        for module in (service, launcher):
            with self.subTest(module=module.__name__), self.assertRaises(ValueError):
                self.exe(module, "/a\nb.toml")
