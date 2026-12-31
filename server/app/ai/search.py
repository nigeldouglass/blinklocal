"""Search clips by description, such as "cat at night by the bins".

The library's own search shows the clips that have every word typed. This
finds the ones that mean much the same, best first. It reads what is known
of each clip (summary, tags, camera, time), matches words by their stem,
by everyday synonyms and despite typing mistakes, and treats words about
time as limits rather than as text. It runs here in plain Python. If the
admin has chosen a search model at home, its ranking is mixed in
(embed.py). Nothing is ever sent to an online service.
"""

import datetime
import difflib
import math
import os
import re

from . import embed, service

MAX_RESULTS = 24
NEAR_ENOUGH = 0.5           # share of the wanted words a clip must match ...
NEAR_WITH_SUBJECT = 0.34    # ... or this when the animal or person is right
OF_THE_BEST = 0.6           # and at least this much of the best score

# --- words ---------------------------------------------------------------------

# Written as one word before anything else is looked at. The places come
# first in importance: a "bird box" is not a bird, and every clip from a
# camera called "Hedgehog Corner" is not a hedgehog.
_PHRASES = [(re.compile(rf"\b(?:{a})\b"), b) for a, b in (
    (r"bird ?box(?:es)?|bird ?houses?|nest(?:ing)?[ -]box(?:es)?|"
     r"hedgehog(?:'s)? (?:house|home|box)(?:es)?|animal shelters?|"
     r"hidey[ -]holes?|(?<=enters )the box|(?<=exits )the box|"
     r"(?<=inside )(?:the|its) box", "nestbox"),
    (r"box[ -]like", "structure"),
    (r"bird (?:feeder|table|bath)s?", "feeder"),
    (r"(?:trash|garbage|rubbish|waste|wheelie|wheely|recycling|dust|litter)"
     r"[ -]?(?:can|bin)s?", "bin"),
    (r"night[ -]vision|infrared light", "infrared"),
    (r"post(?:al)?[ -]?(?:man|woman|person|worker)|post(?:ie|men)|mail ?man|"
     r"(?:delivery|parcel|amazon) (?:man|woman|driver|person|guy|bloke)|courier",
     "postie"),
    (r"nothing (?:happen\w*|there|moving|going on|spotted|to see)|"
     r"no ?(?:one|body|thing)(?: there)?", "empty"),
    (r"light (?:turn|switch|com|go)\w* on|lights? on", "light"),
    (r"front (?:garden|yard)", "front garden"),
    (r"back ?(?:garden|yard)", "back garden"),
    (r"pick(?:s|ed|ing)? up", "carry"),
    (r"look(?:s|ed|ing)? at (?:the )?camera", "stare"),
)]

# Words that mean the same here. The first is the name of the group.
_SAME = """
person people man men woman women someone somebody anyone anybody human bloke
  guy lady chap stranger intruder burglar thief visitor neighbour neighbor
  child children kid boy girl baby postie
cat moggy moggie mog kitty kitten tabby tomcat puss pussycat feline
dog doggy pup puppy hound canine pooch mutt
hedgehog hog hoglet hedgepig hedghog
fox vixen
badger brock
squirrel
rabbit bunny
deer
frog toad
bird robin blackbird pigeon sparrow magpie crow gull seagull
rat
mouse mice
rodent vermin vole shrew
possum opossum
porcupine
animal creature beast critter wildlife
pet
vehicle car van lorry truck motorbike motorcycle bike bicycle taxi
parcel package delivery packet post mail
box cardboard carton crate
bin dustbin
bag sack
garden yard lawn
grass grassy
plant vegetation bush shrub hedge foliage leaf flower flowerbed
patio paving paved terrace decking
wall fence
house home building
window
front
back rear
nestbox nest hutch shelter den enclosure
straw bedding hay shavings
bowl dish
food feed eat ate dine dinner snack nibble munch kibble forage supper
drink drank water thirsty sip
sleep asleep rest nap snooze settle nestle burrow
walk stroll wander cross pace stride amble
run ran scurry dash sprint bolt scamper race hurry
fly flew flight hover
carry hold bring lug haul
sniff smell nose
stare eye glow
hop jump leap
enter arrive visit
leave left exit depart
blocked obstruct obscure cover blurry blur smear
empty static motionless nothing inactive
wind windy breeze breezy gust blustery sway
rain rainy wet raining
light lamp lit bright
black dark
white pale
grey gray
orange ginger
big large huge
small little tiny
throw put place dump
shake shook shift wobble vibration misaligned tilt knock bump
spiky spiny spine spines quill prickly
infrared
""".strip().replace("\n  ", " ").splitlines()

