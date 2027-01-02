"""What a pack download checks before it starts and before its file counts as a pack: the hash, the space, the folder it
stays in, the one process that writes it, and who may ask for it."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from collections import namedtuple
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from serve import model_catalog, pack_download  # noqa: E402
from serve.pack_download import DownloadError, Manager, look_up, pick_pack  # noqa: E402
from serve.tests.test_pack_download import REVISION, FakeHandler, FakeHF, wait_state  # noqa: E402
from serve.util import file_lock  # noqa: E402
from serve.tests import test_salty_api as salty  # noqa: E402

BODY = b"c" * 4096
NAME = "Check-Model.basalt"
SHA = hashlib.sha256(BODY).hexdigest()
Usage = namedtuple("Usage", "total used free")


class CheckHF(FakeHF):
    listing: list = []                     # what the repository's tree answers
    body = BODY                            # what its file's address answers
    asked: list = []                       # every path asked for
    chunked = False                        # the file is sent without a length
    revision = REVISION                    # the commit its main branch is on


class CheckHandler(FakeHandler):
    def do_GET(self):
        CheckHF.asked.append(self.path)
        if self.path == "/api/models/x/Check-Basalt/revision/main":
            return self._json({"sha": CheckHF.revision})
        if self.path == f"/api/models/x/Check-Basalt/tree/{CheckHF.revision}":
            body = json.dumps(CheckHF.listing).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        if self.path.startswith(f"/x/Check-Basalt/resolve/{CheckHF.revision}/"):
            if CheckHF.chunked:
                self.send_response(200)
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                return self.wfile.write(CheckHF.body)
            return self._body(CheckHF.body)
        return super().do_GET()


def listed(path=NAME, size=len(BODY), sha256=SHA):
    return {"type": "file", "path": path, "size": size, "oid": "1" * 40, "lfs": {"oid": sha256, "size": size}}


class Origin(unittest.TestCase):
    def setUp(self):
        CheckHF.listing, CheckHF.body, CheckHF.asked, CheckHF.chunked = [listed()], BODY, [], False
        CheckHF.revision = REVISION
        FakeHF.ranges, FakeHF.honor_range, FakeHF.range_body = [], True, b"r" * 4194304
        server = CheckHF(("127.0.0.1", 0), CheckHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.origin = f"http://127.0.0.1:{server.server_address[1]}"
        patch = mock.patch.object(pack_download, "HF_ORIGIN", self.origin)
        patch.start()
        self.addCleanup(patch.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "packs"
        self.folder.mkdir()
        self.mgr = Manager()

    def start(self, revision=REVISION):
        return self.mgr.start("Check-Model", "x/Check-Basalt", revision, self.folder)

    def finish(self):
        self.start()
        return wait_state(self.mgr, "Check-Model", ("done", "failed"))

    def leave_part(self, body=BODY[:1000], sha256=SHA, name=NAME):
        part = self.folder / (name + ".part")
        part.write_bytes(body)
        pack_download._save_meta(part, sha256)
        return part

    def broken_off(self):
        """A download that got a part and failed."""
        part = self.leave_part()
        with mock.patch.object(pack_download._OPENER, "open", side_effect=self.only_the_listing):
            self.assertEqual(self.finish()["state"], "failed")
        return part

    @staticmethod
    def only_the_listing(request, timeout, real=pack_download._OPENER.open):
        if "/resolve/" in request.full_url:
            raise ConnectionResetError(104, "Connection reset by peer")
        return real(request, timeout=timeout)

    def files(self):
        return sorted(p.name for p in self.folder.iterdir())

    def refused(self, status, text):
        with self.assertRaises(DownloadError) as e:
            self.start()
        self.assertEqual(e.exception.status, status)
        self.assertIn(text, str(e.exception))
        self.assertIn(text, self.mgr.snapshot()["Check-Model"]["error"])


class Hash(Origin):
    def test_the_file_is_asked_for_at_the_commit_that_was_listed(self):
        self.assertEqual(self.finish()["state"], "done")
        self.assertEqual(self.files(), [NAME])
        self.assertEqual(CheckHF.asked, ["/api/models/x/Check-Basalt/revision/main",
                                         f"/api/models/x/Check-Basalt/tree/{REVISION}",
                                         f"/x/Check-Basalt/resolve/{REVISION}/{NAME}?download=true"])

    def test_bytes_of_another_hash_are_dropped(self):
        CheckHF.body = b"d" * len(BODY)
        rec = self.finish()
        self.assertEqual(rec["state"], "failed")
        self.assertIn(f"{NAME} does not match the SHA-256", rec["error"])
        self.assertEqual(self.files(), [])

    def test_a_kept_part_counts_in_the_hash(self):
        for kept, state in ((BODY[:1000], "done"), (b"?" * 1000, "failed"), (b"?" * len(BODY), "failed")):
            with self.subTest(kept=kept[:1], size=len(kept)):
                part = self.folder / (NAME + ".part")
                part.write_bytes(kept)
                pack_download._save_meta(part, SHA)
                self.assertEqual(self.finish()["state"], state)
                self.assertEqual(self.files(), [NAME] if state == "done" else [])
                (self.folder / NAME).unlink(missing_ok=True)

    def test_a_file_without_a_published_hash_or_size_is_refused_and_says_so(self):
        plain = {"type": "file", "path": NAME, "size": len(BODY), "oid": "1" * 40}
        for row, what in ((plain, "SHA-256"), (listed(sha256="short"), "SHA-256"), (listed(sha256=None), "SHA-256"),
                          (listed(size=0), "size"), (listed(size=None), "size")):
            with self.subTest(row=row):
                CheckHF.listing = [row]
                self.refused(502, f"publishes no {what} for {NAME}")
                with self.assertRaises(DownloadError):
                    look_up("x/Check-Basalt", "Check-Model", self.folder)
                self.assertEqual(self.files(), [])
        self.assertFalse([path for path in CheckHF.asked if "/resolve/" in path])

    def test_a_part_in_place_has_to_be_the_published_one(self):
        two = b"2" * 64
        CheckHF.listing = [listed("Check-Model-01.basalt"), listed("Check-Model-02.basalt", 64, hashlib.sha256(two).hexdigest())]
        (self.folder / "Check-Model-02.basalt").write_bytes(b"?" * 64)
        rec = self.finish()
        self.assertEqual(rec["state"], "failed")
        self.assertIn("Check-Model-02.basalt is not the file Hugging Face publishes", rec["error"])
        self.assertFalse((self.folder / "Check-Model-01.basalt").exists())
        (self.folder / "Check-Model-02.basalt").write_bytes(two)
        self.assertEqual(self.finish()["state"], "done")

    def test_more_bytes_than_listed_stop_the_download(self):
        CheckHF.chunked, CheckHF.body = True, BODY * 3
        self.assertIn("more than the 4096 bytes", self.finish()["error"])
        self.assertNotIn(NAME, self.files())
        self.assertLessEqual((self.folder / (NAME + ".part")).stat().st_size, len(BODY))

    def test_a_repository_that_moved_on_is_asked_about_again(self):
        with self.assertRaises(DownloadError) as e:
            self.start("f" * 40)
        self.assertEqual(e.exception.status, 409)
        self.assertEqual(self.files(), [])

    def test_a_redirect_away_from_https_is_refused(self):
        request = urllib.request.Request("https://huggingface.co/a")
        with self.assertRaises(DownloadError):
            pack_download._SafeRedirects().redirect_request(request, None, 302, "Found", {}, "http://huggingface.co/a")


class Space(Origin):
    def short(self, free):
        return mock.patch.object(pack_download.shutil, "disk_usage", return_value=Usage(1 << 40, 0, free))

    def test_a_full_disk_is_told_before_anything_is_written(self):
        with self.short(4000):
            self.refused(507, f"not enough disk space in {self.folder}: {NAME} needs 0.0 MiB")
            with self.assertRaises(DownloadError) as e:
                look_up("x/Check-Basalt", "Check-Model", self.folder)
        self.assertEqual(e.exception.status, 507)
        self.assertEqual(self.files(), [])
        self.assertFalse([path for path in CheckHF.asked if "/resolve/" in path])

    def test_bytes_kept_from_an_earlier_run_need_no_space(self):
        part = self.folder / (NAME + ".part")
        part.write_bytes(BODY[:4000])
        pack_download._save_meta(part, SHA)
        with self.short(100):
            self.assertEqual(self.finish()["state"], "done")

    def test_a_resume_checks_the_space_and_stays_paused(self):
        self.mgr.start("Slow-Model", "x/Slow-Basalt", REVISION, self.folder)
        self.assertTrue(self.mgr.pause("Slow-Model"))
        wait_state(self.mgr, "Slow-Model", ("paused",))
        with self.short(1000), self.assertRaises(DownloadError) as e:
            self.mgr.resume("Slow-Model")
        self.assertEqual(e.exception.status, 507)
        self.assertEqual(self.mgr.snapshot()["Slow-Model"]["state"], "paused")
        self.assertTrue(self.mgr.cancel("Slow-Model"))
        self.assertEqual(self.files(), [])

    def test_a_folder_that_cannot_be_written_is_told_before_the_network_is_asked(self):
        with mock.patch.object(pack_download.os, "access", return_value=False), self.assertRaises(DownloadError) as e:
            look_up("x/Check-Basalt", "Check-Model", self.folder)
        self.assertIn(f"{self.folder} is not writable", str(e.exception))
        self.assertEqual(CheckHF.asked, [])

    def test_the_look_up_names_the_file_its_size_and_the_folder(self):
        folder = self.root / "new" / "packs"
        with self.short(1 << 30):
            self.assertEqual(look_up("x/Check-Basalt", "Check-Model", folder),
                             {"model": "Check-Model", "file": NAME, "size": len(BODY), "revision": REVISION,
                              "dir": str(folder), "free": 1 << 30})
        self.assertFalse(folder.exists(), "looking up writes nothing")


    def test_a_new_commit_that_leaves_the_file_as_it_was_keeps_the_part(self):
        self.leave_part(BODY[:4000])
        CheckHF.revision = "b" * 40
        with self.short(100):
            self.start("b" * 40)
            self.assertEqual(wait_state(self.mgr, "Check-Model", ("done", "failed"))["state"], "done")
        self.assertEqual([header for _, header in FakeHF.ranges], ["bytes=4000-"])

    def test_the_space_of_a_part_that_will_be_dropped_counts_as_free(self):
        part = self.leave_part(b"?" * (1 << 20), sha256="f" * 64)
        seen = []
        real = pack_download.Manager._fetch_part

        def fetch(*args):
            seen.append(part.exists())
            return real(*args)

        with self.short(1000), mock.patch.object(pack_download.Manager, "_fetch_part", fetch):
            self.assertEqual(self.finish()["state"], "done")
        self.assertEqual(seen, [False], "it is gone before the first byte is asked for")

    def test_a_full_disk_names_the_partial_files_there(self):
        self.leave_part(name="Other-Model.basalt")
        with self.short(1000):
            self.refused(507, "partial downloads there: Other-Model.basalt.part (")


class Failed(Origin):
    """What a failed download leaves, and what it must not hold up."""

    def test_a_cancel_drops_what_a_failed_download_left(self):
        part = self.broken_off()
        rec = self.mgr.snapshot()["Check-Model"]
        self.assertEqual(rec["error"], "Connection reset by peer")
        self.assertGreater(rec["kept"], 0)
        self.assertEqual(self.mgr.busy(), ["Check-Model"], "a folder change would leave the part behind unseen")
        self.assertTrue(part.exists())
        self.assertTrue(self.mgr.cancel("Check-Model"))
        self.assertEqual(self.files(), [])
        rec = self.mgr.snapshot()["Check-Model"]
        self.assertEqual((rec["state"], rec["kept"], self.mgr.busy()), ("cancelled", 0, []))

    def test_a_failure_that_left_nothing_has_nothing_to_cancel(self):
        CheckHF.body = b"d" * len(BODY)
        self.assertEqual(self.finish()["kept"], 0)
        self.assertFalse(self.mgr.cancel("Check-Model"))
        self.assertEqual(self.mgr.busy(), [])

    def test_an_unexpected_error_does_not_hold_up_the_next_download(self):
        for what in ("pick_pack", "_check_space", "_here"):
            with self.subTest(what=what):
                with mock.patch.object(pack_download, what, side_effect=RuntimeError("no")), self.assertRaises(RuntimeError):
                    self.start()
                rec = self.mgr.snapshot()["Check-Model"]
                self.assertEqual((rec["state"], rec["error"]), ("failed", "RuntimeError"))
                self.assertEqual(self.files(), [], "its lock is free again")
                self.mgr.start("Range-Model", "x/Range-Basalt", REVISION, self.folder)
                self.mgr.cancel("Range-Model")
                wait_state(self.mgr, "Range-Model", ("cancelled",))

    def test_a_folder_below_one_that_cannot_be_entered_gets_its_answer(self):
        with mock.patch.object(Path, "exists", side_effect=PermissionError(13, "Permission denied")):   # as Python 3.12 does
            with self.assertRaises(DownloadError) as e:
                look_up("x/Check-Basalt", "Check-Model", self.folder)
            self.assertEqual(str(e.exception), f"cannot write to {self.folder}: Permission denied")
            with self.assertRaisesRegex(ValueError, "cannot create .*: Permission denied"):
                model_catalog.checked_dir(str(self.folder))

    def test_a_cancel_after_the_download_paused_or_failed_still_counts(self):
        for stopped in (pack_download._Paused(), OSError(5, "Input/output error")):
            with self.subTest(stopped=stopped):
                def fetch(mgr, *args):
                    self.leave_part()
                    self.assertTrue(mgr.cancel("Check-Model"))
                    raise stopped

                with mock.patch.object(pack_download.Manager, "_fetch_part", fetch):
                    self.start()
                    wait_state(self.mgr, "Check-Model", ("cancelled",))
                self.assertEqual(self.files(), [])


class Token(Origin):
    def told(self, value, name="HF_TOKEN"):
        """Every text a start and a look-up give with the token `value`."""
        said = []
        with mock.patch.dict(os.environ, {"HF_TOKEN": "", "HUGGING_FACE_HUB_TOKEN": "", name: value}):
            for ask in (self.start, lambda: look_up("x/Check-Basalt", "Check-Model", self.folder)):
                try:
                    ask()
                except DownloadError as e:
                    said.append(str(e))
        return said + [json.dumps(self.mgr.snapshot())]

    def test_a_token_no_header_can_carry_is_named_and_not_shown(self):
        for name in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
            for value in ("hf_SECRET\nx", "hf_SECRET x", "hf_SECRET\u00e9", "hf_SECRET\x7f"):
                with self.subTest(name=name, value=value):
                    said = self.told(value, name)
                    self.assertEqual(len(said), 3)
                    for text in said:
                        self.assertIn(f"{name} holds a character", text)
                        self.assertNotIn("SECRET", text)
        self.assertEqual(CheckHF.asked, [])

    def test_a_newline_after_the_token_is_no_part_of_it(self):
        with mock.patch.dict(os.environ, {"HF_TOKEN": " hf_SECRET\n"}):
            self.assertEqual(pack_download._headers()["Authorization"], "Bearer hf_SECRET")
            self.assertEqual(self.finish()["state"], "done")

    def test_an_error_that_quotes_the_request_is_not_passed_on(self):
        quoting = ValueError("Invalid header value b'Bearer hf_SECRET'")
        with mock.patch.object(pack_download._OPENER, "open", side_effect=quoting):
            said = self.told("hf_SECRET")
            self.assertIn("could not reach Hugging Face: ValueError", said[0])
        pack = pick_pack("x/Check-Basalt", "Check-Model")
        with mock.patch.object(pack_download, "pick_pack", return_value=pack), \
                mock.patch.object(pack_download._OPENER, "open", side_effect=quoting):
            self.assertEqual(self.finish()["error"], "ValueError")
        self.assertNotIn("SECRET", "".join(said) + json.dumps(self.mgr.snapshot()))


class Parts(Origin):
    def test_a_pack_with_a_part_missing_is_no_pack(self):
        for names in (("-01", "-03"), ("-02",), ("-01", "-02", "-04")):
            with self.subTest(names=names):
                CheckHF.listing = [listed(f"Check-Model{n}.basalt") for n in names]
                self.refused(404, "has no whole pack for Check-Model: Check-Model" + names[0])
        CheckHF.listing.append(listed("Check-Model-FP8.basalt"))
        self.assertEqual([f.name for f in pick_pack("x/Check-Basalt", "Check-Model").files], ["Check-Model-FP8.basalt"])


@unittest.skipIf(os.name == "nt", "flock")
class Lock(Origin):
    def flock(self, act):
        import fcntl
        real = fcntl.flock

        def flock(f, how):
            act(f)
            real(f, how)
        return mock.patch.object(fcntl, "flock", flock)

    def test_a_folder_without_locks_says_so_and_still_deletes(self):
        def none(f):
            raise OSError(errno.ENOLCK, "No locks available")

        with self.flock(none):
            self.refused(507, "takes no lock file, which a download needs: No locks available")
            with pack_download.claimed(self.folder, NAME):
                pass
        self.assertEqual(self.files(), [])

    def test_a_held_lock_is_a_held_lock(self):
        for code in (errno.EAGAIN, errno.EACCES):
            def held(f, code=code):
                raise OSError(code, "held")
            with self.flock(held):
                self.refused(409, "is being downloaded or deleted already")

    def test_a_lock_file_removed_before_it_was_locked_is_opened_again(self):
        path, opened = self.folder / (NAME + ".lock"), []

        def removed(f):
            opened.append(f.fileno())
            if len(opened) == 1:
                path.unlink()                   # the holder before released it between the open and the lock

        with self.flock(removed):
            f = file_lock.claim(path)
        self.assertEqual(len(opened), 2)
        self.assertTrue(os.path.samestat(os.fstat(f.fileno()), os.stat(path)))
        with self.assertRaises(BlockingIOError):
            file_lock.claim(path)
        file_lock.release(f)
        self.assertFalse(path.exists())


class Folder(Origin):
    def test_a_name_with_a_path_in_it_is_no_pack(self):
        for path in (f"../{NAME}", f"/etc/{NAME}", f"sub/{NAME}", f"..\\{NAME}", f"C:{NAME}", f"{NAME}:x.basalt", "Check-Model\n.basalt",
                     ".basalt", None, 5):
            with self.subTest(path=path):
                CheckHF.listing = [listed(path)]
                with self.assertRaises(DownloadError) as e:
                    pick_pack("x/Check-Basalt", "Check-Model")
                self.assertEqual(e.exception.status, 404)

    @unittest.skipIf(os.name == "nt", "symlinks need a right on Windows")
    def test_a_link_in_the_folder_is_replaced_and_not_written_through(self):
        outside = self.root / "outside"
        outside.write_bytes(BODY[:1000])
        for name in (NAME + ".part", NAME + ".part.json.tmp", NAME + ".lock"):
            (self.folder / name).symlink_to(outside)
        self.assertEqual(self.finish()["state"], "done")
        self.assertEqual(outside.read_bytes(), BODY[:1000])
        self.assertEqual(self.files(), [NAME])
        self.assertFalse((self.folder / NAME).is_symlink())

    @unittest.skipIf(os.name == "nt", "symlinks need a right on Windows")
    def test_a_link_put_there_after_the_checks_is_not_opened(self):
        outside = self.root / "outside"
        outside.write_bytes(b"mine")
        real = pack_download._save_meta

        def save(part, sha256):
            real(part, sha256)
            part.symlink_to(outside)

        with mock.patch.object(pack_download, "_save_meta", save):
            self.assertEqual(self.finish()["state"], "failed")
        self.assertEqual(outside.read_bytes(), b"mine")
        self.assertNotIn(NAME, self.files())

    def test_a_folder_name_that_is_no_utf8_is_refused_and_leaves_nothing(self):
        name = str(self.root / "x\udcff")
        with self.assertRaisesRegex(ValueError, "written as UTF-8"):
            model_catalog.checked_dir(name)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["packs"])
        with self.assertRaises(ValueError):
            model_catalog.write_settings(self.folder / "s.json", {"model_dir": name})
        self.assertEqual(self.files(), [])


OTHER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from serve import pack_download
pack_download.HF_ORIGIN = sys.argv[2]
mgr = pack_download.Manager()
mgr.start("Range-Model", "x/Range-Basalt", sys.argv[3], sys.argv[4])
while (now := mgr.snapshot()["Range-Model"])["state"] == "downloading" and now["done"] < 1 << 20:
    time.sleep(0.01)
print(now["state"], flush=True)
sys.stdin.read()
"""


