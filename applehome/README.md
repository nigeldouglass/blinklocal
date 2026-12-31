# Apple Home bridge

Shows this app's Blink cameras in Apple's Home app: movement, a still picture, live view with sound, battery and temperature where Blink gives them, and, if you allow it, arming.

It is a small program that runs on a computer that is always on, on the same home network as your iPhone. It talks only to this app, with a token of its own, and never sees your Blink sign-in.

Choose one route:

| Route | For |
| --- | --- |
| [A. Docker on Linux](#a-docker-on-linux) | A Linux computer or Raspberry Pi that already has Docker |
| [B. Mac](#b-mac) | A Mac that stays on. Docker on a Mac can't do this job |
| [C. Raspberry Pi without Docker](#c-raspberry-pi-without-docker) | 64-bit Raspberry Pi OS, or another Debian-like Linux |

## Before you start

1. In the app, open **Settings, Apple Home**, choose **Make a token** and copy it. It is shown once.
2. Work out the app's address as the bridge will see it.
   - Bridge on the same computer as the app: `http://127.0.0.1:8090`
   - Bridge on another computer: the app's https address, such as `https://192.168.1.10:9443`. The app must accept connections from the network (`WEBAPP_BIND=0.0.0.0` in the app's `.env`), and the address must be the `SERVER_IP` there.
3. For https, copy `data/certs/ca.pem` from the app's folder to the bridge's computer. That file isn't secret. Don't copy the `.key` files beside it.
4. On another computer, copy this whole `applehome` folder there too, without `node_modules`:

   ```sh
   rsync -a --exclude node_modules --exclude state --exclude .env applehome data/certs/ca.pem pi@192.168.1.20:
   ```

The commands below are run inside the `applehome` folder.

## A. Docker on Linux

```sh
./docker.sh setup ../ca.pem     # leave out the file if the app is on this computer
./docker.sh start
./docker.sh status
```

The set-up asks for the address and the token. Use `sudo` if your Docker needs it. Docker restarts the bridge after a crash or a reboot. After an update, run `./docker.sh start` again.

To stop and remove it: `./docker.sh stop`

## B. Mac

```sh
brew install node ffmpeg
mac/install.sh
mac/status.sh
```

The set-up asks for the address and the token. The bridge starts when you log in, so the Mac must be logged in and must not sleep (System Settings, Energy). If macOS asks whether node may find devices on your network or accept connections, allow both. After an update, run `mac/install.sh` again.

To remove it: `mac/uninstall.sh`

## C. Raspberry Pi without Docker

You need Node 22.12 or newer. Raspberry Pi OS comes with an older one, so install the current long-term version from [nodejs.org](https://nodejs.org/en/download) for the whole computer (not with nvm). Then:

```sh
sudo apt install ffmpeg
sudo linux/install.sh ../ca.pem     # leave out the file if the app is on this computer
sudo linux/status.sh
```

The set-up asks for the address and the token. The bridge runs as its own user, `blink-apple-home`, and starts with the computer. After an update, run `sudo linux/install.sh` again.

To remove it: `sudo linux/uninstall.sh`

## Add it to Apple Home

1. In the app, open **Settings, Apple Home** and turn on **Show in Apple Home**.
2. When the bridge says it is connected, choose **Show pairing code**.
3. On your iPhone open **Home**, tap **+**, **Add Accessory**, and scan the code. Home says the accessory is uncertified: choose **Add Anyway**.

## Back up the state folder

The folder holds the pairing with your home, the token and the settings. Without it you would have to add every camera to Home again. Keep it private: whoever has it can pose as the bridge.

| Route | Folder |
| --- | --- |
| Docker | `data/applehome-bridge` in the app's folder if the bridge is beside it, otherwise `applehome/state`. The path is in `applehome/.env` |
| Mac | `data/applehome-bridge` in the app's folder if the bridge is beside it, otherwise `~/.local/state/blink-apple-home` |
| Raspberry Pi | `/var/lib/blink-apple-home` |

If it is in the app's `data` folder, a backup of `data` includes it. Anywhere else, add it to your backups.

## Move it to another computer or route

Your rooms and automations are kept if you move the state folder.

1. Stop and remove the old one, using its route above. Its state folder stays.
2. Copy the state folder to the new route's place (see the table above) before you install. For the Raspberry Pi: `sudo cp -r state-copy /var/lib/blink-apple-home`. The install scripts set its owner.
3. If the app's address is different from there, run the set-up again (`./docker.sh setup`, or delete `config.json` in the state folder before you install). Press Return when it asks for the token to keep the old one.
4. Install and start the new one.
5. Delete the old copy of the folder.

Never run two copies. If you do by mistake, the app keeps the second one out and says so in Settings, Apple Home.

## If something is wrong

- **The iPhone doesn't find the bridge.** Both must be on the same network, not a guest network. A firewall on the bridge's computer must let in TCP port 47218, UDP port 5353 and, for live view, UDP on the high ports (32768 and up).
- **No picture in live view.** Someone may be watching another camera in the app: only one can be live at a time. If it stays blank for every camera, turn on **Encode the picture again** in Settings, Apple Home.
- **Cameras say No Response.** Run the status command for your route. It says whether the app is answering.
- **The log** is in `logs/bridge.log` in the state folder.
- **To start again as a new bridge,** remove it in Apple Home first. Then stop it and run `./docker.sh forget-homes`, or in the state folder of the other routes delete `identity.json`, `shown.json` and `homekit`, and start it again.

## For developers

`npm ci --ignore-scripts`, then `npm test`. `./start.sh setup` and `./start.sh` run it in a window. `BLINK_APPLE_HOME_LOCAL_ONLY=1` keeps it off the network: it announces nothing and listens on 127.0.0.1 only.
