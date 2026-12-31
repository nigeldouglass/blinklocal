"""Config storage for the AI tagging module.

Everything is namespaced under data/ai/ and kept in JSON so the module is
self-contained and does not touch the rest of the app's settings.

A model runs at home, or at one of ONLINE_SERVICES when an admin adds it
with that service's key.

  data/ai/settings.json   server URL, mode, models, vocabulary, default model
  data/ai/api_keys.env    KEY=value lines; referenced by models via
                          api_key_env_ref. Raw keys never go into
                          settings.json.

Settings shape:

    {
      "ai_server_url": "",          # local-only; empty disables tagging
      "mode": "auto",              # auto | openai | plain | mock
      "default_model": "",
      "timeout_s": 60,
      "tag_concurrency": 2,        # tagging requests at once, 1-4
      "max_frames": 60,            # full-clip frame budget, 2-60
      "tag_vocabulary": ["person", "vehicle", ...],
      "models": [
        {"name": "",
         "provider": "",           # any label: ollama, openai, local, ...
         "endpoint": "",           # local-only; empty falls back to ai_server_url
         "api_key_env_ref": ""}    # env var name holding the key, or ""
      ]
    }
"""

import ipaddress
import json
import os
import re
import threading
from urllib.parse import urlparse

DATA_DIR = os.environ.get("DATA_DIR", "/data")
AI_DIR = os.path.join(DATA_DIR, "ai")
SETTINGS_FILE = os.path.join(AI_DIR, "settings.json")
API_KEYS_FILE = os.path.join(AI_DIR, "api_keys.env")

DEFAULT_VOCABULARY = ["person", "vehicle", "package", "delivery",
                      "animal", "pet"]

# Words that describe the scene, not what happened. Nearly every clip got
# some of these. Editable in Settings;
# they apply to the AI's tags only, never to tags a person adds.
# "obstruction" is not here: the library shows it as "View blocked".
DEFAULT_BLOCKED = ["static", "wall", "roof", "house", "attic", "yard",
                   "garden", "vegetation", "grass", "night", "night vision",
                   "darkness", "daytime", "light source",
                   "straw", "nest", "nest box", "bird box", "trash can",
                   "plastic container"]

DEFAULT_CAMERA_NOTES = ""       # each home writes its own in Settings
CAMERA_NOTES_MAX = 1000

# Tag concurrency: how many tagging requests may reach the AI server at
# once (app/ai/gate.py). 1-4, default 2: the local oMLX server takes a
# couple of image requests well and not more. The AI settings screen
# sets it; AI_TAG_CONCURRENCY in the environment overrides it.
TAG_CONCURRENCY_DEFAULT = 2
TAG_CONCURRENCY_MAX = 4

# Max frames sampled across a clip in full-clip mode:
# the AI settings slider sets it, 2-60, default 60. The opening burst in
# app/ai/service.py is added on top of this budget, so one request can
# carry up to MAX_FRAMES_MAX + 5 frames.
MAX_FRAMES_DEFAULT = 60
MAX_FRAMES_MIN = 2
MAX_FRAMES_MAX = 60

# Minimum confidence (0-100) a tag needs before it is applied to a
# clip. The model tagged hedgehogs as "hedgehog"
# and "rat" and cats as "cat" and "dog"; tags the model is not sure
# of stay off the clip unless the user adds them. The prompt asks
# for a per-tag confidence and anything below this number is dropped.
MIN_TAG_CONFIDENCE_DEFAULT = 70
MIN_TAG_CONFIDENCE_MIN = 0
MIN_TAG_CONFIDENCE_MAX = 100

_lock = threading.Lock()

