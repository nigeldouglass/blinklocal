/* The parts that need no network and no ffmpeg. */

import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";

import * as store from "../src/state.js";
import { createLog, redact } from "../src/log.js";
import { choose, opusTime, programIn, streamArgs } from "../src/media.js";
import { goodName, remember } from "../src/home.js";
import { Srtp, Track, headerLength } from "../src/srtp.js";
import { setup } from "../src/setup.js";
import { describe } from "../src/status.js";

const folder = () => { const d = fs.mkdtempSync(path.join(os.tmpdir(), "bridge-")); store.prepare(d); return d; };
const mode = f => fs.statSync(f).mode & 0o777;

test("SRTP keys match the example in RFC 3711, B.3", () => {
  const s = new Srtp(Buffer.from("E1F97A0D3E018BE0D64FA32C06DE4139", "hex"), Buffer.from("0EC675AD498AFEEBB6960B3AABE6", "hex"));
  assert.equal(s.rtp.key.toString("hex"), "c61e7a93744f39ee10734afe3ff7a087");
  assert.equal(s.rtp.salt.toString("hex"), "30cbbc08863d8c85d49db34a9ae1");
  assert.equal(s.rtp.auth.toString("hex"), "cebe321f6ff7716b6fd4ab49af256a156d38baa4");
});

function packet(stamp, payload = Buffer.alloc(40, 7)) {
  const p = Buffer.alloc(12);
  p[0] = 0x80; p[1] = 97;
  p.writeUInt32BE(stamp, 4);
  return Buffer.concat([p, payload]);
}
const track = extra => new Track({ ssrc: 5, payloadType: 110, key: Buffer.alloc(16, 1), salt: Buffer.alloc(14, 2), rate: 16000, ...extra });

test("a track renumbers packets and counts over the end of the sequence", () => {
  const t = track();
  t.seq = 0xffff;
  const a = t.media(packet(1000)), b = t.media(packet(1512));
  assert.equal(a.readUInt16BE(2), 0xffff);
  assert.equal(b.readUInt16BE(2), 0);
  assert.equal(t.srtp.rollover, 1);
  assert.equal((b.readUInt32BE(4) - a.readUInt32BE(4)) >>> 0, 512);
  assert.equal(a[1] & 0x7f, 110);
  assert.equal(a.length, 52 + 10);
  assert.notDeepEqual(a.subarray(12, 52), Buffer.alloc(40, 7));
});

test("Opus time goes up at the rate Home asked for, not ffmpeg's 48 kHz", () => {
  const t = track({ step: 320 });
  const a = t.media(packet(0)), b = t.media(packet(960));
  assert.equal((b.readUInt32BE(4) - a.readUInt32BE(4)) >>> 0, 320);
  assert.deepEqual([20, 30, 60].map(opusTime), [20, 20, 60]);
});

test("header length counts sources and extensions", () => {
  const p = Buffer.alloc(40);
  p[0] = 0x92; p.writeUInt16BE(2, 22);
  assert.equal(headerLength(p), 12 + 8 + 4 + 8);
});

test("the app's address: https anywhere, http only on this computer", () => {
  assert.equal(store.appAddress("https://192.168.1.10:9443/x"), "https://192.168.1.10:9443");
  assert.equal(store.appAddress("http://127.0.0.1:8090"), "http://127.0.0.1:8090");
  assert.equal(store.appAddress("http://[::1]:8090"), "http://[::1]:8090");
  for (const bad of ["http://192.168.1.10:8090", "http://127.0.0.1.example.com", "http://app.local", "ftp://x", "x", "https://a:b@c"]) {
    assert.throws(() => store.appAddress(bad), undefined, bad);
  }
});

test("the state folder is private, and the identity is made once", () => {
  const d = folder(), a = store.identity(d);
  assert.equal(mode(d), 0o700);
  assert.equal(mode(path.join(d, "identity.json")), 0o600);
  assert.deepEqual(store.identity(d), a);
  assert.match(a.code, /^\d{3}-\d{2}-\d{3}$/);
  assert.equal(parseInt(a.username.slice(0, 2), 16) & 3, 2);
  assert.ok(!store.goodCode("12345678") && !store.goodCode("77777777") && store.goodCode("48291637"));
});

test("a damaged identity is never replaced by itself", () => {
  const d = folder();
  store.identity(d);
  fs.writeFileSync(path.join(d, "identity.json"), "{");
  assert.throws(() => store.identity(d), /backup/);
  store.forgetHomes(d);
  store.identity(d);
});

test("where the state goes", () => {
  const data = fs.mkdtempSync(path.join(os.tmpdir(), "data-"));
  assert.equal(store.stateFolder({}, data), path.join(data, "applehome-bridge"));
  assert.equal(store.stateFolder({ BLINK_APPLE_HOME_STATE: "/x/y" }, data), "/x/y");
  assert.match(store.stateFolder({}, "/nowhere"), /blink-apple-home$/);
});

