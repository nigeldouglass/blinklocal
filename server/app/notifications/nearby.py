"""One alert for movement on several cameras within WINDOW_SECONDS.

The first alert goes at once. A camera that follows joins it: phones that
can replace a notification get the same alert again, quietly, with the
new camera's name in it, and the others get nothing more. Something more
important than the first alert is not held back; it starts a new group.

The latest group for each person is kept in the state file:

    id        the first event's id, which names the notification
    time      when the first clip was recorded
    rank      how important the first alert was (subjects.RANK)
    sent      whether it is known to have arrived. A camera only joins an
              alert that did, so nothing is lost if the first one failed
              or the server stopped halfway.
    items     [{label, camera, time}] in the order they are named
    clip_id   the first clip, for the picture and the link
"""

from . import channels

WINDOW_SECONDS = 120
MAX_NAMED = 3


def new(event: dict, verdict: dict) -> dict:
    return {"id": event["id"], "time": event["time"], "rank": verdict["rank"],
            "sent": False, "clip_id": event.get("clip_id"),
            "camera": event["camera"], "camera_id": event.get("camera_id"),
            "clip_time": event.get("clip_time"), "items": [item(event, verdict)]}


def item(event: dict, verdict: dict) -> dict:
    seen = verdict["seen"]
    return {"label": seen["label"] if seen else "Motion",
            "camera": event["camera"], "time": event["time"]}


def fits(group, event: dict, rank: int, when) -> bool:
    """Whether this event belongs with the group. when() reads a time."""
    if not isinstance(group, dict) or rank > group.get("rank", 0):
        return False
    first, this = when(group.get("time")), when(event["time"])
    return bool(first and this
                and abs((this - first).total_seconds()) <= WINDOW_SECONDS)


def replacing(user: dict, settings: dict) -> list:
    """The person's channels on which a second alert takes the place of
    the first."""
    return [c for c in channels.for_person(user, settings)
            if c.replaces is not None and c.replaces(user)]


def _names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else \
        ", ".join(names[:-1]) + " and " + names[-1]


def title(group: dict) -> str:
    seen = list(dict.fromkeys((i["label"], i["camera"]) for i in group["items"]))
    cameras = list(dict.fromkeys(c for _label, c in seen))
    if len({label for label, _c in seen}) == 1 and len(cameras) <= MAX_NAMED:
        return f"{seen[0][0]} at {_names(cameras)}"
    if len(seen) <= MAX_NAMED:
        first, *rest = (f"{label} at {camera}" for label, camera in seen)
        return ", ".join([first] + [r[:1].lower() + r[1:] for r in rest])
    return f"Movement at {len(cameras)} cameras"


def message(group: dict, clock, when) -> str:
    return "\n".join(f"{i['label']} at {i['camera']}, {clock(when(i['time']))}"
                     for i in group["items"])
