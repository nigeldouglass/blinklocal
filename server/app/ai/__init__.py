"""AI tagging module.

Self-contained: add one line to main.py to wire it in.
Config lives in data/ai/ (settings.json, api_keys.env); clip results are
kept in data/ai/metadata/<clip id>.json. Raw API keys are never stored
in settings.json: models carry an api_key_env_ref that points at an
environment variable (or a line in data/ai/api_keys.env).
"""

try:
    from .router import router, set_clip_store
except ImportError:  # fastapi not installed: store/service still usable
    router = None
    set_clip_store = None

__all__ = ["router", "set_clip_store"]