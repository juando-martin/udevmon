The configuration file
======================

Everything udevmon does comes from one TOML file,
``~/.config/udevmon/config.toml`` (under ``$XDG_CONFIG_HOME`` when that is
set; ``udevmon --config PATH`` chooses another), plus the drop-in files
next to it. This page describes every table and key. :doc:`usage` shows
the commands that write the file for you; ``man udevmon.toml`` has this
reference in a terminal.

The file can be edited by hand or through the command line, which keeps
comments and layout and saves the previous version as ``config.toml.bak``.
After a hand edit run ``udevmon check``, then ``udevmon reload``; or use
``udevmon edit``, which checks before it saves.

A complete example
------------------

.. code-block:: toml

   [daemon]                       # every setting is optional
   debounce = 1.0
   max_workers = 4
   script_dir = ["~/.local/udev/scripts"]

   [devices.backup-disk]
   description = "Weekly backup drive"
   match = { fs_uuid = "3F2A-91BC" }
   tags = ["backup"]
   vars = { dest = "/srv/backups/photos" }

   [devices.yubikey]
   match = { vendor_id = "1050", product_id = "0407", serial = "A1B2C3D4E5" }

   [devices.hub]
   match = { vendor_id = "1d6b", product_id = "0002", port_path = "usb1" }
   status = "ignored"

   [tags.storage]                 # a rule: things selected by properties
   description = "Filesystems I care about"
   match = { fs_type = ["ext4", "exfat"] }

   [[actions]]
   name = "run-backup"
   device = "backup-disk"
   on = ["mounted"]
   run = ["backup.sh", "{mountpoint}", "{var_dest}"]
   timeout = 600

   [[actions]]
   device = "yubikey"
   on = "disconnected"
   run = ["loginctl", "lock-session"]

   [[actions]]
   tag = "storage"
   on = ["mounted"]
   allow_unnamed = true           # also for drives I never named
   run = ["notify-send", "Drive mounted ({tag})"]

General rules
-------------

* The file has four kinds of table: ``[daemon]``, ``[devices.NAME]``,
  ``[tags.NAME]`` and ``[[actions]]``. Unknown keys, at any level, are
  errors, so a mistyped key never goes unnoticed.
* Names of devices, tags and actions use letters, digits, ``_``, ``.`` and
  ``-``. A name with a dot is quoted in a header: ``[devices."usb.1"]``.
* The file must be owned by you and not writable by group or others, since
  it decides what gets run; udevmon refuses to load it otherwise
  (``chmod go-w``). It must be valid TOML in UTF-8.
* With no file the daemon starts with nothing to do, and ``check`` reports
  it.
* An invalid file is refused whole: ``check`` exits with status 1, and a
  daemon that meets it on reload logs the error and keeps its previous
  configuration.

``[daemon]``
------------

``debounce``
   Seconds, default ``1.0``, 0 or more (0 turns it off). An event that
   repeats the last event of the same thing, of the same kind, within this
   time is dropped and logged. Any other event of the thing in between ends
   the repeat.
``max_workers``
   A whole number of at least 1, default ``4``: how many commands may run
   at the same time. The actions of one event run one after another; an
   action waiting for its lock or its next attempt does not count.
   **Needs a daemon restart**, not a reload.
``udev_filters``
   List of ``subsystem/devtype`` or ``subsystem`` filters, default
   ``["usb/usb_device"]``. Others (``"input"``) are experimental and reach
   the device only through its ``udev_*`` properties. **Needs a restart.**
``script_dir``
   A folder or a list of folders (``~`` allowed) where your own scripts
   live. A command given by bare name is looked for there, in order, then
   only in the standard system folders (``/usr/local/sbin``,
   ``/usr/local/bin``, ``/usr/sbin``, ``/usr/bin``, ``/sbin``, ``/bin``),
   never in the daemon's ``PATH``, so it is found the same way under
   systemd and in a terminal. The lookup happens at every event. Without
   ``script_dir``, bare names use the ``PATH``. A missing folder is a
   warning, or only a note when another folder of the list exists.

``[devices.NAME]``
------------------

A device is your name for one thing: a USB device or a filesystem.

``match`` (required)
   A table of property names and exact values (see `Properties`_). A thing
   is this device when every pair equals its properties, capitals ignored.
   No lists and no wildcards here: a ``*`` is compared literally, and
   ``check`` warns about it. Can also be written as a sub-table,
   ``[devices.NAME.match]``.
``description``
   Text, shown in lists and the GUI.
``tags``
   A tag or a list of tags this device carries. These need no declaration.
``exclude_tags``
   Rule tags this device opts out of: their rules do not select it, so
   their actions don't run for it, but it stays named and its own actions
   still run. A tag in both ``tags`` and ``exclude_tags`` is an error.
