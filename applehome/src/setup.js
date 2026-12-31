/* Asks for the app's address and the token, tries them, and saves them.
 *
 *   node src/setup.js                                     asks
 *   node src/setup.js --app URL [--ca FILE] < token.txt   token on stdin
 *
 * The token is never taken from the command line, where other people on
 * the computer could see it. */

import fs from "node:fs";
import path from "node:path";
import readline from "node:readline";
import { parseArgs } from "node:util";

import * as store from "./state.js";
import { App } from "./api.js";

function ask(question, { hidden = false } = {}) {
  return new Promise(resolve => {
    const rl = readline.createInterface({ input: process.stdin, output: process.stdout, terminal: true });
    rl.question(question, answer => { rl.close(); if (hidden) process.stdout.write("\n"); resolve(answer.trim()); });
    if (hidden) rl._writeToOutput = () => {};
  });
}

export async function setup({ dir, app, caFile, token, connect = c => new App(c) }) {
  const origin = store.appAddress(app);
  let ca = null;
  if (origin.startsWith("https:")) {
    if (!caFile) throw new Error("An https address needs the app's certificate authority file: data/certs/ca.pem in the app's folder.");
    ca = fs.readFileSync(caFile, "utf8");
    if (!ca.includes("BEGIN CERTIFICATE") || ca.includes("PRIVATE KEY")) throw new Error(`${caFile} is not a certificate. Use ca.pem, not a .key file.`);
  }
  if (!/^bah_[\w-]{20,}$/.test(token)) throw new Error("That is not a bridge token. It starts with bah_ and is shown once in Settings, Apple Home.");
  const answer = await connect({ origin, token, ca }).check();
  store.prepare(dir);
  if (ca) store.writePrivate(dir, "app-ca.pem", ca);
  const old = store.readJson(dir, "config.json") ?? {};
  store.writeJson(dir, "config.json", { ...old, app: origin });
  store.writePrivate(dir, "token", token + "\n");
  store.identity(dir);
  return answer;
}

async function run() {
  process.umask(0o077);
  const { values } = parseArgs({ options: { app: { type: "string" }, ca: { type: "string" } } });
  const dir = store.stateFolder(), people = process.stdin.isTTY;
  const known = store.readJson(dir, "config.json")?.app ?? "http://127.0.0.1:8090";
  const app = values.app || (people && await ask(`The app's address [${known}]: `)) || known;
  const origin = store.appAddress(app);
  let caFile = values.ca;
  if (origin.startsWith("https:") && !caFile) {
    const nearby = [path.join(dir, "app-ca.pem"), path.resolve(dir, "../certs/ca.pem")].find(f => fs.existsSync(f)) ?? "";
    caFile = (people && await ask(`The app's certificate file, ca.pem [${nearby}]: `)) || nearby;
  }
  /* Moved here from another computer: the token it had still works. */
  const had = store.readToken(dir);
  const token = (people ? await ask(`Token from Settings, Apple Home (it won't show as you paste${had ? "; press Return to keep the one saved" : ""}): `, { hidden: true })
    : fs.readFileSync(0, "utf8").trim()) || had;
  const answer = await setup({ dir, app, caFile, token });
  console.log(`The app accepted the token. Saved in ${dir}`);
  if (!answer.enabled) console.log("Apple Home is still off in the app: turn it on in Settings, Apple Home.");
  if (path.basename(path.dirname(dir)) !== "data") console.log("This folder is not in the app's own data folder, so add it to your backups: it holds the pairing with your home.");
}

if (process.argv[1] && fs.realpathSync(process.argv[1]) === fs.realpathSync(new URL(import.meta.url))) {
  run().catch(e => { console.error(e.message); process.exitCode = 1; });
}
