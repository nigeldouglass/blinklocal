/* ============================================================
 * homescreen.js - how to put the app on a phone's home screen,
 * shown at the end of the Phone set-up page.
 * There is no service worker on purpose: updates reach phones through
 * /version (see app.js), and a cached app would get in the way.
 * ============================================================ */

(function () {
  "use strict";

  var H = window.HomeScreen = {};
  var V = window.Views, esc = V.esc;

  /* True when opened from its own icon rather than in a browser. */
  H.open = function () {
    return navigator.standalone === true || !!(window.matchMedia && window.matchMedia("(display-mode: standalone)").matches);
  };

  var STEPS = {
    iphone: ["Open this page in <b>Safari</b>, at the address you normally use.",
      "Tap <b>Share</b>, then <b>Add to Home Screen</b>. On some iPhones, Share is behind the <b>…</b> button.",
      "If there is a switch called <b>Open as Web App</b>, leave it on. Tap <b>Add</b>.",
      "Open BlinkLocal from its new icon and sign in once more. The icon keeps its own sign-in."],
    android: ["Open this page in <b>Chrome</b>, at the secure address if you have set it up.",
      "Tap the menu (three dots), then <b>Add to Home screen</b>.",
      "Choose <b>Install</b> if it is offered. Otherwise you get a shortcut that opens in Chrome."]
  };

  function secure() {
    return '<details class="card"><summary>Trust the secure address on this iPhone</summary><p class="saved" style="margin:0 14px">Sharing clips only works from ' + esc(API.httpsOrigin()) + ', and each phone has to trust it once.</p><ol class="steps" style="margin-top:0">' +
      (H.open() ? "<li>Open this page in Safari to do the rest. It can't be done from the home screen icon.</li>" :
        '<li><a href="/api/certs/ca.mobileconfig">Get the certificate</a>, then tap <b>Allow</b>.</li>') +
      "<li>In the iPhone's Settings, tap <b>Profile Downloaded</b> and install it.</li>" +
      "<li>Go to <b>General</b>, <b>About</b>, <b>Certificate Trust Settings</b> and turn on <b>" + esc(document.querySelector('meta[name="ca-name"]').content) + "</b>.</li>" +
      "<li>Open the secure address in Safari, and add that one to your home screen.</li></ol></details>";
  }

  H.howTo = function (kind) {
    return '<h3 class="sgrp">Add to your home screen</h3>' +
      (H.open() ? '<p class="saved">You are using the home screen app now. It looks for updates whenever you come back to it.</p>'
        : '<p class="saved">BlinkLocal then opens from its own icon and fills the screen.</p><ol class="card steps">' +
          STEPS[kind].map(function (t) { return "<li>" + t + "</li>"; }).join("") + "</ol>") +
      '<p class="saved">Links in ntfy alerts still open in the browser, so stay signed in there too.</p>' +
      (kind === "iphone" ? secure() : "");
  };
})();
