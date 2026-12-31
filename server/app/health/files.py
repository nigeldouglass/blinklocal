"""Small private files under DATA_DIR/health."""

import json
import logging
import os
import tempfile

from .. import config

log = logging.getLogger("blink_app.health")


def folder():
    return os.path.join(config.DATA_DIR, "health")


def path(name):
    return os.path.join(folder(), name)


def write(name, text):
    """Replace a file in one step. mkstemp makes it 0600."""
    os.makedirs(folder(), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder(), prefix="." + name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path(name))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def keep_damaged(name):
    """Put a damaged file aside, so writing a new one loses nothing."""
    try:
        os.replace(path(name), path(name) + ".damaged")
        log.error("%s was damaged; kept as %s.damaged", name, name)
    except OSError:
        pass


def read_json(name):
    """The dict in a file; empty when it is missing or damaged."""
    try:
        with open(path(name), encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except FileNotFoundError:
        return {}
    except OSError as exc:
        log.warning("%s could not be read: %s", name, exc)
        return {}
    except ValueError:
        pass
    keep_damaged(name)
    return {}