DEFAULTS = {
    "ai_server_url": "",
    "mode": "auto",           # auto: try openai, fall back to plain
    "default_model": "",
    "timeout_s": 60,
    "tag_vocabulary": list(DEFAULT_VOCABULARY),
    "blocked_tags": list(DEFAULT_BLOCKED),
    "camera_notes": DEFAULT_CAMERA_NOTES,   # told to the model every time
    "models": [],
    # "thumbnail": the fast default, one thumbnail frame per clip.
    # "full_clip": sample keyframes across the clip (full-clip
    # tagging). Needs the clip cached on disk; the tag call says so rather than silently falling back.
    "frame_mode": "thumbnail",
    # How many tagging requests may reach the AI server at once. The
    # local oMLX server handles one or two image requests well and
    # falls over with more, so tagging goes through a bounded queue
    # (app/ai/gate.py) of this size and the rest wait their turn.
    # Two is the default: the downloads are the slow part of a backfill
    # and two tag calls keep the server busy without queueing them.
    "tag_concurrency": TAG_CONCURRENCY_DEFAULT,
    # How many frames full-clip tagging samples across a clip. The slider
    # on the AI settings screen sets it (2-60). Motion-aware sampling then
    # weights those frames toward the seconds that actually move, and the
    # opening burst (5 frames over the first 2 s) is added on top.
    "max_frames": MAX_FRAMES_DEFAULT,
    # A tag is only applied when the model's confidence in it is at
    # least this (0-100). The slider on the AI settings screen sets it.
    "min_tag_confidence": MIN_TAG_CONFIDENCE_DEFAULT,
    # New clips are tagged with AI as they finish downloading
    # (app/ai/autotag.py), so the library fills in by itself. The
    # toggle on the AI settings screen sets it; failed attempts keep
    # retrying while the model is busy and are left for the backfill
    # if the server never comes back.
    "auto_tag_new_clips": True,
    # Tell the model about tags people keep correcting on a camera
    # (learn.py). On: it says nothing until the same correction has been
    # made twice, and then only adds a few lines of text.
    "learn_corrections": True,
    # A model at home that turns text into numbers (an embedding model),
    # used by the library's search. Empty: search uses words only.
    "search_model": "",
}

VALID_MODES = ("auto", "openai", "plain", "mock")

# AI tagging should take the full clip as
# keyframes sampled across the video, but the thumbnail stays the fast
# default until the user switches it on in AI settings.
VALID_FRAME_MODES = ("thumbnail", "full_clip")

_name_re = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
_key_ref_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


class SettingsError(ValueError):
    """Bad input in a settings or model update."""


# Local-only AI: clip thumbnails and metadata must never leave the
# network. Hosts allowed are loopback, RFC 1918 private ranges and
# link-local ranges, plus the LAN names "localhost" and "*.local"
# (mDNS). Public IPs, public DNS names and every other hostname are
# rejected. No DNS resolution is done, so a hostname cannot be laundered
# through a public name that happens to resolve to a private address,
# and a private IP cannot be laundered through a public name.
_LOCAL_NETWORKS = tuple(ipaddress.ip_network(net) for net in (
    "127.0.0.0/8", "::1/128",          # loopback
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",  # RFC 1918
    "169.254.0.0/16", "fe80::/10",     # link-local
))


def _unwrap_mapped(ip):
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def is_local_host(host):
    """True if `host` is a loopback/private/link-local IP or a LAN name."""
    if not host or not isinstance(host, str):
        return False
    host = host.strip().lower().rstrip(".")
    if not host:
        return False
    try:
        ip = _unwrap_mapped(ipaddress.ip_address(host))
    except ValueError:
        # Not an IP literal: only LAN names, never public DNS names.
        if host == "localhost":
            return True
        if host.endswith(".local"):
            labels = host[:-len(".local")].split(".")
            return bool(labels) and all(labels)
        return False
    return any(ip in net for net in _LOCAL_NETWORKS)


