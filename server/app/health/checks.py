"""What counts as a problem, and the words for it.

checks(facts) gives one entry per thing looked at: bad is True, False or
None (not known). The page's overall line, the notes on Home and the
alerts all come from this one list, so they can't disagree.

Entries with open_after can also become alerts: the problem must last
that many seconds first, and must have been over for close_after seconds
before it is called over.
"""

import datetime

MIN = 60
HOUR = 3600
DAY = 86400
GB = 1024 ** 3

# The app refreshes from Blink every 5 minutes and looks for clips every
# minute, so a quarter of an hour of silence is several missed answers.
BLINK_QUIET = 15 * MIN
DRIVE_QUIET = 30 * MIN
DRIVE_NEARLY_PCT = 90
DISK_LOW_BYTES = 10 * GB
DISK_LOW_SHARE = 0.10          # of a small disk
CERT_DAYS = 30             # it renews itself at tls.RENEW_DAYS, 60
AUTHORITY_DAYS = 180


def clock(when):
    t = datetime.datetime.fromtimestamp(when)
    text = f"{t.hour % 12 or 12}:{t.minute:02d} {'PM' if t.hour >= 12 else 'AM'}"
    if t.date() == datetime.date.today():
        return text
    return f"{text} on {day(when)}"


def day(when):
    t = datetime.datetime.fromtimestamp(when)
    return f"{t.day} {t:%b %y}"


def size(num):
    return f"{num / GB:.0f} GB" if num >= 10 * GB else f"{num / GB:.1f} GB"


def _check(key, bad, name, title="", message="", over="", link=None,
           open_after=None, close_after=10 * MIN, since=None):
    return {"key": key, "kind": key.split(":")[0], "bad": bad, "name": name,
            "title": title, "message": message, "over": over, "link": link,
            "open_after": open_after, "close_after": close_after, "since": since}


def checks(facts, now, open_keys=()):
    out = []
    blink = facts["blink"]
    heard = blink["last_heard"]
    quiet = heard is not None and now - heard > BLINK_QUIET
    signed_in = blink["signed_in"]

    # -- Blink
    if not signed_in:
        code = blink["state"] == "needs_otp"
        out.append(_check(
            "blink", True, "Blink", "Not signed in to Blink",
            ("Blink wants a code. " if code else "")
            + "The cameras can't be reached until this app is signed in to Blink again.",
            "Signed in to Blink again", "blink", 45 * MIN, 5 * MIN))
    else:
        out.append(_check(
            "blink", None if heard is None else quiet, "Blink",
            "Nothing heard from Blink",
            f"The last answer was at {clock(heard)}. New clips and alerts can't "
            "arrive until it answers." if quiet else "",
            "Blink is answering again", "blink", 45 * MIN, 5 * MIN,
            heard if quiet else None))
    # What blinkpy last saw says nothing about now once Blink goes quiet.
    current = signed_in and heard is not None and not quiet

    offline_syncs = set()
    for sync in blink["syncs"]:
        up = sync["online"] if current else None
        if up is False:
            offline_syncs.add(sync["id"])
        out.append(_check(
            "sync:" + sync["id"], None if up is None else not up, "the sync module",
            "The sync module is offline",
            "Check that it has power and that your Wi-Fi is working. No camera can save clips until it is back.",
            "The sync module is back online", None, 30 * MIN))
        out += _drive(sync, up, now, facts, blink["last_heard"], open_keys)

    for cam in blink["cameras"]:
        up = cam["online"] if current else None
        if cam["sync_id"] in offline_syncs:
            up = None               # one cause, one alert
        name = cam["name"]
        out.append(_check(
            "camera:" + cam["id"], None if up is None else not up, name,
            f"The {name} camera is offline",
            "Check it is near the sync module and has working batteries.",
            f"The {name} camera is back online", None, HOUR, 15 * MIN))
        if cam["battery_low"]:
            out.append(_check("battery:" + cam["id"], True, name + " battery",
                              f"Change the {name} batteries",
                              "Blink says the battery is low."))
        elif cam["falling"]:
            f = cam["falling"]
            out.append(_check(
                "falling:" + cam["id"], True, name + " battery",
                f"The {name} battery is falling",
                f"It went from {f['from']:.2f} V to {f['to']:.2f} V in {f['days']} days, "
                "faster than normal, and colder weather doesn't explain it. Have new batteries ready."))

    # -- this server
    disk = facts["disk"]
    if disk["free"] is None:
        out.append(_check("disk", None, "disk space"))
    else:
        limit = min(DISK_LOW_BYTES, (disk["total"] or 0) * DISK_LOW_SHARE)
        if "disk" in open_keys:
            limit *= 1.2            # don't flicker around the limit
        out.append(_check(
            "disk", disk["free"] < limit, "disk space",
            "The server's disk is nearly full",
            f"{size(disk['free'])} is left. New clips can't be copied once it is full.",
            "The server's disk has space again", "saving", 10 * MIN, 30 * MIN))
    if facts["library"]["failed_recently"]:
        n = facts["library"]["failed_recently"]
        out.append(_check(
            "downloads", True, "downloads",
            f"{n} clip{'' if n == 1 else 's'} could not be copied",
            "This is from the last 2 days. Open the clip in the library to try again."))
    out += _certificate(facts["certificate_ends"], facts.get("certificate") or {}, now)

    # -- AI and alerts
    ai = facts["ai"]
    if ai["use"] == "home":
        out.append(_check(
            "ai", None if ai["answers"] is None else not ai["answers"], "the AI server",
            "The AI server is not answering",
            "New clips get no tags or summaries until it is back. Check that it is switched on.",
            "The AI server is answering again", "server",
            2 * HOUR if ai["auto"] else None))
    alerts = facts["alerts"]
    if alerts["enabled"] is not False:
        out.append(_check(
            "alerts", None if alerts["answers"] is None else not alerts["answers"],
            "the alert service", "Alerts can't be sent",
            "The alert service (ntfy) is not answering.", "", "phones"))
        last = alerts["last"]
        if alerts["answers"] and last and not last["sent"]:
            out.append(_check("lastalert", True, "the last alert",
                              "The last alert could not be sent",
                              f"It was \"{last['title']}\". Send a test alert to check.",
                              "", "phones"))
    return out


