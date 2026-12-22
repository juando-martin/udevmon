# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The GUI's fixes from the code review of 2026-12 that need no display: Test now and
refresh check that the daemon answering runs the window's configuration. (The dialogs'
fixes are in gui_dialog_cases.py.)"""

import unittest
from pathlib import Path
from unittest import mock

from tests import test_gui
from tests.test_gui import HAVE_GLIB


@unittest.skipUnless(HAVE_GLIB, "PyGObject is not installed")
class AnotherDaemonTests(unittest.TestCase):
    """A daemon answering on the socket with another configuration than the window's
    (the service was restarted on another one since the window connected)."""

    setUp = test_gui.HelloTests.setUp        # (not its tests again)

    def test_test_now_is_refused(self):
        from udevmon import control
        self.link.main = Path("/y/config.toml")
        with self.assertRaises(control.Refused) as cm:
            self.link.trigger("stick", "mounted")
        self.assertEqual(cm.exception.error, "other-config")
        self.assertNotIn("trigger", self.calls)

    def test_refresh_reconnects_and_says_so(self):
        self.link._conn = mock.Mock()                 # connected earlier
        self.link.main = Path("/y/config.toml")
        with mock.patch.object(self.link, "_connect") as connect:
            self.link.refresh()
        connect.assert_called_once()
        self.assertNotIn("present", self.calls)