test("one copy per folder, until the other has gone quiet", () => {
  const d = folder();
  const a = new store.Lock(d, { instance: "a", hostname: "one" });
  assert.ok(a.take());
  assert.ok(!new store.Lock(d, { instance: "b", hostname: "two" }).take());
  assert.ok(new store.Lock(d, { instance: "b", hostname: "two", now: () => Date.now() + 60000 }).take());
  a.release();                                            // no longer a's to remove
  assert.equal(new store.Lock(d, { instance: "c" }).holder().instance, "b");
});

test("a copy that was killed on this computer doesn't hold up the next", () => {
  const d = folder();
  assert.ok(new store.Lock(d, { instance: "a", pid: 2 ** 22 + 12345 }).take());
  assert.ok(new store.Lock(d, { instance: "b" }).take());
});

test("the log keeps secrets out and stays small", () => {
  assert.equal(redact("a bah_abc-DEF_1 b X-HM://0023ISYWY1 c 123-45-678"), "a [token] b [pairing code] c [pairing code]");
  const f = path.join(folder(), "logs", "x.log"), log = createLog(f, { maxBytes: 500 });
  for (let i = 0; i < 200; i++) log.info("line", i);
  assert.equal(mode(f), 0o600);
  assert.ok(fs.statSync(f).size <= 500);
  assert.ok(fs.readdirSync(path.dirname(f)).length <= 3);
});

test("set-up saves nothing unless the app accepts the token", async () => {
  const d = path.join(folder(), "new"), token = "bah_" + "x".repeat(30);
  await assert.rejects(setup({ dir: d, app: "http://127.0.0.1:1", token, connect: () => ({ check: async () => { throw new Error("no"); } }) }), /no/);
  assert.ok(!fs.existsSync(d));
  await assert.rejects(setup({ dir: d, app: "http://127.0.0.1:1", token: "password" }), /not a bridge token/);
  await setup({ dir: d, app: "http://127.0.0.1:1", token, connect: () => ({ check: async () => ({ enabled: true }) }) });
  assert.equal(store.readToken(d), token);
  assert.equal(mode(path.join(d, "token")), 0o600);
});

test("sound: Apple's encoder on a Mac, Opus elsewhere, none if neither", () => {
  assert.deepEqual(choose(" A....D aac_at  x\n V....D h264_videotoolbox  x\n A....D libopus  x"), { sound: "aac-eld", picture: "h264_videotoolbox" });
  assert.deepEqual(choose(" A....D libopus  x\n V....D libx264  x"), { sound: "opus", picture: "libx264" });
  assert.deepEqual(choose(" A....D aac  x"), { sound: "none", picture: null });
});

test("no keys on ffmpeg's command line, and no sound asked for when there is none", () => {
  const ask = { can: { sound: "opus", picture: "libx264" }, video: { profile: 2 }, audio: { sample_rate: 16, packet_time: 20 }, videoPort: 1, audioPort: 2 };
  assert.ok(!streamArgs({ ...ask, program: { video: 0x1b, audio: 0x0f } }).args.join(" ").includes("srtp"));
  assert.ok(!streamArgs({ ...ask, program: { video: 0x1b, audio: null } }).args.includes("0:a:0"));
  assert.equal(streamArgs({ ...ask, program: { video: 0x24, audio: null } }).copy, false);
});

test("a stream with no table yet is not guessed at", () => {
  assert.equal(programIn(Buffer.alloc(0)), null);
  assert.equal(programIn(Buffer.alloc(188 * 3, 0x47)), null);
});

test("battery and temperature stay once known; systems outlast being signed out", () => {
  const first = remember(null, { cameras: [{ id: "1", battery_low: true, temperature_c: 3 }, { id: "2", battery_low: null, temperature_c: null }], arming: true, systems: [{ id: "5", armed: true }] });
  assert.deepEqual(first.cameras.map(c => [c.has_battery, c.has_temperature]), [[true, true], [false, false]]);
  const later = remember(first, { cameras: [{ id: "1", battery_low: null, temperature_c: null }], arming: true, systems: [] });
  assert.equal(later.cameras[0].has_battery, true);
  assert.deepEqual(later.systems, [{ id: "5", armed: null, want: null }]);
  assert.deepEqual(remember(first, { cameras: [], arming: false }).systems, []);
});

test("names Home would refuse are tidied", () => {
  assert.equal(goodName("  <Front> door! ", "x"), "Front door");
  assert.equal(goodName("***", "Camera 1"), "Camera 1");
});

test("status says plainly when it has stopped", () => {
  assert.equal(describe(null).running, false);
  assert.equal(describe({ at: Date.now(), host: "x" }).running, true);
  assert.equal(describe({ at: Date.now() - 200000, host: "x" }).running, false);
  assert.equal(describe({ at: Date.now(), host: "x", stopped: true }).running, false);
});
