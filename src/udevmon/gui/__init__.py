# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The graphical interface (``udevmon gui``, spec 14).

:mod:`udevmon.gui.model` holds what the screens show and turns what is done in
them into editing commands; it imports no GTK, so it is tested like the rest. The
GTK windows live in the other modules of this package and stay thin.
"""
