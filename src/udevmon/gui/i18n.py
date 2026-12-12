# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The GUI's translations (spec 14.1): every string it shows goes through ``_``,
in the gettext domain :data:`DOMAIN`.

No translation ships yet, so the strings stay English. A catalogue goes in
:data:`LOCALEDIR` as ``LANG/LC_MESSAGES/udevmon.mo``; without one there, the
system's locale folder is searched. The language comes from ``LANGUAGE``,
``LC_ALL``, ``LC_MESSAGES`` and ``LANG``, as gettext reads them.
"""

from __future__ import annotations

import gettext
from pathlib import Path

#: The gettext domain of udevmon's messages.
DOMAIN = "udevmon"
#: The folder of the catalogues that come with the package.
LOCALEDIR = Path(__file__).parent / "locale"


def _catalogue() -> gettext.NullTranslations:
    for folder in (LOCALEDIR, None):
        try:
            return gettext.translation(DOMAIN, folder)
        except OSError:
            continue
    return gettext.NullTranslations()


_translations = _catalogue()


def _(text: str) -> str:
    """``text`` in the user's language, or as it is when there is no translation."""
    return _translations.gettext(text)

