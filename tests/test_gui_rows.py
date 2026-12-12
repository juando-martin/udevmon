# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""What the GUI's list screens show, and the edits made from them (no GTK)."""

import tempfile
import unittest
from pathlib import Path

from udevmon import config as C
from udevmon.events import Endpoint
from udevmon.gui import model as M
from udevmon.gui import rows as R

BASE = """\
[devices.stick]
match = { fs_uuid = "AB12-CD34" }
description = "the photo stick"
tags = ["backup"]

[tags.storage]
match = { fs_type = ["ext4", "exfat"] }

[[actions]]
name = "copy"
device = "stick"
on = ["mounted"]
run = ["cp", "-r", "{mountpoint}", "/srv/in"]

[[actions]]
name = "note"
tag = "storage"
on = ["mounted"]
allow_unnamed = true
run = ["sh", "-c", "notify-send \\"${1}\\"", "sh", "{fs_label}"]
"""

USB = Endpoint("udev", "/sys/usb1", {"vendor_id": "0781", "product_id": "5581",
                                     "serial": "4C530001230719114313", "model": "Ultra"})
HUB = Endpoint("udev", "/sys/hub", {"vendor_id": "1d6b", "product_id": "0002",
                                    "udev_bdeviceclass": "09"})
STICK = Endpoint("udisks", "/org/stick", {"fs_uuid": "AB12-CD34", "fs_type": "vfat",
                                          "fs_label": "STICK", "mountpoint": "/media/s"})
PHOTOS = Endpoint("udisks", "/org/photos", {"fs_uuid": "EF56-7890", "fs_type": "exfat",
                                            "fs_label": "PHOTOS"})
ROOT = Endpoint("udisks", "/org/root", {"fs_uuid": "0000", "fs_type": "ext4"})


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.main = Path(tmp.name) / "config.toml"
        self.main.write_text(BASE)
        self.main.chmod(0o600)
        self.snap = M.load(self.main)
        self.cfg = self.snap.config

    def save(self, steps):
        M.save(M.load(self.main), steps, reload=False)
        return C.load(self.main)


class ThingRowTests(Fixture):
    def test_filesystems_follow_their_usb_device(self):
        rows = R.thing_rows(self.cfg, [ROOT, PHOTOS, HUB, USB],
                            parents={"/org/photos": "/sys/usb1"}, system={"/org/root"})
        self.assertEqual([r.endpoint.key for r in rows],
                         ["/sys/usb1", "/org/photos", "/sys/hub", "/org/root"])
        self.assertEqual(rows[1].parent, "/sys/usb1")
        self.assertEqual([r.state for r in rows], ["unnamed", "unnamed", "hub", "unnamed"])
        self.assertTrue(rows[3].system)
        self.assertEqual(R.filesystems_on(rows, "/sys/usb1"), [rows[1]])

    def test_a_named_thing_shows_its_names_and_tags(self):
        row = R.thing_rows(self.cfg, [STICK])[0]
        self.assertEqual((row.state, row.names, row.tags), ("named", ["stick"], ["backup"]))

    def test_without_a_configuration_everything_is_unnamed(self):
        self.assertEqual(R.thing_rows(None, [STICK])[0].state, "unnamed")


class NamingTests(Fixture):
    def test_what_would_run_once_named(self):
        self.assertEqual(R.would_run(self.cfg, PHOTOS),
                         ["When mounted: note (through tag storage)"])
        choices, best = M.identify_choices(PHOTOS)
        cfg = R.with_device(self.cfg, "photos", choices[best].match, tags=["backup"])
        self.assertIn("photos", cfg.devices)
        self.assertNotIn("photos", self.cfg.devices)     # the real one is untouched
        self.assertEqual(R.would_run(cfg, PHOTOS),
                         ["When mounted: note (through tag storage)"])

    def test_weak_choices_ask_first(self):
        choices, _ = M.identify_choices(PHOTOS)
        asks = {c.label: R.needs_confirmation(c) for c in choices}
        self.assertFalse(asks["This filesystem (its ID)"])
        self.assertTrue(asks["Any filesystem with this label"])