def validate_local_url(value, field="URL"):
    """Return the stripped URL if it is http(s) to a local host.

    Raises SettingsError for a malformed URL or a non-local host.
    Empty values are the caller's decision; this only validates a
    non-empty URL, so callers check emptiness first.
    """
    if not isinstance(value, str) or not value.strip():
        raise SettingsError(f"{field} must be a non-empty http:// or https:// URL")
    if any(ch.isspace() or ord(ch) < 0x20 for ch in value):
        raise SettingsError(f"{field} is malformed")
    try:
        parts = urlparse(value.strip())
        port = parts.port  # raises ValueError for a bad/out-of-range port
    except ValueError:
        raise SettingsError(f"{field} is malformed")
    if parts.scheme not in ("http", "https"):
        raise SettingsError(f"{field} must start with http:// or https://")
    if parts.username or parts.password:
        raise SettingsError(f"{field} must not embed credentials")
    if parts.fragment:
        raise SettingsError(f"{field} must not include a fragment")
    if not parts.hostname:
        raise SettingsError(f"{field} is missing a host")
    if port is not None and not (1 <= port <= 65535):
        raise SettingsError(f"{field} has an invalid port")
    if not is_local_host(parts.hostname):
        raise SettingsError(
            f"{field} must point to a local (loopback, private or "
            f"link-local) host, got {parts.hostname!r}: AI features are "
            "local-only")
    return value.strip()


def is_local_url(value):
    """True if `value` passes validate_local_url; never raises."""
    try:
        validate_local_url(value)
    except SettingsError:
        return False
    return True


# Online services an admin may choose for a model. This list is the only
# way out of the home network: a model names a service, never an address,
# and everything else still has to pass validate_local_url. "api" is the
# request format: "openai" (chat/completions) or "anthropic" (messages).
# "models" is where the service lists its models.
ONLINE_SERVICES = {
    "openai": {"label": "OpenAI", "api": "openai",
               "url": "https://api.openai.com/v1/chat/completions",
               "models": "https://api.openai.com/v1/models"},
    "anthropic": {"label": "Anthropic (Claude)", "api": "anthropic",
                  "url": "https://api.anthropic.com/v1/messages",
                  "models": "https://api.anthropic.com/v1/models?limit=1000"},
    "google": {"label": "Google Gemini", "api": "openai",
               "url": "https://generativelanguage.googleapis.com/"
                      "v1beta/openai/chat/completions",
               "models": "https://generativelanguage.googleapis.com/"
                         "v1beta/openai/models"},
    "openrouter": {"label": "OpenRouter", "api": "openai",
                   "url": "https://openrouter.ai/api/v1/chat/completions",
                   "models": "https://openrouter.ai/api/v1/models"},
}

# Online services charge per picture, so a full clip sends fewer frames
# to them (the opening burst comes on top).
ONLINE_MAX_FRAMES = 12


def online_service(model):
    """The online service a model uses, or None for one at home."""
    return ONLINE_SERVICES.get((model or {}).get("service") or "")


def _model_service(value):
    service = str(value or "").strip()
    if service and service not in ONLINE_SERVICES:
        raise SettingsError(f"Unknown AI service '{service}'")
    return service


def _first_at_home(models):
    """Never pick an online model by itself: that is the admin's choice."""
    return next((m for m in models if not online_service(m)), None)


def ensure_dirs():
    os.makedirs(AI_DIR, exist_ok=True)
    try:
        os.chmod(AI_DIR, 0o700)
    except OSError:
        pass


def load_settings():
    """Return the settings, merged over the defaults. Never raises."""
    settings = dict(DEFAULTS)
    # Deep enough copy: dict(DEFAULTS) shares the mutable defaults, so
    # add_model() would otherwise append to DEFAULTS itself.
    settings["models"] = [dict(m) for m in DEFAULTS["models"]]
    settings["tag_vocabulary"] = list(DEFAULT_VOCABULARY)
    settings["blocked_tags"] = list(DEFAULT_BLOCKED)
    try:
        with open(SETTINGS_FILE) as f:
            stored = json.load(f)
        if isinstance(stored, dict):
            for key in DEFAULTS:
                if key in stored and stored[key] is not None:
                    settings[key] = stored[key]
    except (OSError, json.JSONDecodeError):
        pass
    if not isinstance(settings.get("models"), list):
        settings["models"] = []
    if not isinstance(settings.get("tag_vocabulary"), list):
        settings["tag_vocabulary"] = list(DEFAULT_VOCABULARY)
    return settings


