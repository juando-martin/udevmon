# udevmon — Specifications

Run user-defined actions when USB devices are connected/disconnected or when
removable filesystems are mounted/unmounted, configured entirely by an
unprivileged user.

## 1. Goals

- Detect USB connect/disconnect and filesystem mount/unmount **without root**.
- Let the user give a USB device or filesystem a **name** (a *device*) by running
  the tool in a *scan mode*, then attach *actions* to that name.
- Let one action apply to **several devices**: by listing them, by **tags** set
  on devices, or by **tag rules** that select things by their properties.
- Match devices on **stable identifiers** (serial number, filesystem UUID,
  partition UUID) whenever available; clearly flag weaker matches.
- Keep autorun safe: actions run for hardware the user has not named only when
  the action explicitly allows it (§5.5).
- Run continuously with negligible resource use (event-driven, no polling).
- Configuration is a hand-editable **TOML** file, plus a **CLI** for common edits.
- Leave room to extend to other event sources and device types, and to add a
  TUI/GUI later.

## 2. Non-goals (v1)

- No TUI; a GUI is being built (§14).
- No root component, no udev rules installed (optional later, see §12).
- No public protocol for other clients yet: the control socket (§8.9) is a
  draft, used by the CLI and the GUI (a preview).
- No Bluetooth / network / display sources yet (extension points exist, see §11).
- No backwards compatibility with earlier config spellings while the tool is
  preliminary; format changes are made in place.

## 3. Platform and dependencies

- Linux, Python >= 3.10. TOML is read with the standard library's `tomllib`
  (3.11+) or, on 3.10, the `tomli` package (same API).
- `tomlkit` >= 0.11.4, only for the commands that change an existing device, tag or
  action (`devices remove|tag|untag`, `tags remove`, `actions remove`). It reads
  and writes TOML keeping comments and layout. It is imported when such a command
  runs, so the daemon, `check`, `explain` and the `add` commands do not need it; a
  missing `tomlkit` gives a message saying to install it. Older releases (0.9.2,
  the one in Ubuntu 22.04's apt) leave artifacts (a stray `[devices]` header, a
  repeated comment), and the whole test suite passes from 0.11.4 up.
- `pyudev` — udev netlink monitor (readable by unprivileged users).
- PyGObject (`gi`: `GLib`, `Gio`) — main loop and D-Bus client for
  `org.freedesktop.UDisks2` on the system bus. No extra D-Bus library.
- `udisks2` running (already true on automounting desktops).
- Tests use only `unittest`.

## 4. Architecture

```
 ┌────────────┐
 │ UdevSource │──┐
 └────────────┘  │    ┌───────────────┐    ┌──────────────┐
                 ├───▶│ Engine        │───▶│ ActionRunner │
 ┌────────────┐  │    │ resolve, gate │    │ threads,     │
 │UdisksSource│──┘    │ debounce      │    │ subprocess   │
 └────────────┘       └───────────────┘    └──────────────┘
                              ▲
                       Config (TOML)
```

Sources emit `Event(kind, endpoint)`; the engine resolves, gates and debounces
them, and the runner executes the selected actions.

- One GLib main loop drives every source. Nothing polls.
- A **source** turns raw system notifications into normalized `Event`s.
- The **engine** resolves each event's endpoint to the named devices and tags it
  belongs to (§5.5), selects the actions that apply, debounces, and hands them to
  the runner.
- The same sources feed `scan`, `present` and the daemon; when the daemon runs,
  `scan` takes its events from it instead (§8.1).
- The daemon numbers each event and also sends it to the control socket's
  subscribers (§8.9).
- The **runner** runs each event's jobs in a thread of its own, with locks,
  retries and at most `max_workers` commands at once (§7.3).

### 4.1 Data model

`Endpoint`: a USB device or filesystem as observed by a source (not to be
confused with a user-named *device* in the config): `source`
(`"udev"`/`"udisks"`), `key` (stable id while present: sysfs path or udisks
object path), `props` (`dict[str, str]`).

`Event`: `kind`, `endpoint`, `time`.

Event kinds (extensible registry):

| kind           | source | meaning                                           |
|----------------|--------|---------------------------------------------------|
| `connected`    | udev   | a matching udev device was added                  |
| `disconnected` | udev   | it was removed (props come from a cache)          |
| `mounted`      | udisks | a filesystem gained a mount point                 |
| `unmounted`    | udisks | it lost its mount point, or its device vanished   |
| `removed`      | udisks | a mounted filesystem vanished without an unmount  |
| `startup`      | both   | the thing was already present when the daemon started |
| `shutdown`     | both   | the thing is still present when the daemon exits  |

Removal events carry the properties cached when the thing appeared, so
serial/UUID matching works on unplug.

`startup` and `shutdown` are the "already there" counterparts: once the sources
are attached, the daemon emits one `startup` event per present USB device and
filesystem (mounted or not, system ones included); on `SIGTERM`/`SIGINT` it emits
one `shutdown` event per thing still present, then waits for those actions to
finish before exiting. They are ordinary kinds, so `on = ["startup", "connected"]`
means "whenever this thing becomes known to me". Placeholders for these kinds are
the union of USB and filesystem keys; a missing one (e.g. `{mountpoint}` for an
unmounted filesystem) skips that action. `shutdown` actions do **not** run if the
daemon is killed (`SIGKILL`), crashes, or the machine loses power.

**Surprise removal.** udisks reports a clean unmount as a change of the filesystem's
mount points, and a vanished device as the removal of its interfaces. The tracker
keeps them apart: a clean unmount fires `unmounted` with `surprise = "0"`; a
filesystem that disappears while mounted fires `unmounted` (as before, so actions
written for it keep working) and then `removed`, both with `surprise = "1"` and the
properties the filesystem had (including `mountpoint`). Nothing fires for a
filesystem that was not mounted, nor a second time. The USB device's own
`disconnected` comes separately from udev, in either order, and says whether
it was a surprise too: when a filesystem is mounted, the udisks tracker finds
the USB device its block device sits on by walking the block device's sysfs
ancestors up to the `usb`/`usb_device` one (`udisks.usb_parent`, recorded then,
since sysfs is gone after a pull). The daemon gives `disconnected` `surprise =
"1"` when a filesystem on that USB device is still mounted, or vanished while
mounted within `SURPRISE_WINDOW` (5 s) before (udisks reported first), else
`"0"` (`UdisksTracker.surprise_for`). A device with no USB parent (an internal
disk) is never linked; serials are not compared, so a device without one
works too.

### 4.2 Normalized properties

Match keys and placeholders use these names.

USB devices (udev, `usb/usb_device`):

- `vendor_id`, `product_id` — `ID_VENDOR_ID`, `ID_MODEL_ID` (lowercase hex)
- `serial` — `ID_SERIAL_SHORT`
- `vendor`, `model` — `ID_VENDOR_FROM_DATABASE`/`ID_VENDOR`, `ID_MODEL_FROM_DATABASE`/`ID_MODEL`
- `port_path` — sysfs device name, e.g. `2-1.3` (physical port)
- `devnode`, `syspath`, `subsystem`, `devtype` — as reported
- `surprise` — on `disconnected` only: `"1"` when a filesystem on it was still
  mounted (or vanished while mounted just before), `"0"` otherwise (§4.1)
- `udev_<prop>` — every raw udev property, lowercased (e.g. `udev_id_input_keyboard`) — an escape hatch for device classes with no normalized keys. As a placeholder
`{udev_<prop>}` is accepted for every event (whether the thing has it is known only at
run time: a missing one skips the action, like any unavailable placeholder); it is
hardware-supplied, so it is not trusted for the `allow_unnamed` warning (§6.2)

Filesystems (udisks):

- `fs_uuid`, `fs_label`, `fs_type` — `Block.IdUUID/IdLabel/IdType`
- `part_uuid` — `Partition.UUID` (GPT)
- `devnode` — `Block.Device`
- `mountpoint` — first entry of `Filesystem.MountPoints` (mount/unmount/removed events)
- `surprise` — `"1"` when the filesystem vanished while mounted, `"0"` after a clean
  unmount; only on `unmounted` and `removed` events (and, for the USB device, on
  `disconnected`)
- `drive_vendor`, `drive_model`, `drive_serial` — `Drive` of the block device
- `instance` — one value per mount (`fs-<start>-<n>`, new for each mount, kept from
  `mounted` or `startup` to `unmounted`/`removed`/`shutdown`)

USB devices (and other udev devices) also have `instance` (`<subsystem>-<usec>` from
`USEC_INITIALIZED`, else `<subsystem>-<hash of syspath>-<n>`), fixed by the source at
first sight and carried by the later `disconnected` (§7.5).

Added by the engine for actions (not present on the endpoint, so not matchable):

- `event` — the event kind
- `device` — name of the named device that applies; **absent** when the thing is unnamed
- `tag` — for tag-targeted actions, the first of the action's tags the thing has

**Volatile keys** change from plug to plug or event to event and are rejected in
tag rules (§5.4): `mountpoint`, `devnode`, `syspath`, `event`, `device`, `tag`,
`surprise`, `instance`, and the raw properties `udev_devname`, `udev_devpath`, `udev_busnum`,
`udev_devnum`, `udev_seqnum`, `udev_usec_initialized`.

## 5. Devices, tags and matching

Three concepts, plus the actions that use them:

- **device** — a name plus a `match` table identifying one thing you know
  (a USB device or a filesystem). Naming a thing means the user vouches for it.
- **tag** — a label for a set of things: those whose devices carry it explicitly
  (`tags = [...]` on the device) and those selected by a **rule** (`[tags.X]`
  with a `match`).
- **action** — targets devices (`device`) or tags (`tag`).

### 5.1 Device matching

A device's `match` is a table of `key = "value"` pairs. An endpoint matches the
device when **every** pair equals the corresponding endpoint property
(case-insensitive). A missing property never matches. Device matches are exact
values only (no lists or wildcards; a `*` or `?` is an ordinary character there and
`check` warns about it): a device identifies one thing.

### 5.2 Match strength

Reported by `scan`, `present`, `devices list` and warned about on creation:

- **strong** — includes an identity-grade key: `serial`, `fs_uuid`,
  `part_uuid`, `drive_serial`, and the serial is not suspicious.
- **medium** — model plus physical location: `vendor_id` + `product_id` +
  `port_path`. Matches any such device in that port.
- **weak** — anything else (e.g. only `vendor_id`+`product_id`, or a label).
  Matches every device of that model / any filesystem with that label.

A serial is *suspicious* (downgraded to weak) when it is empty, all one
repeated character, or a well-known placeholder (`0123456789ABCDEF`,
`1234567890`, …). Cheap sticks often share such serials.

### 5.3 Default keys chosen by scan

- USB: `vendor_id`, `product_id`, `serial` if a good serial exists (a placeholder
  serial does not count). Otherwise nothing identifies the unit and **nothing is
  pre-selected**: `scan` offers the choices of §5.3.1 and the user picks one.
- Filesystem: `fs_uuid`; else `part_uuid`; else `drive_serial`+`fs_label`;
  else `fs_label` (weak, flagged).

#### 5.3.1 USB devices without a serial number

`matching.lacks_identity()` is true for a USB device with no serial, or only a
placeholder one (§5.2). For it `scan`, when naming, prints that nothing identifies the
particular unit and offers, without a default:

1. *this model, in this port only*: `vendor_id`, `product_id`, `port_path`
   (offered only when `port_path` is known);
2. *this model, in any port*: `vendor_id`, `product_id`.

Or a typed list of properties. Enter alone skips. The result is medium (1) or weak (2), so
the usual "Save anyway? [y/N]" follows. The event line printed while scanning says there
is no serial number instead of suggesting keys. `present` and the scan list label such
a device `[medium: no serial, matches the port]` (`matching.level_label()`): the level
alone would suggest an identity that a port does not give.

The user can override the keys interactively.

### 5.4 Tags

**Explicit tags** are listed on a device: `tags = ["backup", "usb-storage"]`. They
need no declaration.

