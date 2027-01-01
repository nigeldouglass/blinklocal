<p align="center">
  <img src="server/app/static/icons/logo.svg" alt="BlinkLocal logo" width="112" height="112">
</p>

<h1 align="center">BlinkLocal</h1>

<p align="center">
  Your Blink cameras, on your own computer.<br>
  Every clip, live view, alerts and AI tags, without a Blink subscription.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-MIT-0E8F7E" alt="Licence: MIT"></a>
  <img src="https://img.shields.io/badge/runs%20in-Docker-555" alt="Runs in Docker">
  <img src="https://img.shields.io/badge/python-3.12-555" alt="Python 3.12">
  <img src="https://img.shields.io/badge/unofficial-not%20made%20by%20Blink-555" alt="Unofficial: not made by Blink or Amazon">
</p>

<p align="center">
  <a href="#screenshots">Screenshots</a> ·
  <a href="#what-it-does">Features</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#install">Install</a> ·
  <a href="#use-it-from-phones-and-other-computers">Phones</a> ·
  <a href="#using-the-app">Using the app</a> ·
  <a href="#optional-extras">Extras</a> ·
  <a href="#settings-in-env">Settings</a> ·
  <a href="#if-something-is-wrong">Problems</a> ·
  <a href="#privacy-and-security">Privacy</a> ·
  <a href="#help-and-contributing">Contributing</a>
</p>

---

BlinkLocal is a self-hosted web app for Blink cameras. It runs in Docker on a computer at home and copies the clips from the USB drive in your sync module. Everyone in the family signs in with their own account, on a phone or a computer.

This is an unofficial project. It isn't made, approved or supported by Blink or Amazon, and Blink is their trademark. It uses [blinkpy](https://github.com/fronzbot/blinkpy), which works out how Blink's own app talks to its servers, so a change on their side can break it. It doesn't unlock anything from Blink's subscription plans.

## Screenshots

The pictures use demo data, with plain colours in place of camera pictures.

### On a computer

![The Home page, with the latest sightings, live cameras and highlights](screenshots/home.jpg)

| Library | Cameras |
|---|---|
| ![The clip list and timeline, with a clip open beside them](screenshots/library.jpg) | ![The cameras, with batteries, temperatures and last clips](screenshots/cameras.jpg) |

### On a phone

![Home, Library and Settings on a phone](screenshots/phone.jpg)

## What it does

**Clips**

- A library of every clip, searched by word, camera, tag or date, with favourites.
- A timeline above the list, with a line for each camera. Swipe back to the oldest clip. It follows the filters you choose.
- A **Sync now** button that asks the USB drive for new clips, and the time of the last check.
- Clips recorded close together, by one camera or several, are shown and played as one Moment. The gap is 45 seconds unless you change it. Share it as one video or as one per camera, cut to what Messages takes or whole.
- Play clips, Moments and highlights slower, or at up to four times the speed.
- Tag, share, download or delete several clips at once.
- AI tags and a one-sentence description for each clip, from a model at home or an online one. Optional.
- A diary of animal visits: which animals, on which cameras, at what hours, and trends by week.
- Two highlight videos a day, one of the day and one overnight, and regular photos that can be joined into a video of the season.

**Cameras**

- Live view with sound, and recording into the library.
- Arming for the whole system or one camera, by hand or on a weekly schedule.
- Night vision, and the alerts Blink's own app sends.
- A list of cameras that mostly record nothing, with ideas for what to change.

**Alerts**

- Phone alerts through ntfy or Home Assistant, with a picture and the AI's description.
- Each person chooses their own cameras, subjects and quiet hours.
- Alerts for people at odd hours, and for an animal that stops turning up.
- With an AI connected: alerts for what you describe, such as "a fox near the gate", and a morning summary of the night's animals.

**Running it**

