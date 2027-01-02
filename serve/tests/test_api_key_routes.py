"""A named API key reaches the routes listed here and no other, on one socket and on both listeners of split ports. The
routes come from the handler itself, so a new one is tried too: closed to named keys, or this list names it."""
import ast
import http.client
import json
import unittest
from pathlib import Path

from serve import handler, handler_routes
from serve.api_keys import NamedKeys
from serve.handler import serve
from serve.tests.test_api_keys import TempKeys
from serve.tests.test_serve_split import _free_port, _service

ALLOWED = {("GET", p) for p in ("/v1/models", "/models", "/v1/models/x", "/models/x", "/props", "/v1/responses/x")} | {("DELETE", "/v1/responses/x")} | {("POST", p) for p in (
    "/v1/chat/completions", "/v1/completions", "/v1/completions/stream", "/v1/messages", "/v1/messages/count_tokens",
    "/v1/v1/messages", "/v1/v1/messages/count_tokens", "/v1/responses", "/v1/answer_now", "/tokenize", "/detokenize",
    "/apply-template", "/api/v1/generate", "/api/extra/generate/stream", "/api/extra/tokencount")}
PUBLIC = {"/", "/api-monitor", "/model-catalog", "/openapi.json", "/docs", "/redoc", "/health", "/api/health", "/api/extra/version"}
UNSERVED = set(handler_routes.NOT_IMPLEMENTED_FAMILIES)


def routes() -> set[str]:
    """Every path the handler names: in its dispatchers and in the route tables. A prefix stands with a name below it."""
    tree = ast.parse(Path(handler.__file__).read_text(encoding="utf-8"))
    found = {n.value for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name in ("do_GET", "do_POST", "do_DELETE")
             for n in ast.walk(f) if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith("/")}
    for table in vars(handler_routes).values():
        if isinstance(table, (frozenset, dict, tuple)):
            found.update(p for p in table if isinstance(p, str) and (p == "" or p.startswith("/")))
    return {(p or "/") + ("x" if len(p) > 1 and p.endswith("/") else "") for p in found if " " not in p}


class EveryRoute(TempKeys):
    def request(self, port, method, path, key):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
        c.request(method, path, body=b"{}" if method == "POST" else None, headers=headers)
        r = c.getresponse()
        # a stream that opened never ends: its status is the finding
        body = b"" if r.getheader("Content-Type", "").startswith("text/event-stream") else r.read()
        c.close()
        return r.status, body

    def check(self, ports):
        svc = _service("admin")
        svc.named_keys = NamedKeys(str(self.path))
        _, key = svc.named_keys.create("laptop")
        api, web = ports
        httpd = serve(svc, port=api, web_port=web)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        paths, reached = routes(), set()
        self.assertTrue({"/load", "/metrics", "/slots", "/api/keys", "/api/keys/create", "/api/config/save", "/v1/trace",
                         "/api/state/stream", "/v1/models/x", "/status", "/v1/status"} <= paths)
        for port in filter(None, ports):
            for method in ("GET", "POST", "DELETE"):
                for path in sorted(paths):
                    with self.subTest(port="web" if port == web else "api", method=method, path=path):
                        bare, _ = self.request(port, method, path, None)
                        status, body = self.request(port, method, path, key)
                        if bare != 401:                     # the same answer for anyone: public, or no such route
                            self.assertTrue(method == "GET" and path in PUBLIC or bare in (404, 405), bare)
                            self.assertEqual(status, bare)
                        elif (method, path) in ALLOWED or method == "GET" and path.startswith("/models/"):    # a model's name
                            self.assertNotIn(status, (401, 403, 500), body)
                            reached.add((method, path))
                        elif path in UNSERVED:
                            self.assertEqual(status, 501)
                        else:
                            self.assertEqual(status, 403)
                            self.assertEqual(json.loads(body)["error"]["code"], "admin_key_required")
        self.assertLessEqual(ALLOWED, reached)

    def test_one_socket(self):
        self.check((_free_port(), None))

    def test_both_listeners_of_split_ports(self):
        self.check((_free_port(), _free_port()))


if __name__ == "__main__":
    unittest.main()