**Rule tags** are declared as `[tags.NAME]` with a `match` table. A value is a
string (equals, case-insensitive) or a non-empty list of strings (equals any).
All pairs must match. Rules are evaluated against the endpoint's properties at
event time, so a rule can use any stable key, including ones the device's own
`match` does not mention. Volatile keys (§4.2) are rejected. A `[tags.NAME]`
without `match` only carries a `description`.

**Wildcards.** In a rule (only), `*` matches any run of characters (including none)
and `?` exactly one; the whole value must match, case-insensitively, and every other
character is literal. A value may be a list mixing patterns and plain values.

A rule's strength is computed as in §5.2, except that a key with a list value or a
wildcard pattern never counts as identity-grade or as location (either can match
many things).

Tag names use the device-name character set and live in their own namespace
(a tag and a device may share a name).

**Opting out.** A device may list rule tags in `exclude_tags` (a name or a non-empty
list of names). During resolution (§5.5) a rule tag that would select the thing is
left out, and reported as *excluded*, when **any** device matching the thing lists
it. Only rule selection is affected: a tag carried explicitly by a matching device
is always kept, and a device listing the same tag in `tags` and `exclude_tags` is
an error. The device stays named. `check` notes an excluded tag that has no rule.

**All of.** An action's `tag_mode` is `"any"` (the default: one of its tags is
enough) or `"all"` (the thing needs every tag it lists, whether explicit or from a
rule). It is valid only with `tag`. `{tag}` and `UDEVMON_TAG` are then the first
tag in the list.

### 5.5 Resolution and trust

For an event on endpoint *E* the engine computes:

- **named devices** `N(E)`: every configured device whose `match` matches *E*,
  in file order;
- **tags** `T(E)`: the explicit tags of each device in `N(E)`, then every rule tag
  whose rule matches *E*, without duplicates (union).

*E* is **named** when `N(E)` is not empty, otherwise **unnamed**.

- **named, tag set explicitly**: tags: explicit tags (+ any matching rule tags). Runs: every action targeting the device or the tag.
- **named, and a rule also matches**: tags: union. Runs: same as above.
- **unnamed, a rule matches**: tags: the rule tags. Runs: only tag actions that **allow unnamed**.
- **unnamed, no rule matches**: tags: none. Runs: none.

Naming is what grants trust, so a named device is never restricted by the
allow-unnamed setting; that setting only *widens* who a tag action may run for.

Trust belongs to each endpoint, not to the physical stick: a stick shows up as a
USB device and as one or more filesystems, and naming one of those does not make
the others named. `scan` makes it easy to name several at once (§8.1).

### 5.6 `allow_unnamed`

A tag action may set `allow_unnamed`:

- `true` — may also run for unnamed things matching the tag.
- `false` — runs for named devices only (stated explicitly).
- absent — behaves as `false`; `check` prints a note for actions on rule tags
  (§6.2) so the choice is made consciously.

It is an error on actions that target `device` (only tag actions can see unnamed
things). An action allowed to run for unnamed things runs on hardware the user
has not vetted whose properties (labels, model strings, serials) are chosen by
whoever built it; such actions should be limited to harmless commands
(notifications, logging), never read or execute the thing's contents, and treat
the `UDEVMON_*` environment as untrusted. `startup` and `shutdown` follow the same
rules, so an allowed action on a broad rule fires once for every present matching
thing, including system filesystems.

### 5.7 Device status and disabled actions

A device has a **status**: `active` (the default), `disabled` or `ignored`. In the
file it is the `status` key of the device: absent, `""` or `"active"` mean active;
any other value than `"disabled"` and `"ignored"` is an error. An action has
`enabled` (a boolean, default `true`).

- A thing that matches a device is *named* whatever that device's status, so a
  disabled or ignored device never makes it unnamed (which would let it run
  `allow_unnamed` actions, §5.6).
- **disabled:** the actions that list this device in `device` do not run for it.
  Actions that reach it through a tag (explicit or by rule) run as for any named
  device.
- **ignored:** nothing runs. If a thing matches several devices and *any* is ignored,
  nothing runs for it (an ignore cannot be overridden by another definition).
  `disabled` never conflicts across devices: it only turns off that device's own
  actions, and another matching device's actions carry on.
- **`enabled = false`:** the action never runs.
- `startup` and `shutdown` follow the same rules.

`check` lists what is switched off (notes, §6.2). `explain` marks `[disabled]` /
`[ignored]` in the device list, prints `ignored (NAME): nothing runs for this thing`,
and reports an action that would have applied as skipped, with the reason
(`the action is disabled`, `device 'X' is disabled`); actions that would not have
applied anyway are not mentioned.

### 5.8 Variables

A device may have `vars`, a table of `name = "value"` (names: lowercase letters,
digits and `_`, not starting with a digit; integer values become text). A command
may use `{var_NAME}`, and the environment gets `UDEVMON_VAR_NAME`, with the values of
the device the job runs for: the listed device that applies for a `device` action,
the first matching named device for a `tag` action.

A declared tag may have `vars` too, defaults that a device's own override
(`config.variables_for`): a `tag` action gets the defaults of the tag it runs
through (`Job.tag`), a `device` action those of the device's explicit `tags` in
the order listed (the first that sets a name wins; rule tags give none), and then
the device's `vars` replace any of them. A thing that matches no device has only
its tag's defaults, so another `{var_NAME}` is unavailable and the action is
skipped (logged like any missing placeholder). Loading the configuration fails
when a command uses `{var_NAME}` and no device or tag defines `NAME`; `check`
warns for each device the action can reach (its own devices, or the devices that
carry its tags explicitly) that lacks it after the defaults, for an
`allow_unnamed` action that uses a variable one of its tags does not set, and
notes a device two of whose tags set one variable differently (when the device
does not set it itself). Variables are written
by the user, so they are counted as trusted placeholders for that warning (§6.2).

## 6. Configuration

Path: `$XDG_CONFIG_HOME/udevmon/config.toml` (default `~/.config/udevmon/`),
overridable with `--config`. Unknown keys are errors (catches typos).

```toml
[daemon]                      # all optional
debounce = 1.0                # ignore repeats within N seconds
udev_filters = ["usb/usb_device"]   # "subsystem" or "subsystem/devtype"
max_workers = 4
script_dir = ["~/.local/udev/scripts"]   # bare command names (§7.1)

[devices.backup-disk]
description = "Weekly backup drive"
match = { fs_uuid = "3F2A-91BC" }
tags = ["backup", "storage"]           # explicit tags (optional)
# status = "disabled"   # or "ignored"; absent = active (§5.7)
# exclude_tags = ["storage"]   # opt out of a rule tag (§5.4)
# vars = { dest = "/srv/backups" }   # {var_dest} in commands (§5.8)

[devices.yubikey]
match = { vendor_id = "1050", product_id = "0407", serial = "A1B2C3D4E5" }

[devices.card-reader]
match = { vendor_id = "2ce3", product_id = "9563", port_path = "3-3" }

[tags.storage]                         # rule tag: selected by properties
description = "Filesystems I care about"
match = { fs_type = ["ext4", "exfat"] }    # list = any of
# match = { fs_label = "BACKUP*" }   # * and ? are wildcards (§5.4)

[[actions]]                            # one device
name = "run-backup"                    # optional; generated if missing
device = "backup-disk"                 # a name, or a list of names
on = ["mounted"]                       # string or list
run = ["~/bin/backup.sh", "{mountpoint}"]   # argv list or shlex string
timeout = 300                          # seconds, default 60

[[actions]]                            # several devices
device = ["yubikey", "card-reader"]
on = ["connected", "disconnected"]
run = ["notify-send", "{device} {event}"]

[[actions]]                            # a tag, including unnamed things
tag = "storage"                        # a name, or a list (any of)
on = ["mounted"]
allow_unnamed = true
run = ["notify-send", "Drive mounted ({tag})"]

[[actions]]                            # a tag, named devices only
tag = "backup"
on = ["mounted"]
allow_unnamed = false
run = ["~/bin/backup.sh", "{mountpoint}", "{device}"]
```

Rules:

- Names (devices, tags, actions) match `[A-Za-z0-9_.-]+` (a name with a dot is
  written quoted in a header); device, tag and action
  names are each unique within their kind.
- An action has **exactly one** of `device` or `tag`, each a name or a non-empty
  list of names. `device` values must be existing devices. `on` values must be
  known kinds.
- `run` is **never passed through a shell**. Use `["sh", "-c", "…"]` explicitly
  if a shell is wanted. A leading `~` in each argument is expanded.
- Placeholders are `{lower_snake_name}`; `{{`/`}}` produce literal braces. Any other
  brace use is left untouched, so shell text such as `${1:-x}`, `${HOME}` or
  `awk '{print $1}'` needs no escaping. At run time, an action whose placeholder
  is missing is **skipped with an error**, never run with an empty value
  (protects against e.g. `rm {mountpoint}/x`).
- `{device}` is the named device that applies (§7); it does not exist for
  unnamed things, so such an action run for one is skipped. `{tag}` exists only for
  tag actions.
- Actions run with environment `UDEVMON_EVENT`, `UDEVMON_DEVICE` (when named),
  `UDEVMON_TAG` (tag actions), and `UDEVMON_<KEY>` for every property, then
  the action's own `env` (a table of `NAME = "value"`; names
  `[A-Za-z_][A-Za-z0-9_]*`, `UDEVMON_*` refused; values with placeholders
  filled in), cwd = the action's `cwd` (placeholders and `~` expanded,
  relative to `$HOME`) or `$HOME`, stdin = `/dev/null`. Placeholders in
  `env` and `cwd` are checked like the command's (`Action.templates`); one
  unavailable at run time skips the action, and a `cwd` that does not exist
  is a failure to start. `UDEVMON_SCRIPT_DIR` is the folder of the expanded
  `run[0]` when it contains a `/` (after `script_dir` resolution; `~`
  expanded, relative to the starting folder), the folder as given, symlinks
  not resolved; unset for a bare name left to `PATH`.
- The graphical session's variables (`DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`,
  `DBUS_SESSION_BUS_ADDRESS`, `XDG_SESSION_TYPE`, `XDG_CURRENT_DESKTOP`,
  `XDG_SESSION_DESKTOP`, `DESKTOP_SESSION`) are looked up for every action
  (`udevmon/session.py`), because a systemd user service gets the manager's
  environment as it was when it started, which may be before the desktop
  imported them, and some desktops never import them. Under the service
  (`INVOCATION_ID` set), or with no display of its own: first the user
  manager's environment now (`systemctl --user show-environment`), whose
  values replace the daemon's under the service; if that has no
  `DISPLAY`/`WAYLAND_DISPLAY`, the variables of the newest process of the
  same user that has one (`/proc/<pid>/environ`), a process of a graphical
  logind session of the user (matched on `XDG_SESSION_ID`) before any other.
  If there is still none but logind lists a graphical session (`Type` x11,
  wayland or mir, `State` active or online), the action waits for one, polling
  both every 0.5 s for up to 30 s (the service starts with the user manager,
  before the desktop has a display); then an X11 session's logind `Display`
  is used alone, when logind has one (GDM on Ubuntu 22.04 leaves it empty, so
  there the processes are the only fallback). From a terminal with a display nothing is looked up. The display in use is logged when it changes;
  none found is a warning.
- Because actions execute commands, the daemon **refuses to load** a config
  that is not owned by the user or is group/world-writable.
- The CLI edits the file so that comments and formatting elsewhere are preserved,
  however it was written by hand. New entries (`devices add`, `tags add`,
  `actions add`) are appended as text in the CLI's own style. Changes to existing
  entries (remove, tag, untag) are made with `tomlkit`, which finds a table by its
  parsed name, so it does not matter how the header is spelled (indented, spaces
  inside the brackets, quoted key, trailing comment), whether a device is an inline
  table or a sub-table (`[devices.x.match]`), or whether an array or string spans
  several lines. An array is edited in place, keeping its layout; when no tags are
  left the `tags` key is removed (never an emptied array).
- **`devices set`** replaces the match of a device (an inline table is replaced in
  place, keeping a comment after it; a `[devices.x.match]` sub-table is emptied and
  refilled) and sets or, for an empty text, removes `description`.
