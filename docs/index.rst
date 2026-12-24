udevmon documentation
=====================

Run your own commands when USB devices or removable filesystems appear or
disappear: a user-level daemon, no root, configured in one TOML file.

Using the window? Start with :doc:`gui`. On the command line, start with
:doc:`getting-started` and :doc:`usage`; :doc:`configuration` describes
every key of the file. The same two references are in the terminal as
``man udevmon`` and ``man udevmon.toml``. The rest of the manual is for
people who integrate with udevmon or work on it: integration contracts, the
interface policy, internal reference and the generated CLI reference.
Building it never reads your configuration, starts the daemon, talks to a
running one or touches a device.

.. toctree::
   :maxdepth: 2

   gui
   getting-started
   usage
   configuration
   integration
   api
   internals
   modules
   cli
   contributing
