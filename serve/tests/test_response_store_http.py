"""Stored responses over HTTP: previous_response_id, store, GET and DELETE, each caller's own, with every API key and origin check."""
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from serve.api.response_store import ResponseStore
from serve.api_keys import NamedKeys
from serve.engine.errors import EngineDied
from serve.engine.mock import MockEngine
from serve.handler import serve
from serve.router import Router
from serve.service import Service
from serve.tests.support import free_port
from serve.tests.test_image_ids import Vision
from serve.tests.test_responses import ANSWER, CALL, TEMPLATE, TOOLS, Server
from serve.util.text import ByteTokenizer

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "https://chat.example.com"
FOREIGN = "https://foreign.example.com"
CUT = "</think>\n\nLooking.\n\n<tool_call>\n<function=exec_command>\n<parameter=cmd>\ncat"


class Stored(Server):
    def setUp(self):
        super().setUp()
        self.store = self.svc.response_store = ResponseStore(1 << 20, self.svc.max_payload)

    def call(self, method, path, headers=None, port=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=30)
        try:
            c.request(method, path, body=body, headers=headers or {})
            r = c.getresponse()
            raw = r.read()
            return r.status, json.loads(raw) if raw else None, r
        finally:
            c.close()

    def read(self, rid, headers=None):
        return self.call("GET", f"/v1/responses/{rid}", headers)[:2]

    def delete(self, rid, headers=None):
        return self.call("DELETE", f"/v1/responses/{rid}", headers)[:2]

    def ask(self, headers=None, **body):
        code, r = self.post({"model": "basalt", "input": "hi", **body}, headers=headers)
        self.assertEqual(code, 200, r)
        return r[-1]["response"] if body.get("stream") else r

    def scripts(self, *scripts):
        self.engine.scripts = [self.tok.encode(s + "<|im_end|>", parse_special=True) for s in scripts]
        self.engine.script, self.engine.turns = self.engine.scripts[0], 0

    @property
    def prompt(self):
        return self.tok.decode(self.engine.last_prompt)


