/* ============================================================
 * livesound.js - the sound that plays beside the MJPEG live picture.
 *
 * An <audio> element fed over Media Source Extensions (Managed Media
 * Source on an iPhone) from /api/live/audio.fmp4. Rules it follows:
 *  - play() is called inside the tap. iPhones refuse sound that
 *    starts later, and used to refuse it silently.
 *  - "on" is only reported once the sound is really advancing.
 *  - every way it can fail ends in a message, never in silence.
 * ============================================================ */

(function () {
  "use strict";

  var MIME = 'audio/mp4;codecs="mp4a.40.2"';
  var GIVE_UP_MS = 12000;  // no progress for this long counts as failed
  var MAX_TRIES = 3;
  var MAX_LEAD_S = 4;      // further behind the camera than this: jump
  var LEAD_AFTER_JUMP_S = 1;

  var TEXT = {
    old: "This browser can't play live sound. On an iPhone it needs iOS 17.1 or later.",
    tap: "Your browser needs a tap before it plays sound. Tap the sound button.",
    paused: "The sound was paused. Tap the sound button to start it again.",
    none: "This camera isn't sending any sound. Check that its microphone is on in the Blink app.",
    failed: "The sound couldn't start. Tap the sound button to try again.",
    stopped: "The sound stopped. Tap the sound button to try again."
  };

  /* el: the <audio>. url(): a fresh stream address. changed(state,
   * message): state is "off", "starting", "on", "blocked" (needs a
   * tap) or "failed". debug(text): for the console. */
  window.LiveSound = function (el, url, changed, debug) {
    var state = "off";
    var cur = null;       // the open connection, if any
    var tries = 0;
    var retryTimer = null;

    function set(s, message) {
      state = s;
      changed(s, message || "");
    }

    function close() {
      var c = cur;
      cur = null;
      if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
      if (!c) return;
      clearInterval(c.watch);
      c.abort.abort();
      try { el.pause(); } catch (e) {}
      try { el.removeAttribute("src"); el.load(); } catch (e) {}
      try { URL.revokeObjectURL(c.src); } catch (e) {}
    }

    function halt(s, message) { close(); set(s, message); }

    function retry(why) {
      var wasOn = state === "on";
      debug("audio resync: " + why);
      close();
      tries += 1;
      if (tries >= MAX_TRIES) { set("failed", wasOn ? TEXT.stopped : TEXT.failed); return; }
      set("starting");
      retryTimer = setTimeout(function () { retryTimer = null; open(); }, 1000);
    }

    function open() {
      var MS = window.ManagedMediaSource || window.MediaSource;
      var ok = false;
      try { ok = !!MS && MS.isTypeSupported(MIME); } catch (e) {}
      if (!ok) { halt("failed", TEXT.old); return; }
      var ms = new MS();
      var c = cur = { sb: null, queue: [], bytes: 0, abort: new AbortController(),
                      src: URL.createObjectURL(ms), watch: null,
                      time: 0, movedAt: Date.now(), onAt: 0 };
      set("starting");

      /* Without this a ManagedMediaSource never opens on an iPhone. */
      el.disableRemotePlayback = true;
      el.muted = false;
      el.src = c.src;

      function pump() {
        if (c !== cur || !c.sb || c.sb.updating || !c.queue.length) return;
        try { c.sb.appendBuffer(c.queue.shift()); }
        catch (e) { retry(e.name || "append rejected"); }
      }
      function openBuffer() {
        if (c !== cur || c.sb) return;
        try { c.sb = ms.addSourceBuffer(MIME); }
        catch (e) { retry("audio buffer: " + (e.name || "error")); return; }
        c.sb.addEventListener("updateend", pump);
        pump();
      }
      ms.addEventListener("sourceopen", openBuffer);

      var p = el.play();
      if (p) p.catch(function (e) {
        /* Other rejections come with an error event or a stall, which
         * are dealt with below. */
        if (c === cur && e.name === "NotAllowedError") halt("blocked", TEXT.tap);
      });

      fetch(url(), { signal: c.abort.signal, cache: "no-store" }).then(function (resp) {
        if (c !== cur) return;
        if (!resp.ok || !resp.body) { retry("audio HTTP " + resp.status); return; }
        var reader = resp.body.getReader();
        return (function read() {
          return reader.read().then(function (r) {
            if (c !== cur) return;
            if (r.done) {
              if (c.bytes) retry("stream ended"); else halt("failed", TEXT.none);
              return;
            }
            c.bytes += r.value.length;
            /* Never drop part of the queue: the pieces don't line up
             * with whole fragments, so a gap would corrupt the rest. */
            c.queue.push(r.value);
            pump();
            return read();
          });
        })();
      }).catch(function (e) { if (c === cur) retry("audio fetch " + (e.name || "failed")); });

      c.watch = setInterval(function () { check(c); }, 500);
    }

    /* Twice a second: keep near live, step over gaps, tidy up, and
     * notice when nothing is moving. */
    function check(c) {
      if (c !== cur) return;
      var now = Date.now();
      var t = el.currentTime;
      if (t > c.time && !el.paused) {
        c.movedAt = now;
        if (state !== "on") { c.onAt = now; set("on"); }
        if (now - c.onAt > 10000) tries = 0;
      }
      c.time = t;
      var b = null;
      try { b = c.sb && c.sb.buffered; } catch (e) {}
      if (b && b.length && !el.seeking) {
        var start = b.start(b.length - 1), end = b.end(b.length - 1);
        var to = t;
        if (end - t > MAX_LEAD_S) to = Math.max(start, end - LEAD_AFTER_JUMP_S);
        else if (t < start && now - c.movedAt > 400) to = start;
        if (to > t) { c.time = to; el.currentTime = to + 0.01; }
        /* Played sound only. Removing up to the end of the buffer cuts
         * off what is still to be heard. */
        else if (t - b.start(0) > 10 && !c.sb.updating) {
          try { c.sb.remove(b.start(0), t - 5); } catch (e) {}
        }
      }
      if (now - c.movedAt > GIVE_UP_MS) {
        if (c.bytes) retry("no progress"); else halt("failed", TEXT.none);
      }
    }

    el.addEventListener("error", function () {
      if (cur) retry("element error " + (el.error ? el.error.code : ""));
    });
    /* Our own pause() comes after cur is cleared, so this is the phone:
     * a call, the lock screen, or headphones pulled out. */
    el.addEventListener("pause", function () {
      if (cur && !el.ended) halt("blocked", TEXT.paused);
    });

    return {
      /* Call from the tap itself. */
      start: function () { close(); tries = 0; open(); },
      stop: function () { halt("off"); },
      state: function () { return state; }
    };
  };
})();
