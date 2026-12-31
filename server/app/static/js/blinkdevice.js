/* ============================================================
 * blinkdevice.js - what Blink itself keeps, for admins: a camera's
 * night vision (on the camera's page), and the settings pages for the
 * USB drive and for the Blink app's own alerts.
 * Blink is asked only when one of these is opened. What is shown is
 * always what Blink last said, never what was asked for.
 * ============================================================ */

(function () {
  "use strict";

  var B = window.BlinkDevice = {};
  var V = window.Views, S = window.Settings, esc = V.esc, K = S.kit;

  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }
  function why(e) { return e.offline ? "The server did not answer." : K.why(e); }

  /* ------------------------------------------------- night vision */

  var NIGHT = [["off", "Off"], ["on", "On"], ["auto", "Auto"]];

  /* A closed panel. Opening it asks Blink for the setting. */
  B.nightVision = function (box, cam) {
    if (!box || !S.parts.isAdmin()) return;
    box.insertAdjacentHTML("beforeend", '<details class="card nightv"><summary>Night vision</summary><div class="nvbody" role="status"></div></details>');
    var panel = box.lastElementChild, body = panel.querySelector(".nvbody"), turn = 0, busy = false;

    function say(html, again) {
      body.innerHTML = "<p>" + html + "</p>" + (again ? '<button class="btn" data-again>Try again</button>' : "");
    }
    function paint(value) {
      body.innerHTML = '<div class="seg" role="group" aria-label="Night vision for ' + esc(cam.name) + '">' + NIGHT.map(function (n) {
        return '<button data-night="' + n[0] + '" aria-pressed="' + (n[0] === value) + '">' + n[1] + "</button>";
      }).join("") + "</div><p>Auto turns the infrared light on when it is dark.</p>";
    }
    async function ask() {
      var my = ++turn;
      say("Asking Blink…");
      try {
        var got = await API.nightVision(cam.camera_id);
        if (my !== turn) return;
        if (got.can_change) paint(got.value);
        else say("It can’t be changed here for this camera" + (got.model ? ", which Blink calls “" + esc(got.model) + "”" : "") +
          ". The way this app talks to Blink only covers some models. Use the Blink app instead.");
      } catch (e) { if (my === turn) say(esc(why(e)), true); }
    }
    panel.addEventListener("toggle", function () { if (panel.open && !busy) ask(); });
    body.addEventListener("click", async function (ev) {
      if (ev.target.closest("[data-again]")) { ask(); return; }
      var b = ev.target.closest("[data-night]");
      if (!b || busy || b.getAttribute("aria-pressed") === "true") return;
      var note = body.querySelector("p"), text = note.textContent;
      busy = true;
      body.querySelector(".seg").setAttribute("aria-busy", "true");
      note.textContent = "Waiting for Blink. This can take a minute.";
      try {
        paint((await API.setNightVision(cam.camera_id, b.getAttribute("data-night"))).value);
        UI.toast("Night vision for " + cam.name + ": " + b.textContent.toLowerCase(), "ok");
      } catch (e) {
        note.textContent = text;
        body.querySelector(".seg").removeAttribute("aria-busy");
        UI.toast("Night vision not changed. " + why(e), "bad");
      }
      busy = false;
    });
  };

  /* ---------------------------------------------------- USB drive */

  var STATES = {
    working: ["", "In use"], ejected: ["off", "Ejected"], unconfirmed: ["w", "Not confirmed"],
    missing: ["b", "Not working"], unused: ["off", "Not used"], unknown: ["off", "Not known"]
  };
  var OUT = "Cameras can’t save clips to the drive until it is back in use.";

  function onlyThere(d) {
    return !d.only_on_drive ? "" : " " + plural(d.only_on_drive, "clip is", "clips are") + " only on the drive, so " +
      (d.only_on_drive === 1 ? "it" : "they") + " can’t be opened until then.";
  }

  function driveHtml(d, several) {
    var s = STATES[d.state], asked = d.ejected_at ? " by " + esc(d.ejected_by || "an admin") + ", " + esc(V.recent(d.ejected_at)) : "";
    var html = (several ? '<h3 class="sgrp">' + esc(d.name) + "</h3>" : "") +
      (d.error ? K.note("b", "The last request did not work", esc(d.error)) : "");
    if (d.waiting) {
      html += K.note("w", d.waiting === "eject" ? "Leave the drive in" : "Waiting for Blink",
        "Waiting for Blink to " + (d.waiting === "eject" ? "eject the drive" : "use the drive again") + ". This can take up to 3 minutes. You can leave this page.");
    } else if (d.state === "ejected") {
      html += K.note("ok", "You can take the drive out", OUT + onlyThere(d) + " This app’s own copies still play, and no clip is treated as deleted.");
    } else if (d.state === "unconfirmed") {
      html += K.note("w", "Check before you take it out", "Blink took the request but still lists the drive as in use. Look in the Blink app first. This app is leaving the drive alone meanwhile.");
    } else if (d.state === "missing") {
      html += K.note("w", "The drive is not working", "Check it is plugged in to the sync module. " + OUT);
    }
    html += K.card(K.row("USB drive", d.ejected_at ? (d.state === "ejected" ? "Ejected" : "Asked for") + asked : d.state === "unused" ? "Clips are not saved to a USB drive." : "",
        '<span class="val"><i class="dot ' + s[0] + '"></i> ' + s[1] + "</span>") +
      (d.state === "working" ? K.row("Space used", "", '<span class="val">' + (d.full ? "Full" : d.used_pct != null ? d.used_pct + "%" : "Not reported") + "</span>") : ""));
    var wait = d.waiting ? " disabled" : "", eject = '<button class="btn" data-eject="' + esc(d.id) + '"' + wait + ">" + (d.state === "unconfirmed" ? "Ask to eject again" : "Eject the drive") + "</button>",
      mount = '<button class="btn pri" data-mount="' + esc(d.id) + '"' + wait + ">Use the drive again</button>";
    html += d.state === "working" || d.state === "unknown" ? K.acts(eject) : d.state === "unconfirmed" ? K.acts(mount + eject)
      : d.state === "ejected" || d.state === "missing" ? K.acts(mount) +
        '<p class="saved">Put the drive back in the sync module first. If you forget to press this, the app carries on by itself within about 10 minutes of Blink finding the drive.</p>' : "";
    return html;
  }

  B.drivePage = async function (body) {
    var now = await API.usbDrive(), timer = null, shown = "";
    function paint() {
      var html = !now.available ? K.note("w", "Not signed in to Blink", "The drive can’t be reached until this server is signed in.", '<a class="btn" href="#/settings/blink">Fix it</a>')
        : !now.drives.length ? K.card(K.row("No USB drive", "Blink lists no sync module that takes one."))
        : now.drives.map(function (d) { return driveHtml(d, now.drives.length > 1); }).join("");
      if (html === shown) return;
      var had = body.contains(document.activeElement);
      body.innerHTML = '<div role="status">' + (shown = html) + "</div>";
      if (had) { var b = body.querySelector(".acts .btn:not([disabled])"); if (b) b.focus({ preventScroll: true }); }
    }
    function follow() {
      clearTimeout(timer);
      if (!now.drives.some(function (d) { return d.waiting; })) return;
      timer = setTimeout(async function () {
        if (!body.isConnected) return;
        try { now = await API.usbDrive(); } catch (e) { follow(); return; }
        if (!body.isConnected) return;
        paint();
        follow();
      }, 2000);
    }
    paint();
    follow();
    body.addEventListener("click", async function (ev) {
      var b = ev.target.closest("[data-eject],[data-mount]");
      if (!b) return;
      var out = b.hasAttribute("data-eject"), id = b.getAttribute(out ? "data-eject" : "data-mount");
      var d = now.drives.filter(function (x) { return x.id === id; })[0];
      if (out && !await UI.confirm("Eject the USB drive?", OUT + onlyThere(d) + " Nothing on it is erased.", "Eject", false)) return;
      b.disabled = true;
      try { now = await (out ? API.ejectUsbDrive(id) : API.mountUsbDrive(id)); paint(); follow(); }
      catch (e) { UI.toast((out ? "Not ejected. " : "Not started. ") + why(e), "bad"); b.disabled = false; }
    });
  };

  /* ------------------------------------------- the Blink app's alerts */

  B.alertsPage = async function (body) {
    body.innerHTML = '<p class="muted" role="status">Asking Blink…</p>';
    var now = await API.blinkAlerts();
    async function save(flag, on) {
      now = await API.setBlinkAlert(flag, on);
      paint();
    }
    function paint() {
      var list = now.alerts;
      body.innerHTML = K.note("w", "This changes your Blink account", "It applies to every phone signed in to the account, and only to alerts from the Blink app. Alerts from this app stay as they are.") +
        (!list.length ? K.card(K.row("No alerts to show", "Blink did not list any that can be switched.")) :
          (now.motion === true ? K.card(K.row("Getting motion alerts twice?", "The Blink app and this app can both tell you about the same movement.")) +
            K.acts('<button class="btn pri" id="baMotion">Turn off motion alerts in the Blink app</button>') : "") +
          '<h3 class="sgrp">The Blink app tells people about</h3>' +
          K.card(list.map(function (a, i) { return K.swRow("ba-" + i, a.on, esc(a.name)); }).join("")) + K.SAVES) +
        (now.other.length ? '<p class="saved">Blink also has these, which can only be changed in its own app: ' + esc(now.other.join(", ")) + ".</p>" : "") +
        '<p class="saved">The list and the names come from Blink. It does not say exactly what each one covers.</p>';
      list.forEach(function (a, i) {
        K.onSwitch(body, "ba-" + i, async function (on) {
          await save(a.flag, on);
          var again = body.querySelector("#ba-" + i);
          if (again) again.focus({ preventScroll: true });
        });
      });
      K.onClick(body, "baMotion", async function () {
        if (!await UI.confirm("Turn off motion alerts in the Blink app?", "Nobody on the Blink account gets motion alerts from the Blink app any more. Movement is then only reported by this app, so nothing arrives while this server is off.", "Turn off", false)) return;
        await save("motion", false);
        UI.toast("Motion alerts are off in the Blink app", "ok");
      });
    }
    paint();
  };

  /* ------------------------------------------------------- the menu */

  function after(id, section) {
    var at = S.SECTIONS.map(function (s) { return s.id; }).indexOf(id);
    S.SECTIONS.splice(at < 0 ? S.SECTIONS.length : at + 1, 0, section);
  }
  after("everyone", { id: "blinkalerts", group: "Alerts", icon: "bell", admin: true, title: "Alerts from the Blink app", text: "Stop getting each one twice",
    words: "notifications duplicate double motion turn off", draw: B.alertsPage });
  after("saving", { id: "usbdrive", group: "Cameras and clips", icon: "usb", admin: true, title: "USB drive", text: "Take it out safely and put it back",
    words: "eject remove mount unplug stick storage", draw: B.drivePage });
})();