def save_settings(settings):
    ensure_dirs()
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(settings, f, indent=2)
    os.replace(tmp, SETTINGS_FILE)


def update_settings(changes):
    """Apply a partial update (PUT /api/ai/settings) and save.

    Only known top-level keys are accepted; values are validated here so
    the router stays thin. Returns the stored settings.
    """
    with _lock:
        settings = load_settings()
        for key, value in changes.items():
            if key not in DEFAULTS:
                raise SettingsError(f"Unknown setting '{key}'")
            if key == "mode":
                if value not in VALID_MODES:
                    raise SettingsError(
                        f"mode must be one of {', '.join(VALID_MODES)}")
            elif key == "ai_server_url":
                if value is not None and value != "":
                    value = validate_local_url(str(value), "ai_server_url")
            elif key == "timeout_s":
                value = float(value)
                if not (1 <= value <= 600):
                    raise SettingsError("timeout_s must be between 1 and 600")
            elif key == "learn_corrections":
                if not isinstance(value, bool):
                    raise SettingsError("learn_corrections must be true or false")
            elif key == "camera_notes":
                value = str(value or "").strip()
                if len(value) > CAMERA_NOTES_MAX:
                    raise SettingsError(
                        f"The notes can be up to {CAMERA_NOTES_MAX} characters")
            elif key in ("tag_vocabulary", "blocked_tags"):
                if not isinstance(value, list) or not all(
                        isinstance(t, str) and t.strip() for t in value):
                    raise SettingsError(f"{key} must be a list of tags")
                value = [t.strip().lower() for t in value]
            elif key == "default_model":
                models = settings["models"]
                if value and models and value not in [m["name"] for m in models]:
                    raise SettingsError(
                        f"default_model '{value}' is not in the model list")
            elif key == "search_model":
                value = str(value or "").strip()
                model = get_model(value, settings)
                if value and model is None:
                    raise SettingsError(f"No model named '{value}'")
                if online_service(model):
                    raise SettingsError(
                        "Search stays at home: choose a model at home")
            elif key == "models":
                raise SettingsError("Use the /api/ai/models endpoints")
            elif key == "min_tag_confidence":
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    raise SettingsError("min_tag_confidence must be a number")
                if not (MIN_TAG_CONFIDENCE_MIN <= value <= MIN_TAG_CONFIDENCE_MAX):
                    raise SettingsError(
                        "min_tag_confidence must be between "
                        f"{MIN_TAG_CONFIDENCE_MIN} and "
                        f"{MIN_TAG_CONFIDENCE_MAX}")
            elif key == "frame_mode":
                value = str(value).strip().lower()
                if value not in VALID_FRAME_MODES:
                    raise SettingsError(
                        f"frame_mode must be one of {', '.join(VALID_FRAME_MODES)}")
            elif key == "tag_concurrency":
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    raise SettingsError("tag_concurrency must be a number")
                if not (1 <= value <= TAG_CONCURRENCY_MAX):
                    raise SettingsError(
                        f"tag_concurrency must be between 1 and "
                        f"{TAG_CONCURRENCY_MAX}")
            elif key == "max_frames":
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    raise SettingsError("max_frames must be a number")
                if not (MAX_FRAMES_MIN <= value <= MAX_FRAMES_MAX):
                    raise SettingsError(
                        f"max_frames must be between {MAX_FRAMES_MIN} and "
                        f"{MAX_FRAMES_MAX}")
            settings[key] = value
        if settings["default_model"] and \
                settings["models"] and \
                settings["default_model"] not in [m["name"] for m in settings["models"]]:
            settings["default_model"] = ""
        save_settings(settings)
        return settings


