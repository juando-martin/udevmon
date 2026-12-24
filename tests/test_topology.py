# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""What is plugged in where: `topology`, `present --tree` and the GUI's details."""

import contextlib
import io
import unittest
from unittest import mock

from udevmon import cli, topology
from udevmon.events import Endpoint


def usb(port, model, serial=None, hub=False):
    props = {"port_path": port, "model": model, "vendor": "V", "vendor_id": "1234",
             "product_id": "5678", "syspath": f"/sys/{port}", "subsystem": "usb"}
    if serial:
        props["serial"] = serial
    if hub:
        props["udev_bdeviceclass"] = "09"
    return Endpoint("udev", f"/sys/{port}", props)


def fs(label, dev):
    return Endpoint("udisks", f"/org/{dev}", {"fs_label": label, "fs_type": "exfat",
                                              "fs_uuid": f"U-{label}", "devnode": dev})


ROOT = usb("usb2", "3.0 root hub", hub=True)
HUB = usb("2-1", "Hub", hub=True)
NIC = usb("2-1.1", "Ethernet", "N1")
CAM = usb("2-1.10", "Camera", "C1")
SMALL = usb("2-1.9", "Small", "S1")
STICK = usb("2-2", "Stick", "S2")
DATA = fs("DATA", "/dev/sdb1")
ROOTFS = fs("root", "/dev/nvme0n1p2")
THINGS = [STICK, CAM, NIC, ROOT, DATA, HUB, SMALL, ROOTFS]
PARENTS = {DATA.key: STICK.key}


def shape(nodes):
    def name(n):
        if n.endpoint is None:
            return n.title
        return n.endpoint.props.get("model") or n.endpoint.props["devnode"]
    return [(name(n), n.shown, shape(n.children)) for n in nodes]


class PortTests(unittest.TestCase):
    def test_parent_ports(self):
        for port, parent in (("2-1.3", "2-1"), ("2-1.3.4", "2-1.3"), ("2-1", "usb2"),
                             ("usb2", None), ("", None), ("input0", None)):
            with self.subTest(port=port):
                self.assertEqual(topology.parent_port(port), parent)

    def test_root_hubs_say_their_bus(self):
        self.assertTrue(topology.title(ROOT).startswith("USB bus 2: "))
        self.assertFalse(topology.title(HUB).startswith("USB bus"))


class BuildTests(unittest.TestCase):
    def test_what_is_plugged_where_in_port_order(self):
        nodes = topology.build(THINGS, PARENTS)
        self.assertEqual(shape(nodes), [
            ("3.0 root hub", True, [("Hub", True, [("Ethernet", True, []), ("Small", True, []),
                                          ("Camera", True, [])]),
                           ("Stick", True, [("/dev/sdb1", True, [])])]),
            ("Other drives", True, [("/dev/nvme0n1p2", True, [])])])

    def test_hidden_hubs_stay_greyed_only_for_what_is_under_them(self):
        nodes = topology.build([ROOT, HUB, NIC, usb("usb3", "2.0 root hub", hub=True)],
                               keep=lambda e: e.props.get("udev_bdeviceclass") != "09")
        self.assertEqual(shape(nodes), [
            ("3.0 root hub", False, [("Hub", False, [("Ethernet", True, [])])])])

    def test_a_device_whose_hub_is_not_listed_is_a_root(self):
        self.assertEqual(shape(topology.build([NIC])), [("Ethernet", True, [])])

    def test_lines(self):
        nodes = topology.build([ROOT, HUB, NIC, STICK, DATA], PARENTS)
        text = topology.lines(nodes, extra=lambda n: ["p"] if n.endpoint is STICK else [])
        self.assertEqual([l.split(" V ")[0] for l in text], [
            "USB bus 2: USB", "├─ USB", "│  └─ USB", "└─ USB", "   │  p",
            "   └─ Filesystem DATA (exfat) on /dev/sdb1"])


class PresentTreeTests(unittest.TestCase):
    def test_present_tree(self):
        out = io.StringIO()
        with mock.patch("udevmon.sources.udev.UdevSource.snapshot",
                        return_value=[ROOT, STICK]), \
                mock.patch("udevmon.sources.udisks.UdisksSource.snapshot",
                           return_value=[DATA]), \
                mock.patch("udevmon.sources.udisks.usb_parent", return_value=STICK.key), \
                contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["--config", "/nonexistent/c.toml", "present",
                                       "--tree"]), 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[1].startswith("└─ USB V Stick"))
        self.assertTrue(lines[2].startswith("   └─ Filesystem DATA"))
        self.assertIn("[strong]   unnamed", lines[1])


class DetailsTests(unittest.TestCase):
    def details(self, endpoint, cfg=None):
        from udevmon.gui import rows
        row = rows.thing_rows(cfg, [endpoint])[0]
        return rows.details(cfg, row)

    def test_a_usb_device(self):
        d = self.details(STICK)
        self.assertIn(("Serial number", "S2"), d.facts)
        self.assertIn(("USB port", "2-2"), d.facts)
        self.assertEqual((d.state, d.level, d.runs), ("unnamed", "strong", []))
        self.assertIn("serial = S2", d.props)

    def test_no_serial_says_so(self):
        d = self.details(usb("2-3", "Cheap"))
        self.assertIn(("Serial number", "none (it is recognised by its USB port)"),
                      d.facts)

    def test_a_filesystem_named_with_an_action(self):
        from udevmon import config as C
        cfg = C.Config()
        cfg.devices["data"] = C.Device("data", {"fs_uuid": "U-DATA"})
        cfg.actions.append(C.Action("copy", ("data",), (), ("mounted",), ("true",), 10))
        d = self.details(DATA, cfg)
        self.assertEqual([f[0] for f in d.facts], ["Label", "Type", "UUID", "Device file"])
        self.assertEqual((d.state, d.names), ("named", ["data"]))
        self.assertEqual(d.runs, ["When mounted: copy"])
