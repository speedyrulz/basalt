"""What each named API key used: counted beside the totals, kept with them, and shown by GET /api/keys alone."""
import json
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from serve.api_keys import NamedKeys
from serve.engine.mock import MockEngine
from serve.frontend import ChatTemplate
from serve.handler import serve
from serve.router import Router
from serve.service import Service
from serve.tests.test_api_keys import TempKeys
from serve.totals import key_totals_saved, totals_load_file
from serve.util.text import ByteTokenizer

TEMPLATE = Path(__file__).resolve().parents[1] / "chat_template.jinja"
COUNTS = ("requests", "prompt", "reused", "written")


class KeyUsage(TempKeys):
    def setUp(self):
        super().setUp()
        self.keys = NamedKeys(str(self.path))
        (self.ann, self.ann_key), (self.bob, self.bob_key) = self.keys.create("ann-laptop"), self.keys.create("bob-phone")
        self.start()

    def service(self, name):
        tok = ByteTokenizer()
        svc = Service(MockEngine(tok, "Hello."), tok, ChatTemplate.from_file(TEMPLATE), model_name=name)
        svc.totals_path = str(self.path.with_name(f"{name}.totals.json"))
        svc.cost_input_per_million, svc.cost_output_per_million = (1e6, 0) if name == "one" else (0, 1e6)
        svc.load_totals({"cost_in", "cost_out"})
        return svc

    def start(self):
        self.one, self.two = self.service("one"), self.service("two")
        router = Router([self.one, self.two])
        router.shared.api_key, router.shared.named_keys = "admin", self.keys
        self.httpd = serve(router, port=0)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def call(self, path, body=None, key="admin"):
        req = urllib.request.Request(self.base + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read().decode()
        return json.loads(raw) if raw.startswith("{") else raw

    def chat(self, model, key):
        got = self.call("/v1/chat/completions", {"model": model, "max_tokens": 50, "messages": [{"role": "user", "content": "hi"}]}, key)
        return got["usage"]["prompt_tokens"], got["usage"]["completion_tokens"]

    def usage(self):
        """{(key's name, model): (requests, prompt, reused, written)}"""
        return {(k["name"], u["model"]): tuple(u[c] for c in COUNTS) for k in self.call("/api/keys")["keys"] for u in k["usage"]}

    def test_counts_by_key_and_model_over_a_restart_and_a_reset(self):
        self.assertEqual(self.usage(), {})
        a1, a2, b = self.chat("one", self.ann_key), self.chat("two", self.ann_key), self.chat("one", self.bob_key)
        again, own = self.chat("one", self.ann_key), self.chat("one", "admin")
        want = {("ann-laptop", "one"): (2, a1[0] + again[0], 0, a1[1] + again[1]), ("ann-laptop", "two"): (1, a2[0], 0, a2[1]),
                ("bob-phone", "one"): (1, b[0], 0, b[1])}
        self.assertEqual(self.usage(), want)
        rows = self.call("/api/keys")["keys"][0]["usage"]
        self.assertEqual([r["cost_usd"] for r in rows], [a1[0] + again[0], a2[1]])       # each model at its own prices
        totals = self.call("/metrics?model=one")["totals"]
        self.assertEqual((totals["requests"], totals["written"]), (4, a1[1] + again[1] + b[1] + own[1]))
        used = {k["name"]: [u["last"] for u in k["usage"]] for k in self.call("/api/keys")["keys"]}
        for last in (*used["ann-laptop"], *used["bob-phone"]):
            self.assertTrue(0 <= time.time() - last < 60, last)
        self.keys.revoke(self.bob.id)
        self.start()                                         # a new process reads the same files
        self.assertEqual(self.usage(), want)                 # a revoked key's use keeps its name
        self.assertEqual({k["name"]: [u["last"] for u in k["usage"]] for k in self.call("/api/keys")["keys"]}, used)
        self.call("/api/totals-reset", {"model": "one"})
        self.assertEqual(self.usage(), {("ann-laptop", "two"): want["ann-laptop", "two"]})
        self.assertNotIn("keys", totals_load_file(self.one.totals_path))
        after = self.chat("one", self.ann_key)
        self.assertEqual(self.usage()["ann-laptop", "one"], (1, after[0], 0, after[1]))

    def test_every_generation_route_counts_once_and_refusals_do_not(self):
        text = {"model": "one", "max_tokens": 4}
        for n, (path, body) in enumerate((
                ("/v1/completions", {**text, "prompt": "x"}), ("/v1/messages", {**text, "messages": [{"role": "user", "content": "x"}]}),
                ("/v1/responses", {"model": "one", "input": "x"}), ("/api/v1/generate", {"model": "one", "prompt": "x"}),
                ("/v1/chat/completions", {**text, "stream": True, "messages": [{"role": "user", "content": "x"}]})), 1):
            self.call(path, body, self.ann_key)
            self.assertEqual(self.usage()["ann-laptop", "one"][0], n, path)
        self.call("/tokenize", {"model": "one", "content": "x"}, self.ann_key)
        self.assertEqual(self.usage()["ann-laptop", "one"][0], 5)
        self.assertEqual(self.one.requests_done, 5)

    def test_replicas_of_one_model_count_together(self):
        replica = self.service("one")
        self.one.gpu_index, replica.gpu_index = 0, 1
        replica.share_model_state(self.one)
        self.one.request_ctx.key = self.ann.id
        for svc in (self.one, replica):
            for _ in svc.run([1, 2, 3], False, None, 4, {}, threading.Event()):
                pass
        self.assertEqual(self.one.key_totals[self.ann.id]["requests"], 2)
        self.assertEqual(replica.key_totals, {})

    def test_no_metric_or_live_frame_names_a_key(self):
        self.chat("one", self.ann_key)
        seen = [json.dumps(self.call(p)) for p in ("/metrics", "/metrics?model=one", "/v1/status", "/status", "/slots")]
        seen.append(self.call("/metrics?format=prometheus"))
        req = urllib.request.Request(self.base + "/api/state/stream", headers={"Authorization": "Bearer admin"})
        with urllib.request.urlopen(req, timeout=20) as r:
            r.readline()
            seen.append(r.readline().decode())
        self.assertIn('"totals"', seen[-1])
        for text in seen:
            for word in (self.ann.id, "ann-laptop", self.ann.sha256, self.ann_key):
                self.assertNotIn(word, text)

    def test_the_request_monitor_names_it(self):
        self.chat("one", self.ann_key)
        self.chat("one", "admin")
        rows = self.call("/api/monitor")["requests"]
        self.assertEqual(sorted(r.get("key", "") for r in rows), ["", "ann-laptop"])

    def test_a_saved_file_without_or_with_bad_counts(self):
        for keys in (None, [], "x", {"key_a": None}, {"key_a": [1]}):
            self.assertEqual(key_totals_saved({"requests": 3, "keys": keys}), {})
        self.assertEqual(key_totals_saved({}), {})
        got = key_totals_saved({"keys": {"key_a": {"requests": 2, "prompt": "many", "written": float("nan"), "since": 5, "x": 1}}})
        self.assertEqual(got, {"key_a": {"requests": 2, "prompt": 0, "reused": 0, "written": 0, "prompt_ms": 0.0, "decode_ms": 0.0, "last": 0}})
        for last, want in ((7.9, 7), (float("inf"), 0), ("7", 0), (True, 0), (None, 0)):
            self.assertEqual(key_totals_saved({"keys": {"key_a": {"last": last}}})["key_a"]["last"], want)


if __name__ == "__main__":
    unittest.main()