def add_vocabulary_tags(new_tags):
    """Append model-added tags to the stored vocabulary.

    Open vocabulary: the tagger starts from the
    configured list but may return a tag it thinks genuinely fits that
    is not on it; such a tag is applied to the clip and joins the list
    here. Case-insensitive, no duplicates, and the merge runs under the
    module lock so parallel tagging threads cannot lose each other's
    additions (last write wins per tag, but every tag survives).
    Returns the vocabulary after the merge."""
    cleaned = []
    for t in new_tags or []:
        t = str(t).strip().lower()
        if t and len(t) <= 40 and t not in cleaned:
            cleaned.append(t)
    if not cleaned:
        return list(load_settings()["tag_vocabulary"])
    with _lock:
        settings = load_settings()
        vocab = [str(v).strip().lower()
                 for v in settings.get("tag_vocabulary", [])]
        for t in cleaned:
            if t not in vocab:
                vocab.append(t)
        settings["tag_vocabulary"] = vocab
        save_settings(settings)
    return vocab


def _model_name(value):
    name = str(value or "").strip()
    if not _name_re.match(name):
        raise SettingsError("The model name can have letters, digits and "
                            ". _ - : / @ + and must start with a letter or digit")
    return name


def _model_endpoint(value):
    endpoint = str(value or "").strip()
    return validate_local_url(endpoint, "endpoint") if endpoint else ""


def _model_key(name, ref, api_key=None):
    """The reference to store for a model's key. A key itself (api_key, or
    pasted as NAME=key) goes to api_keys.env and never to settings.json."""
    ref = str(ref or "").strip()
    if not api_key and "=" in ref:
        api_key = ref.split("=", 1)[1].strip()
        ref = ref.split("=", 1)[0].strip()
    if api_key:
        return store_api_key(name, api_key)
    if ref and not _key_ref_re.match(ref):
        raise SettingsError("Type the name of the key, such as OMLX_API_KEY, "
                            "not the key itself")
    return ref


def add_model(model):
    """Validate and append a model. Returns the stored model.

    Accepts name, provider, endpoint, api_key_env_ref and api_key; see
    _model_key for how a key is kept."""
    name = _model_name(model.get("name"))
    service = _model_service(model.get("service"))
    endpoint = "" if service else _model_endpoint(model.get("endpoint"))
    if service and not str(model.get("api_key") or "").strip():
        raise SettingsError("Type the API key from "
                            + ONLINE_SERVICES[service]["label"])
    with _lock:
        settings = load_settings()
        if any(m["name"] == name for m in settings["models"]):
            raise SettingsError(f"Model '{name}' already exists")
        entry = {
            "name": name,
            "provider": ONLINE_SERVICES[service]["label"] if service
            else str(model.get("provider", "") or "").strip(),
            "service": service,
            "endpoint": endpoint,
            "api_key_env_ref": _model_key(name, "" if service else
                                          model.get("api_key_env_ref"),
                                          model.get("api_key")),
        }
        settings["models"].append(entry)
        if not settings["default_model"] and not service:
            settings["default_model"] = name
        save_settings(settings)
        return entry


