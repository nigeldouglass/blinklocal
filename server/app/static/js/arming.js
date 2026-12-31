/* ============================================================
 * arming.js - arming and disarming Blink: the control on the Cameras
 * page, the switch in each camera's menu, and the "Arming schedule"
 * settings page.
 * What is shown is always the last state Blink gave. A change says
 * "Waiting for Blink" until the server has read the new state back.
 * ============================================================ */

(function () {
  "use strict";

  var A = window.Arming = {};
  var V = window.Views, S = window.Settings, esc = V.esc, icon = V.icon;
  var DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

  /* "22:00" as "10:00 PM" */
  A.clock = function (t) {
    var p = String(t).split(":"), h = parseInt(p[0], 10);
    return (h % 12 || 12) + ":" + p[1] + (h >= 12 ? " PM" : " AM");
  };
  A.days = function (days) {
    var key = days.slice().sort().join("");
    if (key === "0123456") return "Every day";
    if (key === "01234") return "Weekdays";
    if (key === "56") return "Weekends";
    if (days.length === 1) return DAYS[days[0]] + "s";
    return days.map(function (d) { return DAYS[d].slice(0, 3); }).join(", ");
  };
  /* seconds since 1970 as "today, 10:00 PM", "tomorrow, 7:00 AM" or
   * "Friday, 7:00 AM" */
  A.soon = function (at) {
    var d = new Date(at * 1000), ago = V.daysAgo(d.toISOString());
    return (ago === 0 ? "today" : ago === -1 ? "tomorrow" : DAYS[(d.getDay() + 6) % 7]) + ", " + V.clock(d.toISOString());
  };
  function past(at) { return V.recent(new Date(at * 1000).toISOString()); }
  function isAdmin() { var u = UI.user(); return !!(u && u.role === "admin"); }

  /* ------------------------------------------------------- Cameras page */

  function waitingText(x) { return "Waiting for Blink to " + (x.want ? "arm" : "disarm") + " it…"; }

  A.systemCard = function (sys, next, admin, several) {
    var state = sys.armed === null ? "Armed state not known" : sys.armed ? "Armed: cameras record movement" : "Disarmed: movement isn't recorded";
    if (several) state = esc(sys.name) + ". " + state;
    var small = sys.waiting ? waitingText(sys)
      : [sys.changed && sys.changed.armed === sys.armed ? "Changed by " + (sys.changed.source === "schedule" ? "the schedule" : sys.changed.who) + " " + past(sys.changed.at) : "",
         next ? "Next: " + (next.armed ? "arms " : "disarms ") + A.soon(next.at) : ""].filter(Boolean).join(". ");
    return '<div class="armsys" data-sys="' + esc(sys.id) + '">' + icon("shield", sys.armed ? "on" : "") +
      '<div role="status"><b>' + state + "</b>" + (small ? "<small>" + esc(small) + "</small>" : "") +
      (sys.error ? '<small class="bad">The last change did not work. ' + esc(sys.error) + "</small>" : "") + "</div>" +
      (!admin ? "" : '<button class="btn" data-armsys="' + (sys.armed === false) + '"' +
        (sys.waiting ? " disabled" : "") + ">" + (sys.waiting ? "Waiting…" : sys.armed === false ? "Arm" : "Disarm") + "</button>") + "</div>";
  };

  A.cameraRow = function (cam, admin) {
    var text = cam.waiting ? "Waiting for Blink…" : cam.armed === null ? "Motion detection not known"
      : "Motion detection " + (cam.armed ? "on" : "off");
    return '<div class="camarm"><span role="status"' + (cam.error ? ' class="bad" title="' + esc(cam.error) + '"' : cam.armed === false ? ' class="off"' : "") + ">" +
      (cam.error && !cam.waiting ? "Not changed. " : "") + text + "</span>" +
      (admin && cam.armed !== null ? '<button class="tog" role="switch" data-armcam="' + esc(cam.camera_id) + '" aria-checked="' + cam.armed +
        '" aria-label="Motion detection for ' + esc(cam.name) + '"' + (cam.waiting ? ' aria-busy="true"' : "") + "></button>" : "") + "</div>";
  };

  /* Adds the controls to a drawn Cameras page. */
  A.cameras = async function (root) {
    var box = document.createElement("div"), now = null, timer = null;
    box.className = "armbox";
    root.querySelector(".cams").before(box);

    function paint() {
      var admin = isAdmin(), focus = document.activeElement;
      var had = focus && root.contains(focus) && (focus.getAttribute("data-armcam") || (focus.hasAttribute("data-armsys") ? "sys" : ""));
      box.innerHTML = now.systems.map(function (s) { return A.systemCard(s, now.next, admin, now.systems.length > 1); }).join("");
      now.cameras.forEach(function (c) {
        var card = root.querySelector('.cam[data-cid="' + CSS.escape(String(c.camera_id)) + '"]');
        if (!card) return;
        var row = card.querySelector(".camarm");
        if (row) row.remove();
        card.querySelector(".cammenu").insertAdjacentHTML("beforeend", A.cameraRow(c, admin));
        card.querySelector(".armword").innerHTML = c.waiting ? " · Waiting for Blink"
          : c.armed === false ? ' · <span class="warnt">Motion detection off</span>' : "";
      });
      if (had) {
        var again = root.querySelector(had === "sys" ? "[data-armsys]" : '[data-armcam="' + CSS.escape(had) + '"]');
        if (again) again.focus({ preventScroll: true });
      }
    }
    function busy() {
      return now.systems.concat(now.cameras).some(function (x) { return x.waiting; });
    }
    function follow() {
      clearTimeout(timer);
      if (busy()) timer = setTimeout(async function () {
        if (!root.isConnected) return;
        var before = now;
        try { now = await API.arming(); } catch (e) { follow(); return; }
        if (!root.isConnected) return;
        paint();
        tell(before);
        follow();
      }, 2000);
    }
    function tell(before) {
      function each(list, was, name, done) {
        list.forEach(function (x, i) {
          if (!(was[i] && was[i].waiting) || x.waiting) return;
          if (x.error) UI.toast(name(x) + " not changed. " + x.error, "bad");
          else UI.toast(name(x) + " " + done[x.armed ? 0 : 1], "ok");
        });
      }
      each(now.systems, before.systems, function () { return "Blink system"; }, ["armed", "disarmed"]);
      each(now.cameras, before.cameras, function (c) { return c.name + ": motion detection"; }, ["on", "off"]);
    }
    async function change(run) {
      try { now = await run(); paint(); follow(); }
      catch (e) { UI.toast(e.status === 403 ? "Only an admin can change this." : e.message, "bad"); }
    }

    root.addEventListener("click", async function (ev) {
      var sys = ev.target.closest("[data-armsys]"), cam = ev.target.closest("[data-armcam]");
      if (sys) {
        var id = sys.closest("[data-sys]").getAttribute("data-sys"), arm = sys.getAttribute("data-armsys") === "true";
        if (!arm && !await UI.confirm("Disarm the system?", "No camera records movement until it is armed again." +
          (now.next && now.next.armed ? " The schedule arms it " + A.soon(now.next.at) + "." : ""), "Disarm", true)) return;
        change(function () { return API.armSystem(id, arm); });
      } else if (cam && !cam.getAttribute("aria-busy")) {
        var cid = cam.getAttribute("data-armcam"), on = cam.getAttribute("aria-checked") !== "true";
        var name = now.cameras.filter(function (c) { return String(c.camera_id) === cid; })[0].name;
        if (!on && !await UI.confirm("Turn off motion detection for " + name + "?", "This camera won't record movement, even when the system is armed. You can still watch it live.", "Turn off", true)) return;
        change(function () { return API.armCamera(cid, on); });
      }
    });

    try { now = await API.arming(); }
    catch (e) {
      box.innerHTML = '<div class="card note w">' + icon("warn") + "<div><b>The armed state can't be shown</b><small>" + esc(e.message) + "</small></div></div>";
      return;
    }
    if (!now.available || !root.isConnected) return;
    paint();
    follow();
  };

  /* ------------------------------------------------------- the schedule */

  var RESULT = { failed: "Failed", unconfirmed: "Not confirmed", missed: "Missed" };

  function targetName(target, cams) {
    if (target === "system") return "Whole system";
    var c = cams.filter(function (x) { return "camera:" + x.camera_id === target; })[0];
    return c ? c.name : "A camera that has gone";
  }
  function action(armed, target) {
    return target === "system" ? (armed ? "Arm" : "Disarm") : "Motion detection " + (armed ? "on" : "off");
  }

  A.scheduleList = function (rules, cams, admin) {
    var K = S.kit;
    return rules.slice().sort(function (a, b) { return a.time < b.time ? -1 : a.time > b.time ? 1 : 0; }).map(function (r) {
      var title = A.clock(r.time) + ": " + action(r.armed, r.target);
      return K.row(admin ? '<a class="armtime" href="#/settings/armtime~' + esc(r.id) + '">' + esc(title) + "</a>" : esc(title),
        esc(A.days(r.days) + ". " + targetName(r.target, cams)),
        admin ? K.tog("arm-" + esc(r.id), title, r.enabled) : r.enabled ? "" : '<span class="val">Off</span>');
    }).join("");
  };

  A.schedule = async function (body) {
    var K = S.kit, admin = isAdmin();
    var got = await Promise.all([API.armingSchedule(), API.arming()]);
    draw(got[0]);
    function draw(s) {
      var cams = got[1].cameras;
      body.innerHTML = K.card(admin ? K.swRow("armOn", s.enabled, "Use the schedule", "Arms and disarms Blink at the times below.")
          : K.row("Use the schedule", "Only an admin can change this.", '<span class="val">' + (s.enabled ? "On" : "Off") + "</span>")) +
        (s.enabled && s.next ? '<p class="gap" role="status">Next: ' + (s.next.armed ? "arms " : "disarms ") + esc(A.soon(s.next.at)) + "</p>" : "") +
        '<h3 class="sgrp">Times</h3>' + K.card(A.scheduleList(s.rules, cams, admin) || K.row("No times yet")) +
        (admin ? K.acts('<a class="btn" href="#/settings/armtime">Add a time</a>') + K.SAVES : "") +
        '<p class="muted">If you arm or disarm by hand, that stands until the next time here. If this server was off at a set time, it catches up only when the time was less than an hour ago.</p>' +
        (s.log.length ? '<h3 class="sgrp">Recent changes</h3>' + K.card(s.log.slice(0, 10).map(function (e) {
          return K.row(esc((e.name || "Blink") + ": " + (e.target.indexOf("camera:") === 0 ? action(e.armed, "camera").toLowerCase() : e.armed ? "armed" : "disarmed")),
            esc(e.who + ", " + past(e.due || e.at)) + (e.error ? ". " + esc(e.error) : e.result === "missed" ? ". Blink could not be reached in time." : ""),
            RESULT[e.result] ? '<span class="val bad">' + RESULT[e.result] + "</span>" : "");
        }).join("")) : "");
      if (!admin) return;
      K.onSwitch(body, "armOn", async function (on) {
        if (on && !s.rules.length) { UI.toast("Add a time first", "bad"); return false; }
        var now = await API.setArmingSchedule(on);
        setTimeout(function () { if (body.isConnected) { draw(now); body.querySelector("#armOn").focus({ preventScroll: true }); } }, 200);
      });
      s.rules.forEach(function (r) {
        K.onSwitch(body, "arm-" + r.id, function (on) { return API.saveArmingRule(r.id, { enabled: on }); });
      });
    }
  };

  /* One form to add a time (id is null) or change one. */
  A.timeForm = async function (body, id) {
    var K = S.kit, got = await Promise.all([API.armingSchedule(), API.arming()]);
    if (!isAdmin()) { body.innerHTML = '<p class="muted">Only an admin can change this.</p>'; return; }
    var r = got[0].rules.filter(function (x) { return x.id === id; })[0];
    if (id && !r) { location.replace("#/settings/armschedule"); return; }
    r = r || { armed: true, target: "system", time: "", days: [0, 1, 2, 3, 4, 5, 6] };
    var targets = [["system", "The whole system"]].concat(got[1].cameras.map(function (c) { return ["camera:" + c.camera_id, c.name + " only"]; }));
    if (!targets.some(function (t) { return t[0] === r.target; })) targets.push([r.target, "A camera that has gone"]);
    body.innerHTML = '<form class="card formgrid" style="padding-top:14px">' +
      '<label for="atDo"><span>What to do</span>' + K.select("atDo", "What to do", [["true", "Arm"], ["false", "Disarm"]], r.armed) + "</label>" +
      '<label for="atWho"><span>For</span>' + K.select("atWho", "For", targets, r.target) + "</label>" +
      '<small class="muted" id="atHint"></small>' +
      '<label for="atTime"><span>Time</span><input class="fld" type="time" id="atTime" required value="' + esc(r.time) + '"></label>' +
      '<fieldset class="armdays"><legend>Days</legend>' + DAYS.map(function (d, i) {
        return '<label><input type="checkbox" value="' + i + '"' + (r.days.indexOf(i) >= 0 ? " checked" : "") + '><span aria-hidden="true">' + d.slice(0, 3) + '</span><span class="sr">' + d + "</span></label>";
      }).join("") + "</fieldset>" +
      '<div class="acts"><button class="btn pri">' + (id ? "Save changes" : "Add time") + "</button>" +
      (id ? '<button class="btn" type="button" id="atDel">Remove</button>' : "") + "</div></form>";
    var $ = function (s) { return body.querySelector(s); };
    function hint() {
      $("#atHint").textContent = $("#atWho").value === "system" ? "" : "This turns the camera's motion detection on or off. It still needs the system to be armed to record.";
      $("#atHint").hidden = $("#atWho").value === "system";
    }
    $("#atWho").addEventListener("change", hint);
    hint();
    $("form").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      var b = $("form .btn.pri");
      b.disabled = true;
      try {
        await API.saveArmingRule(id, {
          armed: $("#atDo").value === "true", target: $("#atWho").value, time: $("#atTime").value,
          days: [].filter.call(body.querySelectorAll(".armdays input"), function (x) { return x.checked; }).map(function (x) { return +x.value; })
        });
        UI.toast(id ? "Time saved" : got[0].enabled ? "Time added" : "Time added. Turn on “Use the schedule” to start it.", "ok");
        location.hash = "#/settings/armschedule";
      } catch (e) { UI.toast(K.why(e), "bad"); }
      b.disabled = false;
    });
    K.onClick(body, "atDel", async function () {
      if (!await UI.confirm("Remove this time?", A.clock(r.time) + " is taken off the schedule.", "Remove", true)) return;
      await API.deleteArmingRule(id);
      UI.toast("Time removed", "ok");
      location.hash = "#/settings/armschedule";
    });
  };
})();
