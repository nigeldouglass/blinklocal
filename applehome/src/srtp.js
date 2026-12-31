/* RTP to Apple Home: SRTP with AES_CM_128_HMAC_SHA1_80 (RFC 3711), and
 * the sender reports that tell Home the stream is alive and keep picture
 * and sound together.
 *
 * ffmpeg could encrypt by itself, but it would need the keys on its
 * command line, it numbers Opus packets in a way Home doesn't follow,
 * and it can't say anything while the camera is still waking up. */

import crypto from "node:crypto";

const TAG = 10;

/* RFC 3711 4.3: one key per use, from the master key and salt. */
function derive(key, salt, label, length) {
  const iv = Buffer.alloc(16);
  salt.copy(iv, 0, 0, 14);
  iv[7] ^= label;
  const c = crypto.createCipheriv("aes-128-ctr", key, iv);
  return Buffer.concat([c.update(Buffer.alloc(length)), c.final()]);
}

export class Srtp {
  constructor(key, salt) {
    const make = first => ({
      key: derive(key, salt, first, 16), auth: derive(key, salt, first + 1, 20), salt: derive(key, salt, first + 2, 14),
    });
    this.rtp = make(0);
    this.rtcp = make(3);
    this.rollover = 0;
    this.lastSeq = null;
    this.rtcpIndex = 0;
  }

  static cipher(keys, ssrc, index, data) {
    const iv = Buffer.alloc(16);
    keys.salt.copy(iv);
    iv.writeUInt32BE((iv.readUInt32BE(4) ^ ssrc) >>> 0, 4);
    iv.writeUInt32BE((iv.readUInt32BE(8) ^ Math.floor(index / 65536)) >>> 0, 8);
    iv.writeUInt16BE(iv.readUInt16BE(12) ^ (index % 65536), 12);
    return crypto.createCipheriv("aes-128-ctr", keys.key, iv).update(data);
  }

  /* packets must come in order of their sequence number. */
  protect(packet) {
    const seq = packet.readUInt16BE(2);
    if (this.lastSeq !== null && seq < this.lastSeq) this.rollover++;
    this.lastSeq = seq;
    const head = headerLength(packet);
    const body = Srtp.cipher(this.rtp, packet.readUInt32BE(8), this.rollover * 65536 + seq, packet.subarray(head));
    const out = Buffer.concat([packet.subarray(0, head), body]);
    const roc = Buffer.alloc(4);
    roc.writeUInt32BE(this.rollover);
    const tag = crypto.createHmac("sha1", this.rtp.auth).update(out).update(roc).digest().subarray(0, TAG);
    return Buffer.concat([out, tag]);
  }

  protectControl(packet) {
    const index = this.rtcpIndex = (this.rtcpIndex + 1) % 0x80000000;
    const body = Srtp.cipher(this.rtcp, packet.readUInt32BE(4), index, packet.subarray(8));
    const mark = Buffer.alloc(4);
    mark.writeUInt32BE((index | 0x80000000) >>> 0);
    const out = Buffer.concat([packet.subarray(0, 8), body, mark]);
    return Buffer.concat([out, crypto.createHmac("sha1", this.rtcp.auth).update(out).digest().subarray(0, TAG)]);
  }
}

export function headerLength(packet) {
  let n = 12 + (packet[0] & 0x0f) * 4;
  if (packet[0] & 0x10) n += 4 + packet.readUInt16BE(n + 2) * 4;
  return n;
}

/* RTP, not one of ffmpeg's own control packets. */
export const isMedia = p => p.length > 12 && p[0] >> 6 === 2 && ((p[1] & 0x7f) < 72 || (p[1] & 0x7f) > 76);

/* One track: takes ffmpeg's packets, gives what goes to Home.
 * step: timestamps go up by this much per packet instead of ffmpeg's
 * own. For Opus: ffmpeg counts at 48 kHz as RFC 7587 says, while Home
 * expects the sample rate it asked for. */
export class Track {
  constructor({ ssrc, payloadType, key, salt, rate, step = null, now = Date.now }) {
    Object.assign(this, { ssrc: ssrc >>> 0, payloadType, rate, step, now });
    this.srtp = new Srtp(key, salt);
    this.seq = crypto.randomInt(0, 0x8000);
    this.base = crypto.randomInt(0, 0x7fffffff);
    this.first = null;          // ffmpeg's first timestamp
    this.stamp = this.base;
    this.at = null;             // when the last packet came
    this.packets = this.bytes = 0;
  }

  media(packet) {
    const theirs = packet.readUInt32BE(4);
    if (this.first === null) this.first = theirs;
    this.stamp = (this.base + (this.step ? this.packets * this.step : (theirs - this.first) >>> 0)) >>> 0;
    this.at = this.now();
    const out = Buffer.from(packet);
    out[1] = (out[1] & 0x80) | this.payloadType;
    out.writeUInt16BE(this.seq, 2);
    out.writeUInt32BE(this.stamp, 4);
    out.writeUInt32BE(this.ssrc, 8);
    this.seq = (this.seq + 1) & 0xffff;
    this.packets++;
    this.bytes += out.length - headerLength(out);
    return this.srtp.protect(out);
  }

  /* A sender report: what the clock says, and where the track is. */
  report() {
    const now = this.now();
    const p = Buffer.alloc(28);
    p[0] = 0x80;
    p[1] = 200;
    p.writeUInt16BE(6, 2);
    p.writeUInt32BE(this.ssrc, 4);
    p.writeUInt32BE(Math.floor(now / 1000) + 2208988800, 8);
    p.writeUInt32BE(Math.floor((now % 1000) / 1000 * 0x100000000), 12);
    const since = this.at === null ? 0 : now - this.at;
    p.writeUInt32BE((this.stamp + Math.round(since * this.rate / 1000)) >>> 0, 16);
    p.writeUInt32BE(this.packets >>> 0, 20);
    p.writeUInt32BE(this.bytes >>> 0, 24);
    return this.srtp.protectControl(p);
  }
}
