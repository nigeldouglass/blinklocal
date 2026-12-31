/* ============================================================
 * moments.js - "Share moment": a group of clips as one video.
 *
 * The server joins the clips when asked and deletes the joined file
 * soon afterwards. iOS only opens its share sheet inside a tap, so
 * when the joining is quick the video is fetched as soon as the page
 * opens. Otherwise the tap starts the work, and if iOS then says the
 * tap is too old the button asks for a second one.
 * ============================================================ */
(function () {
  "use strict";
  var M = {};
  window.Moments = M;

  var POLL_MS = 1000, AHEAD_BYTES = 40 * 1024 * 1024;
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  /* button and note are on the moment page; ids are its clips. */
  M.share = function (button, note, ids, meta) {
    var blob = null, busy = false, job = null, ready = null;
    function here() { return button.isConnected; }
    function say(text) { note.textContent = text || ""; note.hidden = !text; }
    function face(text) { button.innerHTML = V().icon("share") + text; }
    function V() { return window.Views; }

    /* Ask, then follow the job. Resolves with the finished job, or null
     * when the page has gone or (ahead of a tap) it would not be quick. */
    async function make(ahead) {
      for (var tries = 0; tries < 3; tries++) {
        var st = await API.startMomentShare(ids, ahead), missed = 0, mine = st.id;
        job = mine;       /* a tap can replace the one made ahead of it */
        while (st.state === "working") {
          if (!here()) { if (job === mine) drop(); return null; }
          if (!ahead) say(st.message + "…");
          await wait(ahead || st.message === "Preparing the clips" ? 400 : POLL_MS);
          try { st = await API.momentShare(mine); missed = 0; }
          catch (e) { if (!e.offline || ++missed > 5) throw e; }
        }
        if (job === mine) job = null;
        if (st.state === "ready") return st;
        if (st.state === "failed") throw new Error(st.error || "The clips could not be joined.");
        if (ahead) return null;
        /* Somebody else's page stopped it: ask again. */
      }
      throw new Error("The clips could not be joined. Try again.");
    }
    function drop() { if (job) { API.cancelMomentShare(job); job = null; } }
    function leftOut(st) {
      return !st.left_out ? "" : st.left_out === 1
        ? "1 clip is left out because it can't be fetched or read."
        : st.left_out + " clips are left out because they can't be fetched or read.";
    }

    function send() {
      return navigator.share({
        files: [new File([blob], meta.filename, { type: "video/mp4" })],
        title: meta.title
      });
    }
    function failed(e) {
      if (e && e.name === "AbortError") return;          /* closed the sheet */
      if (e && e.name === "NotAllowedError") {           /* the tap is too old */
        face("Share now");
        say("The video is ready. Press Share now.");
        return;
      }
      if (e && e.name === "TypeError") { save(); return; }   /* can't share files */
      UI.toast((e && e.message) || "The moment could not be shared", "bad");
    }
    function save() {
      API.saveBlob(blob, meta.filename);
      if (window.isSecureContext) UI.toast("Video saved. This browser has no share menu.", "ok");
      else UI.toast("Video saved. iOS only shares from the secure address: " + API.httpsOrigin(), "bad");
    }
    /* Nothing is awaited before navigator.share, see above. */
    function give() {
      if (!navigator.share) { save(); return; }
      var p;
      try { p = send(); } catch (e) { failed(e); return; }
      p.then(function () { face("Share moment"); say(leftOut(ready)); }, failed);
    }

    button.addEventListener("click", async function () {
      if (busy) return;
      if (API.isMockVideo()) { UI.toast("Demo mode has no video to share"); return; }
      if (blob) { give(); return; }
      busy = true;
      button.disabled = true;
      face("Preparing…");
      var ok = false;
      try {
        ready = await make(false);
        if (!ready || !here()) return;
        say("Copying the video to this device…");
        blob = await API.momentShareFile(ready.id);
        ok = here();
        if (!ok) blob = null;
      } catch (e) {
        if (here()) { say(""); UI.toast(e.message || "The moment could not be shared", "bad"); }
      } finally {
        busy = false;
        button.disabled = false;
        face("Share moment");
      }
      if (ok) { say(leftOut(ready)); give(); }
    });

    window.addEventListener("hashchange", function leave() {
      window.removeEventListener("hashchange", leave);
      blob = null;
      drop();
    });

    /* Ahead of the tap. Any failure is silent: the tap tries again. */
    (async function () {
      if (API.isMockVideo() || !meta.allHere) return;
      await wait(1500);                       /* not for a page passed by */
      if (!here() || busy) return;
      try {
        var st = await make(true);
        if (!st || busy || !here() || st.size > AHEAD_BYTES) return;
        var b = await API.momentShareFile(st.id);
        if (here() && !blob) { blob = b; ready = st; if (!busy) say(leftOut(st)); }
      } catch (e) { /* as above */ }
    })();
  };
})();
