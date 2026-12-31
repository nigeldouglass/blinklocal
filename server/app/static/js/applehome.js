/* ============================================================
 * applehome.js - the "Apple Home" settings page (admins): what Home
 * shows, the bridge program's token, and its pairing code.
 * ============================================================ */

(function () {
  "use strict";

  var A = window.AppleHome = {};
  var V = window.Views, S = window.Settings, esc = V.esc;

  /* ------------------------------------------------ the QR code
   *
   * Drawn here because the pairing code must not go to an outside
   * service. A HomeKit code is always "X-HM://" and 13 capitals and
   * digits: exactly what the smallest QR code (version 1, 21 squares a
   * side, medium error correction) holds, so only that size is made. */

  var ALNUM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:";
  var SIDE = 21, DATA = 16, CHECK = 10;

  function times(a, b) {
    var r = 0;
    for (; b; b >>= 1) { if (b & 1) r ^= a; a = (a << 1) ^ (a & 128 ? 0x11D : 0); }
    return r;
  }

  /* Reed-Solomon check bytes. */
  function checkBytes(data) {
    var gen = [1], root = 1, i, j;
    for (i = 0; i < CHECK; i++, root = times(root, 2)) {
      gen.push(0);
      for (j = gen.length - 1; j > 0; j--) gen[j] ^= times(gen[j - 1], root);
    }
    var left = data.concat(new Array(CHECK).fill(0));
    for (i = 0; i < data.length; i++) {
      var lead = left[i];
      for (j = 0; j <= CHECK; j++) left[i + j] ^= times(gen[j], lead);
    }
    return left.slice(data.length);
  }

  /* Rows of true (dark) and false, or null if the text doesn't fit. */
  A.qr = function (text) {
    var at = text.split("").map(function (c) { return ALNUM.indexOf(c); });
    if (text.length > 20 || at.indexOf(-1) >= 0) return null;
    var bits = "", i, x, y;
    function put(value, length) { bits += value.toString(2).padStart(length, "0"); }
    put(2, 4);
    put(text.length, 9);
    for (i = 0; i + 1 < at.length; i += 2) put(at[i] * 45 + at[i + 1], 11);
    if (at.length % 2) put(at[at.length - 1], 6);
    bits = (bits + "0000").slice(0, DATA * 8);
    while (bits.length % 8) bits += "0";
    var data = bits.match(/.{8}/g).map(function (b) { return parseInt(b, 2); });
    for (i = 0; data.length < DATA; i++) data.push(i % 2 ? 0x11 : 0xEC);
    var all = data.concat(checkBytes(data));

    var grid = [];
    for (y = 0; y < SIDE; y++) grid.push(new Array(SIDE).fill(null));
    [[0, 0], [SIDE - 7, 0], [0, SIDE - 7]].forEach(function (c) {        // the three corner marks
      for (y = -1; y < 8; y++) for (x = -1; x < 8; x++) {
        var ring = Math.max(Math.abs(x - 3), Math.abs(y - 3));
        if (grid[c[1] + y] && grid[c[1] + y][c[0] + x] !== undefined) grid[c[1] + y][c[0] + x] = ring !== 2 && ring < 4;
      }
    });
    for (i = 8; i < SIDE - 8; i++) grid[6][i] = grid[i][6] = i % 2 === 0;  // timing
    var format = 0x5412;                                                  // medium correction, mask 0
    for (i = 0; i < 15; i++) {
      var on = !!(format >> i & 1);
      grid[i < 6 ? i : i < 8 ? i + 1 : 8][i < 8 ? 8 : i === 8 ? 7 : 14 - i] = on;
      if (i < 8) grid[8][SIDE - 1 - i] = on; else grid[SIDE - 15 + i][8] = on;
    }
    grid[SIDE - 8][8] = true;

    var n = 0;
    for (var right = SIDE - 1; right > 0; right -= 2) {                   // up and down in pairs of columns
      if (right === 6) right = 5;
      for (i = 0; i < SIDE; i++) {
        y = (right + 1) & 2 ? i : SIDE - 1 - i;
        for (x = right; x > right - 2; x--) {
          if (grid[y][x] !== null) continue;
          var bit = all[n >> 3] >> (7 - (n & 7)) & 1;
          n++;
          grid[y][x] = !!(bit ^ ((x + y) % 2 === 0));
        }
      }
    }
    return grid;
  };

  function qrSvg(text) {
    var grid = A.qr(text), path = "";
    if (!grid) return "";
    grid.forEach(function (line, y) {
      line.forEach(function (on, x) { if (on) path += "M" + (x + 4) + " " + (y + 4) + "h1v1h-1z"; });
    });
    /* Black on white in the dark theme too: cameras need it. */
    return '<svg class="ahqr" viewBox="0 0 29 29" role="img" aria-label="Pairing QR code" shape-rendering="crispEdges">' +
      '<rect width="29" height="29" fill="#fff"/><path d="' + path + '" fill="#000"/></svg>';
  }

  /* ------------------------------------------------ the page */

  function bridgeRow(s) {
    var b = s.bridge, dot, what;
    if (b.connected) {
      dot = b.published && !b.problem ? "" : " w";
      what = !s.enabled ? "Connected, waiting for Apple Home to be turned on"
        : b.paired ? "Connected and in your home" : b.published ? "Connected, not in a home yet" : "Connected, not showing in Home";
    } else {
      dot = " b";
      what = b.seen ? "Not connected. Last heard from " + V.recent(new Date(b.seen * 1000).toISOString()) : "Not connected";
    }
    var small = b.connected ? "Running on " + esc(b.host || "a computer") + " (" + esc(b.system) + "), version " + esc(b.version) +
      (b.sound === "none" ? ". No sound in live view: its ffmpeg can't make the kind Home needs" : "") : "The program that shows the cameras to Apple Home. It runs on a computer that is always on.";
    return '<div class="row"><div><b>Bridge</b><small class="ahstate"><i class="dot' + dot + '"></i> ' + esc(what) + "</small><small>" + small + "</small></div></div>" +
      (b.problem ? S.kit.row('<span class="bad">Problem</span>', esc(b.problem)) : "") +
      (b.second_copy ? S.kit.row('<span class="bad">Second copy running</span>', "Another copy on " + esc(b.second_copy) + " is being kept out. Two copies would confuse Apple Home: stop one of them.") : "");
  }

  function pairCard(s) {
    var b = s.bridge;
    if (!s.enabled || !b.connected || b.paired || !b.published) return "";
    return '<h3 class="sgrp">Add to Apple Home</h3>' + S.kit.card('<div class="ahpair" id="ahPair">' +
      '<p class="muted">Anyone with this code on your network can add these cameras to their own Home, so show it only when you are ready.</p>' +
      '<button class="btn pri" id="ahShow">Show pairing code</button></div>');
  }

  function sensorCard(s) {
    var K = S.kit;
    var rows = s.sensors.map(function (x) {
      return K.row(esc(x.name), "", '<button class="btn" data-drop="' + esc(x.id) + '" aria-label="Remove ' + esc(x.name) + '">Remove</button>');
    }).join("");
    return '<h3 class="sgrp">Subject sensors</h3><p class="muted ahgap">Each one turns on for a minute when the AI finds that subject in a clip. That is later than plain movement, often by a minute or more, because the clip has to finish, arrive and be tagged first.</p>' +
      K.card((rows || K.row("None yet")) + '<div class="ahadd">' +
        '<label for="ahSubject">Subject</label><input class="fld" id="ahSubject" list="ahWords" maxlength="40" autocapitalize="none" autocomplete="off" placeholder="person">' +
        '<datalist id="ahWords">' + s.subjects.map(function (x) { return '<option value="' + esc(x.id) + '">' + esc(x.label) + "</option>"; }).join("") + "</datalist>" +
        '<label for="ahWhere">Camera</label>' + K.select("ahWhere", "Camera", [["", "Any camera"]].concat(s.cameras.filter(function (c) { return c.on; }).map(function (c) { return [c.id, c.name]; })), "") +
        '<button class="btn" id="ahAdd">Add sensor</button></div>');
  }

  function tokenCard(s) {
    var K = S.kit;
    return '<h3 class="sgrp">Bridge access</h3>' + K.card(K.row("Access token", s.token_made_at
      ? "Made " + esc(V.recent(new Date(s.token_made_at * 1000).toISOString())) + ". It lets the bridge read camera states and pictures, open live view and, if you allow it below, arm. Nothing else."
      : "The bridge needs one to connect. It is shown once.") + '<div class="ahtoken" id="ahToken" hidden></div>') +
      K.acts('<button class="btn' + (s.token_made_at ? "" : " pri") + '" id="ahMake">' + (s.token_made_at ? "Make a new token" : "Make a token") + "</button>" +
        (s.token_made_at ? '<button class="btn" id="ahCancel">Cancel token</button>' : ""));
  }

  var KNOW = '<details class="card armmore"><summary>What works and what doesn\'t</summary>' +
    "<p><b>Live view.</b> One camera at a time, as in this app. If somebody is watching another camera here, Home says the camera isn't available. Opening a camera here takes over from Home. The picture takes several seconds to start because the camera has to wake up. You can listen but not talk.</p>" +
    "<p><b>Batteries.</b> Every live view uses the camera's batteries, as it does in the Blink app. The still pictures in Home don't: they are the newest ones already saved here.</p>" +
    "<p><b>Movement</b> reaches Home when this app hears about it from Blink, which is after the event and not at the same instant.</p>" +
    "<p><b>Away from home</b>, and for automations and notifications, Apple needs an Apple TV or HomePod at home. On your home network an iPhone is enough.</p>" +
    "<p><b>Recording in iCloud</b> (HomeKit Secure Video) isn't offered. It needs a camera that streams all the time, which would empty Blink's batteries. Your clips stay in this app.</p></details>";

  function steps(s) {
    if (s.bridge.seen || s.token_made_at) return "";
    return '<ol class="card steps"><li>Choose a computer that is always on: a Raspberry Pi, a Linux computer with Docker, or a Mac.</li>' +
      "<li>Make a token below and copy it.</li>" +
      "<li>Follow <b>applehome/README.md</b> in the app's folder to install the bridge there. It asks for this app's address and the token.</li>" +
      "<li>Turn on Apple Home here, then add the bridge with the pairing code this page shows.</li></ol>";
  }

  A.page = async function (body) {
    var K = S.kit, s = await API.appleHome();
    if (!body.isConnected) return;
    var again = function () { if (body.isConnected) return A.page(body); };

    body.innerHTML = steps(s) +
      K.card(K.swRow("ahOn", s.enabled, "Show in Apple Home", "The cameras chosen below, with movement, a still picture and live view.") +
        '<div id="ahBridge" aria-live="polite">' + bridgeRow(s) + "</div>") +
      (s.enabled && !s.quick_checks ? '<p class="muted ahgap">Movement can take up to 5 minutes to reach Home, because nobody has <a href="#/settings/alerts">alerts</a> on. With alerts on for anyone, new clips are looked for every minute.</p>' : "") +
      pairCard(s) + tokenCard(s) +
      '<h3 class="sgrp">Cameras</h3>' + K.card(s.cameras.map(function (c) {
        return K.swRow("ahCam-" + esc(c.id), c.on, esc(c.name), c.gone ? "No longer on the Blink account. Turn it off to remove it from Home." : "");
      }).join("") || K.row("No cameras yet", "They appear when this app is signed in to Blink.")) +
      sensorCard(s) +
      '<h3 class="sgrp">Options</h3>' + K.card(
        K.swRow("ahArm", s.arming, "Arm and disarm from Home", "Adds a security system for each Blink system. Anyone you share your home with can use it, and so can automations.") +
        K.swRow("ahEnc", s.reencode, "Encode the picture again", "Try this if live view stays blank in Home. It works the bridge's computer harder.")) +
      KNOW + K.SAVES;

    K.onSwitch(body, "ahOn", async function (on) {
      if (!on && s.bridge.paired && !await UI.confirm("Turn off Apple Home?", "The cameras stop responding in Home until you turn this back on. Their rooms and automations are kept.", "Turn off")) return false;
      await API.saveAppleHome({ enabled: on });
      setTimeout(again, 50);
    });
    K.onSwitch(body, "ahArm", function (on) { return API.saveAppleHome({ arming: on }); });
    K.onSwitch(body, "ahEnc", function (on) { return API.saveAppleHome({ reencode: on }); });
    s.cameras.forEach(function (c) {
      K.onSwitch(body, "ahCam-" + CSS.escape(c.id), async function (on) {
        var p = {};
        p[c.id] = on;
        if (!on && s.bridge.paired && !await UI.confirm("Take " + c.name + " out of Home?", "Its room and automations in Home are lost.", "Take out", true)) return false;
        await API.saveAppleHome({ cameras: p });
        setTimeout(again, 50);
      });
    });

    K.onClick(body, "ahAdd", async function () {
      var word = body.querySelector("#ahSubject").value.trim();
      if (!word) throw new Error("Type a subject, such as person.");
      await API.addAppleHomeSensor({ subject: word, camera_id: body.querySelector("#ahWhere").value || null });
      await again();
      UI.toast("Sensor added", "ok");
    });
    Array.prototype.forEach.call(body.querySelectorAll("[data-drop]"), function (b) {
      b.addEventListener("click", async function () {
        b.disabled = true;
        try { await API.removeAppleHomeSensor(b.dataset.drop); await again(); }
        catch (e) { b.disabled = false; UI.toast(K.why(e), "bad"); }
      });
    });

    K.onClick(body, "ahMake", async function () {
      if (s.token_made_at && !await UI.confirm("Make a new token?", "The old one stops working at once. The bridge then needs its set-up run again with the new one.", "Make a new one")) return;
      var token = (await API.newAppleHomeToken()).token, box = body.querySelector("#ahToken");
      box.innerHTML = '<p class="muted">Copy this now. It isn\'t kept here and can\'t be shown again.</p><p class="copyval ahval">' + esc(token) + '</p><button class="btn" id="ahCopy">Copy</button>';
      box.hidden = false;
      s.token_made_at = Date.now() / 1000;
      K.onClick(body, "ahCopy", async function () {
        var ok = await K.copy(token);
        UI.toast(ok ? "Copied" : "Copying didn't work. Select the text and copy it.", ok ? "ok" : "bad");
      });
    });
    if (s.token_made_at) K.onClick(body, "ahCancel", async function () {
      if (!await UI.confirm("Cancel the token?", "The bridge is cut off at once and the cameras stop responding in Home. A new token and the bridge's set-up bring them back.", "Cancel token", true)) return;
      await API.cancelAppleHomeToken();
      await again();
    });

    if (body.querySelector("#ahShow")) K.onClick(body, "ahShow", async function () {
      var p = await API.appleHomePairing(), box = body.querySelector("#ahPair");
      box.innerHTML = qrSvg(p.uri) + '<div><p class="ahcode"><span class="sr">Pairing code </span>' + esc(p.code) + "</p>" +
        '<ol class="ahsteps"><li>On your iPhone, open <b>Home</b>, tap <b>+</b>, then <b>Add Accessory</b>.</li><li>Scan the code, or choose <b>More options</b> and type it.</li>' +
        "<li>Home says the accessory is uncertified. That is expected: choose <b>Add Anyway</b>.</li></ol></div>";
    });

    /* Follows the bridge while the page is open, without redrawing a
     * token or code that is on show. */
    clearInterval(A.timer);
    A.timer = setInterval(async function () {
      if (!body.isConnected || !body.querySelector("#ahBridge")) { clearInterval(A.timer); return; }
      if (document.hidden) return;
      var now;
      try { now = await API.appleHome(); } catch (e) { return; }
      var box = body.querySelector("#ahBridge"), html = bridgeRow(now);
      if (!box) return;
      var moved = ["connected", "published", "paired"].some(function (k) { return !!now.bridge[k] !== !!s.bridge[k]; });
      var busy = !body.querySelector("#ahToken").hidden || (document.activeElement && document.activeElement.matches("#ahSubject,#ahWhere")) || document.querySelector("dialog[open]");
      if (moved && !busy) { again(); return; }
      if (box.dataset.was !== html) { box.innerHTML = html; box.dataset.was = html; }
    }, 5000);
  };
})();
