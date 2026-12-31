/* ============================================================
 * keep.js - favourites, and the question asked when clips have gone
 * from the USB drive but this server still has a copy.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, esc = V.esc, icon = V.icon;
  var Keep = window.Keep = {};

  V.PATHS.star = '<path d="M12 3.800l2.550 5.200 5.700.800-4.100 4 .950 5.700-5.100-2.700-5.100 2.700.950-5.700-4.100-4 5.700-.800z"/>';

  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }
  function isAdmin() { var u = UI.user(); return !!u && u.role === "admin"; }

  /* An open library list hears about changes made beside it. */
  function tell(detail) { document.dispatchEvent(new CustomEvent("clipschanged", { detail: detail })); }

  /* ------------------------------------------------- favourites */

  /* One button for a clip, or for every clip of a moment. */
  Keep.star = function (clips) {
    var on = clips.every(function (c) { return c.favourite; });
    var label = clips.length > 1 ? "All clips here are favourites" : "Favourite";
    return '<button class="btn ic star" data-star aria-pressed="' + on + '" aria-label="' + label + '" title="' +
      (on ? "Remove from favourites" : "Add to favourites") + '">' + icon("star") + "</button>";
  };
  /* What the clip page says about who starred it. */
  Keep.starredBy = function (c) {
    var f = c.favourite;
    if (!f) return "";
    return (f.by ? "Starred by " + f.by + ", " : "Starred ") + V.recent(f.at);
  };
  Keep.bindStar = function (root, clips, after) {
    var b = root.querySelector("[data-star]");
    b.addEventListener("click", async function () {
      var on = b.getAttribute("aria-pressed") !== "true";
      b.disabled = true;
      try {
        var r = await API.setFavourites(clips.map(function (c) { return c.id; }), on), now = {};
        r.clips.forEach(function (c) { now[String(c.id)] = c.favourite || null; });
        clips.forEach(function (c) { if (String(c.id) in now) c.favourite = now[String(c.id)]; });
        b.setAttribute("aria-pressed", String(on));
        b.title = on ? "Remove from favourites" : "Add to favourites";
        V.forget();
        tell({ favourites: now });
        if (after) after();
        var what = clips.length > 1 ? plural(clips.length, "clip", "clips") : "Clip";
        UI.toast(on ? what + " added to favourites" : what + " removed from favourites", "ok");
      } catch (e) { UI.toast(e.message, "bad"); }
      b.disabled = false;
      b.focus({ preventScroll: true });
    });
  };

  /* ------------------------- deleting one clip from its own page */

  /* Only for clips that are not on the drive: recorded in this app, or
   * gone from the drive and kept. The server checks again. */
  Keep.deleteBox = function (c) {
    if (!isAdmin() || c.in_manifest !== false || !c.cached) return "";
    return '<div style="padding:0 14px 14px"><button class="btn bad" data-delcopy>Delete this copy</button></div>';
  };
  Keep.bindDelete = function (root, c) {
    var b = root.querySelector("[data-delcopy]");
    if (!b) return;
    b.addEventListener("click", async function () {
      if (c.favourite) { UI.toast("This clip is a favourite. Take the star off first.", "bad"); return; }
      if (!await UI.confirm("Delete this clip?", "It is not on the USB drive, so this server may have the only copy. " +
        "Its picture, tags and description go too. This can't be undone.", "Delete clip", true)) return;
      b.disabled = true;
      try {
        await API.deleteClipCopy(c.id);
        V.forget();
        tell({ deleted: [String(c.id)] });
        UI.toast("Clip deleted", "ok");
        location.hash = "#/library";
      } catch (e) { b.disabled = false; UI.toast(e.message, "bad"); }
    });
  };

  /* ---------------------------------------------- the question */

  function massText(g) {
    return (g.lost >= g.of ? "All " + g.of : g.lost + " of " + g.of) + " clips went within a day. The drive may have been unplugged, replaced or formatted.";
  }

  /* The notice for Home, or "" when there is nothing to ask. */
  Keep.notice = async function () {
    if (!isAdmin()) return "";
    var g;
    try { g = await API.goneClips(); } catch (e) { return ""; }
    if (!g.count) return "";
    var title = g.mass ? "Many clips have gone from the USB drive" : plural(g.count, "clip has", "clips have") + " gone from the USB drive";
    var text = g.mass ? massText(g) + " Nothing has been deleted from this server."
      : "Keep the " + (g.count === 1 ? "copy" : "copies") + " on this server?";
    return '<div class="card note' + (g.mass ? " w" : "") + '">' + icon(g.mass ? "warn" : "library") + "<div><b>" + esc(title) + "</b><small>" + esc(text) +
      '</small></div><a class="btn" href="#/gone">' + (g.mass ? "See clips" : "Decide") + "</a></div>";
  };

  function goneRow(c, ticked) {
    var id = "pick-" + esc(c.id), name = esc(c.camera || "Unknown camera"), at = esc(V.recent(c.timestamp));
    var about = c.ai_summary || (c.tags || []).slice(0, 3).join(", ");
    return '<div class="gonerow"><input type="checkbox" class="ck" id="' + id + '" data-pick="' + esc(c.id) + '"' + (ticked ? " checked" : "") + ">" +
      '<a class="th ph" href="#/clip/' + encodeURIComponent(c.id) + '" aria-label="Watch the ' + name + " clip from " + at + '">' +
      (c.thumbnail_url ? '<img src="' + esc(API.clipThumbUrl(c.id)) + '" alt="" loading="lazy" onerror="window.__thumbFail(this)">' : "") +
      '<span class="goneplay">' + icon("play") + "</span></a>" +
      '<label for="' + id + '"><b>' + name + "</b><small>" + V.cap(at) + (c.duration_label ? " · " + esc(c.duration_label) : "") + "</small>" +
      (about ? "<small>" + esc(V.cap(about)) + "</small>" : "") + "</label></div>";
  }

  Keep.page = async function (root) {
    var back = '<div class="back"><a class="linkb" href="#/home">' + icon("back") + "Home</a></div>";
    if (!isAdmin()) {
      root.innerHTML = back + '<div class="card empty"><h2>Only an admin can decide this</h2><p>Ask whoever set up the server.</p></div>';
      return;
    }
    root.innerHTML = back + '<div class="card empty" role="status">Loading clips…</div>';
    var g = await API.goneClips(), picked = {}, busy = false;

    function chosen() { return g.clips.filter(function (c) { return picked[c.id]; }); }

    function paint() {
      if (!g.clips.length) {
        root.innerHTML = back + '<h1 tabindex="-1">Gone from the USB drive</h1><div class="card empty gap"><h2>Nothing to decide</h2>' +
          '<p>Clips appear here when they go from the USB drive and this server still has a copy.</p><a class="btn" href="#/library">Library</a></div>';
        return;
      }
      root.innerHTML = back + '<div class="head"><div><h1 tabindex="-1">Gone from the USB drive</h1><p class="sub">' +
          plural(g.clips.length, "clip", "clips") + (g.size_label ? ", " + esc(g.size_label) : "") + ". Favourites and clips recorded in this app are not listed.</p></div></div>" +
        (g.mass ? '<div class="card note w">' + icon("warn") + "<div><b>The drive itself may be the reason</b><small>" + esc(massText(g)) +
          " This server may have the only copies left, so keep them unless you are sure. Clips leave this list if they come back to the drive.</small></div></div>" : "") +
        '<p>' + (g.mass ? "To delete some, choose them below." : (g.clips.length === 1 ? "It is no longer on the drive, but this server still has its own copy. Do you want to keep it?"
          : "They are no longer on the drive, but this server still has its own copies. Do you want to keep them?")) + " Press a picture to watch the clip.</p>" +
        '<div class="acts" id="goneActs"></div>' +
        '<label class="goneall"><input type="checkbox" class="ck" id="goneAll"><span>Choose all</span></label>' +
        '<div class="card gonelist">' + g.clips.map(function (c) { return goneRow(c, picked[c.id]); }).join("") + "</div>";
      buttons();
    }
    function buttons() {
      var n = chosen().length, all = g.clips.length, box = root.querySelector("#goneAll");
      box.checked = n === all;
      box.indeterminate = n > 0 && n < all;
      root.querySelector("#goneActs").innerHTML =
        '<button class="btn pri" data-keep' + (busy ? " disabled" : "") + ">" + (n && n < all ? "Keep " + n + " chosen" : "Keep all") + "</button>" +
        (n || !g.mass ? '<button class="btn bad" data-del' + (busy ? " disabled" : "") + ">" + (n && n < all ? "Delete " + n + " chosen" : "Delete all") + "</button>" : "");
    }

    async function answer(del) {
      var list = chosen().length ? chosen() : g.clips.slice(), n = list.length;
      var ids = list.map(function (c) { return String(c.id); });
      if (del && !await UI.confirm("Delete " + plural(n, "clip", "clips") + "?",
        (n === 1 ? "It has" : "They have") + " gone from the USB drive, so this server may have the only " + (n === 1 ? "copy. Its picture, tags and description go" : "copies. Their pictures, tags and descriptions go") +
        " too. This can't be undone.", "Delete " + plural(n, "clip", "clips"), true)) return;
      busy = true;
      buttons();
      try {
        if (del) {
          var r = await API.deleteGoneClips(ids, !!g.mass);
          tell({ deleted: r.deleted });
          UI.toast((r.deleted.length ? plural(r.deleted.length, "clip", "clips") + " deleted" : "Nothing was deleted") +
            (r.left.length ? ". " + plural(r.left.length, "clip was", "clips were") + " left alone: " + r.left[0].reason : ""), r.left.length ? "bad" : "ok");
        } else {
          var kept = (await API.keepGoneClips(ids)).kept.length;
          UI.toast(plural(kept, "clip", "clips") + " kept. You won't be asked about " + (kept === 1 ? "it" : "them") + " again.", "ok");
        }
      } catch (e) { UI.toast(e.message, "bad"); }
      V.forget();
      busy = false;
      if (!root.isConnected) return;
      try { g = await API.goneClips(); } catch (e) { UI.toast(e.message, "bad"); }
      picked = {};
      paint();
      root.querySelector("h1").focus({ preventScroll: true });
    }

    root.addEventListener("change", function (ev) {
      var one = ev.target.getAttribute("data-pick");
      if (one) picked[one] = ev.target.checked;
      else if (ev.target.id === "goneAll") {
        g.clips.forEach(function (c) { picked[c.id] = ev.target.checked; });
        root.querySelectorAll("[data-pick]").forEach(function (b) { b.checked = ev.target.checked; });
      } else return;
      buttons();
    });
    root.addEventListener("click", function (ev) {
      if (ev.target.closest("[data-keep]")) answer(false);
      else if (ev.target.closest("[data-del]")) answer(true);
    });
    paint();
  };
})();
