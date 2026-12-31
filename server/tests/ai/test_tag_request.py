"""A tagging request names a clip. It can't point the server at a file."""
import importlib
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="tag-request-test-"))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.ai import service

ai_router = importlib.import_module("app.ai.router")


class TagRequestTests(unittest.TestCase):
    def test_file_paths_in_the_request_are_ignored(self):
        app = FastAPI()
        app.include_router(ai_router.router)
        client = TestClient(app)
        sent = {"clip_path": "http://192.0.2.1/x.mp4", "thumbnail_path": "/etc/hosts"}
        for action in ("tag", "refresh"):
            with self.subTest(action), \
                    mock.patch.dict(os.environ, AI_MOCK="1"), \
                    mock.patch.object(service, "tag_clip", return_value={}) as tag:
                self.assertEqual(client.post(f"/api/ai/{action}/7", json=sent).status_code, 200)
                clip, picture = tag.call_args.args[:2]
                self.assertNotIn("clip_path", clip)
                self.assertIsNone(picture)


if __name__ == "__main__":
    unittest.main()
