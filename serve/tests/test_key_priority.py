"""A named API key's `priority`: kept with the key, the most urgent one its requests run with, on every route that generates.
And what priorities leave to the others: a place that is given up, and a wait that ends."""
import http.client
import json
import threading
import unittest
from pathlib import Path

from serve.api_keys import PRIORITY_MOST, Caller, NamedKeys
from serve.engine.errors import QueueTimeout
from serve.engine.mock import MockEngine
from serve.frontend import ChatTemplate
from serve.handler import serve
from serve.service import Service
from serve.tests.test_api_keys import TempKeys
from serve.tests.test_priority import finish, until
from serve.tests.test_slot_queue_limits import SlotLimits
from serve.util.text import ByteTokenizer

TEMPLATE = Path(__file__).resolve().parents[1] / "chat_template.jinja"
SAY = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 8}
RAW = {"prompt": "hi", "max_tokens": 8}
ROUTES = {"/v1/chat/completions": SAY, "/v1/messages": SAY, "/v1/v1/messages": SAY, "/v1/responses": {"input": "hi"},
          "/v1/completions": RAW, "/v1/completions/stream": {"max_tokens": 8}, "/api/v1/generate": RAW,
          "/api/extra/generate/stream": RAW}


class Limit(unittest.TestCase):
    def test_which_priority_a_request_runs_with(self):
        for limit, asked, want in ((0, None, None), (0, 0, 0), (0, -5, 0), (0, 5, 5), (1, None, 1), (1, 0, 1), (1, -5, 1), (1, 3, 3),
                                   (-1, None, -1), (-1, -5, -1), (-1, -1, -1), (-1, 0, 0), (0, -10**400, 0), (0, -2.0, 0),
                                   (0, "high", "high"), (1, True, True), (1, 1.5, 1.5), (None, -5, -5), (None, None, None)):
            with self.subTest(limit=limit, asked=str(asked)[:9]):
                req = {"model": "m"} if asked is None else {"model": "m", "priority": asked}
                sent = dict(req)
                self.assertEqual(Caller("key_a", priority=limit).limited(req).get("priority"), want)
                self.assertEqual(req, sent)

    def test_null_is_none(self):
        self.assertEqual(Caller("key_a", priority=1).limited({"priority": None}), {"priority": 1})


class Kept(TempKeys):
    def test_it_is_kept_with_the_key(self):
        keys = NamedKeys(str(self.path))
        made = {p: keys.create(f"key {p}", p) for p in (-PRIORITY_MOST, -1, 1, PRIORITY_MOST)}
        made[0] = keys.create("plain")
        for store in (keys, NamedKeys(str(self.path))):
            for p, (key, secret) in made.items():
                self.assertEqual((store.match(secret).priority, key.priority), (p, p))
        self.assertEqual(keys.revoke(made[1][0].id).priority, 1)

    def test_only_whole_numbers_in_range(self):
        keys = NamedKeys(str(self.path))
        for bad in (None, True, 1.0, "1", PRIORITY_MOST + 1, -PRIORITY_MOST - 1):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "priority: a whole number"):
                keys.create("laptop", bad)
        self.assertFalse(self.path.exists())

    def test_a_file_from_before_and_a_damaged_one(self):
        _, secret = NamedKeys(str(self.path)).create("laptop", 1)
        good = json.loads(self.path.read_bytes())
        del good["keys"][0]["priority"]
        self.path.write_text(json.dumps(good))
        self.assertEqual(NamedKeys(str(self.path)).match(secret).priority, 0)
        for bad in (None, True, 0.0, "1", 10**6):
            good["keys"][0]["priority"] = bad
            self.path.write_text(json.dumps(good))
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "key 1 is damaged"):
                NamedKeys(str(self.path))


