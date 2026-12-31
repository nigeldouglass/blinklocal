/* ============================================================
 * blinksignin.js - signing this server in to Blink: the email and
 * password, the one-time code, or trying again. Home shows it before
 * there is anything else to show, and Settings on its Blink page.
 * What is typed goes to the server once and is not kept here.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, esc = V.esc, icon = V.icon;
  var B = window.BlinkSignIn = {};

  /* What has to happen next, from GET /api/account/status. A code
   * request lives in the server's memory, so after a restart there may
   * be one that no code can complete. */
  B.step = function (s) {
    if (s.state === "logged_in") return "";
    if (s.state === "needs_otp" && s.pending_otp !== false) return "code";
    return s.details_needed || s.credentials_rejected ? "details" : "again";
  };

  /* For anyone who can't sign it in themselves. */
  B.ask = function () {
    return '<div class="start"><h2>Not signed in to Blink</h2><p>Ask the person who set up BlinkLocal to sign in. Cameras and clips will show here after that.</p></div>';
  };

  function field(id, label, attrs, extra) {
    return '<label for="' + id + '">' + label + '</label><div class="pwf"><input class="fld" id="' + id + '" ' + attrs + ">" + (extra || "") + "</div>";
  }

  /* s: the account status. done: called once Blink has let it in. */
  B.draw = function (box, s, done, level) {
    var step = B.step(s), h = level || "h2", wait = s.relogin_available_in_s > 0 ? Math.ceil(s.relogin_available_in_s / 60) : 0;
    if (!step) { done(); return; }
    function title(t) { return "<" + h + ">" + t + "</" + h + ">"; }
    var refused = "Blink refused the email or password. Check them and try again.";
    var said = step === "details" && s.credentials_rejected ? refused + (s.details_needed ? "" : " Correct them in the server's .env file as well.")
      : step === "again" && s.state === "needs_otp" ? "The server restarted, so the last code no longer works."
      : step === "again" ? s.error || "The connection to Blink was lost." : "";

    box.innerHTML = '<form class="start" novalidate>' +
      (step === "details" ? title("Sign in to Blink") + "<p>Use the email and password from the Blink app.</p>"
        : step === "code" ? title("Enter the code from Blink") + "<p>Blink has sent a one-time code to you. If it came by email, check the spam folder too.</p>"
        : title("Not signed in to Blink")) +
      '<p class="err" role="alert"' + (said ? "" : " hidden") + ">" + icon("warn") + "<span>" + esc(said) + "</span></p>" +
      (step === "details" ? field("biEmail", "Blink email", 'type="email" autocomplete="off" autocapitalize="none" spellcheck="false" maxlength="254"') +
          field("biPass", "Blink password", 'type="password" autocomplete="off" maxlength="256"', '<button type="button" id="biShow" aria-label="Show password">Show</button>') +
          '<button class="btn pri" data-go>Sign in</button><p class="muted">This server keeps the sign-in, not your password.</p>'
        : step === "code" ? field("biCode", "Code from Blink", 'inputmode="numeric" autocomplete="one-time-code" maxlength="12"') +
          '<button class="btn pri" data-go>Send code</button><br><button type="button" class="linkb" data-new>Ask for a new code</button>'
        : '<button class="btn pri" data-go' + (wait ? " disabled" : "") + ">" + (wait ? "Try again in " + wait + " min" : s.state === "needs_otp" ? "Ask for a new code" : "Sign in again") + "</button>") + "</form>";

    var form = box.querySelector("form"), go = box.querySelector("[data-go]"), err = box.querySelector(".err"), face = go.textContent;
    function say(text) {
      err.hidden = !text;
      err.querySelector("span").textContent = text || "";
    }
    async function send(body, waiting) {
      say("");
      go.disabled = true;
      go.textContent = waiting;
      try { await API.accountRelogin(body); }
      catch (e) {
        /* Reaching Blink's code step answers 401: that is success. */
        var code = e.status === 401 && /one-time code/i.test(e.message);
        if (!box.isConnected) return;
        if (!code) {
          go.disabled = false;
          go.textContent = face;
          say(e.message);
          return;
        }
      }
      var now = await API.accountStatus().catch(function () { return null; });
      if (!box.isConnected) return;
      if (now && B.step(now)) {
        B.draw(box, now, done, level);
        var first = box.querySelector("input");
        if (first) first.focus();
        if (body.new_code) UI.toast("Blink has been asked for a new code", "ok");
      } else done();
    }
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      if (go.disabled) return;
      if (step === "details") {
        var email = form.querySelector("#biEmail").value.trim(), pass = form.querySelector("#biPass").value;
        if (!email || !pass) { say("Type both the email and the password."); return; }
        send({ email: email, password: pass }, "Signing in…");
      } else if (step === "code") {
        var code = form.querySelector("#biCode").value.trim();
        if (!code) { say("Type the code first."); return; }
        send({ otp: code }, "Checking…");
      } else send({}, "Signing in…");
    });
    var show = form.querySelector("#biShow"), again = form.querySelector("[data-new]");
    if (show) show.addEventListener("click", function () {
      var pass = form.querySelector("#biPass"), on = pass.type === "password";
      pass.type = on ? "text" : "password";
      show.textContent = on ? "Hide" : "Show";
      show.setAttribute("aria-label", on ? "Hide password" : "Show password");
    });
    if (again) again.addEventListener("click", function () { if (!go.disabled) send({ new_code: true }, "Asking…"); });
  };
})();
