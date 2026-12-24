# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""What the list screens show, as data (spec 14.3): the things plugged in, the
devices and tags, the actions, and what naming a thing would make run. No GTK here.
"""

from __future__ import annotations

import dataclasses
import re
import shlex
from dataclasses import dataclass, field

from .. import config as cfgmod
from ..events import Endpoint, describe
from ..explain import explain_data
from ..matching import MEDIUM, STRONG, matches, resolve, strength
from . import model
from .i18n import _

# -- plugged in now ----------------------------------------------------------------------


@dataclass
class ThingRow:
    """One thing plugged in, as the "Plugged in now" screen lists it."""
    endpoint: Endpoint              #: the thing
    title: str                      #: what it is, in words
    names: list[str] = field(default_factory=list)  #: the devices it is named as
    tags: list[str] = field(default_factory=list)   #: its tags (explicit and by rule)
    ignored: bool = False           #: a device it is named as is ignored
    system: bool = False            #: a system disk's filesystem
    hub: bool = False               #: a USB hub, which nobody names
    #: the key of the USB device a filesystem is on, when it is listed under it
    parent: str | None = None

    @property
    def named(self) -> bool:
        """Whether some device names it."""
        return bool(self.names)

    @property
    def state(self) -> str:
        """``ignored``, ``named``, ``hub`` or ``unnamed``."""
        if self.ignored:
            return "ignored"
        if self.names:
            return "named"
        return "hub" if self.hub else "unnamed"


def thing_rows(cfg: cfgmod.Config | None, things, *, parents=None, system=()) -> list[ThingRow]:
    """The rows for ``things`` (Endpoints): each USB device followed by the
    filesystems on it (``parents`` maps a filesystem's key to its USB device's key),
    then the filesystems on nothing listed; ``system`` holds the keys of system
    filesystems."""
    cfg = cfg or cfgmod.Config()
    parents = parents or {}
    rows = {}
    for t in things:
        res = resolve(cfg, t.props)
        rows[(t.source, t.key)] = ThingRow(
            t, describe(t), [d.name for d in res.named], list(res.tags),
            any(d.status == "ignored" for d in res.named), t.key in system,
            model.is_hub(t), None)
    usb = [r for r in rows.values() if not r.endpoint.is_filesystem]
    usb.sort(key=lambda r: (r.hub, r.title))
    fs = [r for r in rows.values() if r.endpoint.is_filesystem]
    fs.sort(key=lambda r: (r.system, r.title))
    out, placed = [], set()
    usb_keys = {r.endpoint.key for r in usb}
    for r in usb:
        out.append(r)
        for f in fs:
            parent = parents.get(f.endpoint.key)
            if parent == r.endpoint.key:
                f.parent = parent
                out.append(f)
                placed.add(f.endpoint.key)
    out += [f for f in fs if f.endpoint.key not in placed and
            parents.get(f.endpoint.key) not in usb_keys]
    return out


def filesystems_on(rows: list[ThingRow], usb_key: str) -> list[ThingRow]:
    """The rows of the filesystems listed under the USB device ``usb_key``."""
    return [r for r in rows if r.parent == usb_key]


@dataclass
class Details:
    """What the "Plugged in now" screen says about the thing selected."""
    title: str                      #: what to call it
    facts: list[tuple[str, str]]    #: (what, value), in words, empty values left out
    level: str                      #: how well it can be recognised (``level_label``)
    state: str                      #: as ThingRow.state
    names: list[str]                #: the devices it is named as
    tags: list[str]                 #: its tags
    runs: list[str]                 #: what would run for it (:func:`would_run`)
    props: list[str]                #: every property, "key = value" (``format_all_props``)


#: The facts shown for a USB device, as (what, property) pairs.
USB_FACTS = ((_("Vendor"), "vendor"), (_("Model"), "model"), (_("Vendor ID"), "vendor_id"),
             (_("Product ID"), "product_id"), (_("Serial number"), "serial"),
             (_("USB port"), "port_path"), (_("Device file"), "devnode"))
#: The facts shown for a filesystem, as (what, property) pairs.
FS_FACTS = ((_("Label"), "fs_label"), (_("Type"), "fs_type"), (_("UUID"), "fs_uuid"),
            (_("Partition UUID"), "part_uuid"), (_("Device file"), "devnode"),
            (_("Mounted at"), "mountpoint"), (_("Drive vendor"), "drive_vendor"),
            (_("Drive model"), "drive_model"), (_("Drive serial number"), "drive_serial"))


def details(cfg: cfgmod.Config | None, row: ThingRow, title: str | None = None) -> Details:
    """The details of ``row``'s thing (``title``: what to call it, by default its row's)."""
    from ..matching import level_label
    from ..scan import format_all_props
    e = row.endpoint
    facts = [(what, e.props[key]) for what, key in (FS_FACTS if e.is_filesystem
                                                     else USB_FACTS) if e.props.get(key)]
    if not e.is_filesystem and not e.props.get("serial"):
        facts.append((_("Serial number"), _("none (it is recognised by its USB port)")))
    return Details(title or row.title, facts, level_label(e), row.state, list(row.names),
                   list(row.tags), would_run(cfg, e), format_all_props(e))


# -- naming ------------------------------------------------------------------------------


def with_device(cfg: cfgmod.Config | None, name: str, match: dict, description: str = "",
                tags=()) -> cfgmod.Config:
    """``cfg`` as it would be with device ``name`` added (nothing is written)."""
    cfg = cfg or cfgmod.Config()
    device = cfgmod.Device(name, dict(match), description, tuple(tags))
    return dataclasses.replace(cfg, devices={**cfg.devices, name: device})


def would_run(cfg: cfgmod.Config | None, endpoint: Endpoint) -> list[str]:
    """What would run for ``endpoint`` under ``cfg``, one line per event that runs
    something ("When mounted: backup (through tag backup)"); empty when nothing would."""
    data = explain_data(cfg or cfgmod.Config(), endpoint)
    lines = []
    for kind, what in data["events"].items():
        if not what["runs"]:
            continue
        parts = []
        for run in what["runs"]:
            via = run["via"]
            parts.append(run["action"] if "device" in via else
                         _("{action} (through tag {tag})").format(action=run["action"],
                                                                 tag=via["tag"])
                         if "tag" in via else
                         _("{action} (through tags {tags})").format(
                             action=run["action"], tags=" + ".join(via["tags"])))
        lines.append(_("When {event}: {actions}").format(
            event=model.EVENT_WORDS.get(kind, kind), actions=", ".join(parts)))
    return lines


def needs_confirmation(choice: model.Choice) -> bool:
    """Whether choosing ``choice`` asks first: a weak match, that other things may also
    meet (spec 5.2)."""
    return choice.level not in (STRONG, MEDIUM)


# -- devices and tags --------------------------------------------------------------------

#: How a tag without a rule is described.
NO_RULE = _("no rule (only the devices given the tag)")


@dataclass
class DeviceRow:
    """A named device, as the "Devices and tags" screen lists it."""
    device: cfgmod.Device           #: the device
    level: str                      #: the strength of its match
    actions: list[str]              #: the actions that name it
    owner: str | None               #: the program that owns its file; None if it is yours
    present: bool                   #: whether something plugged in now matches it


def device_rows(snapshot: model.Snapshot, present=()) -> list[DeviceRow]:
    """A row for each device in ``snapshot``; ``present`` holds the things plugged in
    now (Endpoints)."""
    cfg = snapshot.config
    if cfg is None:
        return []
    out = []
    for d in cfg.devices.values():
        out.append(DeviceRow(d, strength(d.match),
                             [a.name for a in cfg.actions if d.name in a.devices],
                             snapshot.owner_of("device", d.name),
                             any(matches(d.match, t.props) for t in present)))
    return out


def match_words(match: dict, wild: bool = False) -> str:
    """A match or tag rule in words: ``vendor_id 0781 and serial 4C53...``, a list
    value as ``a or b``."""
    def value(v):
        return _(" or ").join(v) if isinstance(v, (list, tuple)) else str(v)
    return _(" and ").join(f"{k} {value(v)}" for k, v in match.items()) or \
        (NO_RULE if wild else _("nothing"))


@dataclass
class TagRow:
    """A tag, as the "Devices and tags" screen lists it."""
    name: str                       #: its name
    rule: str                       #: its rule in words
    description: str                #: its description
    members: list[str]              #: the devices that carry it explicitly
    actions: list[str]              #: the actions that target it
    unnamed: bool                   #: some action through it runs for unnamed things
    declared: bool                  #: it has a ``[tags.NAME]`` table
    owner: str | None               #: the program that owns its file; None if it is yours


def tag_rows(snapshot: model.Snapshot) -> list[TagRow]:
    """A row for each tag used or declared in ``snapshot``."""
    cfg = snapshot.config
    if cfg is None:
        return []
    names = list(cfg.tags)
    for d in cfg.devices.values():
        names += [t for t in d.tags if t not in names]
    for a in cfg.actions:
        names += [t for t in a.tags if t not in names]
    out = []
    for name in names:
        tag = cfg.tags.get(name)
        actions = [a for a in cfg.actions if name in a.tags]
        out.append(TagRow(name, match_words(tag.match, wild=True) if tag else NO_RULE,
                          tag.description if tag else "",
                          [d.name for d in cfg.devices.values() if name in d.tags],
                          [a.name for a in actions],
                          any(a.allow_unnamed for a in actions), tag is not None,
                          snapshot.owner_of("tag", name) if tag else None))
    return out


def device_steps(old: cfgmod.Device, *, name: str, description: str, tags,
                 status: str, match: dict | None = None) -> list[list[str]]:
    """The steps that change device ``old`` to the given name, description, tags,
    status (``active``, ``disabled`` or ``ignored``) and, when given, match; empty when
    nothing changed."""
    steps = []
    opts = []
    if match is not None and dict(match) != dict(old.match):
        opts += [f"--match={k}={v}" for k, v in match.items()]
    if description != old.description:
        opts.append(f"--description={description}")
    if opts:
        steps.append(["devices", "set", old.name, *opts])
    add = [t for t in tags if t not in old.tags]
    remove = [t for t in old.tags if t not in tags]
    if add:
        steps.append(["devices", "tag", old.name, *add])
    if remove:
        steps.append(["devices", "untag", old.name, *remove])
    if status != old.status:
        verb = {"active": "enable", "disabled": "disable", "ignored": "ignore"}[status]
        steps.append(["devices", verb, old.name])
    if name != old.name:
        steps.append(["devices", "rename", old.name, name])
    return steps


# -- actions -----------------------------------------------------------------------------


def join_words(words) -> str:
    """``words`` on one line, as the editor shows a program and its arguments: a word
    is quoted only when it has a space, a quote or a backslash in it, or is empty, so
    placeholders stay readable (``cp -r {mountpoint} '/my files'``)."""
    return " ".join(w if re.fullmatch(r"[^\s'\"\\]+", w) else shlex.quote(w)
                    for w in words)


def split_words(text: str) -> list[str]:
    """The words of ``text`` as :func:`join_words` writes them (shell quoting rules,
    nothing expanded).

    Raises:
        ValueError: a quote is not closed.
    """
    return shlex.split(text)


def command_words(run) -> str:
    """An action's command as the lists show it: the shell text for a shell command
    in the GUI's form, else its words (:func:`join_words`)."""
    text = model.shell_text(run)
    return text if text is not None else join_words(run)


