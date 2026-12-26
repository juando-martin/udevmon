Using udevmon
=============

This page is the user guide for the command line: how to name the things
you plug in, attach commands to them, check what would run, and keep the
daemon running. :doc:`configuration` describes the file these commands
write, and :doc:`cli` lists every option. ``man udevmon`` has the same
reference in a terminal.

The words udevmon uses:

device
   A name you give to one physical USB device or one filesystem, with the
   properties that identify it (``fs_uuid = "3F2A-91BC"``).
tag
   A label for a group of things, so one action covers several of them.
   Devices carry tags, and a tag can also select things by a *rule* on
   their properties.
action
   A command to run when an event happens to a device, or to anything with
   a tag.
event
   ``connected``, ``disconnected``, ``mounted``, ``unmounted``,
   ``removed``, ``startup`` or ``shutdown`` (see `Events`_).

Global options go *before* the command: ``udevmon --config my.toml run``.
``-v`` turns on debug logging, which makes the daemon say why each event
did or did not run an action.

Quick start
-----------

.. code-block:: text

   udevmon scan                       # plug something in, name it
   udevmon actions add --device backup-disk mounted -- \
       ~/bin/backup.sh "{mountpoint}"
   udevmon check                      # validate the configuration
   udevmon explain                    # what would run, without plugging in
   udevmon -v run                     # try it in a terminal (Ctrl+C ends it)
   udevmon service install --now      # then run it in the background

Naming things
-------------

``udevmon scan`` watches what you plug in, unplug, mount and unmount,
and after a short pause asks what to do::

   Detected:
     [1] USB SanDisk Cruzer [0781:5567]   unnamed
     [2] Filesystem BACKUP (ext4) on /dev/sdb1   unnamed
   Number(s) to name, iN to ignore, Enter = scan on, q = quit: 2

For each thing you pick it asks whether it is a **device** (one particular
thing) or a **category** (a tag rule for every thing like it), then a
name, the properties to match on (the strongest is offered first), and
tags. Nothing is written until you confirm the summary: Enter saves (``y`` for a
device whose match is not strong), ``r`` renames, ``m`` changes the match, ``t`` the tags, ``c`` cancels. ``i3``
names thing 3 as an *ignored* device in one step, for a hub or card reader
you never want to react to.

* A USB stick shows up twice: as a **USB device** (vendor and product ID,
  serial number) and as one or more **filesystems** (UUID). Name the USB
  device to react to it being plugged in, the filesystem to react to it
  being mounted. ``1,2`` names both at once.
* ``scan --present`` also offers what is plugged in already.
  ``--all-props`` shows every property, raw ``udev_*`` ones included;
  properties that change on every plug are marked. ``--no-prompt`` only
  watches.
* When the daemon runs with the same configuration, ``scan`` shows the
  events the daemon receives (its banner says *through the running
  daemon*), so only one process watches.

Without scanning:

.. code-block:: text

   udevmon devices add my-key --match vendor_id=1050 \
       --match product_id=0407 --match serial=A1B2C3D4E5
   udevmon devices add key-daily --from-mountpoint /media/$USER/KEYDRIVE

``--from-mountpoint`` matches the filesystem mounted there by ``fs_uuid``
and its drive by ``drive_serial``, and takes its description; it refuses
when nothing is mounted there, there is no UUID or usable serial number, or
a device already matches. ``udevmon devices identify MOUNTPOINT`` shows
the ``fs_uuid`` and ``drive_serial`` of that drive, exactly as actions
receive them, and which devices match it.

How strongly a match identifies things
   **strong** includes a serial number or a UUID; **medium** is a model in
   one USB port (``vendor_id``, ``product_id``, ``port_path``); **weak** is
   anything else, such as a label. Fake serial numbers (``0000000``) count
   as weak. udevmon warns about weak matches; prefer strong ones for
   anything that runs a script.

Things without a serial number
   YubiKeys and some others report none, so nothing tells one unit from
   another. ``scan`` then suggests a category, and offers *this model in
   this port* or *this model in any port*; neither identifies the unit.
   ``present`` marks such a thing ``[medium: no serial, matches the
   port]``.

What is plugged in now
----------------------

.. code-block:: text

   udevmon present                    # everything, named or not
   udevmon present --tree             # what is plugged in where
   udevmon present --all-props        # with every property
   udevmon present --json             # for programs

``present`` lists each USB device and filesystem with its properties, the
devices and tags it is, and how strongly it could be matched. ``--tree``
shows each device under the hub it is plugged into and each filesystem
under its drive; filesystems that are not on a USB device are under *Other
drives*. ``--all`` adds the system's own filesystems, which are left out
by default.

Attaching actions
-----------------

.. code-block:: text

   udevmon actions add --device backup-disk mounted \
       --name run-backup --timeout 600 -- ~/bin/backup.sh "{mountpoint}"
   udevmon actions add --device my-key disconnected -- loginctl lock-session
   udevmon actions add --tag storage mounted --allow-unnamed -- \
       notify-send "Drive mounted ({tag})"

