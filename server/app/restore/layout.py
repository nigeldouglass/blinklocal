"""Which file in a backup is what. Anything not named here is left out,
so a zip can only ever write files the app already uses."""

import re

ID = r"[A-Za-z0-9_-]{1,64}"
RULES = [(part, re.compile(rule)) for part, rule in (
    ("videos", rf"clips/(?!.*_share\.mp4$){ID}\.mp4"),
    ("cache", rf"clips/{ID}(?:\.jpg|_share\.mp4)"),
    ("cache", r"camthumbs/[A-Za-z0-9]{1,40}\.jpg|camthumbs\.json"),
    ("tags", rf"ai/metadata/{ID}\.json|clips/metadata\.json"),
    ("tags", r"ai/(?:learned|gave_up|embeddings|retry_queue)\.json"),
    ("photos", r"photos/[A-Za-z0-9]{1,40}/\d{4}-\d{2}/(?:\d{8}T\d{6}Z(?:\.s)?\.jpg|index\.json)"),
    ("highlights", r"highlights/(?!settings\.json$)[A-Za-z0-9][A-Za-z0-9_-]{0,80}\.(?:mp4|jpg|json)"),
    ("settings", r"settings\.json|arming\.json|alerts/(?:people|watch)\.json"),
    ("settings", r"(?:ai|applehome|homeassistant|highlights|photos|health|autobackup)/settings\.json"),
    ("keys", r"accounts/users\.json|blink_tokens\.json|ai/api_keys\.env"),
    ("keys", r"applehome/token\.json|homeassistant/(?:token|link\.key)|autobackup/password"),
    ("keys", r"certs/[A-Za-z0-9][A-Za-z0-9_-]{0,40}\.(?:pem|key|srl)"),
)]
PARTS = ("videos", "tags", "photos", "highlights", "settings", "cache", "keys")
INDEX = "clips_index.json"
README = "How to restore.txt"
SECRET = re.compile(r"password|token|secret|hash", re.I)


def part_of(name):
    """The choice a file belongs to, or None for one to leave out."""
    for part, rule in RULES:
        if rule.fullmatch(name):
            return part
    return None


def replaces(name, tags="keep"):
    """Whether the backup's file takes the place of one that is there."""
    part = part_of(name)
    return part in ("settings", "keys") or (part == "tags" and tags == "replace")
