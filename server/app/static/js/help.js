/* ============================================================
 * help.js - Help, a page under Settings: short answers by topic, with
 * a search box and links to the setting each one is about.
 * [question, answer, settings page, admins only]
 * An answer is a paragraph, or a list of steps.
 * ============================================================ */

(function () {
  "use strict";

  var V = window.Views, S = window.Settings, esc = V.esc, icon = V.icon;

  var TOPICS = [
    ["Clips", [
      ["Where do clips come from?", "The app copies them from the USB drive in your Blink sync module, so you don't need a Blink subscription. It also keeps what you record in live view. The small icon on a clip's picture says which: a green USB stick, or a record dot. A crossed-out USB stick means the clip is no longer on the sync module and this server has its own copy. It is amber until an admin chooses to keep or delete that copy, and the clip stays in the Library unless it is deleted. Press Not on USB at the top of the Library to see only these.", "saving"],
      ["How do I find a clip?", "Open the Library and type what you're after, such as a camera, a tag or a few words of the description. The filters narrow it by camera, by what was seen and by date. Choose Custom dates for a start and end date of your own."],
      ["How does the timeline work?", "It sits above the list of clips, with a line for each camera. Swipe it, drag the bar under it or use the arrows to go back in time, and tap it to see the clip there. To zoom, pinch it, press + or −, or hold Ctrl or Cmd and scroll with a mouse. It shows the same clips as the filters you have chosen. One day shows a single day. It keeps its place while you open clips, and starts at today again when you come back from another page."],
      ["How do I check for new clips now?", "Press Sync now on Home, or the round arrow in the Library. In the app on your Home Screen you can also pull the page down. The time under the title says when the app last checked."],
      ["Can I play a clip faster or slower?", "Yes. Press 1.0x under the video, then choose a speed or move the slider, up to 4x. You can still play and move through the video while the speeds are showing. It works for clips, Moments and highlights. Each video starts at 1.0x again when you come back to it. Some phones may turn the sound off at high speeds."],
      ["Why are some clips grouped together?", "Clips recorded close together are shown as one Moment and play as one video, even when they come from different cameras. Sharing one lets you choose a single video or one for each camera. One over about 20 minutes is too long for Messages, so you choose the capped video or the whole one. The clips themselves stay separate, and in Settings you can change how close they need to be, keep each camera apart or turn Moments off.", "moments"],
      ["How do I tag, share or delete several clips?", "In the Library press Select, tick the clips, then choose from the bar at the bottom. Asking the AI again and deleting are for admins."],
      ["Does deleting a clip remove it from the sync module?", "No. The app never deletes anything from the USB drive or your Blink account. Deleting only removes this server's own copy, and only when the clip isn't on the drive. Delete the others in the Blink app. A clip you delete here stays out of the Library, even if Blink lists it again."],
      ["How do I keep a clip?", "Open it and press the star. Favourites have their own filter, and aren't cleared to make space."],
      ["Why won't sharing work?", "Phones only allow it on the secure address, which starts with https. Phone set-up explains how to trust this app's certificate. You do it once on each phone.", "phones"]
    ]],
    ["Cameras", [
      ["How do I watch live?", "Press a camera's picture on Home or Cameras. One camera plays at a time, and Blink ends a live view after about five minutes. Press Record to keep it in the Library."],
      ["Why is a camera's picture old?", "Taking a picture uses the camera's battery, so they update at set times. For a new one now, press the three dots under the camera and choose Update picture.", "pictures"],
      ["How do I turn movement recording on or off?", "Arm or disarm the whole system at the top of the Cameras page, or set times for it. For one camera, press the three dots under it. Only admins can do this.", "armschedule"],
      ["Why does a camera record nothing useful?", "Wasted recordings lists the cameras whose clips often show nothing, with ideas for what to change.", "wasted"]
    ]],
    ["Alerts", [
      ["How do I get alerts on my phone?", ["Open Phone set-up and press Set up my phone.", "Follow the steps for iPhone or Android. They use a free app called ntfy.", "Press Send a test alert.", "Choose what you want to hear about in What to alert."], "phones"],
      ["Can I choose what I hear about?", "Yes. Choose what was seen and which cameras. Your choice doesn't change anyone else's.", "alerts"],
      ["Can I say what to look for in my own words?", "Yes, while an AI is connected. Open Alerts by description and type something like “a fox near the gate”. The AI goes by the camera's name, the time and what it wrote about the clip, so it can miss things.", "described"],
      ["Can I get a summary of the night?", "Yes, while an AI is connected. Turn on Morning summary and choose a time. It counts the animal visits since 6:00 PM and opens the night's video if there is one.", "morning"],
      ["How do I pause alerts?", "Pause one camera for a while in Alerts by camera, or set Quiet hours for every night.", "alertcams"],
      ["Why are iPhone alerts late?", "Without an outside service to wake it, an iPhone only checks for alerts now and then. An admin can fix that with the NTFY_UPSTREAM line in the server's .env file. Each alert then sends ntfy.sh a message number and a scrambled channel name, never its words or picture."],
      ["Do alerts work away from home?", "Only if your phone can reach your home network, for example through a VPN. Don't open this app to the internet."]
    ]],
    ["Tags and the AI", [
      ["Who adds the tags and descriptions?", "The AI model an admin has chosen. Its tags have a dashed outline and yours have a solid one.", "ai"],
      ["A tag is wrong. What should I do?", "Open the clip and remove the tag, or add the right one. An admin can let the AI learn from these in Learning from corrections."],
      ["Do my clips leave the house?", "Not with an AI server at home. If an admin adds an online model and agrees to it, pictures from clips go to that company. Searching by description always stays at home.", "models", true],
      ["Clips have no tags. Why?", "Test the connection in AI server first. Then use Tag older clips to go back over the ones that were missed.", "server", true]
    ]],
    ["Backups", [
      ["How do I back up on a schedule?", ["Open Automatic backup and choose a network drive or a folder on the server.", "Press Check and save. The app tries it before saving.", "Choose how often, then turn on Back up automatically."], "autobackup", true],
      ["What address do I type for a network drive?", "Its address in numbers, such as 192.168.1.20, and the name of the shared folder. Names ending in .local often can't be found from inside Docker.", "autobackup", true],
      ["How do I put a backup back?", "For a zip, use Restore a backup on the Backup page. For an automatic backup, press Restore from this backup. Both show what's inside before anything changes.", "backup", true],
      ["What is never in a backup?", "The .env file and the ntfy folder, so copy those from the server yourself. Accounts, passwords and keys are only in a zip, and only if you choose them.", "backup", true]
    ]],
    ["Accounts and the server", [
      ["How do I add someone?", "In Family accounts, press Add someone. Family can watch, tag and share. Admins can also change settings and delete.", "people", true],
      ["The app isn't signed in to Blink", "Open Blink account and sign in again. It may ask for the email and password from the Blink app, and Blink may send a one-time code to type in.", "blink", true],
      ["Something isn't working", "System health shows the cameras, drive, server, AI and alerts, and says what to do about each problem.", "health"],
      ["The browser says the page isn't private", "Each server makes its own certificate the first time it starts, so a browser doesn't know it until you trust it. Phone set-up has the steps for a phone. Only trust a certificate from your own server.", "phones"],
      ["The server's address has changed", "Put the new one on the SERVER_IP line of the .env file and run docker compose up -d. The app updates its certificate, and phones don't have to trust it again. They do need the new address.", null, true],
      ["Is this made by Blink?", "No. It isn't made or approved by Blink or Amazon. If Blink changes how its cameras connect, parts of this app may stop working until it's updated."]
    ]]
  ];

  function draw(body) {
    var admin = S.parts.isAdmin();
    var open = {};
    S.SECTIONS.forEach(function (s) { if (!s.admin || admin) open[s.id] = s.title; });

    body.innerHTML = '<label class="search">' + icon("search") + '<span class="sr">Search help</span>' +
      '<input id="hpFind" type="search" placeholder="Search help" autocomplete="off"></label>' +
      TOPICS.map(function (t) {
        var items = t[1].filter(function (q) { return admin || !q[3]; });
        return items.length ? '<section class="hpgroup"><h2 class="sgrp">' + esc(t[0]) + '</h2><div class="card">' + items.map(function (q) {
          var text = Array.isArray(q[1]) ? "<ol>" + q[1].map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ol>" : "<p>" + esc(q[1]) + "</p>";
          return '<details class="hp"><summary>' + esc(q[0]) + "</summary>" + text +
            (open[q[2]] ? '<a class="btn" href="#/settings/' + q[2] + '">Open ' + esc(open[q[2]]) + "</a>" : "") + "</details>";
        }).join("") + "</div></section>" : "";
      }).join("") + '<p class="muted" id="hpNone" role="status"></p>';

    body.querySelector("#hpFind").addEventListener("input", function () {
      var words = this.value.toLowerCase().split(/\s+/).filter(Boolean), any = false;
      body.querySelectorAll(".hpgroup").forEach(function (g) {
        var some = false;
        g.querySelectorAll("details").forEach(function (d) {
          var hay = (g.firstChild.textContent + " " + d.textContent).toLowerCase();
          d.hidden = !words.every(function (w) { return hay.indexOf(w) >= 0; });
          some = some || !d.hidden;
        });
        g.hidden = !some;
        any = any || some;
      });
      body.querySelector("#hpNone").textContent = any ? "" : "Nothing in the help matches that.";
    });
  }

  S.HELP = TOPICS;
  S.SECTIONS.push({ id: "help", group: "Help", icon: "help", title: "Help", text: "How things work, and what to do when they don't",
    words: "guide faq question support how manual problem", draw: draw });
})();
