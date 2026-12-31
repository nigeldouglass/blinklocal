"""Automatic backups: every few days or hours, new clips, pictures, tags
and settings are copied to a shared folder on the network or to a folder
on the server.

  places.py     where a backup goes: a network share or a folder
  mirror.py     what is copied, under which name, and reading it back
  store.py      settings, the share's password and how the last one went
  scheduler.py  when it runs, trying again, and alerts
  router.py     /api/backups

The app talks to the share itself. A share mounted through Docker would
stop the whole app from starting whenever the drive is away."""
