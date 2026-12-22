# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Several editing commands as one change (``udevmon apply``, spec 8.10), for the CLI
and for programs that edit the configuration from Python, such as the GUI.

:func:`run_steps` runs the steps on a copy of the configuration and then writes the
changed files together, or shows them as one diff. It tells no daemon to reload: the
caller does that (``daemon.reload_running``) once it has succeeded.
"""

from __future__ import annotations

import difflib
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import config as cfgmod
from . import configedit

#: Options a step may not have (``apply`` itself takes them, for all the steps).
REFUSED = ("--config", "--dry-run", "--no-reload")


class ApplyError(Exception):
    """The steps were not applied; nothing was written.

    ``message`` says why; ``step`` is the number of the step that failed (from 1), or
    None when the steps as a whole were refused; ``stdout`` and ``stderr`` are what that
    step printed, with the copy's folder shown as the real one.
    """

    def __init__(self, message: str, step: int | None = None, stdout: str = "",
                 stderr: str = ""):
        super().__init__(message)
        self.message, self.step, self.stdout, self.stderr = message, step, stdout, stderr


@dataclass
class Result:
    """What :func:`run_steps` did."""
    #: the real files changed (or, in a dry run, that would change), main file first
    changed: list[Path] = field(default_factory=list)
    diff: str = ""                  #: a unified diff of every change, by real path
    output: str = ""                #: what the steps printed, in order


def refused_option(argv: list[str]) -> str | None:
    """The first :data:`REFUSED` option in a step, or None. Only the words before ``--``
    are options (after it comes, say, an action's command, which may well pass
    ``--config`` to its own program); argparse also takes an abbreviation (``--conf``)."""
    words = argv[:argv.index("--")] if "--" in argv else argv
    for w in words:
        name = w.split("=", 1)[0]
        if len(name) > 2 and name.startswith("--"):
            for option in REFUSED:
                if option.startswith(name):
                    return option
    return None


def check_steps(steps) -> list[list[str]]:
    """``steps`` if it is a non-empty list of steps, each a non-empty list of strings
    without a :data:`REFUSED` option; else ValueError saying what is wrong."""
    if not (isinstance(steps, list) and steps
            and all(isinstance(x, list) and x and all(isinstance(w, str) for w in x)
                    for x in steps)):
        raise ValueError("the input must be a JSON array of commands, each an array of "
                         'strings such as ["devices", "add", "NAME", "--match", "KEY=VALUE"]')
    for i, argv in enumerate(steps, 1):
        refused = refused_option(argv)
        if refused:
            raise ValueError(f"step {i}: {refused} is not allowed in a "
                             "step (give it to `apply` itself)")
    return steps


def texts(main: Path) -> dict[Path, str]:
    """The text of ``main`` and of each of its drop-ins, by path (what exists of them)."""
    return {f: configedit._read(f) for f in [main, *cfgmod.dropin_files(main)] if f.exists()}


def copy_config(tmp: Path, main: Path) -> tuple[Path, dict[Path, str]]:
    """Copy ``main`` and its drop-ins into ``tmp``; (the copy of ``main``, the texts of
    the copied files: copy path -> text)."""
    copy = tmp / main.name
    if main.exists():
        shutil.copy2(main, copy)
    for f in cfgmod.dropin_files(main):
        cfgmod.dropin_dir(copy).mkdir(mode=0o700, exist_ok=True)
        shutil.copy2(f, cfgmod.dropin_dir(copy) / f.name)
    return copy, texts(copy)


def real_path(f: Path, copy: Path, main: Path) -> Path:
    """The real file of ``f``, a file of the copy whose main file is ``copy``."""
    return main if f == copy else cfgmod.dropin_dir(main) / f.name


def diff(before: dict, after: dict, copy: Path, main: Path) -> str:
    """A unified diff per changed file, named by its real path ("" when none changed)."""
    out = []
    for f in sorted(set(before) | set(after), key=lambda f: (f != copy, f.name)):
        old, new = before.get(f), after.get(f)
        if old == new:
            continue
        target = str(real_path(f, copy, main))
        out.extend(difflib.unified_diff(
            (old or "").splitlines(keepends=True), (new or "").splitlines(keepends=True),
            fromfile=target if old is not None else "/dev/null", tofile=target))
    return "".join(out)


def run_captured(fn, args) -> tuple[int, str, str]:
    """Run ``fn(args)`` with its output captured: (status, stdout, stderr)."""
    import contextlib
    import io
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = fn(args)
        except SystemExit as e:
            rc = e.code
    return rc or 0, out.getvalue(), err.getvalue()


def _label(argv: list[str]) -> str:
    return " ".join(argv[:2])


def run_steps(main: Path, steps: list[list[str]], *, dry_run: bool = False,
              base: dict[Path, str] | None = None) -> Result:
    """Run the editing commands ``steps`` (each a command line without the program name
    and without ``--config``) on ``main`` and its drop-ins as one change.

    Each step runs on a copy in a temporary folder, seeing the steps before it. Then,
    unless ``dry_run``, the changed files are replaced together
    (``configedit.replace_files``: each keeps a ``.bak``, all are rolled back if the
    result does not load). Prints nothing; tells no daemon to reload.

    ``base``, when given, is the configuration's text as the caller last read it
    (:func:`texts`): if the real files differ from it, now or once the steps have run,
    nothing is written. Without it the check is against the files as they were when the
    steps started.

    Raises:
        ApplyError: a step is not a valid editing command or fails, a file changed
            meanwhile, the steps removed a file, or the result does not load.
        ValueError: ``steps`` is not a list of steps (:func:`check_steps`).
    """
    from .cli import build_parser, parse_command
    check_steps(steps)
    main = Path(main)
    if base is not None and texts(main) != base:
        raise ApplyError("the configuration changed since it was read; nothing was written")
    parser = build_parser()
    with tempfile.TemporaryDirectory(prefix="udevmon-apply-") as tmp:
        copy, before = copy_config(Path(tmp), main)

        def shown(text):                          # the real folder, not the copy's
            return text.replace(str(Path(tmp)), str(main.parent))
        outputs = []
        for i, argv in enumerate(steps, 1):
            line = ["--config", str(copy), *argv]
            rc, out, err = run_captured(lambda a: parse_command(parser, a) and 0, line)
            if rc:
                raise ApplyError(f"step {i} ({_label(argv)}): not a valid command", i,
                                 shown(out), shown(err))
            step = parse_command(parser, line)
            fn = getattr(step, "fn", None)
            if not getattr(fn, "edits", False):
                raise ApplyError(f"step {i} ({_label(argv)}): not an editing command", i)
            rc, out, err = run_captured(fn.__wrapped__, step)
            if rc:
                raise ApplyError(f"step {i} ({_label(argv)}) failed; nothing was written",
                                 i, shown(out), shown(err))
            outputs.append(shown(out) + shown(err))
        after = texts(copy)
        changed = {real_path(f, copy, main): t for f, t in after.items()
                   if before.get(f) != t}
        result = Result(list(changed), diff(before, after, copy, main), "".join(outputs))
        if dry_run:
            return result
        gone = [f for f in before if f not in after]
        if gone:
            raise ApplyError(f"the steps removed {real_path(gone[0], copy, main)}; apply "
                             "does not delete files")
        expected = base if base is not None else \
            {real_path(f, copy, main): t for f, t in before.items()}
        if texts(main) != expected:
            what = next((str(f) for f in sorted(set(expected) | set(texts(main)))
                         if expected.get(f) != texts(main).get(f)), str(main))
            raise ApplyError(f"{what} changed while the steps ran; nothing was written")
        if changed:
            try:
                configedit.replace_files(main, changed)
            except cfgmod.ConfigError as e:
                raise ApplyError("; ".join(e.problems)) from e
    return result