def action_sentence(action: cfgmod.Action) -> str:
    """"When backup-disk is mounted, run ..." for an action."""
    either = _(" or ")
    if action.devices:
        who = either.join(action.devices)
    else:
        joiner = _(" and ") if action.tag_mode == "all" else either
        who = _("anything tagged {tags}").format(tags=joiner.join(action.tags))
    events = either.join(model.EVENT_WORDS.get(k, k) for k in action.on)
    return _("When {who} is {events}, run: {command}").format(
        who=who, events=events, command=command_words(action.run))


def rule_text(match: dict) -> str:
    """A tag rule as the tag dialog edits it: one ``key = value, value`` per line."""
    return "\n".join(f"{k} = {', '.join(v) if isinstance(v, (list, tuple)) else v}"
                     for k, v in match.items())


def parse_rule(text: str) -> list[str]:
    """The ``--match=KEY=VALUE`` options for a rule written as :func:`rule_text`
    writes it (a key given several values repeats).

    Raises:
        ValueError: a line is not ``key = value``; the message says which.
    """
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        key, sep, values = line.partition("=")
        key = key.strip()
        found = [v.strip() for v in values.split(",") if v.strip()]
        if not sep or not key or not found:
            raise ValueError(_("line {n}: write it as key = value (or value, value)")
                             .format(n=n))
        out += [f"--match={key}={v}" for v in found]
    return out


def tag_steps(old: cfgmod.Tag | None, *, name: str, description: str,
              rule: str) -> list[list[str]]:
    """The steps that declare tag ``name`` (``old`` None: a new tag, or one only used
    so far) or change it to this description and rule (:func:`parse_rule`), then
    rename it; empty when nothing changed.

    Raises:
        ValueError: the rule cannot be read.
    """
    match = parse_rule(rule)
    if old is None:
        step = ["tags", "add", name, *match]
        if description:
            step.append(f"--description={description}")
        return [step]
    steps, opts = [], []
    if match != parse_rule(rule_text(old.match)):
        opts += match or ["--no-rule"]
    if description != old.description:
        opts.append(f"--description={description}")
    if opts:
        steps.append(["tags", "set", old.name, *opts])
    if name != old.name:
        steps.append(["tags", "rename", old.name, name])
    return steps
