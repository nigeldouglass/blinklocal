/* The log: one line per event, in a file with a size limit. */

import fs from "node:fs";
import path from "node:path";

const MAX_BYTES = 1024 * 1024;
const KEPT = 3;

/* Nothing that opens a door may reach the log, whoever wrote the line. */
export function redact(text) {
  return String(text)
    .replace(/bah_[\w-]+/g, "[token]")
    .replace(/X-HM:\/\/\w+/g, "[pairing code]")
    .replace(/\b\d{3}-\d{2}-\d{3}\b/g, "[pairing code]");
}

export function createLog(file, { echo = false, now = () => new Date(), maxBytes = MAX_BYTES } = {}) {
  if (file) fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });

  function turnOver() {
    for (let i = KEPT - 1; i >= 1; i--) {
      try { fs.renameSync(i === 1 ? file : `${file}.${i - 1}`, `${file}.${i}`); } catch { /* not there yet */ }
    }
  }
  function write(level, parts) {
    const line = `${now().toISOString()} ${level} ${redact(parts.map(p => (p instanceof Error ? p.message : p)).join(" "))}\n`;
    if (echo) process.stdout.write(line);
    if (!file) return;
    try {
      if (fs.existsSync(file) && fs.statSync(file).size + line.length > maxBytes) turnOver();
      fs.appendFileSync(file, line, { mode: 0o600 });
    } catch { /* a full disk must not stop the bridge */ }
  }
  return {
    info: (...parts) => write("info", parts),
    warn: (...parts) => write("warn", parts),
    error: (...parts) => write("error", parts),
  };
}

/* HAP-NodeJS writes its warnings to the console. */
export function captureConsole(log) {
  console.log = console.info = (...a) => log.info(...a);
  console.warn = (...a) => log.warn(...a);
  console.error = (...a) => log.error(...a);
}
