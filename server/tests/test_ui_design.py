"""Tests for the agreed screen design.

Most of these run the real screen code in node, with a small stand-in
for the browser, and look at what it draws. The rest pin choices that
only show in the source: which addresses exist, what each control
saves, what stops when a page closes. Run from the server folder:

    python3 -m unittest tests.test_ui_design -v
"""

import json
import os
import re
import shutil
import subprocess
import unittest

from tests import APP_DIR

STATIC = os.path.join(APP_DIR, "static")


def read(*parts):
    with open(os.path.join(STATIC, *parts), encoding="utf-8") as f:
        return f.read()


BROWSER = """
const window = globalThis; window.addEventListener = () => {};
globalThis.document = { addEventListener() {}, querySelector() { return null; },
  getElementById() { return null; }, visibilityState: "visible" };
globalThis.API = { clipThumbUrl: i => "/thumb/" + i, camThumbUrl: i => "/cam/" + i,
  isMockThumb: () => false };
globalThis.location = { hash: "" };
"""


def run_js(expression, *files):
    """Load the screen files, then return the expression's value."""
    code = BROWSER + "\n".join(
        read("js", f) for f in (files or ("views.js",))
    ) + "\nconst V = window.Views;\nprocess.stdout.write(JSON.stringify(" + expression + "));"
    proc = subprocess.run(["node", "-"], input=code, capture_output=True,
                          text=True, timeout=30)
    if proc.returncode:
        raise AssertionError(proc.stderr)
    return json.loads(proc.stdout)


def clip(cid, tags=(), when="2026-12-30T10:00:00+00:00", **more):
    c = {"id": cid, "camera": "House ", "timestamp": when, "duration_label": "0:07",
         "tags": list(tags), "tag_origins": {t: "ai" for t in tags}, "cached": True}
    c.update(more)
    return c


@unittest.skipUnless(shutil.which("node"), "node not available")
class ClipCardTests(unittest.TestCase):
    def card(self, c):
        return run_js("V.clipCard(%s)" % json.dumps(c))

    def test_card_has_camera_time_length_and_summary(self):
        html = self.card(clip("a", ["cat"], ai_summary="A cat walks by."))
        for part in ("House", "30 Dec 26", "0:07", "A cat walks by.", "#/clip/a"):
            self.assertIn(part, html)

    def test_only_subject_tags_show_and_at_most_three(self):
        html = self.card(clip("a", ["night", "garden", "animal", "cat", "dog", "fox", "bird"]))
        self.assertNotIn("Garden", html)
        self.assertNotIn(">Animal<", html)      # a named animal is there
        pills = re.findall(r'<span class="pill">([^<]+)<', html)
        self.assertLessEqual(len(pills), 3)

    def test_your_tags_are_solid_and_ai_tags_dashed(self):
        c = clip("a", ["cat", "dog"])
        c["tag_origins"]["dog"] = "user"
        html = self.card(c)
        self.assertRegex(html, r'class="pill">Cat')
        self.assertRegex(html, r'class="pill mine">Dog')
        css = read("css", "style.css")
        self.assertIn(".pill{border:1px dashed", css)
        self.assertIn(".pill.mine{border-style:solid", css)
        self.assertIn(".tag.mine{border-style:solid", css)

    def test_live_recordings_say_so_in_words(self):
        self.assertIn("Recorded live", self.card(clip("a", ["cat"], source="live")))
        self.assertNotIn("Recorded live", self.card(clip("a", ["cat"])))
        self.assertIn("From the sync module", self.card(clip("a", ["cat"])))
        self.assertNotIn("From the sync module", self.card(clip("a", ["cat"], source="live")))

    def test_text_from_the_server_is_escaped(self):
        html = self.card(clip("a", ["<b>x"], camera="<img src=x>", ai_summary="<script>"))
        self.assertNotIn("<img src=x>", html)
        self.assertNotIn("<script>", html)


