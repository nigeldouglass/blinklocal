/* ============================================================
 * health.js - System health, a page under Settings.
 * The server decides what is a problem and how to say it; this file
 * lays it out and draws the plots.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, S = window.Settings, P = S.parts, esc = V.esc, icon = V.icon;
  V.PATHS.pulse = '<path d="M3 12.500h4l2.500-6 4.500 11 2.500-5H21"/>';

  var MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var GB = 1073741824;

  function cap(t) { return t ? t.charAt(0).toUpperCase() + t.slice(1) : ""; }
  function when(iso) { return iso ? cap(V.recent(iso)) : ""; }
  function date(iso) { return shortDay(new Date(iso)); }
  function shortDay(d) { return d.getDate() + " " + MON[d.getMonth()] + " " + String(d.getFullYear()).slice(-2); }
  function size(n) { return n >= 10 * GB ? Math.round(n / GB) + " GB" : n >= GB ? (n / GB).toFixed(1) + " GB" : Math.round(n / 1048576) + " MB"; }
  function count(n) { return n.toLocaleString("en-GB"); }
  function val(text, dot) {
    return '<span class="val">' + (dot === undefined ? "" : '<i class="dot ' + dot + '"></i> ') + esc(text) + "</span>";
  }
  function bar(label, pct, kind) {
    return '<div class="bar' + (kind ? " " + kind : "") + '" role="progressbar" aria-label="' + esc(label) + '" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + pct + '"><i style="width:' + pct + '%"></i></div>';
  }
  function group(title, html) { return html ? '<h3 class="sgrp">' + title + "</h3>" + html : ""; }
  function stale(h) { return h.problems.some(function (p) { return p.kind === "blink"; }); }
  function onOff(v, yes, no) { return v === true ? val(yes, "") : v === false ? val(no, "b") : val("Not known", "off"); }

  /* Below nought is dBm, 1 to 5 is bars. */
  function signal(v) {
    if (v == null) return null;
    if (v > 0) return Math.round(v) + " of 5 bars";
    return (v >= -55 ? "Strong" : v >= -67 ? "Good" : v >= -75 ? "Fair" : "Weak") + " (" + Math.round(v) + " dBm)";
  }
  function degrees(v) { return (Math.round(v * 10) / 10 + "\u00a0°C").replace("-", "−"); }
  function volts(v) { return v.toFixed(2) + "\u00a0V"; }

  /* ------------------------------------------------------- the page */

  function overall(h) {
    var n = h.problems.length, small = "Checked " + V.recent(h.checked_at) + ".";
    if (n) return ["w", n === 1 ? "1 thing needs attention" : n + " things need attention", small];
    if (h.checking) return ["", "Checking now", "The first check finishes within a minute of the server starting. Open this page again then."];
    if (h.unknown.length) {
      return ["", "No problems found, but not everything could be checked",
        "Not known: " + h.unknown.slice(0, 4).join(", ") + (h.unknown.length > 4 ? " and " + (h.unknown.length - 4) + " more" : "") + ". " + small];
    }
    return ["ok", "Everything is working", small];
  }

  function blinkRows(h) {
    var b = h.blink, code = b.state === "needs_otp";
    var html = P.row("Blink sign-in", "", b.signed_in ? val("Signed in", "") : val(code ? "Code needed" : "Not signed in", "b")) +
      P.row("Last heard from Blink", "", val(when(b.last_heard) || "Not known"));
    b.syncs.forEach(function (s) {
      var d = s.drive;
      html += P.row("Sync module", esc(s.name + (s.firmware ? " · firmware " + s.firmware : "")), stale(h) ? val("Not known", "off") : onOff(s.online, "Online", "Offline"));
      var link = P.isAdmin() ? '<a href="#/settings/usbdrive">Eject or mount</a>' : "";
      if (d.ejected_at) html += P.row("USB drive", link || "It was taken out on purpose.", val(d.eject_confirmed ? "Ejected" : "Eject not confirmed", d.eject_confirmed ? "off" : "w"));
      else if (d.enabled === false) html += P.row("USB drive", "Clips are not saved to a USB drive.", val("Not used"));
      else if (d.active === false) html += P.row("USB drive", link, val("Not working", "b"));
      else {
        html += P.row("USB drive", d.readable === false ? "Blink says it can't use this drive's format." : link,
          val(d.full ? "Full" : d.used_pct != null ? d.used_pct + "% used" : "Space not reported", d.full ? "b" : undefined)) +
          (d.used_pct != null ? bar("USB drive space used", d.used_pct, d.full || d.used_pct >= 90 ? "w" : "") : "");
      }
      if (d.backup_running) html += P.row("Blink's own backup", "", val("Running now"));
      else if (d.backup_at) html += P.row("Blink's own backup", d.backup_on === false ? "Switched off in the Blink app" : "", val("Last on " + date(d.backup_at)));
      else if (d.backup_on != null) html += P.row("Blink's own backup", "", val(d.backup_on ? "On, no date given" : "Off"));
    });
    return P.card(html);
  }

  function cameraRow(c, h) {
    var bad = h.problems.some(function (p) { return /^(camera|battery|falling):/.test(p.key) && p.key.slice(p.key.indexOf(":") + 1) === c.id; });
    var batt = V.battery({ battery: c.battery });
    var state = c.online === true ? "Online" : c.online === false ? "Offline" : "Not known";
    var line = [state, batt.unknown ? "" : batt.text, c.temperature_c == null ? "" : degrees(c.temperature_c)].filter(Boolean).join(" · ");
    var facts = [
      ["Last clip", when(c.last_clip)],
      ["Battery", batt.unknown ? "" : typeof c.battery === "number" ? c.battery + "%" : cap(c.battery === "ok" ? "OK" : c.battery)],
      ["Battery voltage", c.voltage == null ? "" : volts(c.voltage)],
      ["Battery last checked", when(c.battery_checked_at)],
      ["Wi-Fi signal", signal(c.wifi)],
      ["Signal to the sync module", signal(c.sync_signal)],
      ["Temperature", c.temperature_c == null ? "" : degrees(c.temperature_c)],
      ["Firmware", c.firmware]
    ].filter(function (f) { return f[1]; });
    return '<details class="hcam"><summary><span><b><i class="dot ' + (c.online == null || stale(h) ? "off" : c.online === false ? "b" : bad ? "w" : "") + '"></i> ' + esc(c.name) + "</b><small>" + esc(line) + "</small></span></summary>" +
      (facts.length ? '<dl class="kv">' + facts.map(function (f) { return "<div><dt>" + f[0] + "</dt><dd>" + esc(f[1]) + "</dd></div>"; }).join("") + "</dl>"
        : '<p class="muted hpad">Blink gives no more details for this camera.</p>') + "</details>";
  }

  function cameras(h) {
    var cams = h.blink.cameras;
    if (!cams.length) return P.card(P.row(h.blink.signed_in ? "Blink did not list any cameras." : "Shown once the app is signed in to Blink."));
    return (stale(h) ? '<p class="muted hnote">These are the last details Blink gave.</p>' : "") +
      '<div class="card">' + cams.map(function (c) { return cameraRow(c, h); }).join("") + "</div>";
  }

  function serverRows(h) {
    var l = h.library, d = h.disk, html = "", pct;
    html += P.row("Free disk space", "", val(d.free == null ? "Not known" : size(d.free) + (d.total ? " of " + size(d.total) : "")));
    html += P.row("Clip library", l.limit_bytes ? "The limit is " + size(l.limit_bytes) + "." : "No limit is set.", val(l.bytes == null ? "Not known" : size(l.bytes)));
    if (l.bytes != null && l.limit_bytes) {
      pct = Math.min(100, Math.round(l.bytes / l.limit_bytes * 100));
      html += bar("Clip library space used", pct, "");
    }
    html += P.row("Clips waiting to be copied", "", val(l.waiting == null ? "Not known" : count(l.waiting)));
    html += P.row("Clips that could not be copied", "", val(l.failed == null ? "Not known" : count(l.failed)));
    html += P.row("Last check for new clips", "When the USB drive last gave its list", val(when(h.last_check) || "Not since the server started"));
    if (h.certificate_ends) html += P.row("Secure address", "Its certificate lets phones share clips. It renews by itself.", val("Lasts until " + date(h.certificate_ends)));
    return P.card(html);
  }

  function aiRows(h) {
    var a = h.ai, html;
    if (a.use === "online") html = P.row("AI service", "Tags come from an online service. It is not contacted to check it.", val("Online"));
    else if (a.use === "home") html = P.row("AI server", esc(a.address || ""), onOff(a.answers, "Answering", "Not answering"));
    else html = P.row("AI server", "", val(h.checking ? "Not checked yet" : "Not set up"));
    html += P.row("Last clip tagged", "", val(when(a.last_tagged) || (h.checking ? "Not known" : "None yet")));
    if (a.untagged != null) html += P.row("Clips waiting for tags", a.untagged && a.auto === false ? "Tagging new clips is switched off." : "", val(count(a.untagged)));
    return P.card(html);
  }

  function alertRows(h) {
    var a = h.alerts, last = a.last;
    return P.card(P.row("Alert service", esc(a.address || ""), a.enabled === false ? val("Alerts are switched off", "off") : onOff(a.answers, "Answering", "Not answering")) +
      P.row("Last alert", last ? esc(last.title) : "", val(!last ? "None on record" : (last.sent ? "Sent " : "Failed ") + V.recent(last.at), last ? (last.sent ? "" : "b") : undefined)));
  }

  async function draw(body) {
    var h = await API.systemHealth(), top = overall(h), admin = P.isAdmin();
    body.innerHTML =
      (h.problems.length ? '<p class="hcount" role="status"><b>' + esc(top[1]) + "</b> <small>" + esc(top[2].replace(/\.$/, "")) + "</small></p>"
        : '<div class="card note ' + top[0] + '" role="status">' + icon(top[0] === "ok" ? "ok" : "pulse") + "<div><b>" + esc(top[1]) + "</b><small>" + esc(top[2]) + "</small></div></div>") +
      (h.problems.length ? '<ul class="card hprob">' + h.problems.map(function (p) {
        return '<li class="row">' + icon("warn") + "<div><b>" + esc(p.title) + "</b><small>" + esc(p.message) + "</small></div>" +
          (p.link && admin ? '<a class="btn" href="#/settings/' + esc(p.link) + '">Open</a>' : "") + "</li>";
      }).join("") + "</ul>" : "") +
      group("Blink", blinkRows(h)) + group("Cameras", cameras(h)) +
      group("Over time", '<div id="hOver"><p class="muted" role="status">Loading…</p></div>') +
      group("This server", serverRows(h)) + group("AI", aiRows(h)) + group("Alerts", alertRows(h) +
        (h.settings ? '<div class="card gap">' + P.swRow("hAlerts", h.settings.alerts, "Alert me when something stops",
          "For admins. Sent once when a problem has lasted a while, and once when it is over.") + "</div>" + P.SAVES : ""));
    P.onSwitch(body, "hAlerts", function (on) { return API.putSystemHealthSettings({ alerts: on }); });
    await overTime(body.querySelector("#hOver"));
  }

  /* ------------------------------------------------------- plots */

  var MEASURES = {
    temperature: { label: "Temperature", text: degrees, least: 5, note: "From each camera's own sensor, which can read a little warm in the sun." },
    voltage: { label: "Battery voltage", text: volts, least: 0.2, note: "Cold weather lowers the voltage for a while. A steady fall means the batteries are running down." }
  };
  var RANGES = [[7, "Week"], [30, "Month"], [366, "Year"]];
  /* A longer silence than this breaks the line, by range. */
  var GAP = { 7: 3 * 3600, 30: 9 * 3600, 366: 4.5 * 86400 };
  /* Fewer readings than this make a line that means nothing. */
  var FEW = 6, SHORT = 12 * 3600;
  var chosen = { measure: "temperature", days: 7 };

  function seg(name, label, options, on) {
    return '<div class="seg" role="group" aria-label="' + label + '">' + options.map(function (o) {
      return '<button data-' + name + '="' + o[0] + '" aria-pressed="' + (String(o[0]) === String(on)) + '">' + o[1] + "</button>";
    }).join("") + "</div>";
  }

  async function overTime(box) {
    var data;
    box.innerHTML = '<div class="hpick">' + seg("measure", "What to show", Object.keys(MEASURES).map(function (k) { return [k, MEASURES[k].label]; }), chosen.measure) +
      seg("days", "How far back", RANGES, chosen.days) + '</div><div class="hplots"></div>';
    var plots = box.querySelector(".hplots"), turn = 0;
    async function load() {
      var mine = ++turn;
      plots.style.opacity = data ? 0.5 : 1;
      try {
        var got = await API.systemHealthHistory(chosen.days);
        if (mine !== turn) return;
        data = got;
        paint(plots, data);
      } catch (e) {
        if (mine === turn) plots.innerHTML = '<p class="muted">The readings could not be loaded. ' + esc(e.message) + "</p>";
      }
      if (mine === turn) plots.style.opacity = 1;
    }
    box.addEventListener("click", function (ev) {
      var b = ev.target.closest(".seg button");
      if (!b) return;
      b.parentNode.querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
      if (b.hasAttribute("data-days")) { chosen.days = +b.getAttribute("data-days"); load(); }
      else { chosen.measure = b.getAttribute("data-measure"); if (data) paint(plots, data); }
    });
    await load();
    /* The plots are drawn to the width they have. */
    if (window.ResizeObserver) {
      var width = plots.clientWidth;
      new ResizeObserver(function () {
        if (!plots.clientWidth || plots.clientWidth === width) return;
        width = plots.clientWidth;
        if (data) paint(plots, data);
      }).observe(plots);
    }
  }

  function enough(m) {
    var p = m.points;
    return m.readings >= FEW && p.length > 1 && p[p.length - 1][0] - p[0][0] >= SHORT;
  }

  function paint(box, data) {
    var m = MEASURES[chosen.measure], key = chosen.measure;
    if (!data.cameras.length) {
      box.innerHTML = P.card(P.row("No readings yet", "The app notes each camera's temperature, battery voltage and signal every half hour, and keeps them for a year. The plots appear after about half a day."));
      return;
    }
    if (!data.cameras.some(function (c) { return c[key].readings; })) {
      box.innerHTML = P.card(P.row("Nothing to plot", key === "voltage" ? "None of the cameras has reported its battery voltage in this time." : "None of the cameras has reported its temperature in this time."));
      return;
    }
    /* One scale for every camera, so the plots can be compared. */
    var all = [];
    data.cameras.forEach(function (c) { if (enough(c[key])) c[key].points.forEach(function (p) { all.push(p[1]); }); });
    var y = all.length ? scale(Math.min.apply(null, all), Math.max.apply(null, all), m.least) : null;
    box.innerHTML = '<p class="muted hnote">Recording started on ' + shortDay(new Date(data.started_at * 1000)) + ". " + m.note + '</p><div class="hgrid">' +
      data.cameras.map(function (c, i) { return plotCard(c, i, data); }).join("") + "</div>";
    data.cameras.forEach(function (c, i) {
      if (enough(c[key])) plot(box.querySelector('[data-plot="' + i + '"]'), c, c[key].points, y, m, data.days);
    });
  }

  function lowHigh(m) {
    var low = Infinity, high = -Infinity;
    m.table.forEach(function (r) { low = Math.min(low, r.low); high = Math.max(high, r.high); });
    return [low, high];
  }

  function plotCard(c, i, data) {
    var m = MEASURES[chosen.measure], d = c[chosen.measure], ends = lowHigh(d), months = data.days > 31;
    var text = !d.readings ? "Not reported in this time."
      : "Latest " + m.text(d.latest) + ". " + (ends[0] === ends[1] ? "It has not changed." : "Lowest " + m.text(ends[0]) + ", highest " + m.text(ends[1]) + ".");
    return '<div class="card hplot"><h4>' + esc(c.name) + "</h4><p>" + text + "</p>" +
      (enough(d) ? '<div class="hsvg" data-plot="' + i + '"></div>'
        : d.readings ? '<p class="muted">Recording since ' + esc(V.recent(new Date(c.started_at * 1000).toISOString())) + ". The plot appears after about half a day of readings.</p>" : "") +
      (d.table.length ? "<details><summary>" + (months ? "Figures by month" : "Figures by day") + '</summary><table class="tt"><thead><tr><th scope="col">' + (months ? "Month" : "Day") +
        '</th><th scope="col">Lowest</th><th scope="col">Highest</th></tr></thead><tbody>' + d.table.slice().reverse().map(function (r) {
          var p = r.from.split("-");
          return "<tr><td>" + (p[2] ? +p[2] + " " : "") + MON[p[1] - 1] + " " + p[0].slice(-2) + "</td><td>" + m.text(r.low) + "</td><td>" + m.text(r.high) + "</td></tr>";
        }).join("") + "</tbody></table></details>" : "") + "</div>";
  }

  /* Lines at round steps, and never so tight that noise looks like a
   * swing. */
  function scale(low, high, least) {
    if (high - low < least) { var mid = (low + high) / 2; low = mid - least / 2; high = mid + least / 2; }
    var pad = (high - low) * 0.06, from = low - pad, to = high + pad;
    var rough = (to - from) / 5, ten = Math.pow(10, Math.floor(Math.log10(rough)));
    var step = [1, 2, 5, 10].map(function (n) { return n * ten; }).filter(function (s) { return s >= rough - 1e-9; })[0], ticks = [];
    for (var v = Math.ceil(from / step) * step; v <= to; v += step) ticks.push(Math.round(v * 1000) / 1000 + 0);
    return { from: from, to: to, ticks: ticks, places: step < 0.1 ? 2 : step < 1 ? 1 : 0 };
  }

  function timeTicks(t0, t1, most) {
    var span = (t1 - t0) / 86400, out = [], d;
    if (span > 80) {
      var every = Math.ceil(span / 30.4 / most);
      d = new Date(t0 * 1000);
      d = new Date(d.getFullYear(), d.getMonth() + 1, 1);
      for (; d / 1000 < t1; d = new Date(d.getFullYear(), d.getMonth() + every, 1)) out.push([d / 1000, MON[d.getMonth()]]);
    } else if (span > 1.5) {
      var days = Math.ceil(span / most);
      d = new Date(t0 * 1000);
      d = new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1);
      for (; d / 1000 < t1; d = new Date(d.getFullYear(), d.getMonth(), d.getDate() + days)) out.push([d / 1000, d.getDate() + " " + MON[d.getMonth()]]);
    } else {
      var hours = span > 0.8 ? 6 : 3;
      d = new Date(t0 * 1000);
      d = new Date(d.getFullYear(), d.getMonth(), d.getDate(), (Math.floor(d.getHours() / hours) + 1) * hours);
      for (; d / 1000 < t1; d = new Date(+d + hours * 3600000)) out.push([d / 1000, (d.getHours() % 12 || 12) + (d.getHours() >= 12 ? " PM" : " AM")]);
    }
    return out;
  }

  function plot(box, cam, points, y, m, days) {
    var W = Math.max(200, box.clientWidth), H = 150, L = 38, R = 10, T = 8, B = 22;
    var t0 = points[0][0], t1 = points[points.length - 1][0];
    function X(t) { return L + (t - t0) / (t1 - t0) * (W - L - R); }
    function Y(v) { return T + (y.to - v) / (y.to - y.from) * (H - T - B); }
    var line = "", dots = "", i, gap = GAP[days];
    for (i = 0; i < points.length; i++) {
      var joined = i && points[i][0] - points[i - 1][0] <= gap, next = i + 1 < points.length && points[i + 1][0] - points[i][0] <= gap;
      line += (joined ? "L" : "M") + X(points[i][0]).toFixed(1) + " " + Y(points[i][1]).toFixed(1);
      if (!joined && !next) dots += '<circle class="hdot" r="2" cx="' + X(points[i][0]).toFixed(1) + '" cy="' + Y(points[i][1]).toFixed(1) + '"/>';
    }
    var end = points[points.length - 1];
    var ends = lowHigh(cam[chosen.measure]);
    box.innerHTML = '<svg width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="' +
      esc(m.label + " at " + cam.name + ", " + shortDay(new Date(t0 * 1000)) + " to " + shortDay(new Date(t1 * 1000)) + ". Lowest " + m.text(ends[0]) + ", highest " + m.text(ends[1]) + ", latest " + m.text(end[1]) + ". The same figures are in the table below.") + '">' +
      y.ticks.map(function (v) {
        return '<path class="hline" d="M' + L + " " + Y(v).toFixed(1) + "H" + (W - R) + '"/><text x="' + (L - 6) + '" y="' + (Y(v) + 4).toFixed(1) + '" text-anchor="end">' + v.toFixed(y.places).replace("-", "−") + "</text>";
      }).join("") +
      timeTicks(t0, t1, Math.max(2, Math.floor((W - L - R) / 62))).filter(function (t) { return X(t[0]) > L + 14 && X(t[0]) < W - R - 14; }).map(function (t) {
        return '<text x="' + X(t[0]).toFixed(1) + '" y="' + (H - 5) + '" text-anchor="middle">' + t[1] + "</text>";
      }).join("") +
      '<path class="hdata" d="' + line + '"/>' + dots +
      '<circle class="hend" r="4" cx="' + X(end[0]).toFixed(1) + '" cy="' + Y(end[1]).toFixed(1) + '"/>' +
      '<g class="hhover" hidden><path class="hcross" d="M0 ' + T + "V" + (H - B) + '"/><circle class="hend" r="4"/></g></svg><div class="htip" hidden><b></b><span></span></div>';

    var svg = box.firstChild, g = svg.querySelector(".hhover"), tip = box.lastChild;
    function show(ev) {
      var at = t0 + (ev.clientX - svg.getBoundingClientRect().left - L) / (W - L - R) * (t1 - t0), best = points[0];
      points.forEach(function (p) { if (Math.abs(p[0] - at) < Math.abs(best[0] - at)) best = p; });
      var x = X(best[0]);
      g.removeAttribute("hidden");
      g.firstChild.setAttribute("transform", "translate(" + x + ",0)");
      g.lastChild.setAttribute("cx", x);
      g.lastChild.setAttribute("cy", Y(best[1]));
      tip.hidden = false;
      tip.firstChild.textContent = m.text(best[1]);
      tip.lastChild.textContent = cap(V.recent(new Date(best[0] * 1000).toISOString()));
      tip.style.left = (x > W / 2 ? x - tip.offsetWidth - 12 : x + 12) + "px";
    }
    function hide() { g.setAttribute("hidden", ""); tip.hidden = true; }
    svg.addEventListener("pointermove", show);
    svg.addEventListener("pointerdown", show);
    svg.addEventListener("pointerleave", hide);
  }

  S.SECTIONS.push({ id: "health", group: "System", icon: "pulse", title: "System health", text: "What is working and what isn't",
    words: "status battery voltage temperature wifi signal disk space offline online firmware certificate graph chart", draw: draw });
})();
