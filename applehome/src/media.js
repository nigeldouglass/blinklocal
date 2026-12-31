/* ffmpeg: which one, what it can do, and what to ask of it. */

import { execFile } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

const PLACES = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"];

/* A service starts with a short PATH, so the usual places are tried too. */
export function findFfmpeg(env = process.env) {
  if (env.BLINK_APPLE_HOME_FFMPEG) return env.BLINK_APPLE_HOME_FFMPEG;
  for (const dir of [...(env.PATH || "").split(path.delimiter).filter(Boolean), ...PLACES]) {
    const file = path.join(dir, "ffmpeg");
    try { fs.accessSync(file, fs.constants.X_OK); return file; } catch { /* next */ }
  }
  return null;
}

/* Sound for Home. AAC-ELD is what most cameras use; on a Mac ffmpeg can
 * make it with Apple's own encoder. The usual Linux ffmpeg can't, so there
 * it is Opus, which Home also accepts. */
export function choose(encoders) {
  const has = name => new RegExp(`\\s${name}\\s`).test(encoders);
  return {
    sound: has("aac_at") ? "aac-eld" : has("libfdk_aac") ? "aac-eld-fdk" : has("libopus") ? "opus" : "none",
    picture: has("h264_videotoolbox") ? "h264_videotoolbox" : has("libx264") ? "libx264" : null,
  };
}

export function abilities(ffmpeg) {
  return new Promise((resolve, reject) => {
    if (!ffmpeg) { reject(new Error("ffmpeg was not found")); return; }
    execFile(ffmpeg, ["-hide_banner", "-encoders"], { timeout: 15000 }, (e, out) => {
      if (e) reject(new Error(`ffmpeg did not run: ${e.message.split("\n")[0]}`));
      else resolve({ ffmpeg, ...choose(out) });
    });
  });
}

/* Which kinds of stream an MPEG-TS holds, from its program table:
 * {video, audio} as stream type numbers, or null until the table has
 * come. ffmpeg fails outright when asked for a track that isn't there. */
export function programIn(buf) {
  let table = null;
  for (let i = buf.indexOf(0x47); i >= 0 && i + 188 <= buf.length; i += 188) {
    if (buf[i] !== 0x47) return null;
    if (!(buf[i + 1] & 0x40)) continue;
    const pid = ((buf[i + 1] & 0x1f) << 8) | buf[i + 2];
    let at = i + 4;
    if (buf[i + 3] & 0x20) at += 1 + buf[at];
    if (at >= i + 180) continue;
    at += 1 + buf[at];
    if (pid === 0 && buf[at] === 0) {
      const end = Math.min(i + 188, at + 3 + (((buf[at + 1] & 0x0f) << 8) | buf[at + 2]) - 4);
      for (let p = at + 8; p + 4 <= end; p += 4) {
        if (buf[p] << 8 | buf[p + 1]) { table = ((buf[p + 2] & 0x1f) << 8) | buf[p + 3]; break; }
      }
    } else if (pid === table && buf[at] === 2) {
      const end = Math.min(i + 188, at + 3 + (((buf[at + 1] & 0x0f) << 8) | buf[at + 2]) - 4);
      const found = { video: null, audio: null };
      for (let p = at + 12 + (((buf[at + 10] & 0x0f) << 8) | buf[at + 11]); p + 5 <= end;) {
        if ([0x1b, 0x24].includes(buf[p])) found.video ??= buf[p];
        if ([0x03, 0x04, 0x0f, 0x11].includes(buf[p])) found.audio ??= buf[p];
        p += 5 + (((buf[p + 3] & 0x0f) << 8) | buf[p + 4]);
      }
      return found;
    }
  }
  return null;
}

/* Opus has no 30 ms packet, which is what Home asks for with AAC-ELD. */
export const opusTime = ms => ([20, 40, 60].includes(ms) ? ms : 20);

/* The cameras' sound is very quiet: raise it as the app's own live view
 * does (server/app/liveview/manager.py, LISTEN_FILTER). */
const LOUDER = "aresample=async=1,highpass=f=120,volume=24dB,alimiter=limit=0.8:level=0";

/* Reads the camera's MPEG-TS on stdin, sends plain RTP to two ports on
 * this computer. video and audio are what Home asked for. */
export function streamArgs({ can, program, video, audio, videoPort, audioPort, reencode }) {
  const rtp = (port, size) => `rtp://127.0.0.1:${port}?rtcpport=${port}&pkt_size=${size}`;
  const args = ["-hide_banner", "-loglevel", "error", "-nostats",
    "-analyzeduration", "500000", "-fpsprobesize", "0", "-probesize", "1000000", "-f", "mpegts", "-i", "pipe:0"];

  /* The cameras send H.264 that Home takes as it is, which costs next to
   * nothing. Encoding again is for other formats, or when asked for. */
  const copy = program.video !== 0x24 && !reencode;
  args.push("-map", "0:v:0", "-an");
  if (copy) args.push("-c:v", "copy", "-bsf:v", "dump_extra=freq=keyframe");
  else {
    const rate = Math.max(100, Math.min(video.max_bit_rate || 600, 2000));
    args.push("-c:v", can.picture, ...(can.picture === "libx264" ? ["-preset", "ultrafast", "-tune", "zerolatency"] : ["-realtime", "1"]),
      "-profile:v", video.profile === 0 ? "baseline" : video.profile === 1 ? "main" : "high", "-pix_fmt", "yuv420p", "-bf", "0",
      "-vf", `scale=w='min(${video.width},iw)':h='min(${video.height},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2`,
      "-b:v", `${rate}k`, "-maxrate", `${rate}k`, "-bufsize", `${rate * 2}k`, "-force_key_frames", "expr:gte(t,n_forced*2)",
      "-bsf:v", "dump_extra=freq=keyframe");
  }
  args.push("-payload_type", "96", "-flush_packets", "1", "-f", "rtp", rtp(videoPort, 1300));

  if (program.audio && can.sound !== "none" && audioPort) {
    const eld = can.sound !== "opus";
    args.push("-map", "0:a:0", "-vn", "-af", LOUDER, "-ar", `${audio.sample_rate}000`, "-ac", "1",
      "-b:a", `${Math.max(16, Math.min(audio.max_bit_rate || 24, 32))}k`);
    if (eld) args.push("-c:a", can.sound === "aac-eld" ? "aac_at" : "libfdk_aac", "-profile:a", "38", "-flags", "+global_header");
    else args.push("-c:a", "libopus", "-application", "lowdelay", "-vbr", "off", "-frame_duration", String(opusTime(audio.packet_time)));
    /* max_delay 0: one frame in each packet, where ffmpeg would gather 12. */
    args.push("-payload_type", "97", "-max_delay", "0", "-flush_packets", "1", "-f", "rtp", rtp(audioPort, 1300));
  }
  return { args, copy };
}
