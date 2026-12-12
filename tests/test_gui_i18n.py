# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The GUI's strings go through one gettext domain, ``udevmon`` (spec 14.1)."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from udevmon.gui import i18n

GUI = Path(__file__).resolve().parent.parent / "src" / "udevmon" / "gui"


class TranslationTests(unittest.TestCase):
    def test_every_gui_module_uses_the_udevmon_domain(self):
        for path in sorted(GUI.glob("*.py")):
            if path.name == "i18n.py":
                continue
            text = path.read_text()
            with self.subTest(module=path.name):
                self.assertNotRegex(text, r"(?m)^\s*(from gettext import|import gettext)")
                if re.search(r"\b_\(\"", text):
                    self.assertIn("from .i18n import _", text)

    @unittest.skipUnless(shutil.which("msgfmt"), "msgfmt (gettext) is not installed")
    def test_a_catalogue_in_the_package_folder_is_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "xx" / "LC_MESSAGES"
            folder.mkdir(parents=True)
            (folder / "udevmon.po").write_text(
                'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                'msgid "mounted"\nmsgstr "montado"\n')
            subprocess.run(["msgfmt", "-o", str(folder / "udevmon.mo"),
                            str(folder / "udevmon.po")], check=True)
            env = {k: v for k, v in os.environ.items()
                   if k not in ("LC_ALL", "LC_MESSAGES", "LANG")}
            with mock.patch.dict(os.environ, {**env, "LANGUAGE": "xx"}, clear=True), \
                    mock.patch.object(i18n, "LOCALEDIR", Path(tmp)):
                found = i18n._catalogue()
        self.assertEqual(found.gettext("mounted"), "montado")
        self.assertEqual(found.gettext("unplugged"), "unplugged")

    def test_without_a_catalogue_the_text_is_unchanged(self):
        with mock.patch.dict(os.environ, {"LANGUAGE": "zz"}), \
                mock.patch.object(i18n, "LOCALEDIR", Path("/nonexistent")):
            self.assertEqual(i18n._catalogue().gettext("mounted"), "mounted")
        self.assertEqual(i18n.DOMAIN, "udevmon")


if __name__ == "__main__":
    unittest.main()
