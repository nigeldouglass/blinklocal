/* ============================================================
 * sync.js - when clips were last checked, and checking now: the line
 * under the title on Home and the Library, the Sync now button, and
 * pulling down in the home screen app.
 * The page stays as it is while a check runs. New clips reach open
 * lists through the same event as every other change to them.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, esc = V.esc, icon = V.icon;
  var Sync = window.Sync = {};
  var last = null, busy = false, note = "", bad = "";

  /* The time in the server's status. A later one never goes back. */
  Sync.saw = function (iso) {
    if (iso && (!last || new Date(iso) > new Date(last))) last = iso;
  };
  function words() { return last ? "Last synced " + V.recent(last).replace(/^today, /, "") : "Not synced yet"; }
  function line() {
    return (bad ? '<span class="warnt">' + icon("warn") + esc(bad) + "</span> · " : "") + esc(words() + (note ? " · " + note : ""));
  }
  function face(small) {
    if (small) return busy ? icon("refresh", "spin") : icon("refresh");
    return busy ? "Syncing" : bad ? "Try again" : icon("refresh") + "Sync now";
  }
  Sync.line = function () { return '<span data-syncline role="status">' + line() + "</span>"; };
  Sync.button = function (small) {
    return '<button class="' + (small ? "btn ic flat" : "linkb") + '" data-sync="' + (small ? "small" : "") + '"' + (busy ? ' aria-disabled="true"' : "") +
      (small ? ' aria-label="Sync now" title="Sync now"' : "") + ">" + face(small) + "</button>";
  };
  function paint() {
    document.querySelectorAll("[data-syncline]").forEach(function (el) { el.innerHTML = line(); });
    document.querySelectorAll("[data-sync]").forEach(function (b) {
      b.innerHTML = face(b.getAttribute("data-sync"));
      if (busy) b.setAttribute("aria-disabled", "true"); else b.removeAttribute("aria-disabled");
    });
  }

  Sync.now = async function () {
    if (busy) return;
    busy = true;
    note = bad = "";
    paint();
    try {
      var r = await API.syncClips();
      Sync.saw(r.last_synced);
      note = r["new"] ? r["new"] + (r["new"] === 1 ? " new clip" : " new clips") : "No new clips";
      if (r["new"]) document.dispatchEvent(new CustomEvent("clipschanged", { detail: { fresh: await V.loadClips(true) } }));
    } catch (e) { bad = e.message.replace(/\.$/, ""); }
    busy = false;
    paint();
  };

  document.addEventListener("click", function (ev) {
    if (ev.target.closest && ev.target.closest("[data-sync]")) Sync.now();
  });
  window.addEventListener("hashchange", function () { if (!busy) note = bad = ""; });

  /* ------------------------------------------------- pulling down
   *
   * Only in the home screen app: in a browser tab the browser keeps
   * this gesture for reloading the page. */

  var FAR = 56, from = null, pull = null;

  function drop() {
    if (pull) pull.remove();
    pull = from = null;
  }
  document.addEventListener("touchstart", function (ev) {
    from = null;
    if (busy || ev.touches.length !== 1 || window.scrollY > 0 || !window.HomeScreen.open() ||
        !window.matchMedia("(max-width: 959.98px)").matches || !document.querySelector("[data-sync]") ||
        document.querySelector("dialog[open]") || ev.target.closest(".stripscroll,.stripall,input,select")) return;
    from = { x: ev.touches[0].clientX, y: ev.touches[0].clientY, far: 0 };
  }, { passive: true });
  document.addEventListener("touchmove", function (ev) {
    if (!from) return;
    var down = ev.touches[0].clientY - from.y, side = Math.abs(ev.touches[0].clientX - from.x);
    if (!pull && (down < 8 || side > down)) {
      if (down < -8 || side > 8) from = null;
      return;
    }
    if (ev.cancelable) ev.preventDefault();
    if (!pull) {
      pull = document.createElement("div");
      pull.className = "pull";
      pull.setAttribute("aria-hidden", "true");
      pull.innerHTML = icon("refresh");
      document.getElementById("main").prepend(pull);
    }
    from.far = Math.max(0, Math.min(72, down * 0.5));
    pull.style.height = from.far + "px";
    pull.classList.toggle("ready", from.far >= FAR);
  }, { passive: false });
  async function release(ev) {
    if (!pull || !from) { from = null; return; }
    var go = ev.type === "touchend" && from.far >= FAR;
    from = null;
    if (!go) { drop(); return; }
    pull.style.height = FAR + "px";
    pull.innerHTML = icon("refresh", "spin");
    await Sync.now();
    drop();
  }
  document.addEventListener("touchend", release);
  document.addEventListener("touchcancel", release);
})();
