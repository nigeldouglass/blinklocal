/* ============================================================
 * timeline.js - the timeline above the Library's list of clips.
 * It shows the same clips as the list, after every filter: one line per
 * camera and a mark per clip. Dragging along it shows the nearest clip
 * straight away, while the finger is still down.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, D = window.DateRange, esc = V.esc, icon = V.icon;

  V.PATHS.person = '<circle cx="12" cy="7.500" r="3.500"/><path d="M5 20c0-4 3-6.500 7-6.500s7 2.500 7 6.500"/>';
  V.PATHS.parcel = '<path d="M4 8l8-4 8 4v8l-8 4-8-4zM4 8l8 4 8-4M12 12v8"/>';

  var KINDS = [
    { id: "person", label: "Person", words: ["person", "people", "man", "woman", "child", "baby"] },
    { id: "parcel", label: "Parcel", words: ["package", "delivery"] },
    { id: "paw", label: "Animal" },
    { id: "blank", label: "Nothing spotted" }
  ];
  function kindOf(c) {
    var s = V.subjectOf(c);
    if (!s) return "blank";
    var k = KINDS.filter(function (x) { return x.words && x.words.indexOf(s) >= 0; })[0];
    return k ? k.id : "paw";
  }
  function camera(c) { return String(c.camera || "").trim() || "Unknown camera"; }
  function many(n) { return n + (n === 1 ? " clip" : " clips"); }
  function hourName(h) { return (h % 12 || 12) + (h % 24 >= 12 ? " PM" : " AM"); }
  V.clipPicture = function (id) {
    return '<span class="th ph"><img src="' + esc(API.clipThumbUrl(id)) + '" alt="" loading="lazy" onerror="window.__thumbFail(this)"></span>';
  };

  /* Midnight at the start of a day, in local time. */
  function start(key) { var d = D.parse(key); d.setHours(0, 0, 0, 0); return d.getTime(); }

  /* The days a set of clips covers: the chosen dates, or the clips' own. */
  function daysOf(clips, range) {
    var first = clips.length ? D.key(clips[0].timestamp) : "", last = clips.length ? D.key(clips[clips.length - 1].timestamp) : "";
    return { from: range && range.from || first, to: range && range.to || last };
  }

  var LANE = 9;

  /* o: {place: {at}, day(key or "")}. Returns {draw(found, others, range)}:
   * found is what the list shows, newest first; others is the same without
   * the day filter, for stepping to the days either side. */
  V.timeStrip = function (el, o) {
    var clips = [], days = null, others = [], from = 0, to = 1, frame = 0, wantX = null;
    var $ = function (s) { return el.querySelector(s); };

    function one() { return days.from === days.to; }
    function at(c) { return (new Date(c.timestamp).getTime() - from) / (to - from); }

    function lanes() {
      var names = clips.map(camera).filter(function (n, i, a) { return a.indexOf(n) === i; }).sort();
      var paths = {}, high = names.length * LANE;
      clips.forEach(function (c) {
        var k = kindOf(c), y = names.indexOf(camera(c)) * LANE + 1;
        paths[k] = (paths[k] || "") + "M" + (at(c) * 1000).toFixed(1) + " " + y + "v" + (LANE - 2);
      });
      return '<svg viewBox="0 0 1000 ' + high + '" preserveAspectRatio="none" style="height:' + high + 'px" aria-hidden="true">' +
        names.map(function (n, i) { return '<path class="lane" d="M0 ' + (i * LANE + LANE / 2) + 'H1000"/>'; }).join("") +
        KINDS.slice().reverse().map(function (k) { return paths[k.id] ? '<path class="' + k.id + '" d="' + paths[k.id] + '"/>' : ""; }).join("") + "</svg>";
    }
    function axis() {
      var marks = [];
      if (one()) marks = [0, 6, 12, 18].map(function (h) { return [h / 24, hourName(h)]; });
      else {
        var n = Math.round((to - from) / 864e5), step = Math.ceil(n / 4);
        for (var i = 0; i < n; i += step) marks.push([i / n, D.show(D.add(days.from, i)).replace(/ \d\d$/, "")]);
      }
      return marks.map(function (m) { return '<span style="left:' + m[0] * 100 + '%">' + m[1] + "</span>"; }).join("");
    }
    /* The nearest day either side that has clips. */
    function beside(way) {
      var keys = others.map(function (c) { return D.key(c.timestamp); }).filter(function (k) { return way < 0 ? k < days.from : k > days.to; }).sort();
      return (way < 0 ? keys[keys.length - 1] : keys[0]) || "";
    }
    function stepper(way) {
      var key = beside(way), word = way < 0 ? "Earlier day" : "Later day";
      return '<button class="btn ic" data-day="' + key + '"' + (key ? "" : " disabled") + ' aria-label="' + word + (key ? ", " + D.show(key) : "") + '">' +
        icon(way < 0 ? "back" : "fwd") + "</button>";
    }
    /* The heading, and what goes in small under it with the count. */
    function title() {
      if (!one()) return [D.label(days), ""];
      var today = D.today(), date = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][D.parse(days.from).getDay()] + " " + D.show(days.from);
      var near = days.from === today ? "Today" : days.from === D.add(today, -1) ? "Yesterday" : "";
      return near ? [near, date + " · "] : [date, ""];
    }

    /* Show clip i under the line. */
    function pick(i) {
      var c = clips[i], track = $(".striptrack"), box = $(".strippick");
      if (!c) return;
      var same = o.place.at === String(c.id) && box.firstElementChild;
      o.place.at = String(c.id);
      $(".stripline").style.left = at(c) * 100 + "%";
      $(".stripline").hidden = false;
      track.setAttribute("aria-valuenow", i + 1);
      track.setAttribute("aria-valuetext", camera(c) + ", " + (one() ? "" : D.show(D.key(c.timestamp)) + ", ") + V.clock(c.timestamp) + ", " +
        (V.cap(V.subjectOf(c)) || "nothing spotted") + ". Clip " + (i + 1) + " of " + clips.length);
      if (same) return;
      box.innerHTML = V.clipCard(c) + (one() ? "" : '<button class="linkb" data-day="' + D.key(c.timestamp) + '">Show only ' + D.show(D.key(c.timestamp)) + "</button>");
      box.querySelectorAll("img").forEach(function (m) { m.loading = "eager"; });
      $(".striphint").hidden = true;
    }
    function nearest(x) {
      var best = 0, gap = 2;
      clips.forEach(function (c, i) { var g = Math.abs(at(c) - x); if (g < gap) { gap = g; best = i; } });
      return best;
    }
    function now() { return clips.findIndex(function (c) { return String(c.id) === o.place.at; }); }

    function bind(track) {
      var held = false;
      function move(ev) {
        var r = track.getBoundingClientRect();
        wantX = Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width));
        if (!frame) frame = requestAnimationFrame(function () { frame = 0; if (track.isConnected) pick(nearest(wantX)); });
      }
      track.addEventListener("pointerdown", function (ev) {
        if (ev.button) return;
        held = true;
        try { track.setPointerCapture(ev.pointerId); } catch (e) { /* the pointer has gone */ }
        move(ev);
      });
      track.addEventListener("pointermove", function (ev) { if (held) move(ev); });
      ["pointerup", "pointercancel"].forEach(function (n) { track.addEventListener(n, function () { held = false; }); });
      track.addEventListener("keydown", function (ev) {
        var i = now(), to = { ArrowLeft: i - 1, ArrowDown: i - 1, ArrowRight: i + 1, ArrowUp: i + 1, PageDown: i - 10, PageUp: i + 10,
          Home: 0, End: clips.length - 1 }[ev.key];
        if (to === undefined) return;
        ev.preventDefault();
        pick(Math.max(0, Math.min(clips.length - 1, to)));
      });
    }

    el.addEventListener("click", function (ev) {
      var b = ev.target.closest("[data-day]");
      if (!b) return;
      o.day(b.getAttribute("data-day"));
      var next = $(".striptrack") || $("button");
      if (next) next.focus({ preventScroll: true });
    });

    return {
      draw: function (found, rest, range) {
        clips = found.filter(function (c) { return D.key(c.timestamp); }).reverse();
        others = rest;
        days = daysOf(clips, range);
        el.hidden = !days.from || !days.to || (!clips.length && !one());
        if (el.hidden) { el.innerHTML = ""; return; }
        from = start(days.from);
        to = start(D.add(days.to, 1));
        var seen = clips.map(kindOf);
        el.innerHTML = '<div class="striphead">' + (one() ? stepper(-1) : "") + "<h2>" + esc(title()[0]) + "<small>" + esc(title()[1]) + many(clips.length) + "</small></h2>" +
          (one() ? stepper(1) + '<button class="btn" data-day="">All days</button>'
            : '<button class="btn" data-day="' + D.key(clips[clips.length - 1].timestamp) + '">One day</button>') + "</div>" +
          (clips.length ? '<div class="striptrack" role="slider" tabindex="0" aria-label="Timeline" aria-orientation="horizontal" aria-valuemin="1" aria-valuemax="' +
              clips.length + '" aria-valuenow="1" aria-valuetext="No clip chosen">' + lanes() + '<i class="stripline" hidden></i><div class="stripaxis" aria-hidden="true">' + axis() + "</div></div>" +
            '<p class="striphint muted"><span>Drag along the line to look through the clips.</span>' + KINDS.filter(function (k) { return seen.indexOf(k.id) >= 0; }).map(function (k) {
              return '<span class="stripkey ' + k.id + '">' + k.label + "</span>";
            }).join("") + '</p><div class="strippick"></div>' : '<p class="muted striphint">No clips on this day.</p>');
        if (!clips.length) return;
        bind($(".striptrack"));
        if (now() >= 0) pick(now());
      }
    };
  };
})();
