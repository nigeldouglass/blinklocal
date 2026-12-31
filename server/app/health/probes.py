"""The slower looks, done on the health thread and kept for a while.

- does the AI server at home answer. It is only ever asked for its front
  page, with no key and nothing about any clip, and an online AI service
  is never contacted;
- does the alert service answer, and how the last alert went;
- how much space the clip library takes and which clips have no tags;
- when the certificate for the secure address runs out.
"""

import asyncio
import http.client
import logging
import os
import socket
import ssl
from urllib.parse import urlsplit

from .. import config, tls
from . import facts

log = logging.getLogger("blink_app.health")

TIMEOUT = 5


# -- AI ---------------------------------------------------------------

def ai_settings():
    """What tagging is set to use: {use, address, auto}. use is "home",
    "online" or None (nothing set up)."""
    from ..ai import store
    settings = store.load_settings()
    model = store.resolve_model(settings) or {}
    auto = settings.get("auto_tag_new_clips", True) is not False
    if store.online_service(model):
        return {"use": "online", "address": None, "auto": auto}
    address = model.get("endpoint") or settings.get("ai_server_url")
    if not address or not store.is_local_url(address):
        return {"use": None, "address": None, "auto": auto}
    return {"use": "home", "address": address, "auto": auto}


def ai_answers(address):
    """True, False, or None when it took the call but was too busy to
    answer. Redirects are not followed, so this never leaves home."""
    parts = urlsplit(address)
    secure = parts.scheme == "https"
    port = parts.port or (443 if secure else 80)
    if secure:
        # Only asking whether anything is there, and sending no secrets.
        context = ssl._create_unverified_context()
        conn = http.client.HTTPSConnection(parts.hostname, port, timeout=TIMEOUT,
                                           context=context)
    else:
        conn = http.client.HTTPConnection(parts.hostname, port, timeout=TIMEOUT)
    try:
        try:
            conn.connect()
        except (OSError, http.client.HTTPException):
            return False
        try:
            conn.request("GET", "/", headers={"User-Agent": "blinklocal"})
            return conn.getresponse().status not in (502, 503, 504)
        except socket.timeout:
            return None
        except (OSError, http.client.HTTPException):
            return False
    finally:
        conn.close()


class TagCounter:
    """Counts clips with no tags without rereading every record."""

    def __init__(self):
        self._seen = {}            # clip id -> (mtime, tagged, tagged_at)

    def _read(self, clip_id):
        from ..ai import service
        try:
            mtime = os.stat(service._record_path(clip_id)).st_mtime_ns
        except OSError:
            self._seen.pop(clip_id, None)
            return False, None
        old = self._seen.get(clip_id)
        if old is None or old[0] != mtime:
            rec = service.get_record(clip_id)
            rec = rec if isinstance(rec, dict) else {}
            old = (mtime, bool(rec.get("tags") or rec.get("tagged_at")),
                   facts.seconds(rec.get("tagged_at")))
            self._seen[clip_id] = old
        return old[1:]

    def count(self, clips):
        untagged, latest = 0, None
        for rec in clips:
            tagged, when = self._read(str(rec.get("id")))
            if when and (latest is None or when > latest):
                latest = when
            if not tagged and rec.get("cached"):
                untagged += 1
        return {"untagged": untagged, "last_tagged": latest}


# -- alerts -----------------------------------------------------------

def alerts():
    """The alert service and the last alert. The notifications module
    keeps its own records and they may change shape, so anything missing
    is reported as not known."""
    out = {"enabled": None, "answers": None, "address": None, "last": None}
    try:
        from ..notifications import settings_store
        settings = settings_store.get_settings()
        if isinstance(settings.get("enabled"), bool):
            out["enabled"] = settings["enabled"]
        out["address"] = settings_store.ntfy_url(settings) or None
    except Exception as exc:  # noqa: BLE001 - see the docstring
        log.debug("alert settings not read: %s", exc)
    try:
        from ..notifications import ntfy
        got = asyncio.run(ntfy.reachable())
        got = got[0] if isinstance(got, tuple) else got
        out["answers"] = got if isinstance(got, bool) else None
    except Exception as exc:  # noqa: BLE001
        log.debug("alert service not checked: %s", exc)
    try:
        from ..notifications import state
        out["last"] = last_alert((state.load() or {}).get("events"))
    except Exception as exc:  # noqa: BLE001
        log.debug("last alert not read: %s", exc)
    return out


def last_alert(events):
    """The newest alert that was sent or could not be sent. Alerts held
    back on purpose (quiet hours, switched off) are not failures."""
    found = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        reason = str(event.get("suppress_reason") or "")
        people = event.get("people")
        results = [p.get("status") for p in people.values() if isinstance(p, dict)] \
            if isinstance(people, dict) else []
        sent = event.get("notified") is True or "sent" in results
        if not sent and "failed" in results:
            reason = "failed"
        if sent or "fail" in reason:
            when = facts.seconds(event.get("recorded_at") or event.get("time"))
            found.append({"title": str(event.get("title") or "An alert")[:120],
                          "at": facts.iso(when), "sent": sent, "_t": when or 0})
    if not found:
        return None
    newest = max(found, key=lambda e: e["_t"])
    newest.pop("_t")
    return newest


# -- certificate ------------------------------------------------------

_cert = {"mtime": None, "ends": None}


def certificate_ends():
    """When the https certificate runs out (unix time). None when https
    is off, there is no certificate, or it can't be read."""
    if os.environ.get("TLS_ENABLED", "1") == "0":
        return None
    pem = tls.cert_dir(config.DATA_DIR) / "server.pem"
    try:
        mtime = pem.stat().st_mtime_ns
    except OSError:
        return None
    if _cert["mtime"] != mtime:
        _cert.update(mtime=mtime, ends=tls.cert_ends(pem))
    return _cert["ends"]


def certificate_renewal():
    """How its renewal is going (tls.status). None when https is off."""
    if os.environ.get("TLS_ENABLED", "1") == "0":
        return None
    return tls.status(config.DATA_DIR)