``vars``
   A table of values, ``vars = { dest = "/srv/x" }``, that commands use as
   ``{var_dest}`` and ``$UDEVMON_VAR_DEST``. Names are lowercase letters,
   digits and ``_``; values are text. See `Variables`_.
``status``
   Left out, ``""`` or ``"active"``: normal. ``"disabled"``: the device's
   own actions (``device = "NAME"``) don't run, its tags' actions still
   do. ``"ignored"``: nothing runs for it at all; if a thing matches two
   devices and either is ignored, nothing runs. Both still count as named.

How strongly a match identifies the thing:

strong
   It includes a serial number or a UUID: exactly this device.
medium
   ``vendor_id``, ``product_id`` and ``port_path``: any unit of that model
   in that USB port. It says where the thing is plugged in, not which it is.
weak
   Anything else, such as a label or only the model. ``check`` warns.

Obviously fake serial numbers (``0000000``, ``1234567890``) count as weak,
and a match on something that changes on every plug (``mountpoint``,
``devnode``, ``syspath``) draws a warning.

``[tags.NAME]``
---------------

A tag a device lists in ``tags`` needs no table. Declare one to give it a
rule, a description or default values.

``match``
   A rule: a table of property names and values. Every key must match,
   capitals ignored. A list means "any of": ``fs_type = ["ext4",
   "exfat"]``. A value may use wildcards, ``*`` for any run of characters
   and ``?`` for one; the whole value must match, and nothing else is
   special. A rule may not use properties that change from plug to plug:
   ``mountpoint``, ``devnode``, ``syspath``, ``instance``, ``surprise``,
   ``event``, ``device``, ``tag`` and the raw ``udev_devname``,
   ``udev_devpath``, ``udev_busnum``, ``udev_devnum``, ``udev_seqnum`` and
   ``udev_usec_initialized``. A list or a pattern makes the rule weak.
``description``
   Text.
``vars``
   Default values for the things it tags; a device's own ``vars``
   override them.

A thing has a tag when a device it matches carries it, or when the tag's
rule selects it (unless that device excludes it).

``[[actions]]``
---------------

Each ``[[actions]]`` table is one action. It has exactly one of ``device``
and ``tag``.

``device``
   A device name or a list of them. Every name must exist.
``tag``
   A tag or a list of tags. It runs when the thing has any of them (see
   ``tag_mode``).
``on`` (required)
   An event or a list of events: ``connected``, ``disconnected``,
   ``mounted``, ``unmounted``, ``removed``, ``startup``, ``shutdown``. See
   `Events`_.
``run`` (required)
   The command: a list of words, or a string split as a shell would split
   it. See `How commands are run`_.
``name``
   Unique. Without one, the action is called after its first target and
   its position (``backup-disk-2``), and the commands that change or remove
   an action cannot reach it.
``enabled``
   ``true`` (default) or ``false``: the action stays in the file but never
   runs.
``timeout``
   Seconds above 0, default ``60``. A command that runs longer is ended,
   with everything it started. Not with ``detach``.
``detach``
   ``true`` starts the command without waiting for it: no timeout, the
   actions after it and ``shutdown`` are not held up, and its exit status
   is logged when it ends. For a command that *is* a long-running program
   (``run = ["keepassxc", "{mountpoint}/pass.kdbx"]``). Under the service,
   stopping the service still stops it; wrap it in ``systemd-run --user
   --scope`` to outlive the service.
``lock``
   A name. Actions that share it never run at the same time, and run in
   the order their events arrived, so a quick unplug cannot overtake its
   plug. The lock is held until the command exits (for ``detach``, until it
   has started). ``check`` notes a lock only one action uses.
``retries``
   A whole number, default ``0``. A command that exits with a status other
   than 0 is run again, up to this many more times. Never after a timeout
   or a failure to start.
``retry_delay``
   Seconds above 0, default ``1``, before the first retry.
``retry_backoff``
   A number of at least 1, default ``1``: each wait is this many times the
   one before (``retry_delay = 2``, ``retry_backoff = 2``: 2, 4, 8 s ...).
``order``
   A whole number, default ``50``. The actions of one event run by
   ``order``, lower first, then in the order they are read (the main file,
   then the drop-ins by name). Use ``10`` for something that must come
   first when a drive arrives and ``90`` for something that must come last
   when it goes.
``notify_on_failure``
   ``true`` shows a desktop notification when the action exits with a
   status other than 0, times out or cannot start (with ``retries``, only
   the last attempt counts). Not with ``detach``.
