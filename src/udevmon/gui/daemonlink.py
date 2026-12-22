# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The GUI's view of the running daemon, over the control socket (spec 8.9, 14.4).

:class:`DaemonLink` keeps a subscription open on the GLib main loop and calls its
listener as the daemon's state changes, events come and actions end. It reconnects
by itself when a daemon starts later. GLib only: no GTK.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import control
from .i18n import _

#: Seconds between attempts to find a daemon when none answers.
RETRY_SECONDS = 3
#: How often, in seconds, the status is asked again while connected.
POLL_SECONDS = 15
#: What the subscription asks to be told (spec 8.9).
NOTIFY = ["event", "handled", "result"]


@dataclass
class DaemonState:
    """What the GUI knows about the daemon."""
    #: ``running``, ``paused``, ``stopped`` (none answers), ``other-config`` (one
    #: runs with another configuration) or ``incompatible`` (one runs that speaks
    #: another protocol, as ``message`` says)
    state: str = "stopped"
    status: dict = field(default_factory=dict)      #: its last ``status`` answer
    #: its ``hello`` answer (protocol, version, features and methods)
    hello: dict = field(default_factory=dict)
    results: list = field(default_factory=list)     #: the last results, newest first
    present: list = field(default_factory=list)     #: things present, as {source, key, props}
    #: things plugged in or mounted since the GUI started, still there, as
    #: {source, key, props, time}, oldest first
    arrivals: list = field(default_factory=list)
    message: str = ""                               #: why it is stopped, when known


def same_file(a, b) -> bool:
    """Whether two paths name the same file (``~`` and symlinks resolved)."""
    def real(p):
        return os.path.realpath(os.path.expanduser(str(p)))
    return real(a) == real(b)


def incompatible(error: Exception) -> bool:
    """Whether the daemon's answer to ``hello`` (``error``) means it speaks another
    protocol: it refused ours, does not know ``hello``, or answered in another form.
    Any other error (one inside the daemon) is not."""
    if isinstance(error, control.ProtocolError):
        return True
    return getattr(error, "error", None) == "protocol-mismatch" or \
        getattr(error, "code", None) == control.METHOD_NOT_FOUND


def incompatible_message(error: Exception) -> str:
    """What to tell the user when the daemon refused ``hello`` (another protocol) or
    answered in a form that is not this one (``error``)."""
    theirs = getattr(error, "data", {}).get("protocol") \
        if getattr(error, "error", None) == "protocol-mismatch" else None
    if theirs is not None:
        return _("The running udevmon speaks protocol {theirs} and this window "
                 "protocol {mine}, so they cannot work together. Restart the "
                 "background service so that both are the same udevmon.").format(
            theirs=theirs, mine=control.PROTOCOL)
    return _("The running udevmon answers in a way this window does not understand "
             "({error}). Restart the background service so that both are the same "
             "udevmon.").format(error=getattr(error, "message", None) or error)


