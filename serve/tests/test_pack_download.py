"""The models page's downloads: the pack Hugging Face lists for a model, streamed with progress (a local fake origin).

The fake origin answers Range requests, so the pause and resume paths run against the real streaming code: a paused
download keeps its .part, and a later resume (or a later start) asks for the rest with Range.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from serve import pack_download  # noqa: E402
from serve.pack_download import DownloadError, Manager, Pack, PackFile, pick_pack, repo_path  # noqa: E402

REVISION = "0123456789abcdef0123456789abcdef01234567"     # the commit the fake origin's repositories are at


def one_file(name, size=10, sha256="0" * 64):
    """A pack in one file, as pick_pack() answers."""
    return Pack(REVISION, [PackFile(name, size, sha256)])


class FakeHF(ThreadingHTTPServer):
    daemon_threads = True
    ranges: list = []                      # (path, Range header) of every resolve request that asked for one
    redirect_to = ""                       # where /x/Redirect-Basalt/resolve/main/ sends the download
    honor_range = True                     # an origin without Range answers 200 with the whole body
    range_body = b"r" * 4194304            # the body behind Range-Basalt, replaced by the stale-part test


class FakeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _json(self, rows):
        if isinstance(rows, list):
            rows = [{**row, "lfs": {"oid": hashlib.sha256(self.content(row["path"])).hexdigest()}} for row in rows]
        body = json.dumps(rows).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self, body, declared=None, slow=False, span=None):
        header = self.headers.get("Range")
        start = None
        if header and header.startswith("bytes="):
            try:
                start = int(header[len("bytes="):].split("-", 1)[0])
            except ValueError:
                start = None
        if start is not None:
            FakeHF.ranges.append((self.path, header))
            if not FakeHF.honor_range:
                start = None
        if start is not None:
            total = span if span is not None else len(body)
            if start >= len(body):
                self.send_response(416)
                self.send_header("Content-Range", "bytes */" + str(total))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            rest = body[start:]
            self.send_response(206)
            self.send_header("Content-Range", "bytes " + str(start) + "-" + str(total - 1) + "/" + str(total))
            self.send_header("Content-Length", str(len(rest)))
            self.end_headers()
            if slow:
                try:
                    for i in range(0, len(rest), 65536):
                        self.wfile.write(rest[i:i + 65536])
                        self.wfile.flush()
                        time.sleep(0.02)
                except (BrokenPipeError, ConnectionResetError):
                    pass                         # the download paused or was cancelled: the fake need not care
            else:
                self.wfile.write(rest)
                self.wfile.flush()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(declared if declared is not None else len(body)))
        self.end_headers()
        if slow:
            try:
                for i in range(0, len(body), 65536):
                    self.wfile.write(body[i:i + 65536])
                    self.wfile.flush()
                    time.sleep(0.02)
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            self.wfile.write(body)
            self.wfile.flush()

    def _slow(self):
        self.send_response(200)
        self.send_header("Content-Length", str(1 << 30))
        self.end_headers()
        chunk = b"s" * 65536
        try:
            for _ in range(400):
                self.wfile.write(chunk)
                self.wfile.flush()
                time.sleep(0.02)
        except (BrokenPipeError, ConnectionResetError):
            pass

    @staticmethod
    def content(name):
        """The bytes each file has in its repository, which is what its hash is of."""
        return {"Alpha-Model-NVFP4.basalt": b"a" * 4096, "Range-Model.basalt": FakeHF.range_body,
                "NoRange-Model.basalt": b"n" * 4096, "Parts-Model-01.basalt": b"1" * 64,
                "Parts-Model-02.basalt": b"2" * 32, "Parts2-Model-01.basalt": b"p" * 64,
                "Parts2-Model-02.basalt": FakeHF.range_body, "Redirect-Model.basalt": b"ok"}.get(name, b"")

    def do_GET(self):
        if self.path.endswith("/revision/main") and "missing" not in self.path:
            return self._json({"sha": REVISION})
        url = self.path.replace(REVISION, "main")        # everything else is asked for at that commit
        if url.startswith("/api/models/x/Alpha-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "README.md", "size": 10},
                               {"type": "file", "path": "Alpha-Model-NVFP4.basalt", "size": 4096}])
        if url.startswith("/api/models/y/Multi-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "Multi-7B-NVFP4.basalt", "size": 100},
                               {"type": "file", "path": "Multi-7B-MXFP4.basalt", "size": 200}])
        if url.startswith("/api/models/x/Slow-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "Slow-Model.basalt", "size": 1 << 30}])
        if url.startswith("/api/models/x/Broken-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "Broken-Model.basalt", "size": 100000}])
        if url.startswith("/api/models/x/Short-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "Short-Model.basalt", "size": 4096}])
        if url.startswith("/api/models/x/Loud-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "Loud-Model.basalt", "size": 4096}])
        if url.startswith("/api/models/x/Range-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "Range-Model.basalt", "size": 4194304}])
        if url.startswith("/api/models/x/NoRange-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "NoRange-Model.basalt", "size": 4096}])
        if url.startswith("/api/models/x/Redirect-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "Redirect-Model.basalt", "size": 2}])
        if url.startswith("/api/models/q/Quant-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "Qwen4-35B-A3B-NVFP4.basalt", "size": 100},
                               {"type": "file", "path": "Qwen4-35B-A3B-MXFP8.basalt", "size": 200}])
        if url.startswith("/api/models/z/Parts-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "Parts-Model-01.basalt", "size": 64},
                               {"type": "file", "path": "Parts-Model-02.basalt", "size": 32},
                               {"type": "file", "path": "Parts-Model-04.basalt", "size": 16}])
        if url.startswith("/api/models/w/Parts2-Basalt/tree/main"):
            return self._json([{"type": "file", "path": "Parts2-Model-01.basalt", "size": 64},
                               {"type": "file", "path": "Parts2-Model-02.basalt", "size": 4194304}])
        if url.startswith("/api/models/missing/tree/main"):
            self.send_error(404)
            return
        if url.startswith("/x/Alpha-Basalt/resolve/main/"):
            return self._body(b"a" * 4096)
        if url.startswith("/x/Slow-Basalt/resolve/main/"):
            return self._slow()
        if url.startswith("/x/Broken-Basalt/resolve/main/"):
            return self._body(b"b" * 10, declared=100000)
        if url.startswith("/x/Short-Basalt/resolve/main/"):
            return self._body(b"s" * 1000)
        if url.startswith("/x/Loud-Basalt/resolve/main/"):
            return self._body(b"L" * 4096, declared=8192, span=8192)
        if url.startswith("/x/Range-Basalt/resolve/main/"):
            return self._body(FakeHF.range_body, slow=True)
        if url.startswith("/x/NoRange-Basalt/resolve/main/"):
            return self._body(b"n" * 4096)
        if url.startswith("/z/Parts-Basalt/resolve/main/Parts-Model-01.basalt"):
            return self._body(b"1" * 64)
        if url.startswith("/z/Parts-Basalt/resolve/main/Parts-Model-02.basalt"):
            return self._body(b"2" * 32)
        if url.startswith("/w/Parts2-Basalt/resolve/main/Parts2-Model-01.basalt"):
            return self._body(b"p" * 64)
        if url.startswith("/w/Parts2-Basalt/resolve/main/Parts2-Model-02.basalt"):
            return self._body(FakeHF.range_body, slow=True)
        if url.startswith("/x/Redirect-Basalt/resolve/main/"):
            self.send_response(302)
            self.send_header("Location", FakeHF.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_error(404)


def wait_state(mgr, model, states, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        rec = mgr.snapshot().get(model)
        if rec and rec["state"] in states:
            return rec
        time.sleep(0.02)
    raise AssertionError(str(model) + " never reached " + str(states) + ": " + str(mgr.snapshot().get(model)))


def wait_until(what, check, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError(what + " never happened")


class FakeOrigin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = FakeHF(("127.0.0.1", 0), FakeHandler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:" + str(cls.server.server_address[1])
        cls.origin = mock.patch.object(pack_download, "HF_ORIGIN", cls.base)
        cls.origin.start()

    @classmethod
    def tearDownClass(cls):
        cls.origin.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeHF.ranges = []
        FakeHF.honor_range = True
        FakeHF.range_body = b"r" * 4194304

    def _seed_part(self, tmp, name, repo, body, revision=REVISION):
        """A .part left by an interrupted run, with the sidecar naming the commit and the hash its bytes belong to."""
        part = Path(tmp) / (name + ".part")
        part.write_bytes(body)
        pack_download._save_meta(part, pack_download._source_url(repo, revision, name),
                                 hashlib.sha256(FakeHandler.content(name)).hexdigest())
        return part

    def test_repo_path_reads_a_hugging_face_url(self):
        self.assertEqual(repo_path("https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt"),
                         "jesdga/Qwen4-35B-A3B-Basalt")
        self.assertEqual(repo_path("https://huggingface.co/florian862-art/ERNIE-5.5-Flash-Preview-Basalt"),
                         "florian862-art/ERNIE-5.5-Flash-Preview-Basalt")
        self.assertIsNone(repo_path("https://example.com/a/b"))
        self.assertIsNone(repo_path(None))

    def test_pick_pack_takes_the_one_whose_name_belongs(self):
        self.assertEqual(pick_pack("x/Alpha-Basalt", "Alpha-Model"), one_file("Alpha-Model-NVFP4.basalt", 4096,
                         hashlib.sha256(b"a" * 4096).hexdigest()))

    def test_pick_pack_prefers_the_closest_name(self):
        self.assertEqual([f.name for f in pick_pack("y/Multi-Basalt", "Multi-7B").files], ["Multi-7B-MXFP4.basalt"])

    def test_pick_pack_follows_the_documented_pack_order_not_the_largest_file(self):
        # Qwen4-35B-A3B's documented packs list NVFP4 first (the page's default, smallest first); the repository's
        # larger MXFP8 file must not win just by being larger
        self.assertEqual([f.name for f in pick_pack("q/Quant-Basalt", "Qwen4-35B-A3B").files],
                         ["Qwen4-35B-A3B-NVFP4.basalt"])

    def test_pick_pack_lists_the_parts_of_a_pack_in_order(self):
        # a pack in parts is its -01 and the parts after it without a gap: a stray 04 with no 03 is not a pack
        self.assertEqual([f[:2] for f in pick_pack("z/Parts-Basalt", "Parts-Model").files],
                         [("Parts-Model-01.basalt", 64), ("Parts-Model-02.basalt", 32)])

    def test_a_missing_repository_is_404(self):
        with self.assertRaises(DownloadError) as e:
            pick_pack("missing", "Alpha-Model")
        self.assertEqual(e.exception.status, 404)

    def test_a_download_streams_to_the_target_and_renames_it(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            started = mgr.start("Alpha-Model", "x/Alpha-Basalt", REVISION, tmp)
            self.assertEqual(started["file"], "Alpha-Model-NVFP4.basalt")
            rec = wait_state(mgr, "Alpha-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done")
            self.assertEqual(rec["done"], 4096)
            self.assertEqual((Path(tmp) / "Alpha-Model-NVFP4.basalt").read_bytes(), b"a" * 4096)
            self.assertFalse((Path(tmp) / "Alpha-Model-NVFP4.basalt.part").exists())

    def test_a_pack_in_parts_is_promoted_when_every_part_is_whole(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            started = mgr.start("Parts-Model", "z/Parts-Basalt", REVISION, tmp)
            self.assertEqual((started["file"], started["size"]), ("Parts-Model-01.basalt", 96))
            rec = wait_state(mgr, "Parts-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done", rec)
            self.assertEqual((rec["done"], rec["total"]), (96, 96))
            self.assertEqual((Path(tmp) / "Parts-Model-01.basalt").read_bytes(), b"1" * 64)
            self.assertEqual((Path(tmp) / "Parts-Model-02.basalt").read_bytes(), b"2" * 32)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()),
                             ["Parts-Model-01.basalt", "Parts-Model-02.basalt"], "no .part or sidecar stays")

    def test_a_pack_in_parts_with_its_first_part_in_place_finishes_the_rest(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Parts-Model-01.basalt").write_bytes(b"1" * 64)
            mgr.start("Parts-Model", "z/Parts-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Parts-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done", rec)
            self.assertEqual((rec["done"], rec["total"]), (96, 96))
            self.assertEqual((Path(tmp) / "Parts-Model-01.basalt").read_bytes(), b"1" * 64)
            self.assertEqual((Path(tmp) / "Parts-Model-02.basalt").read_bytes(), b"2" * 32)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()),
                             ["Parts-Model-01.basalt", "Parts-Model-02.basalt"])

    def test_a_pack_in_parts_promotes_its_first_part_last(self):
        # the catalog names a pack by its -01: the promotion renames it last, so a crash mid-promotion never leaves
        # the page a first part whose rest is still a .part
        real, order = os.replace, []

        def spy(src, dst, *args):
            if str(dst).endswith(".basalt"):
                order.append(Path(dst).name)
            return real(src, dst, *args)

        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("os.replace", spy):
                mgr.start("Parts-Model", "z/Parts-Basalt", REVISION, tmp)
                rec = wait_state(mgr, "Parts-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done", rec)
            self.assertEqual(order, ["Parts-Model-02.basalt", "Parts-Model-01.basalt"])

    def test_a_cancel_during_the_promotion_is_not_dropped(self):
        mgr, out = Manager(), {}
        with tempfile.TemporaryDirectory() as tmp:
            entered, release = threading.Event(), threading.Event()
            real = os.replace

            def slow(src, dst, *args):
                if str(dst).endswith("Parts-Model-02.basalt"):
                    entered.set()
                    release.wait(10)
                return real(src, dst, *args)

            def do_cancel():
                out["cancelled"] = mgr.cancel("Parts-Model")

            with mock.patch("os.replace", slow):
                mgr.start("Parts-Model", "z/Parts-Basalt", REVISION, tmp)
                self.assertTrue(entered.wait(10), "the promotion started")
                worker = threading.Thread(target=do_cancel)
                worker.start()
                threading.Event().wait(0.2)       # let the cancel reach the record
                release.set()
                worker.join(10)
            rec = wait_state(mgr, "Parts-Model", ("done", "cancelled", "failed"))
            if out.get("cancelled"):
                self.assertEqual(rec["state"], "cancelled", "a cancel accepted during the promotion is honoured")
            else:
                self.assertEqual(rec["state"], "done", "a refused cancel leaves the finished pack")

    def test_an_interrupted_promotion_resumes_into_a_whole_pack(self):
        # a run stopped after renaming -02 and before -01: the next run promotes only what is still a .part and
        # finishes without a failed-retry loop
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Parts-Model-02.basalt").write_bytes(b"2" * 32)
            self._seed_part(tmp, "Parts-Model-01.basalt", "z/Parts-Basalt", b"1" * 64)
            mgr.start("Parts-Model", "z/Parts-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Parts-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done", rec)
            self.assertEqual((Path(tmp) / "Parts-Model-01.basalt").read_bytes(), b"1" * 64)
            self.assertEqual((Path(tmp) / "Parts-Model-02.basalt").read_bytes(), b"2" * 32)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()),
                             ["Parts-Model-01.basalt", "Parts-Model-02.basalt"])

    def test_a_part_in_place_drops_a_partial_file_beside_it(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Parts-Model-01.basalt").write_bytes(b"1" * 64)
            stale = self._seed_part(tmp, "Parts-Model-01.basalt", "z/Parts-Basalt", b"s" * 10)
            mgr.start("Parts-Model", "z/Parts-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Parts-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done", rec)
            self.assertFalse(stale.exists())
            self.assertFalse(stale.with_name(stale.name + ".json").exists())

    def test_a_paused_pack_in_parts_promotes_no_part_until_all_are_whole(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            mgr.start("Parts2-Model", "w/Parts2-Basalt", REVISION, tmp)
            part2 = Path(tmp) / "Parts2-Model-02.basalt.part"
            wait_until("part 2 starts", lambda: part2.exists(), timeout=10.0)
            mgr.pause("Parts2-Model")
            rec = wait_state(mgr, "Parts2-Model", ("paused", "failed", "done"))
            self.assertEqual(rec["state"], "paused", rec)
            self.assertEqual([p.name for p in Path(tmp).iterdir() if p.name.endswith(".basalt")], [],
                             "a pack in parts is whole or it is not on disk")
            self.assertTrue((Path(tmp) / "Parts2-Model-01.basalt.part").exists())
            mgr.resume("Parts2-Model")
            rec = wait_state(mgr, "Parts2-Model", ("done", "failed"), timeout=20.0)
            self.assertEqual(rec["state"], "done", rec)
            self.assertEqual((Path(tmp) / "Parts2-Model-01.basalt").read_bytes(), b"p" * 64)
            self.assertEqual((Path(tmp) / "Parts2-Model-02.basalt").read_bytes(), FakeHF.range_body)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()),
                             ["Parts2-Model-01.basalt", "Parts2-Model-02.basalt"])

    def test_a_failed_download_keeps_the_part_for_a_resume(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            mgr.start("Broken-Model", "x/Broken-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Broken-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "failed")
            self.assertIn("ended at 10 of 100000", rec["error"] or "")
            part = Path(tmp) / "Broken-Model.basalt.part"
            self.assertEqual(part.read_bytes(), b"b" * 10)
            self.assertTrue(part.with_name(part.name + ".json").is_file())
            self.assertFalse((Path(tmp) / "Broken-Model.basalt").exists())

    def test_a_200_shorter_than_the_listed_size_is_not_promoted(self):
        # the listing promised 4096 bytes; an origin announcing 1000 is refused before it streams into a part
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            mgr.start("Short-Model", "x/Short-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Short-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "failed", rec)
            self.assertIn("announced 1000 bytes from byte 0 but the listing says 4096", rec["error"] or "")
            self.assertFalse((Path(tmp) / "Short-Model.basalt").exists())
            self.assertFalse((Path(tmp) / "Short-Model.basalt.part").exists())

    def test_a_resumed_range_shorter_than_the_listing_fails(self):
        # the part can be continued, but the origin's range total is shorter than the listing promised
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            FakeHF.range_body = b"r" * 1000
            self._seed_part(tmp, "Range-Model.basalt", "x/Range-Basalt", b"r" * 100)
            mgr.start("Range-Model", "x/Range-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Range-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "failed", rec)
            self.assertIn("announced 1000 bytes from byte 100 but the listing says 4194304", rec["error"] or "")
            self.assertFalse((Path(tmp) / "Range-Model.basalt").exists())
            self.assertEqual((Path(tmp) / "Range-Model.basalt.part").read_bytes(), b"r" * 100)

    def test_a_416_whole_part_shorter_than_the_listing_fails(self):
        # the origin has nothing after the part, and all it has is shorter than the listed size
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            FakeHF.range_body = b"r" * 1000
            self._seed_part(tmp, "Range-Model.basalt", "x/Range-Basalt", b"r" * 1000)
            mgr.start("Range-Model", "x/Range-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Range-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "failed", rec)
            self.assertIn("announced 1000 bytes from byte 0 but the listing says 4194304", rec["error"] or "")
            self.assertFalse((Path(tmp) / "Range-Model.basalt").exists())

    def test_a_response_announcing_more_than_the_listing_is_not_promoted(self):
        # the listing says 4096 bytes; the origin announces 8192 and is refused before it streams into a part
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            mgr.start("Loud-Model", "x/Loud-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Loud-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "failed", rec)
            self.assertIn("announced 8192 bytes from byte 0 but the listing says 4096", rec["error"] or "")
            self.assertFalse((Path(tmp) / "Loud-Model.basalt").exists())
            self.assertFalse((Path(tmp) / "Loud-Model.basalt.part").exists())

    def test_a_resumed_range_announcing_more_than_the_listing_is_not_promoted(self):
        # the same origin on a resume: its Content-Range total is 8192 while the listing still says 4096
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            self._seed_part(tmp, "Loud-Model.basalt", "x/Loud-Basalt", b"L" * 100)
            mgr.start("Loud-Model", "x/Loud-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Loud-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "failed", rec)
            self.assertIn("announced 8192 bytes from byte 100 but the listing says 4096", rec["error"] or "")
            self.assertFalse((Path(tmp) / "Loud-Model.basalt").exists())
            self.assertEqual((Path(tmp) / "Loud-Model.basalt.part").read_bytes(), b"L" * 100)

    def test_cancel_stops_the_stream_and_drops_the_part_file(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            mgr.start("Slow-Model", "x/Slow-Basalt", REVISION, tmp)
            wait_state(mgr, "Slow-Model", ("downloading",))
            self.assertTrue(mgr.cancel("Slow-Model"))
            rec = wait_state(mgr, "Slow-Model", ("cancelled", "failed", "done"))
            self.assertEqual(rec["state"], "cancelled")
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_a_cancel_during_the_pack_lookup_wins_over_a_pause(self):
        mgr, out = Manager(), {}
        with tempfile.TemporaryDirectory() as tmp:
            entered, release = threading.Event(), threading.Event()

            def slow_pick(repo, model_id, timeout=30.0):
                entered.set()
                release.wait(10)
                return one_file("Cancel-Model.basalt")

            part = Path(tmp) / "Cancel-Model.basalt.part"
            part.write_bytes(b"c" * 5)

            def start():
                try:
                    out["started"] = mgr.start("Cancel-Model", "x/Cancel-Basalt", REVISION, tmp)
                except Exception as e:  # noqa: BLE001 - the assertion below reports what the lookup ended in
                    out["error"] = e

            with mock.patch.object(pack_download, "pick_pack", side_effect=slow_pick):
                worker = threading.Thread(target=start)
                worker.start()
                self.assertTrue(entered.wait(5), "the pack lookup started")
                self.assertTrue(mgr.pause("Cancel-Model"), "a lookup can be paused")
                self.assertTrue(mgr.cancel("Cancel-Model"), "a lookup can be cancelled")
                release.set()
                worker.join(5)
            self.assertNotIn("error", out, str(out.get("error")))
            self.assertEqual(out["started"]["state"], "cancelled", "the cancel is not dropped behind the pause")
            rec = mgr.snapshot()["Cancel-Model"]
            self.assertEqual(rec["state"], "cancelled")
            self.assertFalse(part.exists(), "the partial file goes with the cancel")

    def test_a_cancel_during_a_failed_pack_lookup_keeps_the_download_cancelled(self):
        mgr, out = Manager(), {}
        with tempfile.TemporaryDirectory() as tmp:
            entered, release = threading.Event(), threading.Event()

            def failing_pick(repo, model_id, timeout=30.0):
                entered.set()
                release.wait(10)
                raise DownloadError("the pack is not in the repository", 404)

            def start():
                try:
                    out["started"] = mgr.start("Cancel-Model", "x/Cancel-Basalt", REVISION, tmp)
                except Exception as e:  # noqa: BLE001 - the assertion below reports what the lookup ended in
                    out["error"] = e

            with mock.patch.object(pack_download, "pick_pack", side_effect=failing_pick):
                worker = threading.Thread(target=start)
                worker.start()
                self.assertTrue(entered.wait(5), "the pack lookup started")
                self.assertTrue(mgr.cancel("Cancel-Model"), "a lookup can be cancelled")
                release.set()
                worker.join(5)
            self.assertNotIn("error", out, str(out.get("error")))
            self.assertEqual(out["started"]["state"], "cancelled", "the cancel wins over the lookup failure")
            rec = mgr.snapshot()["Cancel-Model"]
            self.assertEqual(rec["state"], "cancelled")
            self.assertIsNone(rec["error"], "a cancelled download reports no failure")

    def test_a_cancel_during_a_failed_lookup_drops_a_part_kept_by_an_earlier_failure(self):
        mgr, out = Manager(), {}
        with tempfile.TemporaryDirectory() as tmp:
            part = self._seed_part(tmp, "Failed-Model.basalt", "x/Failed-Basalt", b"p" * 5)
            with mock.patch.object(pack_download, "pick_pack", return_value=one_file("Failed-Model.basalt")), \
                    mock.patch.object(pack_download.Manager, "_fetch_part", side_effect=OSError("connection reset")):
                mgr.start("Failed-Model", "x/Failed-Basalt", REVISION, tmp)
                wait_state(mgr, "Failed-Model", ("failed",))
            self.assertTrue(part.exists(), "the failed download keeps its part")
            entered, release = threading.Event(), threading.Event()

            def failing_pick(repo, model_id, timeout=30.0):
                entered.set()
                release.wait(10)
                raise DownloadError("the pack is not in the repository", 404)

            def start():
                try:
                    out["started"] = mgr.start("Failed-Model", "x/Failed-Basalt", REVISION, tmp)
                except Exception as e:  # noqa: BLE001 - the assertion below reports what the lookup ended in
                    out["error"] = e

            with mock.patch.object(pack_download, "pick_pack", side_effect=failing_pick):
                worker = threading.Thread(target=start)
                worker.start()
                self.assertTrue(entered.wait(5), "the retry's pack lookup started")
                self.assertTrue(mgr.cancel("Failed-Model"), "the retry can be cancelled during the lookup")
                release.set()
                worker.join(5)
            self.assertNotIn("error", out, str(out.get("error")))
            self.assertEqual(out["started"]["state"], "cancelled")
            self.assertFalse(part.exists(), "the retry's cancel drops the part the earlier failure left")

    def test_a_retry_cannot_reserve_while_a_cancel_cleans_up(self):
        mgr, out = Manager(), {}
        with tempfile.TemporaryDirectory() as tmp:
            part = self._seed_part(tmp, "Clean-Model.basalt", "x/Clean-Basalt", b"p" * 5)
            mgr.records["Clean-Model"] = {"state": "resolving", "file": None, "done": 0, "total": None,
                                          "speed": 0, "error": None, "repo": "x/Clean-Basalt", "dir": tmp,
                                          "paused": False, "cancel": True, "lock": None,
                                          "pack": one_file("Clean-Model.basalt")}
            entered, release, finished = threading.Event(), threading.Event(), threading.Event()
            real_drop = pack_download._drop_part

            def slow_drop(path):
                entered.set()
                release.wait(10)
                return real_drop(path)

            def retry():
                try:
                    out["started"] = mgr.start("Clean-Model", "x/Clean-Basalt", REVISION, tmp)
                except Exception as e:  # noqa: BLE001 - the assertion below reports what the retry did
                    out["error"] = e
                finally:
                    finished.set()

            with mock.patch.object(pack_download, "_drop_part", side_effect=slow_drop), \
                    mock.patch.object(pack_download, "pick_pack", side_effect=DownloadError("not found", 404)):
                worker = threading.Thread(target=lambda: mgr._cancel_started("Clean-Model"))
                worker.start()
                self.assertTrue(entered.wait(5), "the cancel reached its cleanup")
                retry_worker = threading.Thread(target=retry)
                retry_worker.start()
                self.assertFalse(finished.wait(0.3), "the retry waits for the cancel's cleanup")
                release.set()
                worker.join(5)
                retry_worker.join(5)
            self.assertFalse(part.exists(), "the cancel cleaned the part up")
            self.assertIn("error", out, "after the cleanup the retry runs and reports its lookup failure")

    def test_a_cancel_cleans_up_even_when_the_part_cannot_be_removed(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(pack_download, "_drop_part", side_effect=OSError("read-only")):
                mgr.start("Slow-Model", "x/Slow-Basalt", REVISION, tmp)
                wait_state(mgr, "Slow-Model", ("downloading",))
                self.assertTrue(mgr.cancel("Slow-Model"))
                rec = wait_state(mgr, "Slow-Model", ("cancelled", "failed"))
                self.assertEqual(rec["state"], "cancelled", "a failed cleanup does not leave the record downloading")
                self.assertIsNone(rec["error"])

    def test_cancelling_a_paused_download_survives_a_failed_cleanup(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            part = Path(tmp) / "Paused-Model.basalt.part"
            part.write_bytes(b"p")
            mgr.records["Paused-Model"] = {"state": "paused", "file": "Paused-Model.basalt", "done": 1, "total": 2,
                                           "speed": 0, "error": None, "dir": tmp,
                                           "pack": one_file("Paused-Model.basalt", 2), "lock": None}
            with mock.patch.object(pack_download, "_drop_part", side_effect=OSError("read-only")):
                self.assertTrue(mgr.cancel("Paused-Model"))
            self.assertEqual(mgr.snapshot()["Paused-Model"]["state"], "cancelled")
            self.assertTrue(part.exists(), "the failed cleanup leaves the bytes behind")

    def test_a_cancel_during_lookup_survives_a_failed_cleanup(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            part = self._seed_part(tmp, "Clean-Model.basalt", "x/Clean-Basalt", b"p" * 5)
            mgr.records["Clean-Model"] = {"state": "resolving", "file": None, "done": 0, "total": None,
                                          "speed": 0, "error": None, "repo": "x/Clean-Basalt", "dir": tmp,
                                          "paused": False, "cancel": True, "lock": None,
                                          "pack": one_file("Clean-Model.basalt")}
            with mock.patch.object(pack_download, "_drop_part", side_effect=OSError("read-only")):
                self.assertTrue(mgr._cancel_started("Clean-Model"))
            self.assertEqual(mgr.snapshot()["Clean-Model"]["state"], "cancelled")
            self.assertTrue(part.exists())

    def test_one_download_at_a_time(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            mgr.start("Slow-Model", "x/Slow-Basalt", REVISION, tmp)
            try:
                with self.assertRaises(DownloadError) as e:
                    mgr.start("Alpha-Model", "x/Alpha-Basalt", REVISION, tmp)
                self.assertEqual(e.exception.status, 409)
            finally:
                mgr.cancel("Slow-Model")
                wait_state(mgr, "Slow-Model", ("cancelled", "failed", "done"))

    def test_pause_keeps_the_part_and_resume_finishes_it(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            mgr.start("Range-Model", "x/Range-Basalt", REVISION, tmp)
            wait_until("the stream to have read some bytes",
                       lambda: (mgr.snapshot().get("Range-Model") or {}).get("done", 0) >= 2 * (1 << 20))
            self.assertTrue(mgr.pause("Range-Model"))
            rec = wait_state(mgr, "Range-Model", ("paused", "failed", "done"))
            self.assertEqual(rec["state"], "paused")
            part = Path(tmp) / "Range-Model.basalt.part"
            self.assertTrue(part.is_file())
            self.assertTrue(part.with_name(part.name + ".json").is_file())
            self.assertEqual(part.stat().st_size, rec["done"])
            self.assertLess(part.stat().st_size, 4194304)
            self.assertTrue(mgr.resume("Range-Model"))
            rec = wait_state(mgr, "Range-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done")
            self.assertEqual(rec["done"], 4194304)
            self.assertEqual((Path(tmp) / "Range-Model.basalt").read_bytes(), b"r" * 4194304)
            self.assertFalse(part.exists())
            self.assertFalse(part.with_name(part.name + ".json").exists())
            self.assertTrue(any("bytes=" in (header or "") for _, header in FakeHF.ranges))
            self.assertFalse(mgr.pause("Range-Model"))
            self.assertFalse(mgr.resume("Range-Model"))

    def test_a_later_start_continues_a_part_of_the_same_commit(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            part = self._seed_part(tmp, "Alpha-Model-NVFP4.basalt", "x/Alpha-Basalt", b"a" * 1000)
            mgr.start("Alpha-Model", "x/Alpha-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Alpha-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done")
            self.assertEqual(rec["done"], 4096)
            self.assertEqual((Path(tmp) / "Alpha-Model-NVFP4.basalt").read_bytes(), b"a" * 4096)
            self.assertTrue(any(header and "bytes=1000-" in header for _, header in FakeHF.ranges))
            self.assertEqual(list(Path(tmp).glob("*.json")), [])

    def test_a_part_without_its_record_is_read_again(self):
        # a .part from an older server has no sidecar: its bytes cannot be tied to a file, so all are replaced
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            part = Path(tmp) / "Alpha-Model-NVFP4.basalt.part"
            part.write_bytes(b"x" * 1000)
            mgr.start("Alpha-Model", "x/Alpha-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Alpha-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done")
            self.assertEqual((Path(tmp) / "Alpha-Model-NVFP4.basalt").read_bytes(), b"a" * 4096)
            self.assertEqual(FakeHF.ranges, [])

    def test_a_part_of_another_commit_is_read_again(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            self._seed_part(tmp, "Alpha-Model-NVFP4.basalt", "x/Alpha-Basalt", b"x" * 1000, revision="f" * 40)
            mgr.start("Alpha-Model", "x/Alpha-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Alpha-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done")
            self.assertEqual((Path(tmp) / "Alpha-Model-NVFP4.basalt").read_bytes(), b"a" * 4096)
            self.assertEqual(FakeHF.ranges, [])

    def test_an_origin_without_range_restarts_from_zero(self):
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            self._seed_part(tmp, "NoRange-Model.basalt", "x/NoRange-Basalt", b"x" * 100)
            FakeHF.honor_range = False
            mgr.start("NoRange-Model", "x/NoRange-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "NoRange-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done")
            self.assertEqual(rec["done"], 4096)
            self.assertEqual((Path(tmp) / "NoRange-Model.basalt").read_bytes(), b"n" * 4096)

    def test_a_redirect_to_another_scheme_drops_the_token_on_the_same_host(self):
        handler = pack_download._SafeRedirects()
        req = urllib.request.Request("http://huggingface.co/old", headers={"Authorization": "Bearer secret"})
        across = handler.redirect_request(req, None, 302, "Found", {}, "https://huggingface.co/new")
        self.assertIsNotNone(across)
        self.assertIsNone(across.get_header("Authorization"))
        same = handler.redirect_request(req, None, 302, "Found", {}, "http://huggingface.co/new")
        self.assertIsNotNone(same)
        self.assertEqual(same.get_header("Authorization"), "Bearer secret")
        self.assertEqual(pack_download._origin("https://huggingface.co:443/x"),
                         pack_download._origin("https://huggingface.co/y"))

    def test_concurrent_first_requests_create_one_download_manager(self):
        from serve.startup import Shared
        shared = Shared([])
        self.assertTrue(hasattr(shared, "pack_downloads_lock"))
        real = pack_download.Manager
        created = []

        class SlowManager(real):
            def __init__(self):
                time.sleep(0.03)                 # widen the check-then-create window an unlocked call would lose
                created.append(self)
                super().__init__()

        pack_download.Manager = SlowManager
        self.addCleanup(setattr, pack_download, "Manager", real)
        barrier = threading.Barrier(8)
        got: list = [None] * 8
        errors: list = []

        def worker(i):
            try:
                barrier.wait(timeout=5)
                got[i] = pack_download.manager_for(shared)
            except Exception as e:  # noqa: BLE001 - surfaced by the assertions below
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(len(created), 1)
        self.assertTrue(all(item is created[0] for item in got))
        self.assertIs(shared.pack_downloads, created[0])

    def test_the_token_is_not_carried_to_another_host_on_a_redirect(self):
        seen: dict = {}

        class Echo(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen["auth"] = self.headers.get("Authorization")
                body = b"ok"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        echo = FakeHF(("127.0.0.1", 0), Echo)
        threading.Thread(target=echo.serve_forever, daemon=True).start()
        self.addCleanup(echo.shutdown)
        self.addCleanup(echo.server_close)
        FakeHF.redirect_to = f"http://127.0.0.1:{echo.server_address[1]}/pack"
        self.addCleanup(setattr, FakeHF, "redirect_to", "")
        previous = os.environ.get("HF_TOKEN")
        os.environ["HF_TOKEN"] = "t0k3n"
        self.addCleanup(lambda: os.environ.__setitem__("HF_TOKEN", previous) if previous else os.environ.pop("HF_TOKEN", None))
        mgr = Manager()
        with tempfile.TemporaryDirectory() as tmp:
            mgr.start("Redirect-Model", "x/Redirect-Basalt", REVISION, tmp)
            rec = wait_state(mgr, "Redirect-Model", ("done", "failed"))
            self.assertEqual(rec["state"], "done")
            self.assertEqual((Path(tmp) / "Redirect-Model.basalt").read_bytes(), b"ok")
        self.assertIsNone(seen.get("auth"))


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from serve.engine.mock import MockEngine
        from serve.frontend import ChatTemplate
        from serve.handler import serve
        from serve.service import Service
        from serve.util.text import ByteTokenizer

        tok = ByteTokenizer()
        engine = MockEngine(tok, "ok", max_context=2048)
        cls.svc = Service(engine, tok, ChatTemplate.from_file(ROOT / "serve/chat_template.jinja"))
        cls.httpd = serve(cls.svc, port=0)
        cls.base = "http://127.0.0.1:" + str(cls.httpd.server_address[1])

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _post(self, path, body, content_type="application/json"):
        data = json.dumps(body).encode() if not isinstance(body, bytes) else body
        req = urllib.request.Request(self.base + path, data=data, method="POST",
                                     headers={"Content-Type": content_type, "Origin": self.base,
                                              "Sec-Fetch-Site": "same-origin"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_the_downloads_route_is_empty_before_any_download(self):
        with urllib.request.urlopen(self.base + "/api/model-catalog/downloads", timeout=30) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(json.loads(r.read()), {"downloads": {}})

    def test_an_unknown_model_is_404(self):
        code, body = self._post("/api/model-catalog/download", {"model": "No-Such-Model", "revision": REVISION})
        self.assertEqual(code, 404)
        self.assertIn("No-Such-Model", body["error"]["message"])

    def test_a_model_without_a_published_pack_is_400(self):
        code, body = self._post("/api/model-catalog/download", {"model": "GLM-5.3-Flash", "revision": REVISION})
        self.assertEqual(code, 400)
        self.assertIn("no published pack", body["error"]["message"])

    def test_a_cancel_needs_a_running_download(self):
        code, body = self._post("/api/model-catalog/download/cancel", {"model": "Alpha-Model"})
        self.assertEqual(code, 409)

    def test_a_pause_needs_a_running_download(self):
        code, body = self._post("/api/model-catalog/download/pause", {"model": "Alpha-Model"})
        self.assertEqual(code, 409)
        self.assertIn("no download", body["error"]["message"])

    def test_a_resume_needs_a_paused_download(self):
        code, body = self._post("/api/model-catalog/download/resume", {"model": "Alpha-Model"})
        self.assertEqual(code, 409)
        self.assertIn("no paused download", body["error"]["message"])

    def test_a_download_needs_a_json_body(self):
        code, _ = self._post("/api/model-catalog/download", b"model=Alpha", content_type="text/plain")
        self.assertEqual(code, 415)


if __name__ == "__main__":
    unittest.main()
