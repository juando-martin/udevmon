# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The GUI's model: words, naming choices, shell commands and edits (no GTK)."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from udevmon import apply
from udevmon import config as C
from udevmon.events import KNOWN_KEYS, VALID_KINDS, Endpoint
from udevmon.gui import model as M

BASE = """\
[devices.stick]
match = { fs_uuid = "AB12-CD34" }
vars = { dest = "/srv/in" }

[tags.storage]
match = { fs_type = ["ext4", "exfat"] }

[[actions]]
name = "copy"
device = "stick"
on = ["mounted"]
run = ["cp", "-r", "{mountpoint}", "{var_dest}"]
"""

USB = Endpoint("udev", "/sys/x", {"vendor_id": "0781", "product_id": "5581",
                                  "serial": "4C530001230719114313", "port_path": "2-1.3",
                                  "model": "Ultra"})
USB_NO_SERIAL = Endpoint("udev", "/sys/y", {"vendor_id": "1234", "product_id": "5678",
                                           "serial": "0123456789ABCDEF",
                                           "port_path": "3-3"})
FS = Endpoint("udisks", "/org/fs", {"fs_uuid": "EF56-7890", "fs_label": "PHOTOS",
                                    "fs_type": "exfat", "drive_serial": "1111222233334444",
                                    "mountpoint": "/media/me/PHOTOS"})


class WordsTests(unittest.TestCase):
    def test_every_event_has_words(self):
        self.assertEqual(set(M.EVENT_WORDS), set(VALID_KINDS))

    def test_every_placeholder_has_words(self):
        keys = set().union(*KNOWN_KEYS.values()) | {"device", "tag", "state_dir"}
        self.assertEqual(keys - set(M.PLACEHOLDER_WORDS), set())
        self.assertEqual(set(M.PLACEHOLDER_WORDS) - keys, set())

    def test_placeholders_for_events_are_the_common_ones(self):
        names = M.placeholders_for(["mounted", "unmounted"], by_tag=False, variables=["dest"])
        self.assertIn("mountpoint", names)
        self.assertIn("device", names)
        self.assertNotIn("tag", names)
        self.assertNotIn("surprise", names)        # not on "mounted"
        self.assertEqual(names[-1], "var_dest")
        self.assertIn("tag", M.placeholders_for(["connected"], by_tag=True))


class IdentifyTests(unittest.TestCase):
    def test_usb_with_a_serial_preselects_it(self):
        choices, default = M.identify_choices(USB)
        self.assertEqual([c.level for c in choices], ["strong", "medium", "weak"])
        self.assertEqual(default, 0)
        self.assertEqual(choices[0].match["serial"], "4C530001230719114313")

    def test_usb_without_a_usable_serial_preselects_nothing(self):
        choices, default = M.identify_choices(USB_NO_SERIAL)
        self.assertIsNone(default)
        self.assertEqual([c.keys for c in choices],
                         [("vendor_id", "product_id", "port_path"),
                          ("vendor_id", "product_id")])

    def test_a_filesystem_is_recognised_by_its_id(self):
        choices, default = M.identify_choices(FS)
        self.assertEqual(choices[default].keys, ("fs_uuid",))
        self.assertEqual(choices[-1].level, "weak")         # the label alone

    def test_hubs_are_recognised(self):
        hub = Endpoint("udev", "/sys/h", {"udev_id_usb_interfaces": ":090000:"})
        nic = Endpoint("udev", "/sys/n", {"udev_id_usb_interfaces": ":ffff00:020600:"})
        self.assertTrue(M.is_hub(hub))
        self.assertFalse(M.is_hub(nic))
        self.assertFalse(M.is_hub(USB))
        self.assertFalse(M.is_hub(FS))

    def test_suggested_names_are_free_and_valid(self):
        self.assertEqual(M.suggest_name(FS, {"photos"}), "photos-2")
        self.assertTrue(C.NAME_RE.match(M.suggest_name(USB, set())))