class TwoProcesses(Origin):
    @contextlib.contextmanager
    def other(self):
        """Another server process in the middle of the same download."""
        p = subprocess.Popen([sys.executable, "-c", OTHER, str(ROOT), self.origin, REVISION, str(self.folder)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(p.stdout.readline(), "downloading\n")
            yield p
        finally:
            p.kill()
            p.communicate()

    def begin(self):
        return self.mgr.start("Range-Model", "x/Range-Basalt", REVISION, self.folder)

    def test_one_process_writes_a_pack_and_the_next_continues_it(self):
        FakeHF.range_body = bytes(range(256)) * (16 << 10)
        with self.other() as p:
            with self.assertRaises(DownloadError) as e:
                self.begin()
            self.assertEqual(e.exception.status, 409)
            self.assertIn("is being downloaded", str(e.exception))
            self.assertTrue((self.folder / "Range-Model.basalt.part").exists(), "the refused one touches nothing")
            with self.assertRaises(DownloadError), pack_download.claimed(self.folder, "Range-Model.basalt"):
                self.fail("a delete waits for the download too")
            p.send_signal(signal.SIGTERM if os.name == "nt" else signal.SIGKILL)
            p.wait()
            FakeHF.ranges = []
            self.begin()                        # a killed process holds nothing
            self.assertEqual(wait_state(self.mgr, "Range-Model", ("done", "failed"))["state"], "done")
        self.assertEqual((self.folder / "Range-Model.basalt").read_bytes(), FakeHF.range_body)
        self.assertEqual(len(FakeHF.ranges), 1, "it went on where the other one stopped")
        self.assertEqual(self.files(), ["Range-Model.basalt"])

    def test_cancelling_a_paused_download_leaves_the_part_another_process_took_over(self):
        self.begin()
        self.assertTrue(self.mgr.pause("Range-Model"))
        wait_state(self.mgr, "Range-Model", ("paused",))
        with self.other():
            with self.assertRaises(DownloadError):
                self.mgr.resume("Range-Model")
            self.assertTrue(self.mgr.cancel("Range-Model"))
            self.assertTrue((self.folder / "Range-Model.basalt.part").exists())


class Access(unittest.TestCase):
    """Who may fill the disk, delete a pack and move the folder: stricter than saving the config."""
    setUp, start, post, from_lan, LAN = (getattr(salty.Changes, name) for name in
                                          ("setUp", "start", "post", "from_lan", "LAN"))
    STORE = [("/api/model-catalog/download/check", {"model": "none"}, 404),
             ("/api/model-catalog/download", {"model": "none", "revision": REVISION}, 404),
             ("/api/model-catalog/download/pause", {"model": "none"}, 409),
             ("/api/model-catalog/download/resume", {"model": "none"}, 409),
             ("/api/model-catalog/download/cancel", {"model": "none"}, 409),
             ("/api/model-catalog/dir", {"dir": "relative"}, 400),
             ("/api/model-catalog/delete", {"path": "/none/a.basalt", "confirm": "a.basalt"}, 404)]

    def each(self, want, **kw):
        for path, body, allowed in self.STORE:
            with self.subTest(path=path, **kw):
                status, got = self.post(path, body, **kw)
                self.assertEqual(status, allowed if want is None else want, got)

    def test_without_a_key_only_this_machine(self):
        self.start()
        self.each(None)
        self.each(403, **self.from_lan())
        self.each(403, **self.from_lan("8.8.8.8"))
        self.each(403, X_Forwarded_For="127.0.0.1")
        self.each(403, Host="evil.example", Origin="http://evil.example")
        status, got = self.post("/api/model-catalog/config", {"path": "/none/a.basalt"}, **self.from_lan())
        self.assertEqual(status, 404, got)             # adding to the config is a config save, which a private network may do

    def test_with_a_key_whoever_has_it(self):
        self.start(api_key="k")
        self.each(401)
        self.each(401, Authorization="Bearer wrong", **self.from_lan())
        self.each(None, Authorization="Bearer k", **self.from_lan())

    def test_only_the_servers_own_page(self):
        self.start(api_key="k", cors_origins=["*"], trusted_origins=["http://nas.lan"])
        for origin in ("http://nas.lan", "https://evil.example", "null"):
            self.each(403, Authorization="Bearer k", Origin=origin)
        self.each(403, Authorization="Bearer k", drop=("Origin",))

    def test_a_delete_names_its_file(self):
        self.start()
        pack = self.path.parent / "Stray-Pack.basalt"
        pack.write_bytes(b"x")
        self.httpd.router.shared.model_dir = pack.parent
        self.httpd.router.shared.settings_file = str(self.path.parent / "settings.json")
        for confirm in ({}, {"confirm": True}, {"confirm": "Other.basalt"}, {"confirm": ""}):
            status, got = self.post("/api/model-catalog/delete", {"path": str(pack), **confirm})
            self.assertEqual(status, 400)
            self.assertIn("Stray-Pack.basalt", got["error"]["message"])
            self.assertTrue(pack.exists())
        root, tail = pack.parent / "Two-Parts-01.basalt", pack.parent / "Two-Parts-02.basalt"
        root.write_bytes(b"x"), tail.write_bytes(b"x")
        self.assertIn("its other parts go with it: Two-Parts-02.basalt",
                      self.post("/api/model-catalog/delete", {"path": str(root)})[1]["error"]["message"])
        self.assertTrue(root.exists() and tail.exists())
        with pack_download.claimed(pack.parent, pack.name):
            self.assertEqual(self.post("/api/model-catalog/delete", {"path": str(pack), "confirm": pack.name})[0], 409)
        self.assertTrue(pack.exists())
        self.assertEqual(self.post("/api/model-catalog/delete", {"path": str(pack), "confirm": pack.name})[0], 200)
        self.assertFalse(pack.exists())
        self.assertFalse(list(pack.parent.glob("*.lock")))

    def test_a_download_needs_the_commit_its_check_named(self):
        self.start()
        for revision in ({}, {"revision": ""}, {"revision": 5}):
            self.assertEqual(self.post("/api/model-catalog/download", {"model": "Qwen3.8-27B", **revision})[0], 400)


if __name__ == "__main__":
    unittest.main()
