/* ============================================================
 * api.js - THE MOCK-DATA ADAPTER (single marked file).
 *
 * Every screen talks to the backend only through window.API.
 *
 * MOCK flag:
 *   - ?mock=1 in the URL only. Demo data, clearly labelled, with no
 *     backend at all. Never enabled by default and never stored in
 *     localStorage: a stale localStorage "blink.mock" entry does
 *     not turn it on, and any successful real request removes it.
 *
 * With the flag off, each call does a real fetch to the API. If the
 * backend is not reachable (page opened as a file, container down),
 * the call rejects with an Error flagged `offline` (and
 * window.API.offline is set); the app shows an explicit offline
 * state instead of invented cameras or clips. HTTP errors (401,
 * 503, ...) reject normally with their status.
 *
 * API base: same origin by default. Override with
 * localStorage "blink.apiBase" = "http://host:8000" when the front
 * end is served from somewhere else.
 *
 * Endpoints used (shapes per the backend reports):
 *   GET  /api/health
 *   GET  /api/status                      phase 1
 *   GET  /api/cameras                     phase 1
 *   POST /api/logout                      phase 1
 *   GET  /api/auth/me                     phase 3 (app sign-in)
 *   POST /api/auth/login
 *   POST /api/auth/logout
 *   GET  /api/settings                    phase 3 (enforce_auth)
 *   PUT  /api/settings
 *   GET  /api/account/status              phase 3 (Blink session)
 *   POST /api/account/relogin
 *   POST /api/login                       Blink one-time code
 *   GET  /api/clips?camera&day&q&limit&offset     phase 2
 *        (clip: id, camera, timestamp, duration, duration_label,
 *         size, size_label, thumbnail_url|null, cached,
 *         thumbnail_cached, day)
 *   GET  /api/clips/{id}                  phase 2
 *        video: /api/clips/{id}/video  thumbnail: /api/clips/{id}/thumbnail
 *   GET/PUT /api/notifications/settings   phase 7
 *   GET/PUT /api/notifications/me         one person's alerts
 *   GET  /api/notifications/events        phase 7
 *   GET/PUT /api/ai/settings              phase 6
 *   GET/POST /api/ai/models  PATCH/DELETE /api/ai/models/{name}
 *   POST /api/ai/models/{name}/test       phase 6
 *   GET  /api/ai/tags                     phase 6
 *   POST /api/ai/tag/{clip_id}            phase 6
 *   GET  /api/ai/clips/{id}/metadata      phase 6 (summary, tags,
 *        suggestions[{tag,status,model}])
 *   GET  /api/ai/clips/{id}/suggestions   phase 6
 *   POST /api/ai/clips/{id}/suggestions/{tag}/accept|dismiss
 *   POST /api/ai/clips/{id}/tags          add a user tag (origin "user")
 *   DELETE /api/ai/clips/{id}/tags/{tag}  remove an applied tag
 * ============================================================ */

