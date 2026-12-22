"""Files the server fetches from links and curl commands."""
import asyncio
import base64
import os
import tempfile
import unittest

import httpx

from app import crypto, db
from app.storage import Storage, StorageError
from app.transport.local import LocalTransport
from app import urlimport
from app.urlimport import PasteError, UrlImports, parse_curl, parse_paste

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only
CHUNK = 1024


class PasteTest(unittest.TestCase):
    def test_bare_links(self):
        sources, skipped = parse_paste(
            "https://a.example/one.zip\n\n  see http://b.example/two.mp4, and https://c.example/x?y=1).\nnothing here")
        self.assertEqual([s.url for s in sources],
                         ["https://a.example/one.zip", "http://b.example/two.mp4", "https://c.example/x?y=1"])
        self.assertTrue(all(s.method == "GET" and not s.headers for s in sources))
        self.assertEqual(len(skipped), 1)

    def test_chrome_bash(self):
        text = (
            "curl 'https://files.example/get?id=7' \\\n"
            "  -H 'accept: */*' \\\n"
            "  -H 'accept-encoding: gzip, br' \\\n"
            "  -b 'session=abc; other=1' \\\n"
            "  -H $'x-note: it\\'s fine' \\\n"
            "  -A 'Mozilla/5.0' \\\n"
            "  --compressed\n"
        )
        [src], skipped = parse_paste(text)
        self.assertEqual(skipped, [])
        self.assertEqual(src.url, "https://files.example/get?id=7")
        self.assertEqual(src.method, "GET")
        self.assertEqual(src.headers, [("accept", "*/*"), ("Cookie", "session=abc; other=1"),
                                       ("x-note", "it's fine"), ("User-Agent", "Mozilla/5.0")])

    def test_chrome_cmd(self):
        src = parse_curl('curl ^"https://x.example/a b.bin^" ^\n  -H ^"cookie: k=v^"'.replace(" ^\n", " "))
        self.assertEqual(src.url, "https://x.example/a b.bin")
        self.assertEqual(src.headers, [("cookie", "k=v")])

    def test_several_commands(self):
        text = "curl https://a.example/1 ;\ncurl 'https://a.example/2' -sSL -o out.bin\nhttps://a.example/3"
        sources, _ = parse_paste(text)
        self.assertEqual([s.url for s in sources], ["https://a.example/1", "https://a.example/2", "https://a.example/3"])

    def test_options(self):
        src = parse_curl("curl -u me:pw -k -XPUT --data-raw 'a=1' -d b=2 example.com/up")
        self.assertEqual(src.url, "http://example.com/up")
        self.assertEqual(src.method, "PUT")
        self.assertEqual(src.body, b"a=1&b=2")
        self.assertFalse(src.verify)
        self.assertIn(("Authorization", "Basic " + base64.b64encode(b"me:pw").decode()), src.headers)
        self.assertEqual(parse_curl("curl -d x=1 https://e.example/p").method, "POST")
        self.assertEqual(parse_curl("curl -G -d x=1 https://e.example/p?a=2").url, "https://e.example/p?a=2&x=1")
        self.assertEqual(parse_curl("curl -H'Authorization: Bearer t' https://e.example").headers,
                         [("Authorization", "Bearer t")])

    def test_refused(self):
        for bad in ("curl -F f=@x.png https://e.example", "curl -d @body.json https://e.example",
                    "curl ftp://e.example/f", "curl -s"):
            with self.assertRaises(PasteError, msg=bad):
                parse_curl(bad)
        _, skipped = parse_paste("curl -F a=b https://e.example\n")
        self.assertEqual(len(skipped), 1)


