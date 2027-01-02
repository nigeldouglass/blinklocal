/* ============================================================
 * views.js - shared helpers and the data-driven screens: Cameras,
 * the live player, Library and the clip page.
 * Every screen draws inside the root it is given and looks things up
 * there, so a slow answer can never overwrite the next page.
 * ============================================================ */

(function () {
  "use strict";

  var V = {};
  window.Views = V;

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  V.esc = esc;

  function cap(s) { s = String(s || ""); return s ? s.charAt(0).toUpperCase() + s.slice(1) : s; }
  V.cap = cap;

  var PATHS = {
    home: '<path d="M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z"/>',
    cameras: '<rect x="3" y="6.5" width="12" height="11" rx="2.5"/><path d="M15 11l6-3.500v9L15 13"/>',
    library: '<rect x="3.500" y="4.500" width="17" height="15" rx="2.500"/><path d="M10 9l5 3-5 3z"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.600 5.600l2.100 2.100M16.300 16.300l2.100 2.100M5.600 18.400l2.100-2.100M16.300 7.700l2.100-2.100"/>',
    search: '<circle cx="11" cy="11" r="6.500"/><path d="M16 16l4.500 4.500"/>',
    filter: '<path d="M4 7h16M7 12h10M10 17h4"/>',
    back: '<path d="M15 5l-7 7 7 7"/>', fwd: '<path d="M9 5l7 7-7 7"/>',
    up: '<path d="M6 15l6-6 6 6"/>', down: '<path d="M6 9l6 6 6-6"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-1.500 6M20 5v6h-6"/>',
    play: '<path d="M8 5.500l11 6.500-11 6.500z" fill="currentColor"/>',
    share: '<path d="M12 15V4M8 7.500L12 4l4 3.500M6 12v7h12v-7"/>',
    warn: '<path d="M12 4l9 16H3zM12 10v4M12 17v.1"/>',
    pause: '<path d="M8 5.500v13M16 5.500v13" stroke-width="3"/>',
    ok: '<path d="M5 12.500l4.500 4.500L19 7.500"/>',
    mute: '<path d="M4 10v4h4l5 4V6L8 10zM17 9.500l4 5M21 9.500l-4 5"/>',
    sound: '<path d="M4 10v4h4l5 4V6L8 10zM16.500 9a4 4 0 0 1 0 6M19 6.500a8 8 0 0 1 0 11"/>',
    full: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
    usb: '<g transform="rotate(45 12 12)"><path d="M9 9V3h6v6"/><rect x="7.500" y="9" width="9" height="13" rx="2"/><path d="M11 6v.1M13 6v.1" stroke-width="2.200"/></g>',
    usboff: '<g transform="rotate(45 12 12)"><path d="M9 9V3h6v6"/><rect x="7.500" y="9" width="9" height="13" rx="2"/><path d="M11 6v.1M13 6v.1" stroke-width="2.200"/></g><path d="M4 4l16 16" stroke="#000" stroke-width="6"/><path d="M4 4l16 16"/>',
    more: '<path d="M5.500 12h.1M12 12h.1M18.500 12h.1" stroke-width="3.400"/>',
    record: '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3.500" fill="currentColor"/>',
    picture: '<rect x="3.500" y="6" width="17" height="13" rx="2.500"/><circle cx="12" cy="12.500" r="3.200"/>',
    photos: '<rect x="3.500" y="7.500" width="14" height="12" rx="2.500"/><path d="M7 4.500h11a2.500 2.500 0 0 1 2.500 2.500v9M4 17l4-4 3 3 2.500-2.500 3.500 3.500"/>'
  };
  function icon(n, cls) {
    return '<svg class="i' + (cls ? " " + cls : "") + '" viewBox="0 0 24 24" aria-hidden="true">' + (PATHS[n] || "") + "</svg>";
  }
  V.icon = icon;
  V.PATHS = PATHS;

  /* ------------------------------------------------ dates and times */

  var MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
             "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var WEEKDAY = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

  function when(iso) {
    var d = new Date(iso);
    return isNaN(d.getTime()) ? null : d;
  }
  /* 10:05 PM */
  function clock(iso) {
    var d = when(iso);
    if (!d) return "";
    var h = d.getHours();
    return (h % 12 || 12) + ":" + String(d.getMinutes()).padStart(2, "0") + (h >= 12 ? " PM" : " AM");
  }
  V.clock = clock;
  /* 30 Dec 26 */
  function stampDate(iso) {
    var d = when(iso);
    return d ? d.getDate() + " " + MON[d.getMonth()] + " " + String(d.getFullYear()).slice(-2) : "";
  }
  function dayKey(iso) { var d = when(iso); return d ? d.toDateString() : ""; }
  function daysAgo(iso) {
    var d = when(iso);
    if (!d) return null;
    var a = new Date(d.getFullYear(), d.getMonth(), d.getDate(), 12);
    var n = new Date();
    return Math.round((new Date(n.getFullYear(), n.getMonth(), n.getDate(), 12) - a) / 86400000);
  }
  V.daysAgo = daysAgo;
  /* Wednesday 30 December */
  V.longDay = function (d) {
    return WEEKDAY[d.getDay()] + " " + d.getDate() + " " +
      ["January", "February", "March", "April", "May", "June", "July", "August",
       "September", "October", "November", "December"][d.getMonth()];
  };
  function dayHeading(iso) {
    var d = when(iso), ago = daysAgo(iso);
    if (!d) return "Date unknown";
    var s = WEEKDAY[d.getDay()] + " " + d.getDate() + " " + MON[d.getMonth()] +
      (d.getFullYear() !== new Date().getFullYear() ? " " + d.getFullYear() : "");
    return ago === 0 ? "Today, " + s : ago === 1 ? "Yesterday, " + s : s;
  }
  /* 10:05 PM / yesterday, 10:05 PM / 28 Dec 26, 10:05 PM */
  function recent(iso) {
    var ago = daysAgo(iso);
    if (ago === null) return "";
    return (ago === 0 ? "today, " : ago === 1 ? "yesterday, " : stampDate(iso) + ", ") + clock(iso);
  }
  V.recent = recent;

  /* -------------------------------------------- what was in the clip
   *
   * Cards name the animal, person or parcel. Everything else the AI
   * lists (night, wall, static) describes the scene: it stays on the
   * clip page and in the filter. Tags a person added always count. */

  var PEOPLE = ["person", "people", "man", "woman", "child", "baby"];
  var PARCELS = ["package", "delivery"];
  var ANIMALS = ["dog", "cat", "hedgehog", "fox", "badger", "squirrel", "deer", "rabbit",
                 "possum", "porcupine", "frog", "bird", "rat", "mouse", "rodent", "animal", "pet"];
  var GENERIC = ["animal", "pet", "rodent"];
  var SUBJECTS = PEOPLE.concat(PARCELS, ANIMALS);

  function lower(t) { return String(t).toLowerCase(); }
  function tagsOf(c) { return c.tags || c.ai_tags || []; }
  function hasAny(c, list) {
    return tagsOf(c).some(function (t) { return list.indexOf(lower(t)) >= 0; });
  }
  function isMine(c, t) { return (c.tag_origins || {})[lower(t)] === "user"; }
  function isLive(c) { return c.source === "live" || c.event === "Live view"; }
  function isBlocked(c) { return hasAny(c, ["obstruction"]); }
  V.isBlocked = isBlocked;
  V.hasSubject = function (c) { return hasAny(c, SUBJECTS); };

  /* {subjects, scene}: subjects in a fixed order, people's own first. */
  function splitTags(tags, mine) {
    var subjects = [], scene = [];
    tags.forEach(function (t) {
      (mine(t) || SUBJECTS.indexOf(lower(t)) >= 0 ? subjects : scene).push(t);
    });
    function rank(t) { var i = SUBJECTS.indexOf(lower(t)); return mine(t) ? -1 : i; }
    subjects.sort(function (a, b) { return rank(a) - rank(b); });
    return { subjects: subjects, scene: scene };
  }

  /* At most three for a card; "animal" goes when we know which one. */
  function cardTags(c) {
    var s = splitTags(tagsOf(c), function (t) { return isMine(c, t); }).subjects;
    var exact = s.filter(function (t) { return isMine(c, t) || GENERIC.indexOf(lower(t)) < 0; });
    if (!exact.length) exact = s.filter(function (t) { return lower(t) !== "pet"; });
    return (exact.length ? exact : s).slice(0, 3);
  }

  /* The one word a clip is grouped under. */
  function subjectOf(c) {
    var t = tagsOf(c).map(lower);
    var s = SUBJECTS.filter(function (x) { return t.indexOf(x) >= 0; })[0];
    return s === "pet" ? "animal" : (s || "");
  }
  V.subjectOf = subjectOf;

  /* Clips that each start soon after the end of the one before are one
   * visit and share a row, whatever the AI made of each clip. How soon,
   * and whether cameras are kept apart, is up to the person. Live
   * recordings stay apart from motion clips. A visit can run past
   * midnight. clips are newest first; with cameras kept apart, others'
   * may come between. */
  V.groupClips = function (clips) {
    var rows = [], open = {}, across = V.acrossOn(), gap = V.momentGap() * 1000;
    clips.forEach(function (c) {
      var d = when(c.timestamp);
      var key = [across ? "" : String(c.camera || "").trim(), isLive(c)].join("|");
      var last = open[key];
      if (last && d && last.at - (d.getTime() + seconds(c) * 1000) <= gap) {
        last.row.push(c);
        last.at = d;
      } else {
        rows.push([c]);
        open[key] = d ? { at: d, row: rows[rows.length - 1] } : null;
      }
    });
    return rows;
  };

  /* What a group saw: the tags most of its clips carry come first, and
   * People's own before the AI's. At most three, as on a single card. */
  function rowTags(row) {
    var seen = {}, order = [];
    row.forEach(function (c) {
      cardTags(c).forEach(function (t) {
        var k = lower(t);
        if (!seen[k]) { seen[k] = { tag: t, n: 0, mine: false }; order.push(seen[k]); }
        seen[k].n++;
        seen[k].mine = seen[k].mine || isMine(c, t);
      });
    });
    var exact = order.filter(function (x) { return x.mine || GENERIC.indexOf(lower(x.tag)) < 0; });
    if (!exact.length) exact = order.filter(function (x) { return lower(x.tag) !== "animal"; });
    return (exact.length ? exact : order)
      .sort(function (a, b) { return b.mine - a.mine || b.n - a.n; }).slice(0, 3);
  }
  V.rowTags = rowTags;

  /* The cameras in a row, the one that saw something first leading. */
  function camerasOf(row) {
    var seen = {};
    return row.slice().reverse().map(function (c) { return String(c.camera || "").trim() || "Unknown camera"; })
      .filter(function (n) { var k = lower(n), old = seen[k]; seen[k] = true; return !old; });
  }
  function cameraNames(row) {
    var n = camerasOf(row);
    return n.length > 3 ? n.slice(0, 2).join(", ") + " and " + (n.length - 2) + " more"
      : n.length > 1 ? n.slice(0, -1).join(", ") + " and " + n[n.length - 1] : n[0];
  }
  V.cameraNames = cameraNames;

  /* "3 clips in 4 minutes" */
  function rowCount(row) {
    var a = when(row[row.length - 1].timestamp), b = when(row[0].timestamp);
    var min = a && b ? Math.round((b - a) / 60000 + seconds(row[0]) / 60) : 0;
    return row.length + " clips in " + (min < 1 ? "under a minute" : min === 1 ? "1 minute" : min + " minutes");
  }
  function clockRange(row) {
    var a = clock(row[row.length - 1].timestamp), b = clock(row[0].timestamp);
    var over = dayKey(row[row.length - 1].timestamp) !== dayKey(row[0].timestamp);
    return a === b && !over ? a : a + " to " + b + (over ? " the next day" : "");
  }

  /* ------------------------------------------------------- Moments
   *
   * With Moments on, a group is one thing to watch: its address is
   * "moment~" and its newest clip. The page plays the clips in turn;
   * only "Share moment" joins them, for as long as it takes to send. */

  var MOMENT = "moment~", ROWS = {};
  V.momentsOn = function () {
    var u = window.UI && UI.user && UI.user();
    return !(u && u.preferences && u.preferences.moments === false);
  };
  V.acrossOn = function () {
    var u = window.UI && UI.user && UI.user();
    return !(u && u.preferences && u.preferences.moments_cameras === false);
  };
  /* Seconds. The choices are in account/store.py as well. */
  V.momentGap = function () {
    var u = window.UI && UI.user && UI.user();
    return (u && u.preferences && u.preferences.moments_gap) || 45;
  };
  V.regroup = function () { ROWS = {}; };
  function seconds(c) { var n = parseFloat(c.duration); return n > 0 ? n : 0; }
  function mmss(n) {
    n = Math.max(0, Math.round(n));
    return Math.floor(n / 60) + ":" + String(n % 60).padStart(2, "0");
  }
  function lengthOf(row) {
    var n = row.reduce(function (sum, c) { return sum + seconds(c); }, 0);
    return n && row.every(seconds) ? mmss(n) : "";
  }

  /* ---------------------------------------------------- shared data */

  var CLIPS = null;    /* every clip, newest first, from the last load */
  V.loadClips = async function (fresh) {
    if (CLIPS && !fresh) return CLIPS;
    CLIPS = (await API.clips({ limit: 0 })).clips || [];
    return CLIPS;
  };
  V.forget = function () { CLIPS = null; };

  /* Whether this server has an AI to ask. Without one, the buttons that
   * need it are left out. When it can't be told, they stay. */
  var AI = null;
  V.sawStatus = function (s) {
    if (s && typeof s.ai_ready === "boolean") AI = s.ai_ready;
    if (s && window.Sync) window.Sync.saw(s.last_synced);
    return s;
  };
  V.aiReady = async function () {
    if (AI === null) { try { V.sawStatus(await API.status()); } catch (e) { /* they stay */ } }
    return AI !== false;
  };
  V.forgetAi = function () { AI = null; };

  function sameName(a, b) {
    return String(a || "").trim().toLowerCase() === String(b || "").trim().toLowerCase();
  }
  V.lastClipFrom = function (clips, name) {
    return clips.filter(function (c) { return sameName(c.camera, name) && !isLive(c); })[0] || null;
  };

  /* "ok" / "low" from most cameras, a percentage from some. */
  V.battery = function (cam, limit) {
    var b = cam.battery;
    if (typeof b === "number") {
      return { low: b <= (limit || 20), text: "Battery " + b + "%" };
    }
    var w = String(b || "").trim().toLowerCase();
    if (!w || w === "unknown") return { low: false, unknown: true, text: "Battery not reported" };
    if (w === "ok") return { low: false, text: "Battery OK" };
    return { low: /low|critical|replace/.test(w), text: "Battery " + w };
  };
  function temperature(cam) {
    return cam.temperature_c == null ? "" : " · " + Math.round(cam.temperature_c * 10) / 10 + " °C";
  }

  /* camera id -> when its picture was taken */
  V.pictureTimes = async function () {
    var out = {};
    try {
      ((await API.camThumbs()).cameras || []).forEach(function (t) {
        if (t.has_thumb) out[t.camera_id] = t.updated_at || "";
      });
    } catch (e) { if (e && e.offline) throw e; }
    return out;
  };

  window.__thumbFail = function (img) { img.remove(); };

  /* count: how many clips the picture stands for, when several. */
  function clipThumb(c, showLength, count, row) {
    var src = API.isMockThumb(c) ? "" : API.clipThumbUrl(c.id);
    return '<span class="th ph">' +
      (src ? '<img src="' + esc(src) + '" alt="" loading="lazy" onerror="window.__thumbFail(this)">' : "") +
      (showLength && c.duration_label ? "<em>" + esc(c.duration_label) + "</em>" : "") +
      (c.favourite ? '<span class="faved">' + icon("star") + '<span class="sr">Favourite</span></span>' : "") +
      (count > 1 ? '<span class="several" aria-hidden="true">' + icon("stack") + count + "</span>" : "") + sourceMark(c, row) + "</span>";
  }
  /* No longer on the sync module's USB drive, though it once was. */
  function isGone(c) { return c.in_manifest === false && !isLive(c); }
  /* Gone, and an admin still has to keep or delete this server's copy.
   * The same rule as is_waiting in clips/keep.py. */
  function isUndecided(c) { return isGone(c) && !!c.cached && !c.keep_copy && !c.favourite && !c.source; }

  /* Where a clip came from: recorded here from the live view, or by the
   * camera itself onto the sync module's USB drive. The stick is green, and crossed
   * out once the clip has gone from the drive, and amber until somebody
   * decides what happens to the copy. A group is marked if any clip is. */
  function sourceMark(c, row) {
    if (isLive(c)) return '<span class="from live" title="Recorded live">' + icon("record") + "</span>";
    var all = row || [c], gone = all.filter(isGone).length, ask = all.some(isUndecided);
    var word = !gone ? "From the sync module"
      : (gone < all.length ? "Some clips are no longer" : "No longer") + " on the sync module" + (ask ? ". Keep or delete not decided yet" : "");
    return '<span class="from' + (ask ? " undecided" : gone ? "" : " usb") + '" title="' + word + '">' + icon(gone ? "usboff" : "usb") +
      '<span class="sr">' + word + "</span></span>";
  }

  function nothingWord(c) { return isBlocked(c) ? "View blocked" : "Nothing spotted"; }

  function pills(c) {
    var t = cardTags(c);
    return '<span class="pills">' +
      (t.length ? t.map(function (x) {
        return '<span class="pill' + (isMine(c, x) ? " mine" : "") + '">' + esc(cap(x)) + "</span>";
      }).join("") : '<span class="pill none">' + nothingWord(c) + "</span>") +
      (isLive(c) ? '<span class="pill none">Recorded live</span>' : "") + "</span>";
  }

  function clipHref(id) { return "#/clip/" + encodeURIComponent(id); }

  /* One clip as a card. */
  V.clipCard = function (c, currentId) {
    return '<a class="clip" href="' + clipHref(c.id) + '" data-clip="' + esc(c.id) + '"' +
      (String(c.id) === String(currentId) ? ' aria-current="true"' : "") + ">" + clipThumb(c, true) +
      '<span class="t"><b>' + esc(c.camera || "Unknown camera") + "</b>" +
      "<small>" + esc(stampDate(c.timestamp)) + " · " + esc(clock(c.timestamp)) + "</small>" +
      pills(c) + "</span>" +
      (c.ai_summary ? "<p>" + esc(cap(c.ai_summary)) + "</p>" : "") + "</a>";
  };

  /* A row of the library: one clip, or several that open out. */
  V.clipRow = function (row, open, currentId) {
    if (row.length === 1) return V.clipCard(row[0], currentId);
    var moment = V.momentsOn(), address = MOMENT + row[0].id;
    if (moment) ROWS[row[0].id] = row;
    var c = row[0], id = "g" + esc(c.id), tags = rowTags(row).slice(0, isLive(c) ? 2 : 3);
    var many = camerasOf(row).length > 1;
    var mostlyBlocked = row.filter(isBlocked).length > row.length / 2;
    /* The picture is the clip that came first; rows run newest first. */
    var top = clipThumb(Object.assign({}, row[row.length - 1], { favourite: row.some(function (x) { return x.favourite; }) },
      moment ? { duration_label: lengthOf(row) } : null), moment, row.length, row) +
      '<span class="t"><b>' + esc(cameraNames(row)) + "</b>" +
      "<small>" + esc(stampDate(row[row.length - 1].timestamp)) + " · " + esc(clockRange(row)) + "</small>" +
      '<span class="pills">' + (tags.length ? tags.map(function (x) {
        return '<span class="pill' + (x.mine ? " mine" : "") + '">' + esc(cap(x.tag)) + "</span>";
      }).join("") : '<span class="pill none">' + (mostlyBlocked ? "View blocked" : "Nothing spotted") + "</span>") +
      (isLive(c) ? '<span class="pill none">Recorded live</span>' : "") + "</span></span>" +
      '<p><b style="color:var(--text)">' + rowCount(row) + "</b>. ";
    if (moment) {
      return '<a class="clip stack" href="' + clipHref(address) + '" data-clip="' + esc(address) + '"' +
        (address === String(currentId) ? ' aria-current="true"' : "") + ">" + top + "Play as one video</p></a>";
    }
    return '<div class="grp"><button class="clip stack" data-group="' + esc(c.id) + '" aria-expanded="' + !!open +
      '" aria-controls="' + id + '">' + top + (open ? "Hide them" : "Show them all") + "</p></button>" +
      '<div class="kids" id="' + id + '"' + (open ? "" : " hidden") + ">" +
      (open ? row.map(function (k) {
        return '<a class="kid" href="' + clipHref(k.id) + '" data-clip="' + esc(k.id) + '"' +
          (String(k.id) === String(currentId) ? ' aria-current="true"' : "") + ">" + clipThumb(k, false) +
          "<span><b>" + esc(clock(k.timestamp)) + "</b> <small>" + esc([many ? k.camera : "", k.duration_label, cardTags(k).map(cap).join(", ")].filter(Boolean).join(" · ")) + "</small></span>" +
          icon("fwd") + "</a>";
      }).join("") : "") + "</div></div>";
  };

  /* The newest sighting on Home, with a large picture. */
  V.clipLead = function (row) {
    var c = row[row.length - 1], group = row.length > 1, moment = group && V.momentsOn();
    if (moment) ROWS[row[0].id] = row;
    var id = moment ? MOMENT + row[0].id : c.id, said = c.ai_summary ? esc(cap(c.ai_summary)) : "";
    var tags = rowTags(row).slice(0, 3).map(function (x) { return '<span class="pill' + (x.mine ? " mine" : "") + '">' + esc(cap(x.tag)) + "</span>"; }).join("");
    return '<a class="lead" href="' + clipHref(id) + '" data-clip="' + esc(id) + '">' +
      clipThumb(moment ? Object.assign({}, c, { duration_label: lengthOf(row) }) : c, true, moment ? row.length : 0, moment ? row : null) +
      '<span class="lt"><b>' + esc(cameraNames(row)) + "</b><small>" + esc(stampDate(c.timestamp)) + " · " + esc(group ? clockRange(row) : clock(c.timestamp)) + "</small>" +
      (group ? '<span class="pills">' + tags + "</span><p>" + (moment ? "<b>" + rowCount(row) + "</b>. Play as one video" : "The first of <b>" + rowCount(row) + "</b>") + "</p>"
        : pills(c) + (said ? "<p>" + said + "</p>" : "")) + "</span></a>";
  };

  /* ------------------------------------------------------- Cameras */

  function camPicture(cam, times) {
    var t = times[cam.camera_id];
    return '<span class="pic"><span class="nopic">No picture yet</span>' +
      (t !== undefined || API.MOCK ? '<img class="phimg" src="' + esc(API.camThumbUrl(cam.camera_id)) + '" alt="" onerror="this.remove()">' : "") +
      '<span class="nm">' + icon("play") + "<b>" + esc(cam.name) + "</b></span>" +
      (t ? '<span class="when">Picture from ' + esc(recent(t).replace(/^today, /, "")) + "</span>" : "") + "</span>";
  }
  /* The picture opens the camera live. Home shows only this. */
  V.camTile = function (cam, times) {
    return '<a class="open" href="#/live/' + encodeURIComponent(cam.camera_id) + '" aria-label="Watch ' + esc(cam.name) + ' live">' + camPicture(cam, times) + "</a>";
  };

  /* arming.js fills in .armword and adds its switch to the menu. */
  function camCard(cam, times, clips) {
    var last = clips ? V.lastClipFrom(clips, cam.name) : null;
    var batt = V.battery(cam), id = "more-" + esc(cam.camera_id);
    return '<div class="cam" data-cid="' + esc(cam.camera_id) + '">' + V.camTile(cam, times) +
      '<div class="cap"><div>' +
      (cam.online === false ? '<small class="warnt">' + icon("warn") + "Offline. Check it is near the sync module.</small>" : "") +
      "<small><span" + (batt.low ? ' class="warnt">' + icon("warn") : ">") + esc(batt.text) + "</span>" + esc(temperature(cam)) + '<span class="armword"></span></small>' +
      "<small>" + (clips ? (last ? "Last clip " + esc(recent(last.timestamp)) : "No clips yet") : "Clips not available") + "</small></div>" +
      '<button class="btn ic flat" data-more aria-expanded="false" aria-controls="' + id + '" aria-label="More for ' + esc(cam.name) + '" title="More">' + icon("more") + "</button>" +
      '<div class="cammenu" id="' + id + '" hidden><button data-picture="' + esc(cam.camera_id) + '">' + icon("refresh") + "Update picture</button></div></div></div>";
  }

  V.cameras = async function (root) {
    root.innerHTML = '<div class="head"><div><h1>Cameras</h1></div></div><div class="card empty" role="status">Loading cameras…</div>';
    var status = V.sawStatus(await API.status());
    var got = await Promise.all([
      V.pictureTimes(),
      V.loadClips(true).catch(function (e) { if (e && e.offline) throw e; return null; })
    ]);
    var times = got[0], clips = got[1];
    var cams = status.cameras || [];
    if (!cams.length) {
      root.innerHTML = '<div class="head"><h1>Cameras</h1></div><div class="card empty"><h2>No cameras to show</h2><p>' +
        esc(status.logged_in === false ? "This server is not signed in to Blink." : "Blink did not list any cameras.") +
        '</p><a class="btn" href="#/settings/blink">Check the Blink account</a></div>';
      return;
    }
    var sm = status.sync_module || {};
    var onDrive = (clips || []).filter(function (c) { return c.in_manifest !== false; });
    var copied = onDrive.filter(function (c) { return c.cached; }).length;
    var smOnline = sm.online !== undefined ? sm.online : status.logged_in !== false;
    function fact(k, v) { return "<div><dt>" + k + "</dt><dd>" + v + "</dd></div>"; }

    root.innerHTML =
      '<div class="head"><div><h1>Cameras</h1></div>' +
      '<div class="phlinks"><a class="linkb" href="#/photos">' + icon("photos") + 'Photos</a><button class="btn deskonly" data-all>' + icon("refresh") + "Update all pictures</button></div></div>" +
      '<div class="cams">' + cams.map(function (c) { return camCard(c, times, clips); }).join("") + "</div>" +
      '<button class="btn phoneonly wide gap" data-all>Update all pictures</button>' +
      '<div class="sec"><h2>Sync module</h2></div><dl class="kv narrow">' +
      '<div><dt>' + esc(sm.name || "Sync module") + '</dt><dd><i class="dot' + (smOnline ? "" : " b") + '"></i> ' +
      (smOnline ? "Online" : "Offline") + "</dd></div>" +
      fact("Clips on the USB drive", clips ? onDrive.length : "Not available") +
      fact("Copied to this server", clips ? copied + " of " + onDrive.length : "Not available") +
      (sm.drive_ejected ? fact("USB drive", sm.drive_ejected === "yes" ? "Ejected" : "Eject not confirmed")
        : sm.local_storage_full ? fact("Space used on the drive", '<span class="bad">The drive is full</span>')
        : sm.local_storage_used != null ? fact("Space used on the drive", esc(sm.local_storage_used) + "%") : "") +
      fact("Software version", esc(sm.firmware || sm.version || "Not reported by Blink")) + "</dl>";

    if (window.Arming) window.Arming.cameras(root);

    function redraw(cid) {
      var card = root.querySelector('.cam[data-cid="' + CSS.escape(String(cid)) + '"]');
      if (!card) return;
      var cam = cams.filter(function (c) { return String(c.camera_id) === String(cid); })[0];
      card.classList.remove("busy");
      card.querySelector(".pic").outerHTML = camPicture(cam, times);
      card.querySelector("[data-picture]").disabled = false;
    }
    function busy(cid) {
      var card = root.querySelector('.cam[data-cid="' + CSS.escape(String(cid)) + '"]');
      if (!card) return;
      card.classList.add("busy");
      card.querySelector("[data-picture]").disabled = true;
      var said = card.querySelector(".when");
      if (said) said.remove();
      card.querySelector(".pic").insertAdjacentHTML("beforeend", '<span class="when" role="status">Updating…</span>');
    }
    /* One menu is open at a time. */
    function menu(button) {
      root.querySelectorAll("[data-more]").forEach(function (b) {
        var on = b === button && b.getAttribute("aria-expanded") !== "true";
        b.setAttribute("aria-expanded", String(on));
        b.nextElementSibling.hidden = !on;
      });
    }
    root.addEventListener("keydown", function (ev) {
      var open = ev.key === "Escape" && root.querySelector('[data-more][aria-expanded="true"]');
      if (open) { menu(null); open.focus(); }
    });
    document.addEventListener("click", function away(ev) {
      if (!root.isConnected) { document.removeEventListener("click", away); return; }
      if (!ev.target.closest(".cammenu,[data-more],dialog")) menu(null);
    });

    root.addEventListener("click", async function (ev) {
      var one = ev.target.closest("[data-picture]"), more = ev.target.closest("[data-more]");
      if (more) { menu(more); return; }
      if (one) {
        var cid = one.getAttribute("data-picture");
        menu(null);
        one.closest(".cam").querySelector("[data-more]").focus({ preventScroll: true });
        busy(cid);
        try {
          times[cid] = (await API.captureCamThumb(cid)).updated_at || new Date().toISOString();
          UI.toast("Picture updated", "ok");
        } catch (e) { UI.toast("The picture could not be updated: " + e.message, "bad"); }
        redraw(cid);
        return;
      }
      if (ev.target.closest("[data-all]")) V.updateAllPictures({
        times: times, alive: function () { return root.isConnected; }, busy: busy, done: redraw,
        cams: cams, buttons: root.querySelectorAll("[data-all]")
      });
    });
  };

  /* The server works through the cameras in the background; watch the
   * picture times until each one has changed. */
  V.updateAllPictures = async function (o) {
    o.buttons.forEach(function (b) { b.disabled = true; });
    var waiting = o.cams.map(function (c) { return String(c.camera_id); });
    try {
      await API.runCamThumbs();
      UI.toast("Taking a new picture from each camera. This can take a few minutes.");
      waiting.forEach(o.busy);
      for (var i = 0; i < 60 && waiting.length && o.alive(); i++) {
        await new Promise(function (r) { setTimeout(r, 5000); });
        var now = await V.pictureTimes();
        waiting = waiting.filter(function (cid) {
          if (!now[cid] || now[cid] === o.times[cid]) return true;
          o.times[cid] = now[cid];
          o.done(cid);
          return false;
        });
      }
      if (o.alive()) {
        UI.toast(waiting.length ? waiting.length + (waiting.length === 1 ? " camera" : " cameras") + " did not send a new picture"
          : "All pictures updated", waiting.length ? "bad" : "ok");
      }
    } catch (e) { UI.toast("The pictures could not be updated: " + e.message, "bad"); }
    waiting.forEach(o.done);
    o.buttons.forEach(function (b) { b.disabled = false; });
  };

  /* --------------------------------------------------- live player
   *
   * Blink's own live view, one camera at a time. Desktop browsers get
   * fragmented MP4 with sound; iPhones get MJPEG in an <img>. Recording
   * is opt-in: after each minute the server asks whether to carry on
   * and saves by itself if nobody answers. Leaving the page stops the
   * session, and a recording in progress is saved. */

  var liveTimers = {};
  var liveCtx = null;
  var liveStopVideo = null;  // the active player's video cleanup, if any
  var liveStopAudio = null;  // the audio-only player's cleanup, if any

  function liveMseSupported() {
    return !!(window.ManagedMediaSource || window.MediaSource);
  }
  /* Player choice. iOS Safari is MJPEG-first: ManagedMediaSource
   * stalls on the phone (black pane, no playing event, and the
   * 10 s fallback never visibly fired), so the picture goes to the
   * <img> feed at once and the sound plays beside it (livesound.js).
   * Desktop browsers get fMP4 over MSE,
   * which carries audio. */
  function liveIsIOS(ua) {
    return /iPhone|iPad|iPod/i.test(String(ua || ""));
  }
  function liveIsSafari(ua) {
    return /Safari/i.test(String(ua || "")) &&
      !/CriOS|FxiOS|EdgiOS|OPiOS|Chrome|Android/i.test(String(ua || ""));
  }
  function livePlayerMode(ua, mseSupported) {
    if (liveIsIOS(ua) && liveIsSafari(ua)) return "mjpeg";
    return mseSupported ? "fmp4" : "mjpeg";
  }
  V.liveIsIOS = liveIsIOS;
  V.liveIsSafari = liveIsSafari;
  V.livePlayerMode = livePlayerMode;
  function liveLoadMuted() {
    try { return localStorage.getItem("blink.live.muted") !== "false"; }
    catch (e) { return true; }
  }
  function liveSaveMuted(m) {
    try { localStorage.setItem("blink.live.muted", m ? "true" : "false"); }
    catch (e) { /* private mode */ }
  }

  function liveClearTimers() {
    Object.keys(liveTimers).forEach(function (k) {
      clearInterval(liveTimers[k]); delete liveTimers[k];
    });
  }

  function liveTeardown() {
    if (liveStopVideo) {
      try { liveStopVideo(); } catch (e) {}
      liveStopVideo = null;
    }
    if (liveStopAudio) {
      try { liveStopAudio(); } catch (e) {}
      liveStopAudio = null;
    }
    if (!liveCtx) return;
    liveCtx = null;
    liveClearTimers();
    API.liveStopKeepalive();
  }
  V.onLeave = liveTeardown;
  window.addEventListener("pagehide", liveTeardown);


  V.live = async function (root, cameraId) {
    liveTeardown();
    root.innerHTML = '<div class="back"><a class="linkb" href="#/cameras">' + icon("back") + "Cameras</a></div>" +
      '<div class="card empty" role="status">Finding the camera…</div>';
    var cams = (await API.cameras()).cameras || [];
    var cam = cams.filter(function (c) { return String(c.camera_id) === String(cameraId); })[0];
    if (!root.isConnected) return;
    if (!cam) {
      root.innerHTML = '<div class="back"><a class="linkb" href="#/cameras">' + icon("back") + "Cameras</a></div>" +
        '<div class="card empty"><h2>That camera is not on the account</h2><p>It may have been renamed or removed in the Blink app.</p>' +
        '<a class="btn" href="#/cameras">All cameras</a></div>';
      return;
    }
    player(cam);
    window.BlinkDevice.nightVision(root.querySelector(".playg section"), cam);
    var clipsBox = root.querySelector("#lvClips");
    try {
      var clips = (await V.loadClips(true)).filter(function (c) { return sameName(c.camera, cam.name); });
      clipsBox.innerHTML = clips.length ? V.groupClips(clips.slice(0, 200)).slice(0, 4).map(function (row) {
        var c = row[0], s = rowTags(row).map(function (x) { return cap(x.tag); }).join(", ");
        var many = row.length > 1 && V.momentsOn();
        if (many) ROWS[c.id] = row;
        return '<a class="kid" href="' + clipHref(many ? MOMENT + c.id : c.id) + '">' + clipThumb(c, false, 0, row) +
          "<span><b>" + esc(s || nothingWord(c)) + "</b><br><small>" + esc(stampDate(c.timestamp)) + " · " +
          esc(clock(c.timestamp)) + (row.length > 1 ? " · " + row.length + " clips" : "") + "</small></span></a>";
      }).join("") : '<div class="card empty"><p style="margin:0">No clips from this camera yet.</p></div>';
    } catch (e) {
      clipsBox.innerHTML = '<div class="card empty"><p style="margin:0">Clips could not be loaded.</p></div>';
    }
    V.pictureTimes().then(function (t) {
      var b = root.querySelector("#lvBadge");
      if (t[cam.camera_id] && b && !b.classList.contains("live")) {
        b.textContent = "Picture from " + recent(t[cam.camera_id]).replace(/^today, /, "");
        b.hidden = false;
      }
    }).catch(function () {});

    function player(cam) {
      var mode = livePlayerMode(navigator.userAgent, liveMseSupported());
      liveCtx = { cam: cam, imgOn: false, videoOn: false, recOn: false,
                  autoRetries: 0, confirming: false, savedTo: null,
                  connectT0: Date.now(), confirmCooldown: 0,
                  useVideo: mode === "fmp4", mode: mode,
                  muted: liveLoadMuted(), seen: false, showing: false, rec: null };
      var batt = V.battery(cam);
      root.innerHTML =
        '<div class="back"><a class="linkb" href="#/cameras">' + icon("back") + "Cameras</a></div>" +
        '<div class="head" style="margin-bottom:12px"><div><h1>' + esc(cam.name) + '</h1><p class="sub">' +
        esc(batt.text + temperature(cam)) + '</p></div><a class="linkb" href="#/photos/' + encodeURIComponent(cam.camera_id) + '">' + icon("photos") + "Photos</a></div>" +
        '<div class="playg"><div>' +
          '<div class="stage" id="lvStage">' +
            '<img class="still" id="lvStill" src="' + esc(API.camThumbUrl(cam.camera_id)) + '" alt="" onerror="this.remove()">' +
            '<img id="lvimg" alt="Live picture from ' + esc(cam.name) + '" hidden>' +
            '<video id="lvvideo" muted playsinline hidden></video>' +
            '<audio id="lvaudio" playsinline hidden></audio>' +
            '<div class="mid" id="lvnote" role="status">Connecting to the camera…</div>' +
            '<span class="badge" id="lvBadge" hidden></span>' +
            '<button class="btn exitfull" id="lvExitFull">Close full screen</button>' +
          "</div>" +
          '<div class="lctl">' +
            '<button id="lvMute">' + icon("mute") + "<span>Sound off</span></button>" +
            '<button id="lvRec" disabled><i class="recmark" aria-hidden="true"></i><span>Record</span></button>' +
            '<button id="lvFull">' + icon("full") + "<span>Full screen</span></button>" +
            '<button id="lvThumb" title="Use this moment as the camera\'s picture" disabled>' + icon("picture") + "<span>Use as picture</span></button>" +
          "</div>" +
          '<div id="lvAskSlot"><div class="card ask" id="lvconfirm" role="alertdialog" aria-labelledby="lvAskT" hidden>' +
            '<h2 id="lvAskT">Keep recording?</h2><p>It stops and saves in <b id="lvCount">10</b> seconds if you don\'t answer.</p>' +
            '<div class="acts" style="margin:0"><button class="btn pri" id="lvContinue">Keep recording</button>' +
            '<button class="btn" id="lvAskStop">Stop and save</button></div></div></div>' +
          '<p class="muted" style="margin-top:10px" id="lvSound" role="status" hidden></p>' +
          '<p class="muted" style="margin-top:10px" id="lvRecInfo" role="status"></p>' +
          '<div id="lvAlerts" class="plain"></div>' +
        "</div>" +
        '<section><div class="sec"><h2>Recent clips from here</h2></div><div class="kidrows" id="lvClips"><p class="muted">Loading…</p></div>' +
        '<a class="linkb" href="#/settings/wasted~' + encodeURIComponent(cam.name) + '">Clips with nothing in them' + icon("fwd") + '</a></section></div>';

      if (window.AlertRules) window.AlertRules.live(root.querySelector("#lvAlerts"), cam.name);

      var stage = root.querySelector("#lvStage");
      var still = root.querySelector("#lvStill");
      var img = root.querySelector("#lvimg");
      var video = root.querySelector("#lvvideo");
      var audioEl = root.querySelector("#lvaudio");
      var muteBtn = root.querySelector("#lvMute");
      var note = root.querySelector("#lvnote");
      var badge = root.querySelector("#lvBadge");
      var recBtn = root.querySelector("#lvRec");
      var recInfo = root.querySelector("#lvRecInfo");
      var thumbBtn = root.querySelector("#lvThumb");
      var confirmBox = root.querySelector("#lvconfirm");
      var countEl = root.querySelector("#lvCount");
      var videoState = null;
      var soundNote = root.querySelector("#lvSound");
      var dbg = { state: "starting", format: mode, error: "" };
      var sound = window.LiveSound(audioEl, API.liveAudioUrl, function (state, message) {
        setSoundNote(message);
        updateMuteBtn();
      }, function (text) { dbg.error = text; setDebug(); });

      function setSoundNote(message) {
        soundNote.textContent = message || "";
        soundNote.hidden = !message;
      }

      /* Technical state, for the browser console only. */
      function setDebug() {
        console.debug("live:", dbg.state, "|", dbg.format, "| camera", cam.camera_id, dbg.error ? "| " + dbg.error : "");
      }

      function setNote(msg, retry) {
        note.hidden = !msg;
        note.innerHTML = msg ? "<span>" + esc(msg) + (retry
          ? '<br><button class="btn pri" style="margin-top:12px" id="lvRestart">Try again</button>' : "") + "</span>" : "";
      }
      note.addEventListener("click", function (ev) {
        if (!ev.target.closest("#lvRestart") || !liveCtx) return;
        liveCtx.autoRetries = 0;
        start();
      });

      /* "Live" is only claimed once frames are on the screen. */
      function pictureShowing() {
        return liveCtx.videoOn ? video.readyState >= 2 && video.currentTime > 0
          : liveCtx.imgOn && img.naturalWidth > 0;
      }
      function paint() {
        if (!liveCtx) return;
        var on = liveCtx.showing = pictureShowing();
        if (on) {
          setNote("");
          if (still) still.hidden = true;
          badge.hidden = false;
          badge.classList.add("live");
          badge.textContent = liveCtx.rec ? "Recording " + liveRecTime() : "Live";
        }
        recBtn.disabled = !on && !liveCtx.recOn;
        thumbBtn.disabled = !on;
        recBtn.classList.toggle("on", liveCtx.recOn);
        recBtn.querySelector("span").textContent = liveCtx.recOn ? "Stop and save" : "Record";
        if (liveCtx.recOn) recInfo.textContent = "Saves to the Library when you stop or leave this page.";
      }
      function liveRecTime() {
        var r = liveCtx.rec, s = r.elapsed + Math.floor((Date.now() - r.at) / 1000);
        return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
      }
      video.addEventListener("playing", function () {
        setTimeout(function () { paint(); updateMuteBtn(); }, 150);
      });
      img.addEventListener("load", paint);
      liveTimers.paint = setInterval(paint, 1000);

      /* The picture has gone: back to the still, no Live badge. */
      function unshow() {
        stopVideo();
        stopAudio();
        if (!liveCtx) return;
        liveCtx.videoOn = false;
        liveCtx.imgOn = false;
        img.hidden = true;
        img.removeAttribute("src");
        if (still) still.hidden = false;
        badge.hidden = true;
        badge.classList.remove("live");
        updateMuteBtn();
        paint();
      }

      /* ---- picture and sound: fragmented MP4 over MSE ----
       * The <img> path (MJPEG) cannot carry audio, so the video path
       * fetches /api/live/view.fmp4 and appends each fragment to a
       * SourceBuffer. It starts muted so autoplay works; the sound
       * button is a tap, so sound is allowed once asked for. */

      /* "Sound on" is only claimed once sound is playing. */
      function updateMuteBtn() {
        if (!liveCtx) return;
        var state = liveCtx.useVideo ? (video.muted || video.hidden ? "off"
          : pictureShowing() ? "on" : "starting") : sound.state();
        var on = state === "on";
        muteBtn.innerHTML = icon(on ? "sound" : "mute") + "<span>" + (on ? "Sound on"
          : state === "starting" ? "Starting sound…"
          : state === "blocked" ? "Tap for sound" : "Sound off") + "</span>";
        muteBtn.setAttribute("aria-pressed", String(on));
      }

      function startImg() {
        if (!liveCtx || liveCtx.imgOn) return;
        dbg.format = "MJPEG (video only)";
        setDebug();
        img.src = API.liveStreamUrl();
        img.hidden = false;
        video.hidden = true;
        muteBtn.hidden = false;
        liveCtx.imgOn = true;
        if (!liveCtx.muted) startAudio();
        updateMuteBtn();
      }

      /* Sound beside the MJPEG picture, from the same session, so
       * the two stay roughly together. */
      function stopAudio() {
        liveStopAudio = null;
        sound.stop();
      }
      function startAudio() {
        if (!liveCtx) return;
        dbg.format = "MJPEG + audio (MSE)";
        setDebug();
        liveStopAudio = stopAudio;
        sound.start();
      }

      function stopVideo() {
        var st = videoState;
        videoState = null;
        liveStopVideo = null;
        if (!st) return;
        st.ended = true;
        if (st.evictTimer) { clearInterval(st.evictTimer); st.evictTimer = null; }
        if (st.startTimer) { clearTimeout(st.startTimer); st.startTimer = null; }
        if (st.controller) { try { st.controller.abort(); } catch (e) {} }
        try { video.pause(); } catch (e) {}
        try { if (st.ms && st.ms.readyState === "open") st.ms.endOfStream(); }
        catch (e) {}
        try {
          var src = video.querySelector("source");
          if (src) src.remove();
          video.removeAttribute("src");
          video.load();
        } catch (e) {}
        video.hidden = true;
      }

      function fallbackToImg(reason) {
        if (!liveCtx) return;
        if (reason) dbg.error = reason;
        stopVideo();
        stopAudio();
        liveCtx.useVideo = false;
        liveCtx.mode = "mjpeg";
        liveCtx.videoOn = false;
        startImg();
      }

      function startVideo() {
        var MS = window.ManagedMediaSource || window.MediaSource;
        var isMMS = "ManagedMediaSource" in window;
        var MIME = 'video/mp4;codecs="avc1.640028,mp4a.40.2"';
        var ok = false;
        if (MS) {
          if (MS.isTypeSupported) {
            try { ok = !!MS.isTypeSupported(MIME); } catch (e) { ok = false; }
          }
          if (!ok) {
            var r = video.canPlayType(MIME);
            ok = (r === "probably" || r === "maybe");
          }
        }
        if (!ok) { fallbackToImg("MSE codec not supported"); return; }

        dbg.format = "fMP4 + audio (MSE)";
        setDebug();
        liveCtx.videoOn = true;  // set before the async setup so the
        video.hidden = false;    // status poll does not start a second
        img.hidden = true;       // player while this one is opening
        video.muted = true;      // autoplay needs muted; sound comes from
        muteBtn.hidden = false;  // the Unmute button or the saved pref
        updateMuteBtn();

        var ms = new MS();
        var objUrl = URL.createObjectURL(ms);
        var st = { ms: ms, sb: null, controller: null, ended: false,
                   evictTimer: null, startTimer: null, queue: [] };
        videoState = st;
        liveStopVideo = stopVideo;

        if (isMMS) {
          // iOS: ManagedMediaSource only activates, and sourceopen only
          // fires, when remote playback is disabled on the element.
          video.disableRemotePlayback = true;
        }
        // Attach via src, not a <source> child: setting src runs the media
        // load algorithm, which a bare appendChild does not. This matches
        // Apple's MMS reference demo and MDN's ManagedMediaSource example.
        video.preload = "auto";
        video.src = objUrl;

        function canAppend() {
          return st.sb && !st.sb.updating && !st.ended;
        }
        function pump() {
          while (canAppend() && st.queue.length) {
            try { st.sb.appendBuffer(st.queue.shift()); }
            catch (e) { break; }  // quota or ended: drop, keep going
          }
        }

        ms.addEventListener("sourceopen", function () {
          try { URL.revokeObjectURL(objUrl); } catch (e) {}
          try { st.sb = ms.addSourceBuffer(MIME); }
          catch (e) { fallbackToImg("source buffer rejected"); return; }
          st.sb.addEventListener("updateend", pump);
          if (isMMS) ms.addEventListener("startstreaming", pump);
          // drop played data so latency stays near live
          st.evictTimer = setInterval(function () {
            if (!st.sb || st.sb.updating || st.ended) return;
            try {
              var b = st.sb.buffered;
              if (b.length) {
                var cut = Math.max(0, video.currentTime - 2);
                if (b.start(0) < cut) st.sb.remove(b.start(0), cut);
                /* The stream opens with several seconds of backlog, and
                 * every stall adds more: skip ahead to near live. */
                var end = b.end(b.length - 1);
                if (video.currentTime > 0 && end - video.currentTime > 4.5) video.currentTime = end - 2;
              }
            } catch (e) {}
          }, 3000);
          pump();
          video.play().then(function () {
            // honour a remembered unmute, but only once playback has
            // actually started (an unmuted autoplay would be blocked)
            if (liveCtx && liveCtx.muted === false && video.muted) {
              unmuteVideo();
            }
          }).catch(function () {});
        });

        video.addEventListener("error", function () {
          if (liveCtx && liveCtx.videoOn) {
            console.warn("live: video element error, using MJPEG fallback");
            fallbackToImg("video element error");
          }
        });

        // Safety net: if no frame has played within 10 s (an iOS
        // ManagedMediaSource quirk, a stalled append, a codec the
        // SourceBuffer rejects) fall back to the MJPEG <img> so the pane is
        // never left showing a black box.
        var playbackStarted = false;
        video.addEventListener("playing", function () { playbackStarted = true; });
        st.startTimer = setTimeout(function () {
          if (!playbackStarted && liveCtx && liveCtx.videoOn) {
            console.warn("live: no playback within 10s, using MJPEG fallback");
            fallbackToImg("no playback within 10s");
          }
        }, 10000);

        st.controller = new AbortController();
        fetch(API.liveFmp4Url(), { signal: st.controller.signal,
          cache: "no-store" }).then(function (resp) {
          if (!resp.ok || !resp.body) {
            fallbackToImg("fmp4 HTTP " + resp.status); return;
          }
          var reader = resp.body.getReader();
          (function read() {
            reader.read().then(function (r) {
              if (r.done || st.ended || !liveCtx) return;
              st.queue.push(r.value);
              while (st.queue.length > 40) st.queue.shift();  // live: drop oldest
              pump();
              read();
            }).catch(function () { /* stream closed */ });
          })();
        }).catch(function () { fallbackToImg("fmp4 fetch failed"); });
      }

      muteBtn.addEventListener("click", function () {
        if (!liveCtx) return;
        if (!liveCtx.imgOn && !liveCtx.videoOn) {
          liveCtx.muted = !liveCtx.muted;
          liveSaveMuted(liveCtx.muted);
          setSoundNote(liveCtx.muted ? "Sound will stay off." : "Sound will start with the picture.");
          return;
        }
        if (!liveCtx.useVideo) {
          var stopping = sound.state() === "on" || sound.state() === "starting";
          liveCtx.muted = stopping;
          liveSaveMuted(stopping);
          if (stopping) stopAudio(); else startAudio();
          return;
        }
        liveCtx.muted = !video.muted;
        liveSaveMuted(liveCtx.muted);
        if (liveCtx.muted) { video.muted = true; setSoundNote(""); updateMuteBtn(); }
        else unmuteVideo();
      });

      /* A browser that wants a tap first pauses the video when it is
       * unmuted without one, so go back to a silent picture and say so. */
      function unmuteVideo() {
        video.muted = false;
        setSoundNote("");
        updateMuteBtn();
        video.play().catch(function (e) {
          if (!liveCtx || !liveCtx.videoOn || e.name !== "NotAllowedError") return;
          video.muted = true;
          video.play().catch(function () {});
          setSoundNote("Your browser needs a tap before it plays sound. Tap the sound button.");
          updateMuteBtn();
        });
      }

      /* Full screen: the browser's own where it exists. iPhones only
       * allow it for a plain video, so there the picture fills the page. */
      function isFull() { return document.fullscreenElement === stage || stage.classList.contains("fill"); }
      function placeAsk() {
        (isFull() ? stage : root.querySelector("#lvAskSlot")).appendChild(confirmBox);
      }
      function fill(on) {
        stage.classList.toggle("fill", on);
        placeAsk();
        if (on) root.querySelector("#lvExitFull").focus(); else root.querySelector("#lvFull").focus();
      }
      root.querySelector("#lvFull").addEventListener("click", function () {
        if (stage.requestFullscreen) stage.requestFullscreen().catch(function () { fill(true); });
        else fill(true);
      });
      root.querySelector("#lvExitFull").addEventListener("click", function () { fill(false); });
      stage.addEventListener("fullscreenchange", placeAsk);
      stage.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape" && stage.classList.contains("fill")) fill(false);
      });

      thumbBtn.addEventListener("click", function () {
        thumbBtn.disabled = true;
        thumbBtn.innerHTML = icon("refresh", "spin") + "<span>Updating…</span>";
        API.captureCamThumb(cam.camera_id).then(function () {
          UI.toast("Camera picture updated", "ok");
        }).catch(function (e) {
          UI.toast("The camera picture could not be updated: " + e.message, "bad");
        }).then(function () {
          thumbBtn.innerHTML = icon("picture") + "<span>Use as picture</span>";
          paint();
        });
      });

      img.addEventListener("error", function () {
        if (liveCtx && liveCtx.imgOn) {
          unshow();
          setNote("The picture stopped. Reconnecting…");
          scheduleRestart();
        }
      });

      function scheduleRestart() {
        if (!liveCtx || liveTimers.retry) return;
        if (liveCtx.autoRetries >= 3) { setNote("Blink closed the live picture.", true); return; }
        liveTimers.retry = setTimeout(function () {
          delete liveTimers.retry;
          if (!liveCtx) return;
          liveCtx.autoRetries += 1;
          setNote("Reconnecting…");
          start();
        }, 2500);
      }

      var starting = false;
      function start() {
        if (!liveCtx || starting) return;
        var ctx = liveCtx;
        starting = true;
        ctx.connectT0 = Date.now();
        ctx.seen = false;
        setNote("Connecting to the camera…");
        API.liveStart(cam.camera_id).then(function () { starting = false; poll(); }).catch(function (e) {
          starting = false;
          if (liveCtx !== ctx) return;
          setNote(e.offline ? "This server can't be reached." : "The camera didn't answer. " + (e.message || ""), true);
        });
      }

      function saved(clipId) {
        recInfo.innerHTML = 'Recording saved. <a href="' + clipHref(clipId) + '">Open the clip</a>';
        UI.toast("Recording saved to the Library", "ok");
      }

      function poll() {
        if (!liveCtx || starting) return;
        API.liveStatus().then(function (st) {
          if (!liveCtx || starting) return;
          var s = st.session;
          if (!s) {
            if (liveCtx.seen) { unshow(); setNote("The live picture was stopped.", true); liveCtx.seen = false; }
            return;
          }
          if (String(s.camera_id) !== String(cam.camera_id)) {
            unshow();
            setNote("Another device is watching a different camera. Only one can play at a time.", true);
            liveCtx.seen = false;
            return;
          }
          liveCtx.seen = true;
          if (dbg.state !== s.state) { dbg.state = s.state; setDebug(); }
          var rec = st.recording;
          if (rec) {
            liveCtx.recOn = true;
            liveCtx.rec = { elapsed: rec.elapsed || 0, at: Date.now() };
          } else if (liveCtx.recOn) {
            liveCtx.recOn = false;
            liveCtx.rec = null;
            hideConfirm();
            if (st.last_saved && st.last_saved.clip_id) saved(st.last_saved.clip_id);
            else recInfo.textContent = "The recording stopped and could not be saved.";
          }
          if (s.state === "streaming") {
            if (!liveCtx.imgOn && !liveCtx.videoOn) {
              if (liveCtx.useVideo) startVideo(); else startImg();
            }
            if (pictureShowing()) liveCtx.autoRetries = 0;
            else if (Date.now() - liveCtx.connectT0 > 45000) {
              unshow();
              setNote("The camera connected but sent no picture.", true);
              API.liveStop().catch(function () {});
              liveCtx.seen = false;
              return;
            }
          } else if (s.state === "connecting") {
            /* The server gives up at 20 s; this covers a stuck status. */
            if (Date.now() - liveCtx.connectT0 > 28000) setNote("The camera didn't answer.", true);
            else setNote("Connecting to the camera…");
          } else if (s.state === "ended" || s.state === "stalled" ||
                     s.state === "error" || s.state === "stopped") {
            unshow();
            if (liveCtx.autoRetries < 1 && s.state !== "error") {
              setNote("Blink closed the live picture. Reconnecting…");
              scheduleRestart();
            } else if (!liveTimers.retry && !note.querySelector("#lvRestart")) {
              setNote(s.state === "error" ? "The camera didn't answer. " + (s.error || "")
                : "Blink closed the live picture. It does this after a few minutes.", true);
            }
          }
          if (rec && rec.awaiting_confirm) showConfirm(rec.seconds_left);
          else if (!rec) hideConfirm();
          paint();
        }).catch(function () { /* next tick retries */ });
      }
      liveTimers.poll = setInterval(poll, 2000);

      function showConfirm(secondsLeft) {
        if (!liveCtx) return;
        /* After "Keep recording" the next status can arrive before the
         * server has closed the question, so hold it down for a few
         * seconds. A failed answer clears the hold. */
        if (liveCtx.confirmCooldown > Date.now()) return;
        if (liveCtx.confirming) {
          countEl.textContent = Math.max(0, Math.ceil(secondsLeft || 10));
          return;
        }
        liveCtx.confirming = true;
        placeAsk();
        confirmBox.hidden = false;
        root.querySelector("#lvContinue").focus();
        var left = Math.max(1, Math.ceil(secondsLeft || 10));
        countEl.textContent = left;
        liveTimers.count = setInterval(function () {
          left -= 1;
          countEl.textContent = Math.max(0, left);
          if (left <= 0) hideConfirm(); /* the server saves by itself */
        }, 1000);
      }

      function hideConfirm() {
        if (liveTimers.count) { clearInterval(liveTimers.count); delete liveTimers.count; }
        if (liveCtx) liveCtx.confirming = false;
        confirmBox.hidden = true;
      }

      root.querySelector("#lvContinue").addEventListener("click", function () {
        hideConfirm();
        if (liveCtx) liveCtx.confirmCooldown = Date.now() + 6000;
        API.liveRecordContinue().catch(function () {
          if (liveCtx) liveCtx.confirmCooldown = 0;
        });
      });

      async function stopRecording() {
        hideConfirm();
        recBtn.disabled = true;
        try {
          var r = await API.liveRecordStop();
          if (liveCtx) { liveCtx.recOn = false; liveCtx.rec = null; }
          if (r && r.clip_id) saved(r.clip_id);
          else { recInfo.textContent = "Nothing was recorded."; UI.toast("Nothing was recorded", "bad"); }
        } catch (e) { UI.toast("The recording could not be stopped: " + e.message, "bad"); }
        paint();
      }
      root.querySelector("#lvAskStop").addEventListener("click", stopRecording);
      recBtn.addEventListener("click", async function () {
        if (!liveCtx) return;
        if (liveCtx.recOn) { stopRecording(); return; }
        recBtn.disabled = true;
        try {
          await API.liveRecordStart();
          if (liveCtx) { liveCtx.recOn = true; liveCtx.rec = { elapsed: 0, at: Date.now() }; }
        } catch (e) { UI.toast("Recording could not start: " + e.message, "bad"); }
        paint();
      });

      updateMuteBtn();
      start();
    }
  };

  /* ------------------------------------------------------- Library
   *
   * All clips are loaded once and filtered here, so search covers the
   * camera, tags and summary, and the counts always match the list. */

  var LIB_FILTER_KEY = "blink-lib-filters";
  var KINDS = [
    { id: "", label: "All", test: function () { return true; } },
    /* Left out when there are none. The oldest clips go first, so without
     * this they are many rows down. */
    { id: "gone", label: "Not on USB", test: isGone, spare: true },
    { id: "favourites", label: "Favourites", test: function (c) { return !!c.favourite; } },
    { id: "animals", label: "Animals", test: function (c) { return hasAny(c, ANIMALS); } },
    { id: "people", label: "People", test: function (c) { return hasAny(c, PEOPLE); } },
    { id: "packages", label: "Packages", test: function (c) { return hasAny(c, PARCELS); } },
    { id: "nothing", label: "Nothing spotted", test: function (c) { return !V.hasSubject(c); } }
  ];
  function cleanFilters(f) {
    f = f && typeof f === "object" ? f : {};
    var custom = f.day === "custom";
    return {
      q: String(f.q || ""), cam: String(f.cam || ""), kind: String(f.kind || ""),
      day: ["today", "yesterday", "older", "custom"].indexOf(f.day) >= 0 ? f.day : "",
      from: custom ? DateRange.clean(f.from) : "", to: custom ? DateRange.clean(f.to) : "",
      /* The day was chosen on the timeline, not in the Filter panel. */
      strip: custom && !!f.strip,
      tags: Array.isArray(f.tags) ? f.tags.map(String) : [],
      /* Set by a report: exactly the clips behind one of its figures. */
      only: f.only && Array.isArray(f.only.ids) ? { label: String(f.only.label || ""), ids: f.only.ids.map(String) } : null
    };
  }
  /* The filters survive opening a clip and a page reload. */
  var libFilters = cleanFilters(null);
  try { libFilters = cleanFilters(JSON.parse(sessionStorage.getItem(LIB_FILTER_KEY))); } catch (e) { /* no storage */ }
  V.saveLibFilters = function (f) {
    libFilters = cleanFilters(f);
    libPlace.shown = PAGE;
    libPlace.y = 0;
    try { sessionStorage.setItem(LIB_FILTER_KEY, JSON.stringify(libFilters)); } catch (e) {}
  };

  /* Where the reader was: rows shown, groups open, scroll position. */
  var PAGE = 40;
  var libPlace = { shown: PAGE, open: {}, y: 0 };
  V.libPlace = libPlace;
  /* The timeline starts at today again, with any day chosen on it let go.
   * The router calls this on every page but the Library and a clip. */
  V.timelineToday = function () {
    libPlace.at = "";
    libPlace.back = libPlace.across = 0;
    if (libFilters.strip) V.saveLibFilters(Object.assign({}, libFilters, { day: "" }));
  };
  /* An old link to one day of the timeline. */
  V.showDay = function (key) {
    if (DateRange.clean(key)) V.saveLibFilters({ day: "custom", from: key, to: key });
  };

  /* The local day of the oldest clip; clips are newest first. */
  function firstDay(clips) {
    for (var i = clips.length - 1; i >= 0; i--) if (when(clips[i].timestamp)) return DateRange.key(clips[i].timestamp);
    return "";
  }
  /* The chosen start and end, or null. */
  function customDays(clips, f) {
    return f.day === "custom" ? DateRange.resolve(f.from, f.to, firstDay(clips), DateRange.today()) : null;
  }

  function hourName(h) { return (h % 12 || 12) + (h >= 12 ? " PM" : " AM"); }

  function filterClips(clips, f, skipKind) {
    var range = customDays(clips, f);
    var words = f.q.toLowerCase().split(/\s+/).filter(Boolean);
    var tags = f.tags.map(lower);
    var kind = KINDS.filter(function (k) { return k.id === f.kind; })[0] || KINDS[0];
    var only = f.only && new Set(f.only.ids);
    return clips.filter(function (c) {
      if (only && !only.has(String(c.id))) return false;
      if (f.cam && !sameName(c.camera, f.cam)) return false;
      if (range && !DateRange.has(range, DateRange.key(c.timestamp))) return false;
      if (f.day && f.day !== "custom") {
        var ago = daysAgo(c.timestamp);
        if (f.day === "today" ? ago !== 0 : f.day === "yesterday" ? ago !== 1 : !(ago > 1)) return false;
      }
      if (tags.length && !hasAny(c, tags)) return false;
      if (words.length) {
        var hay = [c.camera, tagsOf(c).join(" "), c.ai_summary, isLive(c) ? "recorded live" : "",
                   stampDate(c.timestamp), clock(c.timestamp), dayHeading(c.timestamp), c.id].join(" ").toLowerCase();
        if (!words.every(function (w) { return hay.indexOf(w) >= 0; })) return false;
      }
      return skipKind || kind.test(c);
    });
  }

  /* Clips, Diary and Highlights, under the Library heading of each. */
  V.librarySwitch = function (on) {
    return '<nav class="libsw" aria-label="Library pages">' + [["library", "Clips"], ["diary", "Diary"], ["highlights", "Highlights"]].map(function (p) {
      return '<a href="#/' + p[0] + '"' + (p[0] === on ? ' aria-current="page"' : "") + ">" + p[1] + "</a>";
    }).join("") + "</nav>";
  };

  /* pane.current: the clip open beside the list on a wide screen.
   * Returns {mark(id), first()} for the router. */
  V.library = async function (root, pane) {
    pane = pane || {};
    root.innerHTML = '<div class="head"><h1>Library</h1></div>' + V.librarySwitch("library") + '<div class="card empty" role="status">Loading clips…</div>';
    var clips = (await Promise.all([V.loadClips(true), API.status().then(V.sawStatus, function () { return null; })]))[0];
    var names = [], tagCount = {}, tagMine = {};
    clips.forEach(function (c) {
      var n = String(c.camera || "").trim();
      if (n && names.indexOf(n) < 0) names.push(n);
      tagsOf(c).map(lower).filter(function (t, i, a) { return a.indexOf(t) === i; }).forEach(function (t) {
        tagCount[t] = (tagCount[t] || 0) + 1;
        if (isMine(c, t)) tagMine[t] = true;
      });
    });
    names.sort();
    var allTags = Object.keys(tagCount).sort(function (a, b) { return tagCount[b] - tagCount[a] || a.localeCompare(b); });
    var f = libFilters;
    var current = pane.current || null;

    root.innerHTML =
      '<div class="head lib"><div><h1>Library</h1><p class="synced"><span id="libCount" role="status"></span> · ' + Sync.line() + '</p></div><div class="hacts">' + Sync.button(true) +
        '<button class="linkb" id="selBtn" aria-pressed="false">Select</button></div></div>' + V.librarySwitch("library") +
      '<div class="find"><label class="search">' + icon("search") + '<span class="sr">Search clips</span>' +
        '<input id="q" type="search" placeholder="Search clips" autocomplete="off" value="' + esc(f.q) + '"></label>' +
        '<button class="btn" id="fBtn" aria-expanded="false" aria-controls="fPanel"></button></div>' +
      '<button class="chip datechip" id="fDates" hidden></button>' +
      '<button class="chip datechip onlychip" id="fOnly" hidden></button>' +
      '<div class="chips" role="group" aria-label="What was seen" id="fKinds"></div>' +
      '<div class="panel" id="fPanel" hidden>' +
        '<div class="two"><div><label class="l" for="fCam">Camera</label><select class="fld" id="fCam"><option value="">All cameras</option>' +
          names.map(function (n) { return '<option value="' + esc(n) + '">' + esc(n) + "</option>"; }).join("") + "</select></div>" +
        '<div><label class="l" for="fDay">Day</label><select class="fld" id="fDay"><option value="">Any day</option>' +
          '<option value="today">Today</option><option value="yesterday">Yesterday</option><option value="older">Older</option>' +
          '<option value="custom">Custom dates</option></select></div></div>' +
        '<div id="fRange" hidden>' + DateRange.fields("fDate") + "</div>" +
        (allTags.length ? '<p class="muted hint">Shows clips with any of the tags you tick.</p><div class="tscroll"><table class="tt"><thead><tr><th scope="col">Tag</th><th scope="col">Clips</th></tr></thead><tbody>' +
          allTags.map(function (t) {
            return '<tr><td><label><input type="checkbox" data-tag="' + esc(t) + '"><span class="pill' + (tagMine[t] ? " mine" : "") + '">' +
              esc(cap(t)) + "</span></label></td><td>" + tagCount[t] + "</td></tr>";
          }).join("") + "</tbody></table></div>" : '<p class="muted">No clips have tags yet.</p>') +
        '<div class="acts"><button class="btn pri" id="fDone">Show clips</button><button class="btn" data-clear>Clear</button></div></div>' +
      '<section class="strip" id="strip" aria-label="Timeline" hidden></section>' +
      '<div id="rows"></div><div id="alike"></div>';

    var $ = function (s) { return root.querySelector(s); };
    var panel = $("#fPanel"), rowsEl = $("#rows"), firstRow = null;
    var picks = Select.bind(root, { rows: rowsEl, clips: function () { return clips; }, paint: paint });

    var strip = V.timeStrip($("#strip"), {
      place: libPlace,
      day: function (key) {
        f.day = key ? "custom" : "";
        f.from = f.to = key;
        f.strip = !!key;
        changed();
        controls();
      }
    });
    /* The dates the Day filter stands for, or null for any day. */
    function dayRange() {
      var today = DateRange.today(), yesterday = DateRange.add(today, -1);
      return f.day === "today" ? { from: today, to: today } : f.day === "yesterday" ? { from: yesterday, to: yesterday } : customDays(clips, f);
    }

    var drawDates = DateRange.bind(root, {
      id: "fDate", min: firstDay(clips),
      get: function () { return f; },
      set: function (from, to) { f.from = from; f.to = to; f.strip = false; changed(); }
    });

    function controls() {
      $("#fCam").value = names.filter(function (n) { return sameName(n, f.cam); })[0] || "";
      $("#fDay").value = f.day;
      $("#fRange").hidden = f.day !== "custom";
      drawDates();
      root.querySelectorAll("[data-tag]").forEach(function (cb) {
        cb.checked = f.tags.map(lower).indexOf(cb.getAttribute("data-tag")) >= 0;
      });
    }
    function paint() {
      var found = filterClips(clips, f), rest = filterClips(clips, f, true);
      V.sequence = found.map(function (c) { return String(c.id); });
      V.similarClips($("#alike"), f.q, found, filterClips(clips, Object.assign({}, f, { q: "" })), current);
      var range = customDays(clips, f), byDay = f.day === "custom" ? range : f.day;
      var n = (f.cam ? 1 : 0) + (byDay ? 1 : 0) + f.tags.length;
      $("#fDates").hidden = !range;
      if (range) {
        $("#fDates").innerHTML = esc(DateRange.label(range)) + '<b aria-hidden="true">×</b>';
        $("#fDates").setAttribute("aria-label", DateRange.label(range) + ". Show any day");
      }
      $("#fOnly").hidden = !f.only;
      if (f.only) {
        $("#fOnly").innerHTML = "<span>" + esc(f.only.label) + '</span><b aria-hidden="true">×</b>';
        $("#fOnly").setAttribute("aria-label", f.only.label + ". Show all clips");
      }
      $("#fBtn").innerHTML = icon("filter") + "<span>Filter" + (n ? " (" + n + ")" : "") + "</span>";
      $("#libCount").textContent = found.length === clips.length ? clips.length + (clips.length === 1 ? " clip" : " clips")
        : found.length + " of " + clips.length + " clips";
      $("#fKinds").innerHTML = KINDS.filter(function (k) { return !k.spare || f.kind === k.id || rest.some(k.test); }).map(function (k) {
        return '<button class="chip" data-kind="' + k.id + '" aria-pressed="' + (f.kind === k.id) + '">' + k.label +
          " <span>" + rest.filter(k.test).length + "</span></button>";
      }).join("");
      picks.paint([]);
      strip.draw(found, filterClips(clips, Object.assign({}, f, { day: "" })), dayRange());
      if (!clips.length) {
        rowsEl.innerHTML = '<div class="card empty gap"><h2>No clips yet</h2><p>Clips appear here once a camera records movement and saves it to the USB drive.</p></div>';
        return;
      }
      if (!found.length) {
        rowsEl.innerHTML = '<div class="card empty gap"><h2>No clips match</h2><p>Try fewer filters or a different word.</p><button class="btn" data-clear>Clear filters</button></div>';
        return;
      }
      /* A group that runs past midnight counts under the day it ended. */
      var perDay = {}, groups = V.groupClips(found), html = "", day = null, hour = null;
      groups.forEach(function (r) { var k = dayKey(r[0].timestamp); perDay[k] = (perDay[k] || 0) + r.length; });
      firstRow = groups[0].length > 1 && V.momentsOn() ? MOMENT + groups[0][0].id : null;
      groups.slice(0, libPlace.shown).forEach(function (row) {
        var k = dayKey(row[0].timestamp);
        if (k !== day) {
          html += (day === null ? "" : "</div></div>") + '<h2 class="day">' + esc(dayHeading(row[0].timestamp)) + "<span>" +
            perDay[k] + (perDay[k] === 1 ? " clip" : " clips") + "</span></h2>";
          day = k;
          hour = null;
        }
        /* The hours run down the side, newest first like the clips. A
         * group goes under the hour of its last clip. */
        var h = when(row[0].timestamp) ? when(row[0].timestamp).getHours() : -1;
        if (h !== hour) {
          html += (hour === null ? "" : "</div></div>") + '<div class="hour">' + (h < 0 ? "" : "<h3>" + hourName(h) + "</h3>") + '<div class="rows">';
          hour = h;
        }
        html += V.clipRow(row, picks.on || libPlace.open[row[0].id], current);
      });
      html += "</div></div>";
      if (groups.length > libPlace.shown) html += '<button class="btn wide gap" id="older">Show older clips</button>';
      rowsEl.innerHTML = html;
      picks.paint(groups.slice(0, libPlace.shown));
    }
    function changed() { V.saveLibFilters(f); f = libFilters; paint(); }

    var typing = null;
    $("#q").addEventListener("input", function () {
      clearTimeout(typing);
      typing = setTimeout(function () { f.q = $("#q").value.trim(); changed(); }, 200);
    });
    $("#fCam").addEventListener("change", function () { f.cam = this.value; changed(); });
    $("#fDay").addEventListener("change", function () { f.day = this.value; f.strip = false; changed(); controls(); });
    $("#fDates").addEventListener("click", function () { f.day = ""; changed(); controls(); $("#fBtn").focus(); });
    $("#fOnly").addEventListener("click", function () { f.only = null; changed(); $("#fBtn").focus(); });
    panel.addEventListener("change", function (ev) {
      var t = ev.target.getAttribute("data-tag");
      if (!t) return;
      f.tags = f.tags.filter(function (x) { return lower(x) !== t; });
      if (ev.target.checked) f.tags.push(t);
      changed();
    });
    function openPanel(on) {
      panel.hidden = !on;
      $("#fBtn").setAttribute("aria-expanded", String(on));
    }
    $("#fBtn").addEventListener("click", function () { openPanel(panel.hidden); });
    $("#fDone") && $("#fDone").addEventListener("click", function () { openPanel(false); $("#fBtn").focus(); });
    root.addEventListener("click", function (ev) {
      var kind = ev.target.closest("[data-kind]"), group = ev.target.closest("[data-group]");
      if (kind) {
        f.kind = kind.getAttribute("data-kind");
        changed();
        root.querySelector('[data-kind="' + f.kind + '"]').focus();
      } else if (group) {
        var id = group.getAttribute("data-group");
        libPlace.open[id] = !libPlace.open[id];
        paint();
        root.querySelector('[data-group="' + CSS.escape(id) + '"]').focus({ preventScroll: true });
      } else if (ev.target.closest("[data-clear]")) {
        f = cleanFilters(null);
        $("#q").value = "";
        changed();
        controls();
      } else if (ev.target.closest("#older")) {
        var next = root.querySelectorAll("#rows .rows > *").length;
        libPlace.shown += PAGE;
        paint();
        var el = root.querySelectorAll("#rows .rows > *")[next];
        el = el && (el.matches("a") ? el : el.querySelector("button,input"));
        if (el) el.focus({ preventScroll: true });
      }
    });

    /* A clip was starred or deleted on the page beside this list. */
    document.addEventListener("clipschanged", function again(ev) {
      if (!root.isConnected) { document.removeEventListener("clipschanged", again); return; }
      var stars = ev.detail.favourites || {}, gone = ev.detail.deleted || [];
      if (ev.detail.fresh) clips = ev.detail.fresh;
      clips = clips.filter(function (c) { return gone.indexOf(String(c.id)) < 0; });
      clips.forEach(function (c) { if (String(c.id) in stars) c.favourite = stars[String(c.id)]; });
      paint();
    });

    controls();
    paint();
    return {
      first: function () { return firstRow || V.sequence[0] || null; },
      mark: function (id) {
        current = id;
        root.querySelectorAll("[data-clip]").forEach(function (el) {
          if (el.getAttribute("data-clip") === String(id)) el.setAttribute("aria-current", "true");
          else el.removeAttribute("aria-current");
        });
      }
    };
  };

  /* --------------------------------------------------- clip page */

  /* Back to the list, or to the page the clip was opened from. */
  function backLink(id) {
    var to = V.back || { href: "#/library", label: "Library" };
    return '<a class="linkb"' + (id ? ' id="' + id + '"' : "") + ' href="' + esc(to.href) + '">' + icon("back") + esc(to.label) + "</a>";
  }

  /* pane = true when it sits beside the list on a wide screen. */
  V.clipDetail = async function (root, id, pane) {
    if (String(id).indexOf(MOMENT) === 0) return momentDetail(root, String(id).slice(MOMENT.length), pane);
    root.innerHTML = '<div class="card empty" role="status">Loading clip…</div>';
    var clip;
    try { clip = await API.clip(id); }
    catch (e) {
      if (e.offline || e.status === 401) throw e;
      root.innerHTML = (pane ? "" : '<div class="top">' + backLink() + "</div>") +
        '<div class="card empty"><h2>This clip can\'t be opened</h2><p>' + esc(e.message) + "</p></div>";
      return;
    }
    var seq = V.sequence || [];
    if (seq.indexOf(String(clip.id)) < 0) {
      try { seq = (await V.loadClips()).map(function (c) { return String(c.id); }); } catch (e) { seq = []; }
    }
    var at = seq.indexOf(String(clip.id));
    function step(where, label, ic) {
      var to = at >= 0 ? seq[at + where] : null;
      return to ? '<a class="btn ic" href="' + clipHref(to) + '" aria-label="' + label + '" title="' + label + '">' + icon(ic) + "</a>"
        : '<button class="btn ic" disabled aria-label="' + label + '">' + icon(ic) + "</button>";
    }
    var live = isLive(clip);
    var d = when(clip.timestamp);
    function fact(k, v) { return v ? "<div><dt>" + k + "</dt><dd>" + esc(v) + "</dd></div>" : ""; }
    function copies() {
      var a = [];
      if (clip.in_manifest !== false && !live) a.push("Blink USB drive");
      if (clip.cached) a.push("this server");
      return cap(a.join(" and ")) || "None found";
    }

    root.innerHTML =
      '<div class="top' + (pane ? " pn" : "") + '">' +
        (pane ? "<h1>" + esc(clip.camera) + "</h1>" : backLink("backBtn")) +
        "<div>" + Keep.star([clip]) + step(-1, "Newer clip", "up") + step(1, "Older clip", "down") + "</div></div>" +
      (pane ? "" : "<h1>" + esc(clip.camera) + "</h1>") +
      '<p class="sub" style="margin-bottom:12px">' + (d ? WEEKDAY[d.getDay()] + " " + esc(stampDate(clip.timestamp)) + " · " + esc(clock(clip.timestamp)) : "") +
        (clip.duration_label ? " · " + esc(clip.duration_label) + " long" : "") + (live ? " · Recorded live" : "") + "</p>" +
      '<div class="stage clipstage">' + (API.isMockVideo() ? '<div class="mid"><span>Demo mode has no video</span></div>' :
        '<video id="clipVideo" controls playsinline preload="metadata" poster="' + esc(API.clipThumbUrl(clip.id)) + '"' +
        (clip.cached ? ' src="' + esc(API.clipVideoUrl(clip.id)) + '"' : "") + "></video>" +
        '<div class="mid" id="cacheNote" role="status" hidden></div>') + "</div>" +
      '<div id="ai-summary"></div>' +
      '<p class="by" id="byAI" hidden><span id="byWho">Written by AI</span><button class="linkb" id="askAI" hidden>Ask AI again</button></p>' +
      '<div class="ctl"><button class="btn pri" id="saveClip"' + (clip.cached ? "" : " disabled") + ">" + icon("share") + "Share clip</button>" + (API.isMockVideo() ? "" : Speed.html()) + "</div>" +
      '<section class="tagbox"><h2>Tags</h2><div id="tags-area"><p class="muted">Loading tags…</p></div></section>' +
      '<details class="fold" id="sceneBox" hidden><summary></summary><div class="tags" id="scene-area"></div></details>' +
      '<details class="fold"><summary>Clip details</summary><dl class="kv">' +
        fact("Recorded", stampDate(clip.timestamp) + ", " + clock(clip.timestamp)) + fact("Length", clip.duration_label) +
        fact("File size", clip.size_label) + '<div><dt>Saved copies</dt><dd id="copies">' + esc(copies()) + "</dd></div>" +
        '<div id="starred" hidden><dt>Favourite</dt><dd></dd></div>' + fact("Clip number", clip.id) + '</dl><p class="muted">This app never deletes clips from the USB drive. Use the Blink app for that.</p>' + Keep.deleteBox(clip) + "</details>";

    var $ = function (s) { return root.querySelector(s); };
    function showStarred() {
      $("#starred").hidden = !clip.favourite;
      $("#starred dd").textContent = Keep.starredBy(clip);
    }
    showStarred();
    Keep.bindStar(root, [clip], showStarred);
    Keep.bindDelete(root, clip);
    var video = $("#clipVideo"), note = $("#cacheNote"), share = $("#saveClip");

    function setNote(text, retry) {
      if (!note) return;
      note.hidden = !text;
      note.innerHTML = text ? "<span>" + esc(text) + (retry ? '<br><button class="btn pri gap" id="downloadClip">Try again</button>' : "") + "</span>" : "";
    }
    if (note) note.addEventListener("click", function (ev) { if (ev.target.closest("#downloadClip")) fetchAndPlay(); });

    if (video) Speed.bind(root, video);

    /* A clip not on this server yet is fetched from the sync module as
     * soon as the page opens. The server ignores repeat requests. */
    var fetching = false;
    async function fetchAndPlay() {
      if (fetching) return;
      fetching = true;
      setNote("Getting the clip from the sync module. It plays here when it's ready.");
      try {
        await API.downloadClip(clip.id);
        for (var i = 0; i < 90; i++) {
          await new Promise(function (r) { setTimeout(r, 2000); });
          if (!root.isConnected || !video.isConnected) return;
          var fresh = await API.clip(clip.id);
          if (fresh.cached) {
            clip.cached = true;
            $("#copies").textContent = copies();
            share.disabled = false;
            API.prefetchClipFile(clip.id);
            setNote("");
            video.src = API.clipVideoUrl(clip.id);
            var p = video.play();
            if (p && p.catch) p.catch(function () {});
            return;
          }
          if (fresh.state === "failed") { setNote("The clip could not be copied: " + (fresh.error || "no reason given") + ".", true); return; }
        }
        setNote("This is taking longer than three minutes. It may still finish by itself.", true);
      } catch (e) {
        setNote("The clip could not be copied: " + e.message, true);
      } finally { fetching = false; }
    }

    /* Blink's files hold a stray scrap of data every few seconds. Some
     * browsers stop there; the re-encoded share copy plays through. */
    if (video) video.addEventListener("error", function () {
      if (!clip.cached || video.getAttribute("data-again")) return;
      var at = video.currentTime;
      video.setAttribute("data-again", "1");
      video.src = API.clipShareFileUrl(clip.id);
      video.currentTime = at;
      var p = video.play();
      if (p && p.catch) p.catch(function () {});
    });

    /* Share through the device's own share sheet (api.js). iOS only
     * allows it inside the tap itself, so the file is fetched ahead;
     * the slower path fetches first, then shares or saves. */
    var sharing = false;
    function clipFileName() {
      var cam = String(clip.camera || "").replace(/[^A-Za-z0-9]+/g, "");
      var m = String(clip.timestamp || "").match(/^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})/);
      return (cam || "clip") + "_" + (m ? m[1].replace(/:/g, "_") : clip.id) + ".mp4";
    }
    function shareMeta() { return { filename: clipFileName(), title: (clip.camera || "Blink") + " clip" }; }
    function shareError(e) {
      var name = e && e.name ? e.name + ": " : "";
      UI.toast(name + ((e && e.message) || "The clip could not be shared"), "bad");
    }
    function shareToDevice() {
      if (API.isMockVideo()) { UI.toast("Demo mode has no video to share"); return; }
      var sync = null;
      try { sync = API.shareClipSync(clip.id, shareMeta()); } catch (e) { sync = null; }
      if (!sync) { slowShare(); return; }
      sync.catch(function (e) {
        if (e && e.name === "AbortError") return;                     /* closed the sheet */
        if (e && e.name === "NotAllowedError") { slowShare(); return; } /* tap expired */
        shareError(e);
      });
    }
    function slowShare() {
      if (sharing) return;
      sharing = true;
      share.disabled = true;
      share.textContent = "Preparing…";
      API.shareClipToDevice(clip.id, shareMeta()).then(function (how) {
        if (how === "shared") return;
        if (window.isSecureContext) { UI.toast("Clip saved. This browser has no share menu.", "ok"); return; }
        UI.toast("Clip saved. iOS only shares from the secure address: " + API.httpsOrigin(), "bad");
      }).catch(function (e) {
        if (e && e.name === "AbortError") return;
        shareError(e);
      }).finally(function () {
        sharing = false;
        share.disabled = false;
        share.innerHTML = icon("share") + "Share clip";
      });
    }
    share.addEventListener("click", shareToDevice);
    if (clip.cached && !API.isMockVideo()) API.prefetchClipFile(clip.id);
    if (!clip.cached && !API.isMockVideo()) fetchAndPlay();

    var tagger = clipTags(root, clip);
    var ask = $("#askAI");
    ask.addEventListener("click", async function () {
      ask.disabled = true;
      ask.textContent = "Asking the AI…";
      try {
        /* With tags already there the AI improves on them. */
        if (tagger.tagged()) await API.redoClipTags(clip.id); else await API.tagClip(clip.id);
        V.forget();
        await tagger.load();
        UI.toast("Tags and summary updated", "ok");
      } catch (e) { UI.toast("The AI could not look at this clip: " + e.message, "bad"); }
      ask.disabled = false;
      tagger.paint();
    });
    var got = await Promise.all([V.aiReady(), tagger.load()]);
    tagger.offer(got[0]);
  };

  /* A moment: its clips, oldest first, played as one video. */
  async function momentDetail(root, id, pane) {
    root.innerHTML = '<div class="card empty" role="status">Loading clips…</div>';
    var row = ROWS[id];
    if (!row) {
      var all = await V.loadClips();
      row = V.groupClips(all).filter(function (r) { return r.some(function (c) { return String(c.id) === id; }); })[0];
    }
    if (!row || row.length < 2) return V.clipDetail(root, id, pane);
    var parts = row.slice().reverse().map(function (c) {
      return { clip: c, id: String(c.id), cached: !!c.cached, len: seconds(c), blob: null };
    });
    var first = parts[0].clip, n = parts.length;
    var cams = camerasOf(row), names = esc(cameraNames(row));

    root.innerHTML = '<div class="top' + (pane ? " pn" : "") + '">' +
        (pane ? "<h1>" + names + "</h1>" : backLink("backBtn")) + "<div>" + Keep.star(row) + "</div></div>" +
      (pane ? "" : "<h1>" + names + "</h1>") +
      '<p class="sub" style="margin-bottom:12px">' + WEEKDAY[when(first.timestamp).getDay()] + " " + esc(stampDate(first.timestamp)) + " · " +
        esc(clockRange(row)) + " · " + rowCount(row) + "</p>" +
      '<div class="stage clipstage" id="momStage">' + (API.isMockVideo() ? '<div class="mid"><span>Demo mode has no video</span></div>' :
        '<video id="momVideo" playsinline preload="auto" poster="' + esc(API.clipThumbUrl(first.id)) + '"></video>' +
        '<canvas id="momHold" hidden></canvas><span class="momwhen" id="momWhen"></span>' +
        '<button class="mombig" id="momBig" aria-label="Play">' + icon("play") + "</button>" +
        '<div class="mid" id="momNote" role="status" hidden></div>') + "</div>" +
      '<div class="mombar"><button class="btn ic" id="momPlay" aria-label="Play">' + icon("play") + "</button>" +
        '<span class="momtrack"><input type="range" id="momAt" min="0" max="1000" value="0" step="1" aria-label="Position"><i id="momTicks" aria-hidden="true"></i></span>' +
        '<output id="momTime"></output><button class="btn ic" id="momSound"></button><button class="btn ic" id="momFull" aria-label="Full screen" title="Full screen">' + icon("full") + "</button></div>" +
      (cams.length > 1 ? '<div class="seg momways" id="momWays" role="group" aria-label="Share as"><button data-each="" aria-pressed="true">One video</button>' +
        '<button data-each="1" aria-pressed="false">One per camera (' + cams.length + ")</button></div>" : "") +
      '<div class="ctl"><button class="btn pri" id="momShare">' + icon("share") + 'Share moment</button>' + (API.isMockVideo() ? "" : Speed.html()) + '</div>' +
      '<p class="muted gap" id="momShareNote" role="status" hidden></p>' +
      '<div class="sec"><h2>Clips in this moment</h2></div><div class="kids momlist">' + parts.map(function (p, i) {
        return '<div class="kid"><button class="mompart" data-part="' + i + '">' + clipThumb(p.clip, false) +
          "<span><b>" + esc(cams.length > 1 ? p.clip.camera : clock(p.clip.timestamp)) + "</b> <small>" +
            esc([cams.length > 1 ? clock(p.clip.timestamp) : "", p.clip.duration_label].filter(Boolean).join(" · ")) + "</small>" +
          (p.clip.ai_summary || cardTags(p.clip).length ? '<small class="momsum">' +
            esc(cap(p.clip.ai_summary || cardTags(p.clip).join(", "))) + "</small>" : "") + "</span></button>" +
          '<a class="btn" href="' + clipHref(p.id) + '" aria-label="Open the clip from ' + esc(clock(p.clip.timestamp)) + '">Open</a></div>';
      }).join("") + '</div><p class="muted gap">Open a clip to share it by itself or change its tags. To see groups as a list, turn off Moments in <a href="#/settings/moments">Settings</a>.</p>';
    Moments.share(root.querySelector("#momShare"), root.querySelector("#momShareNote"), root.querySelector("#momWays"), parts.map(function (p) { return p.id; }), {
      title: cameraNames(row) + " moment",
      allHere: parts.every(function (p) { return p.cached; })
    });
    Keep.bindStar(root, row);
    if (API.isMockVideo()) return;

    var $ = function (s) { return root.querySelector(s); };
    var video = $("#momVideo"), hold = $("#momHold"), note = $("#momNote"), bar = $("#momAt");
    Speed.bind(root, video);
    var now = -1, wanted = false, turn = 0, dragging = false, finished = false, repaired = false;
    /* Once one clip needed its share copy, the rest start with theirs. */
    function source(p) { return repaired ? API.clipShareFileUrl(p.id) : API.clipVideoUrl(p.id); }
    function here() { return video.isConnected; }
    function total() { return parts.reduce(function (s, p) { return s + (p.len || 10); }, 0); }
    function before(i) { return parts.slice(0, i).reduce(function (s, p) { return s + (p.len || 10); }, 0); }
    function say(text) { note.hidden = !text; note.innerHTML = text ? "<span>" + esc(text) + "</span>" : ""; }

    function showTime(t) {
      if (!dragging) bar.value = Math.round(t / total() * 1000);
      $("#momTime").textContent = mmss(t) + " / " + mmss(total());
      bar.setAttribute("aria-valuetext", mmss(t) + " of " + mmss(total()));
    }
    function showTicks() {
      $("#momTicks").innerHTML = parts.slice(1).map(function (p, i) {
        return '<b style="left:' + (before(i + 1) / total() * 100) + '%"></b>';
      }).join("");
    }
    function showState() {
      var playing = wanted && !finished;
      $("#momPlay").innerHTML = icon(playing ? "pause" : "play");
      $("#momPlay").setAttribute("aria-label", playing ? "Pause" : "Play");
      $("#momBig").hidden = playing || !note.hidden;
      $("#momSound").innerHTML = icon(video.muted ? "mute" : "sound");
      $("#momSound").setAttribute("aria-label", video.muted ? "Turn sound on" : "Turn sound off");
      root.querySelectorAll("[data-part]").forEach(function (b, i) {
        if (i === now) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current");
      });
      $("#momWhen").textContent = now < 0 ? "" : (cams.length > 1 ? parts[now].clip.camera + " · " : "") + clock(parts[now].clip.timestamp);
    }
    /* The last picture stays up while the next clip loads. */
    function freeze() {
      if (!video.videoWidth) return;
      try {
        hold.width = video.videoWidth; hold.height = video.videoHeight;
        hold.getContext("2d").drawImage(video, 0, 0);
        hold.hidden = false;
      } catch (e) { /* a black gap at worst */ }
    }

    /* Clips not on this server yet come from the USB drive first. */
    async function onServer(p) {
      if (p.cached) return;
      var why = "";
      await API.downloadClip(p.id);
      for (var i = 0; i < 90; i++) {
        await new Promise(function (r) { setTimeout(r, 2000); });
        if (!here()) return;
        var fresh = await API.clip(p.id);
        if (fresh.cached) { p.cached = true; p.len = seconds(fresh) || p.len; return; }
        if (fresh.state === "failed") { why = fresh.error; break; }
      }
      throw new Error(why || "it took too long");
    }
    /* Have the next clip ready, and let go of those already seen. */
    async function getReady(i) {
      parts.forEach(function (p, k) {
        if (p.blob && k !== now && k !== i) { URL.revokeObjectURL(p.blob); p.blob = null; }
      });
      var p = parts[i];
      if (!p || p.blob || p.loading) return;
      p.loading = true;
      try {
        await onServer(p);
        var res = await fetch(source(p), { credentials: "same-origin" });
        if (res.ok) p.blob = URL.createObjectURL(await res.blob());
        if (!here()) letGo();
      } catch (e) { /* it is tried again when its turn comes */ }
      p.loading = false;
    }
    function letGo() {
      parts.forEach(function (p) { if (p.blob) { URL.revokeObjectURL(p.blob); p.blob = null; } });
    }

    /* Nothing is awaited for a clip that is already here: iOS only
     * allows play() inside the tap itself. */
    function show(i, at) {
      var mine = ++turn, p = parts[i];
      finished = false;
      freeze();
      now = i;
      function start() {
        say("");
        video.src = p.blob || source(p);
        video.onloadedmetadata = function () {
          if (mine !== turn) return;
          if (isFinite(video.duration) && Math.abs(video.duration - p.len) > 0.2) { p.len = video.duration; showTicks(); }
          if (at) video.currentTime = Math.min(at, Math.max(0, video.duration - 0.1));
          showTime(before(i) + (at || 0));
        };
        if (wanted) go();
        showState();
      }
      if (p.cached) { start(); return; }
      video.pause();
      say("Getting the " + clock(p.clip.timestamp) + " clip from the sync module.");
      showState();
      onServer(p).then(function () { if (mine === turn && here()) start(); },
        function (e) { if (mine === turn && here()) skip(e.message); });
    }
    function go() {
      var p = video.play();
      if (p && p.catch) p.catch(function (e) {
        if (e && e.name === "NotAllowedError") { wanted = false; showState(); }
      });
    }
    function skip(reason) {
      UI.toast("The " + clock(parts[now].clip.timestamp) + " clip can't be played: " + reason, "bad");
      say("");
      if (now + 1 < n) show(now + 1, 0); else { wanted = false; showState(); }
    }
    function toggle() {
      wanted = !(wanted && !finished);
      if (!wanted) video.pause();
      else if (finished) show(0, 0);
      else if (video.getAttribute("src")) go();
      showState();
    }
    function jump(t) {
      var i = 0;
      while (i + 1 < n && t >= before(i + 1)) i++;
      var at = t - before(i);
      if (i === now && !finished && video.readyState > 0) video.currentTime = at;
      else show(i, at);
    }

    video.addEventListener("playing", function () { hold.hidden = true; getReady(now + 1); });
    video.addEventListener("seeked", function () { hold.hidden = true; });
    video.addEventListener("timeupdate", function () { if (!finished) showTime(before(now) + video.currentTime); });
    video.addEventListener("ended", function () {
      if (now + 1 < n) show(now + 1, 0);
      else { finished = true; wanted = false; showTime(total()); showState(); }
    });
    video.addEventListener("error", function () { 
      if (!video.getAttribute("src")) return;
      var p = parts[now], at = video.currentTime;
      if (p.again) { skip("the file could not be read"); return; }
      p.again = true;                    /* play the share copy, as above */
      parts.forEach(function (x) { if (x.blob && x !== p) { URL.revokeObjectURL(x.blob); x.blob = null; } });
      if (p.blob) { URL.revokeObjectURL(p.blob); p.blob = null; }
      repaired = true;
      show(now, at);
    });
    /* Paused from the phone's own controls or full screen. */
    video.addEventListener("pause", function () {
      if (!video.ended && video.readyState > 2 && note.hidden) { wanted = false; showState(); }
    });
    video.addEventListener("play", function () { wanted = true; showState(); });
    video.addEventListener("click", toggle);
    $("#momBig").addEventListener("click", toggle);
    $("#momPlay").addEventListener("click", toggle);
    $("#momSound").addEventListener("click", function () { video.muted = !video.muted; showState(); });
    $("#momFull").addEventListener("click", function () {
      var stage = $("#momStage");
      if (document.fullscreenElement) document.exitFullscreen();
      else if (stage.requestFullscreen) stage.requestFullscreen().catch(function () {});
      else if (video.webkitEnterFullscreen) video.webkitEnterFullscreen();
    });
    /* The picture follows the finger. One seek runs at a time and the
     * latest position waits its turn, so slow phones don't queue them up. */
    var next = null, seeking = false, wasPlaying = false;
    function follow(t) {
      if (seeking) { next = t; return; }
      next = null;
      var i = 0;
      while (i + 1 < n && t >= before(i + 1)) i++;
      if (!parts[i].cached) return;     /* fetched from the drive on release */
      seeking = true;
      jump(i !== now ? Math.max(t, before(i) + 0.05) : t);
    }
    video.addEventListener("seeked", function () {
      seeking = false;
      if (dragging && next !== null) follow(next);
    });
    video.addEventListener("error", function () { seeking = false; });
    bar.addEventListener("input", function () {
      if (!dragging) { dragging = true; wasPlaying = wanted; wanted = false; video.pause(); }
      var t = bar.value / 1000 * total();
      showTime(t);
      follow(t);
    });
    bar.addEventListener("change", function () {
      dragging = seeking = false;
      next = null;
      wanted = wasPlaying;
      jump(bar.value / 1000 * total());
      if (wanted && video.paused && !finished) go();
      showState();
    });
    root.querySelector(".momlist").addEventListener("click", function (ev) {
      var b = ev.target.closest("[data-part]");
      if (!b) return;
      wanted = true;
      show(Number(b.getAttribute("data-part")), 0);
    });
    window.addEventListener("hashchange", function leave() {
      window.removeEventListener("hashchange", leave);
      video.pause();
      letGo();
    });
    showTicks();
    show(0, 0);
    showTime(0);
  }

  function clipTags(root, clip) {
    var area = root.querySelector("#tags-area"), scene = root.querySelector("#scene-area");
    var sceneBox = root.querySelector("#sceneBox"), summaryBox = root.querySelector("#ai-summary");
    var meta = null, tags = [], suggestions = [], origins = null, adding = false, ai = false;

    async function load() {
      tags = tagsOf(clip).slice();
      try {
        meta = await API.clipMetadata(clip.id);
        if (meta.tags) tags = meta.tags.slice();
        suggestions = meta.suggestions || [];
      } catch (e) { meta = null; suggestions = []; }
      origins = (meta && meta.tag_origins) ? Object.assign({}, meta.tag_origins) : null;
      paint();
    }
    /* Records from before origins existed only hold the AI's tags. */
    function originOf(t) {
      if (origins && origins[lower(t)]) return origins[lower(t)];
      return meta && (meta.tags || []).map(lower).indexOf(lower(t)) >= 0 ? "ai" : "user";
    }
    function chip(t) {
      return '<span class="tag' + (originOf(t) === "user" ? " mine" : "") + '">' + esc(cap(t)) +
        '<button data-untag="' + esc(t) + '" aria-label="Remove tag ' + esc(t) + '">×</button></span>';
    }
    function paint() {
      var s = splitTags(tags, function (t) { return originOf(t) === "user"; });
      var pending = suggestions.filter(function (x) { return x.status === "pending"; });
      area.innerHTML = '<div class="tags">' + s.subjects.map(chip).join("") +
        (!s.subjects.length ? '<span class="muted" style="align-self:center">' + nothingWord({ tags: tags }) + "</span>" : "") +
        pending.map(function (x) {
          return '<span class="tag tagsug"><small>AI suggests</small>' + esc(cap(x.tag)) +
            '<button data-accept="' + esc(x.tag) + '" aria-label="Add suggested tag ' + esc(x.tag) + '">Add</button>' +
            '<button data-dismiss="' + esc(x.tag) + '" aria-label="Dismiss suggested tag ' + esc(x.tag) + '">Dismiss</button></span>';
        }).join("") + (adding ? "" : '<button class="tag add" id="tagAdd">Add tag</button>') + "</div>" +
        (adding ? '<form class="addtag"><input class="fld" id="newTag" aria-label="New tag" placeholder="New tag" autocomplete="off" autocapitalize="none" maxlength="60">' +
          '<button class="btn">Add</button><button type="button" class="btn" id="tagCancel">Cancel</button></form>' : "") +
        (ai || tags.some(function (t) { return originOf(t) === "ai"; }) ? '<p class="muted" style="margin-top:10px">Dashed tags came from the AI. Solid ones are yours.</p>' : "");
      sceneBox.hidden = !s.scene.length;
      sceneBox.querySelector("summary").textContent = "Scene tags (" + s.scene.length + ")";
      scene.innerHTML = s.scene.map(chip).join("");
      var summary = (meta && meta.summary) || clip.ai_summary;
      summaryBox.innerHTML = summary ? '<p class="sum">' + esc(cap(summary)) + "</p>" : "";
      root.querySelector("#byWho").hidden = !summary;
      root.querySelector("#askAI").hidden = !ai;
      root.querySelector("#askAI").textContent = tagged() ? "Ask AI again" : "Ask AI";
      root.querySelector("#byAI").hidden = !summary && !ai;
    }
    function take(r) {
      if (r.tags) tags = r.tags;
      if (r.suggestions) suggestions = r.suggestions;
      if (r.tag_origins) origins = r.tag_origins;
      V.forget();
      paint();
    }
    async function add(t, words) {
      try { take(await API.addClipTag(clip.id, t)); UI.toast(words, "ok"); }
      catch (e) { UI.toast(e.message, "bad"); }
    }
    root.addEventListener("click", async function (ev) {
      var b = ev.target.closest("button");
      if (!b) return;
      try {
        if (b.hasAttribute("data-accept")) take(await API.acceptSuggestion(clip.id, b.getAttribute("data-accept")));
        else if (b.hasAttribute("data-dismiss")) take(await API.dismissSuggestion(clip.id, b.getAttribute("data-dismiss")));
        else if (b.hasAttribute("data-untag")) {
          var t = b.getAttribute("data-untag");
          b.disabled = true;
          take(await API.removeClipTag(clip.id, t));
          UI.toast(cap(t) + " removed", "", { label: "Undo", run: function () { add(t, cap(t) + " put back"); } });
        } else if (b.id === "tagAdd") { adding = true; paint(); root.querySelector("#newTag").focus(); }
        else if (b.id === "tagCancel") { adding = false; paint(); root.querySelector("#tagAdd").focus(); }
      } catch (e) { b.disabled = false; UI.toast(e.message, "bad"); }
    });
    area.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      var t = root.querySelector("#newTag").value.trim().toLowerCase();
      if (!t) return;
      adding = false;
      if (tags.map(lower).indexOf(t) >= 0) { paint(); UI.toast("This clip already has that tag"); }
      else { await add(t, "Tag added"); if (!root.querySelector("#tagAdd")) paint(); }
    });
    function tagged() { return !!(meta && ((meta.tags || []).length || meta.summary)); }
    /* on: there is an AI to ask. */
    return { load: load, paint: paint, tagged: tagged, offer: function (on) { ai = on; if (!adding) paint(); } };
  }
})();
