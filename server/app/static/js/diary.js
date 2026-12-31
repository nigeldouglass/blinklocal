/* ============================================================
 * diary.js - the wildlife diary: visits by animal.
 * The server does the counting (app/diary/counting.py); this page
 * only draws it. Every chart has its figures as text beside it.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, D = window.DateRange, esc = V.esc, icon = V.icon;

  var KEY = "blink-diary-period", PERIODS = [["7", "7 days"], ["30", "30 days"], ["all", "All"], ["custom", "Custom dates"]];
  function clean(p) {
    p = p && typeof p === "object" ? p : {};
    return { id: PERIODS.some(function (x) { return x[0] === p.id; }) ? p.id : "30", from: D.clean(p.from), to: D.clean(p.to) };
  }
  var period = clean(null);
  try { period = clean(JSON.parse(sessionStorage.getItem(KEY))); } catch (e) { /* no storage */ }
  var MORE = 30;
  var shown = { of: "", visits: MORE, nights: 7 };

  function query(animal) {
    var q = animal ? { animal: animal } : {};
    if (period.id === "7" || period.id === "30") q.days = period.id;
    if (period.id === "custom") { q.start = period.from; q.end = period.to; }
    return q;
  }
  function many(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }
  function name(a) { return a === "unsure" ? "Unsure" : V.cap(a); }
  function hourName(h) { return (h % 12 || 12) + (h % 24 >= 12 ? " PM" : " AM"); }
  function hourSpan(h) { return hourName(h) + " to " + hourName(h + 1); }
  function clipHref(id) { return "#/clip/" + encodeURIComponent(id); }
  function clipLink(id, text) { return '<a href="' + clipHref(id) + '" data-clip="' + esc(id) + '">' + esc(text) + "</a>"; }

  /* From noon, so that a night reads left to right. */
  var FROM_NOON = [];
  for (var h = 12; h < 36; h++) FROM_NOON.push(h % 24);

  function table(caption, heads, rows) {
    return '<details class="dtable"><summary>Show as a table</summary><div class="dscroll" role="region" tabindex="0" aria-label="' + esc(caption) + '"><table class="tt"><caption class="sr">' + esc(caption) + "</caption><thead><tr>" +
      heads.map(function (x) { return '<th scope="col">' + esc(x) + "</th>"; }).join("") + "</tr></thead><tbody>" +
      rows.map(function (r) { return "<tr>" + r.map(function (x, i) { return i ? "<td>" + esc(x) + "</td>" : '<th scope="row">' + esc(x) + "</th>"; }).join("") + "</tr>"; }).join("") +
      "</tbody></table></div></details>";
  }
  function axis() {
    return '<div class="daxis" aria-hidden="true">' + ["12 PM", "6 PM", "12 AM", "6 AM"].map(function (t) { return "<span>" + t + "</span>"; }).join("") + "</div>";
  }
  var ASK = "Tap or point at the chart for a figure.";

  /* Bars across: a name, a bar and its number. */
  function bars(items) {
    var top = Math.max.apply(null, items.map(function (i) { return i.n; }).concat(1));
    return '<ul class="dbars">' + items.map(function (i) {
      var inner = '<span class="dname"><b>' + esc(i.name) + "</b>" + (i.note ? "<small>" + esc(i.note) + "</small>" : "") + '</span><span class="dbar" aria-hidden="true"><i class="' +
        (i.plain ? "plain" : "") + '" style="width:' + i.n / top * 100 + '%"></i></span><span class="dnum">' + i.n + '<span class="sr"> visits</span></span>';
      return "<li>" + (i.href ? '<a href="' + i.href + '">' + inner + icon("fwd") + "</a>" : "<div>" + inner + "</div>") + "</li>";
    }).join("") + "</ul>";
  }
  /* Columns: one per hour or week. */
  function columns(items, label) {
    var top = Math.max.apply(null, items.map(function (i) { return i.n; }).concat(1));
    return '<div class="dcols" role="img" aria-label="' + esc(label) + '">' + items.map(function (i) {
      return '<span data-tip="' + esc(i.tip) + '"><i style="height:' + i.n / top * 100 + '%">' + (i.cap ? "<b>" + i.n + "</b>" : "") + "</i></span>";
    }).join("") + "</div>";
  }

  function busiest(hours) {
    var top = Math.max.apply(null, hours);
    return FROM_NOON.filter(function (x) { return hours[x] === top; });
  }
  function hoursChart(hours) {
    var top = busiest(hours);
    var words = "The busiest hour is " + hourSpan(top[0]) + (top.length === 2 ? ", level with " + hourSpan(top[1]) : "") + ".";
    if (top.length > 2) words = "No hour stands out.";
    return '<p class="muted">' + words + "</p>" + columns(FROM_NOON.map(function (x) {
      return { n: hours[x], tip: hourSpan(x) + ": " + many(hours[x], "visit"), cap: x === top[0] };
    }), "Visits by hour. " + words + " The table below has every hour.") + axis() + '<p class="dread muted" aria-hidden="true">' + ASK + "</p>" +
      table("Visits by hour", ["Hour", "Visits"], FROM_NOON.filter(function (x) { return hours[x]; }).map(function (x) { return [hourSpan(x), hours[x]]; }));
  }
  /* Each animal: picture, cameras, visits, and a strip of 24 hours that is
   * darker for more visits. All strips share one scale. */
  function animalList(d) {
    var top = Math.max.apply(null, d.animals.map(function (a) { return Math.max.apply(null, a.hours); }).concat(1));
    function count(n) { return '<span class="n"><b>' + n + "</b> visit" + (n === 1 ? "" : "s") + "</span>"; }
    return '<div class="anh"><h2>Visits by animal and hour</h2>' + (d.animals.length ? axis() : "") + "</div>" + d.animals.map(function (a) {
      return '<a class="an" href="#/diary/' + encodeURIComponent(a.animal) + '">' + V.clipPicture(a.latest.clip) + '<span class="t"><b>' + esc(name(a.animal)) + "</b><small>" +
        esc(a.cameras.map(function (c) { return c.name + " " + c.visits; }).join(", ")) + "</small></span>" + count(a.visits) +
        '<span class="ls">Last seen ' + esc(V.recent(a.latest.time)) + '</span><span class="dstrip" role="img" aria-label="Busiest ' +
        busiest(a.hours).slice(0, 3).map(hourSpan).join(", ") + '">' + FROM_NOON.map(function (x) {
          var n = a.hours[x];
          return '<span data-tip="' + esc(name(a.animal) + ", " + hourSpan(x) + ": " + many(n, "visit")) + '"><i' + (n ? ' style="opacity:' + (0.3 + 0.7 * n / top).toFixed(2) + '"' : ' class="zero"') + "></i></span>";
        }).join("") + "</span>" + icon("fwd", "go") + "</a>";
    }).join("") + (d.unsure.visits ? '<a class="an uns" href="#/diary/unsure"><span class="t"><b>Unsure</b><small>Not counted in the total</small></span>' + count(d.unsure.visits) + icon("fwd", "go") + "</a>" : "") +
      (d.animals.length ? '<p class="dscale muted"><span aria-hidden="true"><i style="opacity:' + (0.3 + 0.7 / top).toFixed(2) + '"></i>1 visit' + (top > 1 ? "<i></i>" + top + " visits in that hour" : "") +
        '</span><span class="dread" aria-hidden="true"></span></p>' +
        table("Visits by animal and hour", ["Hour"].concat(d.animals.map(function (a) { return name(a.animal); })),
          FROM_NOON.filter(function (x) { return d.animals.some(function (a) { return a.hours[x]; }); }).map(function (x) {
            return [hourName(x)].concat(d.animals.map(function (a) { return a.hours[x]; }));
          })) : "");
  }

  function trend(t) {
    if (!t.enough) {
      return '<p class="muted">Not enough yet to show a trend. It needs at least ' + t.needs_weeks + " full weeks (Monday to Sunday) and " + t.needs_visits +
        " visits, and this period has " + many(t.full_weeks, "full week") + "." + (period.id === "all" ? "" : " A longer period may show one.") + "</p>";
    }
    var w = t.weeks, label = many(w.length, "week") + " of visits, from " + w[0].visits + " in the week of " + D.show(w[0].start) + " to " +
      w[w.length - 1].visits + " in the week of " + D.show(w[w.length - 1].start);
    return columns(w.map(function (x) {
      return { n: x.visits, cap: w.length <= 8, tip: D.show(x.start) + " to " + D.show(x.end) + ": " + many(x.visits, "visit") };
    }), label + ". The table below has every week.").replace('class="dcols"', 'class="dcols weeks"') +
      '<div class="daxis ends' + (w.length <= 5 ? " each" : "") + '" aria-hidden="true">' + (w.length <= 5 ? w : [w[0], w[w.length - 1]]).map(function (x) { return "<span>" + D.show(x.start) + "</span>"; }).join("") + "</div>" +
      '<p class="dread muted" aria-hidden="true">' + ASK + "</p>" +
      '<p class="muted">Full weeks only, by the Monday they start on. A week also looks quiet if a camera was off or clips were deleted before this server listed them.</p>' +
      table("Visits by week", ["Week", "Visits"], w.map(function (x) { return [D.show(x.start) + " to " + D.show(x.end), x.visits]; }));
  }

  function nights(list, one) {
    function visit(v) {
      return clipLink(v.clip, V.clock(v.time)) + (one ? "" : " " + esc(v.animal)) + " at " + esc(v.camera);
    }
    return '<div class="dnights">' + list.slice(0, shown.nights).map(function (n) {
      return '<div class="line"><div><b>Night of ' + D.show(n.night) + "</b><small>" +
        (n.visits === 1 ? "Only visit " + visit(n.first) : "First " + visit(n.first) + "<br>Last " + visit(n.last)) + '</small></div><span class="val">' + many(n.visits, "visit") + "</span></div>";
    }).join("") + "</div>" + (list.length > shown.nights ? '<button class="btn wide gap" data-more="nights">Show more nights</button>' : "");
  }

  function maybe(list) {
    var words = list.filter(function (x) { return x !== "animal" && x !== "rodent"; });
    if (words.length > 1) return words.slice(0, -1).join(", ") + " or " + words[words.length - 1];
    if (words.length) return "tagged " + words[0];
    return list.indexOf("rodent") >= 0 ? "rodent, kind not known" : "animal, kind not known";
  }
  function visitList(d) {
    var html = '<div class="visg">' + d.visit_list.slice(0, shown.visits).map(function (v) {
      var a = v.clips[0], b = v.clips[v.clips.length - 1], from = V.clock(a.time), to = V.clock(b.time);
      return '<div class="dvisit"><a class="kid vis" href="' + clipHref(a.id) + '" data-clip="' + esc(a.id) + '">' + V.clipPicture(a.id) +
        '<span class="t"><b>' + esc(v.camera) + "</b><small>" + D.show(D.key(a.time)) + " · " + from + (to === from ? "" : " to " + to) + "</small>" +
        "<small>" + many(v.clips.length, "clip") + "</small>" +
        (v.maybe.length ? '<span class="pills wrapped"><span class="pill">' + esc(V.cap(maybe(v.maybe))) + "</span></span>" : "") + "</span></a>" +
        (v.clips.length > 1 ? '<details><summary>All ' + v.clips.length + ' clips</summary><div class="dclips">' + v.clips.map(function (c) {
          return '<a class="btn" href="' + clipHref(c.id) + '" data-clip="' + esc(c.id) + '">' + V.clock(c.time) + "</a>";
        }).join("") + "</div></details>" : "") + "</div>";
    }).join("") + "</div>";
    return html + (d.visit_list.length > shown.visits ? '<button class="btn wide gap" data-more="visits">Show older visits</button>' : "");
  }

  function section(title, inner) {
    return '<section><div class="sec"><h2>' + title + "</h2></div>" + inner + "</section>";
  }
  function about(d) {
    return '<section class="dabout"><details class="fold"><summary>How visits are counted</summary><p>Clips of the same animal on the same camera count as one visit when each starts within ' + d.gap_minutes +
      " minutes of the one before. Days run from noon to noon, so a night stays together. An animal seen by two cameras counts at both.</p></details>" +
      '<details class="fold"><summary>How far to trust it</summary><p>The AI names the animals from the pictures and gets some wrong. It often mixes up hedgehogs, rats and mice, and older clips are the least reliable. ' +
      "A clip tagged with several animals counts as unsure. So does one tagged possum or porcupine, which don't live wild in the UK. " +
      "Tags added by a person always win, so correcting a clip's tags corrects the diary.</p></details></section>";
  }

  function overview(d) {
    if (!d.clips) return '<div class="start"><h2>No clips in this period</h2><p>Choose a longer one.</p></div>';
    var html = d.untagged ? '<p class="muted">' + many(d.untagged, "clip") + (d.untagged === 1 ? " has" : " have") + " no tags yet, so the diary leaves " + (d.untagged === 1 ? "it" : "them") + " out.</p>" : "";
    if (!d.animals.length && !d.unsure.visits) return html + '<div class="start"><h2>No animals seen</h2><p>None of the ' + many(d.clips, "clip") + " in this period has an animal in its tags.</p></div>" + about(d);
    html = '<p class="dtotal"><b>' + many(d.visits, "visit") + "</b> by " + (d.animals.length === 1 ? "one kind of animal" : d.animals.length + " kinds of animal") + "</p>" + html +
      '<section class="ans">' + animalList(d) + "</section>";
    if (!d.visits) return html + about(d);
    return html + '<div class="dtwo">' + section("Where they were seen", bars(d.cameras.map(function (c) {
      var who = d.animals.map(function (a) {
        var x = a.cameras.filter(function (y) { return y.name === c.name; })[0];
        return x ? name(a.animal) + " " + x.visits : "";
      }).filter(Boolean).join(", ");
      return { name: c.name, n: c.visits, note: who };
    }))) + section("Visits by week", trend(d.trend)) + "</div>" +
      '<div class="dtwo">' + section("First and last visit each night", nights(d.nights)) + about(d) + "</div>";
  }
  function detail(d) {
    var unsure = d.animal === "unsure", me = d.animals.filter(function (a) { return a.animal === d.animal; })[0];
    var days = period.id === "7" || period.id === "30" ? " in " + period.id + " days" : "";
    var html = '<a class="linkb dback" href="#/diary">' + icon("back") + "All animals</a>" +
      '<div class="anhd' + (me ? "" : " bare") + '">' + (me ? V.clipPicture(me.latest.clip) : "") + "<div><h2>" + esc(name(d.animal)) + "</h2><p><b>" + many(d.visits, "visit") + "</b>" + days + "</p>" +
      (me ? '<p class="muted">Last seen ' + esc(V.recent(me.latest.time)) + ", at " + esc(me.latest.camera) + "</p>" : "") + "</div></div>" +
      (unsure ? '<p class="muted gap">The tags on these clips disagree, only say "animal" or "rodent", or name one that doesn\'t live here. Open one and correct its tags to move it to the right animal.</p>' : "");
    if (!d.visits) return html + '<p class="muted gap">No visits in this period.</p>' + about(d);
    if (!unsure) {
      html += '<div class="dtwo">' + section("Where they were seen", bars(d.cameras.map(function (c) { return { name: c.name, n: c.visits, note: "Last there " + V.recent(c.last) }; }))) +
        section("When they come", hoursChart(d.hours)) + "</div>";
    }
    return html + section("Every visit", visitList(d)) + (unsure ? about(d) :
      '<div class="dtwo">' + section("First and last visit each night", nights(d.nights, true)) + section("Visits by week", trend(d.trend)) + "</div>" + about(d));
  }

  V.diary = async function (root, animal) {
    if (shown.of !== (animal || "")) shown = { of: animal || "", visits: MORE, nights: 7 };
    V.back = { href: "#/diary" + (animal ? "/" + encodeURIComponent(animal) : ""), label: "Diary" };
    root.innerHTML = '<div class="head"><h1>Library</h1></div>' + V.librarySwitch("diary") +
      '<h2 class="sr">Wildlife diary</h2><div class="seg diaryseg" role="group" aria-label="Period">' + PERIODS.map(function (p) {
        return '<button data-period="' + p[0] + '" aria-pressed="' + (p[0] === period.id) + '">' + p[1] + "</button>";
      }).join("") + '</div><div class="panel" id="dRange" hidden>' + D.fields("dDate") + "</div>" +
      '<p class="muted dperiod" id="dPeriod" role="status">Counting visits…</p><div id="dBody"></div>';
    var $ = function (s) { return root.querySelector(s); };
    var data = null, turn = 0, drawDates = null;

    function paint() {
      $("#dBody").innerHTML = animal ? detail(data) : overview(data);
    }
    async function load() {
      var my = ++turn;
      $("#dBody").style.opacity = data ? ".55" : "";
      var got;
      try { got = await API.diary(query(animal)); }
      catch (e) {
        if (!data || e.offline || e.status === 401) throw e;
        if (my === turn) { $("#dBody").style.opacity = ""; UI.toast("The diary could not be counted: " + e.message, "bad"); }
        return;
      }
      if (my !== turn || !root.isConnected) return;
      data = got;
      $("#dBody").style.opacity = "";
      var p = data.period;
      $("#dPeriod").textContent = D.label({ from: p.start, to: p.end }) + ", noon to noon";
      if (!drawDates) drawDates = D.bind(root, {
        id: "dDate", min: data.first_night, max: data.tonight, note: "Counted from noon on the first day to noon after the last.",
        get: function () { return period; },
        set: function (from, to) { period.from = from; period.to = to; save(); reload(); }
      });
      dates();
      paint();
    }
    function reload() { load().catch(function (e) { UI.toast(e.message, "bad"); $("#dBody").style.opacity = ""; }); }
    function dates() {
      $("#dRange").hidden = period.id !== "custom";
      if (!$("#dRange").contains(document.activeElement)) drawDates();
    }
    function save() { try { sessionStorage.setItem(KEY, JSON.stringify(period)); } catch (e) {} }

    root.addEventListener("click", function (ev) {
      var p = ev.target.closest("[data-period]"), more = ev.target.closest("[data-more]");
      if (p) {
        period.id = p.getAttribute("data-period");
        shown.visits = MORE;
        shown.nights = 7;
        root.querySelectorAll("[data-period]").forEach(function (b) { b.setAttribute("aria-pressed", String(b === p)); });
        save();
        reload();
      } else if (more) {
        var what = more.getAttribute("data-more"), box = what === "nights" ? ".dnights > .line" : ".dvisit", n = root.querySelectorAll(box).length;
        shown[what] += what === "nights" ? 14 : MORE;
        paint();
        var next = root.querySelectorAll(box)[n];
        next = next && next.querySelector("a");
        if (next) next.focus({ preventScroll: true });
      } else if (ev.target.closest("[data-clip]")) {
        /* Newer and older on the clip page stay with this animal. */
        V.sequence = !data.visit_list ? null : [].concat.apply([], data.visit_list.map(function (v) {
          return v.clips.slice().reverse().map(function (c) { return c.id; });
        }));
      } else read(ev);
    });
    /* A figure for whatever part of a chart is under the finger. */
    function read(ev) {
      var t = ev.target.closest("[data-tip]");
      if (!t) return;
      root.querySelectorAll("[data-tip].on").forEach(function (x) { x.classList.remove("on"); });
      t.classList.add("on");
      t.closest("section").querySelector(".dread").textContent = t.getAttribute("data-tip");
    }
    root.addEventListener("pointerover", read);
    await load();
  };
})();