class DeviceAndTagTests(Fixture):
    def test_device_rows(self):
        row = R.device_rows(self.snap, present=[STICK])[0]
        self.assertEqual((row.device.name, row.actions, row.owner, row.present),
                         ("stick", ["copy"], None, True))
        self.assertFalse(R.device_rows(self.snap)[0].present)

    def test_tag_rows_cover_declared_and_used_tags(self):
        rows = {r.name: r for r in R.tag_rows(self.snap)}
        self.assertEqual(set(rows), {"storage", "backup"})
        self.assertEqual(rows["storage"].rule, "fs_type ext4 or exfat")
        self.assertTrue(rows["storage"].unnamed)
        self.assertEqual(rows["storage"].actions, ["note"])
        self.assertEqual(rows["backup"].members, ["stick"])
        self.assertFalse(rows["backup"].declared)

    def test_editing_a_device(self):
        old = self.cfg.devices["stick"]
        self.assertEqual(R.device_steps(old, name="stick", description=old.description,
                                        tags=["backup"], status="active"), [])
        cfg = self.save(R.device_steps(old, name="photo-stick", description="",
                                       tags=["pics"], status="disabled"))
        device = cfg.devices["photo-stick"]
        self.assertEqual((device.description, device.tags, device.status),
                         ("", ("pics",), "disabled"))
        self.assertEqual(cfg.actions[0].devices, ("photo-stick",))   # rename follows

    def test_changing_how_a_device_is_recognised(self):
        old = self.cfg.devices["stick"]
        match = {"fs_uuid": "AB12-CD34", "fs_label": "STICK"}
        self.assertEqual(R.device_steps(old, name="stick", description=old.description,
                                        tags=list(old.tags), status="active",
                                        match=dict(old.match)), [])
        cfg = self.save(R.device_steps(old, name="stick", description=old.description,
                                       tags=list(old.tags), status="active", match=match))
        self.assertEqual(cfg.devices["stick"].match, match)

    def test_every_status_can_be_set_and_cleared(self):
        for status in ("ignored", "active", "disabled", "active"):
            old = C.load(self.main).devices["stick"]
            cfg = self.save(R.device_steps(old, name="stick", description=old.description,
                                           tags=list(old.tags), status=status))
            self.assertEqual(cfg.devices["stick"].status, status)

    def test_tag_rules_round_trip(self):
        text = R.rule_text(self.cfg.tags["storage"].match)
        self.assertEqual(text, "fs_type = ext4, exfat")
        self.assertEqual(R.parse_rule(text),
                         ["--match=fs_type=ext4", "--match=fs_type=exfat"])
        with self.assertRaises(ValueError):
            R.parse_rule("fs_type ext4")

    def test_declaring_and_changing_tags(self):
        cfg = self.save(R.tag_steps(None, name="backup", description="to copy",
                                    rule="drive_model = Ultra*"))
        self.assertEqual(cfg.tags["backup"].match, {"drive_model": ("Ultra*",)})
        old = cfg.tags["storage"]
        self.assertEqual(R.tag_steps(old, name="storage", description="",
                                     rule=R.rule_text(old.match)), [])
        cfg = self.save(R.tag_steps(old, name="disks", description="any disk", rule=""))
        self.assertEqual((cfg.tags["disks"].match, cfg.tags["disks"].description),
                         ({}, "any disk"))
        self.assertEqual(cfg.actions[1].tags, ("disks",))

    def test_words_round_trip(self):
        for words in (["cp", "-r", "{mountpoint}", "/my files"], ["echo", ""],
                      ["printf", "it's", 'a "b"', "x\\y"]):
            line = R.join_words(words)
            self.assertEqual(R.split_words(line), words)
        self.assertEqual(R.join_words(["cp", "{mountpoint}"]), "cp {mountpoint}")


class ActionWordsTests(Fixture):
    def test_sentences(self):
        copy, note = self.cfg.actions
        self.assertEqual(R.action_sentence(copy),
                         "When stick is mounted, run: cp -r {mountpoint} /srv/in")
        self.assertEqual(R.action_sentence(note),
                         "When anything tagged storage is mounted, run: notify-send {fs_label}")