@unittest.skipUnless(shutil.which("node"), "node not available")
class GroupingTests(unittest.TestCase):
    WIDE = "window.UI = {user: () => ({preferences: {moments_gap: 300}})}, "
    APART = WIDE.replace("300", "300, moments_cameras: false")

    def groups(self, clips, before=WIDE):
        return run_js("(%sV.groupClips(%s).map(r => r.map(c => c.id)))" % (before, json.dumps(clips)))

    def test_a_visit_is_one_row_whatever_each_clip_was_tagged(self):
        self.assertEqual(self.groups([
            clip("a", ["cat"], "2026-12-30T10:08:00+00:00"),
            clip("b", [], "2026-12-30T10:04:00+00:00"),
            clip("c", ["dog"], "2026-12-30T10:00:00+00:00"),
        ]), [["a", "b", "c"]])

    def test_the_gap_runs_from_the_end_of_a_clip_to_the_next(self):
        later = clip("a", [], "2026-12-30T10:05:50+00:00")
        first = "2026-12-30T10:00:00+00:00"
        self.assertEqual(self.groups([later, clip("b", [], first, duration=60)]), [["a", "b"]])
        self.assertEqual(self.groups([later, clip("b", [], first, duration=40)]), [["a"], ["b"]])
        self.assertEqual(self.groups([later, clip("b", [], first)]), [["a"], ["b"]])

    def test_the_gap_is_45_seconds_until_it_is_changed(self):
        def pair(at):
            return [clip("a", [], f"2026-12-30T10:{at}+00:00"),
                    clip("b", [], "2026-12-30T10:00:00+00:00", duration=10)]
        self.assertEqual(self.groups(pair("00:55"), ""), [["a", "b"]])
        self.assertEqual(self.groups(pair("00:56"), ""), [["a"], ["b"]])
        self.assertEqual(self.groups(pair("00:56")), [["a", "b"]])

    def test_the_gaps_offered_are_the_ones_the_server_takes(self):
        from app.account import store
        with open(os.path.join(STATIC, "js", "settings.js"), encoding="utf-8") as f:
            offered = re.search(r"var GAPS = \[(.*)\];", f.read()).group(1)
        self.assertEqual(tuple(map(int, re.findall(r"\[(\d+),", offered))), store.MOMENT_GAPS)

    SEVERAL = [clip("a", [], "2026-12-30T10:03:00+00:00", camera="Drive"),
               clip("b", [], "2026-12-30T10:02:00+00:00", camera="Shed"),
               clip("c", [], "2026-12-30T10:01:00+00:00", camera="Drive ")]

    def test_cameras_share_a_row_unless_the_person_keeps_them_apart(self):
        self.assertEqual(self.groups(self.SEVERAL), [["a", "b", "c"]])
        self.assertEqual(self.groups(self.SEVERAL, self.APART), [["a", "c"], ["b"]])

    def test_a_row_names_its_cameras_the_first_to_see_something_leading(self):
        self.assertIn("<b>Drive and Shed</b>", run_js("V.clipRow(%s)" % json.dumps(self.SEVERAL)))
        many = [clip(c, [], "2026-12-30T10:00:00+00:00", camera=c) for c in "EDCBA"]
        self.assertEqual(run_js("V.cameraNames(%s)" % json.dumps(many)), "A, B and 3 more")
        self.assertEqual(run_js("V.cameraNames(%s)" % json.dumps(many[2:])), "A, B and C")

    def test_a_visit_runs_past_midnight_and_says_so(self):
        # The page shows local time, so midnight is written without a zone.
        row = [clip("a", [], "2026-12-31T00:03:00"), clip("b", [], "2026-12-30T23:59:00")]
        self.assertEqual(self.groups(row), [["a", "b"]])
        html = run_js("V.clipRow(%s)" % json.dumps(row))
        self.assertRegex(html, r"30 Dec 26 · 11:59 PM to 12:03 AM the next day|30 Dec 26 · 23:59 to 0?0:03 the next day")

    def test_live_recordings_and_long_gaps_stay_apart(self):
        self.assertEqual(self.groups([
            clip("a", [], "2026-12-30T10:02:00"),
            clip("b", [], "2026-12-30T10:01:00", source="live"),
            clip("c", [], "2026-12-30T00:01:00"),
            clip("d", [], "2026-12-29T23:50:00"),
        ]), [["a"], ["b"], ["c"], ["d"]])

    def test_card_says_how_many_how_long_and_what_was_seen(self):
        row = [clip("a", ["cat"], "2026-12-30T10:03:40+00:00", duration=20),
               clip("b", ["animal"], "2026-12-30T10:02:00+00:00", duration=20),
               clip("c", ["cat", "fox"], "2026-12-30T10:00:00+00:00", duration=20)]
        html = run_js("V.clipRow(%s)" % json.dumps(row))
        self.assertIn("3 clips in 4 minutes", html)
        self.assertEqual(re.findall(r'<span class="pill">([^<]+)<', html), ["Cat", "Fox"])
        self.assertIn("#/clip/moment~a", html)
        blank = [clip(c, [], "2026-12-30T10:00:00+00:00", duration=5) for c in "ab"]
        html = run_js("V.clipRow(%s)" % json.dumps(blank))
        self.assertIn("2 clips in under a minute", html)
        self.assertIn("Nothing spotted", html)


