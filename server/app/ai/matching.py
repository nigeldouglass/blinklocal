"""Does a clip fit what somebody described, such as "a fox near the gate"?

The AI that tags the clips is asked, in words only: it gets the camera's
name, the time, the tags and the sentence it wrote about the clip, and no
pictures. So it can only match what was noticed when the clip was tagged.
"""

import json
import logging
import time

from ..diary import counting
from . import gate, service, store

log = logging.getLogger("blinklocal.ai")

PROMPT = """A home security camera recorded a clip. Here is all that is known about it:

{clip}

Somebody asked to be told about clips that fit any of these descriptions:

{wanted}

Decide for each description whether this clip fits it.
- Everything the description asks for must be stated above or follow directly from it. A synonym or a more exact word is fine: a hedgehog is an animal, a van is a vehicle.
- If the description names a place, the camera's name or the summary must point to that place.
- If the description gives a time of day, the time must fit it.
- "No fox", "without a person" or "not visible" means it was not there.
- If a detail the description asks for is not mentioned, it does not fit.

Answer with JSON only, listing the numbers of the descriptions that fit: {{"fits": [1]}}. If none fit: {{"fits": []}}"""


def _clip_text(clip):
    at = counting.local_time(clip.get("timestamp"))
    time_text = at.strftime("%A %d %B, %I:%M %p") if at else "not known"
    return json.dumps({
        "camera": str(clip.get("camera") or ""), "time": time_text,
        "tags": [str(t) for t in clip.get("tags") or []],
        "summary": str(clip.get("summary") or "")},
        ensure_ascii=False, indent=1)


def build_prompt(clip, descriptions):
    return PROMPT.format(clip=_clip_text(clip), wanted="\n".join(
        f"{n}. {json.dumps(d, ensure_ascii=False)}"
        for n, d in enumerate(descriptions, 1)))


def _read(raw, count):
    for candidate in service._json_candidates(
            service._extract_json_block(service._strip_fences(raw)) or ""):
        try:
            fits = json.loads(candidate)["fits"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(fits, list):
            return sorted({int(n) for n in fits if str(n).isdigit()
                           and 1 <= int(n) <= count})
    raise service.TaggingError("The AI's answer could not be read")


def _ask(prompt):
    settings = store.load_settings()
    if service.effective_mode(settings) not in ("auto", "openai"):
        raise service.TaggingError("This AI can't be asked about descriptions")
    model = store.resolve_model(settings)
    timeout = settings.get("timeout_s", 60)
    if store.online_service(model):
        return service.call_online(
            model, [{"type": "text", "text": prompt}], timeout)
    status, text = service._post_json(
        service._openai_url((model or {}).get("endpoint")
                            or settings["ai_server_url"]),
        {"model": model["name"] if model else "default", "temperature": 0,
         "messages": [{"role": "user", "content": prompt}]},
        store.lookup_api_key((model or {}).get("api_key_env_ref", "")), timeout)
    if status != 200:
        # 507: no room for the model beside another one, for now.
        kind = service.RetryableTaggingError if service._busy_409(status, text) \
            or status in (429, 503, 507) else service.TaggingError
        raise kind(f"The AI server answered {status}: {service._error_text(text)}")
    try:
        answer = json.loads(text)["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise service.TaggingError(f"Unreadable answer from the AI: {exc}") from exc
    return answer if isinstance(answer, str) else ""


def matches(clip, descriptions):
    """The descriptions this clip fits. clip has camera, timestamp, tags
    and summary. Waits for the AI; raises TaggingError when it can't say."""
    descriptions = list(descriptions)
    if not descriptions or not (clip.get("tags") or clip.get("summary")):
        return []
    prompt = build_prompt(clip, descriptions)
    for delay in (*service.BUSY_RETRY_DELAYS_S, None):
        try:
            with gate.gated():
                raw = _ask(prompt)
            return [descriptions[n - 1] for n in _read(raw, len(descriptions))]
        except service.RetryableTaggingError:
            if delay is None:
                raise
            time.sleep(delay)
    return []