class Site:
    """A fake website: `files` by path. Can drop the connection partway,
    ignore ranges, or leave out the length."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files
        self.ranges = True
        self.length = True
        self.cut_after: int | None = None   # bytes the next response sends before dropping
        self.requests: list[httpx.Request] = []
        self.status: int | None = None
        self.expires_after: int | None = None   # requests answered before every link but /new/... gets 403

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status:
            return httpx.Response(self.status)
        if (self.expires_after is not None and len(self.requests) > self.expires_after
                and not request.url.path.startswith("/new/")):
            return httpx.Response(403)
        path = request.url.path
        if path == "/old":
            return httpx.Response(302, headers={"Location": "/files/moved.bin"})
        data = self.files.get(path.removeprefix("/new"))
        if data is None:
            return httpx.Response(404)
        headers = {"Content-Type": "application/octet-stream"}
        if path.endswith("/cd"):
            headers["Content-Disposition"] = "attachment; filename*=UTF-8''r%C3%A9sum%C3%A9.pdf"
        status, body, start = 200, data, 0
        rng = request.headers.get("range")
        if rng and self.ranges:
            start = int(rng.removeprefix("bytes=").rstrip("-"))
            body = data[start:]
            status = 206
            headers["Content-Range"] = f"bytes {start}-{len(data) - 1}/{len(data)}"
        cut, self.cut_after = self.cut_after, None

        async def stream():
            sent = 0
            for i in range(0, len(body), 500):
                piece = body[i:i + 500]
                if cut is not None and sent + len(piece) > cut:
                    yield piece[:cut - sent]
                    raise httpx.ReadError("connection reset")
                sent += len(piece)
                yield piece
        if self.length:
            headers["Content-Length"] = str(len(body))
        return httpx.Response(status, headers=headers, stream=_Stream(stream()))


class _Stream(httpx.AsyncByteStream):
    def __init__(self, gen):
        self.gen = gen

    async def __aiter__(self):
        async for piece in self.gen:
            yield piece


class ImportTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Storage(db.connect(os.path.join(self.tmp.name, "a.db")),
                             LocalTransport(os.path.join(self.tmp.name, "blobs")), chunk_size=CHUNK)
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", "hunter2")
        self.data = os.urandom(5 * CHUNK + 300)
        self.site = Site({"/files/big.bin": self.data, "/files/moved.bin": b"moved", "/dl/cd": b"%PDF",
                          "/files/": b"index"})
        self.done = []
        self.imports = UrlImports(
            self.store, on_done=lambda d, e, path: self.done.append(e.name), retry_base=0.01,
            client=lambda verify: httpx.AsyncClient(transport=httpx.MockTransport(self.site.handler),
                                                    follow_redirects=True))

    async def asyncTearDown(self):
        await self.imports.stop()
        self.store.conn.close()
        self.tmp.cleanup()

    async def run_all(self, text: str, parent=None):
        sources, _ = parse_paste(text)
        jobs = self.imports.add(self.drive, "main", parent, sources)
        await asyncio.gather(*[j.task for j in jobs], return_exceptions=True)
        return [self.imports.describe(j) for j in jobs]

    async def read(self, node_id) -> bytes:
        return b"".join([c async for c in self.store.download(self.drive, node_id)])

    async def test_fetch_and_name(self):
        jobs = await self.run_all("https://s.example/files/big.bin\nhttps://s.example/old\n"
                                  "https://s.example/dl/cd\nhttps://s.example/files/")
        self.assertEqual([j["status"] for j in jobs], ["done"] * 4, jobs)
        self.assertEqual([j["name"] for j in jobs], ["big.bin", "moved.bin", "résumé.pdf", "files"])
        self.assertEqual(await self.read(jobs[0]["entry"]), self.data)
        self.assertEqual(jobs[0]["stored"], len(self.data))
        self.assertEqual(sorted(self.done), sorted(j["name"] for j in jobs))

    async def test_taken_name_gets_a_number(self):
        await self.run_all("https://s.example/files/moved.bin")
        [job] = await self.run_all("https://s.example/files/moved.bin")
        self.assertEqual(job["name"], "moved (2).bin")

    async def test_resumes_with_a_range(self):
        self.site.cut_after = 3 * CHUNK + 100
        [job] = await self.run_all("https://s.example/files/big.bin")
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(await self.read(job["entry"]), self.data)
        self.assertEqual(self.site.requests[1].headers["range"], f"bytes={3 * CHUNK}-")

    async def test_resumes_without_ranges(self):
        self.site.ranges = False
        self.site.cut_after = 2 * CHUNK + 10
        [job] = await self.run_all("https://s.example/files/big.bin")
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(await self.read(job["entry"]), self.data)

    async def test_unknown_length_starts_over(self):
        self.site.length = False
        self.site.cut_after = 2 * CHUNK
        [job] = await self.run_all("https://s.example/files/big.bin")
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(await self.read(job["entry"]), self.data)
        self.assertEqual(len(self.store.unfinished_uploads(self.drive)), 0)

    async def test_unknown_length_retries_a_telegram_failure(self):
        self.site.length = False
        transport, put = self.store.transport, self.store.transport.put
        calls = []

        async def flaky(blob):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("telegram is down")
            return await put(blob)
        transport.put = flaky
        [job] = await self.run_all("https://s.example/files/big.bin")
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(await self.read(job["entry"]), self.data)
        self.assertEqual(len(self.store.unfinished_uploads(self.drive)), 0)

    async def test_curl_headers_reach_the_site(self):
        await self.run_all("curl 'https://s.example/files/moved.bin' -H 'Cookie: s=1' -H 'Accept-Encoding: br'")
        r = self.site.requests[0]
        self.assertEqual(r.headers["cookie"], "s=1")
        self.assertEqual(r.headers["accept-encoding"], "identity")

    async def test_errors(self):
        [missing] = await self.run_all("https://s.example/nope")
        self.assertEqual(missing["status"], "error")
        self.assertIn("404", missing["error"])
        self.assertEqual(len(self.site.requests), 1)   # not worth trying again
        self.site.status = 503
        [busy] = await self.run_all("https://s.example/files/big.bin")
        self.assertEqual(busy["status"], "error")
        self.assertEqual(len(self.site.requests), 1 + 8)

    async def test_cancel_and_retry(self):
        self.site.cut_after = 2 * CHUNK + 10
        self.imports.retry_base = 30   # it stops to wait before trying again
        [src], _ = parse_paste("https://s.example/files/big.bin")
        [job] = self.imports.add(self.drive, "main", None, [src])
        for _ in range(200):
            if job.status == "retrying":
                break
            await asyncio.sleep(0.01)
        self.assertEqual(job.status, "retrying")
        self.assertTrue(self.imports.owns(job.upload_id))
        await self.imports.cancel(job.id)
        self.assertEqual(job.status, "cancelled")
        self.assertEqual(self.store.unfinished_uploads(self.drive), [])   # what was stored is let go

        self.imports.retry(job.id)
        await job.task
        self.assertEqual(job.status, "done")
        self.assertEqual(await self.read(job.entry_id), self.data)
        await self.imports.dismiss()
        self.assertEqual(self.imports.list(), [])


class DiskFirstTest(unittest.IsolatedAsyncioTestCase):
    """Big files download to the server's disk while they are stored."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Storage(db.connect(os.path.join(self.tmp.name, "a.db")),
                             LocalTransport(os.path.join(self.tmp.name, "blobs")), chunk_size=CHUNK)
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", "hunter2")
        self.data = os.urandom(8 * CHUNK + 300)
        self.site = Site({"/files/big.bin": self.data})
        self.spool = os.path.join(self.tmp.name, "spool")
        os.makedirs(self.spool)
        open(os.path.join(self.spool, "0123456789abcdef.part"), "w").close()   # left by a restart
        open(os.path.join(self.spool, "notes.txt"), "w").close()
        self.old_min = urlimport.DISK_MIN
        urlimport.DISK_MIN = 0
        self.imports = UrlImports(
            self.store, retry_base=0.01, spool_dir=self.spool,
            client=lambda verify: httpx.AsyncClient(transport=httpx.MockTransport(self.site.handler),
                                                    follow_redirects=True))

    async def asyncTearDown(self):
        urlimport.DISK_MIN = self.old_min
        await self.imports.stop()
        self.store.conn.close()
        self.tmp.cleanup()

    def add(self, url="https://s.example/files/big.bin", mode="auto"):
        [src], _ = parse_paste(url)
        [job] = self.imports.add(self.drive, "main", None, [src], mode)
        return job

    async def read(self, node_id) -> bytes:
        return b"".join([c async for c in self.store.download(self.drive, node_id)])

    async def until(self, check, what):
        for _ in range(500):
            if check():
                return
            await asyncio.sleep(0.01)
        self.fail(f"never {what}")

    async def test_goes_via_disk_and_cleans_up(self):
        self.assertEqual(os.listdir(self.spool), ["notes.txt"])
        told = []

        def on_done(drive, entry, path):   # told of it while all of it is still on disk
            with open(path, "rb") as f:
                told.append(f.read())
        self.imports.on_done = on_done
        job = self.add()
        await job.task
        self.assertEqual(told, [self.data])
        self.assertEqual(job.status, "done", job.error)
        self.assertEqual(job.using, "disk")
        self.assertIn("big", job.reason)
        self.assertEqual(await self.read(job.entry_id), self.data)
        self.assertEqual(os.listdir(self.spool), ["notes.txt"])

    async def test_small_or_unsized_files_stream(self):
        urlimport.DISK_MIN = len(self.data) + 1
        told = []
        self.imports.on_done = lambda d, e, path: told.append(path)
        job = self.add()
        await job.task
        self.assertEqual(told, [None])   # never on disk
        self.assertEqual((job.using, job.reason), ("stream", "It's small, so it goes straight to Telegram."))
        urlimport.DISK_MIN = 0
        self.site.length = False
        job = self.add()
        await job.task
        self.assertEqual(job.using, "stream")
        self.assertIn("didn't say how big", job.reason)

    async def test_unsized_file_via_disk_when_asked(self):
        self.site.length = False
        self.site.cut_after = 3 * CHUNK + 5
        job = self.add(mode="disk")
        await job.task
        self.assertEqual((job.status, job.using), ("done", "disk"), job.error)
        self.assertEqual(await self.read(job.entry_id), self.data)

    async def test_resumes_from_what_is_on_disk(self):
        self.site.cut_after = 5 * CHUNK + 100
        job = self.add()
        await job.task
        self.assertEqual(job.status, "done", job.error)
        self.assertEqual(await self.read(job.entry_id), self.data)
        # Asked from what the disk had, which is ahead of what was stored.
        self.assertEqual(self.site.requests[1].headers["range"], f"bytes={5 * CHUNK + 100}-")

    async def test_expired_link_goes_on_with_a_new_one(self):
        self.site.cut_after = 4 * CHUNK + 10
        self.site.expires_after = 1
        job = self.add()
        await job.task
        self.assertEqual(job.status, "error")
        self.assertIn("403", job.error)
        described = self.imports.describe(job)
        self.assertEqual(described["on_disk"], 4 * CHUNK + 10)
        self.assertEqual(described["stored"], 4 * CHUNK)   # all it could from disk

        self.imports.relink(job.id, parse_paste("curl 'https://s.example/new/files/big.bin'")[0][0])
        await job.task
        self.assertEqual(job.status, "done", job.error)
        self.assertEqual(await self.read(job.entry_id), self.data)
        self.assertEqual(self.site.requests[-1].url.path, "/new/files/big.bin")
        self.assertEqual(self.site.requests[-1].headers["range"], f"bytes={4 * CHUNK + 10}-")

    async def test_telegram_trouble_after_the_link_died(self):
        real_put = self.store.transport.put
        failures = []

        async def flaky(blob):
            if len(failures) < 3 and self.site.requests:
                failures.append(1)
                await asyncio.sleep(0.05)   # long enough for the whole download to land on disk
                raise RuntimeError("telegram is down")
            return await real_put(blob)
        self.store.transport.put = flaky
        self.site.expires_after = 1
        job = self.add()
        await job.task
        self.assertEqual(job.status, "done", job.error)
        self.assertEqual(len(failures), 3)
        self.assertEqual(len(self.site.requests), 1)   # never needed the link again
        self.assertEqual(await self.read(job.entry_id), self.data)

    async def test_changing_mode_while_it_waits(self):
        self.imports.retry_base = 30
        self.site.cut_after = 2 * CHUNK + 10
        job = self.add(mode="stream")
        await self.until(lambda: job.status == "retrying", "retried")
        self.assertEqual(job.using, "stream")
        self.imports.set_mode(job.id, "disk")   # goes at once, not after the wait
        await asyncio.wait_for(job.task, 5)
        self.assertEqual((job.status, job.using), ("done", "disk"), job.error)
        self.assertEqual(job.reason, "You chose to download it to disk first.")
        self.assertEqual(await self.read(job.entry_id), self.data)
        self.assertEqual(self.site.requests[1].headers["range"], f"bytes={2 * CHUNK}-")   # from what was stored
        with self.assertRaises(StorageError):
            self.imports.set_mode(job.id, "stream")


if __name__ == "__main__":
    unittest.main()
