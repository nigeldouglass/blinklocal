/* Live view for Apple Home: one Watch for each person looking.
 *
 * Every way a Watch can end runs the same close(), because a camera that
 * is left streaming runs its batteries down: Home says stop, its
 * connection drops, it stops answering, the camera or the app stops, or
 * another camera is opened in the app. If this program dies, the app
 * notices the connection has gone and ends the live view itself. */

import { spawn } from "node:child_process";
import crypto from "node:crypto";
import dgram from "node:dgram";

import hap from "@homebridge/hap-nodejs";
import { isMedia, Track } from "./srtp.js";
import { opusTime, programIn, streamArgs } from "./media.js";

const { CameraController, HAPStatus, StreamRequestTypes } = hap;

const KEEP_MS = 3000;
/* Home answers about twice a second while it is showing the picture. */
const SILENT_MS = 20000;
/* Prepared, but never started. */
const UNSTARTED_MS = 15000;
/* The camera has this long to wake; the app gives up sooner. */
const WAKING_MS = 50000;
const NO_PICTURE_MS = 20000;

const bind = (type, address) => new Promise((resolve, reject) => {
  const s = dgram.createSocket({ type, recvBufferSize: 1024 * 1024 });
  s.once("error", reject);
  s.bind(0, address, () => { s.off("error", reject); s.on("error", () => {}); resolve(s); });
});

export class Watch {
  constructor({ app, can, camera, request, log, reencode, localOnly = false, now = Date.now, onEnd }) {
    Object.assign(this, { app, can, camera, request, log, reencode, localOnly, now, onEnd });
    this.view = crypto.randomBytes(12).toString("hex");
    this.sockets = [];
    this.timers = [];
    this.tracks = {};
    this.over = null;
    this.gone = new AbortController();
  }

  every(ms, fn) { this.timers.push(setInterval(fn, ms)); }
  after(ms, fn) { const t = setTimeout(fn, ms); this.timers.push(t); return t; }

  /* Asks the app for the camera and answers with our ports. Throws when
   * the app refuses, which Home shows as the camera being unavailable. */
  async prepare() {
    const { request } = this;
    /* Start waking the camera now: Home sends "start" a moment later. */
    await this.app.liveOpen(this.view, this.camera.id);
    if (this.over) { this.app.liveEnd(this.view).catch(() => {}); throw new Error("Home left"); }
    this.every(KEEP_MS, () => this.keep());
    this.unstarted = this.after(UNSTARTED_MS, () => this.close("Home never started it"));

    const type = request.addressVersion === "ipv6" ? "udp6" : "udp4";
    const outside = this.localOnly ? (type === "udp6" ? "::1" : "127.0.0.1") : undefined;
    const answer = {};
    for (const kind of ["video", "audio"]) {
      const out = await bind(type, outside);
      this.sockets.push(out);
      const ask = request[kind];
      out.on("message", () => { this.heard = this.now(); });
      const ssrc = CameraController.generateSynchronisationSource();
      this.tracks[kind] = { out, ask, ssrc };
      answer[kind] = { port: out.address().port, ssrc, srtp_key: ask.srtp_key, srtp_salt: ask.srtp_salt };
    }
    if (this.over) throw new Error("Home left");
    return answer;
  }

  begin(kind, extra) {
    const t = this.tracks[kind];
    t.track = new Track({ ssrc: t.ssrc, key: t.ask.srtp_key, salt: t.ask.srtp_salt, now: this.now, ...extra });
    t.send = p => { if (!this.over) t.out.send(p, t.ask.port, this.request.targetAddress, () => {}); };
  }

  /* video and audio: what Home chose. Returns at once; the picture
   * follows when the camera has woken. */
  start({ video, audio }) {
    clearTimeout(this.unstarted);
    const opus = this.can.sound === "opus";
    this.begin("video", { payloadType: video.pt, rate: 90000 });
    this.begin("audio", {
      payloadType: audio.pt, rate: audio.sample_rate * 1000,
      step: opus ? audio.sample_rate * opusTime(audio.packet_time) : null,
    });
    /* A camera can take 10 seconds to wake. These say "still here" until
     * there is a picture, or Home gives up. */
    const speak = () => { for (const t of Object.values(this.tracks)) t.send(t.track.report()); };
    speak();
    this.every(500, () => {
      speak();
      const quiet = this.now() - (this.heard ?? this.pictured ?? Infinity);
      if (quiet > SILENT_MS && this.pictured) this.close("Home stopped answering");
    });
    this.after(WAKING_MS, () => { if (!this.pictured) this.close("the camera sent no picture"); });
    this.run(video, audio).catch(e => this.close(e.message));
  }

  async run(video, audio) {
    const inside = {};
    for (const kind of ["video", "audio"]) {
      const s = await bind("udp4", "127.0.0.1");
      this.sockets.push(s);
      if (this.over) { this.tidySockets(); return; }
      inside[kind] = s.address().port;
      s.on("message", p => {
        if (this.over || !isMedia(p)) return;
        const t = this.tracks[kind];
        t.send(t.track.media(p));
        if (kind === "video" && !this.pictured) {
          this.pictured = this.now();
          this.log.info(`live view of ${this.camera.id}: picture after ${((this.pictured - this.began) / 1000).toFixed(1)} s`);
        }
      });
    }
    this.began = this.now();
    const res = await this.app.liveStream(this.view, this.gone.signal);
    if (res.statusCode !== 200) { res.destroy(); throw new Error(`the app answered ${res.statusCode}`); }
    this.source = res;
    /* "end" is the camera or the app stopping; the reason comes from keep(). */
    const ended = () => { if (!this.over) this.keep().finally(() => this.close("the camera's stream ended")); };
    res.on("end", ended);
    res.on("error", ended);
    res.on("close", ended);

    let held = [], size = 0;
    res.on("data", chunk => {
      if (this.over) return;
      if (this.encoder) { this.feed(chunk); return; }
      held.push(chunk);
      size += chunk.length;
      /* The table comes first. If it can't be read, assume the usual. */
      const program = programIn(Buffer.concat(held)) || (size > 400000 ? { video: 0x1b, audio: 0x0f } : null);
      if (!program) return;
      if (program.video === null) { this.close("the camera sent no picture"); return; }
      this.encode(program, video, audio, inside);
      for (const c of held) this.feed(c);
      held = [];
    });
  }

