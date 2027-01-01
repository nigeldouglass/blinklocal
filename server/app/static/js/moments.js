/* ============================================================
 * moments.js - "Share moment": a group of clips as one video,
 * or as one for each camera in it.
 *
 * The server joins the clips when asked and deletes the joined file
 * soon afterwards. iOS only opens its share sheet inside a tap, so
 * when the joining is quick the video is fetched as soon as the page
 * opens. Otherwise the tap starts the work, and if iOS then says the
 * tap is too old the button asks for a second one.
 *
 * Messages refuses a long video. For one of those the person chooses
 * each time: the part that fits, or all of it for elsewhere.
 * ============================================================ */
(function () {
  "use strict";
  var M = {};
  window.Moments = M;

  var POLL_MS = 1000, AHEAD_BYTES = 40 * 1024 * 1024;
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  /* button and note are on the moment page; ids are its clips. ways holds
   * the choice of one video or one per camera, when there are several. */
  M.share = function (button, note, ways, ids, meta) {
    var made = {}, each = false, busy = false, job = null;   /* made[each] = { files, st } */
    function here() { return button.isConnected; }
    function say(text) { note.textContent = text || ""; note.hidden = !text; }
    function face(text) { button.innerHTML = V().icon("share") + text; }
    function V() { return window.Views; }

    /* Ask, then follow the job. Resolves with the finished job, or null
     * when the page has gone or (ahead of a tap) it would not be quick. */
    async function make(ahead, mode, length) {
      for (var tries = 0; tries < 3; tries++) {
        var st = await API.startMomentShare(ids, ahead, mode, length), missed = 0, mine = st.id;
        job = mine;       /* a tap can replace the one made ahead of it */
        while (st.state === "working") {
          if (!here()) { if (job === mine) drop(); return null; }
          if (!ahead) say(st.message + "…");
          await wait(ahead || st.message === "Preparing the clips" ? 400 : POLL_MS);
          try { st = await API.momentShare(mine); missed = 0; }
          catch (e) { if (!e.offline || ++missed > 5) throw e; }
        }
        if (job === mine) job = null;
        if (st.state === "ready" || (st.state === "choose" && !ahead)) return st;
        if (st.state === "failed") throw new Error(st.error || "The clips could not be joined.");
        if (ahead) return null;
        /* Somebody else's page stopped it: ask again. */
      }
      throw new Error("The clips could not be joined. Try again.");
    }
    function drop() { if (job) { API.cancelMomentShare(job); job = null; } }
    function leftOut(st) {
      return [!st.trimmed ? "" : "To fit Messages, the last " + (st.trimmed === 1 ? "clip is" : st.trimmed + " clips are") + " not in the video.",
        unread(st)].filter(Boolean).join(" ");
    }
    function unread(st) {
      return !st.left_out ? "" : st.left_out === 1
        ? "1 clip is left out because it can't be fetched or read."
        : st.left_out + " clips are left out because they can't be fetched or read.";
    }

    function send() {
      return navigator.share({
        files: made[each].files,
        title: meta.title
      });
    }
    /* Too long for Messages: the part that fits, or all of it. */
    function choose(st) {
      var l = st.longest, all = l.seconds > 1200 ? Math.round(l.seconds / 60) + " min" : Math.round(l.size / 1e6) + " MB";
      return UI.choose("Too long for Messages", [
        { id: "fit", title: "Save capped video" + (l.seconds > 1200 ? " (20 min)" : "") },
        { id: "whole", title: "Save whole video (" + all + ")" }]);
    }
    /* After a choice the button asks again next time. */
    function done() { if (made[each] && made[each].chosen) made[each] = null; }
    function failed(e) {
      if (e && e.name === "AbortError") { face("Share moment"); done(); return; }   /* closed the sheet */
      if (e && e.name === "NotAllowedError") {           /* the tap is too old */
        face("Share now");
        say(videos() + (made[each].files.length === 1 ? " is" : " are") + " ready. Press Share now.");
        return;
      }
      if (e && e.name === "TypeError") { save(); return; }   /* can't share files */
      UI.toast((e && e.message) || "The moment could not be shared", "bad");
    }
    function videos() { var n = made[each].files.length; return n === 1 ? "The video" : "The " + n + " videos"; }
    /* A browser may drop downloads that start at the same instant. */
    function save() {
      made[each].files.forEach(function (f, i) { setTimeout(function () { API.saveBlob(f, f.name); }, i * 700); });
      if (window.isSecureContext) UI.toast(videos() + " downloaded instead. This browser has no share menu.", "ok");
      else UI.toast(videos() + " downloaded instead. iOS only shares from the secure address: " + API.httpsOrigin(), "bad");
      done();
    }
    /* Nothing is awaited before navigator.share, see above. */
    function give() {
      if (!navigator.share) { save(); return; }
      var p;
      try { p = send(); } catch (e) { failed(e); return; }
      p.then(function () { face("Share moment"); say(leftOut(made[each].st)); done(); }, failed);
    }

    button.addEventListener("click", async function () {
      if (busy) return;
      if (API.isMockVideo()) { UI.toast("Demo mode has no video to share"); return; }
      if (made[each]) { give(); return; }
      busy = true;
      button.disabled = true;
      lock(true);
      face("Preparing…");
      var ok = false;
      try {
        var st = await make(false, each), chosen = null;
        if (!st || !here()) return;
        if (st.state === "choose") {
          say("");
          chosen = await choose(st);
          if (!chosen || !here()) return;
          st = await make(false, each, chosen);
          if (!st || !here()) return;
        }
        say("Copying " + (st.files.length === 1 ? "the video" : st.files.length + " videos") + " to this device…");
        var files = await fetchAll(st);
        ok = here();
        if (ok) made[each] = { files: files, st: st, chosen: !!chosen };
      } catch (e) {
        if (here()) { say(""); UI.toast(e.message || "The moment could not be shared", "bad"); }
      } finally {
        busy = false;
        button.disabled = false;
        lock(false);
        face("Share moment");
      }
      if (ok) { say(leftOut(made[each].st)); give(); }
    });

    async function fetchAll(st) {
      var files = [];
      for (var n = 0; n < st.files.length; n++) {
        files.push(new File([await API.momentShareFile(st.id, n)], st.files[n].name, { type: "video/mp4" }));
      }
      return files;
    }
    function lock(on) { if (ways) ways.querySelectorAll("button").forEach(function (b) { b.disabled = on; }); }
    if (ways) ways.addEventListener("click", function (ev) {
      var b = ev.target.closest("[data-each]");
      if (!b || busy || (b.getAttribute("data-each") === "1") === each) return;
      each = !each;
      ways.querySelectorAll("[data-each]").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
      drop();
      face("Share moment");
      say(made[each] ? leftOut(made[each].st) : "");
      ahead();
    });

    window.addEventListener("hashchange", function leave() {
      window.removeEventListener("hashchange", leave);
      made = {};
      drop();
    });

    /* Ahead of the tap. Any failure is silent: the tap tries again. */
    async function ahead() {
      var mode = each;
      function moot() { return !here() || busy || mode !== each || made[mode]; }
      if (API.isMockVideo() || !meta.allHere) return;
      await wait(1500);                       /* not for a page passed by */
      if (moot()) return;
      try {
        var st = await make(true, mode);
        if (!st || moot() || st.size > AHEAD_BYTES) return;
        var files = await fetchAll(st);
        if (!moot()) { made[mode] = { files: files, st: st }; say(leftOut(st)); }
      } catch (e) { /* as above */ }
    }
    ahead();
  };
})();
