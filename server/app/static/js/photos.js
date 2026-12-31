/* ============================================================
 * photos.js - regular photos: looking through them by day, the
 * season video, and the page in Settings that says when to take them.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, D = window.DateRange, esc = V.esc, icon = V.icon;
  var P = window.Photos = {};
  Object.assign(V.PATHS, {
    bin: '<path d="M5 7h14M10 7V4.500h4V7M7 7l.8 12.500h8.400L17 7M10.500 10.500v5.500M13.500 10.500v5.500"/>'
  });

  function many(n, word) { return n.toLocaleString("en-GB") + " " + word + (n === 1 ? "" : "s"); }
  function admin() { var u = UI.user(); return !!(u && u.role === "admin"); }
  function space(b) {
    return b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : b >= 1e6 ? Math.round(b / 1e6) + " MB" : b ? "under 1 MB" : "0 MB";
  }
  /* "14:30" as 2:30 PM */
  function hm(t) { return V.clock("2026-01-01T" + t + ":00"); }
  function dayName(key) {
    var ago = V.daysAgo(D.parse(key)), s = V.longDay(D.parse(key)) + (key.slice(0, 4) !== D.today().slice(0, 4) ? " " + key.slice(0, 4) : "");
    return ago === 0 ? "Today, " + s : ago === 1 ? "Yesterday, " + s : s;
  }
  function stamp(p) { return D.show(p.day) + ", " + V.clock(p.time); }
  function href(cid) { return "#/photos/" + encodeURIComponent(cid); }
  function back(to, text) {
    return '<div class="back"><a class="linkb" href="' + to + '">' + icon("back") + esc(text) + "</a></div>";
  }
  function empty(title, text, more) {
    return '<div class="card empty"><h2>' + title + "</h2><p>" + text + "</p>" + (more || "") + "</div>";
  }
  function schedule(c) {
    if (c.every === "off") return "Not taking photos";
    if (c.every === "day") return "Every day at " + hm(c.at);
    return (c.every === "1" ? "Every hour" : "Every " + c.every + " hours") +
      (c.from || c.to ? ", " + hm(c.from || "00:00") + " to " + hm(c.to || "23:59") : "");
  }
  function lowDisk(all) {
    return all.disk_low ? '<div class="card note b">' + icon("warn") + "<div><b>No photos are being taken</b><small>The server's disk is nearly full. Photos start again when there is space.</small></div></div>" : "";
  }

  /* ---------------------------------------------------- every camera */

  P.photos = async function (root, cid) {
    root.innerHTML = '<div class="card empty" role="status">Loading photos…</div>';
    var all = await API.photos();
    if (cid) {
      var cam = all.cameras.filter(function (c) { return String(c.camera_id) === cid; })[0];
      if (cam) return camera(root, cam, all);
      root.innerHTML = back("#/photos", "Photos") + empty("That camera is not on the account", "It may have been removed in the Blink app.");
      return;
    }
    root.innerHTML = back("#/cameras", "Cameras") + '<div class="head"><div><h1>Photos</h1><p class="sub">Taken at set times, even when nothing moves.</p></div>' +
      (admin() ? '<a class="btn" href="#/settings/photos">Set times</a>' : "") + "</div>" + lowDisk(all) +
      (all.cameras.length ? '<div class="cams">' + all.cameras.map(function (c) {
        return '<a class="card cam" href="' + href(c.camera_id) + '"><span class="pic"><span class="nopic">No photos yet</span>' +
          (c.last ? '<img src="' + esc(API.photoUrl(c.camera_id, c.last.id, true)) + '" alt="" loading="lazy" onerror="this.remove()"><span class="when">' + esc(V.cap(V.recent(c.last.time))) + "</span>" : "") +
          '</span><span class="meta" style="padding-right:14px"><b>' + esc(c.name) + "</b><small>" + esc(schedule(c)) + "</small><small>" + many(c.count, "photo") + "</small></span></a>";
      }).join("") + "</div>" : empty("No cameras to show", "Blink did not list any cameras."));
  };

  /* ----------------------------------------------------- one camera */

  async function camera(root, cam, all) {
    var cid = cam.camera_id, name = esc(cam.name);
    var head = back("#/photos", "Photos") + '<div class="head"><div><h1>' + name + '</h1><p class="sub">' + esc(schedule(cam)) + "</p></div>" +
      '<a class="btn" href="#/season/' + encodeURIComponent(cid) + '">' + icon("film") + "Season video</a></div>" + lowDisk(all);
    if (!cam.count) {
      root.innerHTML = head + empty("No photos yet", cam.every === "off"
        ? (admin() ? "Choose when this camera takes one." : "An admin can choose when this camera takes one.")
        : cam.next ? "The next one is due " + esc(soon(cam.next)) + "." : "",
        admin() ? '<a class="btn' + (cam.every === "off" ? " pri" : "") + '" href="#/settings/photos">Set times</a>' : "");
      return;
    }
    root.innerHTML = head + '<div class="phg"><details class="card phpick"><summary><span id="phPick">Choose a day</span></summary><div class="phcal" id="phCal"></div></details>' +
      '<div><div id="phChip"></div><div id="phList"></div><button class="btn wide gap" id="phMore" hidden>Show older photos</button></div></div>';
    var list = root.querySelector("#phList"), more = root.querySelector("#phMore"), pick = root.querySelector(".phpick");
    pick.open = window.matchMedia("(min-width: 960px)").matches;
    var day = "", shown = [], turn = 0;

    function draw() {
      var html = "", last = "";
      shown.forEach(function (p) {
        if (p.day !== last) {
          html += (last ? "</div>" : "") + '<h2 class="day">' + esc(dayName(p.day)) + '</h2><div class="phgrid">';
          last = p.day;
        }
        html += '<button class="phtile" data-photo="' + p.id + '" aria-label="' + esc(stamp(p)) + '"><img src="' + esc(API.photoUrl(cid, p.id, true)) +
          '" alt="" loading="lazy" onerror="window.__thumbFail(this)"><span>' + esc(V.clock(p.time)) + "</span></button>";
      });
      list.innerHTML = html ? html + "</div>" : '<div class="card empty"><p style="margin:0">No photos on this day.</p></div>';
    }
    async function load(older) {
      var my = ++turn, q = { limit: 48 };
      if (day) q.day = day;
      if (older) q.before = shown[shown.length - 1].id;
      more.disabled = true;
      try {
        var got = await API.photoList(cid, q);
        if (my !== turn) return;
        shown = older ? shown.concat(got.photos) : got.photos;
        more.hidden = !got.more;
        draw();
      } catch (e) {
        if (my === turn) UI.toast("The photos could not be loaded. " + e.message, "bad");
      }
      more.disabled = false;
    }
    more.addEventListener("click", function () { load(true); });
    var cal = calendar(root.querySelector("#phCal"), cid, cam.first.day, cam.last.day, function (key) {
      day = key;
      root.querySelector("#phChip").innerHTML = key ? '<button class="chip datechip" aria-label="Show every day again">' + esc(D.show(key)) + ' <b aria-hidden="true">×</b></button>' : "";
      if (key && !window.matchMedia("(min-width: 960px)").matches) pick.open = false;
      load();
    });
    root.querySelector("#phChip").addEventListener("click", function (ev) { if (ev.target.closest("button")) cal.choose(""); });
    list.addEventListener("click", function (ev) {
      var b = ev.target.closest("[data-photo]");
      if (!b) return;
      viewer(root, cam, b.getAttribute("data-photo"), function (id, gone) {
        if (gone) {
          shown = shown.filter(function (p) { return p.id !== gone; });
          draw();
          cal.refresh();
        }
        var at = list.querySelector('[data-photo="' + id + '"]') || list.querySelector("[data-photo]");
        if (at) at.focus();
      });
    });
    await load();
  }

  function soon(iso) {
    var ago = V.daysAgo(iso);
    return (ago === 0 ? "today" : ago === -1 ? "tomorrow" : "on " + D.show(D.key(iso))) + " at " + V.clock(iso);
  }

  /* A month at a time. Only days with photos can be chosen. */
  function calendar(box, cid, first, last, chosen) {
    var month = last.slice(0, 7), day = "", turn = 0;
    function step(n) {
      var d = D.parse(month + "-01");
      d.setMonth(d.getMonth() + n);
      return D.key(d).slice(0, 7);
    }
    async function draw() {
      var my = ++turn, days = {}, failed = false;
      try { days = (await API.photoDays(cid, month)).days; } catch (e) { failed = true; }
      if (my !== turn) return;
      var start = D.parse(month + "-01"), blank = (start.getDay() + 6) % 7, cells = "";
      for (var i = 0; i < blank; i++) cells += "<span></span>";
      for (var d = start; D.key(d).slice(0, 7) === month; d = D.parse(D.add(D.key(d), 1))) {
        var key = D.key(d), n = days[key] || 0;
        cells += '<button data-day="' + key + '"' + (n ? "" : " disabled") + ' aria-pressed="' + (key === day) + '" aria-label="' + esc(V.longDay(d)) + ", " + (n ? many(n, "photo") : "no photos") + '">' +
          d.getDate() + (n ? "<small>" + n + "</small>" : "") + "</button>";
      }
      var focus = box.contains(document.activeElement) && document.activeElement.getAttribute("data-step");
      box.innerHTML = '<div class="phmonth"><button class="btn ic" data-step="-1" aria-label="Month before"' + (month <= first.slice(0, 7) ? " disabled" : "") + ">" + icon("back") +
        '</button><b aria-live="polite">' + esc(V.longDay(start).split(" ").pop()) + " " + month.slice(0, 4) + '</b><button class="btn ic" data-step="1" aria-label="Month after"' +
        (month >= last.slice(0, 7) ? " disabled" : "") + ">" + icon("fwd") + '</button></div><div class="phdays"><i aria-hidden="true">Mo</i><i aria-hidden="true">Tu</i><i aria-hidden="true">We</i><i aria-hidden="true">Th</i><i aria-hidden="true">Fr</i><i aria-hidden="true">Sa</i><i aria-hidden="true">Su</i>' +
        cells + '</div><p class="muted">' + (failed ? "The days could not be loaded." : "The small figure is the number of photos.") + "</p>";
      var b = focus && box.querySelector('[data-step="' + focus + '"]:not(:disabled)');
      if (b) b.focus();
    }
    function choose(key) {
      day = key;
      box.querySelectorAll("[data-day]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-day") === day)); });
      chosen(day);
    }
    box.addEventListener("click", function (ev) {
      var s = ev.target.closest("[data-step]"), b = ev.target.closest("[data-day]");
      if (s) { month = step(+s.getAttribute("data-step")); draw(); }
      if (b) choose(b.getAttribute("data-day") === day ? "" : b.getAttribute("data-day"));
    });
    draw();
    return { choose: choose, refresh: draw };
  }

  /* --------------------------------------------------- larger view */

  function viewer(root, cam, id, closed) {
    var cid = cam.camera_id, now = null, blob = null, gone = null, turn = 0;
    var dlg = document.createElement("dialog");
    dlg.className = "phview";
    dlg.setAttribute("aria-labelledby", "phvT");
    dlg.innerHTML = '<div class="phvtop"><div><h2 id="phvT" aria-live="polite">Loading…</h2><p>' + esc(cam.name) + '</p></div><button class="btn ic" data-do="close" aria-label="Close">×</button></div>' +
      '<div class="phvpic"><img alt="" id="phvImg"></div>' +
      '<div class="ctl"><button class="btn" data-do="older">' + icon("back") + 'Earlier</button><button class="btn" data-do="newer">Later' + icon("fwd") + "</button>" +
      '<button class="btn" data-do="share">' + icon("share") + 'Share</button><a class="btn" id="phvSave">' + "Download</a>" +
      (admin() ? '<button class="btn ic" data-do="delete" aria-label="Delete photo" title="Delete photo">' + icon("bin") + "</button>" : "") + "</div>";
    root.appendChild(dlg);
    var $ = function (s) { return dlg.querySelector(s); }, img = $("#phvImg");

    async function show(pid) {
      var my = ++turn, src = API.photoUrl(cid, pid);
      id = pid;
      blob = null;
      try {
        var got = await API.photo(cid, pid);
        if (my !== turn) return;
        now = got;
      } catch (e) {
        if (my !== turn) return;
        $("#phvT").textContent = e.message;
        return;
      }
      img.src = src;
      img.alt = "Photo from " + cam.name + ", " + stamp(now);
      $("#phvT").textContent = stamp(now);
      $('[data-do="older"]').disabled = !now.older;
      $('[data-do="newer"]').disabled = !now.newer;
      $("#phvSave").href = src;
      $("#phvSave").download = fileName();
      /* Fetched now, because iPhones only open the share menu from
       * inside the tap itself. */
      fetch(src).then(function (r) { return r.ok ? r.blob() : null; }).then(function (b) { if (my === turn) blob = b; }).catch(function () {});
    }
    function fileName() {
      var t = new Date(now.time);
      return (cam.name.replace(/[^A-Za-z0-9]+/g, "-").replace(/^-|-$/g, "") || "camera") + "-" + now.day + "-" +
        String(t.getHours()).padStart(2, "0") + String(t.getMinutes()).padStart(2, "0") + ".jpg";
    }
    async function remove() {
      var pid = now.id, next = now.older || now.newer;
      if (!await UI.confirm("Delete this photo?", "The photo from " + stamp(now) + " will be deleted from this server. This can't be undone.", "Delete photo", true)) return;
      try { await API.deletePhoto(cid, pid); }
      catch (e) { UI.toast("Not deleted. " + e.message, "bad"); return; }
      UI.toast("Photo deleted", "ok");
      closed(null, gone = pid);
      if (next && root.isConnected) show(next); else dlg.close();
    }
    dlg.addEventListener("click", function (ev) {
      if (ev.target === dlg) { dlg.close(); return; }
      var b = ev.target.closest("[data-do]"), what = b && b.getAttribute("data-do");
      if (what === "close") dlg.close();
      if (!now) return;
      if (what === "older" || what === "newer") show(now[what]);
      if (what === "delete") remove();
      if (what === "share") share(blob && new File([blob], fileName(), { type: "image/jpeg" }), "photo");
    });
    dlg.addEventListener("keydown", function (ev) {
      if (!now) return;
      if (ev.key === "ArrowLeft" && now.older) show(now.older);
      if (ev.key === "ArrowRight" && now.newer) show(now.newer);
    });
    dlg.addEventListener("close", function () { turn++; dlg.remove(); closed(id); });
    dlg.showModal();
    show(id);
  }

  /* Nothing may be awaited before navigator.share. */
  function share(file, word) {
    if (!file) { UI.toast("The " + word + " is still loading. Try again in a moment."); return; }
    function save() {
      API.saveBlob(file, file.name);
      if (window.isSecureContext) UI.toast(V.cap(word) + " saved. This browser has no share menu.", "ok");
      else UI.toast(V.cap(word) + " saved. iOS only shares from the secure address: " + API.httpsOrigin(), "bad");
    }
    if (!navigator.share || (navigator.canShare && !navigator.canShare({ files: [file] }))) { save(); return; }
    navigator.share({ files: [file] }).catch(function (e) {
      if (!e || e.name === "AbortError") return;
      if (e.name === "TypeError") save(); else UI.toast("The " + word + " could not be shared. " + e.message, "bad");
    });
  }

  /* -------------------------------------------------- season video */

  P.season = async function (root, cid) {
    root.innerHTML = '<div class="card empty" role="status">Loading…</div>';
    var got = await Promise.all([API.photos(), API.seasonJob()]), all = got[0], job = got[1].job;
    var cam = all.cameras.filter(function (c) { return String(c.camera_id) === cid; })[0];
    if (!cam) { root.innerHTML = back("#/photos", "Photos") + empty("That camera is not on the account", "It may have been removed in the Blink app."); return; }
    var today = D.today(), look = null, turn = 0;
    var want = { from: cam.first ? cam.first.day : D.add(today, -30), to: today, at: all.daily_at, speed: "5", clips: false };
    var kit = window.Settings.kit;

    root.innerHTML = back(href(cid), cam.name) + '<div class="head"><div><h1>Season video</h1><p class="sub">One photo a day from ' + esc(cam.name) + ", joined into a short video.</p></div></div>" +
      '<div class="phseason"><div><div class="card panel" style="margin-top:0">' + D.fields("se") + "</div>" +
      kit.card(kit.row("Time of day", "Each day uses the photo nearest this time.", '<input class="fld" type="time" id="seAt" aria-label="Time of day" value="' + esc(want.at) + '">') +
        kit.row("Speed", "", kit.select("seSpeed", "Speed", [["2", "2 days a second"], ["5", "5 days a second"], ["10", "10 days a second"]], want.speed)) +
        '<div id="seClipsRow" hidden>' + kit.swRow("seClips", false, "Fill days without a photo from clips", "Uses the picture of a clip from that day. Its date on the video says it is from a clip.") + "</div>") +
      '<div class="box card" id="seLook" role="status"></div>' + kit.acts('<button class="btn pri" id="seGo" disabled>Make the video</button>') +
      '</div><section id="seJob" aria-live="polite"></section></div>';
    var $ = function (s) { return root.querySelector(s); };

    function range() { return D.resolve(want.from, want.to, "", today) || { from: today, to: today }; }
    async function check() {
      var my = ++turn, r = range();
      try { look = await API.seasonLook(cid, { from: r.from || r.to, to: r.to || today, at: want.at, clips: want.clips }); }
      catch (e) { if (my === turn) { look = null; $("#seLook").textContent = e.message; buttons(); } return; }
      if (my !== turn || !root.isConnected) return;
      $("#seClipsRow").hidden = !look.clip_days && !want.clips;
      var gaps = look.span - look.days;
      var names = look.missing.slice(0, 6).map(function (m) { return m[0] === m[1] ? D.show(m[0]) : D.show(m[0]) + " to " + D.show(m[1]); });
      $("#seLook").innerHTML = (look.problem ? "<p><b>" + esc(look.problem) + "</b></p>"
          : "<p><b>" + many(look.days, "day") + ", about " + many(Math.max(1, Math.round(look.days / want.speed)), "second") + "</b></p>") +
        (want.clips && look.days > look.photo_days ? '<p class="muted">' + many(look.days - look.photo_days, "day") + (look.days - look.photo_days === 1 ? " uses" : " use") + " a picture from a clip.</p>" : "") +
        (gaps && look.days ? '<p class="muted">' + many(gaps, "day") + (gaps === 1 ? " has" : " have") + " no picture and will be left out: " + esc(names.join(", ")) + (look.missing.length > 6 ? " and others" : "") + ".</p>" : "") +
        (look.problem && look.clip_days && !want.clips ? '<p class="muted">' + many(look.clip_days, "day") + " without a photo " + (look.clip_days === 1 ? "has" : "have") + " a clip whose picture could be used. Turn that on above.</p>" : "") +
        (look.far ? '<p class="muted">' + many(look.far, "day") + (look.far === 1 ? " uses a picture" : " use pictures") + " taken more than 2 hours from " + esc(hm(want.at)) + ", so the light may change.</p>" : "") +
        (look.dates ? "" : '<p class="muted">This server can\'t write dates on the video, so it will have none.</p>');
      buttons();
    }
    function buttons() { $("#seGo").disabled = !look || !!look.problem || !!(job && job.state === "working"); }

    function paint() {
      var box = $("#seJob"), other = job && String(job.camera_id) !== cid;
      buttons();
      if (!job || job.state === "cancelled" || (other && job.state !== "working")) { box.innerHTML = ""; return; }
      if (job.state === "working") {
        if (!box.querySelector("#seStop")) {
          box.innerHTML = '<div class="card box"><h2>' + (other ? "A video from another camera is being made" : "Making the video") + '</h2><p class="muted" id="seMsg"></p><p class="muted">You can leave this page. The video will be here when you come back.</p>' + kit.acts('<button class="btn" id="seStop">Stop</button>') + "</div>";
          box.querySelector("#seStop").addEventListener("click", async function () {
            this.disabled = true;
            try { await API.stopSeason(job.id); } catch (e) { UI.toast(e.message, "bad"); this.disabled = false; }
          });
        }
        box.querySelector("#seMsg").textContent = job.message;
        return;
      }
      if (job.state === "failed") { box.innerHTML = kit.note("b", "The video was not made", esc(job.error)); return; }
      var src = API.seasonUrl(job.id), name = (cam.name.replace(/[^A-Za-z0-9]+/g, "-") || "camera") + "-" + job.first + "-to-" + job.last + ".mp4", blob = null;
      box.innerHTML = '<div class="stage"><video controls playsinline preload="metadata" src="' + esc(src) + '#t=0.01" style="object-fit:contain"></video></div>' +
        '<p class="gap"><b>' + esc(D.show(job.first)) + " to " + esc(D.show(job.last)) + '</b></p><p class="muted">' + many(job.days, "day") +
        (job.from_clips ? ", " + job.from_clips + " from clips" : "") + ", " + space(job.size) + ". Kept until the next video is made or the server restarts.</p>" +
        (job.unreadable ? '<p class="muted">' + many(job.unreadable, "picture") + " could not be read and " + (job.unreadable === 1 ? "was" : "were") + " left out.</p>" : "") +
        kit.acts('<button class="btn pri" id="seShare">' + icon("share") + 'Share</button><a class="btn" download="' + esc(name) + '" href="' + esc(src) + '">Download</a>');
      fetch(src).then(function (r) { return r.ok ? r.blob() : null; }).then(function (b) { blob = b; }).catch(function () {});
      box.querySelector("#seShare").addEventListener("click", function () { share(blob && new File([blob], name, { type: "video/mp4" }), "video"); });
    }
    async function follow() {
      while (job && job.state === "working" && root.isConnected) {
        await new Promise(function (r) { setTimeout(r, 1500); });
        try { job = (await API.seasonJob()).job; } catch (e) { if (e.status === 401) return; continue; }
        if (root.isConnected) paint();
      }
    }

    D.bind(root, { id: "se", max: today, get: function () { return { from: want.from, to: want.to }; },
      set: function (a, b) { want.from = a; want.to = b; check(); } })();
    $("#seAt").addEventListener("change", function () { if (this.value) { want.at = this.value; check(); } else this.value = want.at; });
    $("#seSpeed").addEventListener("change", function () { want.speed = this.value; check(); });
    kit.onSwitch(root, "seClips", async function (on) { want.clips = on; await check(); });
    $("#seGo").addEventListener("click", async function () {
      var r = range();
      this.disabled = true;
      try {
        job = await API.startSeason(cid, { from: r.from || r.to, to: r.to || today, at: want.at, speed: +want.speed, clips: want.clips });
        paint();
        follow();
      } catch (e) { UI.toast(e.message, "bad"); buttons(); }
    });
    paint();
    check();
    follow();
  };

  /* ------------------------------------------------------ settings */

  var EVERY = [["off", "Off"], ["1", "Every hour"], ["2", "Every 2 hours"], ["4", "Every 4 hours"], ["6", "Every 6 hours"], ["day", "Once a day"]];
  var KEEP = [["30", "30 days"], ["90", "90 days"], ["180", "6 months"], ["365", "1 year"], ["730", "2 years"], ["0", "For ever"]];

  P.settings = async function (body) {
    var kit = window.Settings.kit, all = await API.photos();
    if (!admin()) { body.innerHTML = kit.note("w", "Only an admin can change this", "You can still look at the photos.", '<a class="btn" href="#/photos">Photos</a>'); return; }

    function time(id, label, value) { return '<input class="fld" type="time" id="' + id + '" aria-label="' + esc(label) + '" value="' + esc(value) + '">'; }
    function status(c) {
      var t = c.last_try, out = [];
      if (t.time && !(t.ok && !t.message)) out.push((t.ok ? "" : "No photo ") + V.recent(t.time) + ": " + t.message);
      else if (t.time) out.push("Last photo " + V.recent(t.time) + ".");
      if (c.next) out.push("Next due " + soon(c.next) + ".");
      return out.map(V.cap).join(" ");
    }
    function camCard(c, i) {
      var on = c.every !== "off", n = esc(c.name);
      return '<div class="card phset">' + kit.row(n, on ? "Wakes the camera for " + many(c.per_day, "photo") + " a day." : "", kit.select("phE" + i, "How often, " + c.name, EVERY, c.every)) +
        (c.every === "day" ? kit.row("Time", "", time("phAt" + i, "Time, " + c.name, c.at)) : "") +
        (on && c.every !== "day" ? kit.row("Only between", "Leave both empty for day and night.", '<span class="phtimes">' + time("phF" + i, "From, " + c.name, c.from) + "<span>and</span>" + time("phT" + i, "Until, " + c.name, c.to) + "</span>") : "") +
        (on ? '<p class="phstat muted">' + esc(status(c)) + "</p>" : "") + "</div>";
    }
    function draw() {
      var cams = all.cameras.filter(function (c) { return c.on_account; });
      var total = cams.reduce(function (n, c) { return n + c.per_day; }, 0);
      body.innerHTML = lowDisk(all) +
        '<p class="muted" style="margin-bottom:12px">Every photo wakes the camera and uses some of its battery. More photos a day means changing batteries sooner. Cameras take turns, so a photo can be some minutes after its time. One is skipped if the camera is busy or offline, or someone is watching live.</p>' +
        (cams.length ? cams.map(camCard).join("") : kit.card(kit.row("No cameras to show", "This server may not be signed in to Blink."))) +
        '<p class="muted" id="phTotal">' + (total ? "All cameras together: " + many(total, "photo") + " a day." : "No camera is taking photos.") + "</p>" +
        '<h3 class="sgrp">Keeping them</h3>' + kit.card(
          kit.row("Keep photos for", "Older ones are deleted.", kit.select("phKeep", "Keep photos for", KEEP, all.keep_days)) +
          kit.swRow("phDaily", all.keep_daily, "Keep one photo a day for ever", "So that a season video can still be made years later.") +
          kit.row("Time of the daily photo", "The photo nearest this time is the one kept.", time("phDailyAt", "Time of the daily photo", all.daily_at)) +
          kit.row("Space used", "", '<span class="val">' + space(all.bytes) + "</span>")) +
        kit.SAVES + kit.acts('<a class="btn" href="#/photos">See the photos</a>');

      cams.forEach(function (c, i) {
        function put(key) {
          return async function (v) {
            if (key === "at" && !v) throw new Error("Choose a time.");
            var change = {}, cameras = {};
            change[key] = v;
            cameras[c.camera_id] = change;
            all = await API.savePhotoSettings({ cameras: cameras });
            redraw(key === "every" ? "phE" + i : key === "at" ? "phAt" + i : key === "from" ? "phF" + i : "phT" + i);
          };
        }
        kit.onField(body, "phE" + i, put("every"));
        kit.onField(body, "phAt" + i, put("at"));
        kit.onField(body, "phF" + i, put("from"));
        kit.onField(body, "phT" + i, put("to"));
      });
      /* Says what a shorter time would delete before it does. */
      async function agreed(days, daily) {
        var old = await API.oldPhotos(days, daily);
        return !old.count || UI.confirm("Delete " + many(old.count, "older photo") + "?", "They are past the time you chose, and take up " + space(old.bytes) + ". This can't be undone.", "Delete them", true);
      }
      kit.onField(body, "phKeep", async function (v) {
        if (!await agreed(+v, all.keep_daily)) throw new Error("Nothing was deleted.");
        all = await API.savePhotoSettings({ keep_days: +v });
      });
      kit.onSwitch(body, "phDaily", async function (on) {
        if (!on && !await agreed(all.keep_days, false)) return false;
        all = await API.savePhotoSettings({ keep_daily: on });
      });
      kit.onField(body, "phDailyAt", async function (v) {
        if (!v) throw new Error("Choose a time.");
        all = await API.savePhotoSettings({ daily_at: v });
      });
    }
    function redraw(focus) {
      draw();
      var el = body.querySelector("#" + focus);
      if (el) el.focus();
    }
    draw();
  };
})();
