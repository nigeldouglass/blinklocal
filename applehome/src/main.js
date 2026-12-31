/* The Apple Home bridge: keeps in touch with the app and shows Apple Home
 * what the app says. See README.md. */

import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import * as store from "./state.js";
import { App } from "./api.js";
import { captureConsole, createLog } from "./log.js";
import { abilities, findFfmpeg } from "./media.js";

const VERSION = JSON.parse(fs.readFileSync(new URL("../package.json", import.meta.url))).version;
/* Without the app for this long, Home shows "No Response". */
const LOST_MS = 60000;
const sleep = ms => new Promise(r => setTimeout(r, ms));

export class Bridge {
  constructor({ dir, log, localOnly = false, connect = config => new App(config) }) {
    Object.assign(this, { dir, log, localOnly, connect });
    this.instance = crypto.randomBytes(12).toString("hex");
    this.place = store.place(dir);
    this.stopping = false;
    this.problem = null;
    this.answered = 0;
  }

  /* Everything a start needs. Throws with a message for people. */
  async load() {
    const config = store.readJson(this.dir, "config.json");
    const token = store.readToken(this.dir);
    if (!config?.app || !token) throw new Error("This bridge has not been set up. Run the set-up script first (see README.md).");
    const origin = store.appAddress(config.app);
    let ca = null;
    if (origin.startsWith("https:")) {
      try { ca = fs.readFileSync(path.join(this.dir, "app-ca.pem"), "utf8"); } catch { /* App says so */ }
    }
    this.identity = store.identity(this.dir);
    this.app = this.connect({ origin, token, ca });
    this.can = await abilities(findFfmpeg()).catch(e => {
      this.log.error(`no live view: ${e.message}. Pictures and sensors still work`);
      this.problem = "ffmpeg is missing on the bridge's computer, so live view doesn't work.";
      return { ffmpeg: null, sound: "none", picture: null };
    });
    /* Loaded here so that the tests can keep it local first. */
    const { default: hap } = await import("@homebridge/hap-nodejs");
    if (this.localOnly) (await import("./localonly.js")).stayLocal();
    hap.HAPStorage.setCustomStoragePath(path.join(this.dir, "homekit"));
    const { Home } = await import("./home.js");
    this.home = new Home({ identity: this.identity, app: this.app, can: this.can, log: this.log, version: VERSION, localOnly: this.localOnly, iface: config.interface });
    this.log.info(`bridge ${VERSION}, Node ${process.versions.node}, ${process.platform} ${process.arch}, sound ${this.can.sound}`);
  }

  report() {
    return {
      version: VERSION, host: os.hostname().slice(0, 80), system: `${process.platform === "darwin" ? "macOS" : process.platform} ${process.arch}`,
      published: this.home.published, paired: this.home.paired(), sound: this.can.sound,
      ...(this.problem ? { problem: this.problem.slice(0, 200) } : {}),
      ...(this.home.setup() ? { setup: this.home.setup() } : {}),
    };
  }

  status(extra = {}) {
    try {
      store.writeJson(this.dir, "status.json", {
        at: Date.now(), pid: process.pid, host: os.hostname(), answered: this.answered, published: this.home?.published ?? false,
        paired: this.home?.paired() ?? false, sound: this.can?.sound, problem: this.problem, ...extra,
      });
    } catch (e) { this.log.warn(`status not written: ${e.message}`); }
  }

  /* Without the app, the last accessories are shown so that Home keeps
   * its rooms. Not when this folder has just moved here, though: the copy
   * it came from may still be running, and only the app can tell. */
  async startFromMemory() {
    const last = store.readJson(this.dir, "shown.json");
    if (!last?.state?.enabled || last.place !== this.place) return;
    this.home.setReachable(false);
    if (!this.home.shown) this.home.apply(last.state);
    await this.publish();
  }

  async publish() {
    try {
      await this.home.publish();
      if (this.problem?.startsWith("Apple Home:")) this.problem = null;
    } catch (e) {
      if (this.problem !== `Apple Home: ${e.message}`) this.log.error(e.message);
      this.problem = `Apple Home: ${e.message}`;
    }
  }

  async handle(answer) {
    this.answered = Date.now();
    this.home.setReachable(true);
    if (answer.state) {
      this.digest = answer.digest;
      if (answer.state.enabled) {
        const shown = this.home.apply(answer.state);
        store.writeJson(this.dir, "shown.json", { place: this.place, state: shown });
      } else {
        await this.home.unpublish("turned off in the app's settings");
      }
      this.enabled = answer.state.enabled;
    }
    this.cursor = answer.cursor;
    for (const ev of answer.events) this.home.event(ev);
    if (this.enabled) await this.publish();
  }

