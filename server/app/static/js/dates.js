/* ============================================================
 * dates.js - choosing a start and an end date.
 * Used by the Library's Day filter and the diary. Dates are kept as
 * "2026-12-30" in local time, so they sort and compare as text.
 * ============================================================ */

(function () {
  "use strict";

  var MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var D = window.DateRange = {};

  function two(n) { return String(n).padStart(2, "0"); }
  /* A Date or ISO time as its local day, "" when it is neither. */
  D.key = function (when) {
    var d = new Date(when);
    return isNaN(d.getTime()) ? "" : d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate());
  };
  D.today = function () { return D.key(new Date()); };
  /* Noon, so that adding days never trips over a clock change. */
  D.parse = function (key) {
    var m = /^(\d{4})-(\d\d)-(\d\d)$/.exec(String(key || ""));
    if (!m) return null;
    var d = new Date(+m[1], m[2] - 1, +m[3], 12);
    return D.key(d) === m[0] ? d : null;
  };
  D.clean = function (key) { return D.parse(key) ? String(key) : ""; };
  D.add = function (key, days) {
    var d = D.parse(key);
    d.setDate(d.getDate() + days);
    return D.key(d);
  };
  /* 30 Dec 26 */
  D.show = function (key) {
    var d = D.parse(key);
    return d ? d.getDate() + " " + MON[d.getMonth()] + " " + String(d.getFullYear()).slice(-2) : "";
  };

  function within(key, min, max) {
    return !key ? "" : min && key < min ? min : max && key > max ? max : key;
  }
  D.within = within;
  /* What the two dates mean: null when neither is filled in. One date
   * alone leaves the other end open. Dates the wrong way round are read
   * the other way, and `swapped` lets the page say so. */
  D.resolve = function (from, to, min, max) {
    var a = within(D.clean(from), min, max), b = within(D.clean(to), min, max);
    if (!a && !b) return null;
    var swapped = !!(a && b && a > b);
    return { from: swapped ? b : a, to: swapped ? a : b, swapped: swapped };
  };
  D.has = function (range, key) {
    return !!key && (!range.from || key >= range.from) && (!range.to || key <= range.to);
  };
  D.label = function (r) {
    if (!r) return "";
    if (r.from && r.to) return r.from === r.to ? D.show(r.from) : D.show(r.from) + " to " + D.show(r.to);
    return r.from ? "From " + D.show(r.from) : "Up to " + D.show(r.to);
  };

  /* Two date boxes and a line saying what they give. */
  D.fields = function (id) {
    function box(which, label) {
      return '<div><label class="l" for="' + id + which + '">' + label + '</label><input class="fld datebox" type="date" id="' +
        id + which + '" aria-describedby="' + id + 'Hint"></div>';
    }
    return '<div class="two">' + box("From", "Start date") + box("To", "End date") + "</div>" +
      '<p class="muted hint" id="' + id + 'Hint" role="status"></p>';
  };
  /* o: {id, min, max, note, get() -> {from, to}, set(from, to)}. Returns a
   * function that puts the current dates in the boxes. */
  D.bind = function (root, o) {
    var from = root.querySelector("#" + o.id + "From"), to = root.querySelector("#" + o.id + "To");
    function max() { return o.max || D.today(); }
    var hint = root.querySelector("#" + o.id + "Hint");
    function say() {
      var now = o.get(), r = D.resolve(now.from, now.to, o.min, max());
      hint.textContent = !r ? "Choose a start date, an end date or both. Both days are included."
        : (r.swapped ? "The start date is after the end date, so they are read the other way round: " : "Showing ") +
          (r.swapped ? D.label(r) : D.label(r).replace(/^[FU]/, function (c) { return c.toLowerCase(); })) + "." + (o.note ? " " + o.note : "");
    }
    function draw() {
      var now = o.get();
      [from, to].forEach(function (el) { el.min = o.min || ""; el.max = max(); });
      from.value = now.from;
      to.value = now.to;
      say();
    }
    function read() {
      var a = D.clean(from.value), b = D.clean(to.value), now = o.get();
      if (a !== now.from || b !== now.to) o.set(a, b);
      say();
    }
    [from, to].forEach(function (el) {
      el.addEventListener("change", read);
      /* Some browsers let a date outside the limits be typed. Put it
       * right on leaving the box, not halfway through typing a year. */
      el.addEventListener("blur", function () {
        var ok = within(D.clean(el.value), o.min, max());
        if (ok && ok !== el.value) { el.value = ok; read(); }
      });
    });
    return draw;
  };
})();
