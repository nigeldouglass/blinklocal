"""Search by meaning with an embedding model at home. Optional.

Used only when an admin chooses a search model. The address is that
model's own or the AI server's, always on the home network. Each clip's
text is turned into numbers once and kept in data/ai/embeddings.json;
until that is done, or whenever the server doesn't answer, the search
works from words alone."""

import hashlib
import json
import logging
import math
import os
import tempfile
import threading
import time

from . import gate, service, store

log = logging.getLogger("blinklocal.ai")

QUERY_TIMEOUT_S = 4         # someone is waiting for the list
BATCH = 32
RETRY_AFTER_S = 300         # leave a server that failed alone for a while

_lock = threading.Lock()
_cache = {"path": None, "model": None, "clips": {}}
_state = {"filling": False, "not_before": 0.0}


def _path():
    return os.path.join(store.AI_DIR, "embeddings.json")


def _chosen():
    """(settings, model) when search by meaning is on, else (settings, None).
    An online model is refused here as well as when it is chosen."""
    settings = store.load_settings()
    model = store.get_model(settings["search_model"], settings) \
        if settings["search_model"] else None
    if store.online_service(model) or not (
            model and (model.get("endpoint") or settings["ai_server_url"])):
        return settings, None
    return settings, model


def ask(model, settings, texts, timeout):
    """The numbers for each text, scaled to length 1."""
    chat = service._openai_url(model.get("endpoint") or settings["ai_server_url"])
    url = chat[:-len("/chat/completions")] + "/embeddings"
    status, text = service._post_json(
        url, {"model": model["name"], "input": texts},
        store.lookup_api_key(model.get("api_key_env_ref", "")), timeout)
    if status != 200:
        raise service.TaggingError(
            f"The AI server answered {status}: {service._error_text(text)}")
    try:
        rows = sorted(json.loads(text)["data"], key=lambda r: r["index"])
        out = [[float(x) for x in r["embedding"]] for r in rows]
        if len(out) != len(texts) or not all(out):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise service.TaggingError("This model can't be used for searching: "
                                   "the answer was not an embedding")
    return [_unit(v) for v in out]


def _unit(v):
    size = math.sqrt(sum(x * x for x in v)) or 1.0
    return [round(x / size, 5) for x in v]


def _key(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _load(model_name):
    """The kept numbers for this model; none after a change of model."""
    if _cache["path"] != _path() or _cache["model"] != model_name:
        clips = {}
        try:
            with open(_path()) as f:
                kept = json.load(f)
            if kept.get("model") == model_name and \
                    isinstance(kept.get("clips"), dict):
                clips = kept["clips"]
        except (OSError, ValueError, AttributeError):
            pass
        _cache.update(path=_path(), model=model_name, clips=clips)
    return _cache["clips"]


def _save():
    store.ensure_dirs()
    fd, tmp = tempfile.mkstemp(dir=store.AI_DIR)    # made 0600
    with os.fdopen(fd, "w") as f:
        json.dump({"model": _cache["model"], "clips": _cache["clips"]}, f)
    os.replace(tmp, _path())


def _fill(model, settings, todo):
    """Work out the clips that are missing, in the background."""
    try:
        for i in range(0, len(todo), BATCH):
            part = todo[i:i + BATCH]
            with gate.gated():      # takes its turn with the tagging
                got = ask(model, settings, [t for _c, t in part],
                          settings.get("timeout_s", 60))
            with _lock:
                kept = _load(model["name"])
                for (cid, text), numbers in zip(part, got):
                    kept[cid] = {"key": _key(text), "v": numbers}
                _save()
    except (service.TaggingError, OSError) as exc:
        _state["not_before"] = time.time() + RETRY_AFTER_S
        log.warning("search model: %s", exc)
    finally:
        _state["filling"] = False


def closeness(query, docs):
    """clip id -> 0 to 1, how far each clip stands out as near the query,
    or None when there is no search model or it can't answer.

    Models differ in how alike they call two unrelated texts, so a clip is
    judged against the others and not by a fixed number."""
    settings, model = _chosen()
    if model is None or time.time() < _state["not_before"]:
        return None
    with _lock:
        kept = dict(_load(model["name"]))
        todo = [(d["id"], d["text"]) for d in docs
                if kept.get(d["id"], {}).get("key") != _key(d["text"])]
        start = bool(todo) and not _state["filling"]
        if start:
            _state["filling"] = True
    if start:
        threading.Thread(target=_fill, args=(model, settings, todo),
                         daemon=True).start()
    if len(docs) - len(todo) < 10:
        return None             # too few to compare with each other yet
    try:
        q = ask(model, settings, [query], QUERY_TIMEOUT_S)[0]
    except (service.TaggingError, OSError) as exc:
        _state["not_before"] = time.time() + RETRY_AFTER_S
        log.warning("search model: %s", exc)
        return None
    ready = {d["id"] for d in docs} - {cid for cid, _t in todo}
    alike = {i: sum(a * b for a, b in zip(q, kept[i]["v"])) for i in ready}
    mean = sum(alike.values()) / len(alike)
    spread = math.sqrt(sum((x - mean) ** 2 for x in alike.values())
                       / len(alike)) or 1.0
    return {i: min(1.0, max(0.0, ((x - mean) / spread - 1) / 2))
            for i, x in alike.items()}


def test_model(model, settings):
    """The Test button for the search model."""
    started = time.time()
    ask(model, settings, ["cat at night"], settings.get("timeout_s", 60))
    took = time.time() - started
    return {"ok": True, "pictures": None, "latency_ms": int(took * 1000),
            "message": f"Answered in {max(took, .1):.1f} s and can be used "
                       "for searching"}
