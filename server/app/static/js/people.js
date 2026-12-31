/* ============================================================
 * people.js - Settings pages for accounts: the list, one person,
 * adding someone (all admin only), and changing your own password.
 * The server decides who may do what; see app/account/router.py.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, S = window.Settings, K = S.kit, esc = V.esc, icon = V.icon;

  function me() { return UI.user() || {}; }
  function nameOf(p) { return p.name || p.email; }
  function roleOf(p) { return p.role === "admin" ? "Admin" : "Family"; }

  function field(id, label, type, complete, hint) {
    var input = '<input class="fld" id="' + id + '" type="' + type + '" autocomplete="' + complete + '"' +
      (type === "text" ? ' maxlength="60"' : ' autocapitalize="none" spellcheck="false"') + (hint ? ' aria-describedby="' + id + 'Hint"' : "") + ">";
    if (type === "password") {
      input = '<div class="pwf">' + input + '<button type="button" data-show="' + id + '" aria-label="Show ' + esc(label.toLowerCase()) + '">Show</button></div>';
    }
    return '<div><label for="' + id + '">' + label + "</label>" + input +
      (hint ? '<small class="muted" id="' + id + 'Hint">' + hint + "</small>" : "") + "</div>";
  }
  function form(id, fields, button) {
    return '<form class="card formgrid pform" id="' + id + '" novalidate>' + fields +
      '<p class="bad perr" role="alert" hidden></p><div><button class="btn pri">' + button + "</button></div></form>";
  }
  var LENGTH = "8 to 128 characters.";

  /* run() saves, and throws with the words to show under the fields. */
  function onSubmit(body, id, run) {
    var f = body.querySelector("#" + id), err = f.querySelector(".perr"), button = f.querySelector(".btn.pri");
    f.addEventListener("click", function (ev) {
      var b = ev.target.closest("[data-show]");
      if (!b) return;
      var input = f.querySelector("#" + b.getAttribute("data-show")), show = input.type === "password";
      input.type = show ? "text" : "password";
      b.textContent = show ? "Hide" : "Show";
      b.setAttribute("aria-label", b.getAttribute("aria-label").replace(/^\w+/, b.textContent));
    });
    f.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      if (button.disabled) return;
      err.hidden = true;
      button.disabled = true;
      try { await run(function (name) { return f.querySelector("#" + name).value; }); }
      catch (e) { err.textContent = e.message; err.hidden = false; }
      button.disabled = false;
    });
  }
  function goodPassword(p) {
    if (p.length < 8 || p.length > 128) throw new Error("The new password must be 8 to 128 characters.");
    return p;
  }

  function picks(role) {
    function one(value, title, text) {
      return '<label class="pick"><input type="radio" name="pRole" value="' + value + '"' + (role === value ? " checked" : "") + "><span><b>" + title + "</b><small>" + text + "</small></span></label>";
    }
    return '<fieldset class="card gap" style="padding:0;margin-inline:0"><legend class="sr">Kind of account</legend>' +
      one("user", "Family", "Can watch and keep clips, but not change how the system works.") +
      one("admin", "Admin", "Can do everything, including looking after these accounts.") + "</fieldset>";
  }

  /* ------------------------------------------------------- the list */

  async function list(body) {
    var got = await Promise.all([API.people(), API.appSettings()]);
    body.innerHTML = (got[1].enforce_auth ? "" : K.note("w", "Anyone on your Wi-Fi can get in", "“Ask everyone to sign in” is off, so people can see the cameras without an account.", '<a class="btn" href="#/settings/signin">Sign-in</a>')) +
      '<div class="card slist">' + got[0].users.map(function (p) {
        return '<a href="#/settings/person~' + encodeURIComponent(p.id) + '"><span class="tile">' + icon("person") + "</span><span><b>" + esc(nameOf(p)) + (p.id === me().id ? " (you)" : "") + "</b><small>" +
          esc((p.name ? p.email + ". " : "") + roleOf(p) + (p.disabled ? ". Can't sign in at the moment" : "")) + "</small></span>" + icon("fwd", "chev") + "</a>";
      }).join("") + "</div>" + K.acts('<a class="btn pri" href="#/settings/addperson">Add someone</a>') +
      '<h3 class="sgrp">What a family account can do</h3><div class="card pcan"><ul>' +
      "<li>Watch the cameras live, and record what they are watching</li><li>Watch, save and share every clip</li>" +
      "<li>Add and remove favourites and tags</li><li>Choose their own alerts, and change their own password</li></ul></div>" +
      '<h3 class="sgrp">What only an admin can do</h3><div class="card pcan"><ul>' +
      "<li>Arm and disarm the cameras, and change the schedule</li><li>Delete clips from this server</li>" +
      "<li>Change settings that affect everyone, such as the AI, camera pictures and saved clips</li>" +
      "<li>Sign Blink in or out, though anyone can type in a code Blink has asked for</li><li>Add, change or remove accounts</li></ul></div>";
  }

  /* ------------------------------------------------------- one person */

  async function person(body, id) {
    var p = (await API.people()).users.filter(function (x) { return x.id === id; })[0];
    if (!p) { body.innerHTML = K.note("w", "That account isn't here any more", "It may have been removed.", '<a class="btn" href="#/settings/people">All accounts</a>'); return; }
    var mine = p.id === me().id, who = nameOf(p);
    body.innerHTML = K.card(K.row("Email", "", '<span class="val pmail">' + esc(p.email) + "</span>") +
        K.row("Name", "", '<input class="fld" id="pName" aria-label="Name" maxlength="60" autocomplete="off" value="' + esc(p.name) + '">') +
        K.row("Last signed in", "", '<span class="val">' + (p.last_login_at ? esc(V.cap(V.recent(new Date(p.last_login_at * 1000).toISOString()))) : "Never") + "</span>") +
        (mine ? "" : K.swRow("pOn", !p.disabled, "Can sign in", "Turn this off to keep the account but stop them using it."))) +
      picks(p.role) + K.SAVES +
      (mine ? K.acts('<a class="btn" href="#/settings/password">Change your password</a>') + '<p class="saved">Only another admin can remove your account.</p>'
        : '<h3 class="sgrp">New password</h3>' + form("pPass", field("pNew", "New password", "password", "new-password", LENGTH + " Tell them what it is: it isn't sent to them."), "Set password") +
          '<h3 class="sgrp">Remove</h3>' + K.acts('<button class="btn danger" id="pGone">Remove this account</button>'));

    K.onField(body, "pName", async function (v) {
      var now = (await API.changePerson(id, { name: v })).user;
      who = nameOf(now);
      if (mine) me().name = now.name;
    });
    K.onSwitch(body, "pOn", async function (on) {
      if (!on && !await UI.confirm("Stop " + who + " signing in?", "They are signed out on every device straight away. You can turn it back on later.", "Stop sign-in", true)) return false;
      await API.changePerson(id, { disabled: !on });
    });
    body.querySelectorAll("[name=pRole]").forEach(function (r) {
      r.addEventListener("change", async function () {
        var admin = r.value === "admin";
        function back() { body.querySelector("[name=pRole][value=" + p.role + "]").checked = true; }
        var yes = mine ? await UI.confirm("Stop being an admin?", "Another admin would have to change it back. You will be signed out on every device and can sign in again as a family member.", "Change", true)
          : await UI.confirm(admin ? "Make " + who + " an admin?" : "Make " + who + " a family member?",
            (admin ? "They will be able to change every setting, delete clips and remove accounts, including yours." : "They will no longer be able to change settings or delete clips.") +
            " They are signed out and have to sign in again.", "Change", admin);
        if (!yes) { back(); return; }
        try {
          p = (await API.changePerson(id, { role: r.value })).user;
          if (mine) { UI.signedOut(); return; }
          UI.toast(who + (admin ? " is now an admin" : " is now a family member"), "ok");
        } catch (e) { back(); UI.toast("Not saved. " + K.why(e), "bad"); }
      });
    });
    if (mine) return;
    onSubmit(body, "pPass", async function (value) {
      await API.changePerson(id, { password: goodPassword(value("pNew")) });
      body.querySelector("#pPass").reset();
      UI.toast("Password changed. " + who + " has been signed out everywhere.", "ok");
    });
    K.onClick(body, "pGone", async function () {
      if (!await UI.confirm("Remove " + who + "'s account?", p.email + " is signed out everywhere and can't sign in again. Their alert choices, phone set-up and other personal settings are deleted. " +
        "Clips, favourites and tags stay. This can't be undone.", "Remove account", true)) return;
      await API.removePerson(id);
      UI.toast(who + "'s account has been removed", "ok");
      location.hash = "#/settings/people";
    });
  }

  async function add(body) {
    await API.people();     /* says so now if they are not an admin */
    body.innerHTML = '<form id="aForm" class="pwrap" novalidate><div class="card formgrid pform">' +
      field("aName", "Name", "text", "off") + field("aMail", "Email", "email", "off", "They sign in with this. Nothing is sent to it.") +
      field("aPass", "First password", "password", "new-password", LENGTH + " Tell them what it is. They can change it under Settings, Sign-in.") + "</div>" + picks("user") +
      '<p class="bad perr gap" role="alert" hidden></p>' + K.acts('<button class="btn pri">Add account</button>') + "</form>";
    onSubmit(body, "aForm", async function (value) {
      if (!value("aMail").trim()) throw new Error("Type their email address.");
      if (value("aPass").length < 8) throw new Error("The password must be at least 8 characters.");
      var p = (await API.addPerson({ name: value("aName").trim(), email: value("aMail").trim(), password: value("aPass"),
        role: body.querySelector("[name=pRole]:checked").value })).user;
      UI.toast(nameOf(p) + " can now sign in", "ok");
      location.hash = "#/settings/people";
    });
  }

  /* ------------------------------------------------------- your own password */

  async function password(body) {
    var u = me();
    if (!u.email) { body.innerHTML = '<p class="saved">Sign in first.</p>'; return; }
    /* The email is there so that a password manager updates the right one. */
    body.innerHTML = form("mPass", '<input class="sr" type="email" autocomplete="username" value="' + esc(u.email) + '" tabindex="-1" aria-hidden="true" readonly>' +
      field("mNow", "Current password", "password", "current-password") + field("mNew", "New password", "password", "new-password", LENGTH), "Change password") +
      '<p class="saved">You stay signed in here. Everywhere else you will have to sign in again.</p>';
    onSubmit(body, "mPass", async function (value) {
      if (!value("mNow")) throw new Error("Type your current password.");
      await API.changeMyPassword(value("mNow"), goodPassword(value("mNew")));
      UI.toast("Password changed", "ok");
      location.hash = "#/settings/signin";
    });
  }

  var at = S.SECTIONS.map(function (s) { return s.id; }).indexOf("signin") + 1;
  S.SECTIONS.splice(at, 0,
    { id: "people", group: "Account", icon: "person", admin: true, title: "Family accounts", text: "Who has an account, and what they can do",
      words: "users people add remove password role admin member", draw: list });
  S.SECTIONS.push(
    { id: "person", parent: "people", title: "Account", draw: person },
    { id: "addperson", parent: "people", title: "Add someone", draw: add },
    { id: "password", parent: "signin", title: "Change password", draw: password });
})();