``env``
   A table of environment variables for the command, ``env = { LANG = "C"
   }``. Values may use placeholders. ``UDEVMON_*`` names are udevmon's own.
``cwd``
   The folder the command starts in (placeholders and ``~`` allowed;
   default your home folder). A relative program path counts from it. A
   folder that does not exist makes the action fail to start.
``allow_unnamed``
   Only with ``tag``. ``true`` lets the action run for things that only a
   tag rule selects, which you never named. Left out it behaves as
   ``false``, and ``check`` notes it for tags with a rule. See `Named and
   unnamed things`_.
``tag_mode``
   Only with ``tag``: ``"any"`` (default) or ``"all"``, which runs the
   action only for things that have every listed tag.

``retries``, ``retry_delay``, ``retry_backoff`` and ``timeout`` cannot be
combined with ``detach``.

Events
------

``connected``, ``disconnected``
   A USB device was plugged in or unplugged.
``mounted``
   A filesystem was mounted (through udisks2).
``unmounted``
   A filesystem was unmounted, or its device disappeared while mounted.
``removed``
   A mounted filesystem vanished without being unmounted first. It comes
   right after ``unmounted``, which fires too.
``startup``
   The thing was present when the daemon started (every start, not a
   reload).
``shutdown``
   The thing is still present when the daemon stops normally; the daemon
   waits for these actions, up to their timeouts.

Nothing runs while automation is paused, ``startup`` and ``shutdown``
included.

Properties
----------

Properties are what ``match`` compares, what ``{placeholders}`` are filled
in with, and what the ``UDEVMON_*`` environment variables carry. A thing
that lacks a property never matches it. ``udevmon present --all-props``
lists them for what is plugged in.

USB devices (``connected``, ``disconnected``, and their ``startup`` and
``shutdown``):

``vendor_id``, ``product_id``
   Lowercase hexadecimal: ``0781``, ``5567``.
``serial``
   The best identifier, when the device has one.
``vendor``, ``model``
   Readable names.
``port_path``
   The physical port: ``3-1.2`` is port 2 of the hub in port 1 of bus 3.
``devnode``, ``syspath``
   ``/dev/bus/usb/003/007`` and the ``/sys`` path. Change on every plug.
``subsystem``, ``devtype``
   The udev subsystem and device type.
``surprise``
   On ``disconnected``: ``1`` when a filesystem on it was still mounted.
``udev_NAME``
   Every raw udev property, lowercased (``udev_id_model``). A thing that
   lacks one skips an action that uses it, with an error in the log.

Filesystems (``mounted``, ``unmounted``, ``removed``, and their
``startup`` and ``shutdown``):

``fs_uuid``
   The best identifier.
``part_uuid``
   The partition UUID (GPT disks).
``fs_label``, ``fs_type``
   ``BACKUP``, ``ext4``. Labels are not unique.
``devnode``
   ``/dev/sdb1``.
``mountpoint``
   Where it is mounted. On ``removed`` the folder is already gone.
``surprise``
   On ``unmounted`` and ``removed``: ``1`` if it vanished while mounted,
   ``0`` after a clean unmount. Not in rules.
``drive_vendor``, ``drive_model``, ``drive_serial``
   Those of the physical drive that holds it.

Both kinds also have ``instance``: one value per plug or mount, the same
in all its events (see `State between events`_).

How commands are run
--------------------

* ``run`` is **never given to a shell**: no pipes, globbing or ``$VAR``
  expansion. To use a shell, ask for one and pass values as arguments::

     run = ["sh", "-c", 'cd "$1" && ls | wc -l >> ~/count.log',
            "sh", "{mountpoint}"]

* ``{name}`` is replaced by a property, and also by ``{event}``,
  ``{device}`` (the named device; not for unnamed things), ``{tag}`` (tag
  actions), ``{var_NAME}``, ``{instance}`` and ``{state_dir}``. A value is
  always one whole argument, so a mount point with spaces or quotes cannot
  break the command. Only ``{lowercase_names}`` are placeholders:
  ``${HOME}`` and ``awk '{print $1}'`` are left alone. ``{{`` and ``}}``
  are literal braces.
* A placeholder that an event never has (``{mountpoint}`` on
  ``connected``) is an error in ``check``. One that is missing at run time
  (``{fs_label}`` on an unlabelled filesystem) skips the action with an
  error rather than run it with an empty value.
* A leading ``~`` in a word is your home folder. A command with a ``/`` is
  used as written; a bare name is looked up as ``script_dir`` describes.
