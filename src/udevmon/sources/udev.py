# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""udev source: device add/remove via the (unprivileged) udev netlink group."""

from __future__ import annotations

import hashlib
import itertools
import logging
from typing import Callable, Mapping

from ..events import CONNECTED, DISCONNECTED, STARTUP, Endpoint, Event

log = logging.getLogger("udevmon.udev")


def parse_filters(filters) -> list[tuple[str, str | None]]:
    """``usb/usb_device`` to ``("usb", "usb_device")``; a filter without ``/`` has no devtype."""
    out = []
    for f in filters:
        sub, _, devtype = f.partition("/")
        out.append((sub, devtype or None))
    return out


def normalize(raw: Mapping[str, str], *, syspath: str, subsystem: str,
              devtype: str | None, devnode: str | None, sys_name: str) -> dict[str, str]:
    """Turn raw udev properties into the normalized property names."""
    props: dict[str, str] = {"syspath": syspath, "subsystem": subsystem or "",
                             "port_path": sys_name}
    if devtype:
        props["devtype"] = devtype
    if devnode:
        props["devnode"] = devnode

    vid = raw.get("ID_VENDOR_ID")
    pid = raw.get("ID_MODEL_ID")
    if (not vid or not pid) and raw.get("PRODUCT"):
        try:
            v, p, _ = raw["PRODUCT"].split("/")
            vid, pid = vid or f"{int(v, 16):04x}", pid or f"{int(p, 16):04x}"
        except ValueError:
            pass
    pairs = {
        "vendor_id": vid, "product_id": pid,
        "serial": raw.get("ID_SERIAL_SHORT"),
        "vendor": raw.get("ID_VENDOR_FROM_DATABASE") or raw.get("ID_VENDOR"),
        "model": raw.get("ID_MODEL_FROM_DATABASE") or raw.get("ID_MODEL"),
    }
    props.update({k: v.lower() if k.endswith("_id") else v for k, v in pairs.items() if v})
    for k, v in raw.items():
        props[f"udev_{k.lower()}"] = v
    return props


def instance_id(props: Mapping[str, str], counter) -> str:
    """One text value per plug of a device, kept by the source from its first sight to its
    removal, so that every event of that presence (connected, startup, disconnected,
    shutdown) carries the same ``instance``.

    Built on udev's USEC_INITIALIZED (microseconds since boot when udev initialised the
    device: different for every plug) when there is one; otherwise on a hash of the sysfs
    path plus a counter, which is unique while the daemon runs.
    """
    kind = props.get("subsystem") or "dev"
    usec = props.get("udev_usec_initialized")
    if usec:
        return f"{kind}-{usec}"
    digest = hashlib.sha1(props.get("syspath", "").encode()).hexdigest()[:8]
    return f"{kind}-{digest}-{next(counter)}"


def _device_props(dev) -> dict[str, str]:
    return normalize(dict(dev.properties), syspath=dev.sys_path, subsystem=dev.subsystem,
                     devtype=dev.device_type, devnode=dev.device_node, sys_name=dev.sys_name)


class UdevSource:
    """USB devices from udev: ``connected`` and ``disconnected``.

    ``filters`` are ``subsystem/devtype`` strings (``udev_filters``). With
    ``announce_present``, :meth:`start` sends ``startup`` for the devices already
    there.
    """
    name = "udev"           #: the ``source`` of its endpoints

    def __init__(self, filters=("usb/usb_device",), announce_present=False):
        self.filters = parse_filters(filters)
        self.announce_present = announce_present
        self._cache: dict[str, Endpoint] = {}
        self._emit: Callable[[Event], None] | None = None
        self._monitor = None
        self._watch_id = None
        self._counter = itertools.count(1)
        self._primed: set[str] = set()       # seen by the start's snapshot, not since

    def _with_instance(self, props: dict[str, str]) -> dict[str, str]:
        return {**props, "instance": instance_id(props, self._counter)}

    # -- pure state handling (unit-testable) --------------------------------
    def handle(self, action: str, props: dict[str, str]) -> Event | None:
        """The event for a udev ``action`` (``add``, ``remove``) with normalized ``props``, or None.

        Pure state handling, no I/O: keeps the present devices and the ``instance`` of each plug,
        so a ``disconnected`` carries the properties seen at connect.
        """
        key = props["syspath"]
        primed = key in self._primed
        self._primed.discard(key)
        if action == "add" and primed and key in self._cache:
            # queued while the snapshot was taken: already known, but the snapshot may
            # have read it before udev's rules had run; keep the event's properties
            # (and the instance it was given)
            cached = self._cache[key]
            props = {**props, "instance": cached.props.get("instance", "")} \
                if "instance" in cached.props else self._with_instance(props)
            self._cache[key] = Endpoint(self.name, key, props)
            return None
        if action == "add":
            endpoint = Endpoint(self.name, key, self._with_instance(props))
            self._cache[key] = endpoint
            return Event(CONNECTED, endpoint)
        if action == "remove":
            cached = self._cache.pop(key, None)
            merged = self._with_instance({**(cached.props if cached else {}), **props})
            if cached is not None and "instance" in cached.props:
                merged["instance"] = cached.props["instance"]     # the one seen at connect
            return Event(DISCONNECTED, Endpoint(self.name, key, merged))
        return None

    def present(self) -> list[Endpoint]:
        """Devices currently known to be present."""
        return list(self._cache.values())

    # -- system glue ---------------------------------------------------------
    def _context(self):
        import pyudev
        return pyudev, pyudev.Context()

    def snapshot(self) -> list[Endpoint]:
        """The devices present now, asked from udev."""
        pyudev, ctx = self._context()
        endpoints = []
        for sub, devtype in self.filters:
            kwargs = {"subsystem": sub}
            if devtype:
                kwargs["DEVTYPE"] = devtype
            for dev in ctx.list_devices(**kwargs):
                endpoints.append(Endpoint(self.name, dev.sys_path,
                                          self._with_instance(_device_props(dev))))
        return endpoints

    def start(self, emit: Callable[[Event], None]) -> None:
        """Watch udev from the GLib main loop and call ``emit`` with each event."""
        from gi.repository import GLib
        pyudev, ctx = self._context()
        self._emit = emit
        mon = pyudev.Monitor.from_netlink(ctx)
        for sub, devtype in self.filters:
            mon.filter_by(sub, devtype)
        mon.start()          # before the snapshot: nothing plugged in between is missed
        self._monitor = mon
        for d in self.snapshot():            # prime cache silently
            self._cache[d.key] = d
            self._primed.add(d.key)
        self._watch_id = GLib.io_add_watch(mon.fileno(), GLib.PRIORITY_DEFAULT,
                                           GLib.IO_IN, self._readable)
        log.info("udev source watching %s", ", ".join(
            f"{s}/{d}" if d else s for s, d in self.filters))
        if self.announce_present:
            for d in self.present():
                emit(Event(STARTUP, d))

    def _readable(self, fd, condition) -> bool:
        while True:
            dev = self._monitor.poll(timeout=0)
            if dev is None:
                break
            try:
                event = self.handle(dev.action, _device_props(dev))
                if event:
                    self._emit(event)
            except Exception:
                log.exception("error handling udev event")
        return True

    def stop(self) -> None:
        """Stop watching."""
        from gi.repository import GLib
        if self._watch_id is not None:
            GLib.source_remove(self._watch_id)
            self._watch_id = None
