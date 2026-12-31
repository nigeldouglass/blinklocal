/* ============================================================
 * alertrules.js - a person's own alert rules beyond the basic choice:
 * one page per camera, packages, unusual activity, and pausing one
 * camera's alerts for a while (also shown on that camera's live page).
 * ============================================================ */

(function () {
  "use strict";

  var R = window.AlertRules = {};
  var V = window.Views, S = window.Settings, K = S.kit, esc = V.esc, icon = V.icon;

  function same(a, b) { return String(a).trim().toLowerCase() === String(b).trim().toLowerCase(); }
  function has(list, name) { return list.some(function (n) { return same(n, name); }); }
  function without(list, name) { return list.filter(function (n) { return !same(n, name); }); }
  function own(s, name) {
    var key = Object.keys(s.camera_subjects).filter(function (n) { return same(n, name); })[0];
    return key === undefined ? null : s.camera_subjects[key];
  }
  function list(words) {
    return words.length < 2 ? words.join("") : words.slice(0, -1).join(", ") + " and " + words[words.length - 1];
  }
  /* "People, vehicles and hedgehog only" */
  function describe(choice, mine) {
    if (choice.about === "any") return "Any movement";
    if (!choice.subjects.length) return "Nothing chosen yet";
    var text = list(choice.subjects.map(function (w) {
      var g = mine.groups.filter(function (x) { return x.id === w; })[0];
      return g ? g.label.toLowerCase() : w;
    }));
    return V.cap(text) + " only";
  }
  /* 3:05 PM, or 7:00 AM tomorrow */
  function until(at) {
    var iso = new Date(at * 1000).toISOString();
    return V.clock(iso) + (V.daysAgo(iso) === -1 ? " tomorrow" : "");
  }
  function paused(mine, name) {
    var it = mine.snoozes.filter(function (x) { return same(x.camera, name); })[0];
    return it && it.until * 1000 > Date.now() ? it.until : null;
  }
  async function load() {
    var got = await Promise.all([API.myAlerts(), API.cameras().catch(function (e) {
      if (e.offline || e.status === 401) throw e;
      return {};
    })]);
    var mine = got[0], s = mine.settings;
    var names = ((got[1] || {}).cameras || []).map(function (c) { return String(c.name).trim(); });
    s.muted_cameras.concat(s.package_cameras, s.unusual.person.cameras, Object.keys(s.camera_subjects)).forEach(function (n) {
      if (!has(names, n)) names.push(n);
    });
    return { mine: mine, names: names };
  }
  function off(s) {
    return s.enabled ? "" : K.note("w", "Your alerts are off", "Nothing here is sent until you turn them on.", '<a class="btn" href="#/settings/alerts">Open</a>');
  }

  /* ------------------------------------------------------- the list of cameras */

  R.camerasLink = function (mine) {
    var s = mine.settings, own = Object.keys(s.camera_subjects).length, bits = [];
    if (s.muted_cameras.length) bits.push(s.muted_cameras.length + " off");
    if (mine.snoozes.length) bits.push(mine.snoozes.length + " paused");
    if (own) bits.push(own + " with a choice of " + (own === 1 ? "its" : "their") + " own");
    return '<a class="row alrow" href="#/settings/alertcams"><div><b>Alerts by camera</b><small>' +
      (bits.join(", ") || "All cameras follow your choice above") + "</small></div>" + icon("fwd", "chev") + "</a>";
  };

  R.cameras = async function (body) {
    var got = await load(), names = got.names, mine = got.mine, s = mine.settings;
    body.innerHTML = off(s) + (!names.length ? K.card(K.row("No cameras to show")) : K.card(names.map(function (n) {
      var choice = own(s, n), till = paused(mine, n);
      var text = has(s.muted_cameras, n) ? "Off" : (till ? "Paused until " + until(till) + ". " : "") +
        (choice ? describe(choice, mine) : "Same as your usual choice") +
        (has(s.package_cameras, n) && (choice || s).about === "chosen" ? ", plus packages" : "");
      return '<a class="row alrow" href="#/settings/alertcam~' + encodeURIComponent(n) + '"><div><b>' + esc(n) + "</b><small>" + esc(text) + "</small></div>" + icon("fwd", "chev") + "</a>";
    }).join("")));
  };

  /* ------------------------------------------------------- pausing one camera */

  /* Draws into box and keeps itself up to date. small: the choices stay
   * folded away until asked for. */
  function snooze(box, name, mine, small) {
    var timer = null;
    function draw(open, focus) {
      clearTimeout(timer);
      var till = paused(mine, name);
      if (till) {
        box.innerHTML = '<div class="card">' + K.row("Your movement alerts are paused until " + esc(until(till)), "Clips from this camera still record. Low battery and problem alerts still reach you.",
          '<button class="btn" data-end>End now</button>') + "</div>";
        timer = setTimeout(function () { if (box.isConnected) draw(!small); }, Math.min(till * 1000 - Date.now() + 500, 2e9));
      } else {
        box.innerHTML = '<div class="card">' + K.row("Pause my movement alerts", "For this camera, and only for you. Clips still record.",
            small ? '<button class="btn" data-open aria-expanded="' + !!open + '">Pause</button>' : "") +
          (open ? '<div class="row v"><div class="alchips" role="group" aria-label="Pause for how long">' + mine.snooze_options.map(function (o) {
            return '<button class="btn" data-for="' + esc(o.id) + '">' + (o.id === "morning" ? "Until " + esc(until(o.until)) : esc(o.label)) + "</button>";
          }).join("") + "</div></div>" : "") + "</div>";
      }
      var to = focus && box.querySelector(focus);
      if (to) to.focus();
    }
    box.onclick = async function (ev) {
      var b = ev.target.closest("button");
      if (!b || b.disabled) return;
      if (b.hasAttribute("data-open")) { draw(b.getAttribute("aria-expanded") !== "true", "[data-open]"); return; }
      b.disabled = true;
      try {
        var ending = b.hasAttribute("data-end");
        mine = ending ? await API.endSnooze(name) : await API.snooze(name, b.getAttribute("data-for"));
        if (!box.isConnected) return;
        draw(!small, ending ? "[data-open],[data-for]" : "[data-end]");
        UI.toast(ending ? "Alerts from " + name + " are on again" : "Paused until " + until(paused(mine, name)), "ok");
      } catch (e) {
        UI.toast("Not saved. " + K.why(e), "bad");
        b.disabled = false;
      }
    };
    draw(!small);
  }

  /* On the camera's own page. Left out if it can't be read: the picture
   * matters more there. */
  R.live = async function (box, name) {
    var mine;
    try { mine = await API.myAlerts(); } catch (e) { return; }
    if (!box.isConnected) return;
    var s = mine.settings;
    if (!s.enabled || has(s.muted_cameras, name)) {
      box.innerHTML = K.card(K.row(s.enabled ? "Your alerts from this camera are off" : "Your alerts are off", "",
        '<a class="btn" href="#/settings/' + (s.enabled ? "alertcam~" + encodeURIComponent(name) : "alerts") + '">Change</a>'));
      return;
    }
    snooze(box, name, mine, true);
  };

  /* ------------------------------------------------------- choosing subjects */

  function picker(box, mine, chosen, save) {
    var groups = mine.groups.map(function (g) { return g.id; });
    function chips() {
      return mine.suggestions.concat(chosen.filter(function (w) { return groups.indexOf(w) < 0 && mine.suggestions.indexOf(w) < 0; })).map(function (w) {
        return '<button type="button" class="chip" data-word="' + esc(w) + '" aria-pressed="' + (chosen.indexOf(w) >= 0) + '">' + esc(V.cap(w)) + "</button>";
      }).join("");
    }
    async function put(word, on) {
      chosen = await save(chosen.filter(function (w) { return w !== word; }).concat(on ? [word] : []));
    }
    box.innerHTML = '<h3 class="sgrp">Tell me about, from this camera</h3>' + K.card(mine.groups.map(function (g) {
        return K.swRow("rSub-" + g.id, chosen.indexOf(g.id) >= 0, esc(g.label));
      }).join("") + '<div class="row v"><div><b>Only some things</b><small>Tap the ones you want. You can add a word the AI uses as a tag.</small></div><div class="alchips">' + chips() + "</div>" +
      '<form class="addtag"><input class="fld" aria-label="Word to add" placeholder="Such as fox" autocomplete="off" autocapitalize="none" maxlength="40"><button class="btn">Add</button></form></div>');
    groups.forEach(function (g) { K.onSwitch(box, "rSub-" + g, function (on) { return put(g, on); }); });
    var words = box.querySelector(".alchips"), form = box.querySelector("form");
    words.addEventListener("click", async function (ev) {
      var b = ev.target.closest("[data-word]");
      if (!b || b.disabled) return;
      var on = b.getAttribute("aria-pressed") !== "true";
      b.disabled = true;
      try { await put(b.getAttribute("data-word"), on); b.setAttribute("aria-pressed", String(on)); }
      catch (e) { UI.toast("Not saved. " + K.why(e), "bad"); }
      b.disabled = false;
      b.focus();
    });
    form.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      var input = form.querySelector("input"), word = input.value.trim().toLowerCase();
      if (!word) return;
      try { await put(word, true); input.value = ""; words.innerHTML = chips(); }
      catch (e) { UI.toast("Not saved. " + K.why(e), "bad"); }
    });
  }

  /* ------------------------------------------------------- one camera */

  R.camera = async function (body, name) {
    if (!name) { location.replace("#/settings/alertcams"); return; }
    var mine = (await load()).mine, s = mine.settings, on = !has(s.muted_cameras, name);
    var head = body.parentNode.querySelector(".subhead h1, .subhead h2");
    if (head) head.textContent = name;
    var choice = own(s, name), value = choice ? choice.about : "usual";
    function pick(v, title, text) {
      return '<label class="pick"><input type="radio" name="rAbout" value="' + v + '"' + (v === value ? " checked" : "") + "><span><b>" + title + "</b><small>" + text + "</small></span></label>";
    }
    body.innerHTML = off(s) + K.card(K.swRow("rOn", on, "Alerts from this camera", "Only yours. Clips still record.")) +
      (!on ? K.SAVES : '<div id="rSnooze" class="gap"></div><h3 class="sgrp">Which movement</h3><fieldset class="card" style="padding:0;margin-inline:0"><legend class="sr">Which movement</legend>' +
        pick("usual", "Same as my usual choice", esc(describe(s, mine)) + ".") +
        pick("any", "Any movement", "Whatever you chose for the other cameras.") +
        pick("chosen", "Only what I choose here", "Such as people at the front, and any animal at the bird box.") + "</fieldset>" +
        '<div id="rChosen" class="gap"></div>' + K.SAVES);
    K.onSwitch(body, "rOn", async function (now) {
      await API.putMyAlerts({ muted_cameras: without(s.muted_cameras, name).concat(now ? [] : [name]) });
      await R.camera(body, name);
      body.querySelector("#rOn").focus();
    });
    if (!on) return;
    snooze(body.querySelector("#rSnooze"), name, mine, false);
    async function save(next) {
      var p = {};
      p[name] = next;
      s = mine.settings = (await API.putMyAlerts({ camera_subjects: p })).settings;
      body.querySelector(".saved").textContent = "Saved.";
      return own(s, name);
    }
    function subjects() {
      var box = body.querySelector("#rChosen"), now = own(s, name);
      if (!now || now.about !== "chosen") { box.innerHTML = ""; return; }
      picker(box, mine, now.subjects, async function (words) {
        return (await save({ about: "chosen", subjects: words })).subjects;
      });
    }
    body.querySelectorAll("[name=rAbout]").forEach(function (r) {
      r.addEventListener("change", async function () {
        var before = own(s, name);
        try {
          await save(r.value === "usual" ? null : { about: r.value, subjects: (before || s).subjects });
          value = r.value;
        } catch (e) {
          UI.toast("Not saved. " + K.why(e), "bad");
          body.querySelector('[name=rAbout][value="' + value + '"]').checked = true;
        }
        subjects();
      });
    });
    subjects();
  };

  /* ------------------------------------------------------- packages */

  R.packages = async function (body) {
    var got = await load(), mine = got.mine, s = mine.settings;
    var all = got.names.map(function (n) {
      var c = own(s, n) || s, muted = has(s.muted_cameras, n);
      return { name: n, muted: muted, any: c.about === "any",
               included: c.about === "any" || c.subjects.indexOf("package") >= 0 };
    });
    var everywhere = all.length && all.every(function (c) { return c.muted || c.any; });
    body.innerHTML = off(s) + K.card(K.row("Packages and deliveries", everywhere
        ? "You already get alerts for any movement, so packages are included. When the AI sees one, the alert says so."
        : "Choose the cameras to watch, such as the front of the house. This adds to what you already get from them.")) +
      (all.length ? '<h3 class="sgrp">Cameras</h3>' + K.card(all.map(function (c, i) {
        var text = c.muted ? "Alerts from this camera are off" : c.any ? "Included: you get any movement here" : c.included ? "Included in what you chose" : "";
        return c.muted || c.included ? K.row(esc(c.name), text) : K.swRow("rPack-" + i, has(s.package_cameras, c.name), esc(c.name));
      }).join("")) : "") +
      '<p class="muted alnote">Someone carrying a package gives one alert, not two. The AI can miss a package, or see one that isn\'t there.</p>' + K.SAVES;
    all.forEach(function (c, i) {
      K.onSwitch(body, "rPack-" + i, async function (on) {
        s = (await API.putMyAlerts({ package_cameras: without(s.package_cameras, c.name).concat(on ? [c.name] : []) })).settings;
      });
    });
  };

  /* ------------------------------------------------------- unusual activity */

  function nights(n) { return n + (n === 1 ? " night" : " nights"); }

  /* What is known of one animal, in words. */
  R.standing = function (a, info) {
    if (a.blocked) return "The AI is set never to use this tag.";
    if (!a.last) return "No clips of one yet.";
    var text = "Last seen at " + a.last.camera + ", " + V.recent(a.last.time) + ". ";
    if (info.tagging) return text + "Waiting for the tagging run to finish.";
    if (a.nights) text += "No clips for the last " + nights(a.nights) + ". ";
    if (a.stopped === "seen" && a.latest > a.last.night) text += "A later clip could be one too, so counting starts after that. ";
    if (a.stopped === "not_watched") text += "Earlier nights don't count, because a camera, tagging or this server wasn't known to be working. ";
    if (a.stopped === "untagged") text += "Earlier nights don't count, because some clips have no tags. ";
    if (a.seen < info.min_seen) text += "Seen on " + a.seen + " of the " + info.of_nights + " nights before. It has to be " + info.min_seen + " or more for an alert.";
    return text.trim();
  };

  R.unusual = async function (body) {
    var got = await load(), mine = got.mine, s = mine.settings, p = s.unusual.person, a = s.unusual.absence;
    var q = s.quiet_hours, clock = window.Arming.clock;
    function put(rule, key, map) {
      return async function (v) {
        var patch = { unusual: {} };
        patch.unusual[rule] = {};
        patch.unusual[rule][key] = map ? map(v) : v;
        s = (await API.putMyAlerts(patch)).settings;
        p = s.unusual.person;
        a = s.unusual.absence;
      };
    }
    function redraw(rule, id) {
      var save = put(rule, "enabled");
      return async function (on) {
        await save(on);
        await R.unusual(body);
        body.querySelector("#" + id).focus();
      };
    }
    function time(v) { if (!v) throw new Error("Choose a time."); return v; }
    body.innerHTML = off(s) +
      '<h3 class="sgrp">People</h3>' + K.card(K.swRow("rPerson", p.enabled, "A person between set hours", "An alert of its own when the AI sees someone on the cameras you choose.") + (!p.enabled ? "" :
        K.row("From", "", '<input class="fld" type="time" id="rFrom" aria-label="Watch for people from" value="' + esc(p.start) + '">') +
        K.row("Until", "", '<input class="fld" type="time" id="rUntil" aria-label="Watch for people until" value="' + esc(p.end) + '">') +
        (q.enabled ? K.swRow("rLoud", p.in_quiet_hours, "Even in my quiet hours", "Those are " + esc(clock(q.start)) + " to " + esc(clock(q.end)) + ". If this is off, nothing is sent then.") : ""))) +
      (!p.enabled ? "" : '<h3 class="sgrp">Which cameras</h3>' + K.card(got.names.map(function (n, i) {
        return K.swRow("rOdd-" + i, has(p.cameras, n), esc(n), has(s.muted_cameras, n) ? "Alerts from this camera are off" : "");
      }).join("") || K.row("No cameras to show"))) +
      '<h3 class="sgrp">Animals</h3>' + K.card(K.swRow("rAbsence", a.enabled, "An animal stops turning up", "Such as “No hedgehog clips for 3 nights”.") + (!a.enabled ? "" :
        K.row("After", "", K.select("rNights", "After how many nights", [2, 3, 4, 5, 7, 10, 14].map(function (n) { return [n, nights(n)]; }), a.nights)) +
        '<div class="row v"><b id="rAnimalsL">Which animals</b><div class="alchips" id="rAnimals" role="group" aria-labelledby="rAnimalsL">' + mine.absence_animals.map(function (x) {
          return '<button type="button" class="chip" data-animal="' + esc(x) + '" aria-pressed="' + (a.animals.indexOf(x) >= 0) + '">' + esc(V.cap(x)) + "</button>";
        }).join("") + "</div></div>")) +
      (!a.enabled ? "" : '<div id="rStand" role="status"></div><p class="muted alnote">Sent once, between 12 noon and 8 PM. A night runs from noon to noon. It counts only if the cameras that usually see the animal were on and all their clips have tags, so counting starts from now.</p>') + K.SAVES;

    K.onSwitch(body, "rPerson", redraw("person", "rPerson"));
    K.onSwitch(body, "rAbsence", redraw("absence", "rAbsence"));
    K.onSwitch(body, "rLoud", put("person", "in_quiet_hours"));
    K.onField(body, "rFrom", put("person", "start", time));
    K.onField(body, "rUntil", put("person", "end", time));
    got.names.forEach(function (n, i) {
      K.onSwitch(body, "rOdd-" + i, function (on) { return put("person", "cameras")(without(p.cameras, n).concat(on ? [n] : [])); });
    });
    K.onField(body, "rNights", put("absence", "nights", Number));
    var animals = body.querySelector("#rAnimals"), stand = body.querySelector("#rStand");
    if (!animals) return;
    async function standing() {
      try {
        var info = await API.absence();
        if (!stand.isConnected) return;
        stand.innerHTML = info.animals.length ? '<h3 class="sgrp">So far</h3>' + K.card(info.animals.map(function (x) {
          return K.row(esc(V.cap(x.animal)), esc(R.standing(x, info)));
        }).join("")) : '<p class="muted alnote">Choose at least one animal.</p>';
      } catch (e) { stand.innerHTML = '<p class="muted alnote">How things stand can\'t be shown. ' + esc(K.why(e)) + "</p>"; }
    }
    animals.addEventListener("click", async function (ev) {
      var b = ev.target.closest("[data-animal]");
      if (!b || b.disabled) return;
      var on = b.getAttribute("aria-pressed") !== "true", x = b.getAttribute("data-animal");
      b.disabled = true;
      try {
        await put("absence", "animals")(a.animals.filter(function (y) { return y !== x; }).concat(on ? [x] : []));
        b.setAttribute("aria-pressed", String(on));
        await standing();
      } catch (e) { UI.toast("Not saved. " + K.why(e), "bad"); }
      b.disabled = false;
      b.focus();
    });
    standing();
  };
})();
