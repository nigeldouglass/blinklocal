"""Alerts for what someone described in their own words, such as "a fox
near the gate".

Once the AI has tagged a new clip, it is asked whether the clip fits (see
ai/matching.py). That takes a few seconds, so it is done on a thread of
its own and delivery.py looks again when the answer is in. Answers are
kept in memory only: after a restart the AI is simply asked again.

Without an AI nothing is tagged, so nobody is asked about anything.
"""

import logging
import threading
import time

from ..ai import matching, service

log = logging.getLogger("notifications.described")

KEEP_SECONDS = 3600

_lock = threading.Lock()
# (clip id, texts) -> {"fits": None while waiting, "at"}
_answers: dict[tuple, dict] = {}


def look(event: dict, info: dict, texts: list[str]) -> list[str] | None:
    """The texts this clip fits, or None while the AI is being asked.
    Called under the state lock, so it never waits."""
    key = (str(event["clip_id"]), tuple(texts))
    now = time.monotonic()
    with _lock:
        for old in [k for k, a in _answers.items()
                    if a["fits"] is not None and now - a["at"] > KEEP_SECONDS]:
            del _answers[old]
        if key in _answers:
            return _answers[key]["fits"]
        _answers[key] = {"fits": None, "at": now}
    clip = {"camera": event["camera"],
            "timestamp": event.get("clip_time") or event["time"],
            "tags": list(info["tags"] or []), "summary": info["summary"]}
    threading.Thread(target=_ask, args=(key, clip), daemon=True,
                     name=f"described-{key[0]}").start()
    return None


def _ask(key: tuple, clip: dict) -> None:
    fits: list[str] = []
    try:
        fits = matching.matches(clip, key[1])
    except service.TaggingError as exc:
        log.warning("clip %s not checked against descriptions: %s", key[0], exc)
    except Exception:  # noqa: BLE001 - the clip's other alerts must still go
        log.exception("clip %s not checked against descriptions", key[0])
    with _lock:
        _answers[key] = {"fits": fits, "at": time.monotonic()}
    from . import delivery
    delivery.wake()


def forget() -> None:
    """For tests."""
    with _lock:
        _answers.clear()