class ShellTests(unittest.TestCase):
    def test_values_become_positional_parameters(self):
        run = M.shell_run('cp -r {mountpoint}/DCIM "{var_dest}/in" && echo {mountpoint}')
        self.assertEqual(run, ["sh", "-c", 'cp -r "${1}"/DCIM "${2}/in" && echo "${1}"',
                               "sh", "{mountpoint}", "{var_dest}"])

    def test_text_without_values_is_stored_as_typed(self):
        self.assertEqual(M.shell_run("notify-send hi"), ["sh", "-c", "notify-send hi"])

    def test_a_value_in_single_quotes_is_refused(self):
        with self.assertRaises(M.ShellError):
            M.shell_run("echo '{fs_label}'")

    def test_shell_syntax_that_is_not_a_placeholder_stays(self):
        text = "awk '{print $1}' ${HOME}/x {{literal}}"
        self.assertEqual(M.shell_run(text), ["sh", "-c", text])

    def test_round_trip(self):
        for text in ('cp -r {mountpoint}/DCIM "{var_dest}/in"', "echo hi",
                     'echo "a {fs_label} b" {fs_label}'):
            with self.subTest(text=text):
                self.assertEqual(M.shell_text(M.shell_run(text)), text)

    def test_hard_to_read_text_is_refused_not_guessed(self):
        # review 2026-12: each of these was once stored so that it ran differently
        for text in ('cat <<EOF-X\nhi\nEOF-X\necho $(({fs_label}))',   # end word EOF-X
                     "cat <<\\EOF\nx\nEOF\necho {fs_label}",          # escaped end word
                     "printf '%s\\n' \\{fs_label}",                    # after a backslash
                     'echo "\\{fs_label}"',
                     'echo "${1}" {fs_label}', "echo $# {fs_label}",   # the shell's own args
                     'echo "$@" {fs_label}'):
            with self.subTest(text=text), self.assertRaises(M.ShellError):
                M.shell_run(text)

    def test_awk_fields_in_single_quotes_are_not_the_shells(self):
        text = "df {mountpoint} | awk '{print $4}'"
        self.assertEqual(M.shell_run(text)[2], "df \"${1}\" | awk '{print $4}'")

    def test_a_brace_after_a_value_survives_expansion(self):
        text = 'echo "${X:-{fs_label}}"'
        run = M.shell_run(text)
        self.assertEqual(C.expand(run, {"fs_label": "L"})[2], 'echo "${X:-$1}"')
        self.assertEqual(M.shell_text(run), text)
        self.assertEqual(self.run_sh('echo "${X:-{x}}"', "a b"), "a b\n")

    def test_here_strings_and_shifts_are_not_here_documents(self):
        self.assertEqual(M.shell_run("cat <<<{fs_label}")[2], 'cat <<<"${1}"')
        self.assertEqual(M.shell_run("echo $((1 << 2)) {fs_label}")[2],
                         'echo $((1 << 2)) "${1}"')

    @unittest.skipUnless(shutil.which("bash"), "bash is not installed")
    def test_a_label_never_runs_as_code_under_bash(self):
        label = "a[$(echo RAN >&2)]"
        for text in ("cat <<EOF\nx {x}\nEOF\necho {x}", 'echo "${Y:-{x}}" {x}',
                     "cat <<<{x}"):
            with self.subTest(text=text):
                argv = C.expand(M.shell_run(text), {"x": label})
                done = subprocess.run(["bash", *argv[1:]], capture_output=True, text=True)
                self.assertNotIn("RAN", done.stderr)
                self.assertIn(label, done.stdout)

    def test_other_commands_are_not_shell_text(self):
        self.assertIsNone(M.shell_text(["cp", "{mountpoint}", "/x"]))
        self.assertIsNone(M.shell_text(["sh", "-c", "x", "other", "{a}"]))
        self.assertIsNone(M.shell_text(["sh", "-c", "x", "sh", "literal"]))
        self.assertEqual(M.shell_text(["sh", "-c", "echo {fs_label}"]), "echo {fs_label}")

    def run_sh(self, text, value):
        argv = C.expand(M.shell_run(text), {"x": value})
        return subprocess.run(argv, capture_output=True, text=True, check=True).stdout

    def test_every_context_keeps_the_value_whole(self):
        value = "a  b * $(echo no) `echo no`"
        for text in ("printf '<%s>' {x}",
                     'printf \'<%s>\' "{x}"',
                     "printf '<%s>' \"$(printf %s {x})\"",
                     "printf '<%s>' \"pre $(printf %s \"{x}\") post\"",
                     "printf '<%s>' \"$(printf %s \"$(printf %s {x})\")\"",
                     "printf '<%s>' \"$( (printf %s {x}) )\"",
                     "x=$(printf %s {x}); printf '<%s>' \"$x\"",
                     "cat <<EOF\n<{x}>\nEOF",
                     "cat <<-EOF\n\t<{x}>\n\tEOF",
                     "cat <<EOF\nfirst\nEOF\nprintf '<%s>' {x}",
                     "# don't say \"hi\nprintf '<%s>' {x}",
                     "printf '<%s>' {x} # it's {x}"):
            with self.subTest(text=text):
                out = self.run_sh(text, value)
                self.assertIn(f"<{value}>", out.replace("pre ", "").replace(" post", ""))
                run = M.shell_run(text)         # shown back as text that stores the same
                self.assertEqual(M.shell_run(M.shell_text(run)), run)

    def test_contexts_without_a_safe_form_are_refused(self):
        for text in ("echo '{x}'", "echo `echo {x}`", "echo $(( {x} + 1 ))",
                     "cat <<'EOF'\n{x}\nEOF",
                     "echo $((1 + $(printf %s \"{x}\")))",
                     'echo "$(case a in a) echo {x};; esac)"'):
            with self.subTest(text=text), self.assertRaises(M.ShellError):
                M.shell_run(text)

    def test_bash_as_sh_runs_nothing_either(self):
        # where sh is bash: a label such as x[$(cmd)] runs cmd inside $((...))
        if not shutil.which("bash"):
            self.skipTest("no bash")
        with tempfile.TemporaryDirectory() as tmp:
            value = f"x[$(touch {tmp}/ran)] $(touch {tmp}/ran) `touch {tmp}/ran`"
            for text in ("printf %s {x}", 'printf %s "$(printf %s {x})"',
                         "n={x}; printf %s \"$n\"", "cat <<EOF\n{x}\nEOF"):
                with self.subTest(text=text):
                    argv = C.expand(M.shell_run(text), {"x": value})
                    subprocess.run(["bash", *argv[1:]], capture_output=True, check=True)
                    self.assertFalse(os.path.exists(f"{tmp}/ran"))

    def test_a_hostile_label_stays_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "pwned"
            label = f'x"; touch {marker}; echo "$(touch {marker})'
            run = M.shell_run("printf '%s\\n' {fs_label}")
            argv = C.expand(run, {"fs_label": label})
            out = subprocess.run(argv, capture_output=True, text=True, check=True).stdout
            self.assertEqual(out, label + "\n")
            self.assertFalse(marker.exists())


class EditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.main = Path(tmp.name) / "config.toml"
        self.main.write_text(BASE)
        self.main.chmod(0o600)

    def save(self, steps):
        return M.save(M.load(self.main), steps, reload=False)

    def action(self, name):
        return next(a for a in C.load(self.main).actions if a.name == name)

    def test_name_a_thing_then_add_its_first_action(self):
        choices, default = M.identify_choices(FS)
        self.save(M.name_steps("photos", choices[default].match, "PHOTOS (exFAT)", ["pics"]))
        device = C.load(self.main).devices["photos"]
        self.assertEqual((device.match, device.tags), ({"fs_uuid": "EF56-7890"}, ("pics",)))
        draft = M.ActionDraft.for_device("photos", is_filesystem=True)
        draft.name, draft.run = "import", M.shell_run("cp -r {mountpoint}/DCIM ~/Pictures")
        self.assertEqual(draft.problems(), [])
        self.save(draft.add_steps())
        action = self.action("import")
        self.assertEqual((action.devices, action.on), (("photos",), ("mounted",)))
        self.assertEqual(M.shell_text(action.run), "cp -r {mountpoint}/DCIM ~/Pictures")

    def test_a_new_action_keeps_every_field(self):
        draft = M.ActionDraft(name="note", tags=["storage"], on=["mounted", "unmounted"],
                              run=["notify-send", "{fs_label}"], timeout=5,
                              allow_unnamed=True, detach=False, lock="n", retries=2,
                              retry_delay=3, retry_backoff=2, order=10,
                              notify_on_failure=True, env={"A": "1"}, cwd="/tmp",
                              enabled=False)
        self.save(draft.add_steps())
        self.assertEqual(M.ActionDraft.from_action(self.action("note")), draft)

    def test_an_update_changes_only_what_changed(self):
        old = M.ActionDraft.from_action(self.action("copy"))
        new = M.ActionDraft.from_action(self.action("copy"))
        self.assertEqual(new.update_steps(old), [])
        new.on, new.timeout, new.retries = ["mounted", "startup"], 300, 3
        new.run = ["rsync", "-a", "{mountpoint}/", "{var_dest}"]
        new.enabled, new.name = False, "sync"
        steps = new.update_steps(old)
        self.assertEqual([s[:2] for s in steps],
                         [["actions", "set"], ["actions", "disable"], ["actions", "rename"]])
        self.save(steps)
        self.assertEqual(M.ActionDraft.from_action(self.action("sync")), new)

    def test_an_action_can_move_from_devices_to_tags(self):
        old = M.ActionDraft.from_action(self.action("copy"))
        new = M.ActionDraft.from_action(self.action("copy"))
        new.devices, new.tags, new.allow_unnamed = [], ["storage"], False
        new.run = ["echo", "{mountpoint}"]
        self.save(new.update_steps(old))
        action = self.action("copy")
        self.assertEqual((action.devices, action.tags, action.allow_unnamed),
                         ((), ("storage",), False))

    def test_a_draft_says_what_is_missing(self):
        self.assertEqual(len(M.ActionDraft().problems()), 3)

    def test_a_stale_snapshot_is_refused(self):
        snap = M.load(self.main)
        self.main.write_text(BASE + "# edited by hand\n")
        with self.assertRaises(apply.ApplyError):
            M.save(snap, [["devices", "disable", "stick"]], reload=False)

    def test_entries_of_an_owned_drop_in_say_so(self):
        dropin = self.main.with_suffix(".d") / "50-tool.toml"
        dropin.parent.mkdir(mode=0o700)
        dropin.write_text('# udevmon: managed by tool\n[devices.key]\nmatch = { fs_uuid = "K" }\n')
        dropin.chmod(0o600)
        snap = M.load(self.main)
        self.assertEqual(snap.owner_of("device", "key"), "tool")
        self.assertIsNone(snap.owner_of("device", "stick"))

    def test_a_config_that_does_not_load(self):
        self.main.write_text("[devices.x]\nmatch = {}\n")
        snap = M.load(self.main)
        self.assertIsNone(snap.config)
        self.assertTrue(snap.errors)

    def test_an_unreadable_file_is_an_error_not_a_crash(self):
        self.main.write_bytes(b"[devices.x]\nmatch = { fs_label = \"\xff\" }\n")
        snap = M.load(self.main)
        self.assertIsNone(snap.config)
        self.assertIn("cannot read the configuration", snap.errors[0].message)

    def test_preview_fills_values_and_names_missing_ones(self):
        cfg = C.load(self.main)
        draft = M.ActionDraft.from_action(self.action("copy"))
        self.assertEqual(M.preview(cfg, draft, FS.props, device="stick"),
                         ["cp", "-r", "/media/me/PHOTOS", "/srv/in"])
        with self.assertRaises(KeyError):
            M.preview(cfg, draft, {}, device="stick")


