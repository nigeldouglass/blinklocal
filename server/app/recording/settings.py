"""Environment settings for the recording module.

Read through functions (not module constants) so tests can set the
environment before calling. Everything has a working default; no new
env var is required to run.

  RECORDING_SETTINGS_FILE   the shared settings file (default
                            DATA_DIR/settings.json); this module owns
                            only the "recording" top-level key
  RECORDING_STATE_FILE      runtime state: eviction list, last cleanup
                            (default DATA_DIR/recording/state.json)
  RECORDING_POLL_SECONDS    scheduler pass interval (default 60)
  RECORDING_REFRESH_SECONDS minimum gap between manifest refreshes the
                            scheduler triggers (default 300)
"""

import os

from .. import config


def settings_file():
    return os.environ.get(
        "RECORDING_SETTINGS_FILE",
        os.path.join(config.DATA_DIR, "settings.json"),
    )


def state_file():
    return os.environ.get(
        "RECORDING_STATE_FILE",
        os.path.join(config.DATA_DIR, "recording", "state.json"),
    )


def poll_seconds():
    return _int_env("RECORDING_POLL_SECONDS", 60)


def refresh_seconds():
    return _int_env("RECORDING_REFRESH_SECONDS", 300)


def _int_env(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default