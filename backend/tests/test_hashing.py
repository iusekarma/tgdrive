"""Hashing stored files, and learning everything from one whole read."""
import functools
import io
import os
import tempfile
import unittest
from unittest import mock

from PIL import Image

from app import crypto, db, passing
from app.hashing import HashScanner
from app.reformat import Reformatter
from app.storage import Conflict, NotFound, Storage, StorageError
from app.tasks import Tasks
from app.transport.local import LocalTransport
from app.uploadqueue import UploadQueue
from tests.test_gallery import _mp4, _photo

try:
    from fastapi.testclient import TestClient
    from app.config import Config
    from app.server import create_app
except ImportError:   # pragma: no cover
    TestClient = None

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only
CHUNK = 1024


async def gen(data):
    yield data


def big_photo() -> bytes:
    exif = Image.Exif()
    exif[0x0110] = "Pixel 9"
    exif.get_ifd(0x8769)[0x9003] = "2023:04:05 06:07:08"
    buf = io.BytesIO()
    Image.frombytes("RGB", (64, 64), os.urandom(64 * 64 * 3)).save(buf, "JPEG", exif=exif)
    assert len(buf.getvalue()) > 2 * CHUNK
    return buf.getvalue()


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.transport = LocalTransport(os.path.join(self.tmp.name, "blobs"))
        self.store = Storage(db.connect(os.path.join(self.tmp.name, "a.db")), self.transport, chunk_size=CHUNK,
                             thumb_dir=os.path.join(self.tmp.name, "thumbs"), blob_cache_bytes=0)
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", None)
        self.store.watch_stored = functools.partial(passing.stored_watcher, self.store)

    async def asyncTearDown(self):
        await self.store.stop_reformatting()
        self.store.conn.close()
        self.tmp.cleanup()

    async def old(self, name, data, parent=None):
        """A file from before anything was read on the way in (`watch` is unset here)."""
        nid = await self.store.upload(self.drive, parent, name, gen(data))
        with self.store.conn:
            self.store.conn.execute("UPDATE nodes SET content_hash = NULL WHERE id = ?", (nid,))
        return nid

    def hash_of(self, nid):
        return self.store.conn.execute("SELECT content_hash FROM nodes WHERE id = ?", (nid,)).fetchone()[0]

    def expected(self, data):
        mac = self.drive.keys.content_hasher()
        mac.update(data)
        return mac.digest()

    async def read(self, nid, *rng):
        return b"".join([c async for c in self.store.download(self.drive, nid, *rng)])

    def count_reads(self):
        reads, get = [], self.transport.get   # LocalTransport streams by getting the whole message

        def counted(ref):
            reads.append(ref.message_id)
            return get(ref)
        self.transport.get = counted
        return reads


