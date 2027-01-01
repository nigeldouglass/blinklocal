/* ============================================================
 * aialerts.js - the alerts that need the AI: a summary of last night,
 * and clips that fit what someone described in their own words. Both are
 * only offered while an AI is connected.
 * ============================================================ */

(function () {
  "use strict";

  var A = window.AiAlerts = {};
  var K = window.Settings.kit, esc = window.Views.esc;
  var MOST = 10;

  /* Which of these pages can be used now. None when it can't be told. */
  A.now = async function () {
    try { return await API.aiNow(); } catch (e) { return { connected: false, can_match: false }; }
  };
  A.offered = function (ai, id) { return id === "described" ? ai.can_match : ai.connected; };

  function away(was) {
    return K.note("w", "This needs the AI", "No AI is connected to this server right now." +
      (was ? " Your choices are kept, and it starts again by itself once the AI is back." : ""));
  }
  function off(s) {
    return s.enabled ? "" : K.note("w", "Your alerts are off", "Nothing here is sent until you turn them on.", '<a class="btn" href="#/settings/alerts">Open</a>');
  }
  async function load() { return Promise.all([API.aiNow(), API.myAlerts()]); }

  /* ------------------------------------------------------- morning summary */

  A.morning = async function (body) {
    var got = await load(), s = got[1].settings, m = s.morning;
    if (!got[0].connected) { body.innerHTML = away(m.enabled); return; }
    body.innerHTML = off(s) + K.card(K.swRow("mOn", m.enabled, "Send me a morning summary", "Such as “3 hedgehog visits and a fox at 2:10 AM”.") +
      (m.enabled ? K.row("At", "From 4:00 AM to 11:00 AM", '<input class="fld" type="time" id="mTime" min="04:00" max="11:00" aria-label="Send the summary at" value="' + esc(m.time) + '">') : "")) +
      '<p class="muted alnote">It counts animal visits from 6:00 PM until then, leaving out cameras whose alerts you turned off. It opens that night\'s video when there is one. If the AI is off at that time, the summary is sent when it is back, until noon. In your quiet hours it waits for them to end.</p>' + K.SAVES;
    K.onSwitch(body, "mOn", async function (on) {
      await API.putMyAlerts({ morning: { enabled: on } });
      await A.morning(body);
      body.querySelector("#mOn").focus();
    });
    K.onField(body, "mTime", function (v) {
      if (!v) throw new Error("Choose a time.");
      return API.putMyAlerts({ morning: { time: v } });
    });
  };

  /* ------------------------------------------------------- alerts by description */

  A.described = async function (body) {
    var got = await load(), ai = got[0], s = got[1].settings, d = s.described;
    if (!ai.can_match) { body.innerHTML = away(d.enabled); return; }
    body.innerHTML = off(s) +
      (ai.tags_new_clips ? "" : K.note("w", "New clips aren't being tagged", "The AI has to look at a clip first. An admin can turn that on in Tags and summaries.")) +
      K.card(K.swRow("dOn", d.enabled, "Alerts by description", "Say what you want to hear about, in your own words.")) +
      (!d.enabled ? "" : '<h3 class="sgrp">Tell me about</h3>' + K.card('<div id="dList"></div>' +
        '<form class="row v" id="dAdd"><div class="addtag"><input class="fld" aria-label="Describe what to look for" placeholder="Such as a fox near the gate" autocomplete="off" maxlength="80"><button class="btn">Add</button></div></form>') +
      '<p class="muted alnote">These add to what you already get. The AI compares them with the camera\'s name, the time and what it wrote about the clip, so use your cameras\' names for places. It can miss things and get them wrong.' +
        (ai.online ? " Your words are sent to the online AI service this server uses." : "") + "</p>") + K.SAVES;
    K.onSwitch(body, "dOn", async function (on) {
      await API.putMyAlerts({ described: { enabled: on } });
      await A.described(body);
      body.querySelector("#dOn").focus();
    });
    var list = body.querySelector("#dList"), form = body.querySelector("#dAdd");
    if (!list) return;
    var input = form.querySelector("input"), busy = false;
    function draw() {
      list.innerHTML = d.texts.map(function (t, i) {
        return K.row(esc(t), "", '<button type="button" class="btn" data-drop="' + i + '" aria-label="Remove ' + esc(t) + '">Remove</button>');
      }).join("");
    }
    async function put(texts) {
      if (busy) return false;
      busy = true;
      try {
        d = (await API.putMyAlerts({ described: { texts: texts } })).settings.described;
        draw();
        body.querySelector(".saved").textContent = "Saved.";
        return true;
      } catch (e) { UI.toast("Not saved. " + K.why(e), "bad"); return false; }
      finally { busy = false; }
    }
    list.addEventListener("click", async function (ev) {
      var b = ev.target.closest("[data-drop]");
      if (!b) return;
      var gone = +b.getAttribute("data-drop");
      if (await put(d.texts.filter(function (_t, i) { return i !== gone; }))) input.focus();
    });
    form.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      var text = input.value.trim();
      if (!text) return;
      if (d.texts.length >= MOST) { UI.toast("You can have up to " + MOST + " descriptions. Remove one first.", "bad"); return; }
      if (await put(d.texts.concat([text]))) input.value = "";
    });
    draw();
  };
})();