Options go before ``--``; everything after it is the command, word for
word. ``--device`` and ``--tag`` can be repeated; the events are one or a
comma-separated list. ``{mountpoint}`` and the other placeholders are
filled in for each event, always as one argument, and the command is never
given to a shell (see :doc:`configuration`, "How commands are run").

The other options of ``actions add`` set the action's keys: ``--name``,
``--timeout``, ``--detach``, ``--lock``, ``--retries``, ``--retry-delay``,
``--retry-backoff``, ``--order``, ``--notify-on-failure``, ``--env``,
``--cwd``, ``--all-tags``, ``--allow-unnamed`` or ``--named-only``, and
``--file`` to write it to a drop-in. :doc:`configuration` explains each.

``udevmon actions set NAME`` changes an action in place: those options
except ``--name`` and ``--file``, ``--on EVENTS``, ``--add-device``, ``--remove-device``,
``--add-tag``, ``--remove-tag``, their ``--no-...`` counterparts, and a new
command after ``--``. The new action is checked like a new one, and nothing
is written if it is wrong.

Events
------

``connected``, ``disconnected``
   A USB device is plugged in or unplugged.
``mounted``, ``unmounted``
   A filesystem is mounted or unmounted (through udisks2, as desktops do).
   ``unmounted`` also fires when its device disappears while mounted.
``removed``
   A mounted filesystem vanished without being unmounted: the stick was
   pulled. It comes after ``unmounted``, which fires too. The mount point
   is gone by then; ``{mountpoint}`` is only text.
``startup``
   The thing was already present when the daemon started (every start,
   restarts included; not a reload).
``shutdown``
   The thing is still present when the daemon stops normally. The daemon
   waits for these actions; they don't run after ``kill -9`` or a crash.

``{surprise}`` is ``1`` on the ``unmounted`` of a pulled stick and ``0``
after a clean eject, so one action can tell them apart. An event that
repeats the last one of the same thing within a second is dropped
(``debounce``).

Several things, one action: tags
--------------------------------

.. code-block:: text

   udevmon devices tag backup-disk backup         # explicit tags
   udevmon devices tag second-disk backup
   udevmon actions add --tag backup mounted -- ~/bin/backup.sh "{mountpoint}"

   udevmon tags add storage --match fs_type=ext4 --match fs_type=exfat
   udevmon tags add backups --match "fs_label=BACKUP*"     # a pattern

A tag set on devices needs no declaration. A *rule* tag (``tags add``)
selects things by their properties: a repeated key means "any of", and
``*`` and ``?`` are wildcards. An action on several tags runs when the
thing has any of them; ``--all-tags`` requires all. ``devices exclude NAME
TAG`` opts one of your devices out of a rule tag (``devices include``
undoes it). ``devices untag`` removes an explicit tag.

Named and unnamed things
   A rule can select hardware you never named, and its properties are
   chosen by whoever made it. So an action on a tag runs for unnamed things
   only when it says ``--allow-unnamed`` (``allow_unnamed = true``); named
   devices get every action of their tags. Keep such actions harmless:
   notifications and logging, nothing that reads or runs what is on the
   drive.

Values per device
   ``devices add NAME --var dest=/srv/x`` gives a device a value that its
   actions use as ``{var_dest}``, so one tag action can do something
   different for each drive. A tag can set defaults: ``tags set backup
   --var keep=7``.

Checking what will run
----------------------

.. code-block:: text

   udevmon check                       # validate; errors, warnings, notes
   udevmon explain                     # for everything plugged in now
   udevmon explain mounted --device backup-disk
   udevmon explain mounted --prop fs_type=ext4 --prop mountpoint=/media/x

``check`` reads the configuration as the daemon would and reports errors
(the daemon would refuse it, as for a placeholder an event does not have),
warnings (weak matches, a program it cannot find) and notes (choices worth
making on purpose). ``explain`` applies the daemon's rules without running
anything: which actions would run for each thing, with their commands
filled in, and which are skipped and why. ``--device`` simulates a named
device and ``--prop`` adds properties, so a rule can be tried without the
hardware. ``--all`` also lists things that match nothing.

``udevmon trigger DEVICE [EVENT]`` asks the running daemon to run a present
device's actions now, as for a real event (``startup`` by default). It is
how a drive named while plugged in gets its actions without being
replugged. ``--wait`` waits and shows each action's exit status; its own
exit status tells scripts what happened (see `Exit status`_).

Switching things off
--------------------

.. code-block:: text

   udevmon devices disable stick       # its own actions off, tags still apply
   udevmon devices ignore hub          # nothing runs for it at all
   udevmon devices enable stick hub    # back to normal
   udevmon actions disable run-backup  # keep it in the file, never run it
   udevmon actions enable run-backup
   udevmon pause --for 30m             # nothing runs at all for a while
   udevmon resume

