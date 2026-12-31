"""The models a service or AI server offers, and the test of one model.

Both answer in words the settings pages can show as they are. A key typed
in the form is used for the one request and is not kept, logged or put in
an answer."""

import json
import random
import re
import struct
import time
import urllib.error
import urllib.request
import zlib
import base64

from . import service, store

LIST_TIMEOUT_S = 15
LIST_MAX_BYTES = 20_000_000     # OpenRouter's list runs to megabytes


class ModelListError(RuntimeError):
    """Why the list can't be shown, in words for the settings page."""


# --- the list ----------------------------------------------------------------

def _clean_key(key):
    key = str(key or "").strip()
    if not key.isascii() or not key.isprintable():
        # urllib's own message for this would repeat the key.
        raise ModelListError("That key can't be used: it has a line break or "
                             "an unusual character in it")
    return key


def models_url(base):
    """The list's address beside a server's chat address."""
    chat = service._openai_url(base)
    return chat[:-len("/chat/completions")] + "/models"


def _saved_key(name, service_id, url, settings):
    """The key saved for a model, only for the place it was saved for."""
    model = store.get_model(name, settings) if name else None
    if not model or (model.get("service") or "") != service_id:
        return ""
    if not service_id:
        base = model.get("endpoint") or settings["ai_server_url"]
        if not base or models_url(base) != url:
            return ""
    return store.lookup_api_key(model.get("api_key_env_ref", ""))


def list_models(service_id="", endpoint="", api_key="", name=""):
    """[{id, label, pictures}] as the service or AI server reports them.

    pictures is True or False when its data says so, else None. name is the
    model being edited, whose saved key is used when none was typed."""
    settings = store.load_settings()
    service_id = store._model_service(service_id)
    svc = store.ONLINE_SERVICES.get(service_id)
    if svc:
        url, who = svc["models"], svc["label"]
    else:
        base = str(endpoint or "").strip() or settings["ai_server_url"]
        if not base:
            raise ModelListError("Type the address first, or set the AI "
                                 "server address")
        url = models_url(store.validate_local_url(base, "The address"))
        who = "the AI server"
    key = _clean_key(api_key or _saved_key(name, service_id, url, settings))
    if svc and not key:
        raise ModelListError("Type the API key from " + who + " first")
    headers = {"Accept": "application/json", "User-Agent": "blinklocal"}
    if svc and svc["api"] == "anthropic":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    elif key:
        headers["Authorization"] = "Bearer " + key
    data = _get_json(url, headers, who, key)
    rows = data.get("data") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ModelListError(who[0].upper() + who[1:] + " sent no list of models")
    out = {}
    for row in rows:
        entry = _entry(row)
        # Online, a model the service itself says can't be used is left out.
        # At home every model stays: one that reads no pictures can still
        # be there for searching.
        if entry and not (svc and (entry["pictures"] is False
                                   or row.get("lifecycle") == "retired")):
            out.setdefault(entry["id"], entry)
    return sorted(out.values(), key=lambda m: m["label"].lower())


def _entry(row):
    if not isinstance(row, dict):
        return None
    ident = str(row.get("id") or "")
    if ident.startswith("models/"):         # Gemini's list adds this
        ident = ident[len("models/"):]
    if not store._name_re.match(ident):
        return None                         # could not be saved anyway
    label = str(row.get("display_name") or row.get("name") or ident)[:120]
    return {"id": ident, "label": label, "pictures": _reads_pictures(row)}


def _reads_pictures(row):
    """What the list says about pictures. Each service has its own way."""
    arch = row.get("architecture")          # OpenRouter
    kinds = arch.get("input_modalities") if isinstance(arch, dict) else None
    if isinstance(kinds, list) and kinds:
        return "image" in kinds
    caps = row.get("capabilities")
    if isinstance(caps, dict):              # Anthropic
        image = caps.get("image_input")
        if isinstance(image, dict) and isinstance(image.get("supported"), bool):
            return image["supported"]
        if isinstance(caps.get("vision"), bool):
            return caps["vision"]
    if str(row.get("type") or "").lower() in ("embedding", "embeddings"):
        return False
    return None


