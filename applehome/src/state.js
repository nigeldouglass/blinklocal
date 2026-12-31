/* The private state folder: settings, token, pairing keys and lock.
 *
 *   config.json     the app's address and options
 *   app-ca.pem      the app's certificate authority, for https
 *   token           the access token, alone in its file
 *   identity.json   what Apple Home knows this bridge by
 *   homekit/        HAP-NodeJS: keys of the homes it is paired with
 *   shown.json      the last accessories shown, for a start without the app
 *   status.json     how it is doing, for the status scripts
 *   running.lock    which copy is using this folder
 *   logs/
 *
 * Folders are 0700 and files 0600. Whoever has this folder can pose as
 * the bridge, so it stays out of git and belongs in the backups. */

import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const PROJECT_DATA = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../data");
const PORT = 47218;
const LOCK_EVERY_MS = 10000;
const LOCK_STALE_MS = 45000;

/* In the project's own data folder when there is one, so that a backup of
 * it includes the pairing. Anywhere else it is up to the owner. */
export function stateFolder(env = process.env, projectData = PROJECT_DATA) {
  if (env.BLINK_APPLE_HOME_STATE) return path.resolve(env.BLINK_APPLE_HOME_STATE);
  if (fs.existsSync(projectData)) return path.join(projectData, "applehome-bridge");
  return path.join(os.homedir(), ".local", "state", "blink-apple-home");
}

export function prepare(dir) {
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  for (const each of ["", "homekit", "logs"]) {
    const full = path.join(dir, each);
    fs.mkdirSync(full, { recursive: true, mode: 0o700 });
    fs.chmodSync(full, 0o700);
  }
}

export function readJson(dir, name) {
  try {
    const data = JSON.parse(fs.readFileSync(path.join(dir, name), "utf8"));
    return data && typeof data === "object" && !Array.isArray(data) ? data : null;
  } catch (e) {
    if (e.code === "ENOENT" || e instanceof SyntaxError) return null;
    throw e;
  }
}

export function writePrivate(dir, name, text) {
  const tmp = path.join(dir, `.${name}.${process.pid}.tmp`);
  fs.writeFileSync(tmp, text, { mode: 0o600 });
  fs.chmodSync(tmp, 0o600);
  fs.renameSync(tmp, path.join(dir, name));
}
export const writeJson = (dir, name, data) => writePrivate(dir, name, JSON.stringify(data, null, 2) + "\n");

export function readToken(dir) {
  try { return fs.readFileSync(path.join(dir, "token"), "utf8").trim(); } catch { return ""; }
}

/* ------------------------------------------------------ the app's address */

export function isLoopback(hostname) {
  const h = hostname.replace(/^\[|\]$/g, "").toLowerCase();
  return h === "localhost" || h === "::1" || /^127\.\d+\.\d+\.\d+$/.test(h);
}

/* The token crosses the network with every request, so plain http is for
 * this computer only. Throws with a message for people. */
export function appAddress(value) {
  let url;
  try { url = new URL(String(value).trim()); } catch { throw new Error(`"${value}" is not an address. It looks like https://192.168.1.10:9443`); }
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) {
    throw new Error("The address must start with https:// or http://");
  }
  if (url.protocol === "http:" && !isLoopback(url.hostname)) {
    throw new Error("Plain http only works when the app is on this computer (http://127.0.0.1:8090). "
      + "From another computer use the app's https address, so nobody on the network can read the token.");
  }
  return url.origin;
}

/* ------------------------------------------------------ identity */

/* Codes the HomeKit specification rules out, and the examples everybody
 * has seen. */
export function goodCode(digits) {
  return !/^(\d)\1{7}$/.test(digits) && !["12345678", "87654321", "03145154", "11122333"].includes(digits);
}

function newCode() {
  for (;;) {
    const d = String(crypto.randomInt(0, 1e8)).padStart(8, "0");
    if (goodCode(d)) return `${d.slice(0, 3)}-${d.slice(3, 5)}-${d.slice(5)}`;
  }
}