class DaemonLink:
    """Follows the daemon that uses ``main`` and tells ``listener`` about it.

    ``listener`` has the methods ``daemon_changed(state)``, ``daemon_event(params)``
    (an event, as the ``event`` notification gives it), ``daemon_handled(params)`` and
    ``daemon_result(params)``; each is called on the main loop. :meth:`start` begins;
    :meth:`stop` closes the connection.
    """

    def __init__(self, main: Path, listener, path=None):
        """``path`` is the control socket (default ``runtime.socket_path()``)."""
        self.main, self.listener, self.path = Path(main), listener, path
        self.state = DaemonState()
        self._conn = None
        self._watch = None
        self._timer = None
        self._poll = None
        self._wake = None

    # -- life ---------------------------------------------------------------------
    def start(self) -> None:
        """Connect now, and keep trying every :data:`RETRY_SECONDS` while none answers."""
        self._connect()

    def stop(self) -> None:
        """Close the connection and stop retrying."""
        from gi.repository import GLib
        if self._timer is not None:
            GLib.source_remove(self._timer)
            self._timer = None
        self._drop()

    def _drop(self) -> None:
        from gi.repository import GLib
        for name in ("_poll", "_wake"):
            if getattr(self, name) is not None:
                GLib.source_remove(getattr(self, name))
                setattr(self, name, None)
        if self._watch is not None:
            GLib.source_remove(self._watch)
            self._watch = None
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _retry_later(self) -> None:
        from gi.repository import GLib
        if self._timer is None:
            self._timer = GLib.timeout_add_seconds(RETRY_SECONDS, self._retry)

    def _retry(self) -> bool:
        self._timer = None
        self._connect()
        return False

    def _set(self, **changes) -> None:
        for k, v in changes.items():
            setattr(self.state, k, v)
        self._schedule()
        self.listener.daemon_changed(self.state)

    def _schedule(self) -> None:
        """While connected, check the status every :data:`POLL_SECONDS` (a pause or
        resume from the command line sends no notification), and right after a
        timed pause ends."""
        from gi.repository import GLib
        if self._wake is not None:
            GLib.source_remove(self._wake)
            self._wake = None
        if self._conn is None:
            return
        if self._poll is None:
            self._poll = GLib.timeout_add_seconds(POLL_SECONDS, self._polled)
        until = self.state.status.get("until") if self.state.state == "paused" else None
        if isinstance(until, (int, float)):
            delay = max(0, int(until - time.time()) + 1)
            self._wake = GLib.timeout_add_seconds(delay, self._woken)

    def _polled(self) -> bool:
        self.refresh()
        return self._conn is not None and self._poll is not None

    def _woken(self) -> bool:
        self._wake = None
        self.refresh()
        return False

    def _connect(self) -> None:
        from gi.repository import GLib
        self._drop()
        try:
            conn = control.Connection(self.path)
        except (control.NotRunning, OSError) as e:
            self._set(state="stopped", status={}, present=[], message=str(e))
            self._retry_later()
            return
        try:
            hello = conn.call("hello", {"protocol": control.PROTOCOL})
        except (control.Refused, control.ProtocolError) as e:
            conn.close()
            if isinstance(e, control.Refused) and not incompatible(e):
                self._set(state="stopped", status={}, present=[], message=str(e))
                self._retry_later()
                return
            self._set(state="incompatible", status={}, hello={}, present=[], results=[],
                      message=incompatible_message(e))
            self._retry_later()
            return
        except (control.NotRunning, OSError) as e:
            conn.close()
            self._set(state="stopped", status={}, present=[], message=str(e))
            self._retry_later()
            return
        try:
            status = conn.call("status")
            if not same_file(status.get("config", ""), self.main):
                conn.close()
                self._set(state="other-config", status=status, present=[], results=[],
                          message="")
                self._retry_later()
                return
            results = conn.call("results").get("results", [])
            reply = conn.call("subscribe", {"notify": NOTIFY, "system": False})
            conn.sock.settimeout(None)
        except (control.NotRunning, control.ProtocolError, control.Refused, OSError,
                KeyError, TypeError, AttributeError) as e:
            conn.close()
            self._set(state="stopped", status={}, present=[], message=str(e))
            self._retry_later()
            return
        self._conn = conn
        self._set(state="paused" if status.get("paused") else "running", status=status,
                  hello=dict(hello),
                  results=list(results), present=list(reply.get("present", [])),
                  message="")
        self._drain()
        self._watch = GLib.io_add_watch(conn.fileno(), GLib.PRIORITY_DEFAULT,
                                        GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                                        lambda *_: self._drain(read=True))

    # -- notifications ------------------------------------------------------------
    def _drain(self, read: bool = False) -> bool:
        """Handle what has arrived (reading the socket once with ``read``); on a lost
        daemon, say so and retry. Returns whether to keep watching."""
        conn = self._conn
        if conn is None:
            return False
        try:
            while read or conn.has_buffered():
                read = False
                method, params = conn.notification()
                self._notified(method, params)
                if self._conn is not conn:      # handling it reconnected: a new watch reads
                    return False
        except (control.NotRunning, control.ProtocolError, OSError, KeyError, TypeError):
            if self._conn is not conn:
                return False
            self._watch = None
            self._drop()
            self._set(state="stopped", status={}, present=[], message="the daemon stopped")
            self._retry_later()
            return False
        return True

    def _notified(self, method: str, params: dict) -> None:
        if method == "event":
            self._track(params)
            self.listener.daemon_event(params)
        elif method == "handled":
            if params.get("outcome") == "paused" and self.state.state != "paused":
                self.refresh()
            self.listener.daemon_handled(params)
        elif method == "result":
            self.state.results.insert(0, params)
            del self.state.results[200:]
            self.listener.daemon_result(params)
        elif method == "lost":
            self.refresh()

    def _track(self, params: dict) -> None:
        """Keep ``present`` and ``arrivals`` in step with an event."""
        key = (params.get("source"), params.get("key"))
        kind = params.get("kind")
        gone = kind in ("disconnected", "removed")
        thing = {"source": key[0], "key": key[1], "props": params.get("props", {})}

        def others(things):
            return [t for t in things if (t.get("source"), t.get("key")) != key]
        self.state.present = others(self.state.present) if gone \
            else [*others(self.state.present), thing]
        if kind in ("connected", "mounted"):
            self.state.arrivals = [*others(self.state.arrivals),
                                   {**thing, "time": params.get("time", 0)}]
        elif kind in ("disconnected", "removed", "unmounted"):
            self.state.arrivals = others(self.state.arrivals)

    # -- requests -----------------------------------------------------------------
    def refresh(self) -> None:
        """Ask the daemon for its status and present things again (after a pause, a
        resume, a reload or lost notifications)."""
        if self._conn is None:
            self._connect()
            return
        try:
            with control.Connection(self.path, 10.0) as conn:
                status = conn.call("status")
                if not same_file(status.get("config", ""), self.main):
                    raise control.Refused("other-config", "another configuration")
                present = conn.call("present", {"system": False})
        except (control.NotRunning, control.ProtocolError, control.Refused, OSError):
            self._connect()          # (it tells another daemon, or none, from this one)
            return
        self._set(state="paused" if status.get("paused") else "running", status=status,
                  present=list(present.get("things", [])))

    def pause(self, seconds: float | None) -> None:
        """Pause every action (for ``seconds``, or until :meth:`resume`).

        Raises:
            control.NotRunning: no daemon answers.
            control.Refused: it refused.
        """
        control.call("pause", {"seconds": seconds} if seconds else None, path=self.path)
        self.refresh()

    def resume(self) -> None:
        """Let actions run again (raises as :meth:`pause`)."""
        control.call("resume", path=self.path)
        self.refresh()

    def trigger(self, device: str, event: str | None = None) -> dict:
        """Run ``device``'s actions now, as for ``event`` (``udevmon trigger``, spec 8.6),
        without waiting for them; their results come as ``daemon_result``.

        Raises:
            control.NotRunning: no daemon answers.
            control.Refused: refused (``not-present``, ``paused``, ...; spec 8.6).
        """
        params = {"device": device}
        if event:
            params["event"] = event
        # on one connection, after checking that this daemon runs the window's config:
        # the one answering now may not be the one the window connected to
        with control.Connection(self.path, 10.0) as conn:
            its = conn.call("status").get("config", "")
            if not same_file(its, self.main):
                raise control.Refused("other-config", _(
                    "The running udevmon uses another configuration ({config}); it "
                    "would not run this one's actions.").format(config=its))
            return conn.call("trigger", params)