class HelpTests(unittest.TestCase):
    def test_the_help_pages_are_the_project_urls(self):
        from udevmon.config import tomllib     # tomli on Python 3.10
        root = Path(__file__).resolve().parent.parent
        urls = tomllib.loads((root / "pyproject.toml").read_text())["project"]["urls"]
        guide = M.HELP_URLS.pop("guide")
        self.addCleanup(M.HELP_URLS.__setitem__, "guide", guide)
        # the guide is the manual's page about the GUI, in its released version
        self.assertEqual(guide, urls["Documentation"] + "en/stable/gui.html")
        self.assertTrue((root / "docs" / "gui.rst").is_file())
        self.assertEqual(M.HELP_URLS, {"news": urls["Changelog"],
                                       "problem": urls["Issues"],
                                       "home": urls["Homepage"]})

    def test_about_says_which_version_the_service_runs(self):
        same = M.about_text("0.11.0", "running", "0.11.0")
        self.assertEqual(same.count("\n\n"), 0)
        old = M.about_text("0.11.0", "paused", "0.10.1")
        self.assertIn("runs version 0.10.1: restart it to use 0.11.0.", old)
        self.assertIn("not running", M.about_text("0.11.0", "stopped", None))
        self.assertIn("another configuration file",
                      M.about_text("0.11.0", "other-config", "0.11.0"))


if __name__ == "__main__":
    unittest.main()