function newIdentity() {
  const mac = crypto.randomBytes(6);
  mac[0] = (mac[0] & 0xfc) | 0x02;       // locally made, not a maker's address
  const letters = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";
  return {
    username: [...mac].map(b => b.toString(16).padStart(2, "0").toUpperCase()).join(":"),
    code: newCode(),
    setupId: Array.from({ length: 4 }, () => letters[crypto.randomInt(letters.length)]).join(""),
    port: PORT,
  };
}

const goodIdentity = i => i && /^([0-9A-F]{2}:){5}[0-9A-F]{2}$/.test(i.username)
  && /^\d{3}-\d{2}-\d{3}$/.test(i.code) && /^[0-9A-Z]{4}$/.test(i.setupId) && Number.isInteger(i.port);

/* Made once. A damaged file is never quietly replaced once a home has
 * been paired: that would look like a new bridge and lose the rooms. */
export function identity(dir) {
  const file = path.join(dir, "identity.json");
  const known = readJson(dir, "identity.json");
  if (goodIdentity(known)) return known;
  if (fs.existsSync(file) || fs.readdirSync(path.join(dir, "homekit")).some(f => f.startsWith("AccessoryInfo."))) {
    throw new Error("identity.json is missing or damaged. Put it back from a backup of the state folder. "
      + "To start again as a new bridge, run the start script with --forget-homes.");
  }
  const made = newIdentity();
  writeJson(dir, "identity.json", made);
  return made;
}

/* A new bridge as far as Apple Home is concerned. The app's address and
 * token stay. */
export function forgetHomes(dir) {
  fs.rmSync(path.join(dir, "homekit"), { recursive: true, force: true });
  for (const f of ["identity.json", "shown.json"]) fs.rmSync(path.join(dir, f), { force: true });
  prepare(dir);
}

/* Where this copy runs. A state folder that has moved changes it, and the
 * app uses it to tell a restart from a second copy. */
export function place(dir, hostname = os.hostname()) {
  let real = dir;
  try { real = fs.realpathSync(dir); } catch { /* new folder */ }
  return crypto.createHash("sha256").update(`${hostname}\0${real}`).digest("hex").slice(0, 24);
}

/* ------------------------------------------------------ one copy per folder */

/* A file touched every few seconds, because a process id means nothing
 * to a copy in a container. */
export class Lock {
  constructor(dir, { instance, now = Date.now, hostname = os.hostname(), pid = process.pid } = {}) {
    this.file = path.join(dir, "running.lock");
    this.me = { instance, hostname, pid };
    this.now = now;
    this.timer = null;
  }

  holder() {
    try {
      const held = JSON.parse(fs.readFileSync(this.file, "utf8"));
      const age = this.now() - fs.statSync(this.file).mtimeMs;
      return { ...held, age };
    } catch { return null; }
  }

  busy() {
    const held = this.holder();
    if (!held || held.instance === this.me.instance || held.age > LOCK_STALE_MS) return null;
    /* Same computer and no such process, or our own number from before a
     * container restarted: it was stopped without tidying up. */
    if (held.hostname === this.me.hostname && !held.container && !process.env.BLINK_APPLE_HOME_CONTAINER) {
      if (held.pid === this.me.pid) return null;
      try { process.kill(held.pid, 0); } catch (e) { if (e.code === "ESRCH") return null; }
    }
    return held;
  }

  /* True when this copy now has the folder. */
  take() {
    if (this.busy()) return false;
    try { fs.unlinkSync(this.file); } catch { /* none */ }
    try {
      const container = process.env.BLINK_APPLE_HOME_CONTAINER ? true : undefined;
      fs.writeFileSync(this.file, JSON.stringify({ ...this.me, container }), { flag: "wx", mode: 0o600 });
    } catch (e) {
      if (e.code === "EEXIST") return false;      // another copy was quicker
      throw e;
    }
    return true;
  }

  /* onLost: another copy took over while this computer was asleep. */
  keep(onLost) {
    this.timer = setInterval(() => {
      const held = this.holder();
      if (held && held.instance !== this.me.instance) {
        clearInterval(this.timer);
        onLost(held);
        return;
      }
      const t = new Date();
      try { fs.utimesSync(this.file, t, t); } catch { this.take(); }
    }, LOCK_EVERY_MS);
    this.timer.unref();
  }

  release() {
    clearInterval(this.timer);
    if (this.holder()?.instance === this.me.instance) fs.rmSync(this.file, { force: true });
  }
}
