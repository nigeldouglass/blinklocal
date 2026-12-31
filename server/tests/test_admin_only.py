"""Shared settings can be changed by an admin only."""

import os
import tempfile
import unittest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="admin-test-"))

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.account import auth
from app.ai import router as ai
from app.camthumbs.router import create_router as camthumbs
from app.clips.router import create_router as clips
from app.notifications import api as notifications
from app.recording.router import create_router as recording

ADMIN_ONLY = (
    ("put", "/api/notifications/settings"),
    ("put", "/api/cameras/thumbnails/settings"),
    ("post", "/api/cameras/thumbnails/run-all"),
    ("put", "/api/clips/settings"), ("post", "/api/clips/thumbnails/regenerate"),
    ("put", "/api/recording/settings"), ("post", "/api/recording/cache/cleanup"),
    ("post", "/api/recording/run"),
    ("put", "/api/ai/settings"), ("post", "/api/ai/models"),
    ("patch", "/api/ai/models/a/b"), ("delete", "/api/ai/models/a/b"),
)


class AdminOnlyTests(unittest.TestCase):
    def test_everyone_else_is_refused(self):
        app = FastAPI()
        for r in (ai.router if hasattr(ai, "router") else ai, camthumbs(None),
                  clips(), notifications.router, recording()):
            app.include_router(r)

        def refuse():
            raise HTTPException(status_code=403, detail="Admin access required.")

        app.dependency_overrides[auth.require_admin] = refuse
        client = TestClient(app)
        for method, path in ADMIN_ONLY:
            kw = {} if method == "delete" else {"json": {"name": "x"}}
            self.assertEqual(getattr(client, method)(path, **kw).status_code,
                             403, path)


if __name__ == "__main__":
    unittest.main()
