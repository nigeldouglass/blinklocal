/* ============================================================
 * speed.js - the speed button under a video, such as 1.0x, and its panel.
 * Every video starts at 1.0x each time its page is opened.
 * ============================================================ */
(function () {
  "use strict";
  /* At 0 the picture would stand still, and Chrome refuses anything
   * under 0.0625, so 0.1 is the slowest. */
  var LEAST = 0.1, MOST = 4, STEP = 0.05, PRESETS = [0.5, 1, 1.5, 2, 4];
  var shut = null;      /* closes the panel, while it is open */

  function tidy(n) { return Math.max(LEAST, Math.min(MOST, Math.round(n / STEP) * STEP)).toFixed(2); }
  function short(n) { n = +(+n).toFixed(2); return (n % 1 ? n : n.toFixed(1)) + "x"; }   /* 1.0x, 1.25x */

  /* set(speed) changes the video at once. The page behind stays usable,
   * so the video can be played and moved through with the panel open. */
  function open(now, set, button) {
    var icon = window.Views.icon, d = document.createElement("dialog");
    d.className = "speed";
    d.setAttribute("aria-label", "Playback speed");
    d.tabIndex = -1;
    d.innerHTML = '<output></output><div class="speedbar"><button class="btn ic" data-by="-1" aria-label="Slower">' + icon("zoomout") + "</button>" +
      '<input type="range" min="' + LEAST + '" max="' + MOST + '" step="' + STEP + '" aria-label="Speed">' +
      '<button class="btn ic" data-by="1" aria-label="Faster">' + icon("zoomin") + "</button></div>" +
      '<div class="speedset">' + PRESETS.map(function (s) {
        return '<button class="btn" data-speed="' + s + '">' + (s % 1 ? s : s.toFixed(1)) + (s === 1 ? "<small>Normal</small>" : "") + "</button>";
      }).join("") + '</div><button class="btn wide" data-done>Done</button>';
    var bar = d.querySelector("input");
    function paint() {
      bar.value = now;
      bar.setAttribute("aria-valuetext", short(now));
      d.querySelector("output").textContent = now + "x";
      d.querySelector('[data-by="-1"]').disabled = +now <= LEAST;
      d.querySelector('[data-by="1"]').disabled = +now >= MOST;
      d.querySelectorAll("[data-speed]").forEach(function (b) {
        b.setAttribute("aria-pressed", String(+b.getAttribute("data-speed") === +now));
      });
    }
    function change(n) { now = tidy(n); paint(); set(+now); }
    bar.addEventListener("input", function () { change(+bar.value); });
    /* A press anywhere but the panel and the player closes it. */
    function away(ev) { if (!ev.target.closest("dialog.speed,.stage,.mombar,[data-speedbtn]")) shut(); }
    function key(ev) { if (ev.key === "Escape") { ev.preventDefault(); shut(); } }
    d.addEventListener("click", function (ev) {
      var b = ev.target.closest("button");
      if (!b) return;
      if (b.hasAttribute("data-by")) change(+now + b.getAttribute("data-by") * STEP);
      else if (b.hasAttribute("data-speed")) change(+b.getAttribute("data-speed"));
      else shut();
    });
    /* Before the page acts on it: Play swaps its own icon when pressed. */
    document.addEventListener("click", away, true);
    document.addEventListener("keydown", key);
    shut = function () {
      if (d.contains(document.activeElement)) button.focus({ preventScroll: true });
      window.removeEventListener("hashchange", shut);
      document.removeEventListener("click", away, true);
      document.removeEventListener("keydown", key);
      button.setAttribute("aria-expanded", "false");
      d.remove();
      shut = null;
    };
    window.addEventListener("hashchange", shut);
    now = tidy(now);
    paint();
    document.body.appendChild(d);
    d.show();
    /* On the slider or a button the focus would draw a box. */
    d.focus({ preventScroll: true });
    button.setAttribute("aria-expanded", "true");
    /* On a short screen, bring the video clear of the panel. */
    var stage = document.querySelector(".clipstage"), r = stage && stage.getBoundingClientRect();
    if (r && (r.top < 0 || r.bottom > d.getBoundingClientRect().top)) stage.scrollIntoView({ block: "start" });
  }

  window.Speed = {
    html: function () { return '<button class="btn" data-speedbtn aria-haspopup="dialog"></button>'; },
    /* root holds the button from html(). */
    bind: function (root, video) {
      var button = root.querySelector("[data-speedbtn]");
      function paint() {
        button.textContent = short(video.playbackRate);
        button.setAttribute("aria-label", "Playback speed, " + button.textContent);
      }
      /* A video goes back to its default speed with each new file. */
      function set(n) { video.defaultPlaybackRate = video.playbackRate = n; paint(); }
      button.addEventListener("click", function () {
        if (shut) shut(); else open(video.playbackRate, set, button);
      });
      /* The browser's own player has a speed menu too. */
      video.addEventListener("ratechange", paint);
      set(1);
    }
  };
})();