(function () {
  "use strict";

  var params = new URLSearchParams(location.search);
  var MOCK = params.get("mock") === "1"; /* URL only, never localStorage */
  var BASE = "";
  try { BASE = localStorage.getItem("blink.apiBase") || ""; } catch (e) { BASE = ""; }

  var API = {
    MOCK: MOCK,
    BASE: BASE,
    /* The https port the app is published on: WEBAPP_HTTPS_PORT in .env,
     * which the server writes into the page. Kept in one place so the
     * banner and toasts can build the secure URL. */
    HTTPS_PORT: Number((document.querySelector('meta[name="https-port"]') || {}).content) || 9443,
    httpsOrigin: function () {
      return "https://" + location.hostname + ":" + API.HTTPS_PORT;
    },
    offline: false,
    degraded: false, /* deprecated alias of offline, kept for callers */
    /* Mock mode is a URL choice only: reload with or without
     * ?mock=1, never write localStorage. */
    setMock: function (on) {
      try { localStorage.removeItem("blink.mock"); } catch (e) {}
      var url = new URL(location.href);
      if (on) url.searchParams.set("mock", "1"); else url.searchParams.delete("mock");
      location.href = url.toString();
    }
  };
  window.API = API;

  /* Network failure is not a data source. Callers must not fall back
   * to mock data when this fires; they show the offline state. */
  function offlineError() {
    var err = new Error("The server can't be reached.");
    err.offline = true;
    err.status = 0;
    API.offline = true;
    API.degraded = true;
    return err;
  }
  function noteReachable() {
    API.offline = false;
    API.degraded = false;
    try { localStorage.removeItem("blink.mock"); } catch (e) {}
  }

  /* ------------------------------------------------ real requests */

  /* Parts of the server send {detail}, others {error}. */
  function reason(body, status) {
    var d = body && (body.detail || body.error);
    if (Array.isArray(d)) d = d.map(function (x) { return x.msg || ""; }).filter(Boolean).join(" ");
    return typeof d === "string" && d ? d : "The server answered with error " + status + ".";
  }

  function url(path) { return BASE + path; }

  async function get(path) {
    if (MOCK) return null;                       /* caller uses mock */
    var r;
    try {
      r = await fetch(url(path), { headers: { Accept: "application/json" } });
    } catch (err) { throw offlineError(); }      /* network down: no fallback */
    noteReachable();
    if (!r.ok) {
      var body = await r.json().catch(function () { return {}; });
      var e = new Error(reason(body, r.status));
      e.status = r.status;
      throw e;
    }
    return r.json();
  }

  async function send(method, path, body) {
    if (MOCK) return null;
    var opts = { method: method, headers: { Accept: "application/json" } };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    var r;
    try {
      r = await fetch(url(path), opts);
    } catch (err) { throw offlineError(); }      /* network down: no fallback */
    noteReachable();
    var data = await r.json().catch(function () { return {}; });
    if (!r.ok) {
      var e = new Error(reason(data, r.status));
      e.status = r.status;
      throw e;
    }
    return data;
  }

  /* ================================================================
   * MOCK DATA. Shapes mirror what the server sends. Names and
   * numbers are made up.
   * ================================================================ */

  var now = Date.now();
  function minsAgo(m) { return new Date(now - m * 60000).toISOString(); }

  var MOCK_CAMERAS = [
    { name: "Front Door", camera_id: "front-door", online: true,  battery: 87, category: "Outdoor 4",
      temperature_c: 11, motion_detected: false },
    { name: "Driveway", camera_id: "driveway",   online: true,  battery: 74, category: "Outdoor 4",
      temperature_c: 12, motion_detected: true },
    { name: "Backyard", camera_id: "backyard",   online: true,  battery: 62, category: "Outdoor 4",
      temperature_c: 10, motion_detected: false },
    { name: "Kitchen", camera_id: "kitchen",    online: true,  battery: 39, category: "Outdoor 4",
      temperature_c: 9,  motion_detected: false }
  ];

  var MOCK_STATUS = {
    logged_in: true,
    camera_count: 4,
    last_synced: minsAgo(2),
    ai_ready: true,
    name: "Sync Module 2",
    sync_module: {
      name: "Sync Module 2", firmware: "2.1.7", version: "2.1.7",
      signal: "3/5", uptime: "Up 14 days",
      local_storage: true, local_storage_used: 62, local_storage_full: false
    },
    cameras: MOCK_CAMERAS
  };

  /* Each clip has an event tag, size, duration, cache
   * state. thumbnail_url null = placeholder / still generating. */
  function mkClip(id, camera, minutesAgo, duration, sizeMb, tags, thumbCached) {
    return {
      id: id, camera: camera,
      timestamp: minsAgo(minutesAgo),
      duration: duration,
      duration_label: "0:" + String(duration).padStart(2, "0"),
      size: Math.round(sizeMb * 1048576),
      size_label: sizeMb.toFixed(1) + " MB",
      size_mb: sizeMb,
      thumbnail_url: thumbCached === false ? null : null, /* demo: no server */
      thumbnail_cached: thumbCached !== false,
      cached: true,
      state: "done",
      ai_tags: tags || []
    };
  }

  var MOCK_CLIPS = [
    mkClip("usb-00421", "Driveway", 40,  42, 36.9, ["person", "vehicle"], true),
    mkClip("usb-00418", "Backyard", 172, 31, 22.1, ["hedgehog", "animal"],  true),
    mkClip("usb-00415", "Driveway", 289, 25, 18.4, ["vehicle"],           true),
    mkClip("usb-00410", "Front Door", 431, 18, 9.8, ["person"],           false),
    mkClip("usb-00396", "Front Door", 1102, 20, 14.2, ["person"],         true),
    mkClip("usb-00388", "Kitchen", 1190, 15, 7.5,  ["motion"],            true),
    mkClip("usb-00379", "Driveway", 1295, 17, 11.9, ["package", "vehicle"], true),
    mkClip("usb-00341", "Backyard", 2998, 36, 26.3, ["vehicle"],          true)
  ];

  var MOCK_NOTIF = { ntfy_url: "", battery_threshold_pct: 20 };
  var MOCK_MY_ALERTS = {
    settings: { enabled: true, about: "any", subjects: ["person", "vehicle"], unsure: false, muted_cameras: [],
                camera_subjects: {}, package_cameras: [], group_nearby: true, ntfy_updates: false,
                unusual: { person: { enabled: false, start: "00:00", end: "05:00", cameras: [], in_quiet_hours: false },
                           absence: { enabled: false, animals: ["hedgehog"], nights: 3 } },
                described: { enabled: false, texts: [] }, morning: { enabled: false, time: "08:00" },
                armed: true, low_battery: true, quiet_hours: { enabled: false, start: "23:00", end: "06:30" }, channels: {} },
    groups: [{ id: "person", label: "People" }, { id: "vehicle", label: "Vehicles" },
             { id: "package", label: "Packages and deliveries" }, { id: "animal", label: "Any animal" }],
    suggestions: ["hedgehog", "cat"], snoozes: [], snooze_options: [], absence_animals: ["cat", "hedgehog"],
    channels: [{ name: "ntfy", label: "ntfy app on your phone", on: true, ready: false, failure: null }]
  };
  var MOCK_CAMTHUMBS = { auto: true, time: "06:00", source: "live" };
  var MOCK_THUMBS = { thumbnail: { mode: "movement", auto: true, offset_seconds: 3, short_clips_midpoint: true } };

  var MOCK_EVENTS = [
    { kind: "motion", title: "Motion: Driveway", time: minsAgo(40), body: "Person detected", read: false },
    { kind: "battery", title: "Low battery: Kitchen (39%)", time: minsAgo(180), body: "Below 40%", read: false },
    { kind: "armed", title: "Arming schedule changed", time: minsAgo(1500), body: "Schedule updated", read: true }
  ];

  var DEFAULT_VOCAB = ["person", "vehicle", "package", "delivery",
                       "animal", "pet", "motion"];

  var MOCK_AI_SETTINGS = {
    ai_server_url: "http://192.168.1.50:8080",
    ai_api_key: "",
    mode: "auto",
    timeout_s: 60,
    tag_vocabulary: DEFAULT_VOCAB.slice(),
    default_model: "llava:13b",
    models: [
      { id: "llava:13b", name: "llava:13b", provider: "ollama",
        endpoint: "http://192.168.1.50:11434",
        api_key_env_ref: "", label: "llava:13b", default: true },
      { id: "gemini-2.5-flash", name: "gemini-2.5-flash", provider: "google",
        endpoint: "", api_key_env_ref: "GEMINI_API_KEY",
        label: "gemini-2.5-flash", default: false }
    ]
  };

  var MOCK_METADATA = {
    "usb-00421": {
      clip_id: "usb-00421", id: "usb-00421",
      camera: "Driveway", timestamp: minsAgo(40),
      summary: "A person walks up the driveway and pauses by the gate; a car passes on the street.",
      tags: ["person", "vehicle"],
      suggestions: [
        { tag: "delivery", status: "pending", model: "llava:13b",
          offered_at: minsAgo(35), decided_at: null }
      ],
      model: "llava:13b", mode: "local", tagged_at: minsAgo(35)
    }
  };

  /* ------------------------------------------------ mock helpers */

  function clone(x) { return JSON.parse(JSON.stringify(x)); }

  /* Merge a patch into demo settings, one level deep. */
  function patchInto(state, patch) {
    Object.keys(patch || {}).forEach(function (k) {
      state[k] = patch[k] && typeof patch[k] === "object" && !Array.isArray(patch[k])
        ? Object.assign({}, state[k], patch[k]) : patch[k];
    });
    return clone(state);
  }

  function dayBucket(iso) {
    var t = new Date(iso);
    var start = new Date(); start.setHours(0, 0, 0, 0);
    if (t >= start) return "today";
    if (t >= new Date(start.getTime() - 86400000)) return "yesterday";
    return "older";
  }

  function mockClips(query) {
    var q = query || {};
    var out = MOCK_CLIPS.map(function (c) {
      var r = clone(c);
      r.day = dayBucket(r.timestamp);
      return r;
    });
    if (q.camera) out = out.filter(function (c) { return c.camera === q.camera; });
    if (q.cached === "1" || q.cached === true) {
      out = out.filter(function (c) { return c.cached; });
    }
    if (q.tags) {
      var want = String(q.tags).split(",").map(function (t) {
        return t.trim().toLowerCase();
      }).filter(Boolean);
      if (want.length) {
        out = out.filter(function (c) {
          var have = (c.ai_tags || []).map(function (t) { return t.toLowerCase(); });
          return want.some(function (t) { return have.indexOf(t) >= 0; });
        });
      }
    }
    if (q.day) {
      out = out.filter(function (c) { return c.day === String(q.day).toLowerCase(); });
    }
    if (q.q) {
      var needle = String(q.q).toLowerCase();
      out = out.filter(function (c) {
        return (c.camera + " " + c.id + " " + (c.ai_tags || []).join(" "))
          .toLowerCase().indexOf(needle) >= 0;
      });
    }
    var limit = q.limit === 0 ? out.length : q.limit || 200, offset = q.offset || 0;
    return { total: out.length, limit: limit, offset: offset,
             cameras: MOCK_CAMERAS.map(function (c) { return c.name; }),
             clips: out.slice(offset, offset + limit) };
  }

  var aiSettingsState = clone(MOCK_AI_SETTINGS);

  /* Backfill job state for mock mode. Mirrors the report the
   * backend returns from GET /api/ai/backfill. */
  var MOCK_BACKFILL = {
    running: false, state: "idle", mode: "backfill", total: 0, done: 0,
    failed: 0, left: 0, failures: [], started_at: null, finished_at: null,
    last_error: null
  };

  /* The null sentinel only ever comes from get()/send() when MOCK
   * is on; offline calls reject before reaching here. So demo data
   * is substituted only in explicit ?mock=1 mode, never on outage. */
  function withMock(real, mockFn) {
    return real.then(function (data) {
      if (MOCK && data === null) return mockFn();
      if (!MOCK && data === null) throw offlineError();
      return data;
    });
  }
  function mockSend(real, mockFn) {
    return real.then(function (data) {
      if (MOCK && data === null) return mockFn();
      if (!MOCK && data === null) throw offlineError();
      return data;
    });
  }

  /* ================================================================
   * Public API.
   * ================================================================ */

  API.health = function () {
    return withMock(get("/api/health"), function () { return { status: "ok", mock: true }; });
  };

  API.status = function () {
    return withMock(get("/api/status"), function () { return clone(MOCK_STATUS); })
      .then(function (s) {
        /* The real /api/status is {state, error}; give the chips the
         * logged_in flag they read and keep the error visible. */
        if (s && s.state !== undefined && s.logged_in === undefined) {
          s.logged_in = s.state === "logged_in";
        }
        return s;
      });
  };

  API.cameras = function () {
    return withMock(get("/api/cameras"), function () {
      return { count: MOCK_CAMERAS.length, cameras: clone(MOCK_CAMERAS) };
    });
  };

  API.logout = function () {
    return mockSend(send("POST", "/api/logout", {}), function () {
      return { ok: true, mock: true };
    });
  };

  API.clips = function (query) {
    var qs = new URLSearchParams();
    Object.keys(query || {}).forEach(function (k) {
      if (query[k] !== undefined && query[k] !== null && query[k] !== "") qs.set(k, query[k]);
    });
    return withMock(get("/api/clips" + (qs.toString() ? "?" + qs : "")),
                    function () { return mockClips(query); });
  };

  /* Every tag present across the clip index, for the library's tag
   * filter. Real backend: GET /api/clips/tags. `origins` maps each tag
   * to "ai" or "user" so the panel can draw AI tags dashed. */
  API.clipsTags = function () {
    return withMock(get("/api/clips/tags"), function () {
      var seen = {};
      MOCK_CLIPS.forEach(function (c) {
        (c.ai_tags || []).forEach(function (t) { seen[t] = "ai"; });
      });
      return { tags: Object.keys(seen).sort(), origins: seen };
    });
  };

  API.clip = function (id) {
    return withMock(get("/api/clips/" + encodeURIComponent(id)), function () {
      var c = MOCK_CLIPS.filter(function (x) { return x.id === id; })[0];
      if (!c) { var e = new Error("No clip found for id '" + id + "'"); e.status = 404; throw e; }
      var r = clone(c); r.day = dayBucket(r.timestamp); return r;
    });
  };

  API.clipVideoUrl = function (id) { return url("/api/clips/" + encodeURIComponent(id) + "/video"); };
  API.clipThumbUrl = function (id) { return url("/api/clips/" + encodeURIComponent(id) + "/thumbnail"); };
  /* The cached clip as a download (attachment headers): the browser
   * saves it to the device the page is used from, and iOS/Android can
   * share it from Downloads like any video. Only valid once the clip
   * is cached; check clip.cached first. */
  API.clipFileUrl = function (id) { return url("/api/clips/" + encodeURIComponent(id) + "/file"); };

  /* The Messages-safe variant (?variant=share), made at sync time so
   * sharing is instant and iMessage accepts it.
   * The endpoint makes it on demand when a clip has none yet. */
  API.clipShareFileUrl = function (id) { return API.clipFileUrl(id) + "?variant=share"; };

  /* Save the cached clip to the user's device. A plain link click so
   * the browser's own save behaviour applies. Only valid once the clip
   * is cached; check clip.cached first. */
  API.saveClipToDevice = function (id) {
    var a = document.createElement("a");
    a.href = API.clipFileUrl(id);
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
  };

  /* Share the cached clip through the device's own share sheet
   * (the iOS share sheet directly, AirDrop /
   * Messages / Mail, not "download then share from Downloads").
   *
   * Two paths, because iOS is fussy:
   * - shareClipSync uses a blob prefetched while the page was open
   *   and calls navigator.share inside the click itself. iOS drops
   *   "user activation" across awaits, and a share that happens
   *   after a fetch await can be refused or silently misreported by
   *   canShare; calling it synchronously avoids that entirely.
   * - shareClipToDevice fetches the clip first (the slow path, used
   *   when nothing is prefetched), then shares or saves.
   * canShare is only a hint here: WebKit has been known to answer
   * false for files it can share, so the real share is attempted and
   * its rejection handled. Resolves "shared" or "saved"; the caller
   * handles the AbortError the user getting the sheet dismissed
   * raises. */
  API.clipBlobs = {};

  /* Fetch the clip's share variant in the background and keep the
   * blob, so the Share click can hand it straight to navigator.share
   * and iMessage accepts it. Failures are silent: the click path
   * fetches on demand if this never landed. */
  API.prefetchClipFile = function (id) {
    if (API.clipBlobs[id]) return Promise.resolve(API.clipBlobs[id]);
    /* The promise resolves with the blob (or null on failure); callers
     * that do not await simply carry on, the click path retries. */
    return fetch(API.clipShareFileUrl(id)).then(function (r) {
      if (!r.ok) throw new Error("clip " + id + " not fetchable (" + r.status + ")");
      return r.blob();
    }).then(function (blob) {
      API.clipBlobs[id] = blob;
      return blob;
    }).catch(function () { /* the click path retries */ return null; });
  };

  /* The prefetched blob for a clip, if the background fetch landed. */
  API.clipBlob = function (id) { return API.clipBlobs[id] || null; };

  /* Share a prefetched clip synchronously: returns the navigator.share
   * promise, or null when there is no prefetched blob or the browser
   * has no navigator.share at all (the caller then uses the slow
   * path). Not gated on canShare: attempt the share and let a
   * rejection decide. */
  API.shareClipSync = function (id, meta) {
    var blob = API.clipBlob(id);
    if (!blob || !navigator.share) return null;
    meta = meta || {};
    var file = new File([blob], meta.filename || ("blink-" + id + ".mp4"),
                        { type: "video/mp4" });
    return navigator.share({
      files: [file],
      title: meta.title || "Blink clip"
    }).then(function () { return "shared"; });
  };

  API.shareClipToDevice = function (id, meta) {
    meta = meta || {};
    return fetch(API.clipShareFileUrl(id)).then(function (r) {
      if (!r.ok) {
        var e = new Error(r.status === 404
          ? "The clip is not on this server yet"
          : "Could not fetch the clip (" + r.status + ")");
        e.status = r.status;
        throw e;
      }
      return r.blob();
    }).then(function (blob) {
      API.clipBlobs[id] = blob;
      var name = meta.filename || ("blink-" + id + ".mp4");
      var file = new File([blob], name, { type: "video/mp4" });
      if (navigator.share) {
        /* Attempt the share even when canShare answers false: WebKit
         * misreports for files sometimes. A rejection (not a cancel)
         * falls through to the save below. */
        return navigator.share({
          files: [file],
          title: meta.title || "Blink clip"
        }).then(function () { return "shared"; }).catch(function (e) {
          if (e && e.name === "AbortError") throw e;   // user dismissed
          if (e && e.name === "NotAllowedError") throw e; // activation lost: report it
          /* TypeError and friends: this browser cannot share files. */
          return saveBlob(blob, name);
        });
      }
      /* No navigator.share at all (http origin, older browser):
       * save the file instead. */
      return saveBlob(blob, name);
    });
  };

  function saveBlob(blob, name) {
    var href = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = href;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(href); }, 4000);
    return "saved";
  };

  /* ---- a whole moment as one video (moments.js) ---- */
  API.saveBlob = saveBlob;
  /* length: "fit" for Messages or "whole", once the person has chosen. */
  API.startMomentShare = function (ids, prepare, perCamera, length) {
    return send("POST", "/api/moments/share", { ids: ids, prepare: !!prepare, per_camera: !!perCamera, length: length || null });
  };
  API.momentShare = function (job) {
    return get("/api/moments/share/" + encodeURIComponent(job));
  };
  API.cancelMomentShare = function (job) {
    return fetch(url("/api/moments/share/" + encodeURIComponent(job)), { method: "DELETE", keepalive: true })
      .catch(function () { /* the server stops by itself soon after */ });
  };
  API.momentShareFile = async function (job, n) {
    var r = await fetch(url("/api/moments/share/" + encodeURIComponent(job) + "/file?n=" + (n || 0)));
    if (!r.ok) throw new Error("The joined video could not be fetched. Try again.");
    return r.blob();
  };

  API.downloadClip = function (id) {
    return mockSend(send("POST", "/api/clips/" + encodeURIComponent(id) + "/download", {}),
      function () { return { queued: true, mock: true }; });
  };

  /* Re-grab thumbnails for the clips already cached on the NAS.
   * Returns {queued, uncached}; 409 when one is already running. */
  API.regenThumbnails = function () {
    return send("POST", "/api/clips/thumbnails/regenerate", {});
  };

  /* Thumbnail settings, stored on the server in data/settings.json.
   * GET returns the whole block with defaults filled in; PUT takes a
   * partial {thumbnail: {...}} and returns the new settings. */
  API.clipSettings = function () {
    return withMock(send("GET", "/api/clips/settings"), function () { return clone(MOCK_THUMBS); });
  };

  API.putClipSettings = function (patch) {
    return mockSend(send("PUT", "/api/clips/settings", patch), function () { return patchInto(MOCK_THUMBS, patch); });
  };

  /* ------------------------------------------------- live view (A+) */

  API.liveStatus = function () {
    return withMock(get("/api/live/status"), function () {
      return { session: null, recording: null };
    });
  };

  API.liveStart = function (cameraId) {
    return mockSend(send("POST", "/api/live/start", { camera_id: String(cameraId) }),
      function () {
        return { session: { camera_id: String(cameraId), camera: "",
                            state: "mock", error: null }, recording: null };
      });
  };

  API.liveStop = function () {
    return mockSend(send("POST", "/api/live/stop"), function () {
      return { session: null, recording: null };
    });
  };

  /* Fire-and-forget stop for leaving the view or closing the page:
   * keepalive so the request survives the page going away. The
   * backend saves a recording in flight and starts its thumbnail and
   * tagging. */
  API.liveStopKeepalive = function () {
    if (MOCK) return;
    try {
      fetch(url("/api/live/stop"), { method: "POST", keepalive: true,
        headers: { Accept: "application/json" } });
    } catch (e) { /* the page is going away */ }
  };

  API.liveRecordStart = function () {
    return mockSend(send("POST", "/api/live/record/start"), function () {
      return { session: null, recording: { recording: true, clip_id: "live0",
                                           elapsed: 0, awaiting_confirm: false,
                                           seconds_left: null } };
    });
  };

  API.liveRecordContinue = function () {
    return mockSend(send("POST", "/api/live/record/continue"), function () {
      return { session: null, recording: { recording: true, elapsed: 0,
                                           awaiting_confirm: false } };
    });
  };

  API.liveRecordStop = function () {
    return mockSend(send("POST", "/api/live/record/stop"), function () {
      return null;
    });
  };

  /* The picture: a multipart MJPEG response, cookie-authed, so an
   * <img> tag plays it. The cache-buster keeps a restarted session
   * from reusing a finished response. */
  API.liveStreamUrl = function () {
    return url("/api/live/view.mjpeg?t=" + Date.now());
  };

  /* The picture and the sound: a fragmented MP4 the browser fetches
   * and appends to a MediaSource (MSE, or Managed Media Source on an
   * iPhone). MJPEG cannot carry audio, so this is the path with sound.
   * The cache-buster keeps a restarted session from reusing a finished
   * response. */
  API.liveFmp4Url = function () {
    return url("/api/live/view.fmp4?t=" + Date.now());
  };

  /* Audio only, for the MSE <audio> player beside the MJPEG picture
   * on iOS. Same session as the picture. */
  API.liveAudioUrl = function () {
    return url("/api/live/audio.fmp4?t=" + Date.now());
  };

  /* ---- camera thumbnails ---- */
  API.camThumbUrl = function (cameraId) {
    return url("/api/cameras/thumbnails/" + encodeURIComponent(cameraId) +
               "?t=" + Date.now());
  };
  API.camThumbs = function () {
    return withMock(send("GET", "/api/cameras/thumbnails"), function () { return { cameras: [] }; });
  };
  API.captureCamThumb = function (cameraId, source) {
    return send("POST", "/api/cameras/thumbnails/" + encodeURIComponent(cameraId),
                source ? { source: source } : {});
  };
  API.runCamThumbs = function () {
    return send("POST", "/api/cameras/thumbnails/run-all", {});
  };
  API.camThumbSettings = function () {
    return withMock(send("GET", "/api/cameras/thumbnails/settings"), function () { return clone(MOCK_CAMTHUMBS); });
  };
  API.putCamThumbSettings = function (patch) {
    return mockSend(send("PUT", "/api/cameras/thumbnails/settings", patch), function () { return patchInto(MOCK_CAMTHUMBS, patch); });
  };

  /* The admin's part: ntfy server and low battery level. */
  API.notifSettings = function () {
    return withMock(get("/api/notifications/settings"), function () { return clone(MOCK_NOTIF); });
  };
  API.putNotifSettings = function (patch) {
    return mockSend(send("PUT", "/api/notifications/settings", patch), function () {
      return patchInto(MOCK_NOTIF, patch);
    });
  };
  /* Whether alerts can be sent, and whether a phone could get them. */
  API.notifStatus = function () {
    return withMock(get("/api/notifications/status"), function () {
      return { ntfy_reachable: true, phones_can_connect: false, instant_on_iphone: false };
    });
  };
  API.alertPeople = function () {
    return withMock(get("/api/notifications/people"), function () { return { people: [] }; });
  };
  /* The signed-in person's own choices and phone. */
  API.myAlerts = function () {
    return withMock(get("/api/notifications/me"), function () { return clone(MOCK_MY_ALERTS); });
  };
  API.putMyAlerts = function (patch) {
    return mockSend(send("PUT", "/api/notifications/me", patch), function () {
      patchInto(MOCK_MY_ALERTS.settings, patch);
      return clone(MOCK_MY_ALERTS);
    });
  };
  /* Pausing one camera's alerts, and animals that stopped turning up. */
  API.snooze = function (camera, length) {
    return send("PUT", "/api/notifications/me/snooze", { camera: camera, length: length });
  };
  API.endSnooze = function (camera) {
    return send("DELETE", "/api/notifications/me/snooze?camera=" + encodeURIComponent(camera));
  };
  /* Whether the alerts that need the AI can be used now. */
  API.aiNow = function () { return get("/api/notifications/me/ai"); };
  API.absence = function () { return get("/api/notifications/me/absence"); };
  API.testMyAlerts = function () {
    return mockSend(send("POST", "/api/notifications/me/test", {}), function () {
      return { sent: true, channels: [] };
    });
  };
  API.myPhone = function () {
    return withMock(get("/api/notifications/me/phone"), function () {
      return { set_up: false, server: "http://192.168.1.50:8091", reachable_from_phones: false, instant_on_iphone: false };
    });
  };
  API.setUpMyPhone = function () { return send("POST", "/api/notifications/me/phone", {}); };
  API.myPhonePassword = function () { return get("/api/notifications/me/phone/password"); };
  API.newPhonePassword = function () { return send("POST", "/api/notifications/me/phone/password", {}); };

  API.events = function () {
    return withMock(get("/api/notifications/events"), function () { return clone(MOCK_EVENTS); });
  };

  /* Look for new clips on the USB drive now: {new, last_synced}. */
  API.syncClips = function () {
    return mockSend(send("POST", "/api/clips/sync", {}), function () {
      return { "new": 0, last_synced: new Date().toISOString() };
    });
  };

  /* ---- AI ---- */

  API.aiSettings = function () {
    return withMock(get("/api/ai/settings"), function () { return clone(aiSettingsState); });
  };

  API.putAiSettings = function (patch) {
    return mockSend(send("PUT", "/api/ai/settings", patch), function () {
      Object.assign(aiSettingsState, patch || {});
      return clone(aiSettingsState);
    });
  };

  API.aiModels = function () {
    return withMock(get("/api/ai/models"), function () {
      return { models: clone(aiSettingsState.models), default_model: aiSettingsState.default_model };
    });
  };

  /* ---- AI backfill: batch tagging of clips that have no tags yet ----
   *
   * The job runs on the server; the view polls aiBackfillStatus()
   * while it is running. frame_mode may be omitted to use whatever
   * the settings say. Starting while one is running is a 409 with the
   * reason in detail. */

  API.aiBackfillStatus = function () {
    return withMock(get("/api/ai/backfill"), function () { return clone(MOCK_BACKFILL); });
  };

  /* ids: only these clips; left out, every clip the mode covers. */
  API.startAiBackfill = function (frameMode, mode, ids) {
    var body = {};
    if (ids) body.ids = ids;
    if (frameMode) body.frame_mode = frameMode;
    /* "backfill" (clips with no tags yet, the default), "refresh"
     * (every clip, existing tags and summary passed on for the model
     * to improve) or "redo" (every clip: re-download even when cached,
     * then tag fresh). */
    if (mode) body.mode = mode;
    return mockSend(send("POST", "/api/ai/backfill", body), function () {
      MOCK_BACKFILL.running = true;
      MOCK_BACKFILL.state = "starting";
      MOCK_BACKFILL.mode = body.mode || "backfill";
      return clone(MOCK_BACKFILL);
    });
  };

  API.stopAiBackfill = function () {
    return mockSend(send("POST", "/api/ai/backfill/stop", {}), function () {
      MOCK_BACKFILL.running = false;
      MOCK_BACKFILL.state = "done";
      return clone(MOCK_BACKFILL);
    });
  };

  /* The share-variant backfill (Settings, admin only): make the
   * Messages-safe <id>_share.mp4 for every cached clip that lacks it. */

  API.shareVariantsStatus = function () {
    return withMock(get("/api/clips/share-variants"), function () { return { state: "idle", total: 0, done: 0 }; });
  };

  API.startShareVariants = function () {
    return send("POST", "/api/clips/share-variants", {});
  };

  API.stopShareVariants = function () {
    return send("POST", "/api/clips/share-variants/stop", {});
  };

  API.addAiModel = function (model) {
    return mockSend(send("POST", "/api/ai/models", model), function () {
      var m = Object.assign({ id: model.name, default: false }, model);
      aiSettingsState.models.push(m);
      return { models: clone(aiSettingsState.models), default_model: aiSettingsState.default_model };
    });
  };

  API.savePreferences = function (patch) {
    return mockSend(send("PUT", "/api/auth/preferences", patch), function () { return patch; });
  };

  API.updateAiModel = function (name, changes) {
    return mockSend(send("PATCH", "/api/ai/models/" + encodeURIComponent(name), changes), function () {
      var m = aiSettingsState.models.filter(function (x) { return x.name === name; })[0];
      if (aiSettingsState.default_model === name) aiSettingsState.default_model = changes.name || name;
      return clone(Object.assign(m, changes));
    });
  };

  API.deleteAiModel = function (name) {
    return mockSend(send("DELETE", "/api/ai/models/" + encodeURIComponent(name)), function () {
      aiSettingsState.models = aiSettingsState.models.filter(function (m) { return m.name !== name; });
      return { ok: true, mock: true };
    });
  };

  /* The models a service or the AI server reports. form: {service,
   * endpoint, api_key, name}; a key in it is used once, not saved. */
  API.availableAiModels = function (form) {
    return mockSend(send("POST", "/api/ai/models/available", form), function () { return { models: [] }; });
  };

  /* Clips like a description, best first: {clips: [{id, score}]}. */
  API.similarClips = function (q) {
    return mockSend(send("POST", "/api/ai/search", { q: q }), function () { return { clips: [] }; });
  };

  API.testAiModel = function (name) {
    return mockSend(send("POST", "/api/ai/models/" + encodeURIComponent(name) + "/test", {}), function () {
      return { ok: true, pictures: null, latency_ms: 0, message: "Demo mode has no AI server", mock: true };
    });
  };

  API.aiTags = function () {
    return withMock(get("/api/ai/tags"), function () {
      return { vocabulary: clone(aiSettingsState.tag_vocabulary) };
    });
  };

  API.tagClip = function (clipId) {
    return mockSend(send("POST", "/api/ai/tag/" + encodeURIComponent(clipId), {}), function () {
      var rec = clone(MOCK_METADATA["usb-00421"] || {});
      rec.clip_id = clipId; rec.id = clipId;
      if (!rec.tags) rec.tags = ["motion"];
      if (!rec.suggestions) rec.suggestions = [];
      return rec;
    });
  };

  /* Redo one clip's tags and summary in refresh mode: the model gets
   * the existing tags and summary in the prompt and improves or
   * replaces them. POST /api/ai/refresh/{id}. */
  API.redoClipTags = function (clipId) {
    return mockSend(send("POST", "/api/ai/refresh/" + encodeURIComponent(clipId), {}), function () {
      var rec = clone(MOCK_METADATA["usb-00421"] || {});
      rec.clip_id = clipId; rec.id = clipId;
      return rec;
    });
  };

  API.clipMetadata = function (clipId) {
    return withMock(get("/api/ai/clips/" + encodeURIComponent(clipId) + "/metadata"),
      function () {
        var rec = MOCK_METADATA[clipId];
        if (!rec) { var e = new Error("No metadata for clip '" + clipId + "'"); e.status = 404; throw e; }
        return clone(rec);
      });
  };

  API.clipSuggestions = function (clipId) {
    return withMock(get("/api/ai/clips/" + encodeURIComponent(clipId) + "/suggestions"),
      function () {
        var rec = MOCK_METADATA[clipId];
        if (!rec) { var e = new Error("No metadata for clip '" + clipId + "'"); e.status = 404; throw e; }
        return { clip_id: clipId, tags: clone(rec.tags || []), suggestions: clone(rec.suggestions || []) };
      });
  };

  function decide(clipId, tag, decision) {
    return mockSend(send("POST", "/api/ai/clips/" + encodeURIComponent(clipId) +
      "/suggestions/" + encodeURIComponent(tag) + "/" + decision, {}), function () {
      var rec = MOCK_METADATA[clipId];
      if (!rec) { var e = new Error("No metadata for clip '" + clipId + "'"); e.status = 404; throw e; }
      var entry = (rec.suggestions || []).filter(function (s) {
        return s.tag.toLowerCase() === String(tag).toLowerCase();
      })[0];
      if (!entry) { var e2 = new Error("No suggestion '" + tag + "'"); e2.status = 404; throw e2; }
      entry.status = decision;
      entry.decided_at = new Date().toISOString();
      if (decision === "accept" && rec.tags.indexOf(entry.tag) < 0) rec.tags.push(entry.tag);
      return { clip_id: clipId, tags: clone(rec.tags), suggestions: clone(rec.suggestions) };
    });
  }

  API.acceptSuggestion = function (clipId, tag) { return decide(clipId, tag, "accept"); };
  API.dismissSuggestion = function (clipId, tag) { return decide(clipId, tag, "dismiss"); };

  /* Tags the user set on a clip live in the clip's tagging record with
   * origin "user"; the AI's tags come with origin "ai" (29 December).
   * Real backend: POST/DELETE /api/ai/clips/{id}/tags. */
  API.addClipTag = function (clipId, tag) {
    return mockSend(
      send("POST", "/api/ai/clips/" + encodeURIComponent(clipId) + "/tags",
           { tag: tag }),
      function () {
        var t = String(tag || "").trim().toLowerCase();
        if (!t) throw new Error("Tag must not be empty");
        var rec = clone(MOCK_METADATA[clipId] ||
          { clip_id: clipId, id: clipId, tags: [], suggestions: [] });
        if (!rec.tags) rec.tags = [];
        if (rec.tags.indexOf(t) < 0) rec.tags.push(t);
        if (!rec.tag_origins) rec.tag_origins = {};
        if (!rec.tag_origins[t]) rec.tag_origins[t] = "user";
        MOCK_METADATA[clipId] = rec;
        return clone(rec);
      });
  };

  API.removeClipTag = function (clipId, tag) {
    return mockSend(
      send("DELETE", "/api/ai/clips/" + encodeURIComponent(clipId) +
           "/tags/" + encodeURIComponent(tag)),
      function () {
        var rec = MOCK_METADATA[clipId];
        var t = String(tag || "").trim().toLowerCase();
        if (!rec || (rec.tags || []).indexOf(t) < 0)
          throw new Error("Clip has no tag '" + tag + "'");
        rec.tags = rec.tags.filter(function (x) { return x !== t; });
        if (rec.tag_origins) delete rec.tag_origins[t];
        return clone(rec);
      });
  };

  /* ---- app sign-in, the shared Blink session, server access ---- */

  API.me = function () {
    if (MOCK) {
      return Promise.resolve({ authenticated: true, gate_active: false,
        user: { email: "demo@example.com", name: "Demo admin", role: "admin" } });
    }
    return get("/api/auth/me");
  };

  API.signIn = function (email, password) {
    return send("POST", "/api/auth/login", { email: email, password: password });
  };

  API.signOutApp = function () {
    return send("POST", "/api/auth/logout");
  };

  /* Blink session status and re-login. Both need enforce_auth on and a
   * signed-in user (403 otherwise). body: {otp} when Blink asked for a
   * one-time code, {new_code: true} for another one, {email, password}
   * when the server has none, or nothing to use the server's own. */
  API.accountStatus = function () {
    return withMock(get("/api/account/status"), function () {
      return { available: true, state: "logged_in", email: "demo@example.com" };
    });
  };

  API.accountRelogin = function (body) {
    return send("POST", "/api/account/relogin", body || {});
  };

  /* The Blink one-time code route on the main app (works even when the
   * app session gate has not been turned on). */
  API.blinkLogin = function (otp) {
    return send("POST", "/api/login", otp ? { otp: otp } : {});
  };

  /* App-wide settings: enforce_auth, login lockout, email masking. */
  API.appSettings = function () {
    return withMock(get("/api/settings"), function () { return { enforce_auth: true }; });
  };

  /* The release the server has now; an open page compares its own. */
  /* The wildlife diary. query: {days} or {start, end}, and {animal}. */
  API.diary = function (query) {
    var qs = new URLSearchParams();
    Object.keys(query).forEach(function (k) { if (query[k]) qs.set(k, query[k]); });
    return withMock(get("/api/diary?" + qs), function () {
      throw new Error("The demo data has no diary. It needs a real server.");
    });
  };

  API.version = async function () {
    var r = await fetch(url("/version"), { cache: "no-store" });
    if (!r.ok) throw new Error(reason(null, r.status));
    return (await r.json()).version;
  };

  API.saveAppSettings = function (patch) {
    return send("PUT", "/api/settings", patch || {});
  };

  /* ---- favourites, and clips gone from the USB drive (keep.js) ---- */

  API.setFavourites = function (ids, on) {
    return mockSend(send("PUT", "/api/clips/favourites", { ids: ids.map(String), on: on }), function () {
      return { clips: ids.map(function (id) { return { id: id, favourite: on ? { by: "Demo", at: new Date().toISOString() } : null }; }) };
    });
  };
  API.goneClips = function () {
    return withMock(get("/api/clips/gone"), function () { return { count: 0, mass: false, clips: [] }; });
  };
  API.keepGoneClips = function (ids) { return send("POST", "/api/clips/gone/keep", { ids: ids }); };
  /* massSeen: the page has said that much of the drive went at once. */
  API.deleteGoneClips = function (ids, massSeen) {
    return send("POST", "/api/clips/gone/delete", { ids: ids, mass_seen: massSeen });
  };
  API.deleteClipCopy = function (id) { return send("DELETE", "/api/clips/" + encodeURIComponent(id)); };

  /* Recording: auto-cache new clips, watch windows, cache caps.
   * The Settings screen only edits auto_cache.enabled for now. */
  API.recordingSettings = function () {
    return withMock(get("/api/recording/settings"), function () {
      return clone({
        auto_cache: { enabled: true, cameras: [] },
        schedules: [],
        cache: { max_gb: 50, max_clips: 0, cleanup_interval_min: 15 }
      });
    });
  };

  API.saveRecordingSettings = function (patch) {
    return send("PUT", "/api/recording/settings", patch || {});
  };

  /* ---- system health ---- */
  API.systemHealth = function () {
    return withMock(get("/api/system-health"), function () {
      return {
        checked_at: new Date().toISOString(), checking: false, problems: [], unknown: [],
        blink: { state: "logged_in", signed_in: true, last_heard: minsAgo(2), cameras: [],
          syncs: [{ id: "1", name: "Sync Module 2", online: true, drive: { enabled: true, active: true, used_pct: 62, full: false } }] },
        disk: { free: 4e11, total: 1e12 }, library: { failed: 0, waiting: 0, bytes: 1.6e9, limit_bytes: 5.4e10 },
        last_check: minsAgo(1), certificate_ends: null,
        ai: { use: null }, alerts: { enabled: true, answers: true, last: null }
      };
    });
  };
  API.systemHealthHistory = function (days) {
    return withMock(get("/api/system-health/history?days=" + days), function () { return { days: days, started_at: null, cameras: [] }; });
  };
  API.systemHealthProblems = function () {
    return withMock(get("/api/system-health/problems"), function () { return { problems: [] }; });
  };
  API.putSystemHealthSettings = function (patch) { return send("PUT", "/api/system-health/settings", patch); };

  /* In demo mode there is no media server: thumbnails fall back to the
   * colour placeholder tiles, video to the player placeholder. An
   * offline backend shows the offline state, not these placeholders. */
  API.isMockThumb = function (clip) {
    return API.MOCK || !clip || !clip.thumbnail_url;
  };
  API.isMockVideo = function () { return !!API.MOCK; };

  /* ---- settings kept by Blink (blinkdevice.js) ---- */

  var NO_BLINK = function () { throw new Error("The demo data has no Blink account. It needs a real server."); };
  API.nightVision = function (id) { return withMock(get("/api/blink-settings/night-vision/" + encodeURIComponent(id)), NO_BLINK); };
  API.setNightVision = function (id, value) { return send("PUT", "/api/blink-settings/night-vision/" + encodeURIComponent(id), { value: value }); };
  API.blinkAlerts = function () { return withMock(get("/api/blink-settings/alerts"), NO_BLINK); };
  API.setBlinkAlert = function (flag, on) { return send("PUT", "/api/blink-settings/alerts", { flag: flag, on: on }); };
  API.usbDrive = function () { return withMock(get("/api/usb-drive"), NO_BLINK); };
  API.ejectUsbDrive = function (id) { return send("POST", "/api/usb-drive/" + encodeURIComponent(id) + "/eject"); };
  API.mountUsbDrive = function (id) { return send("POST", "/api/usb-drive/" + encodeURIComponent(id) + "/mount"); };

  /* ------------------------------------------------ arming */

  API.arming = function () {
    return withMock(get("/api/arming"), function () { return { available: false, systems: [], cameras: [], next: null }; });
  };
  API.armSystem = function (id, on) { return send("PUT", "/api/arming/system/" + encodeURIComponent(id), { armed: on }); };
  API.armCamera = function (id, on) { return send("PUT", "/api/arming/camera/" + encodeURIComponent(id), { armed: on }); };
  API.armingSchedule = function () {
    return withMock(get("/api/arming/schedule"), function () { return { enabled: false, rules: [], log: [], next: null }; });
  };
  API.setArmingSchedule = function (on) { return send("PUT", "/api/arming/schedule", { enabled: on }); };
  API.saveArmingRule = function (id, rule) {
    return send(id ? "PUT" : "POST", "/api/arming/schedule/rules" + (id ? "/" + encodeURIComponent(id) : ""), rule);
  };
  API.deleteArmingRule = function (id) { return send("DELETE", "/api/arming/schedule/rules/" + encodeURIComponent(id)); };

  /* ------------------------------------------------ Home Assistant */

  API.homeAssistant = function () {
    return withMock(get("/api/homeassistant"), function () {
      return { url: "", app_url: "", publish: false, token_saved: false, available: false, publishing: {} };
    });
  };
  API.saveHomeAssistant = function (patch) { return send("PUT", "/api/homeassistant", patch); };
  API.testHomeAssistant = function () { return send("POST", "/api/homeassistant/test"); };
  API.homeAssistantDevices = function () {
    return withMock(get("/api/homeassistant/devices"), function () { return { available: false, devices: [], mine: [] }; });
  };
  API.saveHomeAssistantDevices = function (services) { return send("PUT", "/api/homeassistant/devices", { services: services }); };
  API.testHomeAssistantDevices = function () { return send("POST", "/api/homeassistant/devices/test"); };

  /* ------------------------------------------------ corrections and wasted recordings */

  API.learned = function () {
    return withMock(get("/api/ai/learned"), function () {
      return { on: true, online: false, min_times: 2, max_notes: 5, max_age_days: 180, cameras: [] };
    });
  };
  API.forgetLearned = function (camera, wrong, right) {
    return send("POST", "/api/ai/learned/forget", { camera: camera, wrong: wrong, right: right });
  };
  API.clearLearned = function () { return send("POST", "/api/ai/learned/clear"); };
  /* query: {days}, {start, end} or nothing for every clip. */
  API.wasted = function (query) {
    var qs = new URLSearchParams();
    Object.keys(query).forEach(function (k) { if (query[k]) qs.set(k, query[k]); });
    return withMock(get("/api/wasted?" + qs), function () {
      throw new Error("The demo data has no report. It needs a real server.");
    });
  };

  /* ------------------------------------------------ accounts */

  API.people = function () {
    return withMock(get("/api/auth/users"), function () {
      return { users: [{ id: "demo", email: "demo@example.com", name: "Demo admin", role: "admin", disabled: false, last_login_at: null }] };
    });
  };
  API.addPerson = function (p) { return send("POST", "/api/auth/users", p); };
  API.changePerson = function (id, patch) { return send("PATCH", "/api/auth/users/" + encodeURIComponent(id), patch); };
  API.removePerson = function (id) { return send("DELETE", "/api/auth/users/" + encodeURIComponent(id)); };
  API.changeMyPassword = function (now, next) {
    return send("POST", "/api/auth/password", { current_password: now, new_password: next });
  };
  /* ------------------------------------------------ regular photos */

  function photoPath(cid) { return "/api/photos/" + encodeURIComponent(cid); }
  API.photos = function () {
    return withMock(get("/api/photos"), function () {
      return { cameras: [], disk_low: false, bytes: 0, min_days: 3, keep_days: 365, keep_daily: true, daily_at: "12:00" };
    });
  };
  API.savePhotoSettings = function (patch) { return send("PUT", "/api/photos/settings", patch); };
  API.oldPhotos = function (days, daily) { return get("/api/photos/old?keep_days=" + days + "&keep_daily=" + !!daily); };
  API.photoList = function (cid, q) {
    return withMock(get(photoPath(cid) + "/list?" + new URLSearchParams(q || {})), function () { return { photos: [], more: false }; });
  };
  API.photoDays = function (cid, month) {
    return withMock(get(photoPath(cid) + "/days?month=" + month), function () { return { days: {} }; });
  };
  API.photo = function (cid, id) { return get(photoPath(cid) + "/photo/" + id); };
  API.photoUrl = function (cid, id, small) { return url(photoPath(cid) + "/photo/" + id + ".jpg" + (small ? "?small=1" : "")); };
  API.deletePhoto = function (cid, id) { return send("DELETE", photoPath(cid) + "/photo/" + id); };
  API.seasonLook = function (cid, q) { return get(photoPath(cid) + "/season?" + new URLSearchParams(q)); };
  API.startSeason = function (cid, body) { return send("POST", photoPath(cid) + "/season", body); };
  API.seasonJob = function () {
    return withMock(get("/api/photos/season"), function () { return { job: null }; });
  };
  API.stopSeason = function (id) { return send("DELETE", "/api/photos/season/" + id); };
  API.seasonUrl = function (id) { return url("/api/photos/season/" + id + "/file"); };
  /* ---- several clips at once (select.js), and highlights.js ---- */
  API.tagClips = function (ids, tag, action) {
    return mockSend(send("POST", "/api/picks/tags", { ids: ids.map(String), tag: tag, action: action }), function () {
      return { changed: [], same: 0, left: ids.map(function (id) { return { id: id, reason: "Demo mode saves nothing." }; }) };
    });
  };
  API.backupSizes = function () {
    return withMock(get("/api/backup"), function () {
      var some = { files: 12, bytes: 60000000 };
      return { parts: { videos: some, tags: some, photos: { files: 0, bytes: 0 }, highlights: some, settings: some, cache: some, keys: some },
        cameras: ["Front Door", "Garden"].map(function (n) { return { name: n, parts: { videos: some, tags: some, photos: { files: 0, bytes: 0 }, cache: some } }; }) };
    });
  };
  API.autoBackup = function () {
    return withMock(get("/api/backups"), function () {
      return { on: false, unit: "days", every: 1, time: "03:30", parts: ["videos", "thumbnails", "tags", "photos", "highlights", "settings"], cameras: null,
        folders: { videos: "videos", thumbnails: "thumbnails", tags: "tags" }, place: null, password_saved: false,
        all_cameras: ["Front Door", "Garden"], next: null, last_ok: null, result: null, job: null };
    });
  };
  API.putAutoBackup = function (patch) { return send("PUT", "/api/backups", patch); };
  API.putBackupPlace = function (place) { return send("PUT", "/api/backups/place", place); };
  API.runAutoBackup = function () { return send("POST", "/api/backups/run"); };
  API.stopAutoBackup = function () { return send("POST", "/api/backups/stop"); };
  API.restoreAutoBackup = function () { return send("POST", "/api/backups/restore"); };
  API.askBackup = function (choice) { return send("POST", "/api/backup", choice); };
  API.restoreStatus = function () { return withMock(get("/api/restore"), function () { return { state: "idle", last: null }; }); };
  API.startRestore = function (choice) { return send("POST", "/api/restore", choice); };
  API.forgetRestore = function () { return send("DELETE", "/api/restore"); };
  /* fetch can't say how far an upload has got, so this one is older style. */
  API.uploadBackup = function (file, progress) {
    return new Promise(function (done, failed) {
      var x = new XMLHttpRequest();
      x.open("POST", url("/api/restore/upload"));
      x.setRequestHeader("Content-Type", "application/zip");
      x.upload.onprogress = function (e) { if (e.lengthComputable) progress(e.loaded / e.total); };
      x.onerror = function () { failed(new Error("The upload stopped. Check the connection, then try again.")); };
      x.onload = function () {
        var data = {};
        try { data = JSON.parse(x.responseText); } catch (e) { /* not from the app */ }
        if (x.status === 200) done(data);
        else failed(new Error(reason(data, x.status)));
      };
      x.send(file);
    });
  };
  API.askZip = function (ids) { return send("POST", "/api/picks/zip", { ids: ids.map(String) }); };
  API.openDownload = function (path) {
    var a = document.createElement("a");
    a.href = url(path);
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
  };
  API.highlights = function () { return withMock(get("/api/highlights"), function () { return { days: [], job: null }; }); };
  API.highlightsLatest = function () { return withMock(get("/api/highlights/latest"), function () { return { video: null }; }); };
  API.highlightsJob = function () { return withMock(get("/api/highlights/job"), function () { return { job: null }; }); };
  /* id is "2026-12-30-day" or "2026-12-30-night" */
  API.makeHighlights = function (id) { return send("POST", "/api/highlights", { date: id.slice(0, 10), kind: id.slice(11) }); };
  API.stopHighlights = function () { return send("DELETE", "/api/highlights/job"); };
  API.highlightsSettings = function () {
    return withMock(get("/api/highlights/settings"), function () { return { auto: false, time: "08:00", keep_days: 14, max_mb: 1000, used: 0, videos: 0 }; });
  };
  API.putHighlightsSettings = function (patch) { return send("PUT", "/api/highlights/settings", patch); };
  /* made_at in the address: a video made again is not the cached one. */
  API.highlightsFileUrl = function (v, download) { return url("/api/highlights/" + v.id + "/file?v=" + v.made_at + (download ? "&download=true" : "")); };
  API.highlightsPictureUrl = function (v) { return url("/api/highlights/" + v.id + "/picture?v=" + v.made_at); };

  /* ------------------------------------------------ Apple Home (admins) */

  API.appleHome = function () {
    return withMock(get("/api/applehome"), function () {
      return { enabled: false, arming: false, reencode: false, cameras: [], sensors: [], subjects: [], token_made_at: null, bridge: { connected: false, seen: null }, quick_checks: true };
    });
  };
  API.saveAppleHome = function (patch) { return send("PUT", "/api/applehome", patch); };
  API.addAppleHomeSensor = function (sensor) { return send("POST", "/api/applehome/sensors", sensor); };
  API.removeAppleHomeSensor = function (id) { return send("DELETE", "/api/applehome/sensors/" + encodeURIComponent(id)); };
  API.newAppleHomeToken = function () { return send("POST", "/api/applehome/token"); };
  API.cancelAppleHomeToken = function () { return send("DELETE", "/api/applehome/token"); };
  API.appleHomePairing = function () { return send("POST", "/api/applehome/pairing"); };
})();