# What someone looking for the first would also be glad to see, and how
# close it is. The AI has called hedgehogs porcupines and possums: neither
# lives in the UK.
_ALSO = {
    "animal": {k: .9 for k in ("cat", "dog", "hedgehog", "fox", "badger",
                               "squirrel", "rabbit", "deer", "frog", "bird",
                               "rat", "mouse", "rodent", "possum",
                               "porcupine", "pet")},
    "rodent": {"rat": .95, "mouse": .95, "squirrel": .6},
    "rat": {"rodent": .75, "mouse": .5},
    "mouse": {"rodent": .75, "rat": .5},
    "pet": {"cat": .9, "dog": .9},
    "hedgehog": {"porcupine": .8},
    "porcupine": {"hedgehog": .6},
    "vehicle": {},
    "parcel": {"box": .8, "bag": .4},
    "box": {"parcel": .7},
    "bag": {"parcel": .5},
    "garden": {"grass": .8, "plant": .6, "patio": .5},
    "grass": {"garden": .7},
    "food": {"bowl": .6},
    "drink": {"bowl": .5},
    "run": {"walk": .3},
    "walk": {"run": .4},
}
_SUBJECTS = {"person", "cat", "dog", "hedgehog", "fox", "badger", "squirrel",
             "rabbit", "deer", "frog", "bird", "rat", "mouse", "rodent",
             "possum", "porcupine", "animal", "pet", "vehicle", "parcel"}

_STOP = set("""a an and any are as at be been being but by can clip clips
did do does doing find footage for from get gets getting go goes going got
had has have he her him his i in inside into is it its like me my near next
of off on one or our out outside over past please recorded recording security
see seen she show showing some something that the their them there these they
this those through to towards under up us video videos view was we were what
when where which while who will with you your around about along across behind
beside camera scene frame during time just really very also s t""".split())

_IRREGULAR = {"ran": "run", "ate": "eat", "flew": "fly", "drank": "drink",
              "men": "man", "women": "woman", "mice": "mouse",
              "children": "child", "leaves": "leaf", "held": "hold",
              "brought": "bring", "slept": "sleep", "went": "go",
              "wore": "wear", "left": "left", "carries": "carry",
              "boxes": "box", "bushes": "bush"}


def stem(word):
    word = _IRREGULAR.get(word, word)
    for end, new in (("ies", "y"), ("sses", "ss"), ("ches", "ch"),
                     ("shes", "sh"), ("xes", "x"), ("ied", "y"),
                     ("ingly", ""), ("ing", ""), ("ed", ""), ("s", "")):
        if not word.endswith(end) or len(word) - len(end) < 3:
            continue
        if end == "s" and word.endswith(("ss", "us", "is")):
            return word
        word = word[:-len(end)] + new
        if end in ("ing", "ed", "ingly") and word[-1] == word[-2] \
                and word[-1] not in "ls":
            word = word[:-1]
        break
    return word[:-1] if word.endswith("e") and len(word) > 3 else word


_GROUP = {}
for _line in _SAME:
    _names = _line.split()
    for _w in _names:
        _GROUP.setdefault(stem(_w), _names[0])


def _words(text):
    text = str(text or "").lower().replace("\u2019", "'")
    for pattern, new in _PHRASES:
        text = pattern.sub(new, text)
    return re.findall(r"[a-z0-9]+", text.replace("'s", ""))


# --- time ----------------------------------------------------------------------

_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
         "sunday"]
_MONTHS = ["january", "february", "march", "april", "may", "june", "july",
           "august", "september", "october", "november", "december"]
_MONTH = "|".join(f"{m[:3]}(?:{m[3:]})?" if m != "may" else m for m in _MONTHS)


def _between(first, last):
    return lambda d: first <= d["at"].date() <= last


def _hours(start, end):
    """From start to end o'clock, over midnight when end is earlier."""
    return lambda d: (start <= d["at"].hour < end if start < end
                      else d["at"].hour >= start or d["at"].hour < end)


def _is_night(d):
    # December is dark by half past four, so what the AI saw counts too.
    # Not in the middle of the day: a nest box always looks like night.
    h = d["at"].hour
    return h >= 20 or h < 6 or (d["dark"] and not 9 <= h < 16)