- Admin and family accounts.
- Sign in to Blink from the app, so your Blink password doesn't have to be saved in a file.
- A zip backup to download, automatic backups to a network drive or folder, and restore from either.
- A health page for the cameras, batteries, USB drive, server, AI and alerts.
- Help inside the app, with a search box.

The pictures show made-up data. The coloured panels stand in for camera pictures.

## How it works

```mermaid
flowchart LR
  cams[Blink cameras] --> sync[Sync module and USB drive]
  sync <--> blink["Blink's servers"]
  blink <--> app[BlinkLocal on your computer]
  app --> web[Phones and browsers]
  app --> ntfy[ntfy] --> phone[Phone alerts]
  app -. optional .-> ai[AI model]
  app -. optional .-> home[Home Assistant and Apple Home]
```

The cameras record to the USB drive as usual. The app signs in to your Blink account, asks the sync module for each new clip, and keeps a copy on your computer. Clips travel through Blink's servers on the way, as they do in Blink's own app.

## What you need

- A Blink account and cameras.
- A Blink sync module with a USB drive in it. The library is built from the clips Blink saves there. Clips kept only in Blink's cloud aren't shown.
- A computer that stays on, with [Docker](https://docs.docker.com/get-started/get-docker/) and Docker Compose. It has been run on a Mac with Docker Desktop.
- Disk space for the clips. The limit is 50 GB unless you change it in the app.

Live view was built and tested with battery cameras. Other Blink models may not support everything.

## Install

1. Download the code and open its folder:

   ```sh
   git clone https://github.com/nigeldouglass/blinklocal.git
   cd blinklocal
   ```

2. Make your settings file, readable only by you:

   ```sh
   cp .env.example .env
   chmod 600 .env
   ```

3. Open `.env` in a text editor and fill in:

   | Line | What to put |
   |---|---|
   | `ADMIN_EMAIL`, `ADMIN_PASSWORD` | a new sign-in for this app, of your own choice |
   | `NTFY_USER`, `NTFY_PASSWORD` | a new name and password for the alert server. Docker won't start without them |
   | `TZ` | your time zone, such as `Europe/London` |

4. Build and start it:

   ```sh
   docker compose up -d --build
   ```

5. Open `http://localhost:8090` and sign in with `ADMIN_EMAIL` and `ADMIN_PASSWORD`.
6. On the Home page, sign in with the email and password from the Blink app. If Blink sends a one-time code, type it there too. The app then stays signed in, and doesn't save your password.
7. Check **Settings, System health**. It says what to do about anything that isn't working.

The first clips take a while to appear, because the sync module sends them one at a time.

If you'd rather not type your Blink sign-in on the page, put it in `.env` as `BLINK_EMAIL` and `BLINK_PASSWORD` before step 4.

## Use it from phones and other computers

Only the computer it runs on can open the app at first. To let the rest of your home network in, set these in `.env`:

```sh
SERVER_IP=192.168.1.10     # this computer's address on your network
WEBAPP_BIND=0.0.0.0        # the app
NTFY_BIND=0.0.0.0          # alerts to phones
```

Then run `docker compose up -d`. Give the computer a fixed address in your router, so this keeps working.

| Address | Use |
|---|---|
| `http://192.168.1.10:8090` | any browser |
| `https://192.168.1.10:9443` | phones. Sharing clips needs https |

### Trust the certificate

Every install makes its own certificate the first time it starts, so browsers warn about it until you trust it. On an iPhone or iPad:

1. In Safari, open the https address and sign in.
2. Open `/api/certs/ca.mobileconfig` at the same address and allow the download.
3. In the iPhone's Settings, install the profile.
4. Go to General, About, Certificate Trust Settings, and turn it on.

**Settings, Phone set-up** in the app has these steps too. The app renews the certificate and follows a new `SERVER_IP` by itself, and phones don't need to trust it again.

### Add it to your Home Screen

BlinkLocal then opens from its own icon and fills the screen. Trust the certificate first.

- **iPhone or iPad:** open the https address in Safari, tap Share, then **Add to Home Screen**.
- **Android:** open it in Chrome, tap the menu, then **Add to Home screen** or **Install app**.

Sign in once more from the new icon.

### Alerts on phones

Each person opens **Settings, Phone set-up** and presses **Set up my phone**. That makes a private channel for the free ntfy app, with its own password. Send a test alert, then choose what to hear about in **What to alert**.

iPhone alerts can be hours late unless `.env` has `NTFY_UPSTREAM=https://ntfy.sh`. ntfy then sends a message number and a scrambled channel name to ntfy.sh for each alert, but not its words or picture.

## Using the app

The app has four pages: Home, Cameras, Library and Settings. Home shows the latest sightings, the cameras, the newest highlight video and anything that needs your attention.

- **Check for new clips:** press **Sync now** on Home, or the round arrow in the Library. In the app on your Home Screen you can also pull the page down. The time of the last check is under the title.
- **Watch live:** press a camera's picture on Home or Cameras. One camera plays at a time, and Blink ends a live view after about five minutes. **Record** keeps it in the library.
- **Find a clip:** open the Library and type a camera, a tag or a few words. Filters narrow it by camera, by what was seen and by date.
- **Look back:** swipe the timeline above the list, drag the bar under it or use its arrows to go to earlier days. Tap it to see the clip at that time. Pinch it, press **+** or **−**, or hold Ctrl or Cmd and scroll with a mouse to zoom in to a few hours or out to every day. **One day** shows a single day.
- **See which animals visit:** open **Diary** in the Library. Choose an animal to see where and when it was noted, and every visit.
- **Get a new camera picture:** press the three dots under the camera on the Cameras page. Motion detection for that camera is there too.
- **Change several clips:** press **Select** in the Library, tick them, and choose from the bar at the bottom.
- **Keep a clip:** press its star. Favourites aren't cleared to make space.
- **Arm or disarm:** use the Cameras page, or set times in **Settings, Arming schedule**.
- **Add someone:** use **Settings, Family accounts**. Family can watch, record, tag, share and choose their own alerts. Only admins can arm, delete, change shared settings or manage accounts.

The app never deletes anything from the USB drive or your Blink account. **Settings, Help** answers more questions.

### What is in Settings

| Group | Pages |
|---|---|
| Account | Sign-in, Blink account, Family accounts, Appearance, About this app |
| Alerts | What to alert, Alerts by camera, Packages, Unusual activity, Alerts by description and Morning summary (both only while an AI is connected), Quiet hours, Phone set-up, Alerts for everyone, Alerts from the Blink app |
| Cameras and clips | Camera pictures, Regular photos, Saving clips, Clip pictures, Moments, Copies for sharing, Highlights, Arming schedule, USB drive |
| AI | Tags and summaries, Tags the AI can use, AI server, Models, Tag older clips, Learning from corrections |
| Smart home | Home Assistant, Apple Home |
| System | System health, Wasted recordings, Backup, Automatic backup |

Some pages are for admins only.

## Optional extras

### AI tags and descriptions

Without an AI model, clips still copy, play and alert, but have no tags or descriptions. The Ask AI buttons only show once a model is set up.

1. For a model at home, run a server that speaks the OpenAI API, such as Ollama or LM Studio, with a model that can read pictures. Put its address in **Settings, AI server**. From inside Docker Desktop, the same computer is `http://host.docker.internal` and the port.
2. For an online model, add one from OpenAI, Anthropic, Google Gemini or OpenRouter in **Settings, Models**, with your own API key. The company may charge you. Pictures from clips go to it only after an admin agrees on that page.
3. In **Tags and summaries**, say where your cameras are and which animals visit. It helps the AI guess less.
4. Use **Tag older clips** for the ones saved before you set it up.

Searching by description needs an embedding model, and that always runs at home.

### Home Assistant

In Home Assistant, make a long-lived access token from an administrator's profile. Enter it with the address in **Settings, Home Assistant**. Use an IP address, because `.local` names may not work inside Docker. Each person then picks their own devices for alerts. The app also gives Home Assistant sensors for each camera and an event for each new clip.

### Apple Home

A small bridge shows the cameras in Apple's Home app: movement, live view with sound, battery and, if you allow it, arming. It needs a Linux computer, a Raspberry Pi or a Mac that stays on. [applehome/README.md](applehome/README.md) has the steps.

## Settings in .env

Run `docker compose up -d` after changing any of these.

| Name | Needed | What |
|---|---|---|
| `BLINK_EMAIL`, `BLINK_PASSWORD` | no | your Blink sign-in. Leave them blank to sign in on the Home page |
| `BLINK_OTP` | no | leave blank and type the code in the app |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | yes | the first admin account, made on the first start |
| `NTFY_USER`, `NTFY_PASSWORD` | yes | the alert server's own admin account |
| `SERVER_IP` | for phones | this computer's address on your network |
| `WEBAPP_BIND`, `NTFY_BIND` | for phones | `0.0.0.0` lets the network in. `127.0.0.1`, the default, doesn't |
| `WEBAPP_PORT`, `WEBAPP_HTTPS_PORT` | no | the app's ports. 8090 for http and 9443 for https when left out |
| `NTFY_PORT` | no | the alert server's port. 8091 when left out |
| `NTFY_UPSTREAM` | no | `https://ntfy.sh` for prompt iPhone alerts |
| `NTFY_PUBLIC_URL` | no | the address phones use for ntfy, if it isn't `SERVER_IP` and `NTFY_PORT` |
| `APP_URL` | no | the address alerts open, if it isn't `SERVER_IP` and `WEBAPP_PORT` |
| `TZ` | no | your time zone. UTC when left out |
| `DATA_FOLDER`, `NTFY_FOLDER` | no | where the app and ntfy keep their files. The default is `data` and `ntfy` in this folder |
| `BACKUP_FOLDER` | no | where backups to "a folder on the server" go. The default is `backups` in this folder |

## Back up, update and remove

**Back up.** **Settings, Backup** makes a zip of what you choose. **Automatic backup** copies anything new to a network drive or folder every few hours or days. Neither includes `.env` or the `ntfy` folder, so copy those yourself. [BACKUP.md](BACKUP.md) has the details and how to restore.

**Update.** This stops a live view, a recording or tagging for about a minute, so check that none is going first:

```sh
docker tag blinklocal-webapp blinklocal-webapp:before    # a way back
git pull
docker compose up -d --build
```

Open pages reload themselves. To go back, run `docker tag blinklocal-webapp:before blinklocal-webapp`, then `docker compose up -d`. The image is named after the folder, so change `blinklocal` if yours has another name.

**Remove.** `docker compose down` stops it and removes the containers. Your clips and settings stay in `data` until you delete that folder.

## If something is wrong

| Problem | What to do |
|---|---|
| Docker says `NTFY_USER is required` | Fill in `NTFY_USER` and `NTFY_PASSWORD` in `.env` |
| Docker says a port is already in use | Change `WEBAPP_PORT`, `WEBAPP_HTTPS_PORT` or `NTFY_PORT` in `.env`, then use the new number in the addresses |
| It isn't signed in to Blink | An admin can sign in again in **Settings, Blink account**. Blink may send a code |
| No clips appear | Press **Sync now** on Home. If it says the USB drive didn't answer, check that the USB drive is in the sync module, and that local storage is on in the Blink app |
| A phone can't open the app | Check `SERVER_IP` and `WEBAPP_BIND`, that the phone is on the same network, and the computer's firewall |
| Sharing doesn't work on a phone | Use the https address and trust the certificate |
| iPhone alerts are late | Set `NTFY_UPSTREAM=https://ntfy.sh` |
| Clips have no tags | Test the connection in **Settings, AI server**, then use **Tag older clips** |
| A network drive isn't found | Use its address in numbers, not a name ending in `.local` |

**Settings, System health** covers most other problems. The log is in `docker compose logs webapp`. Take out email addresses, camera names and home addresses before you post any of it.

## Privacy and security

- Don't open the app or ntfy to the internet. To use them away from home, connect to your home network with a VPN.
- `.env` and `data` hold passwords, sign-ins and your clips. Git ignores both. Never post them.
- The app talks to Blink's servers. Nothing else leaves your home unless you turn it on: an online AI model, prompt iPhone alerts, or a service you add to Home Assistant.
- ntfy uses plain http on your home network. It refuses anyone without a password, but alert pictures only need their address, which is long and random. They are deleted after 12 hours.
- Each install makes its own certificate authority. Only trust the one from your own server, and keep `data/certs` private.

## Help and contributing

Look in **Settings, Help** first, then the table above. For a bug or an idea, open an issue. [CONTRIBUTING.md](CONTRIBUTING.md) says what to include and how to send a change. Report security problems privately, as [SECURITY.md](SECURITY.md) explains.

## For developers

To look around without cameras, add `?mock=1` to the address, as in `http://localhost:8090/?mock=1`. It shows made-up data and changes nothing.

| Service | Port | What |
|---|---|---|
| webapp | 8090 (http), 9443 (https) | the app and its API |
| ntfy | 8091 | alerts to phones |

These are the defaults. `.env` can change them.

### Code

Python 3.12 with FastAPI and [blinkpy](https://github.com/fronzbot/blinkpy) 0.27.0. The pages are plain JavaScript with no build step.

| Folder in `server/app` | What |
|---|---|
| `main.py` | puts everything together |
| `blink_client.py`, `blinkloop.py` | the one Blink session and the thread all its calls run on |
| `account/` | accounts, sign-in, who may change what |
| `clips/` | the clip list, copies, pictures, share copies, Moments, favourites, deleting |
| `recording/` | copying new clips and clearing space |
| `liveview/` | live view and recording it |
| `camthumbs/` | camera pictures |
| `ai/` | models, tagging, tagging older clips, search by description |
| `diary/` | counting animal visits |
| `notifications/` | noticing events, deciding who hears about them, ntfy |
| `homeassistant/` | alerts, sensors and events |
| `photos/`, `highlights/` | regular photos and season videos, daily highlight videos |
| `usbdrive/`, `blinksettings/` | ejecting the USB drive, night vision and Blink's own alerts |
| `wasted/` | cameras that mostly record nothing |
| `applehome/` | what the Apple Home bridge talks to |
| `backup/`, `restore/` | the zip to download, and putting one back |
| `autobackup/` | automatic backups to a network drive or folder |
| `arming/` | arming and its schedule |
| `health/` | the health page and lasting problems |
| `static/` | the pages: `views.js`, `settings.js`, `app.js` and one file per larger feature |

Two rules for new code: never call Blink's endpoints that delete clips or format the drive, and run every blinkpy call through `blinkloop`.

### Tests

The tests are in `server/tests`, in the same folders as the code they cover. You need Python 3.12. The page tests also need Node, and the video tests need ffmpeg. From `server/`:

```sh
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
DATA_DIR=$(mktemp -d) TZ=Europe/London .venv/bin/python -m unittest tests.test_ui_design
```

That runs one file. Give each run its own `DATA_DIR`, as above, so it can't touch real data. The bridge has its own tests: run `npm ci --ignore-scripts` and `npm test` in `applehome/`.

## Licence and credits

Made by [Nigel Douglass](https://github.com/nigeldouglass) and released under the MIT licence, see [LICENSE](LICENSE). [CREDITS.md](CREDITS.md) lists the projects it depends on.
