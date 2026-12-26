The graphical interface
=======================

``udevmon gui`` opens a window for the everyday work: naming the things you
plug in, saying what should run for them, and keeping an eye on the
background service, without a terminal or the configuration file. It is a
**preview**: it covers the common tasks, and its screens may still change.

.. code-block:: text

   udevmon gui                  open it
   udevmon gui install          put it in the applications menu
   udevmon gui uninstall        take it out again

It needs GTK 3 and its introspection data (``gir1.2-gtk-3.0`` on Debian and
Ubuntu, ``gtk3`` on most other distributions) and a graphical session;
without them it says what to install and exits. Opening it a second time
brings the open window to the front.

Getting started
---------------

1. Open **Background service** and press **Start udevmon**, with *Start
   automatically when I log in* ticked. Nothing runs for your devices until
   the service does; the window itself can be closed at any time.
2. Plug in a USB stick or drive. It appears on **Plugged in now** (and on
   the Overview, under *New hardware*). Press **Name it…**.
3. Give it a name and choose how to recognise it. Then say what should run:
   the action editor opens straight away, filled in for the new device.
4. Press **Test now** in the editor to run it on the device that is
   plugged in, or unplug it and plug it in again.

The screens
-----------

Overview
   Whether udevmon is running, with **Pause actions…** (for a time, or
   until you resume) and **Resume now**; the last result of each action, live (click a
   failed one to see its output); things plugged in that have no name yet;
   and how many errors, warnings and notes ``udevmon check`` has.

Plugged in now
   What is connected, as a tree of what is plugged in where: each device
   under the hub it is plugged into, each USB stick or drive with the
   filesystems on it. Select a thing to see its details beside the tree:
   vendor, model, serial number, USB port and so on (a filesystem's label,
   type and UUID), each with a button to copy it; how well it can be
   recognised; and what runs for it. *Every property* lists all of them.
   System disks and USB hubs are hidden unless you tick *Show system
   disks* or *Show USB hubs*; a hub with something plugged into it stays,
   greyed. It works whether or not the service runs.

   **Name it…** (in the details of a thing that has no name) asks for a name, a description and tags, and how to
   recognise the thing:

   * *only this one* (by its serial number): the strongest;
   * *any of this model in this port*;
   * *any that looks like it* (by model or label alone): it asks you to
     confirm, since another device could match.

   A stick and each of its filesystems get their own names, because
   actions that work with files (``mounted``) belong to the filesystem and
   actions that work with the device (``connected``) to the stick. The
   dialog says which actions would then run.

Devices and tags
   Your devices, with how strongly each is recognised, its tags and its
   actions. A device can be renamed, described, tagged, switched off or
   removed. *Everything* runs all its actions; *Only through tags* runs
   only the actions given to its tags; *Nothing* switches it off. While it
   is plugged in you can also change how it is recognised.

   A tag groups devices so that one action serves them all. A tag can also
   have a rule (``key = value`` lines, such as ``vendor = SanDisk``) so that
   matching things belong to it without being named one by one.

Actions and the action editor
   Each action reads as a sentence: *When* **backup-disk** *is*
   **mounted**, *run* **rsync …**. The editor chooses the devices or tags
   (*any* or *all* of several tags), the events, and the command:

   * *a program* and its words, one per line;
   * *a shell command*, typed as you would in a terminal.

   **Insert a value** adds values such as ``{mountpoint}``, ``{label}`` or
   your own variables. Below it the editor shows the command as it would
   run for a device that is plugged in.

   In a shell command the values are passed to the shell as separate
   arguments, never pasted into the text, so a drive whose label is
   ``x; rm -rf ~`` cannot run code. Where the shell would not use a value
   (inside single quotes, for example) the editor refuses it and says why.

   **Test now** asks the service to run the device's saved actions for the
   action's (first) event, as if it had just happened: all of them for that
   event, not only this one, so save your changes first. Time limits, retries, locks, order,
   running in the background, the starting folder and the environment are
   under **Advanced**.

Problems
   What ``udevmon check`` reports: errors (the configuration does not load,
   and nothing can be edited until it is fixed), warnings and notes, each
   with the device, tag or action it is about.

Background service
   Start, stop and remove, start at login, and the entry in the applications menu.
   **Restart** appears when the service still runs an older udevmon than
   the window, as after an update. It also shows whether the computer has
   what udevmon uses: a systemd user session, udisks2 for drives, and
   desktop notifications.

Help and fonts
--------------

The **Help** menu (the question mark) has this page (also F1), what is new
in each version, and the place to report a problem. **About udevmon**
shows the version, and says so when the service runs a different one.

The window uses your desktop's fonts. **Fonts…** in the main menu chooses
others for the text, the titles, and commands and output (family, style and
size). They apply at once and are kept in ``~/.config/udevmon/gui.ini``;
**Use the desktop’s fonts** goes back.

How it changes your configuration
---------------------------------

Everything the window saves goes through the same editing commands as the
command line (``udevmon devices add``, ``actions set`` and the others), run
together as one ``udevmon apply``. So it keeps your comments and layout,
checks the result before writing, keeps a ``.bak`` copy, and tells the
service to reload. If a file changed since the window read it (because you
edited it, say), it refuses to save over it and reads it again.

Drop-in files in ``config.d`` whose first line names another program as
their owner (``# udevmon: managed by NAME``) are shown but never changed:
that program keeps them up to date.

The window watches the hardware itself, follows the service live, and reads
the configuration again whenever a file changes. Closing it stops nothing.

Not in the window yet
---------------------

``[daemon]`` settings, variables of devices and tags, excluding a device
from a tag's rule, and creating drop-in files still need the command line
or the file; :doc:`usage` and :doc:`configuration` describe them. There
is no tray icon, and the window is in English only for now.
