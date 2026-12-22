"""Torrents the server downloads with aria2c and stores."""
import asyncio
import hashlib
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, HTTPServer

from app import crypto, db
from app.storage import Storage
from app.torrents import Aria2, TorrentError, Torrents, find_magnets, magnet_name
from app.transport.local import LocalTransport

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only
CHUNK = 1024


def bencode(v) -> bytes:
    if isinstance(v, int):
        return b"i%de" % v
    if isinstance(v, str):
        v = v.encode()
    if isinstance(v, bytes):
        return b"%d:%s" % (len(v), v)
    if isinstance(v, list):
        return b"l" + b"".join(bencode(x) for x in v) + b"e"
    return b"d" + b"".join(bencode(k) + bencode(v[k]) for k in sorted(v)) + b"e"


def make_torrent(root: str, name: str, files: dict[str, bytes], announce: str, piece: int = 16384) -> bytes:
    """Writes `files` under root/name and returns a .torrent for them."""
    blob = b""
    entries = []
    for rel, data in files.items():
        path = os.path.join(root, name, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        blob += data
        entries.append({"length": len(data), "path": rel.split("/")})
    pieces = b"".join(hashlib.sha1(blob[i:i + piece]).digest() for i in range(0, len(blob), piece))
    info = {"name": name, "piece length": piece, "pieces": pieces, "files": entries}
    return bencode({"announce": announce, "info": info})


class MagnetTest(unittest.TestCase):
    def test_find_and_name(self):
        text = "magnet:?xt=urn:btih:ABCDEF&dn=Some+Show&tr=udp://t\nhttps://e.example/x"
        found, rest = find_magnets(text)
        self.assertEqual(found, ["magnet:?xt=urn:btih:ABCDEF&dn=Some+Show&tr=udp://t"])
        self.assertEqual(rest.strip(), "https://e.example/x")
        self.assertEqual(magnet_name(found[0]), "Some Show")
        self.assertEqual(magnet_name("magnet:?xt=urn:btih:0123abcd"), "0123abcd")


class FakeAria2:
    """Answers as aria2 does for a magnet: its details first, then the torrent."""

    def __init__(self, layout: dict[str, bytes]):
        self.layout = layout
        self.calls = 0
        self.removed = []

    async def add_magnet(self, uri, folder):
        self.folder = folder
        return "meta"

    async def add_torrent(self, data, folder):
        self.folder = folder
        return "real"

    async def status(self, gid):
        if gid == "meta":
            return {"status": "complete", "followedBy": ["real"], "bittorrent": {}}
        self.calls += 1
        total = sum(len(d) for d in self.layout.values())
        info = {"bittorrent": {"info": {"name": "Show"}}, "totalLength": str(total), "connections": "3",
                "numSeeders": "1"}
        if self.calls < 2:
            return {**info, "status": "active", "completedLength": "10", "downloadSpeed": "5"}
        files = []
        for rel, data in self.layout.items():
            path = os.path.join(self.folder, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
            files.append({"path": path, "length": str(len(data)), "selected": "true"})
        return {**info, "status": "complete", "completedLength": str(total), "files": files}

    async def remove(self, gid):
        self.removed.append(gid)

    async def stop(self):
        pass


class TorrentJobTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Storage(db.connect(os.path.join(self.tmp.name, "a.db")),
                             LocalTransport(os.path.join(self.tmp.name, "blobs")), chunk_size=CHUNK)
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", "hunter2")
        self.staging = os.path.join(self.tmp.name, "staging")
        os.makedirs(os.path.join(self.staging, "0123456789abcdef"))   # left by a restart
        os.makedirs(os.path.join(self.staging, "keep-me"))

    async def asyncTearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def manager(self, aria2):
        self.done = []
        self.on_disk = {}

        def on_done(drive, entry, path):
            self.done.append(entry.name)
            with open(path, "rb") as f:
                self.on_disk[entry.name] = f.read()
        return Torrents(self.store, aria2, self.staging, on_done=on_done, poll=0.01)

    async def read(self, node_id) -> bytes:
        return b"".join([c async for c in self.store.download(self.drive, node_id)])

    async def test_several_files_become_a_folder(self):
        layout = {"Show/ep1.mkv": os.urandom(3000), "Show/extras/notes.txt": b"hi", "Show/ep2.mkv": b""}
        torrents = self.manager(FakeAria2(layout))
        self.assertEqual(sorted(os.listdir(self.staging)), ["keep-me"])
        self.store.mkdir(self.drive, None, "Show")   # taken: the new one is "Show (2)"
        [job] = torrents.add_magnets(self.drive, "main", None, ["magnet:?xt=urn:btih:aa&dn=Show"])
        await job.task
        self.assertEqual(job.status, "done", job.error)
        top = self.store.stat(self.drive, job.entry_id)
        self.assertEqual(top.name, "Show (2)")
        names = {e.name: e for e in self.store.list(self.drive, top.id)}
        self.assertEqual(set(names), {"ep1.mkv", "ep2.mkv", "extras"})
        self.assertEqual(await self.read(names["ep1.mkv"].id), layout["Show/ep1.mkv"])
        self.assertEqual([e.name for e in self.store.list(self.drive, names["extras"].id)], ["notes.txt"])
        self.assertEqual(sorted(self.done), ["ep1.mkv", "ep2.mkv", "notes.txt"])
        self.assertEqual(self.on_disk, {os.path.basename(k): v for k, v in layout.items()})   # whole, when told of it
        self.assertEqual((job.sent, job.stored, job.size), (3002, 3002, 3002))
        self.assertFalse(os.path.exists(os.path.join(self.staging, job.id)))   # nothing left on disk

    async def test_telegram_failure_resumes_from_what_is_stored(self):
        data = os.urandom(3 * CHUNK + 100)
        transport, put = self.store.transport, self.store.transport.put
        sent = []

        async def flaky(blob):
            sent.append(len(blob))
            if len(sent) == 3:
                raise RuntimeError("telegram is down")
            return await put(blob)
        transport.put = flaky
        torrents = Torrents(self.store, FakeAria2({"film.mp4": data}), self.staging, retry_base=0.01, poll=0.01)
        [job] = torrents.add_magnets(self.drive, "main", None, ["magnet:?xt=urn:btih:aa"])
        await job.task
        self.assertEqual(job.status, "done", job.error)
        self.assertEqual(await self.read(job.entry_id), data)
        self.assertEqual(len(sent), 5)   # 4 chunks, and only the one that failed sent again
        self.assertEqual(job.stored, len(data))
        self.assertEqual(self.store.unfinished_uploads(self.drive), [])

    async def test_a_file_can_be_taken_and_room_is_made(self):
        kept = os.path.join(self.staging, "kept")
        asked = []

        def make_room(folder, need):
            asked.append(need)
            return need
        torrents = Torrents(self.store, FakeAria2({"film.mp4": b"x" * 2500}), self.staging, poll=0.01,
                            on_done=lambda d, e, path: os.rename(path, kept), make_room=make_room)
        with mock.patch("app.torrents.shutil.disk_usage", side_effect=AssertionError):
            [job] = torrents.add_magnets(self.drive, "main", None, ["magnet:?xt=urn:btih:aa"])
            await job.task
        self.assertEqual(job.status, "done", job.error)
        self.assertEqual(len(asked), 1)
        self.assertEqual(os.path.getsize(kept), 2500)   # not deleted with the job's folder
        self.assertFalse(os.path.exists(os.path.join(self.staging, job.id)))

    async def test_one_file(self):
        torrents = self.manager(FakeAria2({"film.mp4": b"x" * 2500}))
        [job] = torrents.add_magnets(self.drive, "main", None, ["magnet:?xt=urn:btih:aa"])
        await job.task
        self.assertEqual(self.store.stat(self.drive, job.entry_id).name, "film.mp4")

    async def test_refusals(self):
        with self.assertRaises(TorrentError):
            self.manager(None).add_magnets(self.drive, "main", None, ["magnet:?xt=urn:btih:aa"])
        with self.assertRaises(TorrentError):
            self.manager(FakeAria2({})).add_file(self.drive, "main", None, b"<html>", "x.torrent")


class _Tracker(BaseHTTPRequestHandler):
    peers = b""

    def do_GET(self):
        body = bencode({"interval": 5, "peers": self.peers})
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which("aria2c"), "aria2c is not installed")
class RealAria2Test(unittest.IsolatedAsyncioTestCase):
    """A real swarm on this machine: a tracker, aria2c seeding, and ours."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Storage(db.connect(os.path.join(self.tmp.name, "a.db")),
                             LocalTransport(os.path.join(self.tmp.name, "blobs")), chunk_size=64 * 1024)
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", "hunter2")
        seed_port = _free_port()
        _Tracker.peers = socket.inet_aton("127.0.0.1") + seed_port.to_bytes(2, "big")
        self.tracker = HTTPServer(("127.0.0.1", 0), _Tracker)
        threading.Thread(target=self.tracker.serve_forever, daemon=True).start()
        announce = f"http://127.0.0.1:{self.tracker.server_address[1]}/announce"
        self.files = {"a.bin": os.urandom(300_000), "sub/b.txt": b"hello torrent"}
        seed_dir = os.path.join(self.tmp.name, "seed")
        self.torrent = make_torrent(seed_dir, "Pack", self.files, announce)
        info = self.torrent[self.torrent.index(b"4:info") + 6:-1]
        self.magnet = f"magnet:?xt=urn:btih:{hashlib.sha1(info).hexdigest()}&dn=Pack&tr={announce}"
        path = os.path.join(self.tmp.name, "pack.torrent")
        with open(path, "wb") as f:
            f.write(self.torrent)
        self.seeder = subprocess.Popen(
            ["aria2c", f"--dir={seed_dir}", "-V", "--seed-time=5", f"--listen-port={seed_port}",
             "--enable-dht=false", "--bt-enable-lpd=false", "--quiet=true", path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    async def asyncTearDown(self):
        self.seeder.kill()
        self.seeder.wait()
        self.tracker.shutdown()
        self.tracker.server_close()
        self.store.conn.close()
        self.tmp.cleanup()

    async def test_downloads_and_stores(self):
        staging = os.path.join(self.tmp.name, "staging")
        torrents = Torrents(self.store, Aria2("aria2c", staging), staging, poll=0.2)
        try:
            job = torrents.add_file(self.drive, "main", None, self.torrent, "pack.torrent")
            await asyncio.wait_for(job.task, 60)
            self.assertEqual(job.status, "done", job.error)
            top = {e.name: e for e in self.store.list(self.drive, job.entry_id)}
            self.assertEqual(set(top), {"a.bin", "sub"})
            data = b"".join([c async for c in self.store.download(self.drive, top["a.bin"].id)])
            self.assertEqual(data, self.files["a.bin"])
            # Finished, so aria2 no longer has it: nothing is seeded.
            self.assertEqual(await torrents.aria2.call("aria2.tellActive", ["gid"]), [])
        finally:
            await torrents.stop()

    async def test_magnet(self):
        staging = os.path.join(self.tmp.name, "staging")
        torrents = Torrents(self.store, Aria2("aria2c", staging), staging, poll=0.2)
        try:
            [job] = torrents.add_magnets(self.drive, "main", None, [self.magnet])
            await asyncio.wait_for(job.task, 60)
            self.assertEqual(job.status, "done", job.error)
            self.assertEqual(self.store.stat(self.drive, job.entry_id).name, "Pack")
            self.assertEqual(job.stored, sum(len(d) for d in self.files.values()))
        finally:
            await torrents.stop()


if __name__ == "__main__":
    unittest.main()