class OverHttp(TempKeys):
    def setUp(self):
        super().setUp()
        self.tok = ByteTokenizer()
        self.engine = MockEngine(self.tok, "</think>\n\nok", max_context=4096)
        self.svc = Service(self.engine, self.tok, ChatTemplate.from_file(TEMPLATE), model_name="m")
        self.httpd = serve(self.svc, port=0)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.svc.api_key, self.svc.named_keys = "admin", NamedKeys(str(self.path))
        self.keys = {None: "admin", **{p: self.svc.named_keys.create(f"key {p}", p)[1] for p in (-1, 0, 1)}}

    def open(self, path, body, key):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=20)
        self.addCleanup(conn.close)
        data = json.dumps(body).encode()
        if path == "/v1/completions/stream":
            data += b"\n" + json.dumps({"prompt": "hi", "sampling": {"priority": -9}}).encode() + b"\n"
        conn.request("POST" if body is not None else "GET", path, data if body is not None else None,
                     {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        return conn

    def call(self, path, body=None, key="admin"):
        r = self.open(path, body, key).getresponse()
        return r.status, r.read().decode()

    def test_every_route_that_generates_follows_it(self):
        """In the server's queue and in the engine."""
        router, turns = self.httpd.router, []
        join = router.join

        def joined(*args, **kw):
            turns.append(join(*args, **kw))
            return turns[-1]
        router.join = joined
        for path, body in ROUTES.items():
            for limit, asked, want in ((1, -5, 1), (1, None, 1), (1, 3, 3), (0, -5, 0), (0, None, 0), (-1, -5, -1), (-1, None, -1),
                                       (None, -5, -5), (None, None, 0)):
                with self.subTest(path=path, limit=limit, asked=asked):
                    self.engine.requests.clear()
                    turns.clear()
                    code, text = self.call(path, {"model": "m", **body, **({} if asked is None else {"priority": asked})},
                                           self.keys[limit])
                    self.assertEqual(code, 200, text)
                    self.assertEqual([s.get("priority") or 0 for _, s in self.engine.requests], [want])
                    self.assertEqual([t.priority for t in turns], [want])
            for limit in (1, None):
                code, text = self.call(path, {"model": "m", **body, "priority": "high"}, self.keys[limit])
                self.assertEqual(code, 400)
                self.assertIn("priority: expected an integer", text)

    def test_the_monitor_shows_what_it_ran_with(self):
        for limit in (1, None):
            self.call("/v1/chat/completions", {"model": "m", **SAY, "priority": -5}, self.keys[limit])
        rows = json.loads(self.call("/api/monitor")[1])["requests"]
        self.assertEqual([r["priority"] for r in rows], [-5, 1])            # newest first

    def test_making_and_listing(self):
        code, text = self.call("/api/keys/create", {"name": "agents", "priority": 2})
        made = json.loads(text)
        self.assertEqual((code, made["priority"]), (200, 2))
        self.assertEqual(json.loads(self.call("/api/keys/create", {"name": "plain"})[1])["priority"], 0)
        rows = json.loads(self.call("/api/keys")[1])["keys"]
        self.assertEqual([(r["name"], r["priority"]) for r in rows],
                         [("key -1", -1), ("key 0", 0), ("key 1", 1), ("agents", 2), ("plain", 0)])
        self.assertEqual(json.loads(self.call("/api/keys/revoke", {"id": made["id"]})[1])["priority"], 2)
        for bad in ("urgent", None, True, 1.5, 1001):
            self.assertEqual(self.call("/api/keys/create", {"name": "x", "priority": bad})[0], 400, bad)
        self.assertEqual(self.call("/api/keys/create", {"priority": 1})[0], 400)
        self.assertEqual(self.call("/api/keys/revoke", {"id": made["id"], "priority": 1})[0], 400)
        self.assertEqual(len(self.svc.named_keys.keys), 5)

    def test_a_limited_key_takes_no_kept_slot_and_goes_behind(self):
        self.engine.batch, self.engine.priority_slots, self.engine.delay = 2, 1, 0.1
        done, threads = [], []

        def go(name, limit, asked):
            def run():
                body = {"model": "m", "messages": [{"role": "user", "content": name}], "priority": asked}
                done.append((name, self.call("/v1/chat/completions", body, self.keys[limit])[0]))
            threads.append(threading.Thread(target=run, daemon=True))
            threads[-1].start()
        go("first", None, 0)
        until(lambda: self.engine.busy == 1)
        go("pushy", 1, -5)
        until(lambda: len(self.engine.admission) == 1)
        go("plain", 0, -5)
        until(lambda: len(self.engine.admission) == 2)
        self.assertEqual((self.engine.busy, self.engine.urgent), (1, 0))
        go("chat", -1, -5)
        until(lambda: self.engine.urgent == 1)
        finish(self, threads)
        self.assertEqual(sorted(done), [(n, 200) for n in ("chat", "first", "plain", "pushy")])
        order = [next(n for n in ("first", "pushy", "plain", "chat") if n in self.tok.decode(ids)) for ids, _ in self.engine.requests]
        self.assertEqual(order, ["first", "chat", "plain", "pushy"])

    def test_a_client_that_leaves_while_it_waits_gives_its_place_up(self):
        """Urgent and ordinary, in the model's own line and in the server's queue."""
        router = self.httpd.router
        for max_queue in (0, 10):
            router.max_queue = max_queue
            for asked in (-1, 1):
                with self.subTest(max_queue=max_queue, asked=asked):
                    self.engine.requests.clear()
                    self.engine.delay = 0.1
                    line = router.queue if max_queue else self.svc.turns.waiters
                    first = self.open("/v1/chat/completions", {"model": "m", **SAY}, "admin")
                    until(lambda: self.engine.requests)
                    gone = self.open("/v1/chat/completions", {"model": "m", **SAY, "priority": asked}, "admin")
                    until(lambda: len(line) == 1)
                    gone.close()
                    until(lambda: not line)
                    self.assertEqual(first.getresponse().status, 200)
                    until(lambda: not router.in_flight[self.svc])
                    self.engine.delay = 0
                    self.assertEqual(self.call("/v1/chat/completions", {"model": "m", **SAY})[0], 200)
                    self.assertEqual(len(self.engine.requests), 2)


class NoEndlessWait(SlotLimits):
    TIMEOUT = 30

    def test_a_queue_timeout_ends_a_wait_behind_a_stream_of_urgent_requests(self):
        svc = self.svcs["A"]
        running = self.router.join(svc, generation=True, priority=-1)
        self.assertTrue(self.router.wait(running, 5))
        waits = self.router.join(svc, generation=True)
        for _ in range(3):
            following = self.router.join(svc, generation=True, priority=-1)
            self.clock.tick(9)
            self.router.leave(running)
            self.assertTrue(self.router.wait(following, 5))
            self.router.check_timeout(waits)
            self.assertEqual(waits.state, "waiting")
            running = following
        self.clock.tick(9)
        with self.assertRaises(QueueTimeout):
            self.router.check_timeout(waits)
        self.router.leave(running)
        self.router.leave(waits)
        self.assertEqual((list(self.router.queue), dict(+self.router.in_flight)), ([], {}))


del TempKeys, SlotLimits            # their own tests run in their own files


if __name__ == "__main__":
    unittest.main()
