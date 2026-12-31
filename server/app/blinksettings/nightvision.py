"""One camera's infrared light: off, on or auto.

blinkpy has only two ways to reach a camera's settings, one for the
"catalina" model and one for the "owl". Any other model gets no answer
at all, so those are said to be out of reach, without asking.
"""

import asyncio
import json

from blinkpy import api

from .. import blinkask

VALUES = ("off", "on", "auto")
MODELS = ("catalina", "owl")
# Blink can take a moment to show a change it has accepted.
READ_WAITS = (0, 4, 8)
# Battery cameras are told by the sync module, which can take a while.
COMMAND_SECONDS = 30


def can_change(cam) -> bool:
    return getattr(cam, "product_type", None) in MODELS


def find(blink, camera_id):
    return next((c for c in blink.cameras.values()
                 if str(c.camera_id) == str(camera_id)), None)


def value_in(answer, model):
    """The setting in Blink's answer, or None. Catalina keeps it as a
    number in a list of one camera, the owl as a word."""
    if not isinstance(answer, dict):
        return None
    if model == "catalina":
        cameras = answer.get("camera")
        answer = cameras[0] if isinstance(cameras, list) and cameras else None
        if not isinstance(answer, dict):
            return None
    value = answer.get("illuminator_enable")
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2:
        return VALUES[value]
    return value if isinstance(value, str) and value in VALUES else None


async def read(blink, cam) -> str:
    # Not cam.night_vision: that turns "System is busy" into an empty
    # answer. The request and what is read from it are the same.
    answer = await blinkask.ask(lambda: api.request_get_config(
        blink, cam.network_id, cam.camera_id, product_type=cam.product_type))
    value = value_in(answer, cam.product_type)
    if value is None:
        raise blinkask.BlinkError(
            "Blink answered without this camera's night vision setting. "
            "Use the Blink app for it.")
    return value


async def change(blink, cam, want: str) -> str:
    """Set it, and return what Blink then says it is."""
    data = json.dumps({"illuminator_enable": VALUES.index(want)
                       if cam.product_type == "catalina" else want})
    answer = await blinkask.ask_http(lambda: api.request_update_config(
        blink, cam.network_id, cam.camera_id,
        product_type=cam.product_type, data=data))
    try:
        worked = await asyncio.wait_for(blinkask.outcome(blink, answer),
                                        COMMAND_SECONDS)
    except (asyncio.TimeoutError, TimeoutError):
        worked = None               # the read below decides
    now = None
    for wait in READ_WAITS:
        await asyncio.sleep(wait)
        try:
            now = await read(blink, cam)
        except blinkask.BlinkError:
            now = None
        if now == want:
            return now
    if now is None:
        raise blinkask.BlinkError(
            "Blink took the change but has not confirmed it. Open this again "
            "in a minute to see the setting.")
    raise blinkask.BlinkError(
        "The camera did not take the change. Check it is online, then try again."
        if worked is False else
        f"Blink still says it is {now}. Try again in a minute.")
