"""Putting a downloaded backup back.

  layout.py   which file in the zip is what, and what is never put back
  unpack.py   looks through an uploaded zip, then unpacks what was chosen
              into data/restore/ready/
  checks.py   whether each settings and key file makes sense
  apply.py    moves it into place when the app starts, before anything
              else runs
  router.py   /api/restore

main.py imports apply first, so nothing here may import the rest of the
app: router.py is imported where it is used."""
