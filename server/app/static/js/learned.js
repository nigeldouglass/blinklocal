/* ============================================================
 * learned.js - Learning from corrections, a page under Settings > AI.
 * The server works out what was learned (app/ai/learn.py); admins can
 * see it, take one thing back or clear it all.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, S = window.Settings, P = S.parts, esc = V.esc;

  function times(n) { return n === 1 ? "once" : n === 2 ? "twice" : n + " times"; }
  function what(l) {
    if (l.wrong && l.right) return V.cap(l.wrong) + " changed to " + l.right;
    return l.wrong ? V.cap(l.wrong) + " taken off" : V.cap(l.right) + " added";
  }
  function why(l, d) {
    if (!d.on) return "Not used while this is off";
    return { used: "Told to the AI", once: "Not used until it happens again",
             mixed: "Not used, because it has been corrected both ways here",
             unclear: "Not used, because it is too long or has unusual characters",
             extra: "Not used, because only the " + d.max_notes + " most common are" }[l.status] || "";
  }

  async function draw(body) {
    if (!P.isAdmin()) { body.innerHTML = '<p class="saved">Only an admin can see this.</p>'; return; }
    var d = await API.learned();

    function camera(c, i) {
      return '<h3 class="sgrp">' + esc(c.camera) + "</h3>" + P.card(c.lessons.map(function (l, k) {
        return P.row(esc(what(l)), V.cap(times(l.times)) + (l.times > 1 ? ", last on " : ", on ") + DateRange.show(DateRange.key(l.last)) + ". " + why(l, d) + ".",
          '<button class="btn" data-forget="' + i + "," + k + '" aria-label="Remove: ' + esc(what(l) + ", " + c.camera) + '">Remove</button>');
      }).join("")) + (d.on && c.note ? '<details class="card"><summary>What the AI is told</summary><p class="muted lnote">' + esc(c.note) + "</p></details>" : "");
    }
    function paint() {
      body.innerHTML = P.card(P.swRow("lnOn", d.on, "Learn from corrections",
          "When the same tag keeps being corrected on a camera, the AI is told about it with later clips from that camera.")) + P.SAVES +
        '<p class="muted gap">The same correction has to be made ' + times(d.min_times) + ", and it counts for " + d.max_age_days +
        " days. The AI is only given words, never pictures from other clips" + (d.online ? ". Your online service gets those words too" : "") +
        ". It still has to be as sure of a tag as you ask for in Tags and summaries. How much this helps hasn't been measured.</p>" +
        (d.cameras.length ? d.cameras.map(camera).join("") +
          P.acts('<button class="btn danger" id="lnClear">Clear everything learned</button>') +
          '<p class="saved">Removing something here doesn\'t change the tags on any clip.</p>'
          : '<div class="card empty gap"><h2>Nothing learned yet</h2><p>Open a clip with a wrong tag, take it off and add the right one. It will show here.</p></div>');
      P.onSwitch(body, "lnOn", async function (on) {
        await API.putAiSettings({ learn_corrections: on });
        d.on = on;
        paint();
        body.querySelector("#lnOn").focus();
      });
      P.onClick(body, "lnClear", async function () {
        if (!await UI.confirm("Clear everything learned?", "The AI is no longer told about any correction made so far, on any camera. The tags on your clips stay as they are. This can't be undone.", "Clear", true)) return;
        d = await API.clearLearned();
        paint();
        body.querySelector("#lnOn").focus();
        UI.toast("Cleared", "ok");
      });
    }
    body.onclick = async function (ev) {
      var b = ev.target.closest("[data-forget]");
      if (!b) return;
      var at = b.getAttribute("data-forget").split(","), c = d.cameras[at[0]], l = c.lessons[at[1]];
      b.disabled = true;
      try {
        d = await API.forgetLearned(c.camera, l.wrong, l.right);
        paint();
        (body.querySelector("[data-forget]") || body.querySelector("#lnOn")).focus();
        UI.toast("Removed", "ok");
      } catch (e) { b.disabled = false; UI.toast("Not removed. " + e.message, "bad"); }
    };
    paint();
  }

  /* With the other AI pages; the menu keeps groups in the order listed. */
  var last = S.SECTIONS.map(function (s) { return s.group; }).lastIndexOf("AI");
  V.PATHS.learn = '<path d="M4 6.500A2.500 2.500 0 0 1 6.500 4H20v13H6.500A2.500 2.500 0 0 0 4 19.500zM4 19.500A2.500 2.500 0 0 0 6.500 20H20v-3M9 10.500l2 2 4.500-4.500"/>';
  S.SECTIONS.splice(last + 1, 0, { id: "learned", group: "AI", admin: true, icon: "learn", title: "Learning from corrections",
    text: "What changed tags have taught the AI", words: "mistakes wrong tags improve feedback examples forget clear", draw: draw });
})();