A disabled or ignored device still counts as named, so it never becomes an
unnamed thing that ``allow_unnamed`` actions could run for. ``pause`` stops
every action, ``startup`` and ``shutdown`` included, until ``resume`` or
the end of ``--for`` (``90s``, ``2h``, ``1h30m``); events during a pause are
not replayed. The pause survives a daemon restart but not a logout.

Renaming and removing
---------------------

.. code-block:: text

   udevmon devices rename stick usb-key        # and every action using it
   udevmon tags rename old-tag archive
   udevmon actions rename backup nightly-backup
   udevmon devices set usb-key --match serial=Q1 --description "Work key"
   udevmon tags set storage --no-rule
   udevmon devices remove usb-key

A rename changes the name everywhere it is used and keeps comments and
layout; it tells you where the old name is still mentioned in comments or
commands. A device cannot be removed while an action names it, nor a
declared tag while an action uses it. An action without a ``name`` has to
be given one in the file before these commands can reach it.

Editing safely
--------------

Every editing command keeps your comments and layout, saves the previous
file as ``config.toml.bak``, and reloads a running daemon that uses the
same file (``--no-reload`` skips that). ``--dry-run`` prints the change as
a diff and writes nothing.

``udevmon edit [DROPIN]``
   Opens a copy in ``$VISUAL`` or ``$EDITOR`` and, when you quit, checks the
   whole configuration with your change. On errors you can edit again or
   discard; otherwise it saves and reloads. If the file changed meanwhile
   it saves nothing and keeps your text as ``NAME.edit``.
``udevmon apply [FILE]``
   Runs a JSON array of editing commands as one change: all of them, or
   nothing written. For programs that set up a device together with its
   actions::

      udevmon apply <<'EOF'
      [["devices", "add", "key", "--match", "fs_uuid=3F2A-91BC"],
       ["actions", "add", "--device", "key", "mounted", "--", "backup.sh"]]
      EOF

After editing the file by hand, run ``udevmon check`` and then ``udevmon
reload``.

Running the daemon
------------------

.. code-block:: text

   udevmon -v run                  # in a terminal; --dry-run only logs
   udevmon service install --now   # a systemd user service, started now
   udevmon status                  # running? with what? last results
   udevmon reload                  # re-read the configuration
   journalctl --user -u udevmon -f # its log and the actions' output
   udevmon service uninstall       # stop it and remove the unit

``service install`` writes ``~/.config/systemd/user/udevmon.service`` and,
with ``--now``, enables and starts it; it then starts with your session.
Only one daemon runs per user. ``reload`` (or ``SIGHUP``) reads the
configuration again; if it is invalid the daemon says why and keeps the old
one. A change of ``max_workers`` or ``udev_filters`` needs a restart
(``systemctl --user restart udevmon``); ``reload`` says when one is due.

``status`` shows whether the daemon runs, with which configuration, and how
each action last ended: its exit status, a timeout, or why it could not
start, with the last lines of a failure's output. It remembers only since
the daemon started.

Programs that use udevmon
-------------------------

Other programs use the command line, never the Python modules. The
``--json`` output of ``present``, ``devices list|show|identify``, ``tags
list|show``, ``actions list``, ``check``, ``explain``, ``status``,
``trigger`` and ``version`` is meant for them. ``udevmon version --json``
lists features to test for instead of comparing versions. A program that
installs its own actions keeps them in a drop-in file and marks it with
``udevmon files own FILE NAME``. :doc:`integration` and :doc:`api` have
the details.

Shell completion
----------------

``udevmon completion install`` installs completion for bash (``--shell
zsh`` or ``--shell fish`` for the others); ``completion uninstall`` removes
it. It completes commands and options, and the device, tag, action and
property names of your configuration.

Exit status
-----------

0
   Success.
1
   An error: an invalid or unsafe configuration, a name that does not
   exist, an edit that could not be made. For ``trigger --wait``, an action
   that failed.
2
   A usage error.
3 to 7
   ``trigger`` (``status`` has 3 and 7 too): the daemon is not running (3), the device is not in
   its configuration (4), it runs another file than ``--config`` names
   (5), it refused (6: not present, ignored, the event does not fit, or
   paused), or its answer could not be read (7).

Troubleshooting
---------------

Nothing happens when I plug it in
   Run ``udevmon -v run`` and plug it in. ``nothing matched`` means its
   properties differ from what you saved; compare with ``udevmon present``.
   A stick is both a USB device and a filesystem, and a device matches only
   one of them.
An action doesn't run
   Check for a pause (``explain`` says so). ``udevmon explain`` shows, for
   what is plugged in, which actions would run or be skipped and why: an
   unnamed thing runs only ``allow_unnamed`` actions.
A command is not found
   Under systemd the daemon's ``PATH`` is shorter than your shell's. Put
   your scripts' folder in ``script_dir``, or use full paths.
Filesystem events never fire
   They come from udisks2. A ``sudo mount`` does not go through it.
"refusing to load"
   The file is writable by others or not yours: ``chmod go-w`` it.
"udevmon is already running"
   Stop the service before running the daemon in a terminal.
