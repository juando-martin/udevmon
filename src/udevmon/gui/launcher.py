# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Starting the GUI, and its entry in the applications menu (``udevmon gui install``).

No GTK is imported here: :func:`gtk_problem` finds out whether it can be, so a
missing library gives a sentence instead of a traceback.
"""

from __future__ import annotations

import os
import shutil
import sys
from importlib import resources
from pathlib import Path

#: The application ID, which names the running GUI on D-Bus and its launcher file.
APP_ID = "io.github.juando_martin.Udevmon"

#: The launcher ``gui install`` writes (``{exe}`` is filled in).
DESKTOP_ENTRY = """\
[Desktop Entry]
Type=Application
Name=udevmon
GenericName=USB and drive actions
Comment=Run your own actions when USB devices or drives are plugged in or mounted
Exec={exe} gui
Icon=udevmon
Terminal=false
Categories=Settings;HardwareSettings;Utility;
Keywords=usb;mount;drive;automation;udev;
StartupNotify=true
"""

#: What to install for GTK 3's introspection data, per family of distributions.
GTK_PACKAGES = "gir1.2-gtk-3.0 (Debian, Ubuntu, Mint) or gtk3 (Fedora, Arch, openSUSE)"


def gtk_problem() -> str | None:
    """Why the GUI cannot start here, in a sentence, or None. Imports GTK 3 to find out
    (opening no window); a missing graphical display is also a reason."""
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
    except (ImportError, ValueError):
        return ("the GUI needs GTK 3 and its GObject introspection data: install "
                + GTK_PACKAGES)
    if not Gtk.init_check(sys.argv[:1])[0]:
        return "no graphical display: start it from your desktop session"
    return None


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"))


def desktop_path() -> Path:
    """Where ``gui install`` writes the launcher: ``$XDG_DATA_HOME/applications``."""
    return _data_home() / "applications" / f"{APP_ID}.desktop"


def icon_path() -> Path:
    """Where ``gui install`` puts the icon, in the user's ``hicolor`` theme."""
    return _data_home() / "icons" / "hicolor" / "scalable" / "apps" / "udevmon.svg"


def _exe(config: Path | None = None) -> str:
    """The command line for ``Exec``, quoted as the desktop entry specification says:
    each word in double quotes with ``"``, `` ` ``, ``$`` and ``\\`` escaped, then every
    backslash doubled (the string escapes) and ``%`` written ``%%`` (field codes). A
    relative config path is made absolute: a launcher does not start where we are."""
    found = shutil.which("udevmon")
    parts = [found] if found else [sys.executable, "-m", "udevmon"]
    if config:
        parts += ["--config", os.path.abspath(os.path.expanduser(config))]
    return " ".join(_desktop_word(p) for p in parts)


def _desktop_word(word: str) -> str:
    if any(c in word for c in "\n\r"):
        raise ValueError(f"a line break in {word!r} cannot go into a desktop entry")
    quoted = '"' + "".join("\\" + c if c in '"`$\\' else c for c in word) + '"'
    return quoted.replace("\\", "\\\\").replace("%", "%%")


def is_ours(text: str) -> bool:
    """Whether ``text`` is a launcher that ``gui install`` wrote (``uninstall`` checks)."""
    return "[Desktop Entry]" in text and "udevmon" in text and " gui" in text


def install(config: Path | None = None) -> tuple[Path, Path]:
    """Write the launcher and the icon (replacing earlier ones); their paths. With
    ``config``, the launcher opens the GUI on that configuration file."""
    desktop, icon = desktop_path(), icon_path()
    desktop.parent.mkdir(parents=True, exist_ok=True)
    icon.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text(DESKTOP_ENTRY.format(exe=_exe(config)))
    icon.write_bytes(resources.files("udevmon.gui").joinpath("data/udevmon.svg").read_bytes())
    return desktop, icon


def uninstall() -> tuple[str, Path]:
    """Remove the launcher and the icon; ("removed" | "absent" | "foreign", launcher).

    A launcher that ``gui install`` did not write is left alone ("foreign"), with the
    icon.
    """
    desktop = desktop_path()
    if not desktop.exists():
        return "absent", desktop
    if not is_ours(desktop.read_text(errors="replace")):
        return "foreign", desktop
    desktop.unlink()
    icon_path().unlink(missing_ok=True)
    return "removed", desktop
