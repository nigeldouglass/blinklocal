"""What a clip's tags say was seen, for choosing and wording alerts.

A person can ask for a group (person, vehicle, package, animal) or for a
single word such as "hedgehog". The AI writes its own tags, so a group is
a list of words to look for.
"""

import re

PERSON = {"person", "people", "man", "men", "woman", "women", "child",
          "children", "human", "boy", "girl", "adult", "pedestrian",
          "courier", "postman", "visitor"}
VEHICLE = {"vehicle", "car", "van", "truck", "lorry", "motorbike",
           "motorcycle", "bus", "scooter", "tractor", "bicycle", "bike"}
PACKAGE = {"package", "parcel", "delivery"}
# Vague words for an animal, least useful in a title first.
VAGUE = ("animal", "wildlife", "mammal", "pet", "stray", "rodent", "insect",
         "bird")
ANIMAL = set(VAGUE) | {
    "cat", "kitten", "dog", "puppy", "hedgehog", "fox", "badger", "squirrel",
    "rabbit", "hare", "deer", "mouse", "mice", "rat", "vole", "shrew", "mole",
    "weasel", "stoat", "ferret", "otter", "bat", "frog", "toad", "newt",
    "snail", "slug", "moth", "butterfly", "bee", "wasp", "spider", "possum",
    "porcupine", "raccoon", "horse", "sheep", "cow", "chicken", "hen", "duck",
    "goose", "swan", "gull", "seagull", "heron", "pigeon", "dove", "robin",
    "wren", "tit", "sparrow", "blackbird", "thrush", "starling", "finch",
    "goldfinch", "chaffinch", "bullfinch", "greenfinch", "nuthatch",
    "woodpecker", "magpie", "crow", "jackdaw", "jay", "rook", "owl", "hawk",
    "sparrowhawk", "kestrel", "buzzard", "swift", "swallow", "pheasant",
    "dunnock", "blackcap", "goldcrest", "wagtail", "fledgling", "chick",
}
GROUPS = {"person": PERSON, "vehicle": VEHICLE, "package": PACKAGE,
          "animal": ANIMAL}
LABELS = {"person": "People", "vehicle": "Vehicles",
          "package": "Packages and deliveries", "animal": "Any animal"}
# A higher one gets through while a camera is being kept quiet.
RANK = {"person": 3, "package": 2, "vehicle": 2, "animal": 1}
WORD_RE = re.compile(r"^[^\W_][\w' -]{0,39}$")


def _one(word: str) -> str:
    """The singular, near enough to compare two tags."""
    for end, short in (("xes", "x"), ("ches", "ch"), ("sses", "ss")):
        if word.endswith(end):
            return word[:-len(end)] + short
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us")):
        return word[:-1]
    return word


def groups_of(tag: str) -> list[str]:
    words = {_one(w) for w in str(tag).lower().split()} | set(str(tag).lower().split())
    last = _one(str(tag).lower().split()[-1]) if str(tag).split() else ""
    # Only the last word makes an animal: a "bird box" is not a bird.
    return [g for g, known in GROUPS.items()
            if (last in known if g == "animal" else words & known)]


def _same(tag: str, wanted: str) -> bool:
    tag, wanted = _one(tag.lower()), _one(wanted.lower())
    return tag == wanted or tag.split()[-1:] == [wanted]


def seen(tags, chosen=None) -> dict | None:
    """The most important thing in tags, as {group, label, rank}, or None.

    chosen limits it to the groups and words a person asked about."""
    found = []
    for tag in tags or []:
        tag = str(tag).strip()
        if not tag:
            continue
        groups = groups_of(tag)
        word_chosen = chosen is not None and any(_same(tag, c) for c in chosen)
        for group in groups or ([None] if word_chosen else []):
            if chosen is not None and not word_chosen and group not in chosen:
                continue
            low = tag.lower()
            if group in ("person", "package"):
                label, detail = group.capitalize(), 1
            elif low in VAGUE:
                label, detail = tag, VAGUE.index(low)
            else:
                label, detail = tag, len(VAGUE)
            found.append((RANK.get(group, 1), detail, -len(found), group, label))
    if not found:
        return None
    rank, _detail, _order, group, label = max(found)
    if group == "person" and any(f[3] == "package" for f in found):
        label = "Person and package"    # one alert that says both
    return {"group": group, "label": label[:1].upper() + label[1:], "rank": rank}


def suggestions(vocabulary) -> list[str]:
    """Single words worth offering beside the groups."""
    return [w for w in dict.fromkeys(str(t).lower().strip() for t in vocabulary)
            if w and w not in GROUPS and w not in VAGUE
            and "animal" in groups_of(w)]