- **Renames** (`devices|tags|actions rename OLD NEW`) need care because `tomlkit`
  cannot rename a key in place (popping and re-adding a table moves it to the end).
  So references are changed through `tomlkit` (each `device` or `tag` value of an
  action, whether a string or an array item; the `tags` of each device; an action's
  `name`), which keeps comments and layout, and the table headers (`[devices.OLD]`
  and its sub-tables, or `[tags.OLD]`) are renamed in place by one anchored
  substitution that accepts indentation, spaces, either kind of quotes and a
  comment. The new name is written quoted if it contains a dot. The result must
  equal the original parsed config with only that name changed **and in the same
  order**, or nothing is written; this also catches a header-like line inside a
  multi-line string. A device written with dotted keys (no header of its own), and an
  action without an explicit `name`, are refused with a reason. The new name must be
  valid (§6) and unused in its kind (for tags, undeclared tags count). The report lists
  what was updated, made-up action names that changed (they follow the target), and
  the remaining lines that mention the old name (comments, descriptions, commands),
  which are never edited.
- Every edit is written only if the result re-parses with the strict reader and
  does what was asked; otherwise the file is left byte for byte as it was. A
  `config.toml.bak` is written before each edit. Line endings (LF or CRLF) and a
  missing final newline are preserved. A comment above a removed block stays. A
  symlinked file is edited where it points (the link stays; the `.bak` goes beside
  the real file), and a file keeps its mode. The new text goes to a temporary file
  with a unique name beside it, renamed over it.

### 6.0 Drop-in files

- Besides the main file `M` (`config.toml`, or `--config NAME.toml`), the files
  `M.d/*.toml` (`config.d/`) are read after it, sorted by file name (byte order).
  Only regular files named `NAME.toml` with `NAME` starting with a letter, digit
  or `_` are read (no hidden files, no `.bak`/`.tmp`). `config.load()` reads them
  all; a missing main file with drop-ins is fine (`must_exist` then holds).
- A drop-in has the main file's schema, but its `[daemon]` may only have
  `script_dir` (anything else is an error): it becomes the `script_dir` of that
  file's own actions (`Action.script_dir`, §7.1). The
  `devices`, `tags` and `actions` of all files are merged before validation, so
  references cross files. A device, declared tag or explicitly named action
  defined in two files is an error naming both; errors inside a drop-in are
  prefixed with its label (`config.d/NAME.toml: ...`, and an action's number is
  its position in that file). With only the main file every message is as before.
