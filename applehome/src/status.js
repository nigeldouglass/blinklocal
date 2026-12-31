/* How the bridge is doing, from status.json. With --health it only sets
 * the exit code: 0 while it is running, whatever the app is doing. */

import fs from "node:fs";

import { readJson, stateFolder } from "./state.js";

export function describe(s, now = Date.now()) {
  if (!s) return { running: false, text: ["The bridge has not run yet."] };
  const running = !s.stopped && now - s.at < 90000;
  const ago = ms => (ms < 90000 ? "just now" : `${Math.round(ms / 60000)} min ago`);
  return {
    running,
    text: [
      running ? `Running on ${s.host}` : `Not running. Last seen ${ago(now - s.at)} on ${s.host}`,
      s.answered ? `App last answered ${ago(now - s.answered)}` : "The app has not answered yet",
      ...(s.error ? [`App: ${s.error}`] : []),
      s.published ? "Showing in Apple Home" : "Not showing in Apple Home",
      s.paired ? "Paired with a home" : "Not paired yet: Settings, Apple Home in the app has the code",
      `Sound in live view: ${s.sound ?? "not known"}`,
      ...(s.problem ? [s.problem] : []),
    ],
  };
}

if (process.argv[1] && fs.realpathSync(process.argv[1]) === fs.realpathSync(new URL(import.meta.url))) {
  const dir = stateFolder();
  const { running, text } = describe(readJson(dir, "status.json"));
  if (!process.argv.includes("--health")) console.log([...text, `State folder: ${dir}`].join("\n"));
  process.exitCode = running ? 0 : 1;
}