def update_model(name, changes):
    """Change any of a model's fields; the ones left out stay as they are.
    A new name also moves the "in use" setting. Returns the model."""
    with _lock:
        settings = load_settings()
        entry = get_model(name, settings)
        if entry is None:
            raise SettingsError(f"No model named '{name}'")
        new = dict(entry)
        if changes.get("name") is not None:
            new["name"] = _model_name(changes["name"])
            if new["name"] != name and get_model(new["name"], settings):
                raise SettingsError(f"Model '{new['name']}' already exists")
        if changes.get("provider") is not None:
            new["provider"] = str(changes["provider"]).strip()
        if changes.get("endpoint") is not None:
            new["endpoint"] = _model_endpoint(changes["endpoint"])
        ref = changes.get("api_key_env_ref")
        was = entry.get("service") or ""
        service = new["service"] = was if changes.get("service") is None \
            else _model_service(changes["service"])
        if service != was:
            # A key only ever goes to the service it was typed in for.
            new["api_key_env_ref"] = ref = ""
        if service:
            new["endpoint"] = ""
            new["provider"] = ONLINE_SERVICES[service]["label"]
            ref = None
            if not new["api_key_env_ref"] and not changes.get("api_key"):
                raise SettingsError("Type the API key from "
                                    + ONLINE_SERVICES[service]["label"])
        if changes.get("api_key") or (
                ref is not None and ref != new.get("api_key_env_ref")):
            new["api_key_env_ref"] = _model_key(new["name"], ref,
                                                changes.get("api_key"))
        settings["models"] = [new if m is entry else m
                              for m in settings["models"]]
        if settings["default_model"] == name:
            settings["default_model"] = new["name"]
        if settings["search_model"] == name:
            settings["search_model"] = "" if service else new["name"]
        save_settings(settings)
        _drop_unused_key(entry.get("api_key_env_ref"), settings["models"])
        return new


def remove_model(name):
    with _lock:
        settings = load_settings()
        gone = get_model(name, settings)
        if gone is None:
            raise SettingsError(f"No model named '{name}'")
        kept = [m for m in settings["models"] if m is not gone]
        settings["models"] = kept
        if settings["default_model"] == name:
            settings["default_model"] = (_first_at_home(kept) or {}).get(
                "name", "")
        if settings["search_model"] == name:
            settings["search_model"] = ""
        save_settings(settings)
        _drop_unused_key(gone.get("api_key_env_ref"), kept)
        return True


def get_model(name, settings=None):
    settings = settings or load_settings()
    for m in settings["models"]:
        if m["name"] == name:
            return m
    return None


def resolve_model(settings=None):
    """The model to use for tagging: default_model, else the first one
    at home."""
    settings = settings or load_settings()
    models = settings["models"]
    if not models:
        return None
    for m in models:
        if m["name"] == settings.get("default_model"):
            return m
    return _first_at_home(models)


# --- API keys (data/ai/api_keys.env) -------------------------------------

def store_api_key(name, key):
    """Write KEY=value to api_keys.env for model `name`; return the ref."""
    key = str(key).strip()
    if not key or "\n" in key or "\r" in key:
        raise SettingsError("That key can't be used: it must be one line")
    ref = f"AI_KEY_{re.sub(r'[^A-Za-z0-9]', '_', name).upper()}"
    lines = []
    if os.path.exists(API_KEYS_FILE):
        with open(API_KEYS_FILE) as f:
            lines = [ln for ln in f.read().splitlines()
                     if not ln.startswith(f"{ref}=")]
    lines.append(f"{ref}={key}")
    ensure_dirs()
    with open(API_KEYS_FILE, "w") as f:
        f.write("\n".join(lines) + "\n")
    try:
        os.chmod(API_KEYS_FILE, 0o600)
    except OSError:
        pass
    return ref


def _drop_unused_key(ref, models):
    """Delete a key this app stored once no model refers to it."""
    if (not str(ref or "").startswith("AI_KEY_")
            or any(m.get("api_key_env_ref") == ref for m in models)
            or not os.path.exists(API_KEYS_FILE)):
        return
    with open(API_KEYS_FILE) as f:
        lines = [ln for ln in f.read().splitlines()
                 if not ln.startswith(f"{ref}=")]
    with open(API_KEYS_FILE, "w") as f:
        f.write(("\n".join(lines) + "\n") if lines else "")


def lookup_api_key(env_ref):
    """Resolve a model's api_key_env_ref: process env first, then the file."""
    if not env_ref:
        return ""
    value = os.environ.get(env_ref, "")
    if value:
        return value
    if os.path.exists(API_KEYS_FILE):
        with open(API_KEYS_FILE) as f:
            for line in f:
                line = line.strip()
                if line.startswith(f"{env_ref}="):
                    return line.split("=", 1)[1]
    return ""