"""Once shutdown has begun, a request still in flight does not start the engine again."""
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from serve.engine import lifeline
from serve.engine.errors import EngineDied
from serve.engine.process import ProcessEngine
from serve.engine.vision import Vision
from serve.frontend import ChatTemplate
from serve.handler import serve
from serve.service import Service
from serve.tests.test_lifecycle import ResidentEngine
from serve.util.text import ByteTokenizer

ROOT = Path(__file__).resolve().parents[2]


class Stopping(unittest.TestCase):
    def setUp(self):
        tok = ByteTokenizer()
        self.engine = ResidentEngine(tok)
        self.svc = Service(self.engine, tok, ChatTemplate.from_file(ROOT / "serve/chat_template.jinja"))
        self.httpd = serve(self.svc, port=0)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_a_stopped_server_does_not_restart_the_engine(self):
        self.svc.load()
        self.assertEqual(self.engine.starts, 1)
        self.svc.stop()
        self.engine.close()                              # what shutdown does next
        with self.assertRaises(EngineDied):
            self.svc.load()
        with self.assertRaises(EngineDied):
            self.svc.ensure_loaded()
        self.assertEqual(self.engine.starts, 1)

    def test_a_request_after_stop_is_a_503(self):
        self.svc.load()
        self.svc.stop()
        self.engine.close()
        req = urllib.request.Request(self.base + "/v1/chat/completions", method="POST",
                                     data=json.dumps({"model": "basalt", "messages": [{"role": "user", "content": "hi"}]}).encode(),
                                     headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=10)
        with caught.exception:
            self.assertEqual(caught.exception.code, 503)
        self.assertEqual(self.engine.starts, 1)

    @unittest.skipIf(os.name == "nt", "signals between processes")
    def test_a_second_term_does_not_cut_the_stop_short(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        p = subprocess.Popen([sys.executable, "-m", "serve.server", "--mock-engine", "--port", str(port)], cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            for line in p.stdout:
                if "[server] ready" in line:
                    break
            time.sleep(1)                               # the handler goes in just after this line
            p.send_signal(signal.SIGTERM)
            p.send_signal(signal.SIGTERM)
            out, _ = p.communicate(timeout=30)
        finally:
            p.kill()
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("[server] stopped", out)
        self.assertNotIn("Traceback", out)

    def test_shutdown_stops_the_service_first(self):
        source = (ROOT / "serve/server.py").read_text()
        closers = source[source.index("closers = ["):]
        self.assertLess(closers.index("router.stop"), closers.index("s.engine"))


LOADING_ENGINE = '''import sys, time
with open(sys.argv[sys.argv.index("--starts") + 1], "a") as f:
    f.write("x")
if "--fail" in sys.argv:
    sys.exit(1)
time.sleep(40)
'''


class StoppingALoad(unittest.TestCase):
    """Shutdown ends a load under way: its engine and its retries, whichever step the loading thread is at."""

    def start(self, *args):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        script, self.starts = Path(tmp.name) / "fake_engine.py", Path(tmp.name) / "starts"
        script.write_text(LOADING_ENGINE, encoding="utf-8")
        real, self.children = subprocess.Popen, []

        def popen(cmd, **kw):
            self.children.append(real([sys.executable, str(script), *cmd[1:]], **kw))
            return self.children[-1]

        patch = mock.patch.object(subprocess, "Popen", popen)
        patch.start()
        self.addCleanup(patch.stop)
        tok = ByteTokenizer()
        self.engine = ProcessEngine("basalt", ["--starts", str(self.starts), *args], lazy=True)
        self.engine.RESTART_RETRY_S = 40.0
        self.svc = Service(self.engine, tok, ChatTemplate.from_file(ROOT / "serve/chat_template.jinja"))
        self.addCleanup(lambda: [c.kill() for c in self.children])
        self.error = None
        self.loader = threading.Thread(target=self.load, daemon=True)

    def load(self):
        try:
            self.svc.load()
        except EngineDied as e:
            self.error = e

    def stop(self):
        def end():
            self.svc.stop()
            self.engine.close()

        stopper = threading.Thread(target=end, daemon=True)
        stopper.start()
        stopper.join(20)
        self.assertFalse(stopper.is_alive(), "the stop waited for the load")
        self.loader.join(20)
        self.assertEqual(str(self.error), "the server is stopping")
        self.assertIsNone(self.engine.proc)
        self.assertFalse(self.engine.loading or self.engine.starting)
        self.assertTrue(all(c.poll() is not None for c in self.children))

    def wait_for(self, ready):
        deadline = time.monotonic() + 20
        while not ready():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_while_the_engine_loads(self):
        self.start()
        self.loader.start()
        self.wait_for(lambda: self.starts.exists() and self.starts.read_text())
        self.stop()
        self.assertEqual(self.starts.read_text(), "x")

    def test_while_the_vision_encoder_loads(self):
        self.start()
        vision = Vision({"vision_bin": "basalt-vision", "model": "x"}, start=False)
        self.addCleanup(vision.close)
        vision.spawn = (["basalt-vision", "--starts", str(self.starts)], None, None)
        self.svc.vision = vision
        self.loader.start()
        self.wait_for(lambda: self.starts.exists() and self.starts.read_text())
        self.svc.stop()
        began = time.monotonic()
        vision.close()
        self.assertLess(time.monotonic() - began, 5, "the stop waited for the encoder to read QUIT")
        self.stop()
        self.assertEqual(self.starts.read_text(), "x")
        self.assertIsNone(vision.proc)

    def test_between_two_tries(self):
        self.start("--fail")
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.loader.start()
            self.wait_for(lambda: "retrying in" in out.getvalue())
            self.stop()
        self.assertEqual(self.starts.read_text(), "x")

    def test_while_the_engine_is_launched(self):
        self.start()
        launching, go_on, launch = threading.Event(), threading.Event(), lifeline.popen

        def slow(*args, **kw):
            launching.set()
            go_on.wait(20)
            return launch(*args, **kw)

        with mock.patch.object(lifeline, "popen", slow):
            self.loader.start()
            self.assertTrue(launching.wait(20))
            threading.Timer(0.3, go_on.set).start()
            self.stop()
        self.assertEqual(len(self.children), 1)

    def test_a_restart_after_the_stop_starts_nothing(self):
        self.start()
        self.svc.stop()
        self.engine.close()
        with self.assertRaises(EngineDied):              # a loader that had passed the service's own check
            self.engine.restart(tries=1)
        self.assertEqual(self.children, [])
        self.assertFalse(self.engine.loading or self.engine.starting)


if __name__ == "__main__":
    unittest.main()