  feed(chunk) {
    const { stdin } = this.encoder;
    /* ffmpeg behind by several seconds is not coming back. */
    if (stdin.writableLength > 8 * 1024 * 1024) this.close("this computer is too slow for the picture");
    else if (stdin.writable) stdin.write(chunk);
  }

  encode(program, video, audio, inside) {
    const { args, copy } = streamArgs({
      can: this.can, program, video, audio, reencode: this.reencode, videoPort: inside.video, audioPort: inside.audio,
    });
    if (!copy && !this.can.picture) { this.close("this computer's ffmpeg can't re-encode the picture"); return; }
    this.log.info(`live view of ${this.camera.id}: ${copy ? "sending the camera's own picture" : `encoding with ${this.can.picture}`}, sound ${program.audio ? this.can.sound : "none"}`);
    const p = this.encoder = spawn(this.can.ffmpeg, args, { stdio: ["pipe", "ignore", "pipe"] });
    let said = "";
    p.stderr.on("data", d => { said = (said + d).slice(-600); });
    p.stdin.on("error", () => {});
    p.on("error", e => this.close(`ffmpeg did not start: ${e.message}`));
    p.on("exit", code => {
      if (!this.over && said.trim()) this.log.warn("ffmpeg:", said.trim().split("\n").slice(-2).join(" | "));
      this.close(`ffmpeg stopped (${code})`);
    });
    this.after(NO_PICTURE_MS, () => { if (!this.pictured) this.close("no picture came out of ffmpeg"); });
  }

  /* Tells the app it is still wanted, and hears how the camera is. */
  async keep() {
    if (this.over) return;
    try {
      const { state, error } = await this.app.liveKeep(this.view);
      this.failedSince = null;
      if (state !== "connecting" && state !== "streaming") this.close(error || "the live view ended");
    } catch (e) {
      this.failedSince ??= this.now();
      if (this.now() - this.failedSince > 9000) this.close(`the app can't be reached: ${e.message}`);
    }
  }

  tidySockets() {
    for (const s of this.sockets.splice(0)) try { s.close(); } catch { /* closed */ }
  }

  close(why) {
    if (this.over) return;
    this.over = why;
    for (const t of this.timers) { clearTimeout(t); clearInterval(t); }
    this.gone.abort();
    this.source?.destroy();
    const p = this.encoder;
    if (p && p.exitCode === null) {
      p.stdin.destroy();
      p.kill("SIGTERM");
      const hard = setTimeout(() => p.kill("SIGKILL"), 2000);
      p.once("exit", () => clearTimeout(hard));
    }
    this.tidySockets();
    this.log.info(`live view of ${this.camera.id} ended: ${why}`);
    /* Twice, in case the first is lost; the app's own limit is the last resort. */
    this.ended = this.app.liveEnd(this.view).catch(() => new Promise(r => setTimeout(r, 1000)).then(() => this.app.liveEnd(this.view))).catch(() => {});
    this.onEnd?.(this);
  }
}

/* What HAP-NodeJS asks of a camera. */
export class CameraDelegate {
  constructor({ app, can, camera, options, log, localOnly }) {
    Object.assign(this, { app, can, camera, options, log, localOnly });
    this.watches = new Map();       // Home's session id -> Watch
    this.controller = null;
  }

  async handleSnapshotRequest(request, callback) {
    try {
      callback(undefined, await this.app.snapshot(this.camera.id, request.width, request.height));
    } catch (e) {
      if (e.status !== 404) this.log.warn(`no picture for ${this.camera.id}: ${e.message}`);
      callback(HAPStatus.SERVICE_COMMUNICATION_FAILURE);
    }
  }

  async prepareStream(request, callback) {
    const id = request.sessionID;
    const watch = new Watch({
      app: this.app, can: this.can, camera: this.camera, request, log: this.log,
      reencode: this.options.reencode, localOnly: this.localOnly,
      onEnd: () => {
        this.watches.delete(id);
        this.controller?.forceStopStreamingSession(id);
      },
    });
    this.watches.set(id, watch);
    try {
      callback(undefined, await watch.prepare());
    } catch (e) {
      this.log.info(`live view of ${this.camera.id} refused: ${e.message}`);
      watch.close(e.message);
      callback(new Error(e.message));
    }
  }

  handleStreamRequest(request, callback) {
    const watch = this.watches.get(request.sessionID);
    if (request.type === StreamRequestTypes.STOP) {
      watch?.close("closed in Home");
      callback();
    } else if (!watch) callback(new Error("that live view is over"));
    else {
      if (request.type === StreamRequestTypes.START) watch.start(request);
      callback();       // a change of size or speed is not needed: the picture is the camera's own
    }
  }

  closeAll(why) {
    const all = [...this.watches.values()];
    for (const w of all) w.close(why);
    return Promise.all(all.map(w => w.ended));
  }
}