def _certificate(ends, renewal, now):
    """The secure address. Its certificate renews itself (tls.py), so each
    of these means that something stopped it."""
    why, authority = renewal.get("error"), renewal.get("authority_ends")
    out = []
    if ends is None:
        if why:
            out.append(_check("certificate", True, "the certificate",
                              "The secure address is not working", why,
                              "The secure address is working again", None, 10 * MIN))
    else:
        gone = ends <= now
        # An authority near its end is the reason, and has its own problem.
        held = authority is not None and authority - now < AUTHORITY_DAYS * DAY
        out.append(_check(
            "certificate", ends - now < CERT_DAYS * DAY and not (held and not why),
            "the certificate",
            "The secure address has expired" if gone
            else "The secure address is about to expire",
            f"Its certificate {'ran' if gone else 'runs'} out on {day(ends)}. After that, "
            "phones warn about the address and sharing clips stops working. "
            "It should have renewed by itself. "
            + (why or "Restart the app to try again."),
            "The secure address has a new certificate", None, 10 * MIN))
    if renewal.get("restart"):
        out.append(_check("certrestart", True, "the certificate",
                          "Restart the app to finish renewing the secure address",
                          "It has a new certificate, but is still using the old one. "
                          "Phones don't need to do anything.",
                          "The secure address is using its new certificate", None, 10 * MIN))
    if authority is not None:
        gone = authority <= now
        out.append(_check(
            "authority", authority - now < AUTHORITY_DAYS * DAY, "the certificate authority",
            f"Phones must trust a new certificate {'now' if gone else 'before ' + day(authority)}",
            f"The certificate authority they trust {'ran' if gone else 'runs'} out on "
            f"{day(authority)}, and the app never replaces it by itself. When you have "
            "everyone's phones to hand, move the data/certs folder somewhere else and "
            "restart the app, which makes a new one. Then install the new certificate on "
            "each phone, from Settings, Phone set-up.",
            "The secure address has a new certificate authority", "phones", 10 * MIN))
    return out


def _drive(sync, sync_up, now, facts, heard, open_keys=()):
    drive, key = sync["drive"], sync["id"]
    if drive.get("ejected_at"):
        # Taken out on purpose, so nothing is wrong. If it was full, it
        # isn't known to have space, so that problem stays open.
        return [_check("drive:" + key, None, "the USB drive")] \
            if "drive:" + key in open_keys else []
    if drive["enabled"] is False:
        return []                   # clips go to Blink's cloud instead
    if drive["active"] is False:
        return [_check("nodrive:" + key, True if sync_up else None, "the USB drive",
                       "The USB drive is not working",
                       "Check it is plugged in to the sync module.")]
    out = []
    full = drive["full"] if sync_up else None
    if drive["used_pct"] is not None or drive["full"] is not None:
        out.append(_check(
            "drive:" + key, full, "the USB drive", "The USB drive is full",
            "New clips can't be saved. Make space with the Blink app.",
            "The USB drive has space again", None, 10 * MIN, 30 * MIN))
        if not drive["full"] and (drive["used_pct"] or 0) >= DRIVE_NEARLY_PCT:
            out.append(_check(
                "drivenearly:" + key, True, "the USB drive",
                "The USB drive is nearly full",
                f"{drive['used_pct']}% is used. Make space with the Blink app."))
    checked = facts["last_check"]
    if sync_up and checked is not None and heard and heard - checked > DRIVE_QUIET:
        out.append(_check(
            "driveread:" + key, True, "the USB drive",
            "The USB drive has stopped answering",
            f"The app last read its list of clips at {clock(checked)}. It keeps trying."))
    return out
