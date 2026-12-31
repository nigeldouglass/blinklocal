/* ============================================================
 * sendfiles.js - hand videos to the device's share menu.
 *
 * iOS opens the menu only within a few seconds of a tap, and only on
 * the secure address. So the caller gets one word back and decides:
 *   "shared", "closed" (the person shut the menu), "late" (the tap was
 *   too long ago: ask for another) or "none" (this browser can't).
 * Nothing may be awaited between the tap and this call.
 * ============================================================ */
(function () {
  "use strict";
  window.sendFiles = function (files, title) {
    if (!navigator.share) return Promise.resolve("none");
    var p;
    try { p = navigator.share({ files: files, title: title }); }
    catch (e) { p = Promise.reject(e); }
    return p.then(function () { return "shared"; }, function (e) {
      return e && e.name === "AbortError" ? "closed" : e && e.name === "NotAllowedError" ? "late" : "none";
    });
  };
  /* What to say when a share turned into a download. */
  window.sendFiles.savedInstead = function (what) {
    return window.isSecureContext ? what + " downloaded instead. This browser has no share menu for it."
      : what + " downloaded instead. Sharing only works from the secure address: " + API.httpsOrigin();
  };
})();
