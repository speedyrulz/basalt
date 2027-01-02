"""Which settings of the config file the running server does not use (serve/config_effective.py, ConfigText.changes)."""
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from serve.config import model_settings
from serve.config_check import raising_parser
from serve.config_edit import ConfigEditor
from serve.config_text import ConfigText
from serve.tests.support import free_port

ROOT = Path(__file__).resolve().parents[2]


def config(**changes):
    return {"version": 2, "server": {"port": 8080}, "engine": {"kv": "fp8", "temperature": 0.5, "max-running": 2},
            "models": [{"model": "a.basalt", "alias": "A", "max-context": 4096},
                       {"model": "b.basalt", "alias": "B", "kv": "int8"}], **changes}


class Changes(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "c.json"

    def changes(self, old, new, *cli, refused=None):
        """What a server started with `old` and the words `cli` says of the file once it is `new`."""
        self.path.write_text(json.dumps(old))
        words = ["--mock-engine", "--config", str(self.path), *cli]
        names = [(e.get("alias") or e["model"], e["model"]) for e in old["models"] if "base" not in e]
        tab = ConfigText(ConfigEditor(str(self.path), words, served=lambda: names))
        tab.runs(model_settings(raising_parser(), words, refused))
        self.assertIsNone(tab.pending())
        self.path.write_text(new if isinstance(new, str) else json.dumps(new))
        os.utime(self.path, ns=(1, 1))
        got = tab.changes()
        return "invalid" if got["invalid"] else (got["reload"], got["restart"])

    def models(self, *entries):
        return config(models=[dict(e) for e in entries])

    def test_an_entry_the_engine_block_and_the_server(self):
        old = config()
        a, b = old["models"]
        self.assertEqual(self.changes(old, self.models({**a, "max-context": 8192}, b)), ({"A": ["max-context"]}, []))
        self.assertEqual(self.changes(old, self.models(a, {**b, "spec": 3, "idle-sleep": 60})), ({"B": ["idle-sleep", "spec"]}, []))
        self.assertEqual(self.changes(old, config(engine={**old["engine"], "kv": "fp16"})), ({"A": ["kv"]}, []), "B sets its own")
        self.assertEqual(self.changes(old, config(engine={"kv": "fp8", "max-running": 4})),
                         ({"A": ["max-running", "temperature"], "B": ["max-running", "temperature"]}, []))
        self.assertEqual(self.changes(old, config(server={"port": 8081, "max-queue": 3})), ({}, ["max-queue", "port"]))
        self.assertEqual(self.changes(old, config(server={"port": 8081}, models=[{**a, "model": "c.basalt"}, b])),
                         ({"A": ["model"]}, ["port"]))

    def test_order_spelling_and_defaults_change_nothing(self):
        old = config()
        a, b = old["models"]
        self.assertEqual(self.changes(old, self.models(b, a)), ({}, []))
        self.assertEqual(self.changes(old, self.models({"Max_Context": "4096", "alias": "A", "model": "./a.basalt"}, b)), ({}, []))
        self.assertEqual(self.changes(old, self.models({**a, "terse": False, "mmap-experts": False},
                                                       {**b, "temperature": 0.5})), ({}, []))

    def test_the_command_line_wins(self):
        old = config()
        new = config(server={"port": 9}, engine={"kv": "fp16", "temperature": 1, "max-running": 8, "spec": 2})
        self.assertEqual(self.changes(old, new, "--port", "7", "--kv", "fp8", "--temperature=0.1", "--max-running", "1", "--spec", "4"),
                         ({}, []))
        self.assertEqual(self.changes(old, new, "--kv", "fp8", "--temperature", "0.1", "--max-running", "1"),
                         ({"A": ["spec"], "B": ["spec"]}, ["port"]))
        self.assertEqual(self.changes(old, config(server={"port": 9, "host": "0.0.0.0"}), "--listen-fd", "3"), ({}, []),
                         "a socket passed in has its own address")

    def test_models_that_come_go_or_are_renamed_need_the_server(self):
        old = config()
        a, b = old["models"]
        self.assertEqual(self.changes(old, self.models(a)), ({}, ["models"]))
        self.assertEqual(self.changes(old, self.models(a, b, {"model": "c.basalt"})), ({}, ["models"]))
        self.assertEqual(self.changes(old, self.models({**a, "alias": "Z", "max-context": 1}, b)), ({"A": ["max-context"]}, ["alias"]))
        # two profiles of one file: each is found by its alias, whatever its place
        twins = [{"model": "a.basalt", "alias": x, "spec": n} for n, x in enumerate("AB", 1)]
        self.assertEqual(self.changes(self.models(*twins), self.models({**twins[1], "spec": 5}, twins[0])), ({"B": ["spec"]}, []))
        nameless = [{"model": "a.basalt"}]
        self.assertEqual(self.changes(self.models(*nameless), self.models({"model": "a.basalt", "spec": 2})), ({"a.basalt": ["spec"]}, []))
        self.assertEqual(self.changes(self.models(*nameless), self.models({"model": "c.basalt"})), ({}, ["models"]))

    def test_adapters_belong_to_their_base(self):
        a, b = config()["models"]
        tuned = {"alias": "T", "base": "A", "adapter": "t.gguf"}
        old = self.models(a, b, tuned)
        self.assertEqual(self.changes(old, self.models(a, b)), ({"A": ["T.adapter"]}, []))
        self.assertEqual(self.changes(self.models(a, b), old), ({"A": ["T.adapter"]}, []))
        self.assertEqual(self.changes(old, self.models(a, b, {**tuned, "adapter": {"file": "t.gguf", "scale": 2}, "top-k": 5})),
                         ({"A": ["T.adapter", "T.top-k"]}, []))
        self.assertEqual(self.changes(old, self.models({**a, "adapter": "own.gguf"}, b, tuned)), ({"A": ["adapter"]}, []))
        routes = [{"adapter": "T", "match": ["word"]}]
        self.assertEqual(self.changes(old, self.models({**a, "adapter-routes": routes}, b, tuned)), ({"A": ["adapter-routes"]}, []))

    def test_an_engine_flag_a_model_does_not_have(self):
        """The start left `kv` of the "engine" block out for A: the file changes it for no model that runs with it."""
        lacks = lambda path, group: path.endswith("a.basalt") and group[0] == "--kv"
        old, a = config(), config()["models"][0]
        self.assertEqual(self.changes(old, config(engine={**old["engine"], "kv": "fp16"}), refused=lacks), ({}, []))
        self.assertEqual(self.changes(old, config(models=[a, {"model": "b.basalt", "alias": "B"}]), refused=lacks), ({"B": ["kv"]}, []))

    def test_a_file_the_next_start_refuses(self):
        old = config()
        a, b = old["models"]
        for new in ("", "{", "[]", '{"version": 1}', config(models=[]), config(models=[5]), config(engine={"kv": {"x": [1]}}),
                    config(server={"prot": 1}), config(server={"port": "x"}), self.models(a, {**b, "alias": "A"}),
                    self.models(a, {"alias": "T", "base": "nobody", "adapter": "t"}), self.models({**a, "gpu": "x"}),
                    self.models({"model": "a\0b", "alias": ["A"]}), config(engine={"adapter-routes": None}),
                    self.models({**a, "kvv": 1}, b), config(engine={"kvv": 1}), config(engine={"kv": "--hunter2"}), config(engine={"max-context": "abc"}), self.models({**a, "spec": "x"}, b),
                    config(server={"max-payload-mib": 0}), '{"version": 2, "models": ' + "[" * 100000 + "]" * 100000 + "}"):
            with self.subTest(new=new):
                self.assertEqual(self.changes(old, new), "invalid")

    def test_a_mistyped_name_the_start_left_out(self):
        """The server runs with it under "engine": no model takes it, so the file has no error that keeps it from starting."""
        old, typo = config(), config(engine={**config()["engine"], "kvv": 1})
        lacks = lambda path, group: group[0] == "--kvv"
        self.assertEqual(self.changes(typo, {**typo, "server": {"port": 1}}, refused=lacks), ({}, ["port"]))
        self.assertEqual(self.changes(typo, old, refused=lacks), ({}, []))

    def test_a_model_file_that_goes_and_comes_back(self):
        """The config file stays as it is, so only the model files can tell."""
        model = self.path.with_name("a.basalt")
        model.touch()
        self.path.write_text(json.dumps(self.models({"model": "a.basalt", "alias": "A"})))
        words = ["--engine-bin", "/no/basalt", "--config", str(self.path)]
        tab = ConfigText(ConfigEditor(str(self.path), words, served=lambda: [("A", "a.basalt", "/models/a.basalt")]))
        tab.runs(model_settings(raising_parser(), words))
        self.assertIsNone(tab.pending())
        model.unlink()
        self.assertEqual(tab.pending(), {"reload": {}, "restart": [], "invalid": True})
        model.touch()
        self.assertIsNone(tab.pending())
        self.path.write_text(json.dumps(self.models({"model": "gone.basalt", "alias": "A"})))
        self.assertTrue(tab.pending()["invalid"])

    def test_names_only(self):
        """No value of the file reaches the answer, neither a setting's nor a refused one's."""
        old = config()
        for new in (config(server={"port": 8080, "cors-origin": "https://s3cret.example"}), config(server={"api-key": "s3cret"}),
                    config(engine={"kv": "s3cret"}), config(server={"port": "s3cret"}),
                    config(engine={"conversation-cache-dir": "--s3cret"}), config(engine={"--s3cret": 1}),
                    self.models({**old["models"][0], "conversation-cache-dir": "--s3cret"})):
            self.assertNotIn("s3cret", json.dumps(self.changes(old, new)))


class Served(unittest.TestCase):
    """A server of its own: what /v1/status says of the file it was started with."""

    def test_status(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "c.json"
            path.write_text(json.dumps(config(server={"port": 0})))
            port = free_port()
            out = open(Path(d) / "out", "w+", encoding="utf-8")
            server = subprocess.Popen([sys.executable, "-m", "serve.server", "--mock-engine", "--config", str(path), "--port", str(port),
                                       "--temperature", "0.3"], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
                                      env={**os.environ, "BASALT_LOG_COLORS": "off"})
            try:
                self.until(lambda: "[server] ready" in Path(d, "out").read_text(encoding="utf-8"))

                def status():
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    c.request("GET", "/v1/status")
                    got = json.loads(c.getresponse().read())
                    c.close()
                    return got.get("config")
                same = {"reload": {}, "restart": [], "invalid": False}
                self.assertEqual(self.until(status), same)
                path.write_text(json.dumps(config(server={"port": 1}, engine={"kv": "fp16", "temperature": 1, "max-running": 2})))
                self.assertEqual(status(), {**same, "reload": {"A": ["kv"]}})
                path.write_text("{")
                self.assertEqual(status(), {**same, "invalid": True})
                path.write_text(json.dumps(config(server={"port": 0})))
                self.assertEqual(status(), same)
            finally:
                server.terminate()
                server.wait(30)
                out.close()

    def until(self, ask):
        end = time.monotonic() + 60
        while not (got := ask()):
            self.assertLess(time.monotonic(), end, "the server did not get there")
            time.sleep(0.05)
        return got


if __name__ == "__main__":
    unittest.main()