@unittest.skipUnless(shutil.which("node"), "node not available")
class CameraFactTests(unittest.TestCase):
    def test_battery_words_and_percentages(self):
        got = run_js("['ok', 'low', null, 15, 80].map(b => V.battery({battery: b}))")
        self.assertEqual([g["low"] for g in got], [False, True, False, True, False])
        self.assertTrue(got[2]["unknown"])

    def test_last_clip_is_found_when_a_name_ends_in_a_space(self):
        self.assertEqual(run_js("V.lastClipFrom(%s, 'House').id" % json.dumps([clip("a")])), "a")

    def test_camera_tile_opens_the_player_and_shows_its_picture(self):
        html = run_js("V.camTile({camera_id: '42', name: 'House', online: true}, {42: '2026-12-30T10:00:00Z'})")
        self.assertIn("#/live/42", html)
        self.assertIn("/cam/42", html)


@unittest.skipUnless(shutil.which("node"), "node not available")
class SettingsMenuTests(unittest.TestCase):
    def test_every_setting_has_a_place_a_picture_and_a_description(self):
        rows = run_js("Settings.SECTIONS.map(s => ({id: s.id, group: s.group, parent: s.parent,"
                      " text: s.text, icon: !!V.PATHS[s.icon], draw: typeof s.draw}))",
                      "views.js", "settings.js")
        ids = [r["id"] for r in rows]
        self.assertEqual(len(ids), len(set(ids)))
        for r in rows:
            self.assertEqual(r["draw"], "function", r["id"])
            if r.get("parent"):
                self.assertIn(r["parent"], ids)
            else:
                self.assertTrue(r["group"] and r["text"] and r["icon"], r["id"])


@unittest.skipUnless(shutil.which("node"), "node not available")
class SyntaxTests(unittest.TestCase):
    def test_every_script_parses(self):
        folder = os.path.join(APP_DIR, "static", "js")
        for name in sorted(os.listdir(folder)):
            with self.subTest(name):
                got = subprocess.run(["node", "--check", os.path.join(folder, name)],
                                     capture_output=True, text=True)
                self.assertEqual(got.returncode, 0, got.stderr)


@unittest.skipUnless(shutil.which("node"), "node not available")
class HelpTests(unittest.TestCase):
    def test_every_link_opens_a_setting(self):
        folder = os.path.join(APP_DIR, "static", "js")
        ids = set()
        for name in os.listdir(folder):
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                ids |= set(re.findall(r'\{ ?id: "([a-z]+)", (?:group|parent)', f.read()))
        topics = run_js("Settings.HELP", "views.js", "settings.js", "help.js")
        links = {q[2] for t in topics for q in t[1] if len(q) > 2 and q[2]}
        self.assertGreater(len(links), 10)
        self.assertEqual(links - ids, set())


class SettingsSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = read("js", "settings.js")
        cls.app = read("js", "app.js")

    def test_each_control_saves_its_own_setting(self):
        for control, key in (
            ("aiAutoTag", "auto_tag_new_clips"), ("aiMinConf", "min_tag_confidence"),
            ("aiFrameMode", "frame_mode"), ("aiDefault", "default_model"),
            ("aiMaxFrames", "max_frames"), ("aiTagConcurrency", "tag_concurrency"),
            ("aiServer", "ai_server_url"), ("camThumbAuto", "auto"),
            ("camThumbTime", "time"), ("camThumbSource", "source"),
            ("recAuto", "auto_cache"), ("thumbShort", "short_clips_midpoint"),
            ("nEnabled", "enabled"), ("nUnsure", "unsure"),
            ("nArmed", "armed"), ("nBattery", "low_battery"),
            ("nLevel", "battery_threshold_pct"), ("nQuiet", "enabled"),
        ):
            self.assertRegex(self.js, r'on(Switch|Field)\(body, "%s",[^\n]*\n?[^\n]*%s' % (control, key), control)

    def test_ranges_match_the_server(self):
        self.assertIn('min="0" max="100" step="5"', self.js)
        self.assertIn('min="2" max="60" step="1"', self.js)
        self.assertIn("clips under 6 seconds", self.js)

    def test_replacing_every_tag_asks_first(self):
        for mode in ("refresh", "redo"):
            self.assertRegex(self.js, r'mode === "%s" && !await UI\.confirm' % mode)
        self.assertIn("API.stopAiBackfill()", self.js)

    def test_job_progress_shows_each_stage_retries_and_the_last_error(self):
        for word in ("downloaded", "frames", "tagged", "will_retry", "st.last_error", "st.failures"):
            self.assertIn(word, self.js)

    def test_polling_stops_when_the_page_changes(self):
        self.assertIn("clearInterval(poll)", self.js)
        self.assertIn("Settings.onLeave()", self.app)

    def test_a_test_alert_that_was_not_sent_is_reported(self):
        self.assertIn("r.sent === false", self.js)

    def test_sharing_copies_can_be_started_and_followed(self):
        self.assertIn("API.startShareVariants()", self.js)
        self.assertIn("API.shareVariantsStatus", self.js)


class ShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = read("js", "app.js")
        cls.views = read("js", "views.js")
        cls.api = read("js", "api.js")
        cls.css = read("css", "style.css")

    def test_every_api_call_exists(self):
        made = set(re.findall(r"API\.(\w+) = ", self.api)) | set(re.findall(r"^    (\w+): ", self.api, re.M))
        for name in ("app.js", "views.js", "settings.js"):
            used = set(re.findall(r"\bAPI\.(\w+)", read("js", name)))
            self.assertEqual(used - made, set(), name)

    def test_code_and_styles_change_layout_at_the_same_width(self):
        self.assertIn('matchMedia("(min-width: 960px)")', self.app)
        self.assertIn("@media(min-width:960px)", self.css.replace(" ", ""))

    def test_old_addresses_still_work(self):
        self.assertIn('MOVED = { devices: "#/cameras" }', self.app)

    def test_page_reloads_itself_once_per_new_version(self):
        for part in ("API.version()", "location.reload()", "blink-reloaded", "visibilitychange",
                     "pageshow", "midTask()"):
            self.assertIn(part, self.app)
        self.assertIn('cache: "no-store"', self.api)

    def test_status_line_retries_and_follows_navigation(self):
        self.assertIn("setTimeout(fillStatus, 4000)", self.app)
        render = self.app[self.app.index("async function render()"):]
        self.assertIn("fillStatus();", render[:render.index("\n  }\n")])

    def test_leaving_a_page_stops_the_live_picture(self):
        self.assertIn("V.onLeave();", self.app)

    def test_library_filters_are_remembered(self):
        self.assertIn('LIB_FILTER_KEY = "blink-lib-filters"', self.views)
        self.assertIn("sessionStorage.getItem(LIB_FILTER_KEY)", self.views)
        self.assertIn("sessionStorage.setItem(LIB_FILTER_KEY", self.views)

    def test_tag_filter_is_a_table_with_counts(self):
        self.assertIn('<table class="tt">', self.views)
        self.assertIn("tagCount[t]", self.views)

    def test_hidden_things_stay_hidden(self):
        self.assertIn("[hidden]{display:none!important}", self.css)

    def test_clip_page_actions(self):
        detail = self.views[self.views.index("V.clipDetail = "):]
        for part in ("API.shareClipSync(clip.id", "API.shareClipToDevice(clip.id", "Preparing\u2026",
                     'e.name === "AbortError"', "API.prefetchClipFile(clip.id)", "clipFileName",
                     "iOS only shares from the secure address", "API.redoClipTags", "API.tagClip",
                     "if (!clip.cached && !API.isMockVideo()) fetchAndPlay();"):
            self.assertIn(part, detail)


if __name__ == "__main__":
    unittest.main()
