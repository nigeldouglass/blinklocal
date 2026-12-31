/* ============================================================
 * wasted.js - Wasted recordings, a page under Settings: clips the AI
 * looked at and found nothing in, camera by camera.
 * The server does the counting (app/wasted/counting.py). Each figure
 * opens the Library with exactly the clips it counts.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, S = window.Settings, P = S.parts, D = window.DateRange, esc = V.esc, icon = V.icon;
  var GB = 1073741824;

  var KEY = "blink-wasted-period", PERIODS = [["7", "7 days"], ["30", "30 days"], ["all", "All"], ["custom", "Custom dates"]];
  function clean(p) {
    p = p && typeof p === "object" ? p : {};
    return { id: PERIODS.some(function (x) { return x[0] === p.id; }) ? p.id : "30", from: D.clean(p.from), to: D.clean(p.to) };
  }
  var period = clean(null);
  try { period = clean(JSON.parse(sessionStorage.getItem(KEY))); } catch (e) { /* no storage */ }

  function many(n, word) { return n.toLocaleString("en-GB") + " " + word + (n === 1 ? "" : "s"); }
  function hourName(h) { return (h % 12 || 12) + (h % 24 >= 12 ? " PM" : " AM"); }
  function hourSpan(h) { return hourName(h) + " to " + hourName((h + 1) % 24); }
  function size(n) { return n >= GB ? (n / GB).toFixed(1) + " GB" : n >= 1048576 ? Math.round(n / 1048576) + " MB" : Math.ceil(n / 1024) + " KB"; }
  function lasting(s) {
    if (s < 60) return many(s, "second");
    var m = Math.round(s / 60);
    return m < 60 ? many(m, "minute") : Math.floor(m / 60) + " h" + (m % 60 ? " " + m % 60 + " min" : "");
  }
  function percent(share) { return Math.round(share * 100) + "%"; }
  function address(camera) { return "#/settings/wasted~" + encodeURIComponent(camera); }

  /* From noon, so that a night reads left to right. */
  var FROM_NOON = [];
  for (var h = 12; h < 36; h++) FROM_NOON.push(h % 24);

  var LEFT_OUT = [["waiting", "Not looked at yet", "The AI hasn't tagged these."],
    ["failed", "Couldn't be checked", "Copying the clip or tagging it failed."],
    ["live", "Recorded live", "A person recorded these, so the camera wasn't set off."]];

  async function draw(body, camera) {
    var data = null, turn = 0, drawDates = null, links = [];

    /* A figure that opens its clips in the Library. */
    function clips(ids, text, label) {
      if (!ids.length) return '<span class="val">' + esc(text) + "</span>";
      links.push({ ids: ids, label: label });
      return '<a class="linkb wlink" href="#/library" data-lib="' + (links.length - 1) + '" aria-label="' + esc(text + ", " + label + ". Show in the Library") + '">' + esc(text) + icon("fwd") + "</a>";
    }
    function gather(rows, kind) { return [].concat.apply([], rows.map(function (r) { return r.ids[kind]; })); }
    function sum(rows, get) { return rows.reduce(function (n, r) { return n + get(r); }, 0); }

    function figures(rows, name) {
      var empty = gather(rows, "empty"), found = gather(rows, "found"), all = [];
      rows.forEach(function (r) { Object.keys(r.ids).forEach(function (k) { all = all.concat(r.ids[k]); }); });
      var noLength = sum(rows, function (r) { return r.no_length; }), noSize = sum(rows, function (r) { return r.no_size; });
      return P.card(P.row("All clips", "", clips(all, all.length.toLocaleString("en-GB"), name + ": all clips")) +
        P.row("Nothing found", "The AI looked and named no person, animal, vehicle or parcel.", clips(empty, empty.length.toLocaleString("en-GB"), name + ": nothing found")) +
        (empty.length ? P.row("Their length", noLength ? "Not known for " + many(noLength, "clip") : "", clips(empty, lasting(sum(rows, function (r) { return r.seconds; })), name + ": nothing found")) +
          P.row("Their size", noSize ? "Not known for " + many(noSize, "clip") : "", clips(empty, size(sum(rows, function (r) { return r.bytes; })), name + ": nothing found")) : "") +
        P.row("Something found", "", clips(found, found.length.toLocaleString("en-GB"), name + ": something found"))) +
        leftOut(rows, name);
    }
    function leftOut(rows, name) {
      var html = LEFT_OUT.map(function (k) {
        var ids = gather(rows, k[0]);
        return ids.length ? P.row(k[1], k[2], clips(ids, ids.length.toLocaleString("en-GB"), name + ": " + k[1].toLowerCase())) : "";
      }).join("");
      return html ? '<h3 class="sgrp">Left out of the share</h3>' + P.card(html) : "";
    }

    function overview() {
      var rows = data.cameras, empty = sum(rows, function (r) { return r.counts.empty; }), judged = sum(rows, function (r) { return r.judged; });
      if (!rows.length) return '<div class="card empty gap"><h2>No clips in this period</h2><p>Choose a longer one.</p></div>';
      return '<p class="dtotal"><b>' + (judged >= data.needs ? percent(empty / judged) : empty.toLocaleString("en-GB")) + "</b> " +
        (judged >= data.needs ? "of the clips the AI looked at had nothing in them" : "of " + many(judged, "clip") + " had nothing in " + (judged === 1 ? "it" : "them") + ", which is too few to judge") + "</p>" +
        '<h3 class="sgrp">By camera</h3><div class="card box"><ul class="dbars wbars">' + rows.map(function (r) {
          var note = r.judged ? r.counts.empty + " of " + many(r.judged, "clip") + (r.counts.empty ? " · " + lasting(r.seconds) + " · " + size(r.bytes) : "") : "No clips the AI has looked at";
          return '<li><a href="' + address(r.camera) + '"><span class="dname"><b>' + esc(r.camera) + "</b><small>" + note + "</small></span>" +
            (r.share ? '<span class="dbar" aria-hidden="true"><i class="plain" style="width:' + r.share * 100 + '%"></i></span>' : "") +
            '<span class="dnum">' + (r.enough ? percent(r.share) + '<span class="sr"> with nothing in them</span>' : '<small class="muted">Too few to judge</small>') + "</span>" + icon("fwd") + "</a></li>";
        }).join("") + '</ul><p class="muted">Choose a camera for its times of day and things to try.</p></div>' +
        '<h3 class="sgrp">All cameras together</h3>' + figures(rows, "All cameras");
    }

    function hours(r) {
      if (!r.counts.empty) return "";
      var n = r.hours.map(function (x) { return x.length; }), top = Math.max.apply(null, n);
      var label = "Clips with nothing in them, by hour. The table below has every hour.";
      return '<h3 class="sgrp">When they were recorded</h3><div class="card box"><div class="dcols wcols" role="img" aria-label="' + label + '">' + FROM_NOON.map(function (x) {
        return '<span data-tip="' + hourSpan(x) + ": " + many(n[x], "clip") + '"><i style="height:' + n[x] / top * 100 + '%"></i></span>';
      }).join("") + '</div><div class="daxis" aria-hidden="true"><span>12 PM</span><span>6 PM</span><span>12 AM</span><span>6 AM</span></div>' +
        '<p class="dread muted" aria-hidden="true">Tap or point at the chart for a figure.</p>' +
        '<details class="dtable"><summary>Show as a table</summary><table class="tt"><caption class="sr">Clips with nothing in them, by hour</caption><thead><tr><th scope="col">Hour</th><th scope="col">Clips</th></tr></thead><tbody>' +
        FROM_NOON.filter(function (x) { return n[x]; }).map(function (x) {
          return '<tr><th scope="row">' + hourSpan(x) + "</th><td>" + clips(r.hours[x], String(n[x]), r.camera + ": nothing found, " + hourSpan(x)) + "</td></tr>";
        }).join("") + "</tbody></table></details></div>";
    }

    function share(a, r) { return (a.clips === r.counts.empty ? "all " : a.clips + " of the ") + r.counts.empty + " clips with nothing in them"; }
    var TRY = {
      blocked: function (a, r) {
        return ["Check what is in front of the lens", "The AI said the view was blocked in " + share(a, r) + ". Wipe the lens, and move the camera if something sits close to it."];
      },
      wind: function (a, r) {
        return ["Trim any plants close to the camera", "The AI noticed wind in " + share(a, r) + ". A swaying branch can set a camera off."];
      },
      hours: function (a, r) {
        return ["See what happens from " + hourName(a.start) + " to " + hourName(a.end), V.cap(share(a, r)) + " were recorded then, which is not when this camera usually finds something. Headlights, a security light or low sun could be the cause."];
      },
      one_day: function (a, r) {
        return ["Wait and see if it happens again", V.cap(share(a, r)) + " are from " + D.show(a.day) + ". Something may have been different that day, such as the weather or where the camera was. If it goes on, lower the sensitivity or set an activity zone in the Blink app."];
      },
      sensitivity: function (a) {
        return ["Lower the sensitivity or set an activity zone", "Both are in the Blink app, in the camera's motion settings." +
          (a.found ? " This camera also recorded " + many(a.found, "clip") + " with something in " + (a.found === 1 ? "it" : "them") + ", and a lower setting could miss some like that." : "") + " If neither helps, try moving the camera."];
      }
    };
    function advice(r) {
      var html = r.advice.map(function (a) {
        var t = TRY[a.id](a, r);
        return P.row(t[0], t[1]);
      }).join("");
      return html ? '<h3 class="sgrp">Things to try</h3>' + P.card(html) : "";
    }
    function one() {
      var r = data.cameras.filter(function (x) { return x.camera.toLowerCase() === camera.trim().toLowerCase(); })[0];
      var html = '<h3 class="wname">' + esc(r ? r.camera : camera) + "</h3>";
      if (!r) return html + '<div class="card empty gap"><p style="margin:0">No clips from this camera in this period.</p></div>';
      return html + '<p class="dtotal">' + (r.enough ? "<b>" + percent(r.share) + "</b> of the clips the AI looked at had nothing in them"
        : "There aren't enough clips to judge") + "</p>" +
        (r.enough ? "" : '<p class="muted">It takes ' + data.needs + " clips the AI has looked at, and this period has " + r.judged + "." + (period.id === "all" ? "" : " Try a longer one.") + "</p>") +
        figures([r], r.camera) + advice(r) + hours(r);
    }
    function about() {
      return '<section class="card box dabout"><h2>How this is counted</h2><p>A clip has nothing in it when the AI has looked at it and left only scenery in the tags, such as night, wall or wind. ' +
        "That includes clips where the AI wasn't sure enough to name what it saw, and clips where a person took the wrong tags off. Correcting a clip's tags corrects this page.</p>" +
        "<h2>What is left out</h2><p>Clips the AI hasn't looked at, clips that couldn't be checked and clips recorded live are never counted as having nothing in them. Clips deleted from this server aren't here at all. " +
        "The size is of the clips themselves, without the extra copies made for sharing.</p>" +
        (data.undated ? "<p>" + many(data.undated, "clip") + (data.undated === 1 ? " has" : " have") + " no date and can't be shown.</p>" : "") + "</section>";
    }

    body.innerHTML = (camera ? '<a class="linkb" href="#/settings/wasted">' + icon("back") + "All cameras</a>" : '<p class="muted" style="margin-bottom:12px">Clips the cameras recorded that the AI found nothing in.</p>') +
      '<div class="seg diaryseg" role="group" aria-label="Period">' + PERIODS.map(function (p) {
        return '<button data-period="' + p[0] + '" aria-pressed="' + (p[0] === period.id) + '">' + p[1] + "</button>";
      }).join("") + '</div><div class="card panel" id="wRange" hidden>' + D.fields("wDate") + "</div>" +
      '<p class="muted dperiod" id="wPeriod" role="status">Counting clips…</p><div id="wBody"></div>';
    var $ = function (s) { return body.querySelector(s); };

    function query() {
      return period.id === "custom" ? { start: period.from, end: period.to } : period.id === "all" ? {} : { days: period.id };
    }
    async function load() {
      var my = ++turn;
      $("#wBody").style.opacity = data ? ".55" : "";
      var got;
      try { got = await API.wasted(query()); }
      catch (e) {
        if (!data || e.offline || e.status === 401) throw e;
        if (my === turn) { $("#wBody").style.opacity = ""; UI.toast("The clips could not be counted: " + e.message, "bad"); }
        return;
      }
      if (my !== turn || !body.isConnected) return;
      data = got;
      links = [];
      $("#wBody").style.opacity = "";
      $("#wPeriod").textContent = D.label({ from: data.period.start, to: data.period.end });
      if (!drawDates) drawDates = D.bind(body, {
        id: "wDate", min: data.first_day, max: data.today,
        get: function () { return period; },
        set: function (from, to) { period.from = from; period.to = to; save(); reload(); }
      });
      $("#wRange").hidden = period.id !== "custom";
      if (!$("#wRange").contains(document.activeElement)) drawDates();
      $("#wBody").innerHTML = (camera ? one() : overview()) + about();
    }
    function reload() { load().catch(function (e) { UI.toast(e.message, "bad"); if (body.isConnected) $("#wBody").style.opacity = ""; }); }
    function save() { try { sessionStorage.setItem(KEY, JSON.stringify(period)); } catch (e) {} }

    function read(ev) {
      var t = ev.target.closest("[data-tip]");
      if (!t) return;
      body.querySelectorAll("[data-tip].on").forEach(function (x) { x.classList.remove("on"); });
      t.classList.add("on");
      $(".dread").textContent = t.getAttribute("data-tip");
    }
    body.addEventListener("pointerover", read);
    body.addEventListener("click", function (ev) {
      var p = ev.target.closest("[data-period]"), lib = ev.target.closest("[data-lib]");
      if (p) {
        period.id = p.getAttribute("data-period");
        body.querySelectorAll("[data-period]").forEach(function (b) { b.setAttribute("aria-pressed", String(b === p)); });
        save();
        reload();
      } else if (lib) {
        var l = links[lib.getAttribute("data-lib")];
        V.saveLibFilters({ only: { label: l.label + ", " + $("#wPeriod").textContent, ids: l.ids } });
      } else read(ev);
    });
    await load();
  }

  V.PATHS.wasted = '<rect x="3" y="6.500" width="12" height="11" rx="2.500"/><path d="M15 11l6-3.500v9L15 13M7 10l4 4M11 10l-4 4"/>';
  S.SECTIONS.push({ id: "wasted", group: "System", icon: "wasted", title: "Wasted recordings", text: "Cameras that often record nothing",
    words: "empty clips nothing spotted false alarm sensitivity activity zone battery storage report", draw: draw });
})();
