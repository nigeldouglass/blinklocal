/* ============================================================
 * select.js - choosing several clips in the Library, to tag,
 * favourite, share or download them together. An admin can also have
 * the AI look at them again, or delete this server's copies.
 *
 * The Library draws its rows as usual; while choosing, each one is
 * turned into a label with a tick box. A moment, or a group, is one
 * box that stands for all its clips. What is chosen is kept by clip
 * id, so it survives a filter or "Show older clips", and it goes when
 * the Library is left.
 * ============================================================ */
(function () {
  "use strict";

  var V = window.Views, esc = V.esc, icon = V.icon;
  var Select = window.Select = {};

  var SHARE_CLIPS = 10, SHARE_BYTES = 150 * 1024 * 1024;   /* what a phone can hold */
  var ZIP_CLIPS = 200, TAG_CLIPS = 1000;

  Object.assign(V.PATHS, {
    seltag: '<path d="M4 12.500V5h7.500L20 13.500 13.500 20z"/><circle cx="8.300" cy="9.300" r="1.200"/>',
    seluntag: '<path d="M4 12.500V5h7.500L20 13.500 13.500 20z"/><path d="M8.500 12.500h6"/>',
    selbin: '<path d="M5 7h14M9.500 7V4.500h5V7M7 7l1 12.500h8L17 7M10.500 10.500v5.500M13.500 10.500v5.500"/>',
    seldown: '<path d="M12 4v10M8 10.500l4 4 4-4M5 16v3.500h14V16"/>'
  });

  function clipsWord(n) { return n + (n === 1 ? " clip" : " clips"); }
  function lower(t) { return String(t).toLowerCase(); }
  function admin() { return !!(UI.user() && UI.user().role === "admin"); }
  function mine(c) {
    var o = c.tag_origins || {};
    return (c.tags || []).filter(function (t) { return o[lower(t)] === "user"; });
  }
  /* "2 couldn't be: It is not in the library any more." */
  function leftOut(left) {
    if (!left.length) return "";
    var why = left.map(function (x) { return x.reason; }).filter(function (r, i, a) { return a.indexOf(r) === i; });
    return " " + left.length + " couldn't be. " + why.join(" ");
  }

  /* Asks for one word. Resolves with it, or null. */
  function askTag(title, text, choices, typed) {
    return new Promise(function (done) {
      var d = document.createElement("dialog"), got = null;
      d.setAttribute("aria-labelledby", "selT");
      d.innerHTML = '<form><h2 id="selT">' + esc(title) + "</h2><p>" + esc(text) + "</p>" +
        (typed ? '<div class="addtag"><input class="fld" aria-label="Tag" placeholder="Such as fox" autocomplete="off" autocapitalize="none" maxlength="40"><button class="btn pri">Add</button></div>' : "") +
        (choices.length ? '<div class="alchips selchips">' + choices.map(function (c) {
          return '<button type="button" class="chip" data-word="' + esc(c.tag) + '">' + esc(V.cap(c.tag)) + (c.n ? " <span>" + clipsWord(c.n) + "</span>" : "") + "</button>";
        }).join("") + "</div>" : "") +
        '<div class="acts"><button type="button" class="btn" data-no>Cancel</button></div></form>';
      function end(word) { got = word; d.close(); }
      d.addEventListener("click", function (ev) {
        var b = ev.target.closest("[data-word]");
        if (b) end(b.getAttribute("data-word"));
        else if (ev.target.closest("[data-no]")) end(null);
      });
      d.querySelector("form").addEventListener("submit", function (ev) {
        ev.preventDefault();
        var word = typed ? lower(d.querySelector("input").value.trim()) : "";
        if (word) end(word);
      });
      d.addEventListener("close", function () { d.remove(); done(got); });
      document.body.appendChild(d);
      d.showModal();
    });
  }

  /* Asks which way the AI should go about it: "refresh", "redo" or null. */
  function askAgain(n) {
    return new Promise(function (done) {
      var d = document.createElement("dialog"), got = null;
      d.setAttribute("aria-labelledby", "selT");
      d.innerHTML = '<form method="dialog"><h2 id="selT">Ask the AI about ' + clipsWord(n) + "</h2><p>Tags that you or your family added stay either way.</p>" +
        '<button type="button" class="btn wide selway" data-way="refresh"><b>Improve</b><small>Keeps the AI\'s tags, adds what is missing and improves the summary.</small></button>' +
        '<button type="button" class="btn wide selway" data-way="redo"><b>Start again</b><small>Replaces the AI\'s tags and summaries. The old ones can\'t be brought back.</small></button>' +
        '<div class="acts"><button class="btn">Cancel</button></div></form>';
      d.addEventListener("click", function (ev) {
        var b = ev.target.closest("[data-way]");
        if (b) { got = b.getAttribute("data-way"); d.close(); }
      });
      d.addEventListener("close", function () { d.remove(); done(got); });
      document.body.appendChild(d);
      d.showModal();
    });
  }

  /* Watch the AI's run to its end, wherever the reader has gone since.
   * tell() has open lists take the new tags. */
  var watching = false;
  async function watchRun(say) {
    if (watching) return;
    watching = true;
    var st = null, misses = 0;
    while (misses < 10) {
      await new Promise(function (r) { setTimeout(r, 3000); });
      try { st = await API.aiBackfillStatus(); misses = 0; } catch (e) { misses++; continue; }
      if (!st.running) break;
      say("The AI has done " + st.done + " of " + clipsWord(st.total) + "." + (st.will_retry ? " " + st.will_retry + " will be tried again." : ""));
    }
    watching = false;
    say("");
    if (!st || st.running) return;
    try {
      document.dispatchEvent(new CustomEvent("clipschanged", { detail: { fresh: await V.loadClips(true) } }));
    } catch (e) { /* the next visit loads them */ }
    UI.toast("The AI finished " + clipsWord(st.done) + "." + (st.failed ? " " + st.failed + " could not be tagged." : ""), st.failed ? "bad" : "ok");
  }

  /* lib: { rows: the element the list is drawn in, clips(): every clip,
   * paint(): draw the list again }. */
  Select.bind = function (root, lib) {
    var me = { on: false }, chosen = new Set(), shown = [], bar = null, busy = false, ai = true;
    V.aiReady().then(function (on) { ai = on; });
    var blobs = {}, abort = null, button = root.querySelector("#selBtn");

    function list() { return lib.clips().filter(function (c) { return chosen.has(String(c.id)); }); }
    function allIn(ids) { return ids.every(function (i) { return chosen.has(i); }); }
    function ids(el) { return el.getAttribute("data-ids").split(","); }

    /* ---- the rows ---- */

    function box(el, row, name) {
      var label = document.createElement("label"), input = document.createElement("input");
      label.className = el.className + " selrow";
      while (el.firstChild) label.appendChild(el.firstChild);
      input.type = "checkbox";
      input.setAttribute("data-ids", row.map(function (c) { return String(c.id); }).join(","));
      input.setAttribute("aria-label", name);
      label.appendChild(input);
      el.replaceWith(label);
    }
    function text(el, what) { var x = el.querySelector(what); return x ? x.textContent.trim() : ""; }

    /* rows: the groups of clips just drawn, in order. */
    me.paint = function (rows) {
      shown = rows;
      if (!me.on) return;
      var cards = lib.rows.querySelectorAll(".rows > *");
      rows.forEach(function (row, i) {
        var card = cards[i], head = card.matches("a") ? card : card.querySelector(".clip");
        box(head, row, text(head, ".t b") + ", " + text(head, ".t small") + (row.length > 1 ? ", all " + clipsWord(row.length) : ""));
        if (row.length < 2) return;
        var line = (card.isConnected ? card : lib.rows.querySelectorAll(".rows > *")[i]).querySelector("p");
        if (line) line.lastChild.textContent = ". Select them all";
        card.querySelectorAll("a.kid").forEach(function (kid, k) {
          var arrow = kid.lastElementChild;
          if (arrow && arrow.matches("svg")) arrow.remove();
          box(kid, [row[k]], text(kid, "b") + " " + text(kid, "small"));
        });
      });
      marks();
    };

    /* Ticks and the count, without drawing the list again. */
    function marks() {
      lib.rows.querySelectorAll("input[data-ids]").forEach(function (x) {
        var set = ids(x), n = set.filter(function (i) { return chosen.has(i); }).length;
        x.checked = n === set.length;
        x.indeterminate = n > 0 && n < set.length;
        x.closest("label").classList.toggle("picked", n > 0);
      });
      if (!bar) return;
      var now = list(), visible = {}, moments = 0;
      shown.forEach(function (row) {
        row.forEach(function (c) { visible[c.id] = true; });
        if (row.length > 1 && allIn(row.map(function (c) { return String(c.id); }))) moments++;
      });
      var hidden = now.filter(function (c) { return !visible[c.id]; }).length;
      bar.querySelector("#selN").textContent = now.length ? clipsWord(now.length) + " selected" : "Tap clips to select them";
      bar.querySelector("#selMore").textContent = [moments ? "Includes " + moments + " whole " + (V.momentsOn() ? "moment" : "group") + (moments === 1 ? "" : "s") : "",
        hidden ? hidden + " not in the list below" : ""].filter(Boolean).join(". ");
      var faved = now.length && now.every(function (c) { return c.favourite; });
      bar.querySelector("[data-do=star]").innerHTML = icon("star") + "<span>" + (faved ? "Unfavourite" : "Favourite") + "</span>";
      bar.querySelectorAll("[data-do]").forEach(function (b) { b.disabled = busy || !now.length; });
      bar.querySelector("[data-clearsel]").disabled = busy || !now.length;
      var all = shown.reduce(function (n, r) { return n + r.length; }, 0);
      bar.querySelector("[data-all]").disabled = busy || !all;
      bar.querySelector("[data-all]").setAttribute("aria-label", "Select all shown, " + clipsWord(all));
    }
    function changed() { stopSharing(); marks(); }

    /* ---- on and off ---- */

    function drawBar() {
      bar = document.createElement("div");
      bar.className = "selbar";
      bar.setAttribute("role", "region");
      bar.setAttribute("aria-label", "Selected clips");
      bar.innerHTML = '<div class="selhead"><p role="status"><b id="selN"></b><small id="selMore"></small></p>' +
        '<button class="linkb" data-all>All shown</button><button class="linkb" data-clearsel>Clear</button>' +
        '<button class="btn ic" data-endsel aria-label="Stop selecting">×</button></div>' +
        '<p class="muted" id="selNote" role="status" hidden></p>' +
        '<div class="selacts' + (admin() ? ai ? " more" : " six" : "") + '">' + [["tag", "seltag", "Add tag"], ["untag", "seluntag", "Remove tag"], ["star", "star", "Favourite"],
          ["share", "share", "Share"], ["down", "seldown", "Download"]].concat(admin() && ai ? [["ask", "spark", "Ask AI"]] : [], admin() ? [["gone", "selbin", "Delete"]] : []).map(function (b) {
          return '<button data-do="' + b[0] + '">' + icon(b[1]) + "<span>" + b[2] + "</span></button>";
        }).join("") + "</div>";
      root.appendChild(bar);
    }
    function say(t) { var n = bar && bar.querySelector("#selNote"); if (n) { n.textContent = t || ""; n.hidden = !t; } }

    function set(on) {
      me.on = on;
      chosen.clear();
      stopSharing();
      root.classList.toggle("selecting", on);
      button.setAttribute("aria-pressed", String(on));
      button.textContent = on ? "Done" : "Select";
      if (on) drawBar();
      else if (bar) { bar.remove(); bar = null; }
      lib.paint();
    }
    button.addEventListener("click", function () { set(!me.on); });
    root.addEventListener("keydown", function (ev) {
      if (ev.key !== "Escape" || !me.on || busy || ev.target.matches("[type=search]")) return;
      set(false);
      button.focus();
    });
    root.addEventListener("change", function (ev) {
      if (!ev.target.matches || !ev.target.matches("input[data-ids]")) return;
      var on = ev.target.checked;
      ids(ev.target).forEach(function (i) { if (on) chosen.add(i); else chosen.delete(i); });
      changed();
    });

    /* ---- what can be done with them ---- */

    /* The same clip objects are used by every page, so a change shows
     * everywhere; the event makes open lists draw again. */
    function tell(detail) { document.dispatchEvent(new CustomEvent("clipschanged", { detail: detail || {} })); }

    async function star(now) {
      var on = !now.every(function (c) { return c.favourite; });
      var want = now.filter(function (c) { return !!c.favourite !== on; });
      var r = await API.setFavourites(want.map(function (c) { return c.id; }), on), got = {};
      r.clips.forEach(function (c) { got[String(c.id)] = c.favourite || null; });
      var n = r.clips.length, left = want.length - n;
      var copying = on ? want.filter(function (c) { return String(c.id) in got && !c.cached && c.in_manifest !== false; }).length : 0;
      tell({ favourites: got });
      UI.toast(clipsWord(n) + (on ? " added to favourites." : " removed from favourites.") +
        (copying ? " " + copying + (copying === 1 ? " is" : " are") + " being copied to this server too." : "") +
        (left ? " " + left + " couldn't be. " + (left === 1 ? "It is" : "They are") + " not in the library any more." : ""), left ? "bad" : "ok");
    }

    async function tag(now, action) {
      if (now.length > TAG_CLIPS) throw new Error("Up to " + TAG_CLIPS + " clips can be tagged at once. Choose fewer.");
      var add = action === "add", count = {};
      (add ? lib.clips() : now).forEach(function (c) { mine(c).forEach(function (t) { count[lower(t)] = (count[lower(t)] || 0) + 1; }); });
      var words = Object.keys(count).sort(function (a, b) { return count[b] - count[a] || a.localeCompare(b); });
      if (!add && !words.length) {
        UI.toast("Nobody has added a tag to " + (now.length === 1 ? "this clip" : "these clips") + ". Tags from the AI are removed on each clip's own page.");
        return;
      }
      var word = await askTag(add ? "Add a tag to " + clipsWord(now.length) : "Remove a tag",
        add ? "Type a tag, or tap one you have used before." : "Tags that a person added to these clips. Tags from the AI stay.",
        words.slice(0, add ? 8 : 40).map(function (t) { return { tag: t, n: add ? 0 : count[t] }; }), add);
      if (!word) return;
      var target = add ? now : now.filter(function (c) { return mine(c).map(lower).indexOf(lower(word)) >= 0; });
      var r = await API.tagClips(target.map(function (c) { return c.id; }), word, action), byId = {};
      r.changed.forEach(function (x) { byId[x.id] = x; });
      now.forEach(function (c) {
        var x = byId[String(c.id)];
        if (x) { c.tags = x.tags; c.tag_origins = x.tag_origins; }
      });
      tell();
      UI.toast("“" + word + "” " + (add ? "added to " : "removed from ") + clipsWord(r.changed.length) + "." +
        (r.same ? " " + r.same + " already had it." : "") + leftOut(r.left), r.left.length ? "bad" : "ok");
    }

    async function ask(now) {
      if (now.length > TAG_CLIPS) throw new Error("The AI can take up to " + TAG_CLIPS + " clips at once. Choose fewer.");
      var way = await askAgain(now.length);
      if (!way) return;
      try { await API.startAiBackfill(null, way, now.map(function (c) { return String(c.id); })); }
      catch (e) {
        if (e.status !== 409) throw e;
        throw new Error("The AI is already going through clips. Wait for it to finish, or stop it in Settings under Tag older clips.");
      }
      UI.toast("The AI is looking at " + clipsWord(now.length) + ". You can keep using the app.", "ok");
      watchRun(say);
    }

    /* The server only deletes its own copy of a clip that isn't on the
     * USB drive, and checks each one again. */
    async function remove(now) {
      var onDrive = now.filter(function (c) { return c.in_manifest !== false; }).length;
      var rest = now.filter(function (c) { return c.in_manifest === false; });
      var faved = rest.filter(function (c) { return c.favourite; }).length;
      var can = rest.filter(function (c) { return !c.favourite && c.cached; });
      var stay = (onDrive ? " " + clipsWord(onDrive) + (onDrive === 1 ? " is" : " are") + " on the USB drive and can only be deleted in the Blink app." : "") +
        (faved ? " " + clipsWord(faved) + (faved === 1 ? " is a favourite. Take the star" : " are favourites. Take the stars") + " off first." : "");
      if (!can.length) throw new Error("Nothing was deleted." + (stay || " This server has no copy of " + (now.length === 1 ? "it." : "them.")));
      if (!await UI.confirm("Delete " + clipsWord(can.length) + "?", (can.length === 1 ? "It is" : "They are") + " not on the USB drive, so this server may have the only copy. The " +
        (can.length === 1 ? "picture, tags and description go" : "pictures, tags and descriptions go") + " too. This can't be undone." + (stay ? " Left alone:" + stay : ""),
        "Delete " + clipsWord(can.length), true)) return;
      var gone = [], left = [];
      for (var i = 0; i < can.length; i++) {
        say("Deleting " + (i + 1) + " of " + can.length + "…");
        try { await API.deleteClipCopy(can[i].id); gone.push(String(can[i].id)); }
        catch (e) {
          left.push({ reason: e.message });
          if (e.offline || e.status === 401) break;
        }
      }
      say("");
      gone.forEach(function (id) { chosen.delete(id); });
      if (gone.length) { V.forget(); tell({ deleted: gone }); }
      UI.toast((gone.length ? clipsWord(gone.length) + " deleted." : "Nothing was deleted.") + leftOut(left), left.length ? "bad" : "ok");
    }

    function away(now) { return now.filter(function (c) { return !c.cached; }).length; }
    function awayText(n) {
      return n ? " " + clipsWord(n) + (n === 1 ? " is left out because its video isn't" : " are left out because their videos aren't") + " on this server." : "";
    }
    function needVideos(now) {
      if (now.some(function (c) { return c.cached; })) return;
      throw new Error((now.length === 1 ? "This clip's video isn't" : "None of these clips' videos are") + " on this server. Open a clip to copy it here first.");
    }

    async function download(now, instead) {
      needVideos(now);
      if (API.isMockVideo()) { UI.toast("Demo mode has no video to download"); return; }
      var here = now.filter(function (c) { return c.cached; }), text;
      if (here.length === 1) {
        API.saveClipToDevice(here[0].id);
        text = "The clip is downloading." + awayText(away(now));
      } else {
        if (here.length > ZIP_CLIPS) throw new Error("One download can hold up to " + ZIP_CLIPS + " clips. You have selected " + here.length + ".");
        var r = await API.askZip(here.map(function (c) { return c.id; }));
        API.openDownload(r.url);
        text = clipsWord(r.count) + " downloading as one zip file, " + Math.max(1, Math.round(r.size / 1e6)) + " MB." + awayText(away(now) + r.left.length);
      }
      UI.toast((instead ? instead + " " : "") + text, instead ? "" : "ok");
    }

    function stopSharing() {
      blobs = {};
      if (abort) abort.abort();
      abort = null;
      say("");
      var b = bar && bar.querySelector("[data-do=share] span");
      if (b) b.textContent = "Share";
    }
    function fileName(c) {
      return (String(c.camera || "").replace(/[^A-Za-z0-9]+/g, "") || "clip") + "_" + String(c.timestamp || c.id).slice(0, 19).replace(/:/g, "_") + ".mp4";
    }
    function give(here, now) {
      var used = {};
      var files = here.filter(function (c) { return blobs[c.id]; }).map(function (c) {
        var name = fileName(c), n = used[name] = (used[name] || 0) + 1;
        return new File([blobs[c.id]], n > 1 ? name.replace(".mp4", "_" + n + ".mp4") : name, { type: "video/mp4" });
      });
      return sendFiles(files, files.length === 1 ? "Blink clip" : clipsWord(files.length)).then(function (how) {
        if (how === "late") {
          bar.querySelector("[data-do=share] span").textContent = "Share now";
          say("The clips are ready. Press Share now.");
          return;
        }
        if (how === "none") return download(now, "The share menu can't take these.");
        say("");
        if (how === "shared") stopSharing();
      });
    }
    /* With everything fetched, this reaches the share menu without
     * waiting for anything, which is what iOS asks for. */
    function share(now) {
      needVideos(now);
      if (API.isMockVideo()) { UI.toast("Demo mode has no video to share"); return; }
      var here = now.filter(function (c) { return c.cached; });
      var bytes = here.reduce(function (n, c) { return n + (c.size || 0); }, 0);
      if (!navigator.share) {
        return download(now, window.isSecureContext ? "This browser has no share menu." : "Sharing only works from the secure address: " + API.httpsOrigin() + ".");
      }
      if (here.length > SHARE_CLIPS || bytes > SHARE_BYTES) {
        UI.toast(here.length > SHARE_CLIPS ? "Up to " + SHARE_CLIPS + " clips can be shared at once." : "These clips are too large to share at once.", "bad",
          { label: "Download them", run: function () { run(function () { return download(now); }); } });
        return;
      }
      if (here.every(function (c) { return blobs[c.id]; })) return give(here, now);
      return fetchAll(here, now);
    }
    async function fetchAll(here, now) {
      var stop = abort = new AbortController(), failed = 0;
      for (var i = 0; i < here.length; i++) {
        say("Getting clip " + (i + 1) + " of " + here.length + "…");
        try {
          var r = await fetch(API.clipShareFileUrl(here[i].id), { signal: stop.signal });
          if (!r.ok) throw new Error();
          var b = await r.blob();
          if (stop.signal.aborted) return;
          blobs[here[i].id] = b;
        } catch (e) {
          if (stop.signal.aborted) return;
          failed++;
        }
      }
      if (failed === here.length) { say(""); throw new Error("The clips could not be fetched from the server."); }
      if (failed) UI.toast(failed + (failed === 1 ? " clip" : " clips") + " could not be fetched and " + (failed === 1 ? "is" : "are") + " left out.", "bad");
      else if (away(now)) UI.toast(awayText(away(now)).trim());
      await give(here.filter(function (c) { return blobs[c.id]; }), now);
    }

    async function run(work) {
      if (busy) return;
      var from = document.activeElement;
      busy = true;
      marks();
      try { await work(); }
      catch (e) { UI.toast(e.message || "That didn't work", "bad"); }
      busy = false;
      marks();
      if (from && from.isConnected && document.activeElement === document.body) from.focus({ preventScroll: true });
    }

    root.addEventListener("click", function (ev) {
      if (!bar || !bar.contains(ev.target)) return;
      var b = ev.target.closest("button"), now = list();
      if (!b) return;
      if (b.hasAttribute("data-endsel")) { set(false); button.focus(); }
      else if (b.hasAttribute("data-clearsel")) { chosen.clear(); changed(); bar.querySelector("[data-all]").focus(); }
      else if (b.hasAttribute("data-all")) {
        shown.forEach(function (row) { row.forEach(function (c) { chosen.add(String(c.id)); }); });
        changed();
      } else run({
        tag: function () { return tag(now, "add"); }, untag: function () { return tag(now, "remove"); },
        star: function () { return star(now); }, ask: function () { return ask(now); }, gone: function () { return remove(now); },
        share: function () { return share(now); }, down: function () { return download(now); }
      }[b.getAttribute("data-do")]);
    });
    window.addEventListener("hashchange", function leave() {
      if (root.isConnected) return;
      window.removeEventListener("hashchange", leave);
      stopSharing();
    });
    return me;
  };
})();