- Actions keep file order across files: the main file's, then each drop-in's
  (`order`, §7 step 3, sorts first; one file order cannot nest one tool's setup
  and teardown around another's, `order` can). A
  made-up action name (`TARGET-N`) uses its position `N` in that combined list.
- Each file, and the folder when a drop-in exists, passes the ownership and
  permission check (§6).
- **Owner.** A file whose first line is `# udevmon: managed by NAME` (a
  comment, so the schema is unchanged; spaces and case are free) belongs to
  the program `NAME` (`config.file_owner`); any other file is the user's own.
  `check` prints it next to the file, and `check --json` gives it as `owner`
  (None for the user's files) in `files`. Nothing is refused because of it:
  the owner edits its file with the CLI as anyone would. The GUI shows such a
  file's entries read-only (§14.4). `files own FILE OWNER` writes the line
  (replacing an owner line already there, or creating the drop-in with only
  it), so a program sets it as a step of its `apply` without writing
  udevmon's files itself; feature `dropin-owner`. `OWNER` uses the name
  characters (letters, digits, `_ . -`); the main file cannot have an owner.
  `files disown FILE` removes the line. Both write nothing when the file
  already says so, and the editing commands keep the line.
- `Config.sources` maps (`device` | `tag` | `action`, name) to the file defining
  it; `Config.files` lists the files read. `check` prints them with their counts
  when there are drop-ins; `devices|tags|actions list` add `[config.d/NAME.toml]`,
  `devices|tags show` a `file:` line and `explain` `from config.d/NAME.toml` for
  drop-in entries only.
- Editing (§6): `devices|tags|actions add` write to the main file, or with
  `--file DROPIN` (`NAME`, `NAME.toml`, `config.d/NAME.toml` or its full path;
  nothing else) to that drop-in, created with mode 0600. Every other edit is made
  in the file that defines the entry; `devices disable` and the like may edit
  several files at once. A rename changes the references in every file and the
  header in the defining one. An edit is checked against the whole configuration, and every
  file it wrote is rolled back on failure; a file that cannot be put back is named in
  the error, with its `.bak`. Each edited file gets its own `.bak`.

### 6.1 Errors

`check` reports these and exits 1; the daemon refuses to start with them, and on
reload keeps the previous configuration:

- unknown keys; wrong types; invalid names; duplicate names;
- an action with both or neither of `device`/`tag`; a `device` that does not exist;
- `allow_unnamed` on an action that targets `device`;
- a tag rule with an empty list, a non-string value, or a volatile key;
- a placeholder unavailable for the action's event kinds (`{mountpoint}` on
  `connected`; `{tag}` on a `device` action);
- an invalid `timeout`, a `detach` that is not a boolean, or a `timeout` together with
  `detach = true` (§7.2); a `lock` that is not a name (§7.3); `retries` that is not a
whole number of 0 or more, `order` that is not a whole number, `retry_delay` that
is not a number above 0, `retry_backoff` that is not a number of 1 or more, or any
of the three with `detach` (§7.4);
- a device `status` other than `"disabled"`, `"ignored"`, `"active"` or `""`, or a
  non-boolean `enabled` (§5.7);
- `exclude_tags` that is not a name or a non-empty list of names, or that lists a tag
  also in the device's `tags` (§5.4);
- `tag_mode` other than `"any"` or `"all"`, or on an action that targets `device`
  (§5.4);
- `vars` that is not a table, a variable name that is not lowercase letters, digits
  and `_` (not starting with a digit), or a non-text value; a `{var_NAME}` that no
  device defines (§5.8).

### 6.2 Warnings and notes

Warnings are printed by `check` and logged at daemon start and reload; notes are
printed by `check` only. Neither changes the exit status.

- warning: a device with a weak match (as today);
- warning: an action's tag that no device carries and that has no rule (never runs);
- warning: an `allow_unnamed = true` action that uses `{device}` (skipped for
  unnamed things);
- warning: an `allow_unnamed = true` action that uses placeholders derived from
  hardware-supplied values (anything other than `event`, `tag`, `devnode`,
  `syspath`, `port_path`, `subsystem`, `devtype`, `surprise`);
- warning: a `script_dir` entry that is not a folder, and (with `script_dir` set) an
  action whose bare command name is in none of the folders nor the standard system
  paths (computed by `config.command_problems()`, like the next one). An entry that
  does not exist while another entry is a folder is only a note
  (`config.command_notes()`, logged at the normal level by the daemon);
- warning: a device `match` that uses a volatile key;
- warning: a device `match` value containing `*` or `?` (literal there; wildcards
  work in tag rules only, §5.4);
- warning: an action that uses `{var_NAME}` for a device it can reach (a listed
  device, or one carrying its tag explicitly) that does not define `NAME`;
- warning: an `allow_unnamed = true` action that uses a variable (skipped for
  unnamed things, §5.8);
- warning: an action whose program cannot be run (`run[0]`, with `~` expanded, is not
  found in `PATH`, does not exist, or is not an executable file; skipped when it
  contains a placeholder). This depends on the environment, so it is computed
  by `config.command_problems()` and not stored in `Config.warnings`: `check`
  uses the shell's `PATH`, the daemon logs it at start and on reload with its own;
- note: an action on a tag with a rule (any of its tags) where `allow_unnamed` is absent — "runs only
  for named devices in tag X; set `allow_unnamed` to choose";
- note: an `allow_unnamed = true` action on a tag whose rule is not strong — "any
  hardware presenting these properties can trigger it";
- note: a tag carried by devices but used by no action;
- note: a device `match` or a tag rule that uses `port_path` (it only matches in that
  USB port, and any device of the same model in it matches);
- note: `tag_mode = "all"` on an action with a single tag; a tag listed in a device's
  `exclude_tags` that has no rule, or whose rule can never match the device
  (for a key both name, no pattern of the rule matches the device's value):
  nothing to opt out of;
- note: two devices one of whose `match` contains all of the other's (or the
  same match), so a thing matching the larger one always matches both:
  `{device}` of a tag action is the one read first, and when they are in
  different files the note says the drop-in file names decide it. With the
  smaller one `ignored`, the note says nothing ever runs for the other; a
  larger one that is `ignored` (ignoring some of a broad device's things)
  gives no note;
- note: two devices whose matches use different keys but could select one
  thing (`config.could_meet`): both name only keys of one kind of thing
  (`thing_kind`: USB-only keys or raw `udev_*` ones, or filesystem-only keys;
  from `KNOWN_KEYS`), and each key they share has a value in common. Keys of
  different kinds can never meet (a USB device and a filesystem are separate
  things), so such pairs, and pairs that differ on a shared key, give no note.
  It says which keys each has, and as above which device a tag action gets, or
  that nothing runs when one is `ignored`;
- note: a `lock` name used by one action only (it then only orders that
  action's own runs), naming the closest other lock name when there is one
  (`difflib`), in case of a typo;
- note: a disabled or ignored device, a disabled action, and an action that only
  targets disabled or ignored devices (so never runs).

## 7. Daemon (`udevmon run`)

### 7.1 Finding a command (`script_dir`)

`[daemon] script_dir` is a string or a list of strings (`~` expanded), empty by default.
When it is set, a command whose `run[0]` is a bare name (no `/`, no placeholder) is
resolved at every event by `Engine.select`: the folders in order, then only
`config.SYSTEM_PATHS` (`/usr/local/sbin`, `/usr/local/bin`, `/usr/sbin`, `/usr/bin`,
`/sbin`, `/bin`); the first *executable file* wins and the job's action gets that full
path (so `explain` shows it). The daemon's `PATH` is not consulted. If nothing is
found the action is skipped with the reason `program 'x' not found in script_dir or
the standard system paths` (logged at WARNING for a real event, listed by `explain`).
When it is not set nothing changes: a bare name is left to `PATH`. Changing
`script_dir` takes a reload; scripts added afterwards need none.

A drop-in's `[daemon] script_dir` (§6.0) is set on each of its actions as
`Action.script_dir`: for those actions alone it is searched first, then the main
file's, then `SYSTEM_PATHS`, and it makes a bare name use the lookup even when the
main file has no `script_dir`. So a tool's drop-in can name its own programs by
bare name without editing `config.toml`, and cannot change what a bare name means
in another file's actions (a virtual environment's `python3`, say). `check` warns
about such a folder that is not a folder, naming its file.
`config.program_lookup` says how and where an action's program is found, for
`actions list --json`: `path` (a `/` in `run[0]`; relative to `cwd` or the home folder,
where commands start), `script_dir`, `PATH` (a bare name without any `script_dir`:
only the daemon's environment decides) or `placeholder`; with the file for the
first two, None when it is missing.

- Single instance (`flock` on `$XDG_RUNTIME_DIR/udevmon.lock`, which also
  stores the PID on the first line and the resolved config path on the second).
- Starts sources, primes caches, emits `startup` events for things already present
  (udisks ones once it attaches), then loops.
- **Pause (§8.5):** for every event, including `startup` and `shutdown`, first
  check whether automation is paused; if so, log it (debug) and stop. The start and
  the end of a pause are logged once each (info); the start-up line ends with
  `[PAUSED]` when paused.
- `SIGHUP`, or `reload` on the control socket (§8.9): re-read config; on error
  keep the old config and log (`reload` also answers with the errors). Changes to
  `udev_filters` or `max_workers` other than the daemon started with need a
  restart (logged, and `restart_needed`, on every reload until then). Warnings (§6.2) are logged again.
- The editing CLI commands, and `scan` after saving a device, ask the running
  daemon to reload (`daemon.reload_running`: the `reload` method, or `SIGHUP`
  when the socket does not answer) when its recorded config is the same file as
  theirs (compared
  after resolving symlinks; a daemon whose config is unknown, from an older lock
  file, is assumed to match). They print `Reloaded the running daemon.`
  `--no-reload` skips it. A daemon running another config is left alone.
- `SIGTERM`/`SIGINT`: emit `shutdown` events, wait for those actions (bounded by each
  action's `timeout`), stop cleanly.
- For each event, in this order:
  0. Unless automation is paused, **debounce**: an event of the same kind as the
     last event of the same endpoint (the thing, not the device it matches),
     within `debounce` seconds of it, is dropped and logged at info. Every event
     that is not dropped is recorded, whether it has actions or not, so any other
     event of the endpoint in between ends the repeat (a `mounted`, `unmounted`,
     `mounted` within a second is three events). Two endpoints matching one
     device are never repeats of each other.
  1. Resolve `N(E)` and `T(E)` (§5.5). Unnamed things with no tags stop here (debug
     log). If any device in `N(E)` is `ignored`, stop: nothing runs (§5.7).
  2. Walk the actions in file order and select those whose `on` includes the kind and
     that apply. A `enabled = false` action is skipped (with a reason, for `explain`):
     - `device` actions apply when a listed device is in `N(E)` and at least one such
       device is `active` (a `disabled` device's own actions are skipped); `{device}` is
       the first such active device in `N(E)` (config file order);
     - `tag` actions apply when one of the action's tags is in `T(E)`, and either
       *E* is named or the action has `allow_unnamed = true`. `{tag}` is the first of
       the action's tags (in the order written) that is in `T(E)`; `{device}` is the
       first device in `N(E)` (absent when unnamed).
     An action is selected at most once per event.
  3. If none is selected, stop. Otherwise sort the selected actions by `order`
     (an integer, default 50, lower first); the sort is stable, so equal ones keep
     config order (main file, then drop-ins, §6.0). Skips are sorted the same way.
  4. One job per event runs its selected actions **sequentially in that order**,
     in a thread of its own; different events run in parallel, with at most
     `max_workers` commands running at once (§7.3).
- A thing matching several named devices is logged (info): usually a config smell.
- Selected actions for unnamed things are logged at info with an "unnamed" marker;
  unnamed things skipped because no action allows them are logged at debug.
- Runner: `subprocess.Popen(argv, start_new_session=True)`, combined
  stdout/stderr logged line by line, exit status logged; on timeout the process
  group gets `SIGTERM`, then `SIGKILL` after 5 s.
- Logging to stderr (journald when run as a service). `-v` enables debug.
- `--dry-run` logs what would run without executing.
- If udisks is unavailable at start, log it and keep running with the udev
  source; the udisks source attaches when the service appears
  (`Gio.bus_watch_name`).

### 7.2 Running a command

`actions.run_action` starts the command with `Popen` (never a shell), in its own
session, with stdin closed and stdout and stderr on one pipe. A reader thread logs the
pipe line by line (`[action] line`; a line longer than 64 Ki characters in pieces)
until its last writer closes it; it outlives the
command if a program the command left running still holds the pipe, so such a
program can keep writing without a broken pipe.

- **Normal action:** the runner waits for the *process* to exit, with the action's
  `timeout`, and not for the pipe. It lets the reader catch up for at most 0.2 s, then
  logs the exit status (INFO for 0, WARNING otherwise) and returns it. On timeout the
  process group is sent SIGTERM, then SIGKILL after 5 s (or as soon as the whole group
  is gone), and the action returns None. A command waiting for a free slot (or for
  its next attempt) is not started if the daemon is stopping or automation was
  paused meanwhile.
  The timeout and the kill apply only while the command itself is running.
- **`detach = true`:** the command is started the same way and `run_action` returns
  None at once. A reaper thread logs its exit status when it ends (prefixed
  `detached`). There is no timeout, so a `timeout` key together with `detach` is an
  error (§6.1). A command that cannot start is logged as an error either way.
- The actions of one event run one after another, by `order` then file order
  (§7, step 3); a detached one
  does not hold up the next.
- Everything the actions started belongs to the daemon's service group: stopping the
  systemd service ends it, detached or not.

### 7.3 Locks

An action may name a `lock` (a name). `ActionRunner` keeps one `FifoLock` per name: a
ticket counter and a "now serving" counter under a condition variable. `submit()` is
called on the daemon's main thread, in the order events arrive, and takes one ticket
for every job that has a lock; the event's thread waits, when it reaches the job, until
its ticket is being served and serves the next one when the job has finished, however it
finished (a crash, or an exit that is not an exception, still serves it, and so do the
tickets of the rest of that event's jobs). So the jobs of one lock run one at a time, in
arrival order; jobs without a lock, and locks with other names, are not affected;
within one event the jobs still run by `order`, then file order.

- **Command slots:** `max_workers` is a counting semaphore, taken only around each
  attempt's command (`run_action`) and never while waiting for a lock or between
  retries (§7.4). A `detach`ed command holds it only while starting. So a job waiting
  for its lock holds up no other event; a burst of events makes as many threads,
  most of them idle.
- **No deadlock:** a job only waits for jobs of earlier events (or earlier in its own
  event, which run before it in the same thread); every event has its own thread, and
  nothing waits for a lock while holding a slot, so the oldest unfinished job can
  always run; tickets follow arrival order for every lock, so two locks taken in
  opposite orders by two events cannot cycle.
- **Bounded wait:** every command has a `timeout`. A `detach`ed command releases the
  lock once started; any other releases it when its process has exited (§7.2), whatever
  it left running.
- The log says (INFO) when a job had to wait. A `lock` is a name (letters, digits,
  `_ . -`); anything else is an error (§6.1).

### 7.4 Retries

`retries` (a whole number, default 0), `retry_delay` (seconds, more than 0, default 1)
and `retry_backoff` (a number, 1 or more, default 1) belong to an action.
`ActionRunner._run_with_retries` runs the command up to `retries + 1` times: after an
attempt that returns a non-zero status it waits and tries again, the first wait
`retry_delay` and each later one `retry_backoff` times the one before. `run_action` returns None for a timeout, a failure to
start, a skipped action (unavailable placeholder) and a dry run, and 0 for success, so
none of those is retried. Before each retry the runner checks that automation is not
paused, and it waits on the event that `shutdown()` sets, so a stop interrupts the wait
and ends the retrying, except for a `shutdown` event: its retries go on during the exit
pass (the service's `TimeoutStopSec=120` bounds them; `shutdown(wait=False)` still
cuts them short, and then no command not yet started starts). Every failed attempt is
logged (WARNING), and after the last one `gave up after N attempts`. Each attempt has
its own timeout; a `lock` (§7.3) is held across all of them, a command slot only while
each attempt's command runs. `retries`, `retry_delay` or `retry_backoff` with `detach`
is an error (§6.1).

### 7.4.1 Failure notifications

`notify_on_failure` (boolean, default false; an error with `detach`): when the
action's last attempt (§7.4) exits non-zero, times out or cannot start, the
runner calls `notify.action_failed`, which sends one
`org.freedesktop.Notifications.Notify` (app `udevmon`, icon `dialog-error`,
urgency critical; summary `udevmon: action NAME failed (DEVICE)`, body the exit
status, `timed out after N s` or `could not start: ...`, plus `(after N
attempts)` with retries) on the session bus: `DBUS_SESSION_BUS_ADDRESS` as
`session.update` finds it for actions, else `unix:path=$XDG_RUNTIME_DIR/bus` if
that exists. No bus: nothing is sent (info log); a sending error is a warning
and never affects the runner. Nothing is sent for a skipped action or a dry run.

### 7.5 Instances and state folders

Every event of a thing carries `instance`, chosen by its source when the thing is first
seen and kept until its presence ends (§4.2). A USB device's instance is fixed at the
first `connected` or `startup` and copied onto the `disconnected` even if that event's
own properties would give another value; a filesystem's is new at each mount and shared
by `startup`, `mounted`, `unmounted`, `removed` and `shutdown` of it.

`state.py` keeps one folder per instance, `$XDG_RUNTIME_DIR/udevmon/state/<instance>`
(mode 0700; the instance is reduced to `A-Za-z0-9._-` so it cannot leave the folder).
`ActionRunner` creates it before the first action of an event that has an instance
(never for a dry run) and passes it as `{state_dir}` and `$UDEVMON_STATE_DIR`, with
its parent, `…/udevmon/state`, as `$UDEVMON_STATE_ROOT` (for state shared by
instances; it lives as long as the daemon).
`Engine.handle` passes the instance a presence *ends* with: `disconnected`, `removed`,
and `unmounted` unless `surprise` is `1` (`presence_ends()`). `ActionRunner` removes that
folder when the jobs of the event have finished, even if there are none and even when the
event was debounced or automation is paused. The whole tree is wiped when the daemon
starts (leftovers of a crash) and after it has stopped. A running action of an earlier
event may find the folder gone; a `lock` (§7.3) orders them.

## 8. CLI

```
udevmon run [--dry-run] [-v]            run the daemon
udevmon scan [--no-prompt] [--present] [--all-props]
                                        scan mode (below)
udevmon present [--all] [--all-props] [--json] [--tree]
                                        list what is present now, with
                                        strength, device name and tags
udevmon devices list|show [--json]      (bare `devices` = `devices list`)
udevmon devices identify MOUNTPOINT [--json]
                                        the drive mounted there (§8.7)
udevmon devices add NAME (--match KEY=VALUE ... | --from-mountpoint PATH)
                    [--tag TAG ...] [--exclude-tag TAG ...]
                    [--var NAME=VALUE ...] [--description TEXT]
                    [--file DROPIN]
udevmon devices remove NAME
udevmon devices tag NAME TAG [TAG ...]  add explicit tags to a device
udevmon devices disable|ignore|enable NAME...   (§5.7)
udevmon devices set NAME [--match KEY=VALUE ...] [--description TEXT]
                    [--var NAME=VALUE ...] [--unset-var NAME ...]  (§5.8)
udevmon devices exclude|include NAME TAG...    (§5.4)
udevmon devices|tags|actions rename OLD NEW
udevmon devices untag NAME TAG [TAG ...]
udevmon tags list|show [--json]
udevmon tags add NAME [--match KEY=VALUE ...] [--description TEXT]
                     [--file DROPIN]
udevmon tags set NAME [--match KEY=VALUE ... | --no-rule]
                     [--description TEXT] [--var N=V ...]
                     [--unset-var N ...]
udevmon tags remove NAME
udevmon actions list [--json]
udevmon actions add (--device NAME ... | --tag NAME ...) EVENT[,EVENT ...]
                    [--name NAME] [--timeout SECONDS] [--all-tags]
                    [--detach] [--lock NAME] [--retries N] [--retry-delay S]
                    [--retry-backoff F] [--order N] [--notify-on-failure]
                    [--allow-unnamed | --named-only] [--file DROPIN]
                    -- COMMAND [ARG ...]
udevmon actions remove NAME
udevmon actions disable|enable NAME...
udevmon actions set NAME [--allow-unnamed | --named-only
                          | --default-unnamed]
                    [--on EVENTS] [--timeout SECONDS]
                    [--add-device N ...] [--remove-device N ...]
                    [--add-tag N ...] [--remove-tag N ...]
                    [--all-tags | --any-tags] [--detach | --no-detach]
                    [--lock NAME | --no-lock] [--retries N]
                    [--retry-delay S] [--retry-backoff F] [--order N]
                    [--notify-on-failure | --no-notify-on-failure]
                    [-- COMMAND ...]
udevmon explain [EVENT] [--device NAME] [--prop KEY=VALUE ...] [--all]
                [--json]                what would run (§8.4)
udevmon pause [--for DURATION]          stop every action (§8.5)
udevmon resume                          let actions run again
udevmon check [--json]                  validate: errors, warnings, notes
udevmon edit [FILE] [--no-reload]       edit a file, checked (§8.8)
udevmon apply [FILE] [--dry-run] [--no-reload]
                                        several edits as one (§8.10)
udevmon version [--json]                version and feature names (§8.7)
udevmon files own FILE OWNER [--dry-run] [--no-reload]
                                        mark a drop-in as a program's (§6.0)
udevmon files disown FILE [--dry-run] [--no-reload]
                                        remove that mark
udevmon reload                          reload the running daemon (§8.9)
udevmon status [--json]                 the daemon and last results (§8.9)
udevmon trigger DEVICE [EVENT] [--wait] [--json]
                                        run a present device's actions now
                                        (§8.6)
udevmon service install [--now] [--dest DIR]
                                        write the systemd user unit
                                        (and optionally enable it)
udevmon service uninstall [--dest DIR]
                                        stop, disable, remove the unit
udevmon gui                             the graphical interface (§14)
udevmon gui install|uninstall           its applications-menu launcher
udevmon completion bash|zsh|fish        print that shell's script
udevmon completion install [--shell SHELL] [--dest FILE]
                                        install it for the user (§8.2)
udevmon completion uninstall [--shell SHELL] [--dest FILE]
                                        remove the installed script
```

Global: `--config PATH`, `-v`.

The editing commands (every `devices`, `tags` and `actions` sub-command but
`list`, `show` and `identify`, and `files own|disown`) also take `--no-reload` (§7) and `--dry-run`
(§8.7).

- `--match KEY=VALUE` may be repeated. On `tags add`, repeating a key builds a
  list (`--match fs_type=ext4 --match fs_type=exfat` → `["ext4", "exfat"]`); on
  `devices add` repeating a key is an error.
- `devices add --from-mountpoint PATH` (instead of `--match`) asks udisks2 for
  the filesystem mounted at `PATH` (any of its mount points, symlinks resolved)
  and writes `match = { fs_uuid = ..., drive_serial = ... }`, with its
  description unless `--description` is given. It refuses, writing nothing, when
  nothing is mounted there, the filesystem has no `fs_uuid`, the drive's serial
  is missing or suspicious (§5.2), or a device already matches the filesystem.
- `present --json` prints a JSON list, one object per thing: `kind` (`usb` or
  `filesystem`), `description`, `props` (all, `udev_*` included), `devices` and
  `tags` (as resolved, §5.5) and `suggested_match` (the keys of §5.2).
- `present --tree` prints what is plugged in where, one line each (the summary
  line's description, strength and status), drawn with box lines
  (`topology.build`): a USB device under the hub its port path is on (`2-1.3` on
  `2-1`, on the root hub `usb2`, titled `USB bus 2: ...`), a filesystem under
  the USB device it is on (its sysfs ancestor), and the filesystems on no listed
  USB device under `Other drives` at the end. Siblings go in port order. With
  `--all-props` each line is followed by every property; `--json` wins over it.
- `actions add` appends the new `[[actions]]` table at the end of the file (or
  of the `--file` drop-in); `order` (§7, step 3), not the position, is the way
  to run it before others.
- `--device` and `--tag` may be repeated (lists) but not mixed.
  `--allow-unnamed` / `--named-only` (only with `--tag`) set `allow_unnamed`
  to `true` / `false`.
- `devices remove` is refused while an action lists the device;
  `tags remove` while an action uses the tag (it removes only the `[tags.X]` block,
  never the explicit tags on devices).
- `devices list`/`show` and `tags list`/`show` display membership (explicit
  members of a tag; rule, if any) and the actions that target them.

### 8.1 Scan mode

1. Print a banner and start the same sources as the daemon. When a daemon
   with the same configuration (`status`) answers on the control socket,
   subscribe to its events instead (`subscribe`, then `present` with `system`
   false for things already there), so only one process watches; the banner says
   `through the running daemon`, a `lost` notice is printed as a line, and when
   the daemon stops the scan ends.
2. Print each event as it happens (kind, description, properties, strength, and
   whether the thing is named and which tags it has).
3. After 2 s without new events, present the collected things as a numbered
   list, noting any that already belong to a named device (and their tags).
4. Prompt: choose one or more numbers (`2` or `1,2`, to name a whole stick at
   once). For each, in turn:
   1. **Kind**: `d` (a device, one particular trusted thing) or `c` (a
      category: a declared tag with a rule, §5.4). Default `c` for a thing with
      no serial number (§5.3.1), else `d`; `q` skips this thing.
   2. **Name**: the device or tag name. Blank skips this thing.
   3. **Match keys**: as for a device (default per §5.3, or the choices of
      §5.3.1 for a thing with no serial number); the same selection becomes the
      tag's `match` for a category.
   4. **Tags** (device only): explicit tags, comma-separated; existing tags are
      suggested. Skipped for a category (a tag has no tags of its own).
   5. **Confirm**: a summary (name, match/rule with its strength, and tags for
      a device) followed by `[Enter] save   [r] rename   [m] change match(/rule)
      [t] change tags (device only)   [c] cancel`. `r`, `m` and `t` redo that one
      step (Enter there keeps the previous value; `-` for tags clears them) and
      return to this same confirm screen; `c` (also `n`, `no`, `q`) cancels and
      leaves the thing in the list to pick again. Blank saves only when the
      match/rule is strong; otherwise `y` is required (blank prints a reminder
      and asks again). A category has no strength gate: blank always saves. A
      name already in use (device or tag) is reported and the screen is shown
      again so it can be renamed.
   `iN` (`i3`, `i1,3`) skips the kind choice and goes straight to steps 2–3
   (match) and the confirm screen, saving the device as `ignored` and asking
   for no tags (step 4). Repeat, Enter to continue scanning, `q` to quit.

   After saving: the same reload/pause notice as the other editing commands,
   then a suggested `actions add` command — `--device NAME EVENT` for a device,
   `--tag NAME EVENT --allow-unnamed` for a category (§5.6), `mounted` for a
   filesystem and `connected` otherwise. Nothing is printed for an ignored
   device.
5. `--no-prompt` (also automatic when stdin is not a TTY) only prints events.
   `--all-props` (here and on `present`) prints every property of each thing, one per
   line and sorted, including the raw `udev_*` ones, marking those in the volatile set
   (§4.2) with `[changes per plug]`; without it the summary line hides them.
6. `--present` also offers things that are **already present** when the scan
   starts (printed as `present`, one line each, and included in the naming
   list). Without it, scan only reports changes. System filesystems are omitted.

Scan and the daemon are independent listeners and can run at the same time.

### 8.2 Shell completion

`udevmon completion bash|zsh|fish` prints that shell's script; `udevmon
completion install [--shell SHELL] [--dest FILE]` (default `bash`) writes it
where the shell finds it (`completion.default_install_path`): bash-completion's
`$XDG_DATA_HOME/bash-completion/completions/udevmon` (default
`~/.local/share/...`), loaded on demand; zsh's
`$XDG_DATA_HOME/zsh/site-functions/_udevmon`, a `#compdef` file that folder
must be in `fpath` for (the command prints the line to add; the script also
works when sourced); fish's `$XDG_CONFIG_HOME/fish/completions/udevmon.fish`,
loaded on demand.

Each script is a few lines that call a hidden helper, `udevmon _complete CWORD
WORD...` (not listed in `--help`), with the words of the command line (bash's
`COMP_WORDS`; zsh's `words` with `CURRENT - 1`; fish's `commandline -opc`
plus the current token). The helper
(`completion.py`) reads the real argparse parser, so completion follows the
CLI automatically, and prints a mode line followed by candidates:

- `words`: offer the candidates; `nospace`: the same, without a trailing space
  (`key=`); `files` / `dirs`: let the shell complete paths.

`udevmon completion uninstall [--shell SHELL] [--dest FILE]` removes that file.
It refuses a file whose first two lines lack the script's mark
(`completion.MARKS`), and does nothing (exit 0) when the file is absent.

What it completes:

- commands, sub-commands and option names, from the parser;
- device, tag and action names, read from the config given by `--config` (or
  the default one): `devices show|remove|tag`, `devices untag NAME` (the
  device's explicit tags), `tags show` (all tags), `tags remove` (declared
  `[tags.X]` only), `actions remove`, `actions add --device|--tag`;
- event kinds as a comma-separated list, without repeating one already typed;
- `--match` keys with a trailing `=` (rules omit the volatile keys of §4.2);
- `pause --for`: the examples `15m 30m 1h 2h 1d` (`completion.PAUSE_DURATIONS`),
  which show the format; any other duration can be typed;
- paths for `--config` and `--dest`; after `--` in `actions add`, files.

Bash splits `a=b` into `a`, `=`, `b`; the helper rejoins them. Nothing is
offered for the value half of `key=value`. Any error (unreadable or unsafe
config, bad arguments) yields no candidates and no output, and the helper
always exits 0. It imports neither `gi` nor `pyudev`.

### 8.3 Service

`service install` writes `~/.config/systemd/user/udevmon.service`
(`Type=simple`, `Restart=on-failure`, `ExecStart=<this program> run`,
`ExecReload=… reload`, `MemoryMax=1G` with `MemorySwapMax=0` for the daemon and all that its actions start, so that a program that takes ever more memory cannot use up the computer's, `OOMPolicy=continue` so that the service goes on when the kernel ends that program, `TimeoutStopSec=120` so `shutdown` actions can finish), then `systemctl --user daemon-reload`;
`--now` also runs `enable --now`. The command line is written in systemd's own
quoting (each word in double quotes, `%` as `%%`, `$` in an argument as `$$`), and
`--config` as an absolute path; a program path with `"` or `\` in it, which systemd
refuses, or a line break anywhere is an error (exit 1). Hardening options that would confine
actions (`NoNewPrivileges`, `ProtectSystem`…) are deliberately not set, since
actions are user scripts.

`service uninstall` runs `systemctl --user disable --now udevmon.service` (so the
daemon stops and its `shutdown` actions run), deletes the unit file, then runs
`daemon-reload`. With `--dest DIR` it only deletes `DIR/udevmon.service` and never
calls `systemctl`, mirroring `install --dest`. It removes only a file that contains
`udevmon` and an `ExecStart=` line, otherwise it reports the file and exits 1; a
missing unit is reported and exits 0, and a missing `systemctl` is ignored. The
config is never touched.

### 8.4 Explain

`udevmon explain [EVENT] [--device NAME] [--prop KEY=VALUE ...] [--all]` reports what
the daemon would do, without side effects. It uses the engine's `plan(event)`, which
runs the same resolution and selection as the daemon (§5.5, §7 steps 1 and 2) but
does not debounce or run anything, and also returns the actions the gate skipped
with the reason.

- **Without `--device`/`--prop`:** every USB device and filesystem present now (the
  same snapshot as `present`; `--all` adds system filesystems). For each thing: a
  header (description, `device:` or `unnamed`, `tags:`), then, for each event kind
  that fits it (`connected`, `disconnected` for USB; `mounted`, `unmounted` for
  filesystems, plus `removed`; `startup` and `shutdown` for both), the actions that would run
  (`runs 'NAME' (device X | tag T[, unnamed])`, followed by the command with its
  placeholders expanded, or `cannot run here: {name} is not available`) and the
  ones skipped (`skips 'NAME': reason`). Kinds with nothing to say are collapsed
  into `nothing to run for: ...`. An `EVENT` argument limits the report to that kind
  and to the things it applies to.
- **Things that match no device and no tag** cannot trigger anything, so they are
  omitted, with a count; `--all` lists them.
- **With `--device NAME` and/or `--prop`:** a simulated thing whose properties are the
  device's `match` keys plus the `--prop` pairs (a repeated key is an error). It is a
  filesystem when `EVENT` is `mounted`/`unmounted`, a USB device for
  `connected`/`disconnected`, else decided by whether it has filesystem properties.
  Only the given properties are known, which the output says.
- Exit status 0, or 1 for an unknown device or a malformed `--prop`.

### 8.5 Pause

`udevmon pause [--for DURATION]` stops all automation without touching the config;
`udevmon resume` ends it.

- The state is the file `pause.pause_path()`, `$XDG_RUNTIME_DIR/udevmon.paused`
  (beside the lock file; mode 0600, written atomically). It is empty (paused until
  `resume`) or holds the end time in seconds since the epoch (`--for`). The daemon
  reads it for every event: one `open` on a file that usually does not exist. The
  runtime directory is cleared at logout and reboot, so a pause cannot outlive the
  session. A file whose time has passed is ignored and removed; one that is
  unreadable or holds something else counts as paused until resumed.
- `DURATION` is one or more `<number><unit>` groups with units `s`, `m`, `h`, `d`
  (`90s`, `30m`, `1h30m`); anything else, or zero, is an error (exit 1).
- While paused no action runs, including `startup` and `shutdown` ones (the
  daemon's exit pass is held back too). Events keep arriving and are not replayed on
  resume. `Engine.plan()` (and so `explain`) ignores the pause.
- With a daemon running, `pause` and `resume` go through its control socket
  (§8.9): the daemon writes or removes the file itself, logs it at once and
  answers. When no daemon answers, the command writes the file; `pause`
  succeeds even when no daemon is running (and says so): the daemon obeys the
  file once it starts. Pausing again replaces the previous pause.
- `explain` prints `Note: automation is paused (...)`, and the editing commands and
  `scan`, after a successful change, print the same note.

### 8.6 Trigger

- The `trigger` method of the control socket (§8.9), with params `{device:
  NAME, event: KIND, wait: BOOL}`; lock tickets are taken on the main loop as
  for events. `KIND` is
  one of `startup` (default), `shutdown`, `connected` (a USB thing), `mounted`
  (a filesystem with a mount point), `unmounted` (a filesystem; `surprise=0`).
  Refused: an unknown device (in the daemon's configuration), an ignored one,
  a pause, no present thing matching the device, none for which `KIND` fits.
- For each present thing that is the device, an event of `KIND` is built from
  its current properties and goes through `Engine.trigger`: resolution and
  selection as for a real event (§5.5, §7), but no debounce (and it does not
  count for it) and no presence end (no state folder removed). It is logged as
  `KIND (udevmon trigger): NAME, N action(s)`, with each skip.
- The result is `{event, device, things: [{thing, actions, skipped: [[action,
  reason]]}]}`: per thing, the actions submitted and those skipped with the
  reason. With `wait`, it is sent once they finish, with `statuses`, each
  action's `{action, status, failure, output, attempts, event, device,
  time}` (`actions.Result`): `status` `null` when there is none, `failure` why
  (`timed out after N s`, `could not start: ...`, `skipped: ...`, `not
  started: ...`, `detached`, `dry run`), `output` the last 10 lines of its
  combined stdout and stderr (each cut to 300 characters; none for a detached
  one), of the last attempt.
- A refusal's code (§8.9) is `bad-request` (an event that cannot be
  triggered), `unknown-device`, `ignored`, `paused`, `not-present` or
  `wrong-event`.
- CLI exit statuses: 3 no daemon runs (lock file or socket), 4
  `unknown-device`, 5 an explicit `--config` is not the daemon's, 6 any other
  refusal, 7 a reply that cannot be read, 1 with `--wait` when a status is not
  0 (or is `null`), else 0. `--json` prints `{exit_status, ok, error, message,
  event, device, things: [{thing, actions, skipped: [{action, reason}]}],
  statuses}` for every outcome, the CLI's own failures having the codes
  `not-running`, `other-config` and `no-answer`; `statuses` is
  `[{action, status, failure, output}]` with `--wait`, else `null`; the text
  output prints `failure` and, under a failed action, its `output`. A daemon that answers in
  another protocol (an older version still running) gives 7, with a message
  to restart it.

### 8.7 Output for scripts

The interface of §11 in detail.

- `--version` prints the version alone on one line (setuptools-scm format,
  §13.1). `version` prints it, then `features: NAME ...`; `version --json`
  prints `{"version", "features"}`. `FEATURES` in `cli.py` lists capability
  names; a name is added with its capability, or with a change of behaviour
  a caller may depend on, and never reused, so a caller tests for one instead
  of comparing versions. They describe the installed udevmon; a daemon still
  running from an older version behaves as that version until restarted.
  Behaviour names: `reload-result` (`reload` and the editing commands wait
  for the daemon's reload; `reload` prints the result and exits 1 on a bad
  configuration), `max-workers-commands` (`max_workers` counts commands, §7.3),
  `shutdown-retries` (retries of `shutdown` actions go on while stopping,
  §7.4). The control socket has no feature names: `hello` gives its
  `protocol` (§8.9).
- `--json` output is UTF-8 JSON, indented, on standard output. An entry of the
  configuration carries `file` (absolute path of the file that defines it) and
  `dropin` (its drop-in name without `.toml`, as `--file` takes it; `null`
  for the main file).
  - `devices list` (and `show`, one object): `name`, `description`, `match`,
    `strength`, `status`, `tags` (explicit), `rule_tags` (rules the match keys
    alone satisfy, minus `tags` and `exclude_tags`), `exclude_tags`, `vars`,
    `actions` (by name or explicit tag), `file`, `dropin`.
  - `tags list` (and `show`): `name`, `description`, `declared`, `rule`
    (key → list), `strength` (`null` without a rule), `members`, `actions`,
    `file`, `dropin` (`null` when not declared).
  - `actions list`, in file order: every field of §6 with defaults filled in
    (`devices`, `tags`, `tag_mode`, `on`, `run`, `timeout`, `allow_unnamed`,
    `enabled`, `detach`, `lock`, `retries`, `retry_delay`, `retry_backoff`,
    `order`, `notify_on_failure`), `name`, `file`, `dropin`, `script_dir` (its
    drop-in's own folders), `program` and `program_lookup` (§7.1).
  - `check`: `ok`, `errors`, `warnings`, `notes`, `findings`, `files` (read
    order; each `file`, `dropin` and its `devices`, `tags`, `actions` counts)
    and the totals; exit 1 when `ok` is false. `findings` has every error,
    warning and note once, in the same order as the three lists of messages
    (errors; warnings; notes), each `{level, message, subjects}`: `level` is
    `error`, `warning` or `note`, `message` the same text as in its list, and
    `subjects` the entries it concerns, each `{kind, name, file, dropin}` with
    `kind` `device`, `tag`, `action`, `daemon` (a `[daemon]` table, `name`
    null) or `file` (a whole file: unreadable, unsafe, missing, or a key
    outside any entry; `name` null). A finding about two entries (two devices
    that overlap, a name defined in two files) has both, each with its own
    file; `[]` means the configuration as a whole. `file` is null when it is
    not known (an undeclared tag); `dropin` as for an entry. They are built
    where each finding is made (`config.Finding`, `config.Subject`): in the
    parser, every message is about the entry being checked unless it names
    its own subjects (`_Recorder`), and `ConfigError.findings` carries them
    for an invalid configuration. Feature name `check-json-findings`.
  - `explain`: `paused`, `simulated`, `not_shown`, `things`; each thing has
    `description`, `kind`, `props`, `devices`, `tags`, `excluded_tags`,
    `ignored` and `events` (kind → `runs`, `skips`). A run has `action`, `via`
    (`{device}`, `{tag}` or `{tags}`), `unnamed`, `detach`, `lock`, `retries`,
    `order`, `file`, `dropin`, and `command` (expanded as in §8.4) or `null`
    with the `missing` placeholder. The text output is rendered from the same
    data (`explain.explain_data`).
- `devices identify MOUNTPOINT` asks udisks2 for the filesystem mounted there
  (as `--from-mountpoint`) and shows its `fs_uuid` and `drive_serial`: the
  `IdUUID` of its block device and the `Serial` of its `Drive`, unchanged
  (§4.2), so they equal `{fs_uuid}` and `{drive_serial}` in its actions. JSON:
  `mountpoint`, `description`, `fs_uuid`, `drive_serial` (`null` if missing),
  `match` (the `--from-mountpoint` match, or `null` with the reason in
  `problem`), `devices` (`name`, `status`, `file`, `dropin`), `tags`, `props`.
  Exit 1 when nothing is mounted there.
- `--dry-run` on an editing command copies the main file and the drop-ins
  read (§6.0) to a private temporary folder, runs the command on the copy (the
  same checks and roll-back), and prints a unified diff per changed file
  labelled with the real path (`/dev/null` for a new drop-in), then the
  command's own message and `Dry run: nothing was written.` No real file is
  written and no daemon is reloaded; a refusal keeps its message and status,
  with the copy's folder shown as the real one.

### 8.8 Edit

`udevmon edit [FILE]` (`edit.py`) changes one file the way `visudo` does: the
main file, or the drop-in `FILE` names (as `--file` does, `config.dropin_path`;
a new drop-in starts empty). The editor is `$VISUAL`, else `$EDITOR` (split
with `shlex`), else `editor` when on `PATH`, else `vi`.

1. The file is copied to a private temporary folder under its own name (so the
   editor sees `.toml`), and the editor opens the copy.
2. A non-zero exit of the editor ends it: nothing saved, status 1. Text equal to
   the original (empty for a new file) prints `No changes.`, status 0, no reload.
3. The main file and every drop-in are copied to a second temporary folder with
   the edited text in place and loaded as `check` does. Messages name the real
   files. On errors they are printed; with a terminal the user answers `e`
   (edit the same copy again, the default) or `d`; Ctrl-D, or no terminal,
   discards: status 1.
4. If the real file changed since it was copied (another program, such as a
   tool rewriting its drop-in), nothing is saved: the edited text goes to
   `NAME.edit` beside it (mode 0600; never read, `DROPIN_RE`), status 1.
5. Otherwise `configedit.replace_file` writes it (atomic, keeping `NAME.bak`,
   rolled back if the configuration then fails to load), the warnings of step 3
   (including `command_problems`) are printed, then `Saved PATH`, and a running
   daemon is told to reload unless `--no-reload`.

It edits any key, which the per-option commands do not. It has no
`--dry-run`: the check of step 3 is its preview.

### 8.9 Control socket

**Draft.** The protocol below is how the CLI and the GUI (§14) talk to the
running daemon. It is meant to become public, for other clients, once the
GUI, its first real client, leaves preview (§12); until then it is internal
(§11) and may change in any release.

- The daemon listens on `$XDG_RUNTIME_DIR/udevmon.sock` (mode 0600, removed on
  stop; a stale one is replaced, the lock file proving no other daemon runs).
  A connection whose peer uid (`SO_PEERCRED`) is not the daemon's gets an
  error and is closed; at most 32 are open at once (more get the error `busy`).
  A refused connection is closed only after the client's request is read (for
  a second at most), so the error is not lost to a reset. If the socket cannot
  be opened the daemon logs a warning and runs without it.
- **JSON-RPC 2.0**, one compact JSON object (or batch array) per line, UTF-8.
  A request line is at most 64 KiB (`MAX_REQUEST`; a longer one ends the
  connection, and JSON nested too deep to read is a parse error); a line from the daemon
  may be up to 64 MiB (`MAX_REPLY`: `present` on a busy machine is tens of
  KiB). A connection stays open for any number of requests, read and answered
  in order by the connection's own thread; each request is handled on the
  daemon's main loop (`idle_add`), so it is ordered with the events around it.
  A request whose answer waits (`trigger` with `wait`) holds up the later
  requests of its connection only. A request without `id` is a notification:
  handled, not answered. A batch is answered with an array (without the
  notifications). `params`, when given, is an object.
- **Timeouts.** The main loop has 30 s (`HANDLE_TIMEOUT`) to answer. A request
  it has not started by then is cancelled and refused `not-run`: it never runs,
  so it may be sent again. One it has started is refused `still-running`: it
  may still take effect (a `trigger` may still run its actions), so it must
  not be sent again blindly. Both have code `-32603`; `trigger` exits 7.
- **Params are strict** (`daemon.PARAMS`, checked by `daemon.check_params`
  before a method runs): an unknown param, a missing required one or a wrong
  type is refused `-32602` naming it. So a typo is not silently ignored, and a
  client can tell that a daemon lacks a param it relies on.
- **Errors** are `{code, message, data: {error, ...}}`: `-32700` not JSON,
  `-32600` not a request, `-32601` no such method (`unknown-method`), `-32602`
  params that do not fit (`bad-request`), `-32603` a failure in the daemon
  (`internal`, `not-run`, `still-running`, `busy`), and `1` a refusal, whose
  `data.error` is a fixed string code (each method lists its own) and which
  may carry more fields in `data`.
- **Methods** (params with their types; all optional unless marked):
  - `hello {protocol: int}` → `{protocol: 1, version, features, methods}`
    (the feature names of §8.7, the method names). With `protocol` other than
    the daemon's it is refused `protocol-mismatch`, with `data.protocol`.
  - `status` → `{pid, version, config (resolved path), dry_run, paused, until
    (epoch seconds or null), devices, actions}` (counts).
  - `results {action: str}` → `{results: [...]}`, the last result of each
    action since the daemon started (all, or that one), newest first, each as
    in `trigger`'s `statuses` (§8.6) plus `seq`; kept in memory
    (`Daemon.last_results`, filled by the runner's `on_result`). `udevmon
    status` shows them with `status`: exit 3 when no daemon runs, 7 when it
    gives no usable answer; `--json` prints `{exit_status, running, pid,
    ...status, results}`.
  - `present {system: bool = true}` → `{seq, things: [{source, key, props}]}`,
    every thing present now, and the number of the last event (`seq`) at that
    moment; `system` false leaves out system filesystems.
  - `trigger {device: str (required), event: str|null, wait: bool}` (§8.6).
  - `pause {seconds: number|null}` → `{paused: true, until, was_paused}`; the
    daemon writes the flag file (§8.5) and logs it. `resume` → `{was_paused}`.
  - `reload {config: str}` → `{devices, actions, warnings, restart_needed}`.
    Refused: `other-config` when `config` is given and is not the daemon's
    file, `bad-config` (with `data.problems`, the list of errors) when the new
    configuration is invalid; the daemon then keeps the previous one.
  - `subscribe {notify: [str], kinds: [str], devices: [str], tags: [str],
    system: bool}` → `{seq, present}`: what `present` gives, taken at the same
    moment on the main loop, then notifications until the connection closes;
    the first one is sent after this reply. Other requests still work on the
    connection.
- **Events and notifications.** Every event the sources report gets the next
  number (`Event.seq`, from 1); a triggered event and the exit pass's
  `shutdown` events are numbered too. A subscriber is sent, for each event its
  filters pass, what its `notify` lists (default `["event"]`):
  - `event` `{seq, kind, time, source, key, props}`: the event as the source
    reported it, before debounce and pause (not for a triggered event).
  - `handled` `{seq, kind, trigger, outcome, devices, tags, actions: [{action,
    device, tag}], skipped: [{action, reason}]}`: what the engine did
    (`engine.Handled`); `outcome` is `ran`, `nothing-to-run`, `unmatched`,
    `ignored`, `paused` or `debounced`.
  - `result`: each action's result when it ends, as in `results`, with the
    `seq` of its event.

  Filters: `kinds` (event kinds), `devices` (named devices the thing
  matches), `tags` (its tags); each given filter must pass, any of its values
  will do. Since every later event has a higher `seq` than the snapshot, a
  client knows where it stands; after a `lost` notice, or a gap in `seq`
  among the events its filters pass, it calls `present` and continues from
  that `seq`. The routing of `handled` and `result` is kept for the last 1000
  events. Each subscriber has a queue of 1000 notifications: when it is full,
  they are dropped, and the next one sent is preceded by `{method: "lost",
  params: {count}}`. The daemon never waits for a subscriber.
- **Versioning.** `protocol` is 1. Within it, methods, params, result fields,
  notifications, `outcome` values and error codes are only added, never
  removed or changed in meaning; a client ignores fields and notifications it
  does not know. A client detects an added method by `-32601` and an added
  param by `-32602` from an older daemon (or by `methods` in `hello`). The
  number goes up only when something is removed or changes meaning, and a
  client sends `hello {protocol}` to have a mismatch refused at once.
- The client side is `control.Connection` (several calls, notifications) and
  `control.call` (one call). A reply without `"jsonrpc"` but with `ok` is the
  old protocol of a daemon still running from before: the CLI says to restart
  it, and `reload`, `pause` and `resume` fall back to `SIGHUP` and the flag
  file.

### 8.10 Apply

`udevmon apply [FILE] [--dry-run] [--no-reload]` makes a sequence of editing
commands one change. `FILE` (default `-`, standard input) is a JSON array of
steps, each a non-empty array of strings: an editing command's words without the
program name (`["actions", "add", "--device", "key", "mounted", "--", "x"]`).
The work is done by `apply.run_steps`, which Python programs such as the GUI
(§14) call directly; it can also refuse when the files differ from the text the
caller last read (`base`), and leaves the reload to the caller.

1. The input is checked first: anything else, or a step with `--config`,
   `--dry-run` or `--no-reload` (`APPLY_REFUSED`; `apply` itself takes them),
   is an error, status 1. Only the words before a step's first `--` are
   checked (after it come, say, an action's command and its own options), and
   an abbreviation argparse would accept (`--conf`, `--dry`) counts.
2. The main file and the drop-ins are copied to a temporary folder (as
   `--dry-run` does). Each step is parsed as `main` parses a command line
   (`cli.parse_command`, with `--config` the copy) and must be an editing
   command (its handler carries `edits`; `edit`, `check` ... are refused). It
   runs on the copy without its reload, seeing the steps before it. A step
   that fails stops `apply`: its output is printed and nothing is written,
   status 1.
3. With `--dry-run`, one unified diff of all the steps is printed, then their
   output, and nothing is written.
4. Otherwise, if a real file changed since it was copied, nothing is written
   (status 1); a step that removed a file is refused too. The changed files
   are replaced together (`configedit.replace_files`: each keeps a `.bak`, all
   are rolled back if the result does not load), then `Applied N step(s):
   changed FILES.`, and a running daemon reloads once unless `--no-reload`.

## 9. Resource expectations

Event-driven; idle CPU ≈ 0 with no timers. Resident memory ≈ 20–35 MB.
A few ms of CPU per event (tag rules are a handful of dictionary comparisons).
No disk I/O apart from reading the config.

## 10. Security considerations

- Autorun on plug-in is inherently risky: prefer strong matches; weak/medium
  matches are flagged at creation and in `check`.
- **Unnamed hardware:** rule tags can select things the user never named, and
  their properties are attacker-controllable (vendor/product IDs, labels, filesystem
  types, serials are all chosen by whoever builds the device). Such things can
  trigger only actions that explicitly set `allow_unnamed = true`, which is opt-in
  per action and never the default. `check` flags weak rules, `{device}` use and
  the use of hardware-supplied values in such actions.
- No shell interpolation; placeholder values are passed as separate argv
  elements, never concatenated into a command string. The `UDEVMON_*` environment
  carries every property, so scripts must treat it as untrusted for unnamed things.
- Config ownership/permission check (§6). Runs only as the invoking user.

## 11. Extensibility

- **Sources** implement `start(emit)`, `stop()`, `snapshot()`; adding
  Bluetooth (BlueZ D-Bus) or NetworkManager means a new module and new event
  kinds, with no change to config format, matching, tags or actions.
- **More udev device classes** need only `udev_filters` plus `udev_<prop>`
  match keys, no code; tag rules make them selectable as a class.
- **TUI/GUI** can edit the same TOML via the config-edit module, and talk to the
  daemon over the control socket (§8.9).

**Interface for other programs.** Other programs use udevmon through the CLI
(commands, options, exit statuses), the configuration format with drop-in
files (§6.0), what an action receives (placeholders, `UDEVMON_*` variables,
the state folder; §7.2, §7.5), the `--json` output and `--version` (§8.7).
These are provisional while udevmon is 0.x: a minor release may change them,
and every such change is listed under **Changed (incompatible)** in the
changelog. The Python modules, the control socket protocol (§8.9, a draft)
and the files in the runtime folder are internal: there is no public Python
API (`docs/api.rst` keeps the list).

A program's tests isolate udevmon with `XDG_CONFIG_HOME` (configuration) and
`XDG_RUNTIME_DIR` (lock, socket, pause flag): every command honours both, so
no `--config-dir` or `--socket` option is needed.

## 12. Optional later work

Nothing here is started. Ordered roughly from small to large.

**Order.** Some items depend on others: socket activation builds on the
control socket (§8.9), as the GUI (§14) does; a declared source protocol comes before the
`changed` event and other sources; the root udev rule comes last, as it
changes how the daemon starts.

**Large**

- One-time root udev rule forwarding events to a socket-activated user
  service, for zero idle footprint and device permission tweaks (optional,
  since the design avoids root).
- Other event sources: Bluetooth (BlueZ), power (UPower), network
  (NetworkManager); each a `sources/` module plus new event kinds (§11).
- A `changed` event (udev `change`, `bind`, `unbind`) and watching every
  subsystem; non-USB defaults in `scan`.
- A public API (§11 says there is none). First the control socket (§8.9): it
  goes under the compatibility policy (§11) once the GUI, its first real
  client, leaves preview; a
  D-Bus front end forwarding to it remains possible for desktop clients (D-Bus
  alone was rejected: the session bus can be missing, §7.4.1). Most reusable
  in Python: the event layer (`events`, `sources/`), USB and mount events
  without root, which needs a blocking `watch()` helper (today `start(emit)`
  assumes the caller's GLib main loop), a declared source protocol and public
  names; it could become its own package. Then reading the configuration (`config.load`,
  `matching.resolve`) and editing it (`configedit`), which kp-sync now
  reimplements or calls as commands. The `--json` output (§8.7) covers what
  integrations parse today.

**Deliberately not planned**

- The old prototype's `environ` globs, `name:filter` INI format and importer,
  and `[abc]` glob classes: everything is exported as `UDEVMON_*`, and `*` and
  `?` cover rules.

## 13. Layout and testing

```
pyproject.toml
setup.py                          version from git (§13.1)
src/udevmon/{__init__,__main__,cli,config,configedit,edit,events,
             matching,engine,actions,daemon,control,notify,session,
             state,scan,service,completion,explain,jsonout,pause,
             runtime,apply,_scm}.py
src/udevmon/sources/{__init__,udev,udisks}.py
contrib/rclone-config/            helper run as an action (own package)
docs/                             Sphinx sources of the HTML manual
docs/_ext/{cli_help,module_reference}.py   generated reference pages
tools/docs.py                     build (strict) or preview (127.0.0.1)
tests/…   (unittest)
```

The HTML manual (optional, `docs` extra) is for integrators and maintainers;
README and the man pages remain the user documentation. Its command reference
is generated from `cli.build_parser()`, its module reference from docstrings.
Building it imports the package but reads no config and starts nothing.

`contrib/` holds helpers that udevmon runs as ordinary actions; they are not part
of the udevmon package and import nothing from it; each has its own README and is
installed on its own (`rclone-config` is a separate small package).
`rclone-config` publishes the rclone config of a drive tagged for it while the
drive is present.

`completion.py` holds the shell completion (§8.2); `explain.py` the report of §8.4;
`control.py` the control socket (§8.9); `jsonout.py` the `--json` entries of the
configuration (§8.7); `edit.py` `udevmon edit` (§8.8); `notify.py` the desktop
notifications of
`notify_on_failure`; `session.py` the lookup of the graphical session's variables for
actions; `state.py` the per-instance state folders.
`matching.py` holds device matching, tag rules, strength and the resolver
(§5.5); `config.py` the loader, validation, warnings and notes.

### 13.1 Versioning

The version is derived from git and formatted like setuptools-scm's defaults
(`guess-next-dev` and `node-and-date`), without depending on it:

- on a clean tag: the tag (`v0.2.0` gives `0.2.0`);
- after a tag: the last number is bumped and `.devN` added (`0.2.1.dev3`); with no
  tag at all: `0.1.devN`, N being the number of commits;
- unless exactly a clean tag: `+g<9 hex digits>` (setuptools-scm keeps the
  first 10 characters of `g<hash>`), and `.d<YYYYMMDD>` (the build date) when
  tracked files have uncommitted changes.

`src/udevmon/_scm.py` (standard library only) implements it. `setup.py` uses it
for the package metadata and writes `udevmon/_version.py` into built packages.
`udevmon.__version__` reads that file, or asks git in a source checkout. Without
git it falls back to `PKG-INFO` (an sdist), else `0.0.0+unknown`; it never
raises. git is needed only when building from a checkout.

Tests build throwaway repositories for each case above. The outputs were also
compared with the real setuptools-scm 10.2.3 on 19 repository states and were
identical.

The unit tests (`tests/`, `unittest`, one module per area) feed synthetic
events, D-Bus signals and udisks object trees, run real commands and a real
control socket on a GLib main loop, and edit hand-formatted TOML files; they run
isolated from the user's configuration, daemon and desktop (DEVELOPMENT.md,
"Tests"). Guard tests keep the CLI, completion, man pages, docstrings and HTML
manual in step with the code. Live behaviour (a real plug, mount and pull) is
checked with `tools/usb-test.py` or a private daemon (DEVELOPMENT.md, "Live
testing").

## 14. GUI (preview)

**Built as a preview** (2026-12-11); may still change. All six screens,
the action editor, `gui install|uninstall`, the GTK-free model
(`gui.model`, `gui.rows`), the daemon link (`gui.daemonlink`), the
hardware watch (`gui.presence`) and `apply.run_steps`. The screens were
mocked up outside the repository; this section is the behaviour.

### 14.1 Goals and users

- For PyPI users who are comfortable with a desktop but not with a terminal
  or TOML: everything they need day to day without either. The CLI and the
  file stay the full interface; the GUI covers the common paths and says
  where to go for the rest.
- Plain words first, the real terms beside them, so the README and `check`
  still make sense: "When **[device]** is **[mounted]**, run **[...]**" is an
  action, "Recognise it by" is a `match`, "Only through tags" is
  `status = "disabled"`. Locks, retries, order, detach, cwd and env sit
  behind an "Advanced" section of the action editor.
- English only at first, all strings through `gettext` so translations can
  come later: domain `udevmon`, catalogues in the package
  (`udevmon/gui/locale/LANG/LC_MESSAGES/udevmon.mo`, else the system's
  locale folder), through `gui.i18n`.

### 14.2 Toolkit and packaging

- **GTK 3 through PyGObject.** udevmon already depends on PyGObject and runs
  on a GLib main loop, so GTK adds no Python package, and the GUI can run
  the sources in-process (14.4). GTK 3 typelibs are installed on nearly
  every Linux desktop, it looks native on GNOME, Cinnamon, MATE and XFCE and
  acceptable on KDE (Breeze-GTK), and it is API-frozen. GTK 4 is the
  alternative if GNOME-native looks matter more (not libadwaita: Ubuntu
  22.04 has only 1.1); Qt (PySide6 wheels) was ruled out for its size, its
  own system-library needs (`libxcb-cursor0`) and its event loop; a
  localhost web UI for its attack surface (a page that edits commands to
  run). Agreed with the owner (2026-12-11).
- `udevmon gui` starts it. No extra: when the GTK 3 typelib is missing it
  exits with the package to install (`gir1.2-gtk-3.0`, `gtk3`).
- `udevmon gui install|uninstall` writes or removes a `.desktop` launcher and
  icon under `~/.local/share` (as `service install` and `completion install`
  do), so it shows in the applications menu. Its `Exec` line is quoted by the
  desktop entry rules (double quotes, then the string escapes and `%%`), with
  `--config` as an absolute path.
- One window, one instance (`Gtk.Application`, a second start raises it). No
  tray icon in the first version.

### 14.3 Screens

1. **Overview.** Daemon state (running, paused until, not running), pause
   for a time and resume, the last result of each action and new ones live,
   new unnamed hardware with "Name it", and the counts of `check`'s errors,
   warnings and notes.
2. **Plugged in now.** What is plugged in, live, from the GUI's own watch
   (14.4), daemon or not, as a tree of what is plugged in where (the one of
   `present --tree`), one terse line each: an icon, what it is, and its name
   or "not named". System disks and USB hubs are hidden unless asked; a hidden
   hub that something shown is plugged into stays, greyed. A pane beside it
   gives the details of the thing selected: vendor, model, IDs, serial
   number, USB port and device file (a filesystem's label, type, UUIDs,
   mountpoint and drive), each with a copy button; how strongly it could be
   recognised; its names, tags and what would run for it; and every property
   in an expander. The selection and the branches closed survive the live
   updates. The pane's **Name it…** (for an unnamed thing) opens "Name it": name,
   description, tags, and "Recognise it by" with the choices of §5.3 and
   §5.3.1 labelled strong, medium or weak; weak needs a confirmation. The
   USB device and its filesystems are offered together, since each needs
   its own name (§5.5). A preview says which actions would then run
   (`explain`). Save names it and opens the action editor (screen 4) at
   once, filled in for the new device with the event guessed (`mounted`
   for a filesystem, `connected` for a USB device), with **Not now** to
   leave it: the same editor as always, not a separate wizard. Naming and
   the action are two saves; a named device with no action does nothing,
   so stopping between them is harmless. Ready-made presets ("show a
   notification") may come later in the editor itself.
3. **Devices and tags.** Lists with strength, tags, actions, and the
   device's status as "Everything / Only through tags / Nothing". A tag
   shows its rule in words, its members, and whether its actions run for
   unnamed things. A device can be renamed, described, tagged, switched
   off or removed; while it is plugged in, "Recognise it by" offers the
   choices of screen 2 again (`devices set --match`; weak asks first).
   A tag is declared, or its rule (one `key = value, value` per line) and
   description changed. The Actions screen lists every action as its
   sentence and opens the editor.
4. **Action editor.** Target (devices, or tags with any or all), events in
   words, the command as "a program" (program, then arguments and values
   inserted from a menu of placeholders, `{var_*}` included) or "a shell
   command" (see below), the resulting command line
   for the selected device, and the advanced options. **Test now**
   asks the daemon to run the device's actions for the action's first event
   (`trigger`, 14.4): all of them for that event, not this one alone, and
   only as saved (it asks to save changes first). Turning on "also for
   unnamed drives" asks for confirmation, explaining §10.

   **A shell command never has a value pasted into its text.** Placeholders
   are filled into each word of `run`, so `["sh", "-c", "cp -r {mountpoint}
   ~/x"]` would put a hardware-chosen value (a label such as
   `x; rm -rf ~`) inside shell code. The GUI therefore stores the text the
   user typed with each placeholder replaced by a positional parameter, and
   the placeholders as separate words after `sh` (`gui.model.shell_run`):

   ```
   typed:  cp -r {mountpoint}/DCIM "{var_dest}/in"
   stored: ["sh", "-c", "cp -r \"${1}\"/DCIM \"${2}/in\"",
            "sh", "{mountpoint}", "{var_dest}"]
   ```

   A placeholder outside quotes becomes `"${N}"`, inside double quotes or
   a here-document `${N}`; the editor reads quotes, comments, `$(...)` to
   any depth and here-documents to tell which. It refuses a placeholder
   where no form is safe, and says why: inside single quotes or a
   here-document with a quoted end word (the shell would not expand it),
   inside backquotes, and anywhere inside `$((...))`, even within a
   `$(...)` there, since bash evaluates such text as code
   (`x[$(cmd)]`). It refuses what it cannot read with certainty rather
   than guess: anything after a here-document whose end word is not a
   plain word (`EOF`, `'EOF'`, `"EOF"`; not `EOF-X` or `\EOF`), a
   placeholder right after a backslash (in a here-document too), one in a
   here-document after a `$(` or a backquote in it (the shell runs that
   code; to the end of the here-document), and a command that also uses the
   shell's own arguments (`$1`, `$@`, `$#`, outside single quotes), which
   the values take. A placeholder followed by `}` is written `$N`, so its
   brace cannot merge with that one into an escaped `}}`. What the command itself does with a value (`eval`,
   arithmetic on a variable that holds it) stays the user's code. A
   missing value still
   skips the action, since the placeholder is still a word of `run`. A
   command in this form is shown back as the text typed
   (`gui.model.shell_text`); one written by hand as `["sh", "-c", TEXT]`
   with placeholders in `TEXT` is shown as text too, and saving it from the
   GUI rewrites it in the safe form.
5. **Problems.** `check`'s messages by level, each with the items it is
   about (and their file, for a drop-in).
6. **Background service.** Install, start, stop, start at login, launcher;
   **Restart** when the service runs another udevmon than the window (an
   older version, or another protocol), so an update takes effect;
   what it checked (systemd user session, udisks2, notifications); the
   equivalent command, shown for those who want to learn it.

### 14.4 How it works

- **A separate process**, run as the user, never root. Closing the window
  stops nothing: the daemon does the work.
- **Reading** uses the loader the daemon uses (`config.load`, the main file
  and drop-ins), and `check`'s messages. A configuration that does not load
  (or cannot be read) is shown with its errors on Problems, and the editing
  screens say so; nothing is editable until it loads (fix it with
  `udevmon edit` or an editor). "Read the configuration again" says what it
  read, or shows the errors. A dialog saves against the configuration it
  was opened with, so a file changed meanwhile is refused, not overwritten.
- **Writing** goes through the editing commands only: each change made in
  a dialog becomes a list of steps run as one `apply` (§8.10), in-process.
  So the GUI writes nothing the CLI could not, keeps comments and layout,
  checks before writing, keeps `.bak` files, rolls back, reloads the daemon
  once, and refuses when a file changed since it was read (the GUI then
  re-reads and says so). New items go where the CLI puts them (the main
  file). Anything the editing commands cannot change yet is a gap to close
  in the CLI first (14.6), not a GUI-only writer. `actions set` cannot move
  an action between devices and tags, so the GUI then removes it and adds
  it again in the same file, as one change (`gui.model.ActionDraft`).
- **Other programs' drop-ins** are shown read-only, with their owner, so
  the GUI does not fight a tool that rewrites its own file. A drop-in names
  its owner in a comment on its first line, `# udevmon: managed by NAME`
  (§6.0); a file without one is the user's.
- **With a daemon**, over the control socket (§8.9): first `hello` with the
  GUI's protocol number, so a daemon that speaks another one (or answers in
  the old form, or has no `hello`) is told apart at once: the GUI then says
  it cannot talk to it and offers a restart of the service (screen 6),
  trying again every few seconds. Then `status`, `results`,
  `subscribe` (live events and results), `present`, `pause`, `resume`,
  `reload` (after a save) and `trigger`. The GUI is the socket's first real
  client; the protocol goes under the compatibility policy (§11, §12) when
  the GUI leaves preview. Methods may be added for it while it is a draft.
- **The hardware** the devices screens show comes from the GUI's own
  watch, the daemon's sources (udev, udisks2) on its own GLib loop as
  `scan` does, daemon or not (`gui.presence`): one code path, and the
  same things either way. Each filesystem is listed under the USB device
  it is on (`usb_parent`).
- **Without a daemon** the GUI still works: it edits the configuration and
  shows what is plugged in. Test now and live results need the daemon and
  say so.
- **Help:** a Help button in the header bar opens the GUI's page of the
  manual (`docs/gui.rst`, the released version on Read the Docs; also F1),
  the changelog and the issue tracker in the web browser (from the
  `[project.urls]` of `pyproject.toml`, `gui.model.HELP_URLS`), and About:
  the GUI's version, and the daemon's when it differs ("restart it to use
  ..."), or that none runs (`gui.model.about_text`). Without an installed
  icon (`gui install`), the window and About use the package's own.
- **Fonts:** the desktop's by default (its interface font for text, its
  monospace font for commands and output, the text font 1.5 times larger
  and bold for titles, so titles follow the text size). The menu's
  **Fonts…** dialog chooses a font (family, style, size) for each of the
  three; each choice applies at once, through a style sheet above the
  GUI's own, and is saved to `$XDG_CONFIG_HOME/udevmon/gui.ini`
  (`[fonts]` `text`, `titles`, `code`, Pango font descriptions;
  `gui.prefs`), which the daemon never reads. "Use the desktop's fonts"
  clears them. A file that cannot be read gives the desktop's fonts.
- **Code layout:** `src/udevmon/gui/`, with the state and the translation
  of dialogs into editing steps in modules that import no GTK, unit-tested
  like the rest; the GTK views kept thin. Guard tests keep the GUI's
  option lists (events, match keys, placeholders) in step with the code.

### 14.5 Not in the first version

Tray icon and "name it?" notifications; the log viewer (journal); a raw
TOML editor with `udevmon edit`'s checks; creating or managing drop-in files; editing `[daemon]`
settings; translations.

### 14.6 Open questions

- CLI gaps to close before the GUI: `[daemon]` settings have no editing
  command (needed only once the GUI edits them, 14.5).
