"""What one person wants from one camera.

A camera follows the person's usual choice unless they gave it one of its
own. Two extra rules can add to that: packages on chosen cameras, and a
person seen between set hours.
"""

from datetime import datetime

from . import settings_store


def _key(camera) -> str:
    return str(camera or "").strip().lower()


def _listed(camera, names) -> bool:
    return _key(camera) in {_key(n) for n in names}


def choice(mine: dict, camera) -> tuple[str, list[str]]:
    """("any" or "chosen", the subjects for "chosen")."""
    own = next((c for name, c in mine["camera_subjects"].items()
                if _key(name) == _key(camera)), mine)
    subjects = list(own["subjects"])
    if _listed(camera, mine["package_cameras"]) and "package" not in subjects:
        subjects.append("package")
    return own["about"], subjects


def odd_hours(mine: dict, camera, at: datetime | None) -> bool:
    """Whether a person on this camera at this time is worth an alert of
    its own. The hours are local, so they hold when the clocks change."""
    rule = mine["unusual"]["person"]
    return bool(rule["enabled"] and at is not None
                and _listed(camera, rule["cameras"])
                and settings_store.in_quiet_hours(
                    {**rule, "enabled": True},
                    at.astimezone().replace(tzinfo=None)))