class WholeReadTest(Base):
    async def test_one_read_learns_everything(self):
        data = big_photo()
        nid = await self.old("a.jpg", data)
        self.assertEqual(await self.read(nid), data)
        self.assertEqual(self.hash_of(nid), self.expected(data))
        info = self.store.info(self.drive, nid)
        self.assertEqual((info["taken"], info["width"], info["dated"]), ("2023-04-05 06:07:08", 64, 1))
        self.assertTrue(self.store.has_thumbnail(nid))
        self.assertIsNone(self.store.study(self.drive, nid))   # nothing left to learn

    async def test_a_thumbnail_brings_the_hash_in_the_same_read(self):
        data = big_photo()
        nid = await self.old("a.jpg", data)
        reads = self.count_reads()
        self.assertIsNotNone(await self.store.thumbnail(self.drive, nid))
        self.assertEqual(self.hash_of(nid), self.expected(data))
        self.assertTrue(reads)
        self.assertEqual(len(reads), len(set(reads)))   # no chunk was fetched twice

    async def test_a_bad_image_is_still_hashed(self):
        nid = await self.old("a.jpg", b"not a photo" * 300)
        self.assertIsNone(await self.store.thumbnail(self.drive, nid))
        self.assertEqual(self.hash_of(nid), self.expected(b"not a photo" * 300))
        self.assertIn("thumb", self.store._unmakeable(nid))

    async def test_a_video_gets_its_date(self):
        nid = await self.old("a.mp4", _mp4(created=1_700_000_000))
        await self.read(nid)
        self.assertEqual(self.store.info(self.drive, nid)["taken"], "2023-11-14 22:13:20")

    async def test_what_is_known_stays(self):
        nid = await self.old("a.jpg", _photo())
        self.store.set_info(self.drive, nid, {"taken": "2001-01-01 00:00:00", "camera": "Mine"})
        await self.read(nid)
        info = self.store.info(self.drive, nid)
        self.assertEqual((info["taken"], info["camera"], info["width"]), ("2001-01-01 00:00:00", "Mine", 64))

    async def test_part_of_a_file_teaches_nothing(self):
        data = os.urandom(3 * CHUNK)
        nid = await self.old("a.bin", data)
        await self.read(nid, 0, 2 * CHUNK)
        await self.read(nid, CHUNK, 3 * CHUNK)
        stream = self.store.download(self.drive, nid)
        await anext(stream)
        await stream.aclose()
        self.assertIsNone(self.hash_of(nid))

    async def test_a_reader_that_leaves_with_the_last_byte(self):
        data = os.urandom(2 * CHUNK)
        nid = await self.old("a.bin", data)
        stream, got = self.store.download(self.drive, nid), b""
        while len(got) < len(data):
            got += await anext(stream)
        await stream.aclose()
        for task in list(self.store._background):
            await task
        self.assertEqual(self.hash_of(nid), self.expected(data))

    async def test_rewriting_old_chunks_learns_too(self):
        data = big_photo()
        nid = await self.old("a.jpg", data)
        key = self.store.file_key(self.drive, nid)
        count = -(-len(data) // CHUNK)
        for idx in range(count):   # as an old server stored it
            ref = await self.transport.put(
                crypto.encrypt_chunk(key, nid, idx, idx == count - 1, data[idx * CHUNK:(idx + 1) * CHUNK]))
            with self.store.conn:
                self.store.conn.execute(
                    "UPDATE chunks SET chat_id = ?, message_id = ?, file_id = ?, format = 1 WHERE node_id = ? AND idx = ?",
                    (ref.chat_id, ref.message_id, ref.file_id, nid, idx))
        reformat = Reformatter(self.store)
        with mock.patch("app.reformat.SEND_GAP", 0):
            reformat.add(self.drive)
            await reformat.jobs[self.drive.id].task
        self.assertEqual(reformat.status(self.drive)["done"], count)
        for task in list(self.store._background):
            await task
        self.assertEqual(self.hash_of(nid), self.expected(data))
        self.assertTrue(self.store.has_thumbnail(nid))
        self.assertEqual(await self.read(nid), data)


class DuplicatesTest(Base):
    async def test_groups(self):
        s, d = self.store, self.drive
        folder = s.mkdir(d, None, "docs")
        big, small = os.urandom(3 * CHUNK), os.urandom(60)
        up = lambda name, data, parent=None: s.upload(d, parent, name, gen(data))
        s1, b1 = await up("s1", small), await up("b1", big)
        b2, s2 = await up("b2", big, folder), await up("s2", small, folder)
        s3 = await up("s3", small)
        await up("alone", os.urandom(60))   # the same size, but not the same
        await up("empty1", b"")
        await up("empty2", b"")
        other, _ = await s.create_drive(self.vault, "other", None)
        await s.upload(other, None, "b", gen(big))

        found = s.duplicates(d)
        self.assertEqual((found["total"], found["copies"], found["wasted"]), (2, 3, 3 * CHUNK + 120))
        self.assertEqual([[e.id for e, _ in files] for _, files in found["groups"]], [[b1, b2], [s1, s2, s3]])
        self.assertEqual([p.name for p in found["groups"][0][1][1][1]], ["docs"])
        first = s.duplicates(d, 1)
        self.assertEqual((first["total"], len(first["groups"])), (2, 1))
        pages = [s.duplicates(d, 1, offset=n) for n in range(3)]
        self.assertEqual([p["total"] for p in pages], [2, 2, 2])
        self.assertEqual([g for p in pages for g in p["groups"]], found["groups"])
        s.trash(d, [folder])   # and what is in it
        self.assertEqual([[e.id for e, _ in files] for _, files in s.duplicates(d)["groups"]], [[s1, s3]])

    async def test_the_last_copy_is_never_trashed(self):
        s, d = self.store, self.drive
        a, b, c = [await s.upload(d, None, n, gen(b"same")) for n in "abc"]
        lone = await s.upload(d, None, "lone", gen(b"lone"))
        for ids in ([a, b, c], [a, lone]):
            with self.assertRaises(Conflict):
                s.trash_copies(d, ids)
        self.assertEqual(s.trashed(d), [])
        s.trash_copies(d, [a, c])
        self.assertEqual({e.id for e, _, _ in s.trashed(d)}, {a, c})
        with self.assertRaises(Conflict):   # chosen before the others went
            s.trash_copies(d, [b])
        with self.assertRaises(NotFound):
            s.trash_copies(d, ["nope"])


class FolderPairsTest(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.a = self.store.mkdir(self.drive, None, "A")
        self.b = self.store.mkdir(self.drive, None, "B")

    async def put(self, parent, **files):
        return {n: await self.store.upload(self.drive, parent, n, gen(data)) for n, data in files.items()}

    def tree(self, parent=None):
        """{path: id} of every file outside the trash under the folder."""
        return {path: e.id for top in self.store.list(self.drive, parent)
                for path, e in self.store.walk(self.drive, top.id) if e.kind == "file"}

    def pairs(self):
        return [["/".join(p.name for p in f["path"]) for f in sorted(x["folders"], key=lambda f: [p.name for p in f["path"]])]
                for x in self.store.folder_pairs(self.drive)["pairs"]]

    async def test_collections_with_files_in_common(self):
        s, d = self.store, self.drive
        a = await self.put(self.a, a=b"aaa", b=b"bbb", c=b"ccc")
        b = await self.put(self.b, b=b"bbb", c=b"ccc", e=b"eee")
        before = self.tree()
        found = s.folder_pairs(d)
        self.assertEqual((found["total"], found["pairs"][0]["size"]), (1, 6))
        self.assertEqual([(f["files"], f["copies"], f["direct"]) for f in found["pairs"][0]["folders"]], [(3, 2, False)] * 2)
        self.assertEqual([[e.name for e in x["sample"]] for x in (found["pairs"][0], *found["pairs"][0]["folders"])],
                         [["b", "c"], ["a"], ["e"]])
        done = s.merge(d, self.b, self.a)
        self.assertEqual(self.tree(), {"A/a": a["a"], "A/b": a["b"], "A/c": a["c"], "A/e": b["e"]})
        self.assertEqual([e.id for e, _, _ in s.trashed(d)], [self.b])   # the copies in it, as one item
        self.assertEqual(s.folder_pairs(d)["pairs"], [])
        s.undo_merge(d, done["trashed"], [(m["id"], m["parent_id"], m["name"]) for m in done["moved"]], done["made"])
        self.assertEqual(self.tree(), before)
        self.assertEqual(s.trashed(d), [])

    async def test_files_are_listed_in_natural_order(self):
        await self.put(self.b, **{"photo 10": b"1", "photo 4": b"2", "10": b"3", "Photo 5": b"4"})
        plan = self.store.merge_plan(self.drive, self.b, self.a)
        self.assertEqual([name for _, _, name in plan.moves], ["10", "photo 4", "Photo 5", "photo 10"])

    async def test_only_the_copies(self):
        s, d = self.store, self.drive
        await self.put(self.a, x=b"same")
        b = await self.put(self.b, y=b"same", z=b"mine")
        done = s.merge(d, self.b, self.a, move=False)
        self.assertEqual((done["trashed"], done["moved"]), ([b["y"]], []))
        self.assertEqual(sorted(self.tree()), ["A/x", "B/z"])

    async def test_names_and_subfolders(self):
        s, d = self.store, self.drive
        await self.put(self.a, **{"n.txt": b"one", "sub": b"a file"})
        there = s.mkdir(d, self.a, "both")
        await self.put(there, p=b"in both")
        for name, data in (("both", b"q"), ("sub", b"r"), ("new", b"s")):
            await self.put(s.mkdir(d, self.b, name), f=data)
        s.mkdir(d, self.b, "hollow")
        await self.put(self.b, **{"n.txt": b"two", "p": b"in both"})
        before = self.tree()
        done = s.merge(d, self.b, self.a)
        self.assertEqual(sorted(self.tree()), ["A/both/f", "A/both/p", "A/n (2).txt", "A/n.txt", "A/new/f", "A/sub", "A/sub (2)/f"])
        self.assertEqual(len(done["made"]), 2)
        s.undo_merge(d, done["trashed"], [(m["id"], m["parent_id"], m["name"]) for m in done["moved"]], done["made"])
        self.assertEqual(self.tree(), before)
        self.assertEqual(sorted(e.name for e in s.list(d, self.a)), ["both", "n.txt", "sub"])

    async def test_unknown_and_empty_files_are_kept(self):
        s, d = self.store, self.drive
        await self.put(self.a, x=b"same", none=b"")
        await self.old("x", b"same", self.b)
        await self.put(self.b, none=b"")
        s.merge(d, self.b, self.a)
        self.assertEqual(sorted(self.tree()), ["A/none", "A/none (2)", "A/x", "A/x (2)"])

    async def test_a_folder_in_the_other(self):
        s, d = self.store, self.drive
        inner = s.mkdir(d, self.a, "in")
        deep = s.mkdir(d, inner, "in")
        other = s.mkdir(d, self.a, "other")
        await self.put(self.a, x=b"same", y=b"yy")
        await self.put(inner, x2=b"same", z=b"zz")
        await self.put(deep, w=b"ww")
        await self.put(other, o=b"oo")
        self.assertEqual(self.pairs(), [["A", "A/in"]])
        done = s.merge(d, self.a, inner)   # the outer one: only what is right in it, and it stays
        self.assertEqual(sorted(self.tree()), ["A/in/in/w", "A/in/x2", "A/in/y", "A/in/z", "A/other/o"])
        s.undo_merge(d, done["trashed"], [(m["id"], m["parent_id"], m["name"]) for m in done["moved"]], done["made"])
        s.merge(d, inner, self.a)
        self.assertEqual(sorted(self.tree()), ["A/in (2)/w", "A/other/o", "A/x", "A/y", "A/z"])

    async def test_the_top_of_the_drive(self):
        s, d = self.store, self.drive
        await self.put(None, x=b"same", y=b"yy")
        await self.put(self.a, x=b"same", z=b"zz")
        self.assertEqual(self.pairs(), [["", "A"]])
        s.merge(d, None, self.a)
        self.assertEqual(sorted(self.tree()), ["A/x", "A/y", "A/z"])

    async def test_folders_of_the_same_name_pair_those_around_them(self):
        s, d = self.store, self.drive
        for disc in ("disc 1", "disc 2"):
            for top in (self.a, self.b):
                await self.put(s.mkdir(d, top, disc), f=disc.encode())
        self.assertEqual(self.pairs(), [["A", "B"]])
        c, e = s.mkdir(d, None, "C"), s.mkdir(d, None, "E")   # only one such pair says nothing of what is around
        for top in (c, e):
            await self.put(s.mkdir(d, top, "cam"), f=b"a much longer file")
        self.assertEqual(self.pairs(), [["C/cam", "E/cam"], ["A", "B"]])

    async def test_only_in_a_folder(self):
        s, d = self.store, self.drive
        one, two = s.mkdir(d, self.a, "one"), s.mkdir(d, self.a, "two")
        await self.put(one, x=b"in both", y=b"over there")
        await self.put(two, x=b"in both")
        await self.put(self.b, x=b"in both", y=b"over there", z=b"none of A's")
        await self.put(None, z=b"none of A's")

        def names(**kw):
            return sorted(sorted("/".join([p.name for p in path] + [e.name]) for e, path in files)
                          for _, files in s.duplicates(d, **kw)["groups"])

        def pairs(**kw):
            return sorted(["/".join(p.name for p in f["path"]) for f in x["folders"]] for x in s.folder_pairs(d, **kw)["pairs"])
        self.assertEqual(names(folder=self.a), [["A/one/x", "A/two/x"]])
        self.assertEqual(names(folder=self.a, elsewhere=True), [["A/one/x", "A/two/x", "B/x"], ["A/one/y", "B/y"]])
        self.assertEqual(names(folder=one), [])
        self.assertEqual(len(names()), 3)
        self.assertEqual(pairs(within=self.a), [["A/one", "A/two"]])
        self.assertEqual(pairs(within=self.a, elsewhere=True), [["A/one", "A/two"], ["A/one", "B"], ["A/two", "B"]])
        self.assertEqual(pairs(within=one, elsewhere=True), [["A/one", "A/two"], ["A/one", "B"]])
        self.assertEqual(len(pairs()), 4)
        s.trash(d, [self.a])
        for look in (lambda: names(folder=one), lambda: pairs(within=one), lambda: names(folder="nope")):
            with self.assertRaises(NotFound):
                look()

    async def test_pairs_around_stay_in_the_folder(self):
        s, d = self.store, self.drive
        for top in (self.a, self.b):
            deep = s.mkdir(d, top, "same")
            for disc in ("disc 1", "disc 2"):
                await self.put(s.mkdir(d, deep, disc), f=disc.encode())
        same = next(e.id for e in s.list(d, self.a))
        for folder in (self.a, same):
            found = s.folder_pairs(d, within=folder, elsewhere=True)["pairs"]
            self.assertEqual([[p.name for p in f["path"]] for f in found[0]["folders"]], [["A", "same"], ["B", "same"]])
            self.assertEqual(len(found), 1)
            self.assertEqual(s.folder_pairs(d, within=folder)["pairs"], [])

    async def test_a_file_that_is_everywhere(self):
        for i in range(4):
            await self.put(self.store.mkdir(self.drive, None, f"f{i}"), x=b"same")
        with mock.patch("app.storage.PAIR_FOLDERS", 3):
            found = self.store.folder_pairs(self.drive)
        self.assertEqual((found["total"], found["common"]), (0, 1))
        self.assertEqual(self.store.folder_pairs(self.drive, 2)["total"], 6)
        pages = [self.store.folder_pairs(self.drive, 4, offset=n)["pairs"] for n in (0, 4, 8)]
        self.assertEqual([len(p) for p in pages], [4, 2, 0])
        self.assertEqual([*pages[0], *pages[1]], self.store.folder_pairs(self.drive)["pairs"])

    async def test_refused(self):
        s, d = self.store, self.drive
        x = (await self.put(self.a, x=b"same"))["x"]
        for source, target in ((self.a, self.a), (x, self.a)):
            with self.assertRaises(StorageError):
                s.merge(d, source, target)
        s.trash(d, [self.b])
        with self.assertRaises(NotFound):
            s.merge(d, self.a, self.b)
        self.assertEqual(self.tree(), {"A/x": x})

    async def test_a_folder_still_being_uploaded_to_stays(self):
        s, d = self.store, self.drive
        await self.put(self.a, x=b"same")
        x = (await self.put(self.b, x=b"same", y=b"yy"))
        with s.conn:
            s.conn.execute("UPDATE nodes SET state = 'uploading' WHERE id = ?", (x["y"],))
        self.assertEqual(s.merge(d, self.b, self.a)["trashed"], [x["x"]])


class HashJobTest(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.hashes = HashScanner(self.store)

    async def test_twins_and_trash(self):
        s, d = self.store, self.drive
        a, b = await self.old("a", b"x" * 50), await self.old("b", b"y" * 50)
        lone = await self.old("lone", b"z" * 51)
        folder = s.mkdir(d, None, "gone")
        await self.old("c", b"z" * 51, folder)   # its only twin, in the trash
        s.trash(d, [folder])
        self.assertEqual(s.unhashed(d), [(a, 50, True), (b, 50, True), (lone, 51, False)])
        await self.read(a)
        self.assertEqual(s.unhashed(d), [(b, 50, True), (lone, 51, False)])   # still a twin of a hashed one

    async def test_job(self):
        files = {await self.old(f"f{i}", data): data
                 for i, data in enumerate([b"", os.urandom(10), os.urandom(3 * CHUNK + 5)])}
        gone = await self.old("gone", b"gone")
        self.hashes.add(self.drive, [*files, gone, next(iter(files))])
        await self.store.delete(self.drive, gone)
        await self.hashes.jobs[self.drive.id].task
        st = self.hashes.status(self.drive)
        self.assertEqual((st["state"], st["total"], st["done"], st["skipped"], st["failed"]), ("done", 4, 3, 1, 0))
        for nid, data in files.items():
            self.assertEqual(self.hash_of(nid), self.expected(data))

    async def test_damaged_file_fails_alone(self):
        bad, good = await self.old("bad", os.urandom(2 * CHUNK)), await self.old("good", b"fine")
        with self.store.conn:
            self.store.conn.execute("DELETE FROM chunks WHERE node_id = ? AND idx = 1", (bad,))
        self.hashes.add(self.drive, [bad, good])
        await self.hashes.jobs[self.drive.id].task
        st = self.hashes.status(self.drive)
        self.assertEqual((st["done"], st["failed"]), (1, 1))
        self.assertIsNone(self.hash_of(bad))

    async def test_hold_stops_part_way_and_goes_on(self):
        data = os.urandom(5 * CHUNK)
        nid = await self.old("a", data)
        tasks = Tasks(self.store, UploadQueue(), None, None, Reformatter(self.store), HashScanner(self.store),
                      hashes=self.hashes)
        inner, seen = self.store._read_chunk, []

        def reading(*a, **kw):
            seen.append(a[3])
            if len(seen) == 2:
                tasks.hold(True)
            return inner(*a, **kw)
        self.store._read_chunk = reading
        self.hashes.add(self.drive, [nid])
        await self.hashes.jobs[self.drive.id].task
        self.assertLess(len(seen), 5)
        self.assertEqual(self.hashes.status(self.drive)["left"], 1)
        self.assertIsNone(self.hash_of(nid))
        tasks.hold(False)
        await self.hashes.jobs[self.drive.id].task
        self.assertEqual(self.hash_of(nid), self.expected(data))
        self.assertEqual(self.hashes.status(self.drive)["state"], "done")


@unittest.skipIf(TestClient is None, "fastapi test client not installed")
class HashApiTest(unittest.TestCase):
    def test_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(db_path=os.path.join(tmp, "db", "t.db"), transport="local", bot_token=None, chat_id=None,
                         local_dir=os.path.join(tmp, "blobs"), backup_passphrase=None, chunk_size=CHUNK,
                         backup_debounce=0.05)
            with TestClient(create_app(cfg)) as c:
                c.post("/api/vault/setup", json={"password": "master-pw"})
                c.post("/api/drives", json={"name": "main"})
                for name, data in (("a", b"same"), ("b", b"same"), ("c", b"other")):
                    c.put("/api/drives/main/files", params={"filename": name}, content=data)
                url = "/api/drives/main/hashes"
                dupes = c.get("/api/drives/main/duplicates").json()
                self.assertEqual((dupes["total"], dupes["copies"], dupes["wasted"]), (1, 1, 4))
                pair = dupes["groups"][0]["entries"]
                self.assertEqual([(e["name"], e["path"]) for e in pair], [("a", []), ("b", [])])
                for path, key in (("duplicates", "groups"), ("duplicates/folders", "pairs")):
                    past = c.get(f"/api/drives/main/{path}", params={"limit": 1, "offset": 1})
                    self.assertEqual((past.status_code, past.json()[key]), (200, []))
                trash = "/api/drives/main/duplicates/trash"
                self.assertEqual(c.post(trash, json={"ids": [e["id"] for e in pair]}).status_code, 409)
                self.assertEqual(c.post(trash, json={"ids": [pair[1]["id"]]}).status_code, 204)
                self.assertEqual(c.get("/api/drives/main/duplicates").json()["groups"], [])
                c.post("/api/drives/main/trash/restore", json={"ids": [pair[1]["id"]]})
                none = {"files": 0, "size": 0}
                self.assertEqual(c.get(url).json(), {"unhashed": none, "twins": none, "job": None})
                conn = c.app.state.store.conn

                def forget():
                    conn.execute("UPDATE nodes SET content_hash = NULL")
                    conn.commit()
                c.portal.call(forget)
                st = c.get(url).json()
                self.assertEqual((st["unhashed"], st["twins"]), ({"files": 3, "size": 13}, {"files": 2, "size": 8}))
                for body, added, left in (({}, 2, 1), ({"all": True}, 1, 0)):
                    self.assertEqual(c.post(url, json=body).json()["added"], added)

                    async def finish():
                        job = next(iter(c.app.state.hashes.jobs.values()))
                        if job.task is not None:
                            await job.task
                    c.portal.call(finish)
                    self.assertEqual(c.get(url).json()["unhashed"]["files"], left)
                self.assertEqual(c.post(url + "/pause").json()["job"]["state"], "done")
                self.assertEqual(c.delete(url).status_code, 204)
                self.assertIsNone(c.get(url).json()["job"])

                into = c.post("/api/drives/main/folders", json={"name": "f", "parent_id": None}).json()["id"]
                c.put("/api/drives/main/files", params={"filename": "c", "parent": into}, content=b"same")
                folders = "/api/drives/main/duplicates/folders"
                both = c.get(folders).json()["pairs"][0]["folders"]
                self.assertEqual([[p["name"] for p in f["path"]] for f in both], [[], ["f"]])
                scope = {"folder": into}
                self.assertEqual(c.get("/api/drives/main/duplicates", params=scope).json()["total"], 0)
                self.assertEqual(c.get(folders, params=scope).json()["total"], 0)
                scope["elsewhere"] = True
                self.assertEqual(c.get("/api/drives/main/duplicates", params=scope).json()["copies"], 2)
                self.assertEqual(c.get(folders, params=scope).json()["total"], 1)
                merge = {"source": None, "target": into}
                plan = c.post(folders + "/plan", json=merge).json()
                self.assertEqual([(e["place"], e["kept"]) for e in plan["copies"]["entries"]], [("a", "f/c"), ("b", "f/c")])
                self.assertEqual([(e["place"], e["new_name"]) for e in plan["moves"]["entries"]], [("c", "c (2)")])
                self.assertFalse(plan["empties"])
                done = c.post(folders + "/merge", json=merge).json()
                names = lambda: [e["name"] for e in c.get("/api/drives/main/nodes").json()["entries"]]
                self.assertEqual(names(), ["f"])
                self.assertEqual(c.post(folders + "/undo", json=done).status_code, 204)
                self.assertEqual(names(), ["f", "a", "b", "c"])
                self.assertEqual(c.post(folders + "/merge", json={"source": into, "target": into}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
