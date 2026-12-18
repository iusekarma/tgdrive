"""The database connection is shared and isn't safe to use from two threads
at once, so nothing that touches it may run in FastAPI's worker threads."""
import asyncio
import collections
import inspect
import os
import tempfile
import unittest

import httpx
from fastapi.routing import APIRoute

from app.config import Config
from app.music.subsonic import router as subsonic_router
from app.server import create_app, router
from app.webdav import router as webdav_router


def _calls(dependant):
    for dep in dependant.dependencies:
        yield dep.call
        yield from _calls(dep)


class ThreadsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(Config(
            db_path=os.path.join(self.tmp.name, "db", "t.db"), transport="local",
            bot_token=None, chat_id=None, local_dir=os.path.join(self.tmp.name, "blobs"),
            backup_passphrase=None, chunk_size=1024, backup_debounce=0.05,
        ))

    def tearDown(self):
        self.tmp.cleanup()

    def test_routes_and_dependencies_are_async(self):
        routes = [r for rt in (router, webdav_router, subsonic_router) for r in rt.routes if isinstance(r, APIRoute)]
        self.assertGreater(len(routes), 100)
        sync = sorted({f"{r.path}: {getattr(call, '__name__', call)}"
                       for r in routes for call in [r.endpoint, *_calls(r.dependant)]
                       if not inspect.iscoroutinefunction(call)})
        self.assertEqual(sync, [], "these run in worker threads; make them async")

    def test_first_requests_at_once(self):
        """A fresh session's first requests, all at once, as a page load sends them."""
        paths = ["/drives", "/snapshot", "/drives/main/nodes", "/drives/main/gallery", "/drives/main/albums",
                 "/drives/main/gallery/folders", "/drives/main/gallery/dates", "/drives/main/starred",
                 "/drives/main/trash", "/drives/main/gallery/hidden"]

        async def run() -> collections.Counter:
            bad: collections.Counter = collections.Counter()
            async with self.app.router.lifespan_context(self.app):
                transport = httpx.ASGITransport(app=self.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://t/api") as c:
                    self.assertEqual((await c.post("/vault/setup", json={"password": "master-pw"})).status_code, 201)
                    await c.post("/drives", json={"name": "main"})
                    for name in ("a.jpg", "b.png"):
                        await c.put("/drives/main/files", params={"filename": name}, content=b"x")
                for _ in range(30):
                    async with httpx.AsyncClient(transport=transport, base_url="http://t/api") as c:
                        await c.post("/vault/unlock", json={"password": "master-pw"})
                        for p, r in zip(paths, await asyncio.gather(*(c.get(p) for p in paths))):
                            if r.status_code >= 400:
                                bad[(p, r.status_code, r.text[:60])] += 1
            return bad

        self.assertEqual(asyncio.run(run()), collections.Counter())