class Continuing(Stored):
    def test_the_prompt_is_the_one_of_a_client_that_resends_everything(self):
        for extra in ({}, {"reasoning": {"summary": "auto"}}, {"stream": True},
                      {"include": ["reasoning.encrypted_content", "message.output_text.logprobs"]}):
            with self.subTest(extra=extra):
                sent, previous = [], None
                self.scripts(CALL, ANSWER, ANSWER)
                for given in ("what is in a.txt?", None, "thanks"):
                    new = ([{"type": "message", "role": "user", "content": given}] if given else
                           [{"type": "function_call_output", "call_id": sent[-1]["call_id"], "output": "before"}])
                    sent += new
                    r = self.ask(input=given or new, previous_response_id=previous, tools=TOOLS, instructions="Be brief.", **extra)
                    self.assertEqual((r["store"], r["previous_response_id"]), (True, previous))
                    chained, turns = self.prompt, self.engine.turns
                    self.ask(input=sent, tools=TOOLS, instructions="Be brief.", store=False, **extra)
                    self.assertEqual(self.prompt, chained)
                    self.engine.turns = turns
                    sent += r["output"]
                    previous = r["id"]

    def test_instructions_and_tools_are_not_carried_over(self):
        first = self.ask(instructions="SECRET RULE", tools=TOOLS)
        self.ask(previous_response_id=first["id"], input="next")
        self.assertNotIn("SECRET RULE", self.prompt)
        self.assertNotIn("exec_command", self.prompt)
        self.assertIn("The file says before.", self.prompt)

    def test_a_reply_read_to_its_end_can_be_continued_at_once_and_read_as_it_was(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        self.addCleanup(c.close)
        c.request("POST", "/v1/responses", json.dumps({"model": "basalt", "input": "hi", "stream": True}),
                  {"Content-Type": "application/json"})
        r = c.getresponse()
        for line in r:
            if line.startswith(b"data: ") and json.loads(line[6:])["type"] == "response.completed":
                last = json.loads(line[6:])["response"]
                self.assertEqual(self.read(last["id"]), (200, last))        # the stream is still open
                break
        plain = self.ask(previous_response_id=last["id"], metadata={"k": "v"})
        self.assertEqual(self.read(plain["id"]), (200, plain))

    def test_store_false_is_not_kept_and_says_so(self):
        first = self.ask()
        for stream in (False, True):
            r = self.ask(store=False, previous_response_id=first["id"], stream=stream)
            self.assertIs(r["store"], False)
            self.assertIn("The file says before.", self.prompt)
            self.assertEqual(self.read(r["id"])[0], 404)
            code, e = self.post({"model": "basalt", "input": "x", "previous_response_id": r["id"]})
            self.assertEqual((code, e["error"]["code"]), (400, "previous_response_not_found"))

    def test_a_cut_reply_is_stored_without_its_cut_call_in_the_next_prompt(self):
        self.scripts(CUT, ANSWER)
        first = self.ask(tools=TOOLS)
        self.assertEqual(first["status"], "incomplete")
        self.assertEqual(self.read(first["id"])[1]["output"][-1]["status"], "incomplete")
        self.ask(previous_response_id=first["id"], input="go on")
        self.assertIn("Looking.", self.prompt)
        self.assertNotIn("<function=exec_command>", self.prompt)
        short = self.ask(max_output_tokens=5)
        self.assertEqual((short["status"], self.read(short["id"])), ("incomplete", (200, short)))

    def test_a_failed_reply_is_not_stored(self):
        def dies(*a, **kw):
            yield self.tok.encode("x")[0]
            raise EngineDied("gone")
        with mock.patch.object(self.engine, "generate", side_effect=dies):
            code, events = self.post({"model": "basalt", "input": "hi", "stream": True})
            self.assertEqual((code, events[-1]["type"], events[-1]["response"]["store"]), (200, "response.failed", False))
            self.assertEqual(self.post({"model": "basalt", "input": "hi"})[0], 503)
        self.assertEqual(self.read(events[-1]["response"]["id"])[0], 404)
        self.assertEqual(self.store.bytes, 0)

    def test_a_cancelled_reply_is_not_stored(self):
        self.engine.delay = 0.02
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request("POST", "/v1/responses", json.dumps({"model": "basalt", "input": "hi", "stream": True}),
                  {"Content-Type": "application/json"})
        c.getresponse().readline()
        c.close()
        until = time.monotonic() + 20
        while self.svc.status.get("busy") and time.monotonic() < until:
            time.sleep(0.02)
        self.engine.delay = 0
        self.ask(store=False)                               # its turn is over
        self.assertEqual(self.store.bytes, 0)

    def test_a_reply_that_does_not_fit_or_lost_its_conversation_ends_with_store_false(self):
        first = self.ask()
        self.store.max_bytes = self.store.bytes + 500
        for stream in (False, True):
            with redirect_stdout(StringIO()):
                r = self.ask(previous_response_id=first["id"], stream=stream)
            self.assertIs(r["store"], False)
            self.assertEqual(self.read(r["id"])[0], 404)
        self.store.max_bytes = 1 << 20
        generate = self.engine.generate

        def delete_meanwhile(*a, **kw):
            self.assertTrue(self.store.delete("", first["id"]))
            yield from generate(*a, **kw)
        with mock.patch.object(self.engine, "generate", side_effect=delete_meanwhile):
            self.assertIs(self.ask(previous_response_id=first["id"])["store"], False)

    def test_a_conversation_may_be_as_large_as_one_request(self):
        first = self.ask(input="a" * 2000)
        second = self.ask(previous_response_id=first["id"], input="b" * 2000)
        self.store.max_input = sum(len(r.input) + len(r.output) for r in self.store.records.values()) + 200
        self.assertEqual(self.ask(previous_response_id=second["id"], input="c" * 100, store=False)["status"], "completed")
        code, r = self.post({"model": "basalt", "input": "c" * 300, "previous_response_id": second["id"]})
        self.assertEqual((code, r["error"]["param"]), (413, "previous_response_id"))

    def until(self, done):
        end = time.monotonic() + 20
        while not done() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(done())

    def test_waiting_continuations_hold_no_more_than_one_request_may(self):
        first = self.ask(input=[{"role": "user", "content": "hi", "note": "Q" * 400_000}])
        gate, generate, answers = threading.Event(), self.engine.generate, []
        self.addCleanup(gate.set)
        path = f"/v1/responses/{first['id']}"

        def waits(*a, **kw):
            gate.wait(30)
            yield from generate(*a, **kw)

        def send():
            body = json.dumps({"model": "basalt", "input": "x", "previous_response_id": first["id"], "store": False})
            answers.append(self.call("POST", "/v1/responses", {"Content-Type": "application/json"}, body=body))
        self.store.max_input = 1_000_000                    # room for two
        with mock.patch.object(self.engine, "generate", side_effect=waits):
            threads = [threading.Thread(target=send) for _ in range(8)]
            for t in threads:
                t.start()
            self.until(lambda: len(answers) == 6)
            for code, r, answer in answers:
                self.assertEqual((code, r["error"]["code"]), (429, "rate_limit_exceeded"), r)
                self.assertTrue(answer.getheader("Retry-After"))
            self.assertTrue(800_000 < self.store.held <= 1_000_000, self.store.held)
            self.store.max_input = self.store.held          # full: a reply is not read either
            self.assertEqual(self.call("GET", path)[0], 429)
            threading.Timer(0.2, gate.set).start()
            self.assertEqual(self.ask(store=False)["status"], "completed")      # a request that continues nothing gets in
            for t in threads:
                t.join()
        self.assertEqual(sorted(a[0] for a in answers), [200] * 2 + [429] * 6)
        self.until(lambda: self.store.held == 0)
        self.assertEqual(self.call("GET", path)[0], 200)

    def test_every_end_of_a_request_lets_its_conversation_go(self):
        first = self.ask()
        body = {"model": "basalt", "input": "x", "previous_response_id": first["id"]}
        for extra, code in (({}, 200), ({"stream": True}, 200), ({"temperature": "hot"}, 400), ({"input": [{"role": "robot"}]}, 400)):
            self.assertEqual(self.post({**body, **extra})[0], code)
            self.until(lambda: self.store.held == 0)
        with mock.patch.object(self.engine, "generate", side_effect=EngineDied("gone")):
            self.assertEqual(self.post(body)[0], 503)
        self.until(lambda: self.store.held == 0)
        gate, generate = threading.Event(), self.engine.generate
        self.addCleanup(gate.set)

        def waits(*a, **kw):
            gate.wait(30)
            yield from generate(*a, **kw)
        with mock.patch.object(self.engine, "generate", side_effect=waits):
            clients = []
            for n in (1, 2):                                # one runs, one waits for its turn; both leave
                c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
                c.request("POST", "/v1/responses", json.dumps(body), {"Content-Type": "application/json"})
                clients.append(c)
                self.until(lambda: self.store.held > 0 and (n == 1 or self.store.held > one))
                one = self.store.held
            for c in clients:
                c.close()
            gate.set()
            self.until(lambda: self.store.held == 0)

    def test_an_error_names_the_item_the_client_sent(self):
        first = self.ask()
        for given, param in (([{"role": "robot", "content": "x"}], "input[0].role"),
                             ([{"role": "user", "content": "x"}, {"type": "item_reference", "id": "msg_1"}], "input[1]"),
                             ([{"type": "additional_tools", "tools": 5}], "input[0].tools"),
                             ([{"type": "additional_tools", "tools": [{"type": "function"}]}], "input[0].tools[0].name"),
                             (None, "input"), (7, "input")):
            code, r = self.post({"model": "basalt", "input": given, "previous_response_id": first["id"]})
            self.assertEqual((code, r["error"]["param"]), (400, param), r)

    def test_what_stays_refused(self):
        first = self.ask()
        for field in ("conversation", "background", "prompt"):
            code, r = self.post({"model": "basalt", "input": "x", field: "x"})
            self.assertEqual((code, r["error"]["param"], r["error"]["code"]), (400, field, "unsupported_parameter"))
        for body in ({"store": "no"}, {"previous_response_id": 7}):
            code, r = self.post({"model": "basalt", "input": "x", **body})
            self.assertEqual((code, r["error"]["param"]), (400, next(iter(body))))
        self.assertEqual(self.post({}, path=f"/v1/responses/{first['id']}/cancel")[0], 404)
        self.assertEqual(self.read(first["id"] + "/input_items")[0], 404)
        self.assertEqual(self.read(first["id"] + "?stream=true")[1]["error"]["param"], "stream")
        self.assertEqual(self.call("GET", "/v1/responses")[0], 405)
        for path in ("/v1/responses", "/v1/models", "/load", "/"):
            self.assertEqual(self.call("DELETE", path)[0], 404)
        self.assertEqual(self.call("DELETE", "/v1/files/file-1")[0], 501)

    def test_an_image_named_by_uuid_outlives_the_image_cache(self):
        self.svc.vision, seen = Vision(), []

        def prepare(messages, tools, kw, max_new, **kwargs):
            seen.append(messages)
            return [12, 13], False, max_new or 64
        self.svc.prepare = prepare
        part = {"type": "input_image", "uuid": "frame-1", "image_url": "https://allowed.test/pic"}
        first = self.ask(input=[{"role": "user", "content": [part]}])
        self.svc.image_ids.items.clear()
        self.ask(previous_response_id=first["id"], input="what is it?")
        self.assertEqual(seen[1][0], seen[0][0])
        self.assertIn("data:image/png;base64,", json.dumps(seen[1][0]))

    def test_a_stored_file_is_read_under_the_rules_of_the_connection_that_continues(self):
        seen = []
        self.svc.prepare = lambda *a, image_access=None, **kw: (seen.append(image_access), ([12], False, 64))[1]
        first = self.ask()
        self.ask(previous_response_id=first["id"])
        self.ask(previous_response_id=first["id"], headers={"X-Forwarded-For": "203.0.113.9"})
        self.assertEqual([a.local for a in seen], [True, True, False])

    def test_an_empty_previous_id_starts_a_conversation(self):
        r = self.ask(previous_response_id="")
        self.assertEqual((r["store"], r["previous_response_id"]), (True, None))

    def test_off_is_stateless_as_before(self):
        self.svc.response_store = None
        for body in ({}, {"store": True}):
            r = self.ask(**body)
            self.assertIs(r["store"], False)
        self.assertEqual(self.ask(previous_response_id="")["status"], "completed")
        code, e = self.post({"model": "basalt", "input": "x", "previous_response_id": r["id"]})
        self.assertEqual((code, e["error"]["code"]), (400, "unsupported_parameter"))
        for answer in (self.read(r["id"]), self.delete(r["id"])):
            self.assertEqual((answer[0], answer[1]["error"]["code"]), (404, "not_found"))


class Callers(Stored):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.svc.api_key = "admin"
        self.svc.named_keys = NamedKeys(os.path.join(os.path.realpath(tmp.name), "k.json"))
        made = {n: self.svc.named_keys.create(n) for n in ("laptop", "phone")}
        self.key_ids = {n: key.id for n, (key, _) in made.items()}
        self.keys = {"admin": "admin", **{n: secret for n, (_, secret) in made.items()}}

    def auth(self, who):
        return {"Authorization": f"Bearer {self.keys[who]}"}

    def test_each_key_finds_its_own_and_no_other(self):
        made = {who: self.ask(headers=self.auth(who))["id"] for who in self.keys}
        unknown = "resp_" + "0" * 32
        for who in self.keys:
            for owner, rid in made.items():
                with self.subTest(who=who, owner=owner):
                    code, r = self.post({"model": "basalt", "input": "x", "previous_response_id": rid, "store": False},
                                        headers=self.auth(who))
                    if who == owner:
                        self.assertEqual((code, self.read(rid, self.auth(who))[0]), (200, 200))
                        continue
                    for got, want in (((code, r), self.post({"model": "basalt", "input": "x", "previous_response_id": unknown},
                                                            headers=self.auth(who))),
                                      (self.read(rid, self.auth(who)), self.read(unknown, self.auth(who))),
                                      (self.delete(rid, self.auth(who)), self.delete(unknown, self.auth(who)))):
                        self.assertEqual(got[0], want[0])
                        self.assertEqual(json.dumps(got[1]).replace(rid, unknown), json.dumps(want[1]))
        for who, rid in made.items():                       # none was touched by the others
            self.assertEqual(self.delete(rid, self.auth(who)), (200, {"id": rid, "object": "response", "deleted": True}))
            self.assertEqual(self.read(rid, self.auth(who))[0], 404)

    def test_without_a_key_with_a_wrong_or_a_revoked_one(self):
        rid = self.ask(headers=self.auth("laptop"))["id"]
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            self.assertEqual((self.read(rid, headers)[0], self.delete(rid, headers)[0]), (401, 401))
        self.assertEqual(self.read(rid, {"x-api-key": self.keys["laptop"]})[0], 200)
        self.svc.named_keys.revoke(self.key_ids["laptop"])
        self.assertEqual(self.read(rid, self.auth("laptop"))[0], 401)
        self.assertEqual(self.read(rid, self.auth("admin"))[0], 404)

    def test_split_ports_answer_on_the_api_listener_only(self):
        rid = self.ask(headers=self.auth("laptop"))["id"]
        api, web = free_port(), free_port()
        httpd = serve(self.svc, port=api, web_port=web)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        path = f"/v1/responses/{rid}"
        for method in ("GET", "DELETE"):
            self.assertEqual(self.call(method, path, self.auth("laptop"), port=web)[0], 404)
            self.assertEqual(self.call(method, path, self.auth("laptop"), port=api)[0], 200)


class Pages(Stored):
    """Without an API key: the page checks of the other model routes."""
    def setUp(self):
        super().setUp()
        self.svc.cors_origins = [ORIGIN]

    def test_an_allowed_page_reads_and_deletes_and_a_foreign_one_does_not(self):
        rid = self.ask()["id"]
        path = f"/v1/responses/{rid}"
        for method in ("GET", "DELETE"):
            self.assertEqual(self.call(method, path, {"Origin": FOREIGN})[0], 403)
            self.assertEqual(self.call(method, path, {"Origin": ORIGIN, "Host": "evil.example.com"})[0], 403)
        for method in ("GET", "DELETE"):                    # neither needs a body or its type
            code, _, r = self.call(method, path, {"Origin": ORIGIN})
            self.assertEqual((code, r.getheader("Access-Control-Allow-Origin")), (200, ORIGIN))
        self.assertEqual(self.read(rid)[0], 404)

    def test_the_preflight_of_a_delete(self):
        headers = {"Access-Control-Request-Method": "DELETE", "Access-Control-Request-Headers": "Authorization"}
        code, _, r = self.call("OPTIONS", "/v1/responses/resp_a", {"Origin": ORIGIN, **headers})
        self.assertEqual(code, 204)
        self.assertIn("DELETE", r.getheader("Access-Control-Allow-Methods").split(", "))
        _, _, r = self.call("OPTIONS", "/v1/responses/resp_a", {"Origin": FOREIGN, **headers})
        self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))

    def test_a_delete_with_a_body_is_answered(self):
        rid = self.ask()["id"]
        self.assertEqual(self.call("DELETE", f"/v1/responses/{rid}", body=b"{}")[0], 200)


