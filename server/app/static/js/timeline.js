/* ============================================================
 * timeline.js - the timeline above the Library's list of clips.
 * It shows the same clips as the list, after every filter: one line per
 * camera and a mark per clip. About four days fit across to begin with.
 * Pinching, Ctrl or Cmd with the wheel, the + and - keys and the two
 * buttons zoom. The rest is reached by swiping, with the arrows, or by
 * pressing or dragging the thin bar underneath.
 * Tapping shows the nearest clip.
 * Dragging with a mouse, or by the upright line, looks through them.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, D = window.DateRange, esc = V.esc, icon = V.icon;

  V.PATHS.person = '<circle cx="12" cy="7.500" r="3.500"/><path d="M5 20c0-4 3-6.500 7-6.500s7 2.500 7 6.500"/>';
  V.PATHS.parcel = '<path d="M4 8l8-4 8 4v8l-8 4-8-4zM4 8l8 4 8-4M12 12v8"/>';

  V.PATHS.zoomin = '<path d="M5 12h14M12 5v14"/>';
  V.PATHS.zoomout = '<path d="M5 12h14"/>';

  var KINDS = [
    { id: "paw", label: "Animal" },
    { id: "person", label: "Person", words: ["person", "people", "man", "woman", "child", "baby"] },
    { id: "parcel", label: "Parcel", words: ["package", "delivery"] },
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

  /* The days shown: the chosen dates, or from the oldest clip to today. */
  function daysOf(clips, range) {
    var first = clips.length ? D.key(clips[0].timestamp) : "", last = clips.length ? D.key(clips[clips.length - 1].timestamp) : "";
    if (!range && last && last < D.today()) last = D.today();
    return { from: range && range.from || first, to: range && range.to || last };
  }

  var LANE = 9, SPAN = 4, WIDE = 250;   /* days across, and drawing units in a day */
  var ZOOMS = [1 / 8, 1 / 4, 1 / 2, 1, 2, 4, 7, 14, 28, 56, 112, 224];   /* days across, for the buttons */
  var STEPS = [1 / 24, 1 / 8, 1 / 4, 1 / 2, 1, 2, 4, 7, 14, 28, 56, 112];   /* days between two labels */
  var LONGEST = 120000;   /* pixels: a longer track is slow to draw */
  var DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

  /* o: {place: {at, back, across}, day(key or "")}. Returns {draw(found, others,
   * range)}: found is what the list shows, newest first; others is the
   * same without the day filter, for stepping to the days either side.
   * place.back is how many days before the end the view stops, and
   * place.across how many days fit, once somebody has zoomed. */
  V.timeStrip = function (el, o) {
    var clips = [], days = null, others = [], from = 0, to = 1, total = 1, frame = 0, wantX = null;
    var $ = function (s) { return el.querySelector(s); };

    function one() { return days.from === days.to; }
    function span() { return Math.min(total, Math.max(least(), o.place.across || SPAN)); }
    function across() { return scroller() && scroller().clientWidth || 358; }
    function least() { return Math.min(total, Math.max(ZOOMS[0], total * across() / LONGEST)); }
    function at(c) { return (new Date(c.timestamp).getTime() - from) / (to - from); }
    function short(key) { return D.show(key).replace(/ \d\d$/, ""); }

    function lanes() {
      var names = clips.map(camera).filter(function (n, i, a) { return a.indexOf(n) === i; }).sort();
      var paths = {}, high = names.length * LANE, wide = one() ? 1000 : total * WIDE;
      clips.forEach(function (c) {
        var k = kindOf(c), y = names.indexOf(camera(c)) * LANE + 1;
        paths[k] = (paths[k] || "") + "M" + (at(c) * wide).toFixed(1) + " " + y + "v" + (LANE - 2);
      });
      return '<svg viewBox="0 0 ' + wide + " " + high + '" preserveAspectRatio="none" style="height:' + high + 'px" aria-hidden="true">' +
        names.map(function (n, i) { return '<path class="lane" d="M0 ' + (i * LANE + LANE / 2) + "H" + wide + '"/>'; }).join("") +
        KINDS.slice().reverse().map(function (k) { return paths[k.id] ? '<path class="' + k.id + '" d="' + paths[k.id] + '"/>' : ""; }).join("") + "</svg>";
    }
    function axis() {
      var marks = [], step = STEPS.filter(function (s) { return span() / s <= across() / 78; })[0] || 224;
      for (var i = 0; i * step < total; i++) {
        var day = i * step, hour = Math.round(day % 1 * 24);
        marks.push([day / total, hour || one() ? hourName(hour) : short(D.add(days.from, Math.floor(day)))]);
      }
      return marks.map(function (m) { return '<span style="left:' + m[0] * 100 + '%">' + m[1] + "</span>"; }).join("");
    }
    /* The nearest day either side that has clips. */
    function beside(way) {
      var keys = others.map(function (c) { return D.key(c.timestamp); }).filter(function (k) { return way < 0 ? k < days.from : k > days.to; }).sort();
      return (way < 0 ? keys[keys.length - 1] : keys[0]) || "";
    }
    function arrow(way, attrs, label) {
      return '<button class="btn ic flat" ' + attrs + ' aria-label="' + label + '" title="' + label + '">' + icon(way < 0 ? "back" : "fwd") + "</button>";
    }
    function zoomer(way, sign, label) {
      return '<button class="btn ic flat" data-zoom="' + way + '" aria-label="' + label + '" title="' + label + '">' + icon(sign) + "</button>";
    }
    function stepper(way) {
      if (!one()) return arrow(way, 'data-move="' + way + '"', way < 0 ? "Earlier" : "Later");
      var key = beside(way);
      return arrow(way, 'data-day="' + key + '"' + (key ? "" : " disabled"), (way < 0 ? "Earlier day" : "Later day") + (key ? ", " + D.show(key) : ""));
    }
    function dayTitle() {
      var today = D.today(), date = DAYS[D.parse(days.from).getDay()] + " " + D.show(days.from);
      return days.from === today ? "Today, " + date : days.from === D.add(today, -1) ? "Yesterday, " + date : date;
    }

    /* ---- the part in view ---- */

    function scroller() { return $(".stripscroll"); }
    /* The first day in view, in days from the start. */
    function first() { var s = scroller(); return s.scrollWidth > s.clientWidth ? s.scrollLeft / s.scrollWidth * total : 0; }
    function show(day, smooth) {
      var s = scroller();
      s.scrollTo({ left: Math.max(0, Math.min(total - span(), day)) / total * s.scrollWidth,
        behavior: smooth && !window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "smooth" : "instant" });
    }
    /* The dates, the arrows and the thin bar follow the view. */
    function moved() {
      /* A page that has closed measures 0 and must not note its place. */
      if (!scroller() || !el.isConnected) return;
      /* How far along, from 0 to 1. The bar stays inside its line even at
       * its narrowest, so dragging it to either end reaches the end. */
      var bar = $(".stripall i"), spare = total - span(), along = spare > 1e-6 ? Math.min(1, first() / spare) : 0;
      bar.style.width = span() / total * 100 + "%";
      bar.style.left = along * 100 + "%";
      bar.style.transform = "translateX(" + -along * 100 + "%)";
      bar.parentNode.classList.toggle("moves", spare > 1e-6);
      if (one()) return;
      var f = first(), a = Math.min(total - 1, Math.round(f)), b = Math.min(total - 1, Math.max(a, Math.round(f + span()) - 1));
      /* Close in, every day that shows counts, not only whole ones. */
      if (span() < 2) { a = Math.min(total - 1, Math.floor(f + 0.05)); b = Math.max(a, Math.min(total - 1, Math.ceil(f + span() - 0.05) - 1)); }
      var x = D.show(D.add(days.from, a)), y = D.show(D.add(days.from, b)), sameMonth = x.slice(x.indexOf(" ")) === y.slice(y.indexOf(" "));
      o.place.back = total - span() - f;
      $(".striphead h2").textContent = a === b ? x : (sameMonth ? x.split(" ")[0] : short(D.add(days.from, a))) + " to " + y;
      if (span() < 1) $(".striphead h2").textContent = short(D.add(days.from, a)) + ", " + hourName(Math.round((f - a) * 24) % 24) + " to " + hourName(Math.round((f - a + span()) * 24) % 24);
      $('[data-move="-1"]').disabled = f < 0.05;
      $('[data-move="1"]').disabled = f > total - span() - 0.05;
    }
    /* Fit n days across. The moment x pixels into the view stays there. */
    function zoom(n, x) {
      var s = scroller(), day = first() + x / across() * span();
      o.place.across = Math.max(least(), Math.min(total, n));
      fit();
      s.scrollLeft = (day - x / across() * span()) / total * s.scrollWidth;
      moved();
    }
    function fit() {
      $(".striptrack").style.width = total / span() * 100 + "%";
      $(".stripaxis").innerHTML = axis();
      $("[data-zoom='-1']").disabled = span() <= least() + 1e-6;
      $("[data-zoom='1']").disabled = span() >= total - 1e-6;
    }
    /* One step in (-1) or out (1), around the line when it is in view. */
    function step(way) {
      var n = span(), c = clips[now()], x = c ? (at(c) * total - first()) / n : -1;
      var next = ZOOMS.filter(function (z) { return way < 0 ? z < n * 0.98 : z > n * 1.02; });
      zoom((way < 0 ? next[next.length - 1] : next[0]) || (way < 0 ? 0 : total), (x >= 0 && x <= 1 ? x : 0.5) * across());
      n = span();
      $("[data-zoomed]").textContent = "Showing " + (n < 1 ? Math.round(n * 24) + " hours" : Math.round(n) === 1 ? "1 day" : Math.round(n) + " days");
    }

    /* Show clip i under the line. */
    function pick(i, look) {
      var c = clips[i], track = $(".striptrack"), box = $(".strippick");
      if (!c) return;
      var same = o.place.at === String(c.id) && box.firstElementChild;
      o.place.at = String(c.id);
      $(".stripline").style.left = at(c) * 100 + "%";
      $(".stripline").hidden = false;
      track.setAttribute("aria-valuenow", i + 1);
      track.setAttribute("aria-valuetext", camera(c) + ", " + (one() ? "" : D.show(D.key(c.timestamp)) + ", ") + V.clock(c.timestamp) + ", " +
        (V.cap(V.subjectOf(c)) || "nothing spotted") + ". Clip " + (i + 1) + " of " + clips.length);
      if (look) {
        var day = at(c) * total, f = first();
        if (day < f || day > f + span()) show(day - span() / 2);
      }
      if (same) return;
      box.innerHTML = V.clipCard(c) + (one() ? "" : '<button class="linkb" data-day="' + D.key(c.timestamp) + '">Show only ' + D.show(D.key(c.timestamp)) + "</button>");
      box.querySelectorAll("img").forEach(function (m) { m.loading = "eager"; });
    }
    /* Until somebody moves it, the line stands at the present moment. */
    function lineToday() {
      var x = (Date.now() - from) / (to - from);
      $(".stripline").style.left = x * 100 + "%";
      $(".stripline").hidden = x < 0 || x > 1;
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
      /* A finger on the track swipes it, unless it is on the line. */
      track.addEventListener("pointerdown", function (ev) {
        if (ev.button || (ev.pointerType === "touch" && !ev.target.closest(".stripline"))) return;
        held = true;
        try { track.setPointerCapture(ev.pointerId); } catch (e) { /* the pointer has gone */ }
        move(ev);
      });
      track.addEventListener("pointermove", function (ev) { if (held) move(ev); });
      ["pointerup", "pointercancel"].forEach(function (n) { track.addEventListener(n, function () { held = false; }); });
      track.addEventListener("click", move);
      track.addEventListener("keydown", function (ev) {
        if (!ev.ctrlKey && !ev.metaKey && /^[-+=_]$/.test(ev.key)) { ev.preventDefault(); step(/[-_]/.test(ev.key) ? 1 : -1); return; }
        var i = now(), to = { ArrowLeft: i - 1, ArrowDown: i - 1, ArrowRight: i + 1, ArrowUp: i + 1, PageDown: i - 10, PageUp: i + 10,
          Home: 0, End: clips.length - 1 }[ev.key];
        if (to === undefined) return;
        ev.preventDefault();
        if (i < 0) to = clips.length - 1;       /* start from the newest */
        pick(Math.max(0, Math.min(clips.length - 1, to)), true);
      });
      scroller().addEventListener("scroll", moved, { passive: true });
      bindZoom(scroller(), function () { held = false; });
    }

    /* The thin bar: drag it, or press beside it to bring it there. */
    function bindBar(line) {
      var bar = line.firstElementChild, grip = null, finger = null;
      function move(ev) {
        var room = line.clientWidth - bar.offsetWidth;
        if (room > 0) show((ev.clientX - line.getBoundingClientRect().left - grip) / room * (total - span()));
      }
      line.addEventListener("pointerdown", function (ev) {
        if (ev.button || finger !== null) return;
        var r = bar.getBoundingClientRect(), x = ev.clientX - r.left;
        finger = ev.pointerId;
        grip = x >= 0 && x <= r.width ? x : r.width / 2;
        try { line.setPointerCapture(finger); } catch (e) { /* the pointer has gone */ }
        line.classList.add("held");
        move(ev);
      });
      line.addEventListener("pointermove", function (ev) { if (ev.pointerId === finger) move(ev); });
      ["pointerup", "pointercancel", "lostpointercapture"].forEach(function (n) {
        line.addEventListener(n, function (ev) {
          if (ev.pointerId !== finger) return;
          finger = null;
          line.classList.remove("held");
        });
      });
    }

    function bindZoom(s, letGo) {
      var two = null, was = 0;
      function inView(x) { return Math.max(0, Math.min(across(), x - s.getBoundingClientRect().left)); }
      /* Two fingers: how far apart they are, and the middle. */
      function fingers(ev) {
        var a = ev.touches[0], b = ev.touches[1];
        return { gap: Math.max(24, Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY)), x: inView((a.clientX + b.clientX) / 2) };
      }
      s.addEventListener("touchstart", function (ev) {
        if (ev.touches.length !== 2) { two = null; return; }
        if (ev.cancelable) ev.preventDefault();
        letGo();
        two = fingers(ev);
      }, { passive: false });
      s.addEventListener("touchmove", function (ev) {
        if (!two || ev.touches.length !== 2) return;
        if (ev.cancelable) ev.preventDefault();
        var f = fingers(ev);
        s.scrollLeft += two.x - f.x;        /* the middle can move too */
        zoom(span() * two.gap / f.gap, f.x);
        two = f;
      }, { passive: false });
      ["touchend", "touchcancel"].forEach(function (n) { s.addEventListener(n, function () { two = null; }); });
      /* A trackpad pinch arrives as the wheel with Ctrl held. */
      s.addEventListener("wheel", function (ev) {
        if (!ev.ctrlKey && !ev.metaKey) return;
        ev.preventDefault();
        var by = (ev.deltaY || ev.deltaX) * (ev.deltaMode ? 20 : 1);
        zoom(span() * Math.exp(Math.max(-30, Math.min(30, by)) * 0.01), inView(ev.clientX));
      }, { passive: false });
      /* Safari on a Mac has its own events for it. */
      s.addEventListener("gesturestart", function (ev) { ev.preventDefault(); was = 1; });
      s.addEventListener("gesturechange", function (ev) {
        ev.preventDefault();
        if (!two && !("ontouchend" in document)) zoom(span() * was / ev.scale, inView(ev.clientX));
        was = ev.scale;
      });
    }
    /* Keep the same days in view when the page changes width. */
    if (window.ResizeObserver) new ResizeObserver(function () {
      if (el.hidden || !scroller() || !el.isConnected) return;
      fit();
      if (!one()) show(total - span() - (o.place.back || 0));
      moved();
    }).observe(el);

    el.addEventListener("click", function (ev) {
      var b = ev.target.closest("[data-day],[data-move],[data-one],[data-zoom]");
      if (!b) return;
      if (b.hasAttribute("data-zoom")) { step(+b.getAttribute("data-zoom")); return; }
      if (b.hasAttribute("data-move")) { show((span() < 1 ? first() : Math.round(first())) + b.getAttribute("data-move") * span(), true); return; }
      o.place.across = 0;       /* a day, or all of them, starts unzoomed */
      if (b.hasAttribute("data-one")) {
        /* The clip under the line if it is in view, or the newest that is. */
        var f = first() / total, end = f + span() / total, before = clips.filter(function (c) { return at(c) <= end; });
        var c = clips[now()];
        if (!c || at(c) < f || at(c) > end) c = before[before.length - 1] || clips[0];
        o.day(D.key(c.timestamp));
      } else o.day(b.getAttribute("data-day"));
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
        total = Math.round((to - from) / 864e5);
        var seen = clips.map(kindOf), many = !one();
        el.innerHTML = '<div class="striphead">' + stepper(-1) + "<h2>" + (many ? "" : esc(dayTitle())) + "</h2>" + stepper(1) +
          (many ? '<button class="linkb" data-one>One day</button>' : '<button class="linkb" data-day="">All days</button>') + "</div>" +
          (clips.length ? '<div class="stripscroll"><div class="striptrack" role="slider" tabindex="0" aria-label="Timeline" aria-orientation="horizontal" aria-valuemin="1" aria-valuemax="' +
              clips.length + '" aria-valuenow="1" aria-valuetext="No clip chosen">' + lanes() + '<i class="stripline" hidden></i><div class="stripaxis" aria-hidden="true"></div></div></div>' +
            '<div class="stripall"><small aria-hidden="true">' + (many ? short(days.from) : "12 AM") + '</small><span aria-hidden="true"><i></i></span><small aria-hidden="true">' +
              (!many ? "12 AM" : days.to === D.today() ? "Today" : short(days.to)) + "</small>" + zoomer(1, "zoomout", "Zoom out") + zoomer(-1, "zoomin", "Zoom in") + '<b class="sr" role="status" data-zoomed></b></div>' +
            '<p class="striphint muted">' + KINDS.filter(function (k) { return seen.indexOf(k.id) >= 0; }).map(function (k) {
              return '<span class="stripkey ' + k.id + '">' + k.label + "</span>";
            }).join("") + '</p><div class="strippick"></div>' : '<p class="muted striphint">No clips on this day.</p>');
        if (!clips.length) return;
        bind($(".striptrack"));
        bindBar($(".stripall span"));
        fit();
        if (many) show(total - span() - (o.place.back || 0));
        moved();
        if (now() >= 0) pick(now());
        else if (!o.place.at) lineToday();
      }
    };
  };
})();