def _take_times(text, now):
    """(limits, the text without the words that set them)."""
    today, limits = now.date(), []
    day = datetime.timedelta(days=1)

    def take(pattern, make):
        nonlocal text
        m = re.search(rf"\b(?:{pattern})\b", text)
        if m:
            limit = make(m)
            if limit:
                limits.append(limit)
                text = text[:m.start()] + " " + text[m.end():]

    def dated(m):
        got = m.groupdict()
        number = int(got.get("d1") or got.get("d2"))
        name = (got.get("m1") or got.get("m2"))[:3]
        month = [x[:3] for x in _MONTHS].index(name) + 1
        return lambda d: (d["at"].month, d["at"].day) == (month, number)

    take(rf"(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?P<m1>{_MONTH})|"
         rf"(?P<m2>{_MONTH}) (?P<d2>\d{{1,2}})(?:st|nd|rd|th)?", dated)
    take(r"last night|overnight", lambda m: lambda d: (
        datetime.datetime.combine(today - day, datetime.time(17))
        <= d["at"].replace(tzinfo=None)
        < datetime.datetime.combine(today, datetime.time(8))))
    take(r"tonight", lambda m: lambda d: d["at"].date() == today
         and d["at"].hour >= 17)
    take(r"this (?=morning|afternoon|evening)|today",
         lambda m: _between(today, today))
    take(r"yesterday", lambda m: _between(today - day, today - day))
    monday = today - day * today.weekday()
    take(r"last week(?!end)", lambda m: _between(monday - 7 * day, monday - day))
    take(r"this week(?!end)", lambda m: _between(monday, today))
    take(r"(?:(?:at|on|over) (?:the )?|last |this )?weekends?",
         lambda m: lambda d: d["at"].weekday() >= 5)
    # The small hours after a Sunday evening are still "Sunday night".
    take(rf"(?:on |last )?({'|'.join(_DAYS)}) nights?",
         lambda m: lambda d, n=_DAYS.index(m.group(1)): _is_night(d)
         and (d["at"] - datetime.timedelta(hours=6)).weekday() == n)
    take(rf"(?:on |last )?({'|'.join(_DAYS)})s?(?='s| |$)",
         lambda m: lambda d, n=_DAYS.index(m.group(1)): d["at"].weekday() == n)
    # "may" and "march" are also ordinary words.
    take(rf"(?:in|last|during) (?P<m>{_MONTH})|(?P<n>"
         + "|".join(m for m in _MONTHS if m not in ("may", "march")) + ")",
         lambda m: lambda d, n=[x[:3] for x in _MONTHS].index(
             (m.group("m") or m.group("n"))[:3]) + 1: d["at"].month == n)
    take(r"early hours|small hours|middle of the night|after midnight",
         lambda m: _hours(0, 6))
    take(r"around midnight|midnight", lambda m: _hours(23, 1))
    take(r"dawn", lambda m: _hours(4, 9))
    take(r"early (?:in the )?morning", lambda m: _hours(0, 9))
    take(r"mornings?", lambda m: _hours(5, 12))
    take(r"afternoons?", lambda m: _hours(12, 17))
    take(r"evenings?|dusk", lambda m: _hours(17, 22))
    take(r"night ?-?time|(?:at |by |in the )?nights?(?![ -]vision)|"
         r"(?:in|after) (?:the )?dark", lambda m: _is_night)
    take(r"day ?-?time|daylight|(?:during|in) the day", lambda m: lambda d:
         7 <= d["at"].hour < 17 and not _is_night(d))
    return limits, text


# --- what is known of each clip --------------------------------------------------

# "with no people, animals or vehicles" says what was not there.
_NOT_THERE = re.compile(r"\b(?:no|without|not|preventing|prevents|cannot|can't|"
                        r"unable|impossible|neither|nor|"
                        r"(?:difficult|hard) to (?:identify|see|tell|make out)|"
                        r"unclear (?:if|whether))\b"
                        r"(?:(?!\bbut\b|\bbefore\b)[^.;])*")
_NO_ACTIVITY = re.compile(r"\bno\b[^.;]*\b(?:activity|movement|subjects?|"
                          r"animals?|motion|action)\b")
_docs = {}                  # clip id -> (what it was made from, document)


def _document(rec):
    """The searchable form of one clip, or None without a usable time.
    Kept until its AI record or its entry in the library changes."""
    cid = str(rec.get("id") or "")
    try:
        stamp = os.stat(service._record_path(cid)).st_mtime_ns
    except OSError:
        stamp = 0
    made_from = (service._record_path(cid), stamp, rec.get("camera"),
                 rec.get("timestamp"), str(rec.get("tags")), rec.get("source"))
    if cid in _docs and _docs[cid][0] == made_from:
        return _docs[cid][1]
    try:
        at = datetime.datetime.fromisoformat(
            str(rec.get("timestamp")).replace("Z", "+00:00"))
        if at.tzinfo is None:
            at = at.replace(tzinfo=datetime.timezone.utc)
        at = at.astimezone()        # the server runs in the family's time zone
    except ValueError:
        return None
    ai = service.get_record(cid) if stamp else None
    ai = ai if isinstance(ai, dict) else {}
    summary = str(ai.get("summary") or "")
    tags = [str(t) for part in (ai.get("tags"), rec.get("tags"))
            if isinstance(part, list) for t in part]
    seen = _NOT_THERE.sub(" ", summary.lower())
    if _NO_ACTIVITY.search(summary.lower()):
        seen += " empty"
    if rec.get("source") == "live":
        seen += " live"
    camera = " ".join(str(rec.get("camera") or "").lower().split())
    # Each word with how much it says about the clip. A tag that names an
    # animal the summary doesn't is a weaker sign: the AI often guesses.
    words = {}
    for text, weight in ((camera, .5), (" . ".join(tags), .8), (seen, 1.0)):
        for w in _words(text):
            if w in _STOP:
                continue
            w = stem(w)
            for key in {w, _GROUP.get(w, w)}:
                if weight == .5 and key in _SUBJECTS:
                    continue        # a camera's name is not a sighting
                part = 1.0 if key == w else .96
                words[key] = max(words.get(key, 0), weight * part)
    doc = {"id": cid, "at": at, "camera": camera, "words": words,
           "dark": bool(re.search(r"\bnight|\bdark", summary.lower())
                        or "night" in tags),
           "text": ". ".join(x for x in (summary, ", ".join(tags),
                                         str(rec.get("camera") or "")) if x)}
    _docs[cid] = (made_from, doc)
    return doc


