/* ============================================================
 * backup.js - Backup, a page under Settings: choose what goes in,
 * then download it all as one zip file (app/backup on the server).
 * Below it, the same zip can be put back (app/restore).
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, S = window.Settings, K = S.kit, esc = V.esc, icon = V.icon;

  /* id, label, what it is, on to begin with */
  var PARTS = [
    ["videos", "Clip videos", "Every clip saved on this server", true],
    ["tags", "Tags and descriptions", "Yours and the AI's, for each clip", true],
    ["photos", "Regular photos", "Photos taken at set times", true],
    ["highlights", "Highlights videos", "From all cameras", true],
    ["settings", "Settings", "Everything you've chosen, without passwords", true],
    ["cache", "Cached files", "Clip and camera pictures, and copies for sharing. The app can make these again.", false],
    ["keys", "Accounts, passwords and keys", "Who can sign in, and the keys for Blink, the AI and other services", false]
  ];
  var BY_CAMERA = ["videos", "tags", "photos", "cache"];

  function size(n) {
    return n >= 1e9 ? (n / 1e9).toFixed(1) + " GB" : n >= 1e6 ? Math.round(n / 1e6) + " MB" : n > 0 ? Math.max(1, Math.round(n / 1e3)) + " KB" : "None";
  }

  async function draw(body) {
    body.innerHTML = '<p class="muted" role="status">Working out the sizes…</p>';
    var got = await API.backupSizes();
    var on = {}, every = true, cams = got.cameras.map(function () { return true; });
    PARTS.forEach(function (p) { on[p[0]] = p[3] && got.parts[p[0]].files > 0; });

    body.innerHTML =
      '<p class="muted">Choose what to keep, then download it as one zip file. Nothing is removed from the app.</p>' +
      '<h2 class="sgrp">What to back up</h2>' +
      K.card(PARTS.map(function (p) {
        return K.row(p[1], p[2] + '<br><span id="bkS-' + p[0] + '"></span>', K.tog("bk-" + p[0], p[1], on[p[0]]));
      }).join("")) +
      '<div class="bkpart" id="bkPass" hidden>' + K.note("warn", "Keep this backup somewhere safe", "Anyone who has the file could get into your Blink account and this app.") +
      '<div class="card bkpw"><label for="bkPw">Your password for this app</label><input class="fld" type="password" id="bkPw" autocomplete="current-password"></div></div>' +
      '<div class="bkpart" id="bkCams"><h2 class="sgrp">Which cameras</h2>' +
      K.card(K.swRow("bkAll", true, "All cameras", "Including any that have left the account") +
        '<div id="bkList" hidden>' + got.cameras.map(function (c, i) {
          return K.row(esc(c.name), '<span id="bkC-' + i + '"></span>', K.tog("bkc-" + i, c.name, true));
        }).join("") + "</div>") + "</div>" +
      '<p class="muted bksum" id="bkSum" role="status"></p>' +
      K.acts('<button class="btn pri" id="bkGo">' + icon("save") + "Download backup</button>") +
      '<p class="muted bksum">Leave the app running until the download finishes. The zip says how to put everything back. It can\'t hold the .env file or the ntfy folder, so copy those from the server yourself.</p>' +
      '<h2 class="sgrp">Restore a backup</h2><div id="bkBack"></div>';

    var $ = function (s) { return body.querySelector(s); };

    function bytes(part) {
      if (every || BY_CAMERA.indexOf(part) < 0) return got.parts[part].bytes;
      return got.cameras.reduce(function (n, c, i) { return n + (cams[i] ? c.parts[part].bytes : 0); }, 0);
    }
    function show() {
      var chosen = PARTS.filter(function (p) { return on[p[0]]; }).map(function (p) { return p[0]; });
      var forCams = chosen.filter(function (p) { return BY_CAMERA.indexOf(p) >= 0; });
      var none = forCams.length && !every && cams.indexOf(true) < 0;
      PARTS.forEach(function (p) {
        $("#bkS-" + p[0]).textContent = size(bytes(p[0]));
        $("#bk-" + p[0]).disabled = !got.parts[p[0]].files;
      });
      got.cameras.forEach(function (c, i) {
        $("#bkC-" + i).textContent = size(forCams.reduce(function (n, p) { return n + c.parts[p].bytes; }, 0));
      });
      $("#bkCams").hidden = !forCams.length;
      $("#bkList").hidden = every;
      $("#bkPass").hidden = !on.keys;
      $("#bkGo").disabled = !chosen.length || !!none;
      $("#bkSum").textContent = !chosen.length ? "Choose something to back up." : none ? "Choose at least one camera." :
        "About " + size(chosen.reduce(function (n, p) { return n + bytes(p); }, 0)) + " in all.";
    }
    function flip(id, change) {
      $("#" + id).addEventListener("click", function () {
        var now = this.getAttribute("aria-checked") !== "true";
        this.setAttribute("aria-checked", String(now));
        change(now);
        show();
      });
    }
    PARTS.forEach(function (p) { flip("bk-" + p[0], function (now) { on[p[0]] = now; }); });
    got.cameras.forEach(function (c, i) { flip("bkc-" + i, function (now) { cams[i] = now; }); });
    flip("bkAll", function (now) { every = now; });
    show();
    restore($("#bkBack")).catch(function (e) { $("#bkBack").innerHTML = '<p class="muted">' + esc(e.message) + "</p>"; });

    K.onClick(body, "bkGo", async function () {
      if (API.isMockVideo()) { UI.toast("Demo mode has nothing to back up"); return; }
      var pw = $("#bkPw");
      if (on.keys && !pw.value) { pw.focus(); throw new Error("Type your password to include passwords and keys."); }
      var r;
      try {
        r = await API.askBackup({
          parts: PARTS.map(function (p) { return p[0]; }).filter(function (p) { return on[p]; }),
          cameras: every ? null : got.cameras.filter(function (c, i) { return cams[i]; }).map(function (c) { return c.name; }),
          password: on.keys ? pw.value : ""
        });
      } catch (e) {
        /* Here a refusal is about the password. */
        throw new Error(e.message);
      }
      pw.value = "";
      API.openDownload(r.url);
      UI.toast("Your backup is downloading, " + size(r.size) + ".", "ok");
    });
  }

  /* ------------------------------------------------------- restore */

  var NAMES = {};
  PARTS.forEach(function (p) { NAMES[p[0]] = p[1]; });
  function many(n, word) { return n.toLocaleString("en-GB") + " " + word + (n === 1 ? "" : "s"); }
  function stamp(iso) { return window.DateRange.show(window.DateRange.key(iso)) + " at " + V.clock(iso); }

  function lastText(last) {
    if (!last) return "";
    if (!last.ok) return K.note("warn", "The last restore didn't work", "On " + esc(stamp(last.at)) + ". Everything was put back as it was.");
    var c = last.counts || {}, got = [];
    if (c.clips_added) got.push(many(c.clips_added, "clip"));
    if (c.tags) got.push("tags for " + many(c.tags, "clip"));
    if (c.photos) got.push("photos");
    if (c.highlights) got.push("highlights");
    if (c.settings) got.push("settings");
    if (c.keys) got.push("accounts and keys");
    return K.note("ok", "Backup restored", esc("On " + stamp(last.at) + ". " + (got.length ? "Put back: " + got.join(", ") + "." : "Everything was already here.") +
      (last.damaged ? " " + many(last.damaged, "damaged file") + " left out." : "")));
  }

  async function restore(box) {
    var got, timer;

    function busy(text, share) {
      box.innerHTML = '<div class="card bkpw" role="status"><b>' + esc(text) + '</b><div class="bkbar"><i style="width:' + Math.round((share || 0) * 100) + '%"></i></div></div>';
    }
    function pick() {
      box.innerHTML = lastText(got.last) +
        '<p class="muted bksum">Choose a zip made by this page. You\'ll see what is in it before anything changes.</p>' +
        K.acts('<label class="btn bkfile">' + icon("refresh") + 'Choose a backup<input type="file" id="bkFile" accept=".zip,application/zip"></label>');
      box.querySelector("#bkFile").addEventListener("change", async function () {
        var file = this.files[0];
        if (!file) return;
        if (API.isMockVideo()) { UI.toast("Demo mode has nothing to restore"); return; }
        busy("Uploading " + size(file.size) + "…", 0);
        try {
          got = await API.uploadBackup(file, function (share) {
            var bar = box.querySelector(".bkbar i");
            if (bar) bar.style.width = Math.round(share * 100) + "%";
            if (share === 1 && box.querySelector("b")) box.querySelector("b").textContent = "Checking the backup…";
          });
          choose();
        } catch (e) { UI.toast(e.message, "bad"); pick(); }
      });
    }

    function choose() {
      var f = got.found, on = {};
      var ids = PARTS.map(function (p) { return p[0]; }).filter(function (p) { return f.parts[p].files; });
      ids.forEach(function (p) { on[p] = p !== "keys" && p !== "settings"; });
      function detail(p) {
        var x = f.parts[p];
        if (p === "settings") return "Replaces the settings you have now. Passwords not in the backup stay as they are.";
        if (p === "keys") return "Replaces who can sign in and their passwords. Everyone signs in again afterwards." + (f.keeps_blink ? " Your Blink sign-in here is kept." : "");
        if (p === "tags") return many(x.files, "file") + ", " + x.new.toLocaleString("en-GB") + " missing here";
        return many(x.files, "file") + ", " + size(x.bytes) + ". " + (x.new ? x.new.toLocaleString("en-GB") + " missing here and will be added." : "All of them are already here.");
      }
      box.innerHTML = (got.problem ? K.note("warn", "Nothing was restored", esc(got.problem)) : "") +
        K.card(K.row("Backup from " + esc(f.made ? stamp(f.made) : "an unknown date"), esc(f.cameras.length ? "Clips from " + f.cameras.join(", ") : "No clips"))) +
        (f.problems.length ? K.note("warn", "Some files don't look right and will be left out", f.problems.map(function (p) { return esc(p[0] + ": " + p[2]); }).join("<br>")) : "") +
        K.card(ids.map(function (p) { return K.row(NAMES[p], detail(p), K.tog("rs-" + p, NAMES[p], on[p])); }).join("")) +
        '<div class="bkpart" id="rsTags">' + K.card(K.row("Tags you already have", "", K.select("rsTag", "Tags you already have", [["keep", "Keep"], ["replace", "Replace"]], "keep"))) + "</div>" +
        '<div class="card bkpw bkpart" id="rsPass" hidden><label for="rsPw">Your password for this app</label><input class="fld" type="password" id="rsPw" autocomplete="current-password"></div>' +
        '<p class="muted bksum">No clip or photo you have now is removed. The app restarts to finish, which takes about ten seconds and stops any live view.</p>' +
        K.acts('<button class="btn pri" id="rsGo">Restore</button><button class="btn" id="rsNo">Cancel</button>');
      var $ = function (s) { return box.querySelector(s); };
      function show() {
        $("#rsTags").hidden = !on.tags;
        $("#rsPass").hidden = !on.keys;
        $("#rsGo").disabled = !ids.some(function (p) { return on[p]; });
      }
      ids.forEach(function (p) {
        $("#rs-" + p).addEventListener("click", function () {
          on[p] = this.getAttribute("aria-checked") !== "true";
          this.setAttribute("aria-checked", String(on[p]));
          show();
        });
      });
      show();
      K.onClick(box, "rsNo", async function () { got = await API.forgetRestore(); pick(); });
      K.onClick(box, "rsGo", async function () {
        var parts = ids.filter(function (p) { return on[p]; }), pw = $("#rsPw");
        if (on.keys && !pw.value) { pw.focus(); throw new Error("Type your password to restore accounts and keys."); }
        if (!await UI.confirm("Restore this backup?", "The app restarts to finish." + (on.settings ? " Your settings now are replaced, and a copy is kept on the server." : ""), "Restore")) return;
        try { got = await API.startRestore({ parts: parts, tags: $("#rsTag").value, password: on.keys ? pw.value : "" }); }
        catch (e) { throw new Error(e.message); }     /* a refusal is about the password */
        watch();
      });
    }

    /* Until the app is back with an answer newer than the one before. */
    function watch() {
      var before = got.last && got.last.at;
      clearTimeout(timer);
      (async function look() {
        if (!box.isConnected) return;
        if (got.state === "unpacking") busy("Unpacking the backup…", got.total ? got.done / got.total : 0);
        else if (got.state === "restarting") {
          busy(got.restarts ? "Restarting the app…" : "Ready. Restart the app on the server to finish.", 1);
        } else if (got.state === "found") { choose(); return; }
        else if (got.state === "idle") {
          pick();
          if (got.last && got.last.at !== before) UI.toast(got.last.ok ? "Backup restored" : "The restore didn't work", got.last.ok ? "ok" : "bad");
          return;
        }
        timer = setTimeout(async function () {
          try { got = await API.restoreStatus(); } catch (e) {
            if (e.status === 401) { location.reload(); return; }
            /* away while it restarts */
          }
          look();
        }, 1200);
      })();
    }

    got = await API.restoreStatus();
    if (got.state === "found") choose();
    else if (got.state === "unpacking" || got.state === "restarting") watch();
    else pick();
  }

  S.SECTIONS.push({ id: "backup", group: "System", icon: "save", admin: true, title: "Backup", text: "Download or restore clips, tags and settings",
    words: "zip export import upload copy cache save download", draw: draw });
})();
