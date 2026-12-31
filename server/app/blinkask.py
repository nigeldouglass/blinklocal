"""Asking Blink to do one thing, with errors people can act on.

blinkpy hands back whatever Blink said, so "System is busy" and a
refusal look like any other answer, and None covers every kind of
silence. Everything async here runs on the Blink loop.
"""

import asyncio
import json
import logging

from blinkpy import api

from . import blinkloop

log = logging.getLogger("blinkask")

# "System is busy" is common while a clip is being saved.
BUSY_WAITS = (0, 4, 8)

BUSY = "Blink says the system is busy. Try again in a minute."
SILENT = "Blink did not answer. Try again in a minute."


class BlinkError(Exception):
    """It did not work. The message is shown to people."""


class NoAnswer(BlinkError):
    """Nothing came back, so the request may or may not have arrived."""


def message(answer) -> str:
    return str(answer.get("message") or "") if isinstance(answer, dict) else ""


def is_busy(answer) -> bool:
    return "busy" in message(answer).lower()


async def ask(call):
    """call() until Blink isn't busy. Returns the answer, never None."""
    answer = None
    for wait in BUSY_WAITS:
        await asyncio.sleep(wait)
        answer = await call()
        if not is_busy(answer):
            break
    if is_busy(answer):
        raise BlinkError(BUSY)
    if answer is None:
        raise NoAnswer(SILENT)
    return answer


async def ask_http(call) -> dict:
    """The same for the blinkpy calls that return the web response.
    Returns the body, or {} when a good answer has none that can be read."""
    async def read():
        response = await call()
        if response is None:
            return None
        try:
            body = await response.json()
        except (ValueError, json.JSONDecodeError):
            body = None
        except Exception as exc:  # noqa: BLE001 - aiohttp: not JSON
            log.info("an answer from Blink had no JSON: %s", type(exc).__name__)
            body = None
        body = body if isinstance(body, dict) else {}
        if not 200 <= response.status < 300 and not is_busy(body):
            raise BlinkError("Blink refused the change"
                             + (f": {message(body)}" if message(body)
                                else f" (error {response.status})."))
        return body

    return await ask(read)


async def outcome(blink, answer):
    """Whether the command Blink accepted worked: True, False, or None
    when the answer names no command. blinkpy waits for the command but
    throws its outcome away, so this asks once more."""
    if not (isinstance(answer, dict) and answer.get("id")
            and answer.get("network_id")):
        return None
    return await api.wait_for_command(blink, answer)


async def run(coro, seconds):
    """Run on the Blink loop with a time limit, from any other loop."""
    try:
        return await blinkloop.run_async(coro, seconds)
    except BlinkError:
        raise
    except (asyncio.TimeoutError, TimeoutError) as exc:
        raise NoAnswer("Blink did not answer in time. Try again in a minute.") from exc
    except Exception as exc:  # noqa: BLE001 - blinkpy raises many kinds
        log.warning("Blink could not be asked: %s: %s", type(exc).__name__, exc)
        raise BlinkError("Blink could not be reached. Check under Blink account "
                         "that this server is still signed in.") from exc