# --- the search ------------------------------------------------------------------

def _wanted(text, docs, known):
    """[(stem, group, weight)] for the words that say what to look for."""
    out = {}
    for word in _words(text):
        if word in _STOP or (len(word) < 3 and not word.isdigit()):
            continue
        s = stem(word)
        if s not in known and s not in _GROUP and len(s) >= 4:
            near = difflib.get_close_matches(s, known | set(_GROUP), 1,
                                             .84 if len(s) > 5 else .75)
            s = near[0] if near else s
        group = _GROUP.get(s, s)
        have = sum(1 for d in docs if _match(s, group, d) >= .5)
        # Rare words say most; ones in nearly every clip say little.
        weight = min(4.0, max(.4, math.log((len(docs) + 1) / (have + 1))))
        if group in _SUBJECTS:
            weight = max(weight, 1.5) * 1.5
        out[s] = (s, group, weight, have)
    if any(g in _SUBJECTS for _s, g, _w, _h in out.values()):
        # "Cat wearing a hat" with no hats anywhere is still about cats.
        return [(s, g, w if h else min(w, 1.5)) for s, g, w, h in out.values()]
    return [(s, g, w) for s, g, w, _h in out.values()]


def _match(s, group, doc):
    """How well a clip has a word: itself, one like it, or a relation."""
    words = doc["words"]
    best = max(words.get(s, 0), words.get(group, 0))
    for other, close in _ALSO.get(group, {}).items():
        best = max(best, words.get(other, 0) * close)
    return best


def search(q, clips):
    """{"clips": [{id, score}], "by": "words" | "words and model"}."""
    docs = [d for d in map(_document, clips) if d]
    text = " ".join(str(q or "").lower().replace("\u2019", "'").split())
    now = datetime.datetime.now().astimezone()
    limits, rest = _take_times(text, now)

    # A camera's full name is a limit too, unless it is an ordinary word.
    for name in sorted({d["camera"] for d in docs if " " in d["camera"]},
                       key=len, reverse=True):
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", rest):
            rest = rest.replace(name, " ")
            limits.append(lambda d, n=name: d["camera"] == n)
            break
    known = {w for d in docs for w in d["words"]}
    wanted = _wanted(rest, docs, known)
    if not wanted and not limits:
        return {"clips": [], "by": "words"}
    left = [d for d in docs if all(ok(d) for ok in limits)]

    subjects = {(s, g) for s, g, _w in wanted if g in _SUBJECTS}
    total = sum(w for _s, _g, w in wanted)
    scores = {}
    for d in left:
        if not wanted:
            scores[d["id"]] = 1.0       # "yesterday evening" on its own
            continue
        score = sum(w * _match(s, g, d) for s, g, w in wanted) / total
        right = subjects and any(_match(s, g, d) >= .3 for s, g in subjects)
        if (right and score >= NEAR_WITH_SUBJECT) or \
                (not subjects and score >= NEAR_ENOUGH):
            scores[d["id"]] = score
    by = "words"
    if wanted and left:
        # Compared with every clip, so that "stands out" means the same
        # whatever the limits leave.
        close = embed.closeness(text, docs)
        if close is not None:
            by = "words and model"
            for d in left:
                near = close.get(d["id"], 0)
                if d["id"] in scores or near >= .6:
                    scores[d["id"]] = .6 * scores.get(d["id"], 0) + .4 * near
    best = max(scores.values(), default=0)
    when = {d["id"]: d["at"] for d in left}
    order = sorted((i for i, v in scores.items() if v >= best * OF_THE_BEST),
                   key=lambda i: (round(scores[i], 2), when[i]), reverse=True)
    return {"clips": [{"id": i, "score": round(scores[i], 3)}
                      for i in order[:MAX_RESULTS]], "by": by}