  async refused(e) {
    if (e.status === 409) await this.home.unpublish(e.message);
    if (e.status === 401) {
      /* Cancelled on purpose: stop showing the cameras. */
      await this.home.unpublish("the app doesn't accept this token");
    }
    this.digest = this.cursor = undefined;
  }

  async run() {
    let wait = 0, said = null;
    while (!this.stopping) {
      const started = Date.now();
      try {
        await this.handle(await this.app.sync({
          instance: this.instance, place: this.place, cursor: this.cursor, digest: this.digest, report: this.report(),
        }));
        if (said) this.log.info("the app answers again");
        said = null;
        wait = 250;     // the app holds the request open, so this is no hurry
      } catch (e) {
        if (this.stopping) break;
        if (e.message !== said) this.log.warn(`the app: ${e.message}`);
        said = e.message;
        if ([401, 409].includes(e.status)) await this.refused(e);
        /* Only when the app can't be asked, or a second copy would show
         * itself until it was told not to. */
        else if (!this.answered && !this.home.published) await this.startFromMemory();
        wait = Math.min(Math.max(1000, wait * 2), 30000);
        if (Date.now() - (this.answered || started) > LOST_MS) this.home.setReachable(false);
      }
      this.status({ error: said });
      await sleep(wait);
    }
  }

  /* Timers stop while a computer sleeps. Any live view is long over, and
   * Home's side of it too. */
  watchForSleep() {
    let last = Date.now();
    setInterval(() => {
      const gap = Date.now() - last;
      last = Date.now();
      if (gap < 40000) return;
      this.log.info(`this computer was asleep for ${Math.round(gap / 60000)} min`);
      for (const c of this.home.cameras.values()) c.delegate.closeAll("this computer was asleep");
    }, 5000).unref();
  }

  async stop(why) {
    if (this.stopping) return;
    this.stopping = true;
    this.log.info(`stopping: ${why}`);
    await this.home?.unpublish(why).catch(() => {});
    await this.app?.bye(this.instance).catch(() => {});
    this.status({ stopped: true });
  }
}

export async function main(argv = process.argv.slice(2)) {
  const [major, minor] = process.versions.node.split(".").map(Number);
  if (major < 22 || (major === 22 && minor < 12)) { console.error(`Node 22.12 or newer is needed; this is ${process.versions.node}.`); return 1; }
  process.umask(0o077);
  const dir = store.stateFolder();
  store.prepare(dir);
  const quiet = argv.includes("--quiet");
  const log = createLog(path.join(dir, "logs", "bridge.log"), { echo: !quiet });
  captureConsole(log);

  const bridge = new Bridge({ dir, log, localOnly: process.env.BLINK_APPLE_HOME_LOCAL_ONLY === "1" });
  const lock = new store.Lock(dir, { instance: bridge.instance });
  let ending = null;
  const finish = (why, code = 0) => {
    ending ??= (async () => {
      setTimeout(() => process.exit(code || 1), 8000).unref();
      await bridge.stop(why);
      lock.release();
      process.exit(code);
    })();
    return ending;
  };
  for (const s of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(s, () => finish("asked to stop"));
  /* The service starts it again, from a clean state. */
  process.on("uncaughtException", e => { log.error(`unexpected: ${e.stack}`); finish("an error", 1); });
  process.on("unhandledRejection", e => { log.error(`unexpected: ${e?.stack || e}`); finish("an error", 1); });

  for (let told = false; !lock.take(); await sleep(10000)) {
    if (!told) log.warn(`another copy (on ${lock.busy()?.hostname ?? "this computer"}) is using ${dir}. Waiting for it to stop`);
    told = true;
  }
  if (argv.includes("--forget-homes")) {
    store.forgetHomes(dir);
    log.info("the pairing was removed. Remove the old bridge in Apple Home too, then start the bridge");
    lock.release();
    return 0;
  }
  lock.keep(() => finish("another copy has taken over this folder", 1));
  try {
    await bridge.load();
  } catch (e) {
    log.error(e.message);
    lock.release();
    /* A service would otherwise start it again at once, for ever. */
    if (quiet || process.env.BLINK_APPLE_HOME_CONTAINER) await sleep(30000);
    return 1;
  }
  bridge.watchForSleep();
  await bridge.run();
  await ending;
  return 0;
}

if (process.argv[1] && fs.realpathSync(process.argv[1]) === fs.realpathSync(new URL(import.meta.url))) {
  main().then(code => { process.exitCode = code; if (code) process.exit(code); });
}
