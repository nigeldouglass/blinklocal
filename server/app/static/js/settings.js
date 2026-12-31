/* ============================================================
 * settings.js - Settings.
 * Phones: a grouped menu, then one short page per setting with a back
 * button. Wide screens: main menu | settings menu | the open setting.
 * There is no Save button: each control saves when it changes, and
 * goes back to what the server has if saving fails.
 * ============================================================ */

(function () {
  "use strict";

  var S = {};
  window.Settings = S;
  var V = window.Views, esc = V.esc, icon = V.icon;

  Object.assign(V.PATHS, {
    person: '<circle cx="12" cy="8.500" r="3.500"/><path d="M5 20c.6-4 3.300-6 7-6s6.400 2 7 6"/>',
    link: '<path d="M10 14l4-4M8.500 11L6 13.500a3.200 3.200 0 0 0 4.500 4.500L13 15.500M15.500 13L18 10.500A3.200 3.200 0 0 0 13.500 6L11 8.500"/>',
    look: '<circle cx="12" cy="12" r="8"/><path d="M12 4a8 8 0 0 1 0 16z" fill="currentColor"/>',
    bell: '<path d="M6 16.500V11a6 6 0 0 1 12 0v5.500l1.500 1.500h-15zM10 20.500h4"/>',
    moon: '<path d="M19.500 14.500A8 8 0 0 1 9.500 4.500a8 8 0 1 0 10 10z"/>',
    parcel: '<path d="M4 8l8-4 8 4v8.500l-8 4-8-4zM4 8l8 4 8-4M12 12v8.500"/>',
    phone: '<rect x="7" y="3" width="10" height="18" rx="2.500"/><path d="M11 18h2"/>',
    save: '<path d="M12 4v10M8 10.500l4 4 4-4M5 16v3.500h14V16"/>',
    film: '<rect x="3.500" y="5" width="17" height="14" rx="2.500"/><path d="M8 5v14M16 5v14M3.500 12h17"/>',
    spark: '<path d="M12 4l1.900 5.100L19 11l-5.100 1.900L12 18l-1.900-5.100L5 11l5.100-1.900zM18.500 16v4M16.500 18h4"/>',
    tag: '<path d="M4 12.500V5h7.500L20 13.500 13.500 20z"/><circle cx="8.300" cy="9.300" r="1.200"/>',
    server: '<rect x="4" y="4.500" width="16" height="6" rx="2"/><rect x="4" y="13.500" width="16" height="6" rx="2"/><path d="M8 7.500h.1M8 16.500h.1"/>',
    stack: '<path d="M12 4l8 4-8 4-8-4zM4 12l8 4 8-4M4 16l8 4 8-4"/>',
    shield: '<path d="M12 3.500l7 2.500v5.500c0 4.500-3 7.500-7 9-4-1.500-7-4.500-7-9V6z"/>',
    help: '<circle cx="12" cy="12" r="8"/><path d="M9.700 9.800a2.400 2.400 0 1 1 3.300 2.300c-.7.3-1 .8-1 1.600M12 16.300h.1"/>',
    github: '<path transform="translate(2 2) scale(1.25)" fill="currentColor" stroke="none" d="M8 0C3.580 0 0 3.580 0 8c0 3.540 2.290 6.530 5.470 7.590.4.070.55-.17.55-.38 0-.19-.01-.82-.01-1.490-2.010.37-2.530-.49-2.690-.94-.09-.23-.48-.94-.82-1.130-.28-.15-.68-.52-.01-.53.63-.01 1.080.58 1.230.82.72 1.210 1.870.87 2.330.66.07-.52.28-.87.51-1.070-1.780-.2-3.640-.89-3.640-3.950 0-.87.31-1.590.82-2.150-.08-.2-.36-1.020.08-2.120 0 0 .67-.21 2.200.82.64-.18 1.320-.27 2-.27s1.360.09 2 .27c1.530-1.040 2.200-.82 2.200-.82.44 1.100.16 1.920.08 2.120.51.56.82 1.270.82 2.150 0 3.070-1.870 3.750-3.650 3.950.29.25.54.73.54 1.480 0 1.070-.01 1.930-.01 2.200 0 .21.15.46.55.38A8.010 8.010 0 0 0 16 8c0-4.420-3.580-8-8-8z"/>',
    clock: '<circle cx="12" cy="12" r="8"/><path d="M12 7.500V12l3 2"/>'
  });

  /* ------------------------------------------------------- building blocks */

  function row(label, small, right, cls) {
    return '<div class="row' + (cls ? " " + cls : "") + '"><div><b>' + label + "</b>" +
      (small ? "<small>" + small + "</small>" : "") + "</div>" + (right || "") + "</div>";
  }
  function tog(id, label, on) {
    return '<button class="tog" id="' + id + '" role="switch" aria-checked="' + !!on + '" aria-label="' + esc(label) + '"></button>';
  }
  function swRow(id, on, label, small) { return row(label, small, tog(id, label, on)); }
  function select(id, label, options, value) {
    return '<select class="fld" id="' + id + '" aria-label="' + esc(label) + '">' + options.map(function (o) {
      return '<option value="' + esc(o[0]) + '"' + (String(o[0]) === String(value) ? " selected" : "") + ">" + esc(o[1]) + "</option>";
    }).join("") + "</select>";
  }
  function note(kind, title, text, action) {
    return '<div class="card note ' + kind + '">' + icon(kind === "ok" ? "ok" : "warn") + "<div><b>" + title + "</b><small>" + text + "</small></div>" + (action || "") + "</div>";
  }
  function card(html) { return '<div class="card">' + html + "</div>"; }
  function acts(html) { return '<div class="acts">' + html + "</div>"; }
  var SAVES = '<p class="saved" role="status">Changes save as you make them.</p>';

  function savedMark(body) {
    var el = body.querySelector(".saved");
    if (!el) return;
    el.textContent = "Saved.";
    clearTimeout(savedMark.t);
    savedMark.t = setTimeout(function () { el.textContent = "Changes save as you make them."; }, 2500);
  }
  function why(e) {
    return e.status === 403 ? "Only an admin can change this." : e.message;
  }
  /* A switch: flips at once, saves, flips back if that fails. */
  function onSwitch(body, id, save) {
    var el = body.querySelector("#" + id);
    if (el) el.addEventListener("click", async function () {
      if (el.getAttribute("aria-busy")) return;
      var on = el.getAttribute("aria-checked") !== "true";
      el.setAttribute("aria-checked", String(on));
      el.setAttribute("aria-busy", "true");
      try {
        if (await save(on) === false) el.setAttribute("aria-checked", String(!on));
        else savedMark(body);
      } catch (e) {
        el.setAttribute("aria-checked", String(!on));
        UI.toast("Not saved. " + why(e), "bad");
      }
      el.removeAttribute("aria-busy");
    });
  }
  /* A field: saves when changed, puts the old value back on failure. */
  function onField(body, id, save) {
    var el = body.querySelector("#" + id);
    if (!el) return;
    var old = el.value;
    el.addEventListener("change", async function () {
      try { await save(el.value.trim()); old = el.value; savedMark(body); }
      catch (e) {
        el.value = old;
        el.dispatchEvent(new Event("input"));
        UI.toast("Not saved. " + why(e), "bad");
      }
    });
  }
  function onRange(body, id, unit) {
    var el = body.querySelector("#" + id), out = body.querySelector("#" + id + "Out");
    function show() { out.textContent = el.value + unit; }
    el.addEventListener("input", show);
    show();
  }
  function onClick(body, id, run) {
    var el = body.querySelector("#" + id);
    if (el) el.addEventListener("click", async function () {
      el.disabled = true;
      try { await run(el); } catch (e) { UI.toast(why(e), "bad"); }
      el.disabled = false;
    });
  }
  function isAdmin() { var u = UI.user(); return !!(u && u.role === "admin"); }

  /* ------------------------------------------------------- account */

  async function signin(body) {
    var s = await API.appSettings(), u = UI.user();
    body.innerHTML = card(row(esc((u && u.email) || "Not signed in"),
        u ? "You are signed in as " + (u.role === "admin" ? "an admin" : "a family member") : "") +
      swRow("accEnforce", s.enforce_auth, "Ask everyone to sign in", "If this is off, anyone on your Wi-Fi can see the cameras.")) +
      acts((u ? '<a class="btn" href="#/settings/password">Change password</a>' : "") + '<button class="btn" id="accOut">Sign out</button>') + SAVES;
    onSwitch(body, "accEnforce", async function (on) {
      if (!on && !await UI.confirm("Let anyone on your Wi-Fi in?",
        "Anyone on your home network could watch the cameras and open every clip without signing in.", "Turn off sign-in", true)) return false;
      await API.saveAppSettings({ enforce_auth: on });
    });
    onClick(body, "accOut", async function () {
      await API.signOutApp();
      UI.signedOut();
    });
  }

  async function blink(body) {
    async function draw(message, bad) {
      var s;
      try { s = await API.accountStatus(); }
      catch (e) {
        if (e.offline || e.status === 401) throw e;
        body.innerHTML = note("w", "The Blink account can't be managed here",
          e.status === 403 ? "Sign in as an admin, with “Ask everyone to sign in” turned on." : esc(e.message));
        return;
      }
      var needs = s.state === "needs_otp" || s.otp_required;
      /* A pending sign-in lives in the server's memory, so a restart
       * leaves a code request that no code can complete. */
      var pending = s.pending_otp !== false;
      var state = s.available === false ? ["off", "No session"] : s.state === "logged_in" ? ["", "Connected"]
        : needs ? (pending ? ["w", "Code needed"] : ["b", "Code expired"])
        : s.state === "error" ? ["b", "Sign-in problem"] : ["w", "Signed out"];
      var text = message || "";
      if (!text && s.credentials_rejected) { text = "Blink refused the email or password. They are kept in the server's settings file. Correct them there, then restart the server."; bad = true; }
      if (!text && needs && pending) text = "Blink has emailed a code to the Blink account. Check the spam folder too.";
      if (!text && needs && !pending) { text = "The server restarted, so that code no longer works. Ask for a new one."; bad = true; }
      if (!text && s.state !== "logged_in" && s.error) { text = s.error; bad = true; }
      var wait = s.relogin_available_in_s > 0 && !(needs && pending) ? Math.ceil(s.relogin_available_in_s / 60) : 0;
      body.innerHTML = card(row(esc(s.email || "Blink account"), "This server signs in to Blink with this account.",
          '<span><i class="dot ' + state[0] + '"></i> ' + state[1] + "</span>") +
        (needs && pending ? row("Code from Blink", "", '<input class="fld num" style="width:130px" id="otp" aria-label="Code from Blink" inputmode="numeric" autocomplete="one-time-code">') : "")) +
        (text ? '<p class="gap' + (bad ? " bad" : "") + '" role="status">' + esc(text) + "</p>" : "") +
        acts((needs && pending ? '<button class="btn pri" id="otpGo">Send code</button>' : "") +
          '<button class="btn" id="again"' + (wait ? " disabled" : "") + ">" +
          (wait ? "Sign in again in " + wait + " min" : needs && pending ? "Ask for a new code" : "Sign in again") + "</button>") +
        '<p class="saved">Use “Sign in again” if the cameras stop updating.</p>';
      onClick(body, "again", async function (b) {
        b.textContent = "Signing in…";
        try { await API.accountRelogin(null); }
        catch (e) {
          /* Reaching Blink's code step answers 401: that is success. */
          if (!(e.status === 401 && /one-time code/i.test(e.message))) { await draw(e.message, true); return; }
        }
        await draw();
      });
      async function sendCode() {
        var code = body.querySelector("#otp").value.trim();
        if (!code) { UI.toast("Type the code first", "bad"); return; }
        try { await API.accountRelogin(code); } catch (e) { await draw(e.message, true); return; }
        await draw();
      }
      onClick(body, "otpGo", sendCode);
      var otp = body.querySelector("#otp");
      if (otp) otp.addEventListener("keydown", function (ev) { if (ev.key === "Enter") sendCode(); });
    }
    await draw();
  }

  async function look(body) {
    body.innerHTML = card('<div class="row v"><b id="themeL">Theme</b><div class="seg" role="group" aria-labelledby="themeL">' +
      ["dark", "light"].map(function (t) {
        return '<button data-theme-set="' + t + '" aria-pressed="' + (UI.theme() === t) + '">' + V.cap(t) + "</button>";
      }).join("") + "</div></div>") + '<p class="saved">Kept on this device only.</p>';
    body.addEventListener("click", function (ev) {
      var b = ev.target.closest("[data-theme-set]");
      if (!b) return;
      UI.theme(b.getAttribute("data-theme-set"));
      body.querySelectorAll("[data-theme-set]").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
    });
  }

  var REPO = "https://github.com/nigeldouglass/blinklocal";

  async function about(body) {
    body.innerHTML = card(row("Version", "", '<span class="val">' + esc(UI.version()) + "</span>") +
      row("Updates", "The app checks for a new version whenever you come back to it. There is no need to clear Safari's cache.")) +
      acts('<button class="btn" id="upd">Check now</button>') +
      '<h3 class="sgrp">Source code</h3>' +
      card(row("BlinkLocal is open source", "The guide, the code and a place to report a problem are on GitHub.",
        '<a class="btn" href="' + REPO + '" target="_blank" rel="noopener noreferrer">' + icon("github") + "GitHub</a>"));
    onClick(body, "upd", async function () {
      if (await UI.checkVersion(true)) return;
      UI.toast("You have the newest version", "ok");
    });
  }

  /* ------------------------------------------------------- alerts */

  function failedNote(channels) {
    return channels.filter(function (c) { return c.on && c.failure; }).map(function (c) {
      return note("b", "The last alert didn't get through", esc(c.label) + ", " + esc(V.recent(c.failure.time)) + ". " + esc(c.failure.detail));
    }).join("");
  }
  function putMine(key, map) {
    return function (v) { var p = {}; p[key] = map ? map(v) : v; return API.putMyAlerts(p); };
  }

  async function alerts(body) {
    var mine = await API.myAlerts(), s = mine.settings;
    var groups = mine.groups.map(function (g) { return g.id; });

    /* Words from the AI's list, with any this person has added. */
    function words() {
      return mine.suggestions.concat(s.subjects.filter(function (x) { return groups.indexOf(x) < 0 && mine.suggestions.indexOf(x) < 0; }));
    }
    function chips() {
      return '<div class="alchips">' + words().map(function (w) {
        return '<button type="button" class="chip" data-word="' + esc(w) + '" aria-pressed="' + (s.subjects.indexOf(w) >= 0) + '">' + esc(V.cap(w)) + "</button>";
      }).join("") + "</div>";
    }
    function chosen() {
      return '<h3 class="sgrp">Tell me about</h3>' + card(mine.groups.map(function (g) {
          return swRow("nSub-" + g.id, s.subjects.indexOf(g.id) >= 0, esc(g.label));
        }).join("") +
        '<div class="row v"><div><b>Only some things</b><small>Tap the ones you want. You can add a word the AI uses as a tag.</small></div><div id="nWords">' + chips() + "</div>" +
        '<form class="addtag" id="nAdd"><input class="fld" aria-label="Word to add" placeholder="Such as fox" autocomplete="off" autocapitalize="none" maxlength="40"><button class="btn">Add</button></form></div>' +
        swRow("nUnsure", s.unsure, "Clips the AI couldn't check in time", "You get a plain motion alert instead. If this is off, a slow answer still reaches you, up to 20 minutes later."));
    }
    function pick(value, title, text) {
      return '<label class="pick"><input type="radio" name="nAbout" value="' + value + '"' + (s.about === value ? " checked" : "") + "><span><b>" + title + "</b><small>" + text + "</small></span></label>";
    }
    var lost = mine.channels.some(function (c) { return c.on && c.ready; }) ? "" : mine.channels.some(function (c) { return c.name === "ntfy" && !c.ready; })
      ? note("w", "Alerts have nowhere to go yet", "Set up the ntfy app on your phone to get them.", '<a class="btn" href="#/settings/phones">Set up</a>')
      : note("w", "Alerts have nowhere to go", mine.channels.length ? "Turn on a way to get them below." : "The alert service isn't set up on this server.");
    body.innerHTML = (s.enabled ? lost + failedNote(mine.channels) : "") +
      card(swRow("nEnabled", s.enabled, "Send me alerts", "These are your own choices. They don't change anyone else's.")) +
      (!s.enabled ? SAVES : '<h3 class="sgrp">Movement</h3><fieldset class="card" style="padding:0;margin-inline:0"><legend class="sr">Which movement</legend>' +
        pick("any", "Any movement", "The alert says what the AI saw. If the AI takes longer than 90 seconds, you get a plain motion alert.") +
        pick("chosen", "Only what I choose", "Sent once the AI has found it in the clip.") + "</fieldset>" +
        '<p class="muted alnote">After an alert, that camera stays quiet for 5 minutes unless something more important turns up, such as a person after a cat.</p>' +
        '<div id="nChosen"' + (s.about === "chosen" ? "" : " hidden") + ">" + chosen() + "</div>" +
        '<div class="gap"></div>' + card(swRow("nGroup", s.group_nearby, "One alert for nearby cameras", "When several cameras record movement within 2 minutes, you get one alert with the cameras known by then. Something more important still gets its own.") +
          (mine.channels.some(function (c) { return c.name === "ntfy" && c.on; }) ? swRow("nReplace", s.ntfy_updates, "My ntfy app is on Android",
            "Then the cameras that follow are added to the alert you already have. ntfy on an iPhone would show extra alerts, so leave this off there.") : "")) +
        '<h3 class="sgrp">Cameras</h3>' + card(window.AlertRules.camerasLink(mine)) +
        '<h3 class="sgrp">Also tell me</h3>' + card(swRow("nArmed", s.armed, "Cameras armed or disarmed") + swRow("nBattery", s.low_battery, "Low battery")) +
        (mine.channels.length ? '<h3 class="sgrp">How they reach me</h3>' + card(mine.channels.map(function (c) {
          return swRow("nCh-" + c.name, c.on, esc(c.label), c.ready ? "" : c.name === "ntfy" ? '<a href="#/settings/phones">Set up your phone</a>' :
            c.name === "homeassistant" ? '<a href="#/settings/homeassistant">Choose your devices</a>' : "Not set up yet");
        }).join("")) : "") + SAVES);

    onSwitch(body, "nEnabled", async function (on) {
      await API.putMyAlerts({ enabled: on });
      await alerts(body);
      body.querySelector("#nEnabled").focus();
    });
    onSwitch(body, "nUnsure", putMine("unsure"));
    onSwitch(body, "nGroup", putMine("group_nearby"));
    onSwitch(body, "nReplace", putMine("ntfy_updates"));
    onSwitch(body, "nArmed", putMine("armed"));
    onSwitch(body, "nBattery", putMine("low_battery"));
    async function saveSubjects(next) {
      s.subjects = (await API.putMyAlerts({ subjects: next })).settings.subjects;
    }
    function withWord(word, on) {
      return s.subjects.filter(function (x) { return x !== word; }).concat(on ? [word] : []);
    }
    groups.forEach(function (g) { onSwitch(body, "nSub-" + g, function (on) { return saveSubjects(withWord(g, on)); }); });
    mine.channels.forEach(function (c) {
      onSwitch(body, "nCh-" + c.name, function (on) { var p = {}; p[c.name] = on; return API.putMyAlerts({ channels: p }); });
    });
    body.querySelectorAll("[name=nAbout]").forEach(function (r) {
      r.addEventListener("change", async function () {
        try { await API.putMyAlerts({ about: r.value }); s.about = r.value; savedMark(body); }
        catch (e) { UI.toast("Not saved. " + why(e), "bad"); body.querySelector('[name=nAbout][value="' + s.about + '"]').checked = true; }
        body.querySelector("#nChosen").hidden = s.about !== "chosen";
      });
    });
    var list = body.querySelector("#nWords"), add = body.querySelector("#nAdd");
    if (!list) return;
    list.addEventListener("click", async function (ev) {
      var b = ev.target.closest("[data-word]");
      if (!b || b.disabled) return;
      var on = b.getAttribute("aria-pressed") !== "true";
      b.disabled = true;
      try { await saveSubjects(withWord(b.getAttribute("data-word"), on)); b.setAttribute("aria-pressed", String(on)); savedMark(body); }
      catch (e) { UI.toast("Not saved. " + why(e), "bad"); }
      b.disabled = false;
      b.focus();
    });
    add.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      var input = add.querySelector("input"), word = input.value.trim().toLowerCase();
      if (!word) return;
      try { await saveSubjects(withWord(word, true)); input.value = ""; list.innerHTML = chips(); savedMark(body); }
      catch (e) { UI.toast("Not saved. " + why(e), "bad"); }
    });
  }

  async function quiet(body) {
    var q = (await API.myAlerts()).settings.quiet_hours;
    body.innerHTML = card(swRow("nQuiet", q.enabled, "Pause my alerts overnight", "Nothing is sent to you between these times. Other people still get theirs.") +
      row("From", "", '<input class="fld" type="time" id="nFrom" aria-label="Quiet hours start" value="' + esc(q.start || "23:00") + '">') +
      row("Until", "", '<input class="fld" type="time" id="nUntil" aria-label="Quiet hours end" value="' + esc(q.end || "06:30") + '">')) + SAVES;
    function put(k) {
      return function (v) {
        if (v === "") throw new Error("Choose a time.");
        var p = {}; p[k] = v;
        return API.putMyAlerts({ quiet_hours: p });
      };
    }
    onSwitch(body, "nQuiet", put("enabled"));
    onField(body, "nFrom", put("start"));
    onField(body, "nUntil", put("end"));
  }

  /* The clipboard needs https; the older way still works on http. */
  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); return true; } catch (e) { /* the older way */ }
    var t = document.createElement("textarea");
    t.value = text;
    t.readOnly = true;
    t.style.cssText = "position:fixed;top:0;opacity:0;font-size:16px";
    document.body.appendChild(t);
    t.select();
    t.setSelectionRange(0, text.length);
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { /* ok stays false */ }
    t.remove();
    return ok;
  }

  var PHONE_STEPS = {
    iphone: ["Install <b>ntfy</b> from the App Store, open it and allow notifications.",
      "Tap <b>+</b>. For the topic name, paste the <b>Topic</b> below.",
      "Turn on <b>Use another server</b>, paste the <b>Server</b> below and tap <b>Subscribe</b>.",
      "Type the <b>User name</b> and <b>Password</b> below, then tap <b>Subscribe</b> again.",
      "Come back here and send a test alert."],
    android: ["Install <b>ntfy</b> from Google Play or F-Droid, open it and allow notifications.",
      "Tap <b>+</b>. For the topic name, paste the <b>Topic</b> below.",
      "Tick <b>Use another server</b>, paste the <b>Server</b> below and tap <b>Subscribe</b>.",
      "Type the <b>User name</b> and <b>Password</b> below, then tap <b>Log in</b>.",
      "If ntfy asks about battery optimisation, tap <b>Fix now</b>. Otherwise alerts can stop arriving.",
      "Come back here and send a test alert."]
  };

  async function phones(body) {
    var got = await Promise.all([API.myPhone(), API.notifStatus()]);
    /* Fetched now because an iPhone only copies straight after a tap. */
    var p = got[0], password = p.set_up ? (await API.myPhonePassword()).password : "", kind = /android/i.test(navigator.userAgent) ? "android" : "iphone";
    function field(id, label, value) {
      return row(label, '<span id="' + id + '" class="copyval">' + esc(value) + "</span>", '<button class="btn" data-copy="' + id + '" aria-label="Copy ' + label.toLowerCase() + '">Copy</button>');
    }
    function warnings() {
      return (got[1].ntfy_reachable ? "" : note("b", "Alerts can't be sent", "The alert service (ntfy) is not answering.")) +
        (p.reachable_from_phones ? "" : note("w", "No phone can connect yet", "The alert service only accepts connections from the computer it runs on. " +
          (isAdmin() ? "Set NTFY_BIND=0.0.0.0 in the server's .env file, then start the containers again." : "Ask the person who looks after this app to open it to phones.")));
    }
    function paint() {
      if (!p.set_up) {
        body.innerHTML = warnings() + card(row("Get alerts on your phone", "Alerts come through a free app called ntfy. You get your own private sign-in for it, so nobody else sees your alerts.")) +
          acts('<button class="btn pri" id="phMake">Set up my phone</button>') + window.HomeScreen.howTo(kind);
        onClick(body, "phMake", async function () {
          p = await API.setUpMyPhone();
          password = (await API.myPhonePassword()).password;
          paint();
        });
        return;
      }
      body.innerHTML = warnings() + '<div class="seg phkind" role="group" aria-label="Kind of phone"><button data-kind="iphone">iPhone</button><button data-kind="android">Android</button></div>' +
        '<ol class="card steps" id="phSteps"></ol>' +
        '<div id="phLate"></div>' +
        '<h3 class="sgrp">What to type in</h3>' + card(field("phTopic", "Topic", p.topic) + field("phServer", "Server", p.server) + field("phUser", "User name", p.username) +
          row("Password", '<span id="phPass" class="copyval">Hidden</span>', '<span class="acts" style="margin:0"><button class="btn" id="phShow">Show</button><button class="btn" id="phCopyPass">Copy</button></span>')) +
        '<p class="saved">These only let a phone read your own alerts. You can use them on more than one phone.</p>' +
        acts('<button class="btn pri" id="phTest">Send a test alert</button><button class="btn" id="phNew">Replace password</button>') + '<div id="phHome"></div>';
      drawKind();
      onClick(body, "phShow", async function (b) {
        var out = body.querySelector("#phPass"), hide = b.textContent === "Hide";
        out.textContent = hide ? "Hidden" : password;
        b.textContent = hide ? "Show" : "Hide";
      });
      onClick(body, "phCopyPass", async function () {
        copied(await copyText(password), "phPass");
      });
      onClick(body, "phTest", async function () {
        var r = await API.testMyAlerts();
        if (r.sent === false) throw new Error("The test alert was not sent. " + r.channels.filter(function (c) { return c.failure; }).map(function (c) { return c.failure; }).join(" "));
        UI.toast("Test alert sent. It shows on phones that finished the steps.", "ok");
      });
      onClick(body, "phNew", async function () {
        if (!await UI.confirm("Replace the password?", "Phones that use the old one stop getting alerts. Type the new one into ntfy on each of them straight away.", "Replace", true)) return;
        password = (await API.newPhonePassword()).password;
        body.querySelector("#phPass").textContent = password;
        body.querySelector("#phShow").textContent = "Hide";
        UI.toast("Password replaced. In ntfy, open Settings and change the user's password there.", "ok");
      });
    }
    function copied(ok, id) {
      if (ok) { UI.toast("Copied", "ok"); return; }
      var el = body.querySelector("#" + id);
      if (id === "phPass") { el.textContent = password; body.querySelector("#phShow").textContent = "Hide"; }
      getSelection().selectAllChildren(el);
      UI.toast("Couldn't copy it. Press and hold the text to copy it yourself.", "bad");
    }
    function drawKind() {
      body.querySelectorAll("[data-kind]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-kind") === kind)); });
      body.querySelector("#phSteps").innerHTML = PHONE_STEPS[kind].map(function (t) { return "<li>" + t + "</li>"; }).join("");
      body.querySelector("#phHome").innerHTML = window.HomeScreen.howTo(kind);
      body.querySelector("#phLate").innerHTML = kind === "iphone" && !p.instant_on_iphone
        ? note("w", "iPhone alerts can arrive late", "They may take from minutes to hours, or wait until you open ntfy. Apple only wakes the app when ntfy's own server on the internet asks it to, and this server is set not to contact it." +
          (isAdmin() ? " To change that, set NTFY_UPSTREAM=https://ntfy.sh in the server's .env file. ntfy.sh then gets a message number and a scrambled topic name for each alert, but not its words or picture." : "")) : "";
    }
    body.addEventListener("click", async function (ev) {
      var b = ev.target.closest("[data-kind],[data-copy]");
      if (!b) return;
      if (b.hasAttribute("data-kind")) { kind = b.getAttribute("data-kind"); drawKind(); return; }
      var id = b.getAttribute("data-copy");
      copied(await copyText(body.querySelector("#" + id).textContent), id);
    });
    paint();
  }

  async function everyone(body) {
    if (!isAdmin()) { body.innerHTML = '<p class="saved">Only an admin can see this.</p>'; return; }
    var got = await Promise.all([API.notifSettings(), API.alertPeople(), API.notifStatus()]);
    var level = got[0].battery_threshold_pct, steps = [10, 20, 30, 40];
    if (steps.indexOf(level) < 0) steps.push(level);
    body.innerHTML = (got[2].ntfy_reachable ? "" : note("b", "Alerts can't be sent", "The alert service (ntfy) is not answering.")) +
      card(row("Low battery level", "Used when a camera reports a percentage. Most only report OK or low.",
        select("nLevel", "Low battery level", steps.sort(function (a, b) { return a - b; }).map(function (n) { return [n, n + "%"]; }), level))) + SAVES +
      '<h3 class="sgrp">Who gets alerts</h3>' + card(got[1].people.map(function (p) {
        var on = p.enabled && !p.disabled && p.channels.length;
        return row(esc(p.name), p.disabled ? "This account is disabled" : !p.enabled ? "Has turned alerts off" : !p.channels.length ? "Has no phone set up" :
          esc(p.channels.join(", ")) + (p.failing ? ". The last alert didn't get through" : ""), '<span class="val"><i class="dot ' + (on ? (p.failing ? "b" : "") : "off") + '"></i> ' + (on ? "On" : "Off") + "</span>");
      }).join("") || row("No accounts yet")) + '<p class="saved">Each person chooses their own alerts when they sign in.</p>';
    onField(body, "nLevel", function (v) { return API.putNotifSettings({ battery_threshold_pct: parseInt(v, 10) }); });
  }

  /* ------------------------------------------------------- cameras and clips */

  async function pictures(body) {
    var s = await API.camThumbSettings();
    body.innerHTML = card(swRow("camThumbAuto", s.auto, "Update every day", "Takes a new picture from each camera") +
      row("Time", "", '<input class="fld" type="time" id="camThumbTime" aria-label="Time of day" value="' + esc(s.time || "06:00") + '">') +
      row("Take the picture from", "A live picture uses some battery.",
        select("camThumbSource", "Take the picture from", [["live", "The camera, live"], ["latest_clip", "The latest clip"]], s.source || "live"))) +
      acts('<button class="btn" id="camThumbRun">Update all now</button>') + SAVES +
      (s.last_run ? '<p class="muted">Last automatic update: ' + esc(/^\d{4}-\d{2}-\d{2}$/.test(s.last_run) ? s.last_run.split("-").reverse().join("/") : V.recent(s.last_run) || s.last_run) + "</p>" : "");
    onSwitch(body, "camThumbAuto", function (on) { return API.putCamThumbSettings({ auto: on }); });
    onField(body, "camThumbTime", function (v) {
      if (!v) throw new Error("Choose a time.");
      return API.putCamThumbSettings({ time: v });
    });
    onField(body, "camThumbSource", function (v) { return API.putCamThumbSettings({ source: v }); });
    onClick(body, "camThumbRun", async function () {
      await API.runCamThumbs();
      UI.toast("Taking a new picture from each camera. This can take a few minutes.", "ok");
    });
  }

  async function saving(body) {
    var s = await API.recordingSettings(), auto = s.auto_cache || {}, cache = s.cache || {};
    body.innerHTML = card(swRow("recAuto", auto.enabled !== false, "Copy new clips to this server",
        "They then open straight away and get tags. If this is off, a clip is copied when you open it.") +
      (cache.max_gb ? row("Space for copies", "When this is full, the oldest copies go first. Clips that are no longer on the USB drive are kept.", '<span class="val">' + esc(cache.max_gb) + " GB</span>") : "")) + SAVES;
    onSwitch(body, "recAuto", function (on) { return API.saveRecordingSettings({ auto_cache: { enabled: on } }); });
  }

  async function clipPictures(body) {
    var s = (await API.clipSettings()).thumbnail || {};
    body.innerHTML = card(swRow("thumbAuto", s.auto, "Make a picture for each new clip") +
      row("Take it from", "If nothing moves, the set time is used.",
        select("thumbMode", "Take the picture from", [["movement", "Most movement"], ["time", "A set time"]], s.mode)) +
      row("Set time", "Seconds into the clip", '<input class="fld num" type="number" id="thumbOffset" aria-label="Seconds into the clip" min="0" max="30" step="0.5" inputmode="decimal" value="' + esc(s.offset_seconds) + '">') +
      swRow("thumbShort", s.short_clips_midpoint, "Use the middle of short clips", "For clips under 6 seconds")) +
      acts('<button class="btn" id="regenAll">Make all pictures again</button>') + SAVES +
      '<p class="muted">Changes here are for new clips. The pictures you already have stay as they are until you make them again.</p>';
    onSwitch(body, "thumbAuto", function (on) { return API.putClipSettings({ thumbnail: { auto: on } }); });
    onField(body, "thumbMode", function (v) { return API.putClipSettings({ thumbnail: { mode: v } }); });
    onSwitch(body, "thumbShort", function (on) { return API.putClipSettings({ thumbnail: { short_clips_midpoint: on } }); });
    onField(body, "thumbOffset", function (raw) {
      var v = parseFloat(raw);
      if (!isFinite(v) || v < 0 || v > 30) throw new Error("Choose a number from 0 to 30.");
      return API.putClipSettings({ thumbnail: { offset_seconds: v } });
    });
    onClick(body, "regenAll", async function () {
      var r = await API.regenThumbnails();
      UI.toast("Making pictures again for " + r.queued + (r.queued === 1 ? " clip" : " clips") +
        (r.uncached ? ". " + r.uncached + " are not on this server yet" : ""), "ok");
    });
  }

  /* ------------------------------------------------------- long jobs
   *
   * Both run on the server and carry on if the page closes; the screen
   * only polls while it is open. */

  var poll = null;
  S.onLeave = function () { if (poll) { clearInterval(poll); poll = null; } };
  function watch(body, every, read, paint, running) {
    S.onLeave();
    poll = setInterval(async function () {
      var st;
      if (!body.isConnected) { S.onLeave(); return; }
      try { st = await read(); } catch (e) { return; /* next tick */ }
      if (!body.isConnected) return;
      if (!running(st)) S.onLeave();
      paint(st);
    }, every);
  }
  function pct(a, b) { return b ? Math.max(0, Math.min(100, Math.round(a / b * 100))) : 0; }
  function stateWord(st) {
    return { starting: "Starting", running: "Running", stopping: "Stopping", done: "Finished",
             stopped: "Stopped", failed: "Failed" }[st && st.state] || (st && st.running ? "Running" : "Not running");
  }
  function progress(label, small, n, total) {
    return row(label, small, '<span class="val">' + n + " of " + total + "</span>") +
      '<div class="bar" role="progressbar" aria-label="' + esc(label) + '" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + pct(n, total) + '"><i style="width:' + pct(n, total) + '%"></i></div>';
  }
  function failureText(f) {
    return typeof f === "string" ? f : (f && ((f.id ? "clip " + f.id + ": " : "") + (f.error || f.clip_id || ""))) || "no reason given";
  }

  var GAPS = [[15, "15 seconds"], [30, "30 seconds"], [45, "45 seconds"], [60, "1 minute"], [120, "2 minutes"], [300, "5 minutes"], [600, "10 minutes"]];
  async function moments(body) {
    function keep(saved) { var u = UI.user(); u.preferences = Object.assign({}, u.preferences, saved); }
    body.innerHTML = card(swRow("momOn", V.momentsOn(), "Play grouped clips as one video", "Clips close together play one after another. If this is off, a group opens as a list of clips.") +
      swRow("momCams", V.acrossOn(), "Group clips from different cameras", "Clips from every camera around the same time are grouped together. If this is off, each camera has its own groups.") +
      '<div class="row gapline"><div><b>Group clips up to ' + select("momGap", "How far apart grouped clips can be", GAPS, V.momentGap()) + " apart</b><small>From the end of one clip to the start of the next.</small></div></div>") + SAVES +
      '<p class="muted">Clips are only joined while you watch or share them, so nothing extra is kept. When you share a moment from several cameras, you can choose one video or one per camera. These are your own settings and don\'t change them for anyone else.</p>';
    onSwitch(body, "momOn", async function (on) {
      keep(await API.savePreferences({ moments: on }));
    });
    onSwitch(body, "momCams", async function (on) {
      keep(await API.savePreferences({ moments_cameras: on }));
      V.regroup();
    });
    body.querySelector("#momGap").addEventListener("change", async function () {
      var el = this;
      el.disabled = true;
      try {
        keep(await API.savePreferences({ moments_gap: Number(el.value) }));
        V.regroup();
        savedMark(body);
      } catch (e) { el.value = V.momentGap(); UI.toast(e.message, "bad"); }
      el.disabled = false;
    });
  }

  async function sharing(body) {
    function running(st) { return st.state === "running"; }
    function paint(st) {
      var fails = st.failures || [];
      body.innerHTML = card(row("Copies for sharing", "Each new clip gets a copy that plays in Messages. The original stays as it is.", '<span class="val">' + stateWord(st) + "</span>") +
        (st.total ? progress("Copies made", st.failed ? st.failed + " could not be made" : "", st.done || 0, st.total) : "")) +
        (fails.length ? note("b", fails.length + (fails.length === 1 ? " copy" : " copies") + " could not be made", "Last one: " + esc(failureText(fails[fails.length - 1]))) : "") +
        (isAdmin() ? acts(running(st) ? '<button class="btn" id="svStop">Stop</button>' : '<button class="btn" id="svStart">Make missing copies</button>')
          : '<p class="saved">Only an admin can start this.</p>');
      onClick(body, "svStart", async function () {
        await API.startShareVariants();
        var now = await API.shareVariantsStatus();
        paint(now);
        if (running(now)) follow(); else UI.toast("Every clip already has a copy", "ok");
      });
      onClick(body, "svStop", async function () { await API.stopShareVariants(); paint(await API.shareVariantsStatus()); });
    }
    function follow() { watch(body, 2500, API.shareVariantsStatus, paint, running); }
    var st = await API.shareVariantsStatus();
    paint(st);
    if (running(st)) follow();
  }

  /* ------------------------------------------------------- AI */

  var put = function (key, map) {
    return function (v) { var p = {}; p[key] = map ? map(v) : v; return API.putAiSettings(p); };
  };
  var whole = function (v) { return parseInt(v, 10); };

  async function ai(body) {
    var s = await API.aiSettings();
    var models = (s.models || []).map(function (m) { return [m.name, (m.label || m.name) + (m.service ? " (" + m.provider + ")" : "")]; });
    if (!models.some(function (m) { return m[0] === s.default_model; }) && models.length) models.unshift(["", "None chosen"]);
    body.innerHTML = card(swRow("aiAutoTag", s.auto_tag_new_clips !== false, "Tag new clips", "The AI writes a sentence and picks tags for each clip.") +
      '<div class="row v"><b>How sure the AI must be: <output id="aiMinConfOut"></output></b><small>Tags it is less sure about are left off.</small>' +
      '<input type="range" id="aiMinConf" aria-label="How sure the AI must be" min="0" max="100" step="5" value="' + esc(s.min_tag_confidence != null ? s.min_tag_confidence : 70) + '"></div>' +
      row("What the AI looks at", "The full clip takes longer and shows it the movement.",
        select("aiFrameMode", "What the AI looks at", [["full_clip", "Full clip"], ["thumbnail", "One picture"]], s.frame_mode === "full_clip" ? "full_clip" : "thumbnail")) +
      (models.length ? '<div class="row v"><label for="aiDefault"><b>Model</b></label>' + select("aiDefault", "Model", models, s.default_model) + "</div>"
        : row("Model", "None set up yet", '<a class="btn" href="#/settings/addmodel">Add</a>')) +
      '<div class="row v"><label for="aiNotes"><b>About your cameras</b><small>Told to the AI with every clip. Say where the cameras are and which animals visit.</small></label>' +
      '<textarea class="fld" id="aiNotes" rows="5" maxlength="1000"></textarea></div>') + SAVES;
    body.querySelector("#aiNotes").value = s.camera_notes || "";
    onField(body, "aiNotes", put("camera_notes"));
    onSwitch(body, "aiAutoTag", put("auto_tag_new_clips"));
    onRange(body, "aiMinConf", "%");
    onField(body, "aiMinConf", put("min_tag_confidence", whole));
    onField(body, "aiFrameMode", put("frame_mode"));
    onField(body, "aiDefault", askIfOnline(s.models || [], put("default_model")));
  }

  async function vocab(body) {
    var s = await API.aiSettings();
    var lists = { tag_vocabulary: s.tag_vocabulary || [], blocked_tags: s.blocked_tags || [] };
    function shown(key) {
      return key === "blocked_tags" ? lists[key] : lists[key].filter(function (t) { return lists.blocked_tags.indexOf(t) < 0; });
    }
    function part(key, title, text, label) {
      return (title ? '<h3 class="sgrp">' + title + "</h3>" : "") + '<p class="muted" style="margin-bottom:12px">' + text + "</p>" +
        '<form class="addtag" data-list="' + key + '" style="margin:0 0 14px"><input class="fld" aria-label="' + label + '" placeholder="' + label + '" autocomplete="off" autocapitalize="none" maxlength="40"><button class="btn pri">Add</button></form>' +
        '<div class="tags">' + shown(key).map(function (t) {
          return '<span class="tag" style="border-style:solid">' + esc(V.cap(t)) + '<button data-list="' + key + '" data-vdel="' + esc(t) + '" aria-label="Remove ' + esc(t) + '">×</button></span>';
        }).join("") + "</div>";
    }
    function paint() {
      body.innerHTML = part("tag_vocabulary", "", "The AI picks from these. It can use another word when none of them fits.", "New tag") +
        part("blocked_tags", "Never use", "The AI leaves these off new clips. You can still add them to a clip yourself.", "Word to leave out") + SAVES;
    }
    async function save(change) {
      try { await API.putAiSettings(change); Object.assign(lists, change); paint(); savedMark(body); return true; }
      catch (e) { UI.toast("Not saved. " + why(e), "bad"); return false; }
    }
    paint();
    body.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      var key = ev.target.getAttribute("data-list"), t = ev.target.querySelector("input").value.trim().toLowerCase(), change = {};
      if (!t) return;
      if (shown(key).indexOf(t) >= 0) { UI.toast("That tag is already there"); return; }
      if (lists[key].indexOf(t) < 0) change[key] = lists[key].concat(t);
      /* A word can't be on both lists. */
      if (key === "tag_vocabulary" && lists.blocked_tags.indexOf(t) >= 0) change.blocked_tags = lists.blocked_tags.filter(function (x) { return x !== t; });
      if (await save(change)) body.querySelector('form[data-list="' + key + '"] input').focus();
    });
    body.addEventListener("click", async function (ev) {
      var b = ev.target.closest("[data-vdel]");
      if (!b) return;
      var key = b.getAttribute("data-list"), t = b.getAttribute("data-vdel"), before = {}, change = {};
      before[key] = lists[key];
      change[key] = lists[key].filter(function (x) { return x !== t; });
      if (await save(change)) UI.toast(V.cap(t) + " removed", "", { label: "Undo", run: function () { save(before); } });
    });
  }

  async function server(body) {
    var s = await API.aiSettings();
    body.innerHTML = card('<div class="row v"><label for="aiServer"><b>AI server address</b></label>' +
        '<input class="fld" type="url" id="aiServer" autocomplete="off" autocapitalize="none" spellcheck="false" value="' + esc(s.ai_server_url || "") + '"></div>' +
      row("Connection", "", '<span class="val" id="aiConn" role="status">Not tested</span>') +
      row("Clips tagged at once", "More is faster but works the server harder.", select("aiTagConcurrency", "Clips tagged at once", [[1, "1"], [2, "2"], [3, "3"], [4, "4"]], s.tag_concurrency || 2)) +
      '<div class="row v"><b>Pictures sent per clip: <output id="aiMaxFramesOut"></output></b><small>For “Full clip”. More gives a closer look and takes longer.</small>' +
      '<input type="range" id="aiMaxFrames" aria-label="Pictures sent per clip" min="2" max="60" step="1" value="' + esc(s.max_frames || 60) + '"></div>') +
      acts('<button class="btn" id="aiTest">Test connection</button>') + SAVES;
    onField(body, "aiServer", put("ai_server_url"));
    onField(body, "aiTagConcurrency", put("tag_concurrency", whole));
    onRange(body, "aiMaxFrames", "");
    onField(body, "aiMaxFrames", put("max_frames", whole));
    onClick(body, "aiTest", async function () {
      var out = body.querySelector("#aiConn"), now = await API.aiSettings();
      var name = now.default_model || ((now.models || [])[0] || {}).name;
      if (!name) throw new Error("Add a model first.");
      out.textContent = "Testing…";
      try {
        var r = await API.testAiModel(name);
        out.innerHTML = '<i class="dot ' + (r.pictures === false ? "w" : "") + '"></i> ' + esc(r.message);
      } catch (e) { out.innerHTML = '<i class="dot b"></i> No answer'; throw e; }
    });
  }

  async function models(body) {
    var s = await API.aiSettings();
    body.innerHTML = card((s.models || []).map(function (m) {
      var used = m.id === s.default_model || m.name === s.default_model;
      return '<div class="model"><div><b>' + esc(m.label || m.name) + "</b><small>" +
        (used ? "In use" : "") + (used && m.provider ? " · " : "") + esc(m.provider || "") + "</small><small>" +
        (m.service ? "Online service" : esc(m.endpoint || "Uses the AI server address")) + (m.api_key_env_ref ? " · key saved" : "") + "</small></div>" +
        '<button class="btn" data-atest="' + esc(m.name) + '" aria-label="Test ' + esc(m.name) + '">Test</button>' +
        '<a class="btn" href="#/settings/editmodel~' + encodeURIComponent(m.name) + '" aria-label="Edit ' + esc(m.name) + '">Edit</a>' +
        '<button class="btn" data-adel="' + esc(m.name) + '" aria-label="Remove ' + esc(m.name) + '">Remove</button></div>';
    }).join("") || row("No models yet")) + acts('<a class="btn" href="#/settings/addmodel">Add a model</a>') +
      searchModel(s);
    onField(body, "aiSearch", function (v) { return API.putAiSettings({ search_model: v }); });
    body.onclick = async function (ev) {
      var del = ev.target.closest("[data-adel]"), test = ev.target.closest("[data-atest]");
      var b = del || test;
      if (!b) return;
      b.disabled = true;
      try {
        if (test) {
          b.textContent = "Testing…";
          var r = await API.testAiModel(test.getAttribute("data-atest"));
          UI.toast(r.message, r.pictures === false ? "bad" : "ok");
        } else if (await UI.confirm("Remove this model?", del.getAttribute("data-adel") + " is taken off the list. You can add it again later.", "Remove", true)) {
          await API.deleteAiModel(del.getAttribute("data-adel"));
          UI.toast("Model removed", "ok");
          await models(body);
          return;
        }
      } catch (e) { UI.toast(why(e), "bad"); }
      b.disabled = false;
      if (test) b.textContent = "Test";
    };
  }

  /* Only models at home are offered: a search never leaves the house. */
  function searchModel(s) {
    var home = (s.models || []).filter(function (m) { return !m.service; });
    if (!home.length) return "";
    return '<div class="card gap"><div class="row v"><label for="aiSearch"><b>Search by description</b></label>' +
      "<small>The library also shows clips like the words you type. That needs no AI. An embedding model on your own AI server can find more; other kinds won’t work.</small>" +
      select("aiSearch", "Search by description", [["", "Words only"]].concat(home.map(function (m) { return [m.name, m.name]; })), s.search_model || "") + "</div></div>" + SAVES;
  }

  async function editModel(body, name) {
    var m = ((await API.aiSettings()).models || []).filter(function (x) { return x.name === name; })[0];
    if (!m) { location.replace("#/settings/models"); return; }
    modelForm(body, m);
  }

  function onlineNote(label) {
    return label + " gets pictures from your clips, the camera's name and the time, and what you wrote about your cameras. It may charge for each clip.";
  }

  function askIfOnline(models, save) {
    return async function (name) {
      var m = models.filter(function (x) { return x.name === name; })[0];
      if (m && m.service && !(await UI.confirm("Send clips to " + m.provider + "?", onlineNote(m.provider), "Use it"))) throw new Error("The model stays as it was.");
      return save(name);
    };
  }

  /* One form to add a model (m is null) or change one. */
  async function modelForm(body, m) {
    var ai = await API.aiSettings(), services = ai.services || [], was = (m && m.service) || "";
    function field(id, label, hint, ph, type) {
      return '<label for="' + id + '"><span>' + label + "</span>" + '<input class="fld" id="' + id + '" type="' + (type || "text") + '" autocomplete="' + (type ? "new-password" : "off") + '" autocapitalize="none" spellcheck="false" placeholder="' + (ph || "") + '">' +
        '<small class="muted" style="font-weight:400">' + hint + "</small></label>";
    }
    body.innerHTML = '<form class="card formgrid" style="padding-top:14px">' +
      '<label for="mService"><span>Where it runs</span>' + select("mService", "Where it runs", [["", "At home"]].concat(services.map(function (x) { return [x.id, x.label]; })), was) + "</label>" +
      '<p id="mNote" class="card fldwarn" hidden></p>' +
      field("mName", "Model name", "Exactly as the service lists it. It must be able to read pictures.") +
      '<div id="mPick"><button type="button" class="btn" id="mList">Choose from a list</button></div>' +
      '<div id="mHome" class="formgrid" style="padding:0">' + field("mProvider", "Provider", "A label for you, such as omlx") +
      field("mEndpoint", "Address", "Leave empty to use the AI server address. It must be on your home network.", "http://") + "</div>" +
      field("mKey", "API key", "", "", "password") +
      '<div><button class="btn pri">' + (m ? "Save changes" : "Add model") + "</button></div></form>";
    var $ = function (id) { return body.querySelector("#" + id); };
    var FIELDS = { mName: "name", mProvider: "provider", mEndpoint: "endpoint" };
    if (m) Object.keys(FIELDS).forEach(function (id) { $(id).value = m[FIELDS[id]] || ""; });
    function labelOf(id) { return (services.filter(function (x) { return x.id === id; })[0] || {}).label; }
    function shape() {
      var to = $("mService").value, saved = m && m.api_key_env_ref && to === was;
      $("mHome").hidden = !!to;
      $("mNote").hidden = !to;
      $("mNote").textContent = to ? onlineNote(labelOf(to)) : "";
      $("mKey").nextElementSibling.textContent = saved ? "A key is saved. Type a new one to replace it."
        : to ? "From your account with " + labelOf(to) + ". It is kept on this server and never shown again." : "Leave empty if your AI server doesn't need one.";
    }
    $("mService").addEventListener("change", shape);
    shape();
    modelPicker(body, m);
    body.querySelector("form").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      var model = { service: $("mService").value }, button = body.querySelector(".btn.pri"), key = $("mKey").value.trim();
      Object.keys(FIELDS).forEach(function (id) { model[FIELDS[id]] = $(id).value.trim(); });
      if (model.service) { delete model.provider; delete model.endpoint; }
      if (key) model.api_key = key;
      if (!model.name) { UI.toast("Type the model name first", "bad"); return; }
      button.disabled = true;
      try {
        if (!(m && m.name === ai.default_model && model.service && model.service !== was) ||
            await UI.confirm("Send clips to " + labelOf(model.service) + "?", "This model is in use. " + onlineNote(labelOf(model.service)), "Use it")) {
          await (m ? API.updateAiModel(m.name, model) : API.addAiModel(model));
          UI.toast(m ? "Model saved" : model.service ? "Model added. Choose it under Tags and summaries to use it." : "Model added", "ok");
          location.hash = "#/settings/models";
        }
      } catch (e) { UI.toast(why(e), "bad"); }
      button.disabled = false;
    });
  }

  /* The service's own list of models. Asked for only on a tap, because it
   * contacts the service. Typing the name works without it. */
  function modelPicker(body, m) {
    var $ = function (id) { return body.querySelector("#" + id); }, box = $("mPick"), button = $("mList");
    function clear() { while (box.lastChild !== button) box.removeChild(box.lastChild); }
    function say(text) { clear(); box.insertAdjacentHTML("beforeend", '<p class="muted" role="status" style="margin:8px 0 0">' + esc(text) + "</p>"); }
    /* A list from one place says nothing about another. */
    ["mService", "mEndpoint", "mKey"].forEach(function (id) { $(id).addEventListener("change", clear); });
    button.addEventListener("click", async function () {
      var from = [$("mService").value, $("mEndpoint").value.trim(), $("mKey").value.trim()].join("\n"), list;
      button.disabled = true;
      say("Getting the list…");
      try {
        list = (await API.availableAiModels({ service: $("mService").value, endpoint: $("mEndpoint").value.trim(), api_key: $("mKey").value.trim(), name: m ? m.name : "" })).models;
        if (from !== [$("mService").value, $("mEndpoint").value.trim(), $("mKey").value.trim()].join("\n")) clear();
        else if (!list.length) say("The list is empty. Type the name instead.");
        else {
          clear();
          box.insertAdjacentHTML("beforeend", '<div style="margin-top:8px">' + select("mChoice", "Models to choose from", [["", list.length === 1 ? "1 model: choose it here" : list.length + " models: choose one"]].concat(list.map(function (x) {
            return [x.id, (x.label === x.id ? x.id : x.label + " (" + x.id + ")") + (x.pictures === false ? ", can’t read pictures" : "")];
          })), "") + "</div>");
          $("mChoice").addEventListener("change", function () { if (this.value) $("mName").value = this.value; });
          $("mChoice").focus();
        }
      } catch (e) { say(why(e).replace(/\.?$/, ". ") + "You can still type the name."); }
      button.disabled = false;
    });
  }

  /* Tags and summary share a line: one model call returns both. */
  var BF_PHASES = [
    { key: "downloaded", label: "Clips copied to this server" },
    { key: "frames", label: "Pictures taken from clips" },
    { key: "tagged", label: "Tags and summaries written" }
  ];
  var BF_MODES = [
    { id: "backfill", title: "Only clips with no tags", text: "The quickest choice." },
    { id: "refresh", title: "Improve every clip's tags", text: "Keeps what is there, adds anything missing and improves the summary." },
    { id: "redo", title: "Start again on every clip", text: "Clears the AI's tags and summaries and writes new ones. Tags you added stay." }
  ];

  async function older(body) {
    var total = null;
    function running(st) { return !!(st && st.running); }
    function describe(st) {
      if (st.running && st.chosen) return "Looking again at the clips chosen in the Library";
      if (st.running) return { redo: "Starting again on every clip", refresh: "Improving every clip's tags" }[st.mode] || "Tagging clips with no tags";
      if (st.state === "failed") return st.last_error || "The job failed.";
      if (st.state === "stopped") return "Clips already done keep their new tags.";
      return st.state === "done" && st.finished_at ? "Finished " + V.recent(st.finished_at) : "";
    }
    function paint(st) {
      var run = running(st), fails = st.failures || [], phases = st.phases || {};
      body.innerHTML =
        (run || st.total ? card(row(stateWord(st), esc(describe(st))) +
          progress("Clips finished", [st.failed ? st.failed + " failed" : "", st.will_retry ? st.will_retry + " will be tried again" : ""].filter(Boolean).join(", "), st.done || 0, st.total || 0) +
          (run ? BF_PHASES.map(function (p) { return progress(p.label, "", Math.min(phases[p.key] || 0, st.total || 0), st.total || 0); }).join("") : "")) : "") +
        (fails.length ? note("b", fails.length + (fails.length === 1 ? " clip" : " clips") + " could not be tagged", "Last one: " + esc(failureText(fails[fails.length - 1]))) : "") +
        (!isAdmin() ? '<p class="saved">Only an admin can start this.</p>' : run ? acts('<button class="btn" id="bfStop">Stop</button>') :
          '<fieldset class="card' + (st.total ? " gap" : "") + '" style="padding:0;margin-inline:0"><legend class="sr">Which clips</legend>' + BF_MODES.map(function (m, i) {
            return '<label class="pick"><input type="radio" name="bf" value="' + m.id + '"' + (i ? "" : " checked") + "><span><b>" + m.title + "</b><small>" + m.text +
              (i && total ? " Goes through all " + total + " clips." : "") + "</small></span></label>";
          }).join("") + "</fieldset>" + acts('<button class="btn pri" id="bfStart">Start</button>')) +
        '<p class="saved">You can keep using the app while this runs.</p>';
      onClick(body, "bfStart", async function () {
        var mode = body.querySelector("[name=bf]:checked").value;
        if (mode === "refresh" && !await UI.confirm("Improve every clip's tags?", "The AI looks at " + (total ? "all " + total : "every") + " clips again. This can take hours.", "Start")) return;
        if (mode === "redo" && !await UI.confirm("Start again on every clip?", "This replaces the AI's tags and summaries on " + (total ? "all " + total : "every") +
          " clips. The old ones can't be brought back. Tags you added yourself stay.", "Start again", true)) return;
        var now = await API.startAiBackfill(null, mode);
        paint(now);
        follow();
      });
      onClick(body, "bfStop", async function () {
        paint(await API.stopAiBackfill());
        UI.toast("Stopping after the clip it is on");
      });
    }
    function follow() { watch(body, 3000, API.aiBackfillStatus, paint, running); }
    var got = await Promise.all([API.aiBackfillStatus(), API.clips({ limit: 1 }).catch(function () { return {}; })]);
    total = got[1].total || null;
    paint(got[0]);
    if (running(got[0])) follow();
  }

  /* ------------------------------------------------------- the menu */

  var SECTIONS = [
    { id: "signin", group: "Account", icon: "person", title: "Sign-in", text: "Who can open this app", words: "password account sign out email", draw: signin },
    { id: "blink", group: "Account", icon: "link", title: "Blink account", text: "The connection to your cameras", words: "code otp login session", draw: blink },
    { id: "look", group: "Account", icon: "look", title: "Appearance", text: "Dark or light", words: "theme colour", draw: look },
    { id: "about", group: "Account", icon: "refresh", title: "About this app", text: "Version, updates and GitHub", words: "app version safari cache update reload source code repo bug issue", draw: about },
    { id: "alerts", group: "Alerts", icon: "bell", title: "What to alert", text: "Your own choice of cameras and subjects", words: "notifications push person vehicle animal hedgehog package low battery armed motion snooze pause group nearby", draw: alerts },
    { id: "alertcams", group: "Alerts", icon: "cameras", title: "Alerts by camera", text: "Turn one off, pause it, or choose differently", words: "snooze pause mute camera zone", draw: function (b) { return window.AlertRules.cameras(b); } },
    { id: "packages", group: "Alerts", icon: "parcel", title: "Packages", text: "Alerts for deliveries, on cameras you choose", words: "package parcel delivery courier post front door", draw: function (b) { return window.AlertRules.packages(b); } },
    { id: "unusual", group: "Alerts", icon: "warn", title: "Unusual activity", text: "People at odd hours, animals that stop coming", words: "night person midnight hedgehog missing absent strange", draw: function (b) { return window.AlertRules.unusual(b); } },
    { id: "quiet", group: "Alerts", icon: "moon", title: "Quiet hours", text: "Pause your alerts overnight", words: "night time notifications", draw: quiet },
    { id: "phones", group: "Alerts", icon: "phone", title: "Phone set-up", text: "Alerts, and an icon on your home screen", words: "install app certificate trust ntfy topic push subscribe iphone android password test", draw: phones },
    { id: "everyone", group: "Alerts", icon: "server", admin: true, title: "Alerts for everyone", text: "Low battery level and who gets alerts", words: "family people battery", draw: everyone },
    { id: "pictures", group: "Cameras and clips", icon: "picture", title: "Camera pictures", text: "When they update", words: "thumbnail still daily time", draw: pictures },
    { id: "photos", group: "Cameras and clips", icon: "photos", admin: true, title: "Regular photos", text: "Photos at set times, kept by day", words: "schedule hourly daily timelapse season nest battery keep storage", draw: function (b) { return window.Photos.settings(b); } },
    { id: "saving", group: "Cameras and clips", icon: "save", title: "Saving clips", text: "Copy new clips to this server", words: "cache download space nas", draw: saving },
    { id: "clippics", group: "Cameras and clips", icon: "film", title: "Clip pictures", text: "The still shown for each clip", words: "thumbnail offset seconds movement motion", draw: clipPictures },
    { id: "moments", group: "Cameras and clips", icon: "library", title: "Moments", text: "Play grouped clips as one video", words: "stitch join group combine cameras together export", draw: moments },
    { id: "sharing", group: "Cameras and clips", icon: "share", title: "Copies for sharing", text: "Clips that play in Messages", words: "variant iphone send", draw: sharing },
    { id: "armschedule", group: "Cameras and clips", icon: "shield", title: "Arming schedule", text: "Arm and disarm at set times", words: "disarm motion detection weekly timer", draw: function (b) { return window.Arming.schedule(b); } },
    { id: "ai", group: "AI", icon: "spark", title: "Tags and summaries", text: "What the AI writes for each clip", words: "confidence model frames", draw: ai },
    { id: "vocab", group: "AI", icon: "tag", title: "Tags the AI can use", text: "Add or remove words", words: "vocabulary", draw: vocab },
    { id: "server", group: "AI", icon: "server", title: "AI server", text: "Address, test and speed", words: "connection concurrency frames url", draw: server },
    { id: "models", group: "AI", icon: "stack", title: "Models", text: "Add, edit, test or remove", words: "provider key endpoint search embedding", draw: models },
    { id: "older", group: "AI", icon: "clock", title: "Tag older clips", text: "Go back over clips already saved", words: "backfill refresh redo", draw: older },
    { id: "homeassistant", group: "Smart home", icon: "home", title: "Home Assistant", text: "Alerts, sensors and automations", words: "phone notify speaker token connect mobile app", draw: function (b) { return window.HomeAssistant.page(b); } },
    { id: "alertcam", parent: "alertcams", title: "Camera", draw: function (b, name) { return window.AlertRules.camera(b, name); } },
    { id: "applehome", group: "Smart home", icon: "home", admin: true, title: "Apple Home", text: "Cameras, sensors and live view in Home", words: "homekit iphone siri bridge pairing code qr token", draw: function (b) { return window.AppleHome.page(b); } },
    { id: "armtime", parent: "armschedule", title: "Scheduled time", draw: function (b, id) { return window.Arming.timeForm(b, id); } },
    { id: "addmodel", parent: "models", title: "Add a model", draw: function (body) { return modelForm(body, null); } },
    { id: "editmodel", parent: "models", title: "Edit model", draw: editModel }
  ];
  S.SECTIONS = SECTIONS;
  /* For settings pages kept in their own files. */
  S.parts = { row: row, swRow: swRow, card: card, note: note, acts: acts, SAVES: SAVES,
              onSwitch: onSwitch, onField: onField, onClick: onClick, isAdmin: isAdmin };
  /* The building blocks, for settings pages in their own files. */
  S.kit = { row: row, tog: tog, swRow: swRow, select: select, note: note, card: card, acts: acts, SAVES: SAVES,
            onSwitch: onSwitch, onField: onField, onClick: onClick, why: why, copy: copyText };
  function find(id) { return SECTIONS.filter(function (s) { return s.id === id; })[0] || null; }

  var query = "";
  function menu(currentId) {
    var words = query.toLowerCase().split(/\s+/).filter(Boolean), html = "", group = "";
    SECTIONS.forEach(function (s) {
      if (!s.group || (s.admin && !isAdmin())) return;
      var hay = [s.group, s.title, s.text, s.words].join(" ").toLowerCase();
      if (!words.every(function (w) { return hay.indexOf(w) >= 0; })) return;
      if (s.group !== group) {
        html += (group ? "</div>" : "") + '<h2 class="sgrp">' + s.group + '</h2><div class="card slist">';
        group = s.group;
      }
      html += '<a href="#/settings/' + s.id + '"' + (s.id === currentId ? ' aria-current="page"' : "") + '><span class="tile">' + icon(s.icon) +
        "</span><span><b>" + s.title + "</b><small>" + s.text + "</small></span>" + icon("fwd", "chev") + "</a>";
    });
    return html ? html + "</div>" : '<div class="card empty gap"><p style="margin:0">No setting matches that.</p></div>';
  }
  function menuPart(box, id) {
    box.innerHTML = '<label class="search">' + icon("search") + '<span class="sr">Search settings</span><input id="setFind" type="search" placeholder="Search settings" autocomplete="off" value="' + esc(query) + '"></label><div id="setMenu"></div>';
    var list = box.querySelector("#setMenu");
    list.innerHTML = menu(id);
    box.querySelector("#setFind").addEventListener("input", function () { query = this.value; list.innerHTML = menu(current); });
  }
  var current = null;

  async function openSection(root, s, wide, detail) {
    var back = s.parent ? "#/settings/" + s.parent : wide ? "" : "#/settings";
    root.innerHTML = '<div class="subhead' + (wide ? " w" : "") + '">' +
      (back ? '<a class="btn ic round" href="' + back + '" aria-label="Back to ' + esc(s.parent ? find(s.parent).title : "Settings") + '">' + icon("back") + "</a>" : "") +
      (wide ? "<h2>" : "<h1>") + s.title + (wide ? "</h2>" : "</h1>") + '</div><div class="setbody"><p class="muted" role="status">Loading…</p></div>';
    var body = root.querySelector(".setbody");
    try { await s.draw(body, detail); }
    catch (e) {
      if (e.offline || e.status === 401) throw e;
      body.innerHTML = note("b", "This setting can't be shown", esc(why(e)));
    }
  }

  S.render = async function (root, id, wide) {
    S.onLeave();
    /* "editmodel~name" opens one setting for one thing. */
    var cut = (id || "").indexOf("~"), detail = cut > 0 ? id.slice(cut + 1) : null;
    var s = find(cut > 0 ? id.slice(0, cut) : id);
    if (!wide) {
      current = null;
      if (s) { await openSection(root, s, false, detail); return; }
      query = "";
      root.innerHTML = "<h1>Settings</h1><div></div>";
      menuPart(root.lastChild, null);
      return;
    }
    s = s || find("alerts");
    current = s.parent || s.id;
    /* The menu stays put while the setting beside it changes. */
    if (!root.querySelector(".setg")) {
      root.innerHTML = '<h1>Settings</h1><div class="setg gap"><nav aria-label="Settings"></nav><section></section></div>';
      menuPart(root.querySelector("nav"), current);
    } else root.querySelector("#setMenu").innerHTML = menu(current);
    var chosen = root.querySelector('#setMenu [aria-current]'), box = root.querySelector(".setg > nav");
    if (chosen && box.scrollHeight > box.clientHeight) {
      var gap = chosen.getBoundingClientRect(), frame = box.getBoundingClientRect();
      if (gap.top < frame.top || gap.bottom > Math.min(frame.bottom, window.innerHeight)) box.scrollTop += gap.top - frame.top - 120;
    }
    var fresh = document.createElement("section");
    root.querySelector(".setg > section").replaceWith(fresh);
    await openSection(fresh, s, true, detail);
  };
})();
