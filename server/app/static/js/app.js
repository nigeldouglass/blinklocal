/* ============================================================
 * app.js - the shell: menu, theme, routing, sign-in, messages,
 * updates, and the Home screen.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, esc = V.esc, icon = V.icon;
  var UI = window.UI = {};
  var main = document.getElementById("main");
  var notices = document.getElementById("notices");

  /* ------------------------------------------------------- menu */

  var ROUTES = [
    { id: "home", label: "Home" },
    { id: "cameras", label: "Cameras" },
    { id: "library", label: "Library" },
    { id: "settings", label: "Settings" }
  ];
  /* Pages that belong under a menu entry, and addresses from before
   * Live and Devices were joined. */
  var UNDER = { live: "cameras", clip: "library", gone: "library", timeline: "library", diary: "library",
                highlights: "library", photos: "cameras", season: "cameras" };
  var MOVED = { devices: "#/cameras" };

  document.querySelectorAll("#side nav, #tabs").forEach(function (nav) {
    nav.innerHTML = ROUTES.map(function (r) {
      return '<a href="#/' + r.id + '" data-view="' + r.id + '">' + icon(r.id) + "<span>" + r.label + "</span></a>";
    }).join("");
  });
  function markActive(route) {
    var on = UNDER[route] || route;
    document.querySelectorAll("[data-view]").forEach(function (a) {
      if (a.getAttribute("data-view") === on) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });
    var r = ROUTES.filter(function (x) { return x.id === on; })[0];
    document.title = (r ? r.label + " · " : "") + "BlinkLocal";
  }

  var wideMQ = window.matchMedia("(min-width: 960px)");
  function isWide() { return wideMQ.matches; }
  wideMQ.addEventListener("change", function () {
    /* Turning a tablet must not cut off a live picture. */
    if (parseHash().route !== "live") render();
  });

  /* ------------------------------------------------------- theme */

  UI.theme = function (t) {
    var root = document.documentElement;
    if (t) {
      root.setAttribute("data-theme", t);
      try { localStorage.setItem("blinkTheme", t); } catch (e) {}
      document.querySelector('meta[name="theme-color"]').content = t === "light" ? "#F3F4F6" : "#0F1216";
    }
    return root.getAttribute("data-theme");
  };
  if (UI.theme() === "light") UI.theme("light");

  /* ------------------------------------------------------- messages */

  UI.toast = function (msg, kind, action) {
    var el = document.createElement("div");
    el.className = "toast " + (kind || "");
    el.textContent = msg;
    if (action) {
      var b = document.createElement("button");
      b.textContent = action.label;
      b.addEventListener("click", function () { el.remove(); action.run(); });
      el.appendChild(b);
    }
    var box = document.getElementById("toasts");
    while (box.children.length > 2) box.firstChild.remove();
    box.appendChild(el);
    setTimeout(function () { el.remove(); }, action ? 7000 : kind === "bad" ? 6000 : 3500);
  };

  /* Resolves true only when the named button is pressed. */
  UI.confirm = function (title, text, yes, danger) {
    return new Promise(function (done) {
      var d = document.createElement("dialog");
      d.setAttribute("aria-labelledby", "dlgT");
      d.innerHTML = '<form method="dialog"><h2 id="dlgT">' + esc(title) + "</h2><p>" + esc(text) + '</p><div class="acts">' +
        '<button class="btn" value="no">Cancel</button><button class="btn ' + (danger ? "danger" : "pri") + '" value="yes">' + esc(yes) + "</button></div></form>";
      document.body.appendChild(d);
      d.addEventListener("close", function () { done(d.returnValue === "yes"); d.remove(); });
      d.showModal();
    });
  };

  /* A small box with one button for each answer. Null when it is closed.
   * options: [{ id, title }] */
  UI.choose = function (title, options) {
    return new Promise(function (done) {
      var d = document.createElement("dialog");
      d.className = "choose";
      d.setAttribute("aria-labelledby", "dlgT");
      d.innerHTML = '<form method="dialog"><h2 id="dlgT">' + esc(title) + "</h2>" + options.map(function (o) {
        return '<button class="btn wide" value="' + esc(o.id) + '">' + esc(o.title) + "</button>";
      }).join("") + '<button class="linkb" value="">Cancel</button></form>';
      document.body.appendChild(d);
      d.addEventListener("close", function () { done(d.returnValue || null); d.remove(); });
      d.showModal();
    });
  };

  /* iOS only opens the share sheet from a secure address, so over http
   * the Share button can only save. Offer the https one; the dismissal
   * lasts for the session. */
  (function secureAddressBanner() {
    var ios = V.liveIsIOS(navigator.userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    if (!ios || window.isSecureContext) return;
    try { if (sessionStorage.getItem("blink-https-hint") === "off") return; } catch (e) {}
    var bar = document.createElement("div");
    bar.id = "httpsHint";
    bar.className = "card note w";
    bar.innerHTML = icon("warn") + "<div><b>Sharing clips needs the secure address</b><small>Open " + esc(API.httpsOrigin()) +
      ". This phone must trust the BlinkLocal certificate first.</small></div>" +
      '<button class="btn" id="httpsHintGo">Open it</button><button class="btn" id="httpsHintX">Not now</button>';
    if (window.HomeScreen.open()) {   /* another address would open over the app, not in it */
      bar.querySelector("small").textContent = "This icon uses the plain address. In Safari, open " + API.httpsOrigin() + " and add that to your home screen instead.";
      bar.querySelector("#httpsHintGo").remove();
    }
    notices.appendChild(bar);
    if (!window.HomeScreen.open()) bar.querySelector("#httpsHintGo").addEventListener("click", function () {
      location.href = API.httpsOrigin() + location.pathname + location.hash;
    });
    bar.querySelector("#httpsHintX").addEventListener("click", function () {
      try { sessionStorage.setItem("blink-https-hint", "off"); } catch (e) {}
      bar.remove();
    });
  })();

  /* ------------------------------------------------------- updates
   *
   * A tab or Home Screen app can stay open for days and would keep
   * running the code it started with. So compare versions on coming
   * back to it, on moving between pages and every few minutes, and
   * reload when the server has a newer one. */

  var MY_VERSION = document.querySelector('meta[name="app-version"]').content;
  var lastCheck = Date.now(), checking = null;
  UI.version = function () { return MY_VERSION; };

  function midTask() {
    var el = document.activeElement;
    return parseHash().route === "live" || !!document.querySelector("dialog[open]") ||
      !!(el && /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName)) ||
      [].some.call(document.querySelectorAll("video"), function (v) { return !v.paused; });
  }
  function offerReload() {
    if (document.getElementById("updateNote")) return;
    var bar = document.createElement("div");
    bar.id = "updateNote";
    bar.className = "card note ok";
    bar.innerHTML = icon("refresh") + "<div><b>A new version is ready</b><small>Reloading takes a moment.</small></div><button class=\"btn pri\">Reload</button>";
    bar.querySelector("button").addEventListener("click", function () { location.reload(); });
    notices.appendChild(bar);
  }
  /* Resolves true when the server has a newer version. */
  UI.checkVersion = async function (asked) {
    if (API.MOCK || /__/.test(MY_VERSION)) return false;
    if (!asked && Date.now() - lastCheck < 60000) return false;
    lastCheck = Date.now();
    if (!checking) checking = API.version().finally(function () { checking = null; });
    var now;
    try { now = await checking; }
    catch (e) { if (asked) throw new Error("The server can't be reached."); return false; }
    if (!now || now === MY_VERSION) return false;
    /* One automatic reload per version, so a page that keeps coming
     * back old asks instead of looping. */
    var tried = null;
    try { tried = sessionStorage.getItem("blink-reloaded"); } catch (e) { tried = now; }
    if (asked || (!midTask() && tried !== now)) {
      try { sessionStorage.setItem("blink-reloaded", now); } catch (e) {}
      location.reload();
    } else offerReload();
    return true;
  };
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") UI.checkVersion();
  });
  setInterval(function () { if (document.visibilityState === "visible") UI.checkVersion(); }, 5 * 60000);
  window.addEventListener("pageshow", function (ev) {
    if (!ev.persisted) return;      /* restored by the back button */
    lastCheck = 0;
    UI.checkVersion();
    if (parseHash().route === "live") render();
  });

  /* ------------------------------------------------------- sign-in */

  var APP_USER = null;   /* {email, name, role} once signed in */
  var AUTH_OK = null;    /* null = not checked yet */
  UI.user = function () { return APP_USER; };
  UI.signedOut = function () {
    AUTH_OK = null;
    APP_USER = null;
    V.forget();
    render();
  };

  async function ensureAuth() {
    if (AUTH_OK === null) {
      try {
        var me = await API.me();
        AUTH_OK = !!(me && me.authenticated);
        APP_USER = (me && me.user) || null;
      } catch (e) {
        if (e.offline) throw e;
        AUTH_OK = false;
      }
    }
    return AUTH_OK;
  }

  function renderOffline(root) {
    root.innerHTML = '<div class="card empty gap"><h2>The server can\'t be reached</h2><p>Check that the Mac it runs on is switched on, and that you are on your home Wi-Fi.</p>' +
      '<button class="btn pri" id="offlineRetry">Try again</button></div>';
    root.querySelector("#offlineRetry").addEventListener("click", function () { AUTH_OK = null; render(); });
  }

  function renderSignIn(root) {
    document.title = "Sign in · BlinkLocal";
    root.innerHTML =
      '<form class="login"><img class="logo" src="/static/icons/logo.svg" alt="" width="56" height="56"><h1>Sign in to your cameras</h1>' +
      '<p class="sub">Use the email and password for this home server.</p>' +
      '<label for="liEmail">Email</label><input class="fld" id="liEmail" type="email" autocomplete="username" spellcheck="false">' +
      '<label for="liPass">Password</label><div class="pw"><input class="fld" id="liPass" type="password" autocomplete="current-password" style="padding-right:76px">' +
      '<button type="button" id="liShow" aria-label="Show password">Show</button></div>' +
      '<p class="err" id="liErr" role="alert" hidden></p><button class="btn pri" id="liBtn">Sign in</button>' +
      '<p class="muted gap">Forgotten it? Ask whoever set up the server.</p></form>';
    var $ = function (s) { return root.querySelector(s); };
    var err = $("#liErr"), btn = $("#liBtn"), pass = $("#liPass");
    $("#liShow").addEventListener("click", function () {
      var show = pass.type === "password";
      pass.type = show ? "text" : "password";
      this.textContent = show ? "Hide" : "Show";
      this.setAttribute("aria-label", show ? "Hide password" : "Show password");
    });
    root.querySelector("form").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      var email = $("#liEmail").value.trim();
      err.hidden = true;
      if (!email || !pass.value) {
        err.textContent = "Enter your email and password.";
        err.hidden = false;
        return;
      }
      btn.disabled = true;
      btn.textContent = "Signing in…";
      try {
        var res = await API.signIn(email, pass.value);
        AUTH_OK = true;
        APP_USER = (res && res.user) || null;
        render();
      } catch (e) {
        err.textContent = e.message;
        err.hidden = false;
        btn.disabled = false;
        btn.textContent = "Sign in";
      }
    });
    $("#liEmail").focus();
  }

  /* ------------------------------------------------------- routing */

  function parseHash() {
    var parts = (location.hash || "#/home").replace(/^#\/?/, "").split("/");
    var arg = null;
    try { arg = parts[1] ? decodeURIComponent(parts[1]) : null; } catch (e) { /* bad address */ }
    return { route: parts[0] || "home", arg: arg };
  }

  var seq = 0, lastRoute = null;
  var left = {};          /* how far down the diary was */
  var split = null;       /* the wide Library: {box, list, pane} */
  var settingsRoot = null;

  function newPage(cls) {
    var root = document.createElement("div");
    root.className = cls || "wrap";
    main.replaceChildren(root);
    return root;
  }

  /* Wide screens: the list stays put and only the clip beside it
   * changes, so the search, filters and scroll position survive. */
  async function showSplit(clipId) {
    if (!split || !split.box.isConnected) {
      var box = newPage("split");
      box.innerHTML = '<div class="a"></div><div class="b"><div class="card empty">Choose a clip to watch it here.</div></div>';
      split = { box: box, list: null };
      split.list = await V.library(box.querySelector(".a"), { current: clipId });
      if (!box.isConnected) return;
    }
    if (!split.list) return;
    var id = clipId || split.list.first();
    if (!id) return;
    split.list.mark(id);
    var pane = document.createElement("div");
    pane.className = "b";
    split.box.querySelector(".b").replaceWith(pane);
    await V.clipDetail(pane, id, true);
  }

  async function render() {
    var my = ++seq, loc = parseHash(), from = lastRoute;
    if (MOVED[loc.route] || (loc.route === "live" && !loc.arg)) { location.replace(MOVED[loc.route] || "#/cameras"); return; }
    if (from === "library" && !isWide()) V.libPlace.y = render.y || 0;
    if (from === "diary") left[from] = render.y || 0;
    if (loc.route !== "clip") V.back = null;
    /* The timeline keeps its place only between the Library and a clip. */
    if (from === null || (loc.route !== "library" && loc.route !== "clip")) V.timelineToday();
    V.onLeave();                        /* a live picture stops; a recording saves */
    window.Settings.onLeave();          /* long jobs carry on, polling stops */
    if (from === "settings") V.forgetAi();      /* it may have been set up there */
    lastRoute = loc.route;
    markActive(loc.route);
    var root = null;
    try {
      var ok = await ensureAuth();
      if (my !== seq) return;
      document.body.classList.toggle("signed-out", !ok);
      if (!ok) { split = settingsRoot = null; renderSignIn(newPage()); return; }
      var staying = isWide() && ((split && split.box.isConnected && UNDER[loc.route] !== "cameras" && (loc.route === "clip" || loc.route === "library")) ||
        (loc.route === "settings" && settingsRoot && settingsRoot.isConnected && settingsRoot.querySelector(".setg")));
      if (!staying) window.scrollTo(0, 0);
      switch (loc.route) {
        case "home": await UI.home(root = newPage()); break;
        case "cameras": await V.cameras(root = newPage()); break;
        case "live": await V.live(root = newPage(), loc.arg); break;
        case "library":
          if (isWide()) await showSplit(null);
          else {
            root = newPage();
            await V.library(root);
            if (from === "clip" && my === seq) window.scrollTo(0, V.libPlace.y);
          }
          break;
        case "clip":
          if (isWide()) await showSplit(loc.arg);
          else await V.clipDetail(root = newPage(), loc.arg);
          break;
        case "photos":
        case "season": await window.Photos[loc.route](root = newPage(), loc.arg); break;
        case "gone": await Keep.page(root = newPage()); break;
        case "timeline":                 /* now part of the Library page */
          V.showDay(loc.arg);
          split = null;
          location.replace("#/library");
          return;
        case "diary":
          await V[loc.route](root = newPage(), loc.arg, from === "clip");
          if (from === "clip" && my === seq) window.scrollTo(0, left[loc.route] || 0);
          break;
        case "highlights": await V.highlights(root = newPage(), loc.arg); break;
        case "settings":
          if (!staying) settingsRoot = newPage();
          await window.Settings.render(settingsRoot, loc.arg, isWide());
          break;
        default: location.replace("#/home"); return;
      }
    } catch (e) {
      if (my !== seq) return;
      if (e && e.offline) { renderOffline(newPage()); return; }
      if (e && e.status === 401) { AUTH_OK = null; APP_USER = null; if (from !== "retry401") { lastRoute = "retry401"; render(); } return; }
      root = newPage();
      root.innerHTML = '<div class="card empty gap"><h2>This page could not be loaded</h2><p>' + esc(e.message) + '</p><button class="btn pri">Try again</button></div>';
      root.querySelector("button").addEventListener("click", render);
    }
    if (API.MOCK && !document.getElementById("mockNote")) {
      notices.insertAdjacentHTML("beforeend", '<div class="card note w" id="mockNote">' + icon("warn") +
        "<div><b>Demo data</b><small>Nothing here is from your cameras. Remove ?mock=1 from the address to leave.</small></div></div>");
    }
    fillStatus();
  }
  /* The list's position, noted before the browser moves the page. */
  main.addEventListener("click", function () { render.y = window.scrollY; }, true);
  window.addEventListener("hashchange", function () {
    render();
    main.focus({ preventScroll: true });
    UI.checkVersion();
  });

  /* The line at the foot of the side menu. One failure at start-up can
   * be Blink catching its breath, so try once more. */
  var statusRetry = null;
  async function fillStatus() {
    var el = document.getElementById("sideStatus");
    if (!isWide() || document.body.classList.contains("signed-out")) return;
    clearTimeout(statusRetry);
    try {
      var s = V.sawStatus(await API.status()), cams = s.cameras || [];
      var on = cams.filter(function (c) { return c.online !== false; }).length;
      var bad = s.logged_in === false;
      el.innerHTML = '<a href="#/settings/health" title="System health"><i class="dot' + (bad ? " b" : on < cams.length ? " w" : "") + '"></i>' +
        (bad ? "Not signed in to Blink" : on === cams.length ? on + (on === 1 ? " camera" : " cameras") + " online" : on + " of " + cams.length + " cameras online") + "</a>";
    } catch (e) {
      el.innerHTML = '<i class="dot b"></i>No answer from the server';
      statusRetry = setTimeout(fillStatus, 4000);
    }
  }

  /* ------------------------------------------------------- Home */

  var BLOCKED_MIN = 5;      /* clips in two days before Home mentions it */

  /* Grey shapes in place of what is still loading. */
  function waiting() {
    function bar(w, h) { return '<i class="sk" style="width:' + w + ";height:" + h + 'px"></i>'; }
    var pic = '<i class="sk sp"></i>', row = '<div class="clip">' + pic + '<span class="t">' + bar("50%", 14) + bar("70%", 12) + bar("30%", 20) + "</span></div>";
    var seen = '<section><div class="sec"><h2>Latest sightings</h2></div><div class="lead">' + pic + '<span class="lt">' + bar("40%", 18) + bar("55%", 12) + bar("85%", 14) +
      '</span></div><div class="rows">' + row + row + (isWide() ? row : "") + "</div></section>";
    return '<p class="sr" role="status">Loading</p><div class="homeg" aria-hidden="true">' + seen +
      (isWide() ? '<section><div class="sec"><h2>Watch live</h2></div><div class="home-live">' + pic + pic + pic + pic + "</div></section>" : "") + "</div>";
  }

  UI.home = async function (root) {
    function head(sync) {
      return '<div class="head"><div><h1>Home</h1><p class="sub">' + V.longDay(new Date()) + "</p>" + (sync ? '<p class="synced">' + Sync.line() + "</p>" : "") + "</div>" + (sync ? Sync.button() : "") + "</div>";
    }
    root.innerHTML = head() + waiting();
    function optional(e) { if (e && (e.offline || e.status === 401)) throw e; return null; }
    var got = await Promise.all([API.status().then(V.sawStatus).catch(optional), V.loadClips(true).catch(optional), V.pictureTimes(), Keep.notice(),
      API.systemHealthProblems().catch(optional)]);
    var status = got[0], clips = got[1], times = got[2];
    var cams = (status && status.cameras) || [], sm = (status && status.sync_module) || {};
    var admin = !!(UI.user() && UI.user().role === "admin"), signedIn = status && status.logged_in !== false;

    /* Before the first Blink sign-in there is nothing else to show. */
    if (status && !signedIn && !cams.length && !(clips && clips.length)) {
      root.innerHTML = head() + '<div id="homeSign">' + BlinkSignIn.ask() + "</div>";
      if (!admin) return;
      var account = await API.accountStatus().catch(optional);
      if (account && root.isConnected) BlinkSignIn.draw(root.querySelector("#homeSign"), account, function () { V.forget(); render(); });
      return;
    }

    /* ---- problems first ---- */
    var problems = "";
    function problem(title, text, href, label, attrs) {
      problems += '<div class="card note w">' + icon("warn") + "<div><b>" + esc(title) + "</b>" + (text ? "<small>" + esc(text) + "</small>" : "") + "</div>" +
        (href ? '<a class="linkb" href="' + href + '"' + (attrs || "") + ">" + label + icon("fwd") + "</a>" : "") + "</div>";
    }
    if (!status) problem("Camera status is not available", "The server did not answer.", "#/home", "Try again", " data-again");
    else if (!signedIn && admin) {
      problem("Not signed in to Blink", status.state === "needs_otp" ? "Blink has sent a code. Enter it to carry on."
        : status.error || "The connection dropped. Sign in again.", "#/settings/blink", "Sign in");
    } else if (!signedIn) problem("Not signed in to Blink", "Ask the person who set up BlinkLocal to sign in.");
    cams.filter(function (c) { return c.online === false; }).forEach(function (c) {
      problem("The " + c.name + " camera is offline", "Check it is near the sync module and has working batteries.", "#/cameras", "Cameras");
    });
    cams.forEach(function (c) {
      if (V.battery(c).low) problem("Change the " + c.name + " batteries", "", "#/cameras", "Cameras");
    });
    if (sm.drive_ejected) problem(sm.drive_ejected === "yes" ? "The USB drive is ejected" : "Don't take the USB drive out yet",
      sm.drive_ejected === "yes" ? "Cameras can't save clips to it until it is back in use." : "Blink was asked to eject it but has not confirmed that it has.", admin ? "#/settings/usbdrive" : "#/cameras", "Details");
    if (sm.local_storage_full) problem("The USB drive is full", "New clips can't be saved. Make space with the Blink app.", "#/cameras", "Details");
    /* Found by the server's own watch. It leaves out what is above. */
    ((got[4] && got[4].problems) || []).forEach(function (p) {
      if (p.kind !== "blink" || signedIn) problem(p.title, p.message, "#/settings/health", "Details");
    });
    if (clips) {
      var recent = clips.filter(function (c) { return Date.now() - new Date(c.timestamp).getTime() < 48 * 3600000 && V.isBlocked(c); });
      var blocked = {};
      recent.forEach(function (c) { var n = String(c.camera || "").trim(); blocked[n] = (blocked[n] || 0) + 1; });
      Object.keys(blocked).filter(function (n) { return blocked[n] >= BLOCKED_MIN; }).forEach(function (n) {
        problem("Check the " + n + " camera", blocked[n] + " clips from the last 2 days say its view was blocked.",
          "#/library", "See clips", ' data-blocked="' + esc(n) + '"');
      });
    }

    problems += got[3];

    /* ---- cameras and storage ---- */
    function storage() {
      function line(label, text, dot) { return "<div><dt>" + label + "</dt><dd>" + (dot === undefined ? "" : '<i class="dot ' + dot + '"></i>') + text + "</dd></div>"; }
      var on = cams.filter(function (c) { return c.online !== false; }).length;
      var low = cams.filter(function (c) { return V.battery(c).low; }).length;
      var quiet = cams.filter(function (c) { return V.battery(c).unknown; }).length;
      var drive = (clips || []).filter(function (c) { return c.in_manifest !== false; });
      var copied = drive.filter(function (c) { return c.cached; }).length;
      var smOnline = sm.online !== undefined ? sm.online : signedIn;
      return '<div class="sec"><h2>Cameras and storage</h2></div><dl class="kv">' +
        line("Cameras", signedIn ? on + " of " + cams.length + " online" : "Not known", !signedIn ? "off" : on < cams.length ? "w" : "") +
        line("Sync module", signedIn ? (smOnline ? "Online" : "Offline") : "Not known", !signedIn ? "off" : smOnline ? "" : "w") +
        line("Batteries", !signedIn || quiet === cams.length ? "Not known" : (low ? low + " low" : "All OK") + ", as reported by Blink" + (quiet ? ". " + quiet + " not reported" : ""),
          !signedIn || quiet === cams.length ? "off" : low ? "w" : "") +
        line("On the USB drive", sm.drive_ejected === "yes" ? "The drive is ejected" : !clips ? "Not available" : !drive.length ? "No clips yet"
          : drive.length + (drive.length === 1 ? " clip, " : " clips, ") + (copied === drive.length ? "all" : copied) + " copied to this server") + "</dl>";
    }

    var seen = [], open = {};
    function sightings() {
      return (seen.length ? V.clipLead(seen[0]) + '<div class="rows">' + seen.slice(1).map(function (r) { return V.clipRow(r, open[r[0].id]); }).join("") + "</div>" : "") ||
        '<p class="muted none">' + (clips ? "No animals, people or parcels seen yet." : "Clips could not be loaded.") + "</p>";
    }
    function draw() {
      seen = V.groupClips(clips || []).filter(function (r) { return r.some(V.hasSubject); }).slice(0, isWide() ? 5 : 4);
      var today = (clips || []).filter(function (c) { return V.daysAgo(c.timestamp) === 0; });
      var live = '<div class="sec"><h2>Watch live</h2><a class="linkb" href="#/cameras">All cameras' + icon("fwd") + '</a></div><div class="home-live">' +
        (cams.slice(0, 4).map(function (c) { return V.camTile(c, times); }).join("") || '<p class="muted">No cameras to show.</p>') + "</div>";
      var last = '<div class="sec"><h2>Latest sightings</h2><a class="linkb" href="#/library" data-everything>All clips' + icon("fwd") + "</a></div>" +
        (clips ? '<p class="muted cnt">' + today.length + (today.length === 1 ? " clip" : " clips") + " today" + (today.length ? ", " + today.filter(V.hasSubject).length + " with an animal or person" : "") + "</p>" : "") +
        '<div id="seen">' + sightings() + "</div>";
      root.innerHTML = head(signedIn) + problems + (isWide()
        ? '<div class="homeg"><section>' + last + "</section><section>" + live + Highlights.home() + storage() + "</section></div>"
        : "<section>" + last + "</section>" + Highlights.home() + live + storage());
      Highlights.fillHome(root, isWide());
    }
    draw();

    document.addEventListener("clipschanged", function again(ev) {
      if (!root.isConnected) { document.removeEventListener("clipschanged", again); return; }
      if (!ev.detail.fresh) return;
      clips = ev.detail.fresh;
      var had = root.contains(document.activeElement) && document.activeElement.hasAttribute("data-sync");
      draw();
      if (had) root.querySelector("[data-sync]").focus({ preventScroll: true });
    });
    root.addEventListener("click", function (ev) {
      var g = ev.target.closest("[data-group]"), a = ev.target.closest("a");
      if (g) {
        var id = g.getAttribute("data-group");
        open[id] = !open[id];
        root.querySelector("#seen").innerHTML = sightings();
        root.querySelector('[data-group="' + CSS.escape(id) + '"]').focus({ preventScroll: true });
      } else if (a) {
        if (a.hasAttribute("data-everything")) V.saveLibFilters({});
        else if (a.hasAttribute("data-blocked")) V.saveLibFilters({ cam: a.getAttribute("data-blocked"), tags: ["obstruction"] });
        else if (a.hasAttribute("data-again")) { ev.preventDefault(); render(); }
        /* Newer and older on the clip page follow all clips from here. */
        else if (a.hasAttribute("data-clip")) V.sequence = null;
      }
    });
  };

  render();
})();