* The environment is yours plus ``UDEVMON_EVENT``, ``UDEVMON_DEVICE``,
  ``UDEVMON_TAG``, ``UDEVMON_VAR_NAME`` for each variable, one
  ``UDEVMON_PROPERTY`` for each property (``UDEVMON_MOUNTPOINT``),
  ``UDEVMON_INSTANCE``, ``UDEVMON_STATE_DIR``, ``UDEVMON_STATE_ROOT``, and
  ``UDEVMON_SCRIPT_DIR``, the program's folder when ``run[0]`` is a path or
  was found in ``script_dir``.
* Graphical programs work under the service: for every action udevmon finds
  your desktop session's ``DISPLAY``, ``WAYLAND_DISPLAY``, ``XAUTHORITY``
  and ``DBUS_SESSION_BUS_ADDRESS``, waiting up to 30 seconds at the start
  of a login.
* Commands run as you, in your home folder (or ``cwd``), with no standard
  input. Their output goes to the log line by line, prefixed with the
  action's name. A failing action does not stop the next one.
* udevmon waits for the command, not for what it starts in the
  background: a script that starts ``keepassxc &`` and exits is done.

Named and unnamed things
------------------------

A thing that matches one of your ``[devices.*]`` is **named**, and gets
every action of its device and of its tags. A thing that only a tag rule
selects is **unnamed**: the properties the rule looks at were chosen by
whoever made the hardware, so it gets only the actions with
``allow_unnamed = true``. Keep those harmless (notifications, logging),
and don't let them use values the device supplies, such as its label;
``check`` warns when they do. ``{device}`` and device variables do not
exist for an unnamed thing. A USB stick is two things, its USB device and
its filesystem, and each is named or unnamed on its own.

Variables
---------

``{var_NAME}`` is the value ``NAME`` of the device the action runs for,
from its ``vars``; failing that, from the ``vars`` of the tag the action
runs through (for a ``device`` action, of the device's tags in the order
it lists them). A device that lacks the value is skipped with an error,
never run with an empty one. ``check`` warns about every device an action
can reach that lacks a variable it uses, and rejects a variable no device
or tag defines. When a thing matches several devices, an action
uses the values of the first one: of those it lists, or of all of them if it is
for a tag.

State between events
--------------------

Every plug of a USB device and every mount of a filesystem has an
``instance``, the same in all its events, and a private folder,
``{state_dir}`` (``$XDG_RUNTIME_DIR/udevmon/state/INSTANCE``, mode 0700),
where a ``connected`` script can leave notes for the ``disconnected`` one.
The folder exists before the first action runs and is removed after the
actions of the last event (``disconnected``; ``unmounted``, or ``removed``
after a pull). Everything under ``state/`` is wiped when the daemon starts
and stops. Give the connect and disconnect actions the same ``lock`` so
that they cannot overlap.

Drop-in files
-------------

Every ``config.d/*.toml`` next to the main file is read too, after it, in
the order of the file names (with ``--config my.toml``, the folder is
``my.d``). Files starting with a dot or not ending in ``.toml`` are
skipped. A drop-in has the same tables, and its devices, tags and actions
join the others: an action in one file may use a device of another.

* A drop-in's ``[daemon]`` may only have ``script_dir``, which then applies
  to that file's own actions: searched first for them, and for no one
  else's.
* A device, declared tag or action defined in two files is an error that
  names both.
* Between programs, use ``order``, not file names, to say which actions run
  first.
* A program that writes a drop-in should begin it with ``# udevmon: managed
  by NAME`` (``udevmon files own FILE NAME`` writes it). ``check`` then
  names the owner, and the GUI shows the file's entries without changing
  them.
* ``devices add``, ``tags add`` and ``actions add`` write to the main file,
  or with ``--file NAME`` to ``config.d/NAME.toml``. Other editing commands
  change an entry where it is defined.

The same ownership rule applies to every drop-in and to the ``config.d``
folder.

What ``check`` reports
----------------------

Errors (the file is not loaded): invalid TOML or not UTF-8; a setting of
the wrong type, such as ``max_workers = 2.9``; an unknown key; a bad name;
a duplicate; a device without ``match``; an action with both or neither of
``device`` and ``tag``, an unknown device, a bad event, an empty ``run``,
an out-of-range number, ``detach`` with a timeout or retries,
``allow_unnamed`` on a device action, or a placeholder one of its events
does not have; a rule on a property that changes from plug to plug.

Warnings and notes (the file loads): weak matches; a program that cannot be
found; a missing ``script_dir`` folder; a tag no device carries and no rule
selects; a device that lacks a variable an action uses; an
``allow_unnamed`` action that uses values the device supplies; an
``exclude_tags`` entry with nothing to do; two devices where one's match
contains the other's; a lock used by one action; matches on ``port_path``;
switched-off devices and actions; and the ``allow_unnamed`` choices worth
making on purpose.
