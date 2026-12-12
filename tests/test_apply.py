# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""`udevmon apply`: a sequence of editing commands as one change."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from udevmon import apply as apply_mod
from udevmon import cli
from udevmon import config as C

BASE = '[devices.old]\nmatch = { fs_uuid = "OLD" }\n'

STEPS = [["devices", "add", "key", "--match", "fs_uuid=U1", "--file", "50-tool"],
         ["devices", "tag", "key", "keepass"],
         ["actions", "add", "--device", "key", "mounted", "--name", "up", "--file", "50-tool",
          "--", "echo", "{mountpoint}"]]


class ApplyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.main = Path(tmp.name) / "config.toml"
        self.main.write_text(BASE)
        self.main.chmod(0o600)
        self.dropin = Path(tmp.name) / "config.d" / "50-tool.toml"

    def apply(self, steps, *extra, reload=None):
        text = steps if isinstance(steps, str) else json.dumps(steps)
        out, err = io.StringIO(), io.StringIO()
        reloaded = mock.Mock(return_value=reload)
        with mock.patch("sys.stdin", io.StringIO(text)), \
                mock.patch("udevmon.daemon.reload_running", reloaded), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(["--config", str(self.main), "apply", *extra])
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue(), reloaded

    def test_all_steps_are_written_and_the_daemon_reloads_once(self):
        rc, out, err, reloaded = self.apply(STEPS, reload={"via": "socket"})
        self.assertEqual(rc, 0, err)
        cfg = C.load(self.main)
        self.assertEqual(cfg.devices["key"].tags, ("keepass",))
        self.assertEqual([a.name for a in cfg.actions], ["up"])
        self.assertEqual(cfg.source("action", "up"), self.dropin)
        self.assertIn("Applied 3 step(s): changed config.d/50-tool.toml.", out)
        self.assertIn("Reloaded the running daemon.", out)
        self.assertNotIn(tempfile.gettempdir() + "/udevmon-apply", out)   # real paths shown
        reloaded.assert_called_once()

    def test_a_failing_step_writes_nothing(self):
        steps = [*STEPS, ["devices", "tag", "nope", "x"]]
        rc, out, err, reloaded = self.apply(steps)
        self.assertEqual(rc, 1)
        self.assertIn("step 4 (devices tag) failed; nothing was written", err)
        self.assertEqual(self.main.read_text(), BASE)
        self.assertFalse(self.dropin.exists())
        reloaded.assert_not_called()

    def test_dry_run_shows_one_diff_and_writes_nothing(self):
        rc, out, err, reloaded = self.apply(STEPS, "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn(f"+++ {self.dropin}", out)
        self.assertIn('+name = "up"', out)
        self.assertIn("Dry run: nothing was written.", out)
        self.assertFalse(self.dropin.exists())
        reloaded.assert_not_called()

    def test_from_a_file_and_no_reload(self):
        steps = Path(self.main.parent) / "steps.json"
        steps.write_text(json.dumps(STEPS[:1]))
        rc, out, err, reloaded = self.apply("", str(steps), "--no-reload")
        self.assertEqual(rc, 0, err)
        self.assertIn("key", C.load(self.main).devices)
        reloaded.assert_not_called()

    def test_bad_input(self):
        for text, says in (("not json", "not JSON"),
                           ("[]", "JSON array of commands"),
                           ('[["devices", 3]]', "JSON array of commands"),
                           ('[["devices", "list", "--config", "/x"]]', "--config is not allowed"),
                           ('[["devices", "remove", "old", "--dry-run"]]', "--dry-run is not"),
                           ('[["devices", "remove", "old", "--config=/x"]]', "--config is not"),
                           ('[["--conf", "/x", "devices", "remove", "old"]]', "--config is not"),
                           ('[["devices", "remove", "old", "--dry"]]', "--dry-run is not"),
                           ('[["devices", "remove", "old", "--no-rel"]]', "--no-reload is not"),
                           ('[["actions", "add", "mounted", "--config", "/x", "--", "echo"]]',
                            "--config is not"),
                           ('[["check"]]', "not an editing command"),
                           ('[["edit"]]', "not an editing command"),
                           ('[["devices", "frobnicate"]]', "not a valid command")):
            with self.subTest(text):
                rc, _, err, _ = self.apply(text)
                self.assertEqual(rc, 1)
                self.assertIn(says, err)
        self.assertEqual(self.main.read_text(), BASE)

    def test_refused_options_after_double_dash_belong_to_the_command(self):
        steps = [["actions", "add", "mounted", "--device", "old", "--name", "sync",
                  "--", "prog", "--config", "/x", "--dry-run", "--no-reload=1"]]
        rc, out, err, reloaded = self.apply(steps)
        self.assertEqual(rc, 0, err)
        [action] = [a for a in C.load(self.main).actions if a.name == "sync"]
        self.assertEqual(action.run,
                         ("prog", "--config", "/x", "--dry-run", "--no-reload=1"))

    def test_a_file_changed_meanwhile_is_not_overwritten(self):
        real_run = apply_mod.run_captured

        def meddle(fn, args):
            self.main.write_text(BASE + "# someone else\n")
            return real_run(fn, args)
        with mock.patch.object(apply_mod, "run_captured", side_effect=meddle):
            rc, _, err, _ = self.apply(STEPS[:1])
        self.assertEqual(rc, 1)
        self.assertIn("changed while the steps ran", err)
        self.assertFalse(self.dropin.exists())

    def test_nothing_to_change(self):
        rc, out, _, reloaded = self.apply([["devices", "disable", "old"],
                                           ["devices", "enable", "old"]])
        self.assertEqual(rc, 0)
        self.assertIn("No file changed.", out)
        reloaded.assert_not_called()


class RunStepsTests(unittest.TestCase):
    """``apply.run_steps``, the function behind ``apply`` that the GUI calls."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.main = Path(tmp.name) / "config.toml"
        self.main.write_text(BASE)
        self.main.chmod(0o600)

    def test_writes_and_reports_the_changed_files(self):
        result = apply_mod.run_steps(self.main, STEPS)
        dropin = self.main.with_suffix(".d") / "50-tool.toml"
        self.assertEqual(result.changed, [dropin])
        self.assertIn("+[devices.key]", result.diff)
        self.assertIn("key", C.load(self.main).devices)

    def test_dry_run_writes_nothing(self):
        result = apply_mod.run_steps(self.main, [["devices", "disable", "old"]],
                                     dry_run=True)
        self.assertEqual(result.changed, [self.main])
        self.assertIn('+status = "disabled"', result.diff)
        self.assertEqual(self.main.read_text(), BASE)

    def test_a_stale_base_is_refused_before_anything_runs(self):
        base = apply_mod.texts(self.main)
        self.main.write_text(BASE + "# edited by hand\n")
        with self.assertRaises(apply_mod.ApplyError) as e:
            apply_mod.run_steps(self.main, [["devices", "disable", "old"]], base=base)
        self.assertIn("changed since it was read", e.exception.message)
        self.assertNotIn("disabled", self.main.read_text())

    def test_a_current_base_is_accepted(self):
        base = apply_mod.texts(self.main)
        apply_mod.run_steps(self.main, [["devices", "disable", "old"]], base=base)
        self.assertEqual(C.load(self.main).devices["old"].status, "disabled")

    def test_a_failed_step_names_itself_and_keeps_its_output(self):
        with self.assertRaises(apply_mod.ApplyError) as e:
            apply_mod.run_steps(self.main, [["devices", "disable", "old"],
                                            ["devices", "tag", "nosuch", "x"]])
        self.assertEqual(e.exception.step, 2)
        self.assertIn("nosuch", e.exception.stderr)
        self.assertEqual(self.main.read_text(), BASE)

    def test_not_an_editing_command(self):
        with self.assertRaises(apply_mod.ApplyError) as e:
            apply_mod.run_steps(self.main, [["check"]])
        self.assertIn("not an editing command", e.exception.message)


if __name__ == "__main__":
    unittest.main()


class RollbackTests(unittest.TestCase):
    """``configedit.replace_files`` puts every file back even if one cannot be."""

    def test_one_failed_restore_stops_none_of_the_others(self):
        from udevmon import configedit
        with tempfile.TemporaryDirectory() as tmp:
            main = Path(tmp) / "config.toml"
            main.write_text(BASE)
            dropin = main.with_suffix(".d") / "50-x.toml"
            dropin.parent.mkdir()
            dropin.write_text("")
            real_write, calls = configedit._write, []

            def write(path, text):
                calls.append(path)
                if path == main and calls.count(main) == 2:     # the restore of main
                    raise OSError("disk full")
                real_write(path, text)
            new = {main: BASE + "[devices.bad]\n", dropin: "# new\n"}
            with mock.patch.object(configedit, "_write", write), \
                    self.assertRaises(C.ConfigError):
                configedit.replace_files(main, new)
            self.assertEqual(dropin.read_text(), "")
            self.assertEqual(main.with_name("config.toml.bak").read_text(), BASE)
