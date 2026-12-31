/* Live view: whatever happens, the app is told it is over and ffmpeg is
 * gone. Generated video, loopback only. */

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import dgram from "node:dgram";
import { Readable } from "node:stream";
import { test } from "node:test";

import { Watch } from "../src/stream.js";
import { abilities, findFfmpeg, programIn } from "../src/media.js";

const can = await abilities(findFfmpeg()).catch(() => null);
const skip = can?.picture ? false : "needs ffmpeg with an H.264 encoder";
const ts = skip ? null : spawnSync(can.ffmpeg, ["-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=15", "-f", "lavfi", "-i", "sine=440:r=16000",
  "-t", "4", "-c:v", can.picture, "-pix_fmt", "yuv420p", "-g", "15", "-bf", "0", "-c:a", "aac", "-ar", "16000", "-f", "mpegts", "pipe:1"], { maxBuffer: 1e8 }).stdout;
const log = { info() {}, warn() {}, error() {} };
const wait = ms => new Promise(r => setTimeout(r, ms));
const until = async (fn, ms = 8000) => { for (const end = Date.now() + ms; Date.now() < end; await wait(20)) if (fn()) return true; return false; };

function stream(endless) {
  const s = new Readable({ read() {} });
  let at = 0;
  const step = 188 * Math.ceil(ts.length / 188 / 80);
  const t = setInterval(() => {
    if (at < ts.length) s.push(ts.subarray(at, at += step)); else if (!endless) { clearInterval(t); s.push(null); }
  }, 25);
  s.on("close", () => clearInterval(t));
  s.statusCode = 200;
  return s;
}

async function watch({ app = {}, reencode = false, endless = true } = {}) {
  const home = dgram.createSocket("udp4");
  await new Promise(r => home.bind(0, "127.0.0.1", r));
  home.unref();
  const got = { packets: 0, ended: 0, refused: 0 };
  home.on("message", () => got.packets++);
  const side = () => ({ port: home.address().port, srtp_key: Buffer.alloc(16, 1), srtp_salt: Buffer.alloc(14, 2) });
  const w = new Watch({
    can, camera: { id: "1" }, log, reencode, localOnly: true,
    request: { targetAddress: "127.0.0.1", addressVersion: "ipv4", video: side(), audio: side() },
    app: {
      liveOpen: async () => {}, liveKeep: async () => ({ state: "streaming" }), liveStream: async () => stream(endless),
      liveEnd: async () => { got.ended++; }, ...app,
    },
  });
  const start = () => w.start({
    video: { pt: 99, width: 1280, height: 720, max_bit_rate: 299, profile: 2 }, audio: { pt: 110, sample_rate: 16, packet_time: 30, max_bit_rate: 24 },
  });
  const over = async () => {
    assert.ok(await until(() => w.over), "it did not end");
    assert.ok(await until(() => got.ended === 1), "the app was not told");
    if (w.encoder) assert.ok(await until(() => w.encoder.exitCode !== null || w.encoder.signalCode), "ffmpeg is still running");
    assert.equal(w.sockets.length, 0);
    home.close();
  };
  return { w, got, start, over };
}

test("the program table is read", { skip }, () => {
  assert.deepEqual(programIn(ts), { video: 0x1b, audio: 0x0f });
});

for (const reencode of [false, true]) {
  test(`plays and stops, ${reencode ? "encoded again" : "as it comes"}`, { skip }, async () => {
    const { w, got, start, over } = await watch({ reencode });
    await w.prepare();
    start();
    assert.ok(await until(() => got.packets > 60), `only ${got.packets} packets`);
    w.close("closed in Home");
    w.close("twice does no harm");
    await over();
  });
}

test("the camera's stream ending ends it", { skip }, async () => {
  const { w, start, over } = await watch({ endless: false });
  await w.prepare();
  start();
  await over();
});

test("the app ending it ends it", { skip }, async () => {
  const { w, start, over } = await watch({ app: { liveKeep: async () => ({ state: "ended", error: "taken over" }) } });
  await w.prepare();
  start();
  await over();
  assert.equal(w.over, "taken over");
});

test("Home going quiet ends it", { skip }, async () => {
  let skew = 0;
  const { w, got, start, over } = await watch();
  w.now = () => Date.now() + skew;
  await w.prepare();
  start();
  assert.ok(await until(() => w.pictured && got.packets > 20));
  skew = 25000;
  await over();
  assert.equal(w.over, "Home stopped answering");
});

test("ffmpeg dying ends it", { skip }, async () => {
  const { w, start, over } = await watch();
  await w.prepare();
  start();
  assert.ok(await until(() => w.encoder));
  w.encoder.kill("SIGKILL");
  await over();
});

test("a refusal opens nothing", async () => {
  const { w } = await watch({ app: { liveOpen: async () => { throw new Error("another camera is being watched"); } } });
  await assert.rejects(w.prepare(), /another camera/);
  w.close("refused");
  assert.equal(w.sockets.length, 0);
});

test("Home leaving while the app is still answering closes it again", async () => {
  let answer, ended = 0;
  const { w } = await watch({ app: { liveOpen: () => new Promise(r => { answer = r; }), liveEnd: async () => { ended++; } } });
  const asked = w.prepare();
  w.close("closed in Home");
  const before = ended;
  answer();
  await assert.rejects(asked, /Home left/);
  assert.equal(ended, before + 1);
});