class TwoModels(Stored):
    def test_a_conversation_goes_on_with_another_model_and_after_an_unload(self):
        tok = ByteTokenizer()
        services = [Service(MockEngine(tok, ANSWER, max_context=8192), tok, TEMPLATE, name) for name in ("one", "two")]
        services[0].response_store = self.store
        router = Router(services)
        httpd = serve(router, port=0)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.port = httpd.server_address[1]
        first = self.ask(model="one", input="my name is Ada")
        second = self.ask(model="two", input="what is it?", previous_response_id=first["id"])
        self.assertEqual(second["model"], "two")
        self.assertIn("my name is Ada", tok.decode(services[1].engine.last_prompt))
        router.unload(services[1])
        self.assertEqual(self.read(second["id"]), (200, second))
        self.ask(model="one", input="again", previous_response_id=second["id"])
        self.assertIn("what is it?", tok.decode(services[0].engine.last_prompt))


class Start(Stored):
    def server(self, *argv):
        """Point this test's requests at a server process started with `argv`."""
        self.port = free_port()
        log = tempfile.TemporaryFile("w+", encoding="utf-8")
        self.addCleanup(log.close)
        p = subprocess.Popen([sys.executable, "-m", "serve.server", "--mock-engine", "--port", str(self.port), *argv], cwd=ROOT,
                             stdout=log, stderr=subprocess.STDOUT)
        self.addCleanup(p.wait, 30)
        self.addCleanup(p.terminate)
        end = time.monotonic() + 60
        while time.monotonic() < end and p.poll() is None:
            try:
                if self.call("GET", "/health")[1].get("status") == "ok":
                    return
            except OSError:
                pass
            time.sleep(0.1)
        log.seek(0)
        self.fail(log.read())

    def test_the_option_stores_replies_and_max_payload_limits_a_conversation(self):
        self.server("--responses-store-mib", "1", "--max-payload-mib", "1")
        first = self.ask(input=[{"role": "user", "content": "hi", "note": "Q" * 600_000}])
        self.assertIs(first["store"], True)
        second = self.ask(input="more", previous_response_id=first["id"])
        self.assertEqual(self.read(second["id"]), (200, second))
        code, r = self.post({"model": "basalt", "previous_response_id": second["id"],
                             "input": [{"role": "user", "content": "x", "note": "Q" * 500_000}]})
        self.assertEqual((code, r["error"]["param"]), (413, "previous_response_id"))
        third = self.ask(input=[{"role": "user", "content": "new", "note": "Q" * 600_000}])     # no room for both in 1 MiB
        self.assertEqual((self.read(third["id"])[0], self.read(first["id"])[0]), (200, 404))

    def test_the_default_start_stores_nothing(self):
        self.server()
        r = self.ask(store=True)
        self.assertEqual((r["store"], self.read(r["id"])[0]), (False, 404))
        code, e = self.post({"model": "basalt", "input": "x", "previous_response_id": r["id"]})
        self.assertEqual((code, e["error"]["code"]), (400, "unsupported_parameter"))

    def test_a_negative_size_stops_the_start(self):
        r = subprocess.run([sys.executable, "-m", "serve.server", "--mock-engine", "--port", str(free_port()),
                            "--responses-store-mib", "-1"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("--responses-store-mib -1 must be at least 0", r.stderr)


if __name__ == "__main__":
    unittest.main()
