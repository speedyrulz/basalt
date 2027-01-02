"""Named API keys: the file they are kept in, making and revoking them on a running server, and one key's sessions, requests,
images and files kept from another's."""
import contextlib
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from serve.api_keys import ACTIVE_MAX, Caller, KeysChanged, NamedKeys, keys_path_of, scoped
from serve.config import build_parser, load_config_file
from serve.engine.errors import EngineDied, EngineStartError, GpuBusy
from serve.frontend import ChatTemplate
from serve.handler import serve
from serve.live import AnswerNowRefused, LiveRequests
from serve.service import Service
from serve.tests import test_answer_now, test_image_sources, test_startup
from serve.tests.support import free_port
from serve.tests.test_answer_now import SlowThinker
from serve.tests.test_image_ids import Vision
from serve.tests.test_image_ids import request as image_request
from serve.util.text import ByteTokenizer

ROOT = Path(__file__).resolve().parents[2]
CHAT = "/v1/chat/completions"


class TempKeys(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(os.path.realpath(tmp.name)) / "basalt.keys.json"


class KeysFile(TempKeys):
    def test_a_key_works_until_revoked_and_across_restarts(self):
        keys = NamedKeys(str(self.path))
        a, secret_a = keys.create("  laptop ")
        b, secret_b = keys.create("phone")
        self.assertEqual((a.name, a.revoked), ("laptop", None))
        self.assertNotEqual(secret_a, secret_b)
        for store in (keys, NamedKeys(str(self.path))):
            self.assertEqual(store.match(secret_a), Caller(a.id, "laptop", hashlib.sha256(secret_a.encode()).hexdigest(), 0))
            self.assertEqual(store.match(secret_b).key_id, b.id)
            for wrong in ("", "basalt-", secret_a[:-1], secret_a + " ", a.id, a.sha256, "clé"):
                self.assertIsNone(store.match(wrong))
        ended = keys.revoke(a.id)
        self.assertIsNotNone(ended.revoked)
        self.assertEqual(keys.revoke(a.id), ended)           # again: as it is
        self.assertIsNone(keys.revoke("key_" + "0" * 16))
        self.assertIsNone(keys.revoke(["x"]))
        for store in (keys, NamedKeys(str(self.path))):
            self.assertIsNone(store.match(secret_a))
            self.assertEqual(store.match(secret_b).key_id, b.id)
            self.assertEqual([k.name for k in store.keys], ["laptop", "phone"])
        self.assertEqual(keys.create("laptop")[0].name, "laptop")    # a revoked key's name is free

    def test_the_file_holds_no_key_and_is_its_owners_alone_from_the_start(self):
        modes, replace = [], os.replace

        def watched(tmp, path):
            modes.append(stat.S_IMODE(os.stat(tmp).st_mode))
            replace(tmp, path)
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        with mock.patch("serve.util.atomic_file.os.replace", side_effect=watched):
            _, secret = NamedKeys(str(self.path)).create("laptop")
        self.assertNotIn(secret.encode(), self.path.read_bytes())
        self.assertNotIn(secret.removeprefix("basalt-").encode(), self.path.read_bytes())
        if os.name != "nt":
            self.assertEqual(modes + [stat.S_IMODE(self.path.stat().st_mode)], [0o600, 0o600])
        self.assertEqual([p.name for p in self.path.parent.iterdir()], [self.path.name])

    def test_names_and_limits(self):
        keys = NamedKeys(str(self.path))
        for bad in (None, 5, "", "  ", "x" * 65, "a\nb", "a\x1b[31m", "a\u202eb", "\ud800"):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                keys.create(bad)
        self.assertFalse(self.path.exists())
        keys.create("x" * 64)
        keys.create("Büro 電話")
        with self.assertRaisesRegex(KeysChanged, "already named"):
            keys.create("Büro 電話")
        with mock.patch("serve.api_keys.ACTIVE_MAX", 3):
            third, _ = keys.create("third")
            with self.assertRaisesRegex(KeysChanged, "at most 3 keys"):
                keys.create("fourth")
            keys.revoke(third.id)
            keys.create("fourth")
        self.assertGreater(ACTIVE_MAX, 3)

    def test_a_failed_write_changes_nothing(self):
        keys = NamedKeys(str(self.path))
        key, secret = keys.create("laptop")
        before = self.path.read_bytes()
        for what in (lambda: keys.create("phone"), lambda: keys.revoke(key.id)):
            with mock.patch("serve.util.atomic_file.os.replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
                what()
            self.assertEqual([k.name for k in keys.active()], ["laptop"])
            self.assertEqual(keys.match(secret).key_id, key.id)
            self.assertEqual(self.path.read_bytes(), before)
        keys.revoke(key.id)                                  # and the next one works
        self.assertIsNone(NamedKeys(str(self.path)).match(secret))

    @unittest.skipIf(os.name == "nt", "Windows can't sync a folder")
    def test_a_folder_that_cannot_be_synced_warns_and_keeps_the_change(self):
        keys = NamedKeys(str(self.path))
        key, secret = keys.create("laptop")
        fsync = os.fsync

        def no_folder(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(5, "Input/output error")
            fsync(fd)
        out = io.StringIO()
        with mock.patch("serve.util.atomic_file.os.fsync", side_effect=no_folder), contextlib.redirect_stdout(out):
            self.assertIsNotNone(keys.revoke(key.id).revoked)
        self.assertIn("could not be synced", out.getvalue())
        for store in (keys, NamedKeys(str(self.path))):      # the file is the new one, and memory follows it
            self.assertIsNone(store.match(secret))
        keys.create("phone")

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "only root can write for another user")
    def test_a_change_leaves_the_file_to_its_owner_alone(self):
        keys = NamedKeys(str(self.path))
        key, _ = keys.create("laptop")
        self.assertEqual(self.path.stat().st_uid, 0)
        os.chown(self.path, 12345, 12345)
        os.chmod(self.path, 0o644)
        keys.revoke(key.id)
        now = self.path.stat()
        self.assertEqual((now.st_uid, stat.S_IMODE(now.st_mode)), (12345, 0o600))

    @unittest.skipIf(os.name == "nt", "no file owners")
    def test_a_file_that_cannot_be_left_to_its_owner_is_not_changed(self):
        keys = NamedKeys(str(self.path))
        key, secret = keys.create("laptop")
        before, real = self.path.read_bytes(), os.stat

        def others(path, *args, **kw):
            got = real(path, *args, **kw)
            return os.stat_result((*got[:4], got.st_uid + 1, *got[5:10])) if path == keys.path else got
        with mock.patch("serve.api_keys.os.stat", side_effect=others), \
             mock.patch("serve.util.atomic_file.os.chown", side_effect=PermissionError(1, "Operation not permitted")), \
             self.assertRaises(PermissionError):
            keys.revoke(key.id)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(keys.match(secret).key_id, key.id)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_a_second_server_on_the_file_brings_no_revoked_key_back(self):
        first = NamedKeys(str(self.path))
        key, secret = first.create("laptop")
        second = NamedKeys(str(self.path))
        first.revoke(key.id)
        for what in (lambda: second.create("phone"), lambda: second.revoke(key.id)):
            with self.assertRaisesRegex(KeysChanged, "restart the server"):
                what()
        self.assertIsNone(NamedKeys(str(self.path)).match(secret))
        self.path.unlink()
        with self.assertRaises(KeysChanged):
            first.create("phone")

    def test_keys_made_at_once_are_all_kept(self):
        keys, made = NamedKeys(str(self.path)), []
        threads = [threading.Thread(target=lambda n=n: made.append(keys.create(f"k{n}")[1])) for n in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        again = NamedKeys(str(self.path))
        self.assertEqual(len({again.match(s).key_id for s in made}), 12)

    def test_a_damaged_file_is_an_error_never_no_keys(self):
        key, _ = NamedKeys(str(self.path)).create("laptop")
        good = json.loads(self.path.read_bytes())
        row = good["keys"][0]
        damaged = [b"", b"{", b"[]", b"null", b"\xff\xfe\x00", b"[" * 100_000, b'{"version": 1}', {**good, "version": 2},
                   {**good, "more": 1}, {**good, "keys": {}}, {**good, "keys": ["x"]}, {**good, "keys": [row, row]},
                   {**good, "keys": [{k: v for k, v in row.items() if k != "revoked"}]}]
        damaged += [{**good, "keys": [{**row, **bad}]} for bad in (
            {"id": "x"}, {"id": None}, {"name": ""}, {"name": "a\n"}, {"created": "now"}, {"created": True}, {"sha256": "abc"},
            {"revoked": False}, {"revoked": "yes"}, {"role": "admin"})]
        for content in damaged:
            with self.subTest(content=str(content)[:80]):
                self.path.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())
                with self.assertRaisesRegex(ValueError, "API keys file"):
                    NamedKeys(str(self.path))
        for path in (self.path.parent, self.path.parent / "none" / "k.json"):
            with self.assertRaisesRegex(ValueError, "API keys file"):
                NamedKeys(str(path))

    def test_where_the_file_is(self):
        self.assertEqual(keys_path_of("", str(Path("/m/basalt.json"))), str(Path("/m/basalt.keys.json")))
        self.assertEqual(keys_path_of("k.json", "/m/basalt.json"), "k.json")
        self.assertIsNone(keys_path_of("", None))
        self.assertIsNone(NamedKeys().match("anything"))

    def test_a_config_file_cannot_name_it(self):
        path = self.path.with_name("basalt.json")
        for block in ("server", "engine"):
            path.write_text(json.dumps({"version": 2, block: {"keys-file": "k.json"}, "models": [{"model": "m.basalt"}]}))
            with self.assertRaisesRegex(ValueError, "keys-file can't be set in a config file"):
                load_config_file(str(path), build_parser())


class TwoKeys(TempKeys):
    """Two named keys and the server's own, on one server whose model thinks slowly."""
    request, answer_now, chat_body, in_background = (getattr(test_answer_now.AnswerNowServer, name) for name in (
        "request", "answer_now", "chat_body", "in_background"))

    def setUp(self):
        super().setUp()
        self.tok = ByteTokenizer()
        self.engine = SlowThinker(self.tok)
        self.svc = Service(self.engine, self.tok, ChatTemplate.from_file(ROOT / "serve/chat_template.jinja"))
        self.svc.thinking_loop_tokens = 0                    # the made-up thinking repeats itself
        self.httpd = serve(self.svc, port=0)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.svc.api_key = "admin"
        self.svc.named_keys = NamedKeys(str(self.path))
        (self.a, key_a), (self.b, key_b) = (self.svc.named_keys.create(n) for n in ("ann", "bob"))
        self.admin, self.ann, self.bob = ({"Authorization": f"Bearer {k}"} for k in ("admin", key_a, key_b))
        self.bob_key = key_b


class Isolation(TwoKeys):
    def test_answer_now_finds_only_the_keys_own_running_and_finished_requests(self):
        self.engine.ANSWER_DELAY = 0.05
        named = {"x-session-id": "s", "x-client-request-id": "mine"}
        self.engine.thinking.clear()
        th, out = self.in_background(lambda: self.request(CHAT, self.chat_body(CHAT, False), {**self.ann, **named}))
        self.assertTrue(self.engine.thinking.wait(10))
        rid, = self.httpd.router.live.live
        targets = [({"request_id": rid}, {}), ({"request_id": "mine"}, {}), ({}, {"x-session-id": "s"}), ({"session_id": "s"}, {})]
        for body, headers in targets:
            code, got = self.answer_now(body, {**self.bob, **headers})
            self.assertEqual(code, 404, got)
            self.assertNotIn(rid, json.dumps(got) if body.get("request_id") != rid else "")
            self.assertNotIn(self.a.id, json.dumps(got))
        for n, (who, (body, headers)) in enumerate((w, t) for w in (self.admin, self.ann) for t in targets):
            code, got = self.answer_now(body, {**who, **headers})
            self.assertIn(code, (200, 409) if n else (200,), got)    # asked once, it is soon past its thinking
            self.assertIn(rid, json.dumps(got))
        th.join(30)
        self.assertEqual(out["r"][0], 200)
        for name in (rid, "mine"):
            self.assertEqual(self.answer_now({"request_id": name}, self.bob)[0], 404)
            for who in (self.ann, self.admin):
                code, got = self.answer_now({"request_id": name}, who)
                self.assertEqual((code, got["error"]["state"]), (409, "finished"))

    def test_sessions_of_two_keys_with_one_name_do_not_meet(self):
        self.engine.THOUGHT, seen = "", []
        real = self.engine.generate

        def generate(*args, session=None, **kw):
            seen.append(session)
            return real(*args, session=session, **kw)
        with mock.patch.object(self.engine, "generate", generate):
            for who in (self.ann, self.bob, self.admin):
                code, _, got = self.request(CHAT, self.chat_body(CHAT, False), {**who, "x-session-id": "s"})
                self.assertEqual(code, 200, got)
        self.assertEqual(seen, [f"{self.a.id}:s", f"{self.b.id}:s", "s"])

    def test_image_uuids_are_the_keys_own(self):
        self.svc.vision = Vision()
        self.svc.prepare = lambda messages, tools, kw, max_new, **_: (self.tok.encode("<think>\n</think>\n\n"), False, max_new)
        post = lambda who, source=None: self.request(CHAT, {"model": "basalt", "max_tokens": 8, **image_request("frame", source)}, who)
        self.assertEqual(post(self.ann, "https://a.test/pic")[0], 200)
        self.assertEqual(post(self.ann)[0], 200)
        for who in (self.bob, self.admin):
            code, _, got = post(who)
            self.assertEqual(code, 400, got)
            self.assertIn("Cache miss", got["error"]["message"])
        self.assertEqual(post(self.admin, "https://a.test/other")[0], 200)
        (scope, _), *_ = reversed(self.svc.image_ids.items)
        self.assertEqual(scope, ("api-key", hashlib.sha256(b"admin").hexdigest()))

    def test_both_headers_take_a_named_key_and_a_wrong_one_is_refused(self):
        self.assertEqual(self.request("/v1/models", None, {"x-api-key": self.bob_key})[0], 200)
        for headers in ({}, {"Authorization": "Bearer "}, {"Authorization": "Bearer nope"}, {"x-api-key": self.b.sha256}):
            self.assertEqual(self.request("/v1/models", None, headers)[0], 401)

    def test_props_keep_the_servers_paths_from_a_named_key(self):
        self.engine.model_path = "/home/someone/m.basalt"
        self.assertNotIn("model_path", self.request("/props", None, self.ann)[2])
        self.assertEqual(self.request("/props", None, self.admin)[2]["model_path"], "/home/someone/m.basalt")

    def test_a_revoked_keys_running_reply_finishes_and_its_next_request_is_refused(self):
        self.engine.thinking.clear()
        th, out = self.in_background(lambda: self.request(CHAT, self.chat_body(CHAT, False), self.ann))
        self.assertTrue(self.engine.thinking.wait(10))
        code, _, got = self.request("/api/keys/revoke", {"id": self.a.id}, self.admin)
        self.assertEqual(code, 200, got)
        self.assertEqual(self.request(CHAT, self.chat_body(CHAT, False), self.ann)[0], 401)
        self.assertEqual(self.request("/v1/models", None, self.bob)[0], 200)
        th.join(30)
        self.assertEqual(out["r"][0], 200)
        self.assertEqual(test_answer_now.AnswerNowServer.texts(CHAT, False, out["r"][2]), (SlowThinker.THOUGHT, SlowThinker.ANSWER))

    def test_making_listing_and_revoking_over_http(self):
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            code, headers, made = self.request("/api/keys/create", {"name": "tablet"}, self.admin)
        self.assertEqual((code, headers["Cache-Control"], made["name"], made["revoked"]), (200, "no-store", "tablet", None))
        self.assertIn(f"created {made['id']} 'tablet'", log.getvalue())
        self.assertNotIn(made["key"], log.getvalue())
        tablet = {"Authorization": f"Bearer {made['key']}"}
        self.assertEqual(self.request("/v1/models", None, tablet)[0], 200)
        _, headers, got = self.request("/api/keys", None, self.admin)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual([k["name"] for k in got["keys"]], ["ann", "bob", "tablet"])
        self.assertIsNone(got["unavailable"])
        text = json.dumps(got) + json.dumps(self.request("/api/monitor", None, self.admin)[2])
        for secret in (made["key"], hashlib.sha256(made["key"].encode()).hexdigest(), self.a.sha256):
            self.assertNotIn(secret, text)
        for path, body, want in (("create", {"name": "tablet"}, 409), ("create", {}, 400), ("create", {"name": 1}, 400),
                                 ("create", {"name": "x", "key": "mine"}, 400), ("revoke", {}, 400), ("revoke", {"id": "x"}, 404)):
            self.assertEqual(self.request(f"/api/keys/{path}", body, self.admin)[0], want, body)
        with mock.patch("serve.util.atomic_file.os.replace", side_effect=OSError(28, "No space left on device")):
            code, _, got = self.request("/api/keys/revoke", {"id": made["id"]}, self.admin)
        self.assertEqual(code, 500)
        self.assertIn("nothing changed", got["error"]["message"])
        self.assertEqual(self.request("/v1/models", None, tablet)[0], 200)
        self.assertEqual(self.request("/api/keys/revoke", {"id": made["id"]}, self.admin)[0], 200)
        self.assertEqual(self.request("/v1/models", None, tablet)[0], 401)
        evil = {**self.admin, "Origin": "http://evil.example"}
        self.assertEqual(self.request("/api/keys/create", {"name": "x"}, evil)[0], 403)
        self.assertEqual(self.request("/api/keys/create", {"name": "x"}, {**self.admin, "Content-Type": "text/plain"})[0], 415)

    def test_none_can_be_made_without_the_servers_key_or_a_file(self):
        self.svc.named_keys = NamedKeys()
        for key, reason, why in (("admin", "no_keys_file", "--keys-file"), ("", "no_server_key", "--api-key")):
            self.svc.api_key = key
            code, _, got = self.request("/api/keys/create", {"name": "x"}, self.admin)
            self.assertEqual((code, got["error"]["code"]), (409, reason))
            self.assertIn(why, got["error"]["message"])
            self.assertEqual(self.request("/api/keys", None, self.admin)[2], {"keys": [], "unavailable": got["error"]})


WHY = "/home/someone/packs/m.totals.json is no totals file"
GENERATE = {CHAT: {"messages": [{"role": "user", "content": "hi"}]}, "/v1/messages": {"messages": [{"role": "user", "content": "hi"}]},
            "/v1/responses": {"input": "hi"}, "/v1/completions": {"prompt": "hi"}}


class FailedStart(test_startup.Up):
    """Why a model did not start can name the server's files: the server's own key reads it, a named key that it failed."""
    def test_a_named_key_reads_that_it_failed_and_not_why(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        shared = self.router.shared
        shared.api_key, shared.named_keys = "admin", NamedKeys(str(Path(tmp.name) / "k.json"))
        named = {"Authorization": "Bearer " + shared.named_keys.create("laptop")[1]}
        self.registry.slots[0].adapted.append("Alpha-tuned")
        self.registry.failed(0, WHY)
        self.register(1, "Beta")
        self.registry.finish()
        for who, status, message in ((named, {"value": "failed"}, "Alpha did not start"),
                                     ({"Authorization": "Bearer admin"}, {"value": "failed", "error": WHY}, f"Alpha did not start: {WHY}")):
            for path in ("/v1/models", "/models"):
                body = self.call("GET", path, headers=who)[1]
                for rows in (body["data"], body["models"]):
                    self.assertEqual([r["status"] for r in rows], [status, status, {"value": "loaded"}])
            self.assertEqual(self.call("GET", "/v1/models/Alpha", headers=who)[1]["status"], status)
            for path, body in GENERATE.items():
                with self.subTest(path=path, message=message):
                    code, got, _ = self.call("POST", path, {"model": "Alpha", "max_tokens": 8, **body}, who)
                    self.assertEqual((code, got["error"]["message"]), (503, message))


class FailedLoad(TwoKeys):
    """The same for a model that started and then can't be loaded, or whose engine ends."""
    def answers(self, who, stream=False):
        for path, body in GENERATE.items():
            if stream and path == "/v1/completions":         # its stream is another route
                continue
            code, _, got = self.request(path, {"model": "basalt", "max_tokens": 64, "stream": stream, **body}, who)
            yield path, code, got if isinstance(got, str) else json.dumps(got)

    def test_a_load_that_fails(self):
        for error, kept in ((EngineStartError(WHY), "the model did not load"), (GpuBusy(WHY), "the model did not load"),
                            (EngineDied(WHY), "the engine stopped")):
            with mock.patch.object(self.svc, "loaded", lambda: False), mock.patch.object(self.svc, "ensure_loaded", side_effect=error):
                for who, text, hidden in ((self.ann, kept, WHY), (self.admin, WHY, None)):
                    for path, code, got in self.answers(who):
                        with self.subTest(path=path, error=type(error).__name__, text=text):
                            self.assertEqual(code, 503, got)
                            self.assertIn(text, got)
                            self.assertNotIn(hidden or "no such text", got)

    def test_its_row_in_the_model_list(self):
        router = self.httpd.router
        router.errors[id(self.svc)] = WHY
        with mock.patch.object(self.svc, "loaded", lambda: False):
            self.assertEqual(self.request("/v1/models/basalt", None, self.ann)[2]["status"], {"value": "failed"})
            self.assertEqual(self.request("/v1/models/basalt", None, self.admin)[2]["status"], {"value": "failed", "error": WHY})

    def test_props_of_a_load_that_fails(self):
        with mock.patch.object(self.svc, "wait_load", side_effect=EngineStartError(WHY)):
            for who, text in ((self.ann, "the model did not load"), (self.admin, WHY)):
                code, _, got = self.request("/props", None, who)
                self.assertEqual((code, got["error"]["message"]), (503, text))

    def test_an_engine_that_ends_while_it_answers(self):
        def dies(*args, **kw):
            yield from self.tok.encode("Thinking")
            raise EngineDied(WHY)
        with mock.patch.object(self.engine, "generate", dies):
            for stream in (False, True):
                for who, text, hidden in ((self.ann, "the engine stopped; the next request restarts it", WHY), (self.admin, WHY, None)):
                    for path, _, got in self.answers(who, stream):
                        with self.subTest(path=path, stream=stream, text=text):
                            self.assertIn(text, got)
                            self.assertNotIn(hidden or "no such text", got)


class LiveByOwner(unittest.TestCase):
    def test_the_servers_key_finds_its_own_request_first(self):
        live = LiveRequests()
        mine = live.open("r1", "s", "c")
        live.open("r2", scoped("key_a", "s"), "c", "key_a")
        for who in ({"request_id": "c"}, {"session": "s"}):
            self.assertEqual(live.answer_now(**who)["request_id"], "r1")
            self.assertEqual(live.answer_now(**who, owner="key_a")["request_id"], "r2")
        live.close(mine)
        self.assertEqual(live.answer_now(session="s")["request_id"], "r2")
        with self.assertRaises(AnswerNowRefused) as e:
            live.answer_now("r1", owner="key_a")
        self.assertEqual(e.exception.status, 404)


class LocalFiles(test_image_sources.ImageServer):
    def test_a_named_key_on_this_machine_reads_no_local_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.svc.named_keys = NamedKeys(str(Path(d) / "k.json"))
            named = {"Authorization": "Bearer " + self.svc.named_keys.create("laptop")[1]}
            self.start(api_key="admin")
            self.assertRefused(self.chat(str(self.image), named), "named API key", "--image-dir")
            self.assertRefused(self.chat("http://127.0.0.1:1/a.png", named), "--image-url-host")
            body = {"model": "basalt", "max_tokens": 8, "messages": [{"role": "user", "content": [
                {"type": "document", "source": {"type": "url", "url": str(self.image)}}]}]}
            self.assertEqual(self.post("/v1/messages", body, named)[0], 400)
            self.assertReadIt(self.chat(test_image_sources.DATA, named))
            self.assertReadIt(self.chat(str(self.image), {"Authorization": "Bearer admin"}))


class Start(TempKeys):
    def start(self, *argv):
        return subprocess.run([sys.executable, "-m", "serve.server", "--mock-engine", "--port", str(free_port()), *argv],
                              cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60)

    def test_it_stops_on_a_damaged_file_and_on_keys_without_the_servers_own(self):
        keys = NamedKeys(str(self.path))
        key, _ = keys.create("laptop")
        r = self.start("--keys-file", str(self.path))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("has 1 active key: start with --api-key", r.stderr)
        self.path.write_text("{")
        r = self.start("--keys-file", str(self.path), "--api-key", "admin")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn(f"API keys file {self.path}", r.stderr)


if __name__ == "__main__":
    unittest.main()
