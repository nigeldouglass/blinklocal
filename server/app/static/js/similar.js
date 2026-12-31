/* Similar clips, under the library's search results.
 *
 * The search itself shows the clips with every word typed. When that finds
 * few, the server is asked for clips that mean much the same ("someone
 * carrying a dog"). The other filters still apply. */
(function () {
  "use strict";
  var V = window.Views, esc = V.esc;
  var FEW = 10, last = { key: null, ids: [], at: 0 }, timer = null;

  /* found: the clips already listed; allowed: every clip the camera, day,
   * kind and tag filters let through. */
  V.similarClips = function (box, q, found, allowed, current) {
    clearTimeout(timer);
    var key = q.toLowerCase();
    box.setAttribute("data-q", key);
    if (key.length < 3 || found.length >= FEW) { box.innerHTML = ""; return; }

    function draw() {
      var listed = {}, byId = {};
      found.forEach(function (c) { listed[c.id] = true; });
      allowed.forEach(function (c) { if (!listed[c.id]) byId[c.id] = c; });
      var rows = last.ids.filter(function (id) { return byId[id]; }).map(function (id) { return byId[id]; });
      box.innerHTML = rows.length ? '<h2 class="day">Similar clips<span role="status">' + rows.length + (rows.length === 1 ? " clip" : " clips") +
        ', best match first</span></h2><div class="rows">' + rows.map(function (c) { return V.clipCard(c, current); }).join("") + "</div>" : "";
    }
    if (last.key === key && Date.now() - last.at < 60000) { draw(); return; }
    box.innerHTML = "";
    timer = setTimeout(async function () {
      var got;
      try { got = (await API.similarClips(q.slice(0, 200))).clips || []; }
      catch (e) { return; }                   /* the normal results stand */
      if (!box.isConnected || box.getAttribute("data-q") !== key) return;
      last = { key: key, ids: got.map(function (c) { return String(c.id); }), at: Date.now() };
      draw();
    }, 250);
  };
})();
