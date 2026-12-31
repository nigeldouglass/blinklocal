# Backing up and restoring the logged-in state

The Docker image is rebuildable from the code; everything that makes this
installation "logged in" lives in files. The commands
below keep copies in `data-backup-<date>/`.

## From the app

Settings, System, Backup makes one zip of what you choose: clip videos,
tags, regular photos, highlights, settings, cached files, and accounts,
passwords and keys, for all cameras or some. The folders in the zip match
`data/`. It can't include `.env` or `ntfy/`, which are outside the app's
reach.

The same page restores one of these zips. Upload it, see what is in it,
and choose what to put back:

- Clips and photos that are missing are added. None you have is removed.
- Tags you already have stay, unless you choose Replace.
- Settings, accounts and keys take the place of those here. Files that are
  damaged or make no sense are left out, and so is the Blink sign-in when
  the app already has one.
- The app restarts to finish. What was replaced is kept in
  `data/restore/previous-<time>/`, for the last three restores. That
  folder can hold passwords.

## Automatic backups

Settings, System, Automatic backup copies anything new every few days or
hours, to a shared folder on a NAS or another computer, or to a folder on
the server (`BACKUP_FOLDER` in `.env`). It holds:

- `videos/`, `thumbnails/` and `tags/`: one file for each clip, by camera.
  These three names can be changed on the page.
- `photos/`, `highlights/`, and `settings/` with the last ten versions.
- `clips.csv`, every clip with its tags and description, and
  `clips_index.json`, which the app needs to restore.

Clips deleted from the app stay in the backup, so it only grows. Accounts,
passwords, keys, `.env` and `ntfy/` are never in it; use the Backup page for
the keys. If a backup fails it is tried twice more, half an hour apart, and
then admins get an alert. "Restore from this backup" shows what is in it on
the Backup page before anything changes.

A folder on an external drive has to be there whenever the app starts, or
Docker may refuse to start the app. A network drive has no such problem.

## What to copy

| Source (project root) | In the backup as | Why it matters |
|---|---|---|
| `data/blink_tokens.json` | `data/blink_tokens.json` | The Blink session. Without it the next restart asks for a one-time code. |
| `data/accounts/` | same | App users (admin) and login sessions. |
| `data/ai/settings.json` | same | AI settings. |
| `data/notifications_state.json` | same | Notification poller position. |
| `data/recording/state.json` | same | Recording scheduler state. |
| `data/photos/` | same | Regular photos, kept by day. |
| `data/certs/` | same | The https certificate that phones trust. |
| `data/highlights/` | same | Highlight videos. They can be made again, so only `settings.json` needs a copy. |
| `data/clips/` | same | Cached clip MP4s/thumbnails. |
| `ntfy/` (whole folder) | `ntfy/` | ntfy users/topics database. |
| `.env` | not copied (stays in the project root) | Admin credentials, Blink credentials, ntfy user. Keep it safe separately; it is required to restore. |

The webapp container mounts only `./data`, so `data/` plus `.env` is the
minimum. ntfy matters only if you also want phone alerts back.

## Restore onto a fresh install

```bash
cd ~/blinklocal
docker compose down
mv data data-old; mv ntfy ntfy-old    # skip this if they don't exist
cp -R data-backup-<date>/data .
cp -R data-backup-<date>/ntfy .
# .env must already be in place
docker compose up -d --build
```

Delete `data-old` and `ntfy-old` once everything works.

## Permissions on a Mac (Docker Desktop)

The webapp container runs as root, and Docker Desktop's file sharing maps
files to the Mac user's uid. If you restore onto a fresh install and the
container fails to start with permission errors, fix ownership of the copied files:

```bash
sudo chown -R 501:20 data ntfy
docker compose up -d --build webapp
```

(501 is the first Mac user's uid, 20 the `staff` group; adjust if restoring under a
different user. `docker compose down -v` is safe: this stack has no named
volumes, so it deletes nothing.)

## Consistent snapshot while the app is running

The app writes `data/` while running (tokens are refreshed, state files
updated), so a truly consistent copy needs the app stopped for the copy.
This takes the app down for a few seconds:

```bash
cd ~/blinklocal \
  && docker compose stop webapp \
  && rm -rf data-backup-$(date +%Y%m%d) \
  && mkdir -p data-backup-$(date +%Y%m%d) \
  && cp -R data ntfy data-backup-$(date +%Y%m%d)/ \
  && docker compose start webapp
```

A copy taken while it runs is fine in practice: the only
file that changes under normal use is `blink_tokens.json`, and blinkpy
rewrites it atomically enough that a copy taken between writes is a valid
token. If in doubt, take a fresh copy right before any risky operation.
