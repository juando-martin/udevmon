# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The GUI's own settings file (gui.prefs): the fonts of its Fonts dialog."""

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from udevmon.gui import prefs

GUI = Path(__file__).resolve().parent.parent / "src" / "udevmon" / "gui"


class PrefsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "udevmon" / "gui.ini"

    def test_saved_fonts_read_back(self):
        fonts = {"text": "Ubuntu 11", "code": "DejaVu Sans Mono Bold 10"}
        prefs.save(fonts, self.file)
        self.assertEqual(prefs.load(self.file), fonts)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.file.parent.stat().st_mode), 0o700)
        self.assertIn("[fonts]", self.file.read_text())

    def test_no_choice_is_the_desktop_font(self):
        prefs.save({"titles": "Sans Bold 20"}, self.file)
        prefs.save({}, self.file)
        self.assertEqual(prefs.load(self.file), {})
        self.assertEqual(prefs.load(self.file.with_name("missing.ini")), {})

    def test_a_broken_file_gives_the_desktop_fonts(self):
        self.file.parent.mkdir()
        for text in ("not ini at all", "[fonts]\ntext = Sans 11\ntext = Serif 12\n",
                     "[other]\ntext = Sans 11\n"):
            with self.subTest(text=text):
                self.file.write_text(text)
                self.assertEqual(prefs.load(self.file), {})
        self.file.write_bytes(b"[fonts]\ntext = \xff\n")
        self.assertEqual(prefs.load(self.file), {})

    def test_unknown_roles_and_empty_values_are_ignored(self):
        self.file.parent.mkdir()
        self.file.write_text("[fonts]\ntext = Sans 11\nheadings = Serif 9\ncode =\n")
        self.assertEqual(prefs.load(self.file), {"text": "Sans 11"})

    def test_refused_values(self):
        for fonts in ({"headings": "Sans 9"}, {"text": "Sans 9\n[fonts]"}):
            with self.subTest(fonts=fonts), self.assertRaises(ValueError):
                prefs.save(fonts, self.file)
        self.assertFalse(self.file.exists())

    def test_the_file_is_next_to_the_configuration(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/x/conf"}):
            self.assertEqual(prefs.path(), Path("/x/conf/udevmon/gui.ini"))

    def test_fonts_are_set_through_styles_only(self):
        for path in sorted(GUI.glob("*.py")):
            with self.subTest(module=path.name):
                self.assertNotIn("modify_font(", path.read_text())


if __name__ == "__main__":
    unittest.main()
