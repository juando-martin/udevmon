# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The configuration's fixes from the code review of 2026-12: malformed files are
problems, not tracebacks; edits keep CRLF line endings, symlinks and file modes; a
rollback that fails says so."""

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from udevmon import apply
from udevmon import config as C
from udevmon import configedit as E
from udevmon.gui import prefs

BASE = '[devices.d]\nmatch = { serial = "S" }\n'


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.p = self.dir / "config.toml"

    def write(self, text, mode="w"):
        with open(self.p, mode) as f:
            f.write(text)
        self.p.chmod(0o600)


class MalformedTests(Base):
    def problems(self, text):
        self.write(text)
        with self.assertRaises(C.ConfigError) as cm:
            C.load(self.p)
        return " ".join(cm.exception.problems)

    def test_shapes_that_used_to_crash(self):
        action = BASE + '[[actions]]\nname = "a"\ndevice = "d"\nrun = ["true"]\n'
        for text, says in (("daemon = 1\n", "[daemon] must be a table"),
                           (action + "on = 1\n", "'on' must list kinds"),
                           (action + "on = [[1]]\n", "'on' must list kinds"),
                           ("[daemon]\nmax_workers = 2.9\n", "invalid"),
                           ("[daemon]\nmax_workers = true\n", "invalid"),
                           ("[daemon]\ndebounce = true\n", "invalid"),
                           ('[daemon]\ndebounce = "1"\n', "invalid"),
                           (action + 'on = "mounted"\ntimeout = true\n', "invalid timeout"),
                           (action + 'on = "mounted"\ntimeout = "5"\n', "invalid timeout"),
                           (action + 'on = "mounted"\ntimeout = inf\n', "invalid timeout")):
            with self.subTest(text=text):
                self.assertIn(says, self.problems(text))

    def test_a_whole_number_debounce_is_fine(self):
        self.write("[daemon]\ndebounce = 2\n")
        self.assertEqual(C.load(self.p).settings.debounce, 2.0)

    def test_a_file_that_is_not_utf8(self):
        self.write(b'x = "\xff"\n', "wb")
        self.assertIn("not UTF-8 text", self.problems_of_bytes())

    def problems_of_bytes(self):
        with self.assertRaises(C.ConfigError) as cm:
            C.load(self.p)
        return " ".join(cm.exception.problems)


class WriteTests(Base):
    def test_crlf_files_keep_their_line_endings(self):
        self.write(BASE.replace("\n", "\r\n"))
        with open(self.p, "w", newline="") as f:
            f.write(BASE.replace("\n", "\r\n"))
        E.add_action(self.p, "a", ["d"], [], ["mounted"], ["true"])
        raw = self.p.read_bytes()
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertEqual(apply.texts(self.p)[self.p], raw.decode())

    def test_a_symlink_stays_and_its_target_keeps_its_mode(self):
        real = self.dir / "real.toml"
        real.write_text(BASE)
        real.chmod(0o640)
        self.p.symlink_to(real)
        E.add_action(self.p, "a", ["d"], [], ["mounted"], ["true"])
        self.assertTrue(self.p.is_symlink())
        self.assertIn('name = "a"', real.read_text())
        self.assertEqual(stat.S_IMODE(real.stat().st_mode), 0o640)
        self.assertTrue((self.dir / "real.toml.bak").exists())
        self.assertEqual(sorted(f.name for f in self.dir.iterdir()),
                         ["config.toml", "real.toml", "real.toml.bak"])   # no temp files

    def test_a_failed_rollback_is_reported(self):
        self.write(BASE)
        real_write = E._write

        def write(path, text):
            if "nonsense" not in text:              # the rollback's write
                raise PermissionError(13, "Permission denied")
            real_write(path, text)
        with mock.patch.object(E, "_write", write), \
                self.assertRaises(C.ConfigError) as cm:
            E.replace_file(self.p, self.p, "nonsense = [\n")
        self.assertIn("could not be put back", str(cm.exception))
        self.assertIn("config.toml.bak", str(cm.exception))

    def test_gui_prefs_leave_no_temp_file(self):
        target = self.dir / "gui.ini"
        prefs.save({"text": "Sans 11"}, target)
        self.assertEqual([f.name for f in self.dir.iterdir()], ["gui.ini"])
