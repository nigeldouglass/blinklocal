/* Requests to the app. Nothing else on the network is ever contacted. */

import http from "node:http";
import https from "node:https";

const PREFIX = "/applehome-bridge";

export class AppError extends Error {
  constructor(message, status = 0) {
    super(message);
    this.status = status;       // 0: the app could not be reached
  }
}

function plain(e) {
  const known = {
    ECONNREFUSED: "the app is not running at that address",
    ENOTFOUND: "that name was not found on the network",
    EHOSTUNREACH: "that computer can't be reached",
    ETIMEDOUT: "the app did not answer in time",
    ECONNRESET: "the app closed the connection",
    ERR_TLS_CERT_ALTNAME_INVALID: "the app's certificate is for a different address. Set SERVER_IP in the app's .env to this address, or use one it lists",
    SELF_SIGNED_CERT_IN_CHAIN: "the certificate is not from the app's own certificate authority",
    UNABLE_TO_VERIFY_LEAF_SIGNATURE: "the certificate is not from the app's own certificate authority",
    CERT_SIGNATURE_FAILURE: "the certificate is not from the app's own certificate authority",
    CERT_HAS_EXPIRED: "the app's certificate has expired",
  };
  return known[e.code] || e.message;
}

export class App {
  /* ca: PEM text. For https it is the only authority trusted. */
  constructor({ origin, token, ca }) {
    this.url = new URL(origin);
    this.secure = this.url.protocol === "https:";
    if (this.secure && !ca) throw new Error("An https address needs the app's certificate authority file. Run the set-up again.");
    this.token = token;
    this.agent = this.secure
      ? new https.Agent({ keepAlive: true, ca, minVersion: "TLSv1.2" })
      : new http.Agent({ keepAlive: true });
  }

  /* Resolves with the response once its headers are in. */
  open(method, path, { body, timeout = 10000, signal } = {}) {
    return new Promise((resolve, reject) => {
      const data = body === undefined ? null : Buffer.from(JSON.stringify(body));
      const req = (this.secure ? https : http).request(new URL(PREFIX + path, this.url), {
        method, agent: this.agent, signal,
        headers: { authorization: `Bearer ${this.token}`, ...(data ? { "content-type": "application/json", "content-length": data.length } : {}) },
      }, res => { clearTimeout(timer); resolve(res); });
      const timer = setTimeout(() => req.destroy(Object.assign(new Error("timeout"), { code: "ETIMEDOUT" })), timeout);
      req.on("error", e => { clearTimeout(timer); reject(new AppError(plain(e))); });
      req.end(data);
    });
  }

  async read(method, path, options = {}) {
    const res = await this.open(method, path, options);
    const chunks = [];
    const late = setTimeout(() => res.destroy(new Error("the app stopped answering")), options.timeout || 10000);
    try {
      for await (const c of res) chunks.push(c);
    } catch (e) {
      throw new AppError(plain(e));
    } finally { clearTimeout(late); }
    const data = Buffer.concat(chunks);
    if (res.statusCode >= 200 && res.statusCode < 300) return data;
    let detail = "";
    try { detail = JSON.parse(data.toString()).detail; } catch { /* not ours */ }
    throw new AppError(typeof detail === "string" && detail ? detail : `the app answered ${res.statusCode}`, res.statusCode);
  }

  async json(method, path, options) {
    const data = await this.read(method, path, options);
    try { return JSON.parse(data.toString()); } catch { throw new AppError("that address is not this app", 502); }
  }

  check() { return this.json("GET", "/check"); }
  sync(body) { return this.json("POST", "/sync", { body, timeout: 15000 }); }
  bye(instance) { return this.json("POST", "/bye", { body: { instance }, timeout: 2000 }); }
  snapshot(cameraId, w, h) { return this.read("GET", `/snapshot/${encodeURIComponent(cameraId)}?w=${w}&h=${h}`); }
  /* The app may have to wait for the last live view to close. */
  liveOpen(view, cameraId) { return this.json("POST", "/live", { body: { view, camera_id: cameraId }, timeout: 9000 }); }
  liveKeep(view) { return this.json("POST", `/live/${view}/keep`, { timeout: 4000 }); }
  liveStream(view, signal) { return this.open("GET", `/live/${view}/stream`, { timeout: 60000, signal }); }
  liveEnd(view) { return this.json("DELETE", `/live/${view}`, { timeout: 4000 }); }
  arm(systemId, armed) { return this.json("PUT", `/systems/${encodeURIComponent(systemId)}`, { body: { armed } }); }
}
