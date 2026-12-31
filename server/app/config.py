"""Settings from the environment.

Everything here comes from .env (see .env.example). The data directory
holds the cached Blink tokens and the clips.
"""

import os

DATA_DIR = os.environ.get("DATA_DIR", "/data")
TOKEN_FILE = os.path.join(DATA_DIR, "blink_tokens.json")

BLINK_EMAIL = os.environ.get("BLINK_EMAIL", "")
BLINK_PASSWORD = os.environ.get("BLINK_PASSWORD", "")

# The AI detection device on the LAN.
AI_API_KEY = os.environ.get("AI_API_KEY", "")