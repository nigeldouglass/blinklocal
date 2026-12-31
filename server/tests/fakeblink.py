"""For tests: Blink's side of blinkpy's requests.

The real blinkpy classes run against this, so the tests see exactly what
blinkpy hands back. Nothing leaves the process.
"""

import json
from unittest import mock

from blinkpy.blinkpy import Blink
from blinkpy.camera import BlinkCamera
from blinkpy.sync_module import BlinkSyncModule

BUSY = {"message": "System is busy, please wait", "code": 307}


class Response:
    """Like the aiohttp response blinkpy passes on."""

    def __init__(self, body, status=200):
        self.body, self.status, self.headers = body, status, {}

    async def json(self):
        if self.body is None:
            raise ValueError("no JSON")
        return json.loads(json.dumps(self.body))


class Server:
    """answers maps the end of an address to an answer, a list of answers
    to give in turn (the last one repeats), or a function of the data."""

    def __init__(self):
        self.answers, self.asked = {}, []
        self.home = {"sync_modules": [{
            "id": 7, "name": "Home", "status": "online",
            "local_storage_enabled": True, "local_storage_compatible": True,
            "local_storage_status": "active"}],
            "cameras": [], "owls": [], "doorbells": []}
        self.answers["/homescreen"] = lambda _: json.loads(json.dumps(self.home))

    def sent(self, end):
        return [data for method, url, data in self.asked
                if method == "post" and url.endswith(end)]

    async def _answer(self, method, url, data, as_json):
        self.asked.append((method, url, json.loads(data) if data else None))
        for end, answer in sorted(self.answers.items(), key=lambda a: -len(a[0])):
            if url.endswith(end):
                break
        else:
            raise AssertionError(f"not expected: {method} {url}")
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(json.loads(data) if data else None)
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            return None
        if as_json:
            return answer.body if isinstance(answer, Response) else answer
        return answer if isinstance(answer, Response) else Response(answer)

    async def get(self, blink, url, stream=False, json=True, **_):
        return await self._answer("get", url, None, json)

    async def post(self, blink, url, is_retry=False, data=None, json=True, **_):
        return await self._answer("post", url, data, json)


async def _no_wait(_seconds):
    return None


def install(test):
    """Start a server for one test, with the waiting taken out."""
    from app import blinkask
    server = Server()
    for patch in (mock.patch("blinkpy.api.http_get", server.get),
                  mock.patch("blinkpy.api.http_post", server.post),
                  mock.patch("blinkpy.api.sleep", _no_wait),
                  mock.patch("blinkpy.sync_module.backoff_seconds",
                             lambda **_: 0),
                  mock.patch("blinkpy.helpers.util.sleep", _no_wait),
                  mock.patch.object(blinkask, "BUSY_WAITS", (0, 0, 0))):
        patch.start()
        test.addCleanup(patch.stop)
    return server


def account(server, cameras=(("Porch ", 1, "catalina"),)):
    """A signed-in blinkpy with one sync module and these cameras."""
    blink = Blink.__new__(Blink)
    blink.no_owls = False
    blink.auth = mock.Mock(header={}, account_id=9)
    blink.urls = mock.Mock(base_url="https://blink.invalid")
    blink.homescreen = json.loads(json.dumps(server.home))
    blink.last_refresh, blink.motion_interval = 1_798_700_000, 1
    sync = BlinkSyncModule(blink, "Home", 77, [])
    sync.sync_id = 7
    sync._local_storage.update(enabled=True, compatible=True, status=True)
    blink.sync = {"Home": sync}
    blink.cameras = {}
    for name, camera_id, model in cameras:
        cam = BlinkCamera(sync)
        cam.name, cam.camera_id, cam.network_id = name, str(camera_id), 77
        cam.product_type = model
        blink.cameras[name] = sync.cameras[name] = cam
        sync._names_table[name.strip()] = name
    return blink
