/* ============================================================
 * autobackup.js - Automatic backup, a page under Settings: copy new
 * clips, pictures, tags and settings to a network drive or a folder
 * every few days or hours (app/autobackup on the server).
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, S = window.Settings, K = S.kit, esc = V.esc;

  var PARTS = [
    ["videos", "Clip videos", "One folder for each camera"],
    ["thumbnails", "Clip pictures", "The thumbnail of each clip"],
    ["tags", "Tags and descriptions", "One file for each clip, and a spreadsheet of them all"],
    ["photos", "Regular photos", "Photos taken at set times"],
    ["highlights", "Highlights videos", "From all cameras"],
    ["settings", "Settings", "The last ten versions, without passwords"]
  ];
  var FOLDERS = [["videos", "Clip videos"], ["thumbnails", "Clip pictures"], ["tags", "Tags and descriptions"]];

  function size(n) { return n >= 1e9 ? (n / 1e9).toFixed(1) + " GB" : n >= 1e6 ? Math.round(n / 1e6) + " MB" : Math.max(1, Math.round(n / 1e3)) + " KB"; }
  function stamp(iso) { return window.DateRange.show(window.DateRange.key(iso)) + " at " + V.clock(iso); }
  function range(n) { var out = []; for (var i = 1; i <= n; i++) out.push([i, i]); return out; }
  function field(id, label, hint, type, value, ph) {
    return '<div class="row v"><label for="' + id + '"><b>' + label + "</b>" + (hint ? "<small>" + hint + "</small>" : "") + "</label>" +
      '<input class="fld" id="' + id + '" type="' + type + '" autocomplete="' + (type === "password" ? "new-password" : "off") +
      '" autocapitalize="none" spellcheck="false" value="' + esc(value) + '" placeholder="' + esc(ph || "") + '"></div>';
  }

  function placeText(p) {
    if (!p) return "Not chosen yet";
    if (p.kind === "folder") return "A folder on the server";
    return p.server + ", " + [p.share].concat(p.folder ? [p.folder] : []).join("/");
  }

  function status(s) {
    if (s.job) {
      var share = s.job.total ? Math.min(1, s.job.done / s.job.total) : 0;
      return '<div class="card bkpw" role="status"><b>' + esc(s.job.text) + (s.job.total ? ", " + size(s.job.done) + " of " + size(s.job.total) : "") +
        '</b><div class="bkbar"><i style="width:' + Math.round(share * 100) + '%"></i></div></div>' + K.acts('<button class="btn" id="abStop">Stop</button>');
    }
    var r = s.result, bad = r && !r.ok;
    var n = r && r.ok ? Object.keys(r.counts).reduce(function (a, k) { return a + r.counts[k]; }, 0) : 0;
    return (bad ? K.note("warn", "The last backup didn't finish", esc(stamp(r.at) + ". " + r.problem) + (s.retrying ? " It will be tried again soon." : "")) : "") +
      K.card(K.row("Next backup", "", '<span class="val">' + (s.next ? esc(stamp(s.next)) : "Off") + "</span>") +
        K.row("Last finished", r && r.ok ? (n ? n.toLocaleString("en-GB") + (n === 1 ? " new file, " : " new files, ") + size(r.bytes) : "Nothing new to copy") : "",
          '<span class="val">' + (s.last_ok ? esc(stamp(s.last_ok)) : "Never") + "</span>")) +
      (s.place ? K.acts('<button class="btn pri" id="abNow">Back up now</button>') : "");
  }

  async function draw(body) {
    var s = await API.autoBackup(), timer;
    var kind = s.place ? s.place.kind : "share", p = s.place || {};

    body.innerHTML =
      '<p class="muted">Copies anything new to another drive. Clips you delete from the app stay in the backup.</p>' +
      '<div id="abStatus"></div>' +
      '<h2 class="sgrp">Where backups go</h2>' +
      K.card(K.row("Now", "", '<span class="val" id="abPlace"></span>') +
        K.row("Save to", "", K.select("abKind", "Save to", [["share", "Network drive"], ["folder", "Folder on the server"]], kind)) +
        '<div id="abShare">' +
        field("abServer", "Address", "Of the NAS, router or computer that shares the folder.", "text", p.server || "", "192.168.1.20") +
        field("abName", "Shared folder", "Its name on the network drive.", "text", p.share || "", "Backups") +
        field("abFolder", "Folder inside it", "Made if it isn't there. Leave empty for none.", "text", p.folder || "", "Cameras") +
        field("abUser", "Username", "Leave empty for a folder open to guests.", "text", p.username || "") +
        field("abPw", "Password", "Kept on this server and never shown again.", "password", "", s.password_saved ? "Saved" : "") + "</div>" +
        '<div class="row v" id="abLocal"><small>This is the backups folder next to the app, or the one named by BACKUP_FOLDER in the .env file. On the same disk as the app, it won\'t help if that disk fails. An external drive must be connected whenever the app starts.</small></div>') +
      K.acts('<button class="btn" id="abSave">Check and save</button>') +
      '<h2 class="sgrp">When</h2>' +
      K.card(K.swRow("abOn", s.on, "Back up automatically", "Admins get an alert if it fails three times in a row.") +
        K.row("Every", "", '<span class="abevery"><span id="abEveryBox"></span>' + K.select("abUnit", "Days or hours", [["days", "Days"], ["hours", "Hours"]], s.unit) + "</span>") +
        '<div id="abTimeRow">' + K.row("Time", "", '<input class="fld" type="time" id="abTime" aria-label="Time of day" value="' + esc(s.time) + '">') + "</div>") +
      '<h2 class="sgrp">What to back up</h2>' +
      K.card(PARTS.map(function (x) { return K.swRow("abP-" + x[0], s.parts.indexOf(x[0]) >= 0, x[1], x[2]); }).join("")) +
      '<div class="bkpart">' + K.card(K.swRow("abAll", !s.cameras, "All cameras", "Including any you add later") +
        '<div id="abCams">' + s.all_cameras.map(function (c, i) {
          return K.swRow("abC-" + i, !s.cameras || s.cameras.indexOf(c) >= 0, esc(c), "");
        }).join("") + "</div>") + "</div>" +
      '<h2 class="sgrp">Folder names</h2>' +
      K.card(FOLDERS.map(function (f) { return field("abF-" + f[0], f[1], "", "text", s.folders[f[0]]); }).join("")) +
      '<p class="muted bksum">After a change, new files go in the new folder. Rename the old one to match, or everything is copied again.</p>' +
      K.SAVES +
      '<h2 class="sgrp">Restore</h2><p class="muted bksum">See what is in the backup, then choose what to put back. Accounts, passwords and keys are never in it.</p>' +
      K.acts('<button class="btn" id="abBack">Restore from this backup</button>');

    var $ = function (q) { return body.querySelector(q); };

    function show() {
      $("#abPlace").textContent = placeText(s.place);
      $("#abShare").hidden = $("#abKind").value !== "share";
      $("#abLocal").hidden = $("#abKind").value === "share";
      $("#abTimeRow").hidden = s.unit !== "days";
      $("#abCams").hidden = !s.cameras;
      $("#abBack").disabled = !s.place || !!s.job;
      $("#abSave").disabled = !!s.job;
      $("#abOn").setAttribute("aria-checked", String(s.on));
      $("#abStatus").innerHTML = status(s);
      K.onClick(body, "abNow", async function () { await API.runAutoBackup(); await look(); });
      K.onClick(body, "abStop", async function () { await API.stopAutoBackup(); await look(); });
      clearTimeout(timer);
      timer = setTimeout(function () { look().catch(function () { timer = setTimeout(look, 5000); }); }, s.job ? 1500 : 30000);
    }
    async function look() {
      if (!body.isConnected || !$("#abStatus")) return;
      s = await API.autoBackup();
      if ($("#abStatus")) show();
    }
    async function put(patch) { s = await API.putAutoBackup(patch); show(); }

    function every() {
      $("#abEveryBox").innerHTML = K.select("abEvery", "How many", range(s.unit === "days" ? 30 : 23), s.every);
      K.onField(body, "abEvery", function (v) { return put({ every: parseInt(v, 10) }); });
    }
    every();
    K.onField(body, "abUnit", async function (v) {
      await put({ unit: v, every: v === "hours" ? Math.min(s.every === 1 ? 6 : s.every, 23) : 1 });
      every();
    });
    K.onField(body, "abTime", function (v) { return put({ time: v }); });
    K.onSwitch(body, "abOn", function (on) { return put({ on: on }); });
    PARTS.forEach(function (x) {
      K.onSwitch(body, "abP-" + x[0], function (on) {
        return put({ parts: PARTS.map(function (y) { return y[0]; }).filter(function (y) { return y === x[0] ? on : s.parts.indexOf(y) >= 0; }) });
      });
    });
    K.onSwitch(body, "abAll", async function (on) {
      await put({ cameras: on ? null : s.all_cameras });
      s.all_cameras.forEach(function (c, i) { if ($("#abC-" + i)) $("#abC-" + i).setAttribute("aria-checked", "true"); });
    });
    s.all_cameras.forEach(function (c, i) {
      K.onSwitch(body, "abC-" + i, function (on) {
        var now = (s.cameras || []).filter(function (x) { return x !== c; });
        return put({ cameras: on ? now.concat(c) : now });
      });
    });
    FOLDERS.forEach(function (f) {
      K.onField(body, "abF-" + f[0], function (v) {
        var names = Object.assign({}, s.folders);
        names[f[0]] = v;
        return put({ folders: names });
      });
    });
    $("#abKind").addEventListener("change", show);

    K.onClick(body, "abSave", async function () {
      var to = { kind: $("#abKind").value };
      if (to.kind === "share") {
        to = { kind: "share", server: $("#abServer").value, share: $("#abName").value, folder: $("#abFolder").value, username: $("#abUser").value };
        if ($("#abPw").value) to.password = $("#abPw").value;
      }
      s = await API.putBackupPlace(to);
      $("#abPw").value = "";
      $("#abPw").placeholder = s.password_saved ? "Saved" : "";
      show();
      UI.toast("It works. Backups will go there.", "ok");
    });
    K.onClick(body, "abBack", async function () {
      await API.restoreAutoBackup();
      location.hash = "#/settings/backup";
      UI.toast("Choose what to put back under Restore a backup.", "ok");
    });
    show();
  }

  S.SECTIONS.push({ id: "autobackup", group: "System", icon: "refresh", admin: true, title: "Automatic backup", text: "Copy new clips to another drive on a schedule",
    words: "schedule cron nas network share smb drive folder daily hourly backup", draw: draw });
})();
