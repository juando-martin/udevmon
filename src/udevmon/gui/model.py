# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""What the GUI shows, in plain words, and how what is done in it becomes editing
commands (spec 14.4). No GTK here.

The GUI never writes a file itself: every change is a list of steps, each an editing
command's words as ``udevmon apply`` takes them, run as one change by
:func:`save` (``apply.run_steps``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .. import apply
from .. import config as cfgmod
from ..events import (CONNECTED, DISCONNECTED, KNOWN_KEYS, MOUNTED, REMOVED, SHUTDOWN,
                      STARTUP, UNMOUNTED, Endpoint, is_variable)
from ..explain import FS_KINDS, USB_KINDS
from .i18n import _
from ..matching import (MEDIUM, STRONG, WEAK, build_match, is_suspicious_serial,
                        lacks_identity, strength)

# -- words ---------------------------------------------------------------------------

#: Event kind -> what it means, in words that fit "When the device is ...".
EVENT_WORDS = {
    CONNECTED: _("plugged in"),
    DISCONNECTED: _("unplugged"),
    MOUNTED: _("mounted"),
    UNMOUNTED: _("unmounted"),
    REMOVED: _("pulled out while mounted"),
    STARTUP: _("already there when udevmon starts"),
    SHUTDOWN: _("still there when udevmon stops"),
}

#: Placeholder -> what its value is, for the menu of values a command can use.
PLACEHOLDER_WORDS = {
    "event": _("the event's name"),
    "device": _("the device's name"),
    "tag": _("the tag it was selected by"),
    "state_dir": _("a folder for this action's own files"),
    "vendor_id": _("the vendor ID"),
    "product_id": _("the product ID"),
    "serial": _("the serial number"),
    "vendor": _("the maker"),
    "model": _("the model"),
    "port_path": _("the USB port"),
    "devnode": _("the device file (/dev/...)"),
    "syspath": _("the sysfs path"),
    "subsystem": _("the subsystem"),
    "devtype": _("the device type"),
    "instance": _("an ID for this plug or mount"),
    "fs_uuid": _("the filesystem ID"),
    "fs_label": _("the filesystem's label"),
    "fs_type": _("the filesystem type"),
    "part_uuid": _("the partition ID"),
    "drive_vendor": _("the drive's maker"),
    "drive_model": _("the drive's model"),
    "drive_serial": _("the drive's serial number"),
    "mountpoint": _("the mount point (folder)"),
    "surprise": _("1 if pulled out without unmounting, else 0"),
}

#: Strength -> how sure a match is, in words (spec 5.2).
STRENGTH_WORDS = {
    STRONG: _("only this one"),
    MEDIUM: _("any of this model in this port"),
    WEAK: _("any that looks like it"),
}

#: Device status -> what runs for it, as the devices screen offers it (spec 5.7).
STATUS_WORDS = {
    "active": _("Everything"),
    "disabled": _("Only through tags"),
    "ignored": _("Nothing"),
}


def events_for(is_filesystem: bool) -> tuple[str, ...]:
    """The event kinds a USB device (or a filesystem) can have, in the order to offer
    them."""
    return FS_KINDS if is_filesystem else USB_KINDS


def default_event(is_filesystem: bool) -> str:
    """The event a new action for such a thing most likely wants (spec 14.3)."""
    return MOUNTED if is_filesystem else CONNECTED


def placeholders_for(on, *, by_tag: bool, variables=()) -> list[str]:
    """The placeholders a command may use for an action on the events ``on`` (those
    every one of them has), ``{device}`` or ``{tag}`` as fits ``by_tag``, and
    ``var_NAME`` for each of ``variables``. Sorted as the menu shows them."""
    kinds = [k for k in on if k in KNOWN_KEYS] or [STARTUP]
    common = set.intersection(*(set(KNOWN_KEYS[k]) for k in kinds))
    common |= {"state_dir", "tag" if by_tag else "device"}
    order = list(PLACEHOLDER_WORDS)
    names = sorted(common, key=lambda n: (order.index(n) if n in order else len(order), n))
    return names + [f"var_{v}" for v in variables]


def placeholder_words(name: str) -> str:
    """What the value of placeholder ``name`` is, in words."""
    if is_variable(name):
        return _("the device variable “{name}”").format(name=name[4:])
    if name.startswith("udev_"):
        return _("the raw udev property {name}").format(name=name[5:].upper())
    return PLACEHOLDER_WORDS.get(name, name)


# -- naming a thing --------------------------------------------------------------------

@dataclass(frozen=True)
class Choice:
    """One way to recognise a thing ("Recognise it by", spec 14.3)."""
    label: str                      #: what it means, in words
    keys: tuple[str, ...]           #: the properties matched
    match: dict                     #: the match it gives for this thing
    level: str                      #: its strength (``strong``, ``medium``, ``weak``)


def _choice(endpoint: Endpoint, label: str, keys) -> Choice | None:
    match = build_match(endpoint, list(keys))
    if len(match) != len(keys):
        return None
    return Choice(label, tuple(keys), match, strength(match))


def identify_choices(endpoint: Endpoint) -> tuple[list[Choice], int | None]:
    """The ways to recognise ``endpoint``, strongest first, and the one to pre-select
    (None when nothing identifies the unit: a USB device without a usable serial
    number, where the user must choose, as ``scan`` asks; spec 5.3.1)."""
    p = endpoint.props
    out = []
    if endpoint.is_filesystem:
        candidates = [
            (_("This filesystem (its ID)"), ("fs_uuid",)),
            (_("This partition (its ID)"), ("part_uuid",)),
            (_("This label on this drive"), ("drive_serial", "fs_label")),
            (_("Any filesystem with this label"), ("fs_label",)),
        ]
        if p.get("drive_serial") and is_suspicious_serial(p["drive_serial"]):
            candidates = [c for c in candidates if "drive_serial" not in c[1]]
    else:
        candidates = []
        if p.get("serial") and not is_suspicious_serial(p["serial"]):
            candidates.append((_("This exact device (its serial number)"),
                               ("vendor_id", "product_id", "serial")))
        candidates += [(_("This model, in this port only"), ("vendor_id", "product_id",
                                                          "port_path")),
                       (_("Any device of this model"), ("vendor_id", "product_id"))]
    for label, keys in candidates:
        c = _choice(endpoint, label, keys)
        if c is not None and all(c.match != o.match for o in out):
            out.append(c)
    if lacks_identity(endpoint):
        return out, None
    best = next((i for i, c in enumerate(out) if c.level == STRONG), None)
    return out, best if best is not None else (0 if out else None)


def is_hub(endpoint: Endpoint) -> bool:
    """Whether ``endpoint`` is a USB hub (a root hub or one in a dock or monitor), which
    nobody names: its interfaces are of class 09."""
    interfaces = endpoint.props.get("udev_id_usb_interfaces", "")
    return not endpoint.is_filesystem and (
        endpoint.props.get("udev_bdeviceclass") == "09"
        or any(i.startswith("09") for i in interfaces.strip(":").split(":") if i))


def suggest_name(endpoint: Endpoint, taken) -> str:
    """A free device name made from what ``endpoint`` is (its label or model)."""
    p = endpoint.props
    base = p.get("fs_label") or p.get("model") or p.get("drive_model") or \
        ("filesystem" if endpoint.is_filesystem else "device")
    base = re.sub(r"[^a-z0-9_.-]+", "-", base.lower()).strip("-.") or "device"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


def name_steps(name: str, match: dict, description: str = "", tags=()) -> list[list[str]]:
    """The steps that name a thing as device ``name`` (``devices add``)."""
    step = ["devices", "add", name, *(f"--match={k}={v}" for k, v in match.items())]
    if description:
        step.append(f"--description={description}")
    step += [f"--tag={t}" for t in tags]
    return [step]


# -- commands ----------------------------------------------------------------------------

class ShellError(ValueError):
    """A shell command the GUI cannot store safely (a value where the shell would not
    use it, or could not be kept from splitting it)."""


#: The start of a here-document's end word (after ``<<`` or ``<<-``), and the word itself:
#: up to a blank or an operator character.
_HEREDOC = re.compile(r"<<(-?)[ \t]*([^\s;&|<>()]+)")
#: An end word the GUI can read: a plain word, or one quoted as a whole.
_HEREDOC_WORD = re.compile(r"([A-Za-z0-9_]+)|'([A-Za-z0-9_]+)'|\"([A-Za-z0-9_]+)\"")
#: The shell's own arguments (``$1``, ``${2}``, ``$@``, ``$*``, ``$#``), which the values
#: of placeholders take.
_POSITIONAL = re.compile(r"\$(?:[1-9@*#]|\{[#]?[1-9@*#])")

#: Where a value cannot go in shell text, and what to say instead.
_NO_VALUE = {
    "single": _("{{{name}}} is inside single quotes, where the shell would not use its "
                "value; use double quotes"),
    "backtick": _("{{{name}}} is inside backquotes; use $(...) instead"),
    "arith": _("{{{name}}} is inside $((...)), where the shell would evaluate it as a "
               "sum"),
    "quoted-heredoc": _("{{{name}}} is inside a here-document whose end word is quoted, "
                        "where the shell would not use its value"),
    "escaped": _("{{{name}}} follows a backslash, which would change what the shell "
                 "makes of its value; remove the backslash"),
    "heredoc-code": _("{{{name}}} comes after $(...) or backquotes in a here-document, "
                      "where the GUI cannot tell how the shell would use its value; "
                      "put the command in a script"),
    "unknown-heredoc": _("{{{name}}} comes after a here-document whose end word is not a "
                         "plain word (letters, digits, _), so where its text ends cannot "
                         "be told; use a plain end word"),
}


def _value_forms(text: str) -> list[str]:
    """How a value placed at each character of ``text`` must be written, as ``sh``
    reads the text: ``quoted`` (``"${1}"``), ``bare`` (``${1}``: already inside double
    quotes or a here-document, where the shell neither splits nor globs it), or a key
    of :data:`_NO_VALUE` (no safe way).

    Follows quotes, backslashes, comments, ``$(...)`` (a fresh quoting context,
    nested to any depth), backquotes, ``$((...))`` and here-documents. Other syntax
    is ordinary text to it.
    """
    forms: list[str] = []
    stack = [["top", "none", 0]]            # [kind, quote, open parentheses]
    escaped, push = False, None
    pending: list[tuple[str, bool, bool]] = []  # here-documents announced on this line
    body = None                             # (end word, quoted, strip tabs) while inside one
    unknown = False                         # after a here-document it cannot read
    body_escaped = body_code = False        # in a here-document: after \, after $( or `
    at_line_start = True
    i = 0
    while i < len(text):
        ch = text[i]
        if body is not None:                # a here-document's lines
            if at_line_start:
                end = text.find("\n", i)
                end = len(text) if end < 0 else end
                line = text[i:end]
                if (line.lstrip("\t") if body[2] else line) == body[0]:
                    forms.extend(["bare"] * (end - i))
                    i, body = end, (pending.pop(0) if pending else None)
                    body_escaped = body_code = False
                    at_line_start = False
                    continue
            if body[1]:
                forms.append("quoted-heredoc")
            elif body_escaped:
                forms.append("escaped")
            elif body_code:
                forms.append("heredoc-code")
            else:
                forms.append("bare")
            if not body[1]:                 # the shell reads \, $( and ` in such a body
                if body_escaped:
                    body_escaped = False
                elif ch == "\\":
                    body_escaped = True
                elif ch == "`" or (ch == "$" and text.startswith("(", i + 1)):
                    body_code = True        # to the end of this here-document: no guess
            at_line_start = ch == "\n"
            i += 1
            continue
        kind, quote, _depth = stack[-1]
        if unknown:
            forms.append("unknown-heredoc")  # past an end word it cannot read: no guess
        elif escaped and quote != "single":
            forms.append("escaped")
        elif any(frame[0] == "arith" for frame in stack):
            forms.append("arith")           # even in a $(...) inside: bash would evaluate it
        elif kind == "backtick":
            forms.append(kind)
        else:
            forms.append({"single": "single", "double": "bare"}.get(quote, "quoted"))
        top = stack[-1]
        if push is not None:                # the "(" of "$(" or "$(("
            stack.append([push, "none", 0])
            push = None
        elif escaped:
            escaped = False
        elif quote == "single":
            if ch == "'":
                top[1] = "none"
        elif ch == "\\" and kind != "backtick":
            escaped = True
        elif kind == "backtick":
            if ch == "`":
                stack.pop()
        elif ch == "$" and text.startswith("(", i + 1):
            push = "arith" if text.startswith("((", i + 1) else "subst"
        elif ch == "`":
            stack.append(["backtick", "none", 0])
        elif quote == "double":
            if ch == '"':
                top[1] = "none"
        elif ch == "#" and (i == 0 or text[i - 1] in " \t\n;&|()"):
            end = text.find("\n", i)                   # a comment, to the end of its line
            end = len(text) if end < 0 else end
            forms.extend(["quoted"] * (end - i - 1))
            i = end
            continue
        elif ch == "'":
            top[1] = "single"
        elif ch == '"':
            top[1] = "double"
        elif ch == "(" and kind in ("subst", "arith"):
            top[2] += 1
        elif ch == ")" and kind in ("subst", "arith"):
            if top[2]:
                top[2] -= 1
            else:
                stack.pop()
        elif ch == "<" and text.startswith("<<<", i):
            forms.extend(forms[-1:] * 2)              # a here-string: ordinary text follows
            i += 3
            continue
        elif ch == "<" and kind != "arith" and (found := _HEREDOC.match(text, i)):
            word = _HEREDOC_WORD.fullmatch(found.group(2))
            if word is None:
                unknown = True
            else:
                pending.append((word.group(1) or word.group(2) or word.group(3),
                                word.group(1) is None, bool(found.group(1))))
        elif ch == "\n" and pending:
            body = pending.pop(0)
            at_line_start = True
        i += 1
    return forms


def shell_run(text: str) -> list[str]:
    """The command that runs the shell text ``text`` with ``sh -c`` without ever pasting
    a value into it.

    Each placeholder in ``text`` (``{mountpoint}``) becomes a positional parameter of
    the shell (``"${1}"``, or ``${1}`` inside double quotes or a here-document, where
    the shell does not split it) and is passed as its own
    argument after ``sh``: so a label such as ``$(rm -rf ~)`` stays text, and a missing
    value still skips the action (spec 6). ``{{`` and ``}}`` keep their meaning.

    Raises:
        ShellError: a placeholder where no form is safe: inside single quotes,
            backquotes, ``$((...))`` or a here-document with a quoted end word.
    """
    names: list[str] = []
    if "$(" in text and re.search(r"\bcase\b", text) and \
            any(m.group(1) for m in cfgmod.PLACEHOLDER_RE.finditer(text)):
        # a case pattern's ")" inside $(...) cannot be told from the closing one here
        raise ShellError(_("values cannot be used in a command that has `case` together "
                           "with $(...); put the command in a script"))
    forms = _value_forms(text)
    if any(m.group(1) for m in cfgmod.PLACEHOLDER_RE.finditer(text)) and any(
            forms[m.start()] not in ("single", "quoted-heredoc", "escaped")
            for m in _POSITIONAL.finditer(text)):
        # (in single quotes, as for awk '{print $1}', the shell does not read them)
        raise ShellError(_("the command uses the shell's own arguments ($1, $@, $#...), "
                           "which the values take; put the command in a script"))
    out, last = [], 0
    for m in cfgmod.PLACEHOLDER_RE.finditer(text):
        name = m.group(1)
        if not name:
            continue
        form = forms[m.start()]
        if form in _NO_VALUE:
            raise ShellError(_NO_VALUE[form].format(name=name))
        if name not in names:
            names.append(name)
        n = names.index(name) + 1
        out.append(text[last:m.start()])
        if form != "bare":
            out.append(f'"${{{n}}}"')
        elif text.startswith("}", m.end()):
            # ${N} followed by a "}" would read as "}}", an escaped brace, when the command
            # runs; $N cannot merge with it (and a tenth value cannot be written so)
            if n > 9:
                raise ShellError(_("{{{name}}} is followed by }}, and the command has too "
                                   "many values to write it safely").format(name=name))
            out.append(f"${n}")
        else:
            out.append(f"${{{n}}}")
        last = m.end()
    out.append(text[last:])
    if not names:
        return ["sh", "-c", text]
    return ["sh", "-c", "".join(out), "sh", *(f"{{{n}}}" for n in names)]


def shell_text(run) -> str | None:
    """The shell text the GUI shows for ``run``, or None when ``run`` is not a shell
    command in the form :func:`shell_run` writes (it is then shown as a program and
    its words)."""
    run = list(run)
    if run[:2] != ["sh", "-c"] or len(run) < 3:
        return None
    if len(run) == 3:
        return run[2]
    if run[3] != "sh":
        return None
    names = []
    for word in run[4:]:
        found = re.fullmatch(r"\{([a-z_][a-z0-9_]*)\}", word)
        if not found or found.group(1) in names:
            return None
        names.append(found.group(1))
    text, numbers = run[2], "|".join(str(n) for n in range(len(names), 0, -1))
    forms = _value_forms(text)
    # only where shell_run writes a value: "${N}" where a value is quoted, ${N} (or $N
    # before a "}") where it is bare; a $1 of the user's own (in single quotes, after a
    # backslash...) stays
    pattern = re.compile(rf'"\$\{{({numbers})\}}"|\$\{{({numbers})\}}|\$({numbers})(?=\}})')

    def back(m):
        quoted = m.group(1) is not None
        if forms[m.start()] != ("quoted" if quoted else "bare"):
            return m.group(0)
        return f"{{{names[int(m.group(1) or m.group(2) or m.group(3)) - 1]}}}"
    text = pattern.sub(back, text)
    try:
        return text if shell_run(text) == run else None
    except ShellError:
        return None


# -- actions -----------------------------------------------------------------------------

@dataclass
class ActionDraft:
    """An action as the editor holds it: every field of ``[[actions]]`` (spec 6), with
    the command as a list of words (``run``)."""
    #: its name; empty for a new action that takes a made-up one
    name: str = ""
    #: the devices it targets
    devices: list[str] = field(default_factory=list)
    #: the tags it targets
    tags: list[str] = field(default_factory=list)
    #: whether a thing needs ``any`` of the tags, or ``all``
    tag_mode: str = "any"
    #: the event kinds it runs for
    on: list[str] = field(default_factory=list)
    #: the command, placeholders not filled in
    run: list[str] = field(default_factory=list)
    #: seconds before the command is stopped
    timeout: float = 60.0
    #: whether unnamed things may run it; None when not stated
    allow_unnamed: bool | None = None
    #: False when it is switched off
    enabled: bool = True
    #: start the command and do not wait
    detach: bool = False
    #: actions with the same lock never overlap; None for no lock
    lock: str | None = None
    #: more attempts after a failure
    retries: int = 0
    #: seconds between attempts
    retry_delay: float = 1.0
    #: each wait is this times the one before
    retry_backoff: float = 1.0
    #: lower runs first within one event
    order: int = cfgmod.DEFAULT_ORDER
    #: a desktop notification when it fails
    notify_on_failure: bool = False
    #: environment variables for the command
    env: dict = field(default_factory=dict)
    #: the folder it starts in; None for home
    cwd: str | None = None

    @classmethod
    def from_action(cls, action: cfgmod.Action) -> "ActionDraft":
        """A draft holding ``action`` as it is."""
        return cls(action.name, list(action.devices), list(action.tags), action.tag_mode,
                   list(action.on), list(action.run), action.timeout, action.allow_unnamed,
                   action.enabled, action.detach, action.lock, action.retries,
                   action.retry_delay, action.retry_backoff, action.order,
                   action.notify_on_failure, dict(action.env), action.cwd)

    @classmethod
    def for_device(cls, device: str, is_filesystem: bool) -> "ActionDraft":
        """A new action for a device just named, with the event guessed (spec 14.3)."""
        return cls(devices=[device], on=[default_event(is_filesystem)])

    def problems(self) -> list[str]:
        """What stops it being saved, in words (the loader checks the rest)."""
        out = []
        if bool(self.devices) == bool(self.tags):
            out.append(_("Choose the devices, or the tags, it is for."))
        if not self.on:
            out.append(_("Choose at least one event."))
        if not self.run or not self.run[0].strip():
            out.append(_("Say what to run."))
        if self.name and not cfgmod.NAME_RE.match(self.name):
            out.append(_("A name may have only letters, digits and _ . -"))
        return out

    def _targets(self) -> list[str]:
        return [f"--device={d}" for d in self.devices] + [f"--tag={t}" for t in self.tags]

    def _common(self, old: "ActionDraft | None") -> list[str]:
        """The options for the fields that differ from ``old`` (from the defaults for a
        new action), in ``actions add`` and ``actions set`` spelling alike."""
        base = old or ActionDraft()
        opts = []
        if self.timeout != base.timeout:
            opts.append(f"--timeout={self.timeout:g}")
        if self.retries != base.retries:
            opts.append(f"--retries={self.retries}")
        if self.retry_delay != base.retry_delay:
            opts.append(f"--retry-delay={self.retry_delay:g}")
        if self.retry_backoff != base.retry_backoff:
            opts.append(f"--retry-backoff={self.retry_backoff:g}")
        if self.order != base.order:
            opts.append(f"--order={self.order}")
        return opts

    def add_steps(self, file: str | None = None) -> list[list[str]]:
        """The steps that add it (``actions add``, then ``actions disable`` if it is
        off), to the main file or to drop-in ``file`` (what ``--file`` takes)."""
        step = ["actions", "add", ",".join(self.on), *self._targets(), *self._common(None)]
        if file:
            step.append(f"--file={file}")
        if self.name:
            step.append(f"--name={self.name}")
        if self.tags and self.tag_mode == "all":
            step.append("--all-tags")
        if self.detach:
            step.append("--detach")
        if self.lock:
            step.append(f"--lock={self.lock}")
        if self.notify_on_failure:
            step.append("--notify-on-failure")
        if self.allow_unnamed is not None and self.tags:
            step.append("--allow-unnamed" if self.allow_unnamed else "--named-only")
        step += [f"--env={k}={v}" for k, v in self.env.items()]
        if self.cwd:
            step.append(f"--cwd={self.cwd}")
        steps = [[*step, "--", *self.run]]
        if not self.enabled:
            if not self.name:
                raise ValueError(_("a new action that starts disabled needs a name"))
            steps.append(["actions", "disable", self.name])
        return steps

    def update_steps(self, old: "ActionDraft", file: str | None = None) -> list[list[str]]:
        """The steps that turn action ``old`` (as loaded) into this one: one
        ``actions set`` with what changed, ``enable``/``disable``, then ``rename``.
        Empty when nothing changed.

        ``actions set`` cannot move an action between devices and tags, so then the
        steps remove it and add it again, into ``file`` (the drop-in that defined it,
        as ``--file`` takes it; None for the main file), under the same name unless it
        was renamed.
        """
        name = old.name
        if bool(self.devices) != bool(old.devices):
            again = ActionDraft(**{**self.__dict__, "name": self.name or name})
            return [["actions", "remove", name], *again.add_steps(file)]
        opts = []
        add_dev = [d for d in self.devices if d not in old.devices]
        rem_dev = [d for d in old.devices if d not in self.devices]
        add_tag = [t for t in self.tags if t not in old.tags]
        rem_tag = [t for t in old.tags if t not in self.tags]
        opts += [f"--add-device={d}" for d in add_dev] + [f"--remove-device={d}" for d in rem_dev]
        opts += [f"--add-tag={t}" for t in add_tag] + [f"--remove-tag={t}" for t in rem_tag]
        if self.on != old.on:
            opts.append(f"--on={','.join(self.on)}")
        opts += self._common(old)
        if self.tags and self.tag_mode != old.tag_mode:
            opts.append("--all-tags" if self.tag_mode == "all" else "--any-tags")
        if self.detach != old.detach:
            opts.append("--detach" if self.detach else "--no-detach")
        if (self.lock or None) != (old.lock or None):
            opts.append(f"--lock={self.lock}" if self.lock else "--no-lock")
        if self.notify_on_failure != old.notify_on_failure:
            opts.append("--notify-on-failure" if self.notify_on_failure
                        else "--no-notify-on-failure")
        if self.tags and self.allow_unnamed != old.allow_unnamed:
            opts.append({True: "--allow-unnamed", False: "--named-only",
                         None: "--default-unnamed"}[self.allow_unnamed])
        for k, v in self.env.items():
            if old.env.get(k) != v:
                opts.append(f"--env={k}={v}")
        opts += [f"--unset-env={k}" for k in old.env if k not in self.env]
        if (self.cwd or None) != (old.cwd or None):
            opts.append(f"--cwd={self.cwd}" if self.cwd else "--no-cwd")
        steps = []
        if opts or self.run != old.run:
            step = ["actions", "set", name, *opts]
            if self.run != old.run:
                step += ["--", *self.run]
            steps.append(step)
        if self.enabled != old.enabled:
            steps.append(["actions", "enable" if self.enabled else "disable", name])
        if self.name and self.name != name:
            steps.append(["actions", "rename", name, self.name])
        return steps


def preview(cfg: cfgmod.Config, draft: ActionDraft, props: dict, device: str | None = None,
            tag: str | None = None, event: str | None = None) -> list[str]:
    """The command ``draft`` would run for a thing with ``props`` (as device ``device``,
    or through ``tag``), its placeholders filled in.

    Raises:
        KeyError: a placeholder has no value for that thing (the daemon would skip the
            action); its message names the missing ones.
    """
    values = dict(props)
    values["event"] = event or (draft.on[0] if draft.on else "")
    if device:
        values["device"] = device
    if tag:
        values["tag"] = tag
    values["state_dir"] = "~/.local/state/udevmon/..."
    for k, v in cfgmod.variables_for(cfg, device, tag).items():
        values[f"var_{k}"] = v
    return cfgmod.expand(draft.run, values)


# -- the configuration -------------------------------------------------------------------

@dataclass
class Snapshot:
    """The configuration as the GUI last read it."""
    main: Path                                  #: the main file
    config: cfgmod.Config | None                #: None when it does not load
    errors: list = field(default_factory=list)  #: the findings that stop it loading
    findings: list = field(default_factory=list)    #: ``check``'s warnings and notes
    texts: dict = field(default_factory=dict)   #: path -> text, as read (``apply.texts``)
    owners: dict = field(default_factory=dict)  #: path -> owning program, for owned files

    def owner_of(self, kind: str, name: str) -> str | None:
        """The program that owns the file defining this entry, or None (it is the
        user's, and the GUI may change it)."""
        if self.config is None:
            return None
        path = self.config.source(kind, name)
        return self.owners.get(path) if path is not None else None


def load(main: Path) -> Snapshot:
    """Read the configuration of ``main`` and what ``check`` says about it. Reads files
    only. A file that cannot be read (its permissions, not UTF-8) gives a snapshot
    without a configuration, with the reason as its error."""
    main = Path(main)
    try:
        texts = apply.texts(main)
    except (OSError, UnicodeDecodeError) as e:
        return Snapshot(main, None, [cfgmod.Finding("error", _("cannot read the "
                                                             "configuration: {e}").format(e=e))])
    owners = {f: o for f in texts if (o := cfgmod.file_owner(f))}
    try:
        cfg = cfgmod.load(main)
    except cfgmod.ConfigError as e:
        return Snapshot(main, None, list(e.findings), [], texts, owners)
    found = [*(f for f in cfg.findings if f.level == "warning"),
             *cfgmod.command_problem_findings(cfg),
             *(f for f in cfg.findings if f.level == "note"),
             *cfgmod.command_note_findings(cfg)]
    return Snapshot(main, cfg, [], found, texts, owners)


def save(snapshot: Snapshot, steps: list[list[str]], *, reload: bool = True) -> apply.Result:
    """Run ``steps`` as one change, refused if the files changed since ``snapshot`` was
    read; then, unless ``reload`` is false, tell a running daemon that uses this
    configuration to reload.

    Raises:
        apply.ApplyError: nothing was written (the message says why).
    """
    result = apply.run_steps(snapshot.main, steps, base=snapshot.texts)
    if reload and result.changed:
        from .. import control
        from ..daemon import reload_running
        try:
            reload_running(snapshot.main)
        except control.Refused:
            pass                                # saved; ``check`` shows the problem
    return result


# -- help ------------------------------------------------------------------------------

#: The pages the Help menu opens (the same as ``[project.urls]`` in pyproject.toml).
HELP_URLS = {
    "guide": "https://udevmon.readthedocs.io/en/stable/gui.html",
    "news": "https://github.com/juando-martin/udevmon/blob/main/CHANGELOG.md",
    "problem": "https://github.com/juando-martin/udevmon/issues",
    "home": "https://github.com/juando-martin/udevmon",
}


def about_text(version: str, daemon_state: str, daemon_version: str | None) -> str:
    """What the About dialog says under the version: what udevmon does, and the
    background daemon's version when it runs another one than this GUI (an update
    installed while the service still runs the old code), or that none runs, or that
    the one running uses another configuration file."""
    lines = [_("Run your own actions when USB devices or drives are plugged in or "
               "mounted.")]
    if daemon_state == "other-config":
        lines.append(_("The udevmon running now uses another configuration file."))
    elif daemon_state == "incompatible":
        lines.append(_("The background service runs a udevmon this window cannot talk "
                       "to: restart it to use {version}.").format(version=version))
    elif daemon_state not in ("running", "paused"):
        lines.append(_("The background service is not running."))
    elif daemon_version and daemon_version != version:
        lines.append(_("The background service runs version {daemon}: restart it to "
                       "use {version}.").format(daemon=daemon_version, version=version))
    return "\n\n".join(lines)
