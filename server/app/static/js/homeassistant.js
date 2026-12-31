/* ============================================================
 * homeassistant.js - the "Home Assistant" settings page: the
 * connection and sensors (admin), and which phones and speakers get
 * your own alerts (everyone).
 * ============================================================ */

(function () {
  "use strict";

  var H = window.HomeAssistant = {};
  var V = window.Views, S = window.Settings, esc = V.esc;

  /* "recent" is false when an old clip has only now been tagged. */
  H.EXAMPLE = [
    "alias: Say what Blink saw",
    "triggers:",
    "  - trigger: event",
    "    event_type: blink_clip",
    "conditions:",
    "  - condition: template",
    "    value_template: >-",
    "      {{ trigger.event.data.recent",
    "         and 'person' in trigger.event.data.tags }}",
    "actions:",
    "  - action: tts.speak",
    "    target:",
    "      entity_id: tts.home_assistant_cloud",
    "    data:",
    "      media_player_entity_id: media_player.kitchen",
    "      message: >-",
    "        {{ trigger.event.data.camera }}.",
    "        {{ trigger.event.data.summary }}",
    "mode: queued"
  ].join("\n");

  /* The Clipboard API only exists on https; the old way works on both. */
  async function copy(area) {
    try { await navigator.clipboard.writeText(area.value); return true; }
    catch (e) {
      area.focus();
      area.setSelectionRange(0, area.value.length);
      try { return document.execCommand("copy"); } catch (e2) { return false; }
    }
  }

  function connection(s) {
    var K = S.kit;
    function field(id, label, hint, type, value, ph) {
      return '<div class="row v"><label for="' + id + '"><b>' + label + "</b><small>" + hint + "</small></label>" +
        '<input class="fld" id="' + id + '" type="' + type + '" autocomplete="' + (type === "password" ? "new-password" : "off") +
        '" autocapitalize="none" spellcheck="false" value="' + esc(value) + '" placeholder="' + esc(ph) + '"></div>';
    }
    return '<h3 class="sgrp">Connection</h3>' + K.card(
      field("haUrl", "Home Assistant address", "On your home network. If a name ending in .local isn't found, use the IP address.", "url", s.url, "http://192.168.1.20:8123") +
      field("haToken", "Access token", s.token_saved ? "A token is saved. Paste a new one to replace it."
        : "In Home Assistant, open your profile, then Security, and create a long-lived access token. It must be an administrator's profile. The token is kept on this server and never shown again.", "password", "", s.token_saved ? "Saved" : "") +
      field("haApp", "This app's address", "Phones use it to load an alert's picture and open the clip. Leave it empty to send alerts without either.", "url", s.app_url, location.origin) +
      K.row("Connection", "", '<span class="val" id="haConn" role="status">Not tested</span>')) +
      K.acts('<button class="btn" id="haTest"' + (s.available ? "" : " disabled") + ">Test connection</button>") +
      '<h3 class="sgrp">Sensors and events</h3>' + K.card(
      K.swRow("haPublish", s.publish, "Send camera readings", "Each camera's online state, battery, temperature, last clip, tags and summary, and an event when a new clip is tagged.") +
      (s.publish && s.available ? K.row("Last sent", s.publishing.error ? '<span class="bad">' + esc(s.publishing.error) + "</span>" : "",
        '<span class="val">' + (s.publishing.last_ok ? esc(V.recent(new Date(s.publishing.last_ok * 1000).toISOString())) : "Not yet") + "</span>") : ""));
  }

  function mineCard(d, error) {
    var K = S.kit, listed = d.devices.map(function (x) { return x.id; });
    var gone = d.mine.filter(function (id) { return listed.indexOf(id) < 0; });
    var rows = d.devices.concat(gone.map(function (id) { return { id: id, name: id.replace(/^mobile_app_/, "").replace(/_/g, " "), gone: true }; }))
      .map(function (x) {
        return K.swRow("haDev-" + esc(x.id), d.mine.indexOf(x.id) >= 0, esc(x.name), x.gone ? "Home Assistant no longer lists this." : x.phone ? "Home Assistant phone app" : "No picture");
      }).join("");
    return '<h3 class="sgrp">Where your alerts go</h3><p class="muted" style="margin-bottom:12px">Your own choice. It doesn\'t change anyone else\'s.</p>' +
      (error ? S.kit.note("b", "Your devices can't be listed", esc(error)) : K.card(rows || K.row("Nothing to choose yet", "Sign in to the Home Assistant app on your phone, then come back here."))) +
      (d.mine.length ? K.acts('<button class="btn" id="haDevTest">Send me a test alert</button>') : "");
  }

  H.page = async function (body) {
    var K = S.kit, u = UI.user(), admin = !!(u && u.role === "admin");
    var s = await API.homeAssistant();
    var mine = null, mineError = "";
    if (s.available && u) {
      try { mine = await API.homeAssistantDevices(); }
      catch (e) { if (e.offline || e.status === 401) throw e; mine = { devices: [], mine: [] }; mineError = e.message; }
    }
    if (!body.isConnected) return;
    if (!admin && !s.available) {
      body.innerHTML = '<div class="card empty"><p style="margin:0">Home Assistant isn\'t connected. An admin can set it up here.</p></div>';
      return;
    }
    body.innerHTML = (admin ? connection(s) : "") + (mine ? mineCard(mine, mineError) : "") +
      (mine ? '<details class="card armmore"><summary>What to know about alerts and pictures</summary><p>Alerts to a phone usually pass through Google\'s and Apple\'s message services, which could read the title and text. The picture doesn\'t: the phone loads it from this app.</p>' +
        "<p>The picture's link opens that one picture for an hour, with no sign-in. The phone must be able to reach this app, so pictures don't load away from home without a VPN. On an iPhone with an https address, install and trust the BlinkLocal certificate first.</p></details>" : "") +
      (admin ? '<h3 class="sgrp">Example automation</h3><p class="muted" style="margin-bottom:12px">Reads the summary aloud when a person is seen. In Home Assistant, create an automation, choose Edit in YAML and paste this. Change the two entity names to your own.</p>' +
        '<textarea class="fld armcode" id="haYaml" rows="19" readonly spellcheck="false" aria-label="Example automation"></textarea>' +
        K.acts('<button class="btn" id="haCopy">Copy</button>') + K.SAVES : "");

    if (admin) {
      body.querySelector("#haYaml").value = H.EXAMPLE;
      var save = function (key) {
        return async function (v) {
          var p = {};
          p[key] = v;
          await API.saveHomeAssistant(p);
          /* The token, the test button and the devices all hang on these. */
          if (key !== "app_url") setTimeout(function () { if (body.isConnected) H.page(body); }, 50);
        };
      };
      K.onField(body, "haUrl", save("url"));
      K.onField(body, "haApp", save("app_url"));
      K.onField(body, "haToken", function (v) { return v ? save("token")(v) : null; });
      K.onSwitch(body, "haPublish", function (on) {
        if (on && !s.available) throw new Error("Save the address and token first.");
        return API.saveHomeAssistant({ publish: on });
      });
      K.onClick(body, "haTest", async function () {
        var out = body.querySelector("#haConn");
        out.textContent = "Testing…";
        try {
          var r = await API.testHomeAssistant();
          out.innerHTML = '<i class="dot"></i> Connected' + (r.version ? ", version " + esc(r.version) : "");
        } catch (e) { out.innerHTML = '<i class="dot b"></i> Not connected'; throw e; }
      });
      K.onClick(body, "haCopy", async function () {
        var ok = await copy(body.querySelector("#haYaml"));
        UI.toast(ok ? "Copied" : "Copying didn't work. Select the text and copy it.", ok ? "ok" : "bad");
      });
    }
    if (!mine) return;
    var chosen = mine.mine.slice();
    mine.devices.map(function (x) { return x.id; }).concat(chosen).filter(function (id, i, all) { return all.indexOf(id) === i; }).forEach(function (id) {
      K.onSwitch(body, "haDev-" + CSS.escape(id), async function (on) {
        var want = chosen.filter(function (x) { return x !== id; }).concat(on ? [id] : []);
        chosen = (await API.saveHomeAssistantDevices(want)).mine;
        if (!body.querySelector("#haDevTest") === !!chosen.length) setTimeout(function () { if (body.isConnected) H.page(body); }, 250);
      });
    });
    K.onClick(body, "haDevTest", async function () {
      await API.testHomeAssistantDevices();
      UI.toast("Test alert handed to Home Assistant", "ok");
    });
  };
})();
