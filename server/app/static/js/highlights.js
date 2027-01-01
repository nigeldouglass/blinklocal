/* ============================================================
 * highlights.js - the day's best clips as one short video, and the
 * night's as another: the list, one video, the way in from Home, and
 * the admin's settings.
 * ============================================================ */
(function () {
  "use strict";

  var V = window.Views, S = window.Settings, esc = V.esc, icon = V.icon;
  var H = window.Highlights = {};
  var AHEAD_BYTES = 40 * 1024 * 1024;

  function clipsWord(n) { return n + (n === 1 ? " clip" : " clips"); }
  function mmss(n) { n = Math.round(n); return Math.floor(n / 60) + ":" + String(n % 60).padStart(2, "0"); }
  /* "2026-12-30" as a local midday, so no time zone moves the date. */
  function noon(date) { return date + "T12:00:00"; }
  function dayName(date) {
    var n = V.daysAgo(noon(date));
    return n === 0 ? "Today" : n === 1 ? "Yesterday" : V.longDay(new Date(noon(date)));
  }
  var KIND = { day: "The day", night: "Overnight" };
  function which(x) { return dayName(x.date) + (x.kind === "night" ? ", overnight" : ""); }
  function picture(v) {
    return '<span class="th ph"><img src="' + esc(API.highlightsPictureUrl(v)) + '" alt="" loading="lazy" onerror="window.__thumbFail(this)"><em>' + mmss(v.seconds) + "</em></span>";
  }
  function cameras(v) {
    var n = v.parts.map(function (p) { return p.camera; }).filter(function (c, i, a) { return a.indexOf(c) === i; }).length;
    return clipsWord(v.parts.length) + " from " + n + (n === 1 ? " camera" : " cameras");
  }

  /* Follow the build until it ends or the page is left. */
  function follow(root, draw, ended) {
    if (root.hlTimer) return;
    root.hlTimer = setInterval(async function () {
      if (!root.isConnected) { clearInterval(root.hlTimer); return; }
      var job;
      try { job = (await API.highlightsJob()).job; } catch (e) { return; }
      if (!root.isConnected) return;
      if (job && job.state === "working") { draw(job); return; }
      clearInterval(root.hlTimer);
      root.hlTimer = null;
      ended(job);
    }, 1500);
  }
  function jobCard(job) {
    return '<div class="card note ok hljob">' + icon("refresh", "spin") + "<div><b>Making a video</b><small>" + esc(which(job)) +
      '</small><small role="status">' + esc(job.message) + "…</small></div>" + (job.can_stop ? '<button class="btn" data-stop>Stop</button>' : "") + "</div>";
  }

  /* ------------------------------------------------------- the pages */

  V.highlights = function (root, id) { return id ? one(root, id) : all(root); };

  async function all(root) {
    var head = '<div class="head"><h1>Library</h1></div>' + V.librarySwitch("highlights");
    root.innerHTML = head + '<div class="card empty" role="status">Loading…</div>';
    var got = await API.highlights();
    root.innerHTML = head + '<p class="muted">A few seconds from each of the day\'s best clips, as one short video. Overnight runs from noon to noon.</p><div id="hlJob"></div><div id="hlDays"></div>';
    var jobEl = root.querySelector("#hlJob"), daysEl = root.querySelector("#hlDays");

    function item(d) {
      var v = d.video, busy = got.job && got.job.state === "working";
      if (v) {
        return '<a class="cover" href="#/highlights/' + d.id + '">' + picture(v) + "<b>" + KIND[d.kind] + "</b><small>" + cameras(v) + "</small>" +
          (v.early ? "<small>Made before the " + d.kind + " was over</small>" : "") + "</a>";
      }
      return '<div class="line"><div><b>' + KIND[d.kind] + "</b><small>" + (d.enough ? clipsWord(d.clips) + " to choose from" +
        (d.now ? (d.kind === "day" ? ". Today isn't over yet" : ". The night isn't over yet") : "") : esc(d.why)) + "</small></div>" +
        (d.enough ? '<button class="btn" data-make="' + d.id + '"' + (busy ? " disabled" : "") + ' aria-label="Make a video of ' + esc(which(d)) + '">Make</button>' : "") + "</div>";
    }
    function draw() {
      var html = "", days = got.days.filter(function (d) { return d.video || d.clips || d.now; });
      days.map(function (d) { return d.date; }).filter(function (x, i, a) { return a.indexOf(x) === i; }).forEach(function (date) {
        var mine = days.filter(function (d) { return d.date === date; });
        var made = mine.filter(function (d) { return d.video; }).map(item).join("");
        html += '<section><h2 class="day">' + esc(dayName(date)) + "</h2>" + (made ? '<div class="covers">' + made + "</div>" : "") +
          mine.filter(function (d) { return !d.video; }).map(item).join("") + "</section>";
      });
      daysEl.innerHTML = days.some(function (d) { return d.video || d.enough; }) ? '<div class="days">' + html + "</div>"
        : '<div class="start"><h2>No videos yet</h2><p>A video needs at least 3 clips from one day with something to show.</p></div>';
      var j = got.job;
      jobEl.innerHTML = j && j.state === "working" ? jobCard(j) : "";
      if (j && j.state === "working") follow(root, function (now) { got.job = now; jobEl.innerHTML = jobCard(now); }, finished);
    }
    async function finished(job) {
      got = await API.highlights();
      if (!root.isConnected) return;
      draw();
      if (job && job.state === "failed") UI.toast(job.error, "bad");
      if (job && job.state === "ready") UI.toast("The video is ready", "ok", { label: "Watch", run: function () { location.hash = "#/highlights/" + job.video; } });
    }
    root.addEventListener("click", async function (ev) {
      var b = ev.target.closest("[data-make],[data-stop]");
      if (!b) return;
      b.disabled = true;
      try {
        if (b.hasAttribute("data-stop")) await API.stopHighlights();
        else {
          got.job = await API.makeHighlights(b.getAttribute("data-make"));
          draw();
          jobEl.scrollIntoView({ block: "nearest" });
        }
      } catch (e) { UI.toast(e.message, "bad"); b.disabled = false; }
    });
    draw();
  }

  async function one(root, id) {
    root.innerHTML = '<div class="card empty" role="status">Loading…</div>';
    var got = await API.highlights();
    var d = got.days.filter(function (x) { return x.id === id; })[0], v = d && d.video;
    var back = '<div class="top"><a class="linkb" href="#/highlights">' + icon("back") + "Highlights</a></div>";
    if (!v) {
      root.innerHTML = back + '<div class="card empty gap"><h2>This video is no longer here</h2><p>Videos are deleted after a while. It can be made again while its clips are here.</p></div>';
      return;
    }
    var facts = [KIND[v.kind], mmss(v.seconds), cameras(v)].join(" · ");
    root.innerHTML = back + "<h1>" + esc(dayName(v.date)) + '</h1><p class="sub" style="margin-bottom:12px">' + esc(facts) + "</p>" +
      '<div class="stage clipstage"><video id="hlVideo" controls playsinline preload="metadata" poster="' + esc(API.highlightsPictureUrl(v)) + '" src="' + esc(API.highlightsFileUrl(v)) + '"></video></div>' +
      '<div class="ctl"><button class="btn pri" id="hlShare">' + icon("share") + 'Share</button><a class="btn" id="hlSave" href="' + esc(API.highlightsFileUrl(v, true)) + '">Download</a>' +
        Speed.html() + '<button class="btn" id="hlAgain">Make it again</button></div>' +
      '<p class="muted gap" id="hlNote" role="status" hidden></p><div id="hlJob" class="gap"></div>' +
      '<p class="muted gap">Made ' + esc(V.recent(new Date(v.made_at * 1000).toISOString())) + "." +
        (v.early ? " The " + v.kind + " wasn't over, so later clips are missing." : "") +
        (v.not_here ? " " + clipsWord(v.not_here) + (v.not_here === 1 ? " was" : " were") + " left out because the video wasn't on this server." : "") + "</p>" +
      '<div class="sec"><h2>In this video</h2></div><div class="card kids momlist">' + v.parts.map(function (p, i) {
        var at = V.clock(p.time);
        return '<div class="kid"><button class="mompart" data-part="' + i + '" aria-label="Play from ' + esc(at + ", " + p.camera) + '"><span class="th ph">' +
          (p.clip ? '<img src="' + esc(API.clipThumbUrl(p.clip)) + '" alt="" loading="lazy" onerror="window.__thumbFail(this)">' : "") + "</span><span><b>" + esc(at) + "</b> <small>" + mmss(p.at) +
          '</small><small class="momsum">' + esc(p.camera) + (p.subject ? " · " + esc(V.cap(p.subject)) : "") + "</small></span></button>" +
          (p.clip ? '<a class="btn" href="#/clip/' + encodeURIComponent(p.clip) + '" aria-label="Open the clip from ' + esc(at) + '">Open</a>' : "") + "</div>";
      }).join("") + "</div>";

    var $ = function (s) { return root.querySelector(s); };
    var video = $("#hlVideo"), button = $("#hlShare"), blob = null, busy = false;
    Speed.bind(root, video);
    function say(t) { $("#hlNote").textContent = t || ""; $("#hlNote").hidden = !t; }
    function face(t) { button.innerHTML = icon("share") + t; }

    root.addEventListener("click", function (ev) {
      var b = ev.target.closest("[data-part]");
      if (ev.target.closest("a[href^='#/clip/']")) { V.sequence = null; V.back = { href: "#/highlights/" + id, label: "Highlights" }; }
      if (!b) return;
      video.currentTime = v.parts[+b.getAttribute("data-part")].at + 0.05;
      video.play().catch(function () { /* the controls are there */ });
      video.scrollIntoView({ block: "nearest" });
    });
    video.addEventListener("timeupdate", function () {
      v.parts.forEach(function (p, i) {
        var on = video.currentTime >= p.at && video.currentTime < p.at + p.seconds, b = $('[data-part="' + i + '"]');
        if (on) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current");
      });
    });

    async function load() {
      var r = await fetch(API.highlightsFileUrl(v));
      if (!r.ok) throw new Error("The video could not be fetched.");
      return r.blob();
    }
    function give() {
      var name = "Highlights_" + v.date + (v.kind === "night" ? "_night" : "") + ".mp4";
      sendFiles([new File([blob], name, { type: "video/mp4" })], "Highlights, " + which(v)).then(function (how) {
        if (how === "late") { face("Share now"); say("The video is ready. Press Share now."); return; }
        face("Share");
        say("");
        if (how === "none") { API.saveBlob(blob, name); UI.toast(sendFiles.savedInstead("Video"), window.isSecureContext ? "ok" : "bad"); }
      });
    }
    button.addEventListener("click", async function () {
      if (busy) return;
      if (blob) { give(); return; }
      busy = button.disabled = true;
      say("Copying the video to this device…");
      try { blob = await load(); } catch (e) { UI.toast(e.message, "bad"); }
      busy = button.disabled = false;
      say("");
      if (blob && root.isConnected) give();
    });
    /* Fetched ahead where there is a share menu, so the tap opens it. */
    if (navigator.share && v.size < AHEAD_BYTES) setTimeout(function () {
      if (root.isConnected && !blob && !busy) load().then(function (b) { blob = blob || b; }, function () { /* the tap tries again */ });
    }, 1500);

    /* ---- making it again ---- */
    function drawJob(job) {
      $("#hlAgain").disabled = true;
      $("#hlJob").innerHTML = jobCard(job);
      $("#hlJob [data-stop]") && $("#hlJob [data-stop]").addEventListener("click", function () { API.stopHighlights().catch(function (e) { UI.toast(e.message, "bad"); }); });
    }
    function ended(job) {
      $("#hlJob").innerHTML = "";
      $("#hlAgain").disabled = false;
      if (job && job.state === "failed") UI.toast(job.error, "bad");
      if (job && job.state === "ready" && job.video === id) {
        var fresh = document.createElement("div");       /* drops the old listeners */
        fresh.className = root.className;
        root.replaceWith(fresh);
        UI.toast("The new video is ready", "ok");
        one(fresh, id);
      }
    }
    $("#hlAgain").addEventListener("click", async function () {
      try { drawJob(await API.makeHighlights(id)); follow(root, drawJob, ended); }
      catch (e) { UI.toast(e.message, "bad"); }
    });
    if (got.job && got.job.state === "working") { drawJob(got.job); follow(root, drawJob, ended); }
  }

  /* ------------------------------------------------------- Home */

  H.home = function () {
    return '<section><div class="sec"><h2>Highlights</h2><a class="linkb" href="#/highlights">All videos' + icon("fwd") +
      '</a></div><div id="hlHome"><p class="muted">The best clips of each day, as one short video.</p></div></section>';
  };
  /* The newest video: a large picture on a computer, a row on a phone. */
  H.fillHome = async function (root, large) {
    try {
      var v = (await API.highlightsLatest()).video, box = root.querySelector("#hlHome");
      if (!v || !box) return;
      var words = "<b>" + KIND[v.kind] + "</b><small>" + esc(dayName(v.date)) + "</small>";
      box.innerHTML = '<a class="' + (large ? "cover" : "hl") + '" href="#/highlights/' + v.id + '">' + picture(v) + (large ? words : '<span class="t">' + words + "</span>") + "</a>";
    } catch (e) { /* the link above still works */ }
  };

  /* ------------------------------------------------------- Settings */

  async function settings(body) {
    var K = S.kit, s = await API.highlightsSettings();
    function options(list, now, text) {
      if (list.indexOf(now) < 0) list.push(now);
      return list.sort(function (a, b) { return a - b; }).map(function (n) { return [n, text(n)]; });
    }
    function used() {
      return s.videos ? s.videos + (s.videos === 1 ? " video, " : " videos, ") + (s.used < 1e6 ? "under 1" : Math.round(s.used / 1e6)) + " MB" : "None";
    }
    body.innerHTML = K.card(K.swRow("hlAuto", s.auto, "Make them every day", "The day before, and the night that followed. If this is off, a video is made when someone asks for one.") +
        K.row("Time", "Last night's video stops at this time if it is before noon.", '<input class="fld" type="time" id="hlTime" aria-label="Time of day" value="' + esc(s.time) + '">')) +
      '<h3 class="sgrp">Space</h3>' + K.card(
        K.row("Keep videos for", "", K.select("hlKeep", "Keep videos for", options([3, 7, 14, 30, 90], s.keep_days, function (n) { return n + (n === 1 ? " day" : " days"); }), s.keep_days)) +
        K.row("Most space to use", "When this is full, the oldest video goes first.", K.select("hlMax", "Most space to use", options([250, 500, 1000, 2000, 5000], s.max_mb, function (n) { return n < 1000 ? n + " MB" : n / 1000 + " GB"; }), s.max_mb)) +
        K.row("Kept now", "", '<span class="val" id="hlUsed">' + used() + "</span>")) + K.SAVES +
      '<p class="muted">Only these videos are ever deleted here. Your clips are not touched.</p>';
    function put(key, number) {
      return async function (v) {
        var p = {};
        p[key] = number ? parseInt(v, 10) : v;
        s = await API.putHighlightsSettings(p);
        body.querySelector("#hlUsed").textContent = used();
      };
    }
    K.onSwitch(body, "hlAuto", put("auto"));
    K.onField(body, "hlTime", put("time"));
    K.onField(body, "hlKeep", put("keep_days", true));
    K.onField(body, "hlMax", put("max_mb", true));
  }
  var after = S.SECTIONS.map(function (s) { return s.id; }).indexOf("moments") + 1;
  S.SECTIONS.splice(after, 0, { id: "highlights", group: "Cameras and clips", icon: "film", admin: true, title: "Highlights", text: "A daily video of the best clips",
    words: "best summary overnight night wildlife schedule keep space delete", draw: settings });
})();
