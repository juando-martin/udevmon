# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The GUI's own settings: the fonts chosen in its Fonts dialog (spec 14.4).

They are kept in ``$XDG_CONFIG_HOME/udevmon/gui.ini`` (``~/.config`` by default),
apart from the configuration: the daemon never reads this file, and nothing in it
changes what runs. No GTK here.

The file is INI text with one section::

    [fonts]
    text = Ubuntu 11
    titles = Ubuntu Bold 16
    code = DejaVu Sans Mono 10

Each value is a Pango font description (family, style, size). A role left out
uses the desktop's font: the interface font for ``text``, its monospace font for
``code``, and for ``titles`` the text font, bold and half as large again.
"""

from __future__ import annotations

import configparser
import contextlib
import os
import tempfile
from pathlib import Path

#: The kinds of text whose font can be chosen, in the order the dialog shows them.
ROLES = ("text", "titles", "code")


def path() -> Path:
    """``$XDG_CONFIG_HOME/udevmon/gui.ini`` (``~/.config`` by default). Reads nothing."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "udevmon" / "gui.ini"


def load(file: Path | None = None) -> dict[str, str]:
    """The fonts saved in ``file`` (default :func:`path`): role -> font description,
    for the roles that have one. A missing or unreadable file, or one that is not
    INI, gives none (the desktop's fonts); unknown roles and empty values are
    left out."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        with open(file or path(), encoding="utf-8") as f:
            parser.read_file(f)
    except (OSError, UnicodeDecodeError, configparser.Error):
        return {}
    if not parser.has_section("fonts"):
        return {}
    return {role: value.strip() for role, value in parser.items("fonts")
            if role in ROLES and value.strip() and "\n" not in value.strip()}


def save(fonts: dict[str, str], file: Path | None = None) -> None:
    """Write ``fonts`` (role -> font description; a role left out uses the desktop's
    font) to ``file`` (default :func:`path`), readable only by the user. The folder
    is created if needed.

    Raises:
        OSError: it could not be written.
        ValueError: an unknown role, or a value with a line break.
    """
    for role, value in fonts.items():
        if role not in ROLES:
            raise ValueError(f"unknown font role {role!r}")
        if "\n" in value or "\r" in value:
            raise ValueError(f"the {role} font has a line break")
    target = Path(file or path())
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lines = ["# udevmon's GUI settings (written by its Fonts dialog)", "[fonts]"]
    lines += [f"{role} = {fonts[role].strip()}" for role in ROLES if fonts.get(role, "").strip()]
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