def _get_json(url, headers, who, key):
    """GET one of the two kinds of address above; redirects are refused so
    the key goes nowhere else."""
    req = urllib.request.Request(url, headers=headers)
    try:
        opener = urllib.request.build_opener(service._NoRedirect)
        with opener.open(req, timeout=LIST_TIMEOUT_S) as resp:
            body = resp.read(LIST_MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ModelListError(
                f"{who[0].upper()}{who[1:]} refused the API key" if key
                else f"{who[0].upper()}{who[1:]} wants an API key") from None
        text = service._error_text(exc.read(4000).decode(errors="replace"))
        if key:
            text = text.replace(key, "(key)")
        raise ModelListError(f"{who[0].upper()}{who[1:]} answered {exc.code}: "
                             f"{text}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise ModelListError(f"Could not reach {who}: "
                             f"{getattr(exc, 'reason', exc)}") from None
    try:
        if len(body) > LIST_MAX_BYTES:
            raise ValueError
        return json.loads(body.decode(errors="replace"))
    except ValueError:
        raise ModelListError(f"{who[0].upper()}{who[1:]} sent something "
                             "that isn't a list of models") from None


# --- the test picture ----------------------------------------------------------

# 5 by 7 dots each. 0, 1, 6 and 9 are left out: they are the ones misread.
_DIGITS = {
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
}
_WORDS = {"2": ("twenty", "two"), "3": ("thirty", "three"),
          "4": ("forty", "four"), "5": ("fifty", "five"),
          "7": ("seventy", "seven"), "8": ("eighty", "eight")}
QUESTION = ("What number is shown in this picture? "
            "Answer with the number only.")


def number_picture(number, dot=32):
    """A PNG data URL of the number in black on white."""
    rows = ["0" + "0".join(_DIGITS[d][y] for d in number) + "0"
            for y in range(7)]
    blank = "0" * len(rows[0])
    raw = b"".join(
        (b"\0" + b"".join((b"\0" if on == "1" else b"\xff") * dot for on in row))
        * dot for row in [blank] + rows + [blank])

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    size = struct.pack(">II", len(blank) * dot, (len(rows) + 2) * dot)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", size + b"\x08\0\0\0\0")
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


def says_number(answer, number):
    """True if the answer gives the number, as digits or in words."""
    text = re.sub(r"<think>.*?</think>", " ", str(answer).lower(), flags=re.S)
    found = re.findall(r"\d+", re.sub(r"(?<=\d)\s+(?=\d)", "", text))
    if found:
        return number in found and len(set(found)) <= 2
    tens, units = _WORDS[number[0]][0], _WORDS[number[1]][1]
    return bool(re.search(rf"\b{tens}[\s-]*{units}\b", text))


# --- the test ------------------------------------------------------------------

def _seconds(started):
    took = max(time.time() - started, 0)
    return int(took * 1000), f"{max(took, 0.1):.1f} s"


def _ask(model, content, settings):
    """The model's answer. service.TaggingError carries .status when the
    server answered with an error."""
    timeout = settings.get("timeout_s", 60)
    if store.online_service(model):
        return service.call_online(model, content, timeout)
    url = service._openai_url(model["endpoint"] or settings["ai_server_url"])
    status, text = service._post_json(
        url, {"model": model["name"],
              "messages": [{"role": "user", "content": content}]},
        store.lookup_api_key(model["api_key_env_ref"]), timeout)
    if status != 200:
        if service._busy_409(status, text):
            reason = "The AI server is busy. Try again in a minute"
        elif status in (401, 403):
            reason = "The AI server refused the API key" \
                if model["api_key_env_ref"] else "The AI server wants an API key"
        else:
            reason = f"The AI server answered {status}: {service._error_text(text)}"
        exc = service.TaggingError(reason)
        exc.status = status
        raise exc
    try:
        answer = json.loads(text)["choices"][0]["message"]["content"]
        if isinstance(answer, list):
            answer = "".join(p.get("text") or "" for p in answer
                             if isinstance(p, dict))
    except (ValueError, KeyError, IndexError, TypeError):
        raise service.TaggingError("The AI server's answer could not be read")
    return answer or ""


def _may_be_the_picture(exc):
    """Could this error be about the picture, not the key or the load?"""
    status = getattr(exc, "status", None)
    if status in (400, 404, 413, 415, 422):
        return True
    return bool(status and status >= 500 and
                re.search(r"image|vision|multimodal|mmproj", str(exc), re.I))


def test_model(model, settings):
    """Show the model a number and see if it can read it.

    Returns {ok, pictures, latency_ms, message}; raises TaggingError with
    the reason when the model doesn't answer at all."""
    number = "".join(random.sample(sorted(_DIGITS), 2))
    ask = {"type": "text", "text": QUESTION}
    picture = {"type": "image_url", "image_url": {"url": number_picture(number)}}
    started = time.time()
    try:
        pictures = says_number(_ask(model, [ask, picture], settings), number)
    except service.TaggingError as exc:
        if not _may_be_the_picture(exc):
            raise
        # A model for words only turns the picture down. If it answers
        # without one, the picture was the trouble.
        started = time.time()
        try:
            _ask(model, [{"type": "text", "text": "Reply with: ok"}], settings)
        except service.TaggingError:
            raise exc from None
        pictures = False
    ms, took = _seconds(started)
    return {"ok": True, "pictures": pictures, "latency_ms": ms,
            "message": f"Answered in {took} and can read pictures" if pictures
            else "Answered, but can't read pictures"}
