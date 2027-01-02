"""The console's memory check (serve/fit.py): which start is planned, what is counted free, who may ask, and that the server is
held meanwhile and never after."""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from serve.config_edit import ConfigEditor
from serve.engine.errors import ClientGone, EngineDied, GpuBusy, ModelBusy, ServerPaused
from serve.engine.vision import flag_refused
from serve.fit import UNKNOWN, Fit, gpu_places
from serve.router import Router
from serve.startup import Shared
from serve.tests import test_salty_api
from serve.tests.test_router import Base

MEMORY = {"kv": "int8", "context": 4096, "verdict": "fits", "why": "", "cards": [], "host": {},
          "largest_context": {"int8": {"starts": 8192, "fits": 4096}}}
PLAN = {"error": "", "warning": "", "notes": [], "devices": "0", "cards": [{"visible": 0, "smi": 0, "token": "0", "name": "RTX"}],
        "kv": {"supported": ["int8", "fp8"], "default": "int8", "experimental": []}, "max_context": 65536, "memory": MEMORY}
CONFIG = {"version": 2, "engine": {"kv": "fp8", "ple-io": "ram"}, "models": [
    {"model": "one.basalt", "alias": "one", "max-context": 32768, "gpu": "0"}, {"model": "two.basalt", "vision": "dynamic"}]}
# the engine: its words go to a file, `wait` keeps it running
STUB = ("import json, pathlib, sys, time\n"
        "here = pathlib.Path(__file__).parent\n"
        "(here / 'words').write_text(json.dumps(sys.argv[1:]))\n"
        "while (here / 'wait').exists(): time.sleep(0.02)\n"
        "print((here / 'plan').read_text())\n")


class Engine:
    """A folder with two configured packs, an unused one, and a stand-in for the engine binary."""

    def make(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name).resolve()
        for name in ("one", "two", "three"):
            (self.dir / f"{name}.basalt").touch()
        (self.dir / "engine.py").write_text(STUB)
        (self.dir / "plan").write_text(json.dumps(PLAN))
        self.path = self.dir / "config.json"
        self.path.write_text(json.dumps(CONFIG))
        self.procs = []

        def popen(cmd, **kw):
            self.procs.append(subprocess.Popen([sys.executable, str(self.dir / "engine.py"), *cmd[1:]], **kw))
            return self.procs[-1]
        for p in (mock.patch("serve.fit.lifeline.popen", popen), mock.patch("serve.fit.flag_refused", return_value=False)):
            p.start()
            self.addCleanup(p.stop)

    def editor(self, *cli, config=True):
        cli = ["--engine-bin", "engine", *(["--config", str(self.path)] if config else []), *cli]
        return ConfigEditor(str(self.path) if config else None, cli, "engine")

    def words(self):
        return json.loads((self.dir / "words").read_text())


class Planned(Engine, unittest.TestCase):
    """What the engine is asked."""

    def setUp(self):
        self.make()
        self.router = Router([], shared=Shared([]))

    def fit(self, *cli, **kw):
        return Fit(self.router, self.editor(*cli, **kw))

    def ask(self, req, *cli, **kw):
        out = self.fit(*cli, **kw).answer(req, threading.Event())
        self.assertIsNone(self.router.hold)
        return out

    def refused(self, req, text, *cli, **kw):
        with self.assertRaises(ValueError) as e:
            self.ask(req, *cli, **kw)
        self.assertIn(text, str(e.exception))
        self.assertEqual(self.procs, [])

    def test_the_choices(self):
        self.assertEqual(self.ask({}), {"models": [{"model": "one", "context": 32768, "kv": "fp8"}, {"model": "two.basalt", "context": None, "kv": "fp8"}],
                                        "packs": [str(self.dir / "three.basalt")], "fixed": {}})
        self.assertEqual(self.ask({}, "--kv=int8", "--max-context", "4096")["fixed"], {"kv": "int8", "max-context": "4096"})
        self.assertEqual(self.procs, [])

    def test_the_start_the_config_asks_for(self):
        out = self.ask({"model": "one", "context": 4096, "kv": "int8"}, "--ubatch", "256")
        self.assertEqual(self.words(), ["--model", str(self.dir / "one.basalt"), "--serve", "--kv", "fp8", "--ple-io", "ram", "--max-context", "32768",
                                        "--ubatch", "256", "--max-context", "4096", "--kv", "int8", "--gpu-plan", "--gpu", "0"])
        self.assertEqual(out, {"warning": "", "notes": [], "kv": PLAN["kv"], "max_context": 65536, "memory": MEMORY, "memory_reason": None,
                               "cards": [{"visible": 0, "name": "RTX"}], "loaded": None})
        self.ask({"model": "two.basalt"})
        self.assertEqual(self.words()[2:], ["--serve", "--kv", "fp8", "--ple-io", "ram", "--vision", "--gpu-plan"])

    def test_the_asked_values_win_over_the_command_line(self):
        self.ask({"model": "one", "context": 4096, "kv": "int8"}, "--max-context", "9999", "--kv", "fp8")
        words = self.words()
        last = {f: words[len(words) - 1 - words[::-1].index(f) + 1] for f in ("--max-context", "--kv")}
        self.assertEqual(last, {"--max-context": "4096", "--kv": "int8"})

    def test_a_shared_flag_the_model_lacks_is_left_out(self):
        asked = []

        def lacks(engine, path, group, run):
            asked.append(path)
            return group[0] == "--kv"
        with mock.patch("serve.fit.flag_refused", side_effect=lacks):
            row = self.ask({})["models"][1]                     # the page shows the row's KV type and sends none (test_web_fit.cjs)
            self.ask({"model": row["model"]})
        self.assertEqual(row["kv"], "fp8")
        self.assertNotIn("--kv", self.words())
        self.assertIn("--ple-io", self.words())
        self.assertEqual(set(asked), {str(self.dir / "two.basalt")})

    def test_an_unused_pack_is_a_new_entry(self):
        before = self.path.read_bytes()
        self.ask({"pack": str(self.dir / "three.basalt"), "context": 2048})
        self.assertEqual(self.words()[:3] + self.words()[-3:], ["--model", str(self.dir / "three.basalt"), "--serve", "--max-context", "2048", "--gpu-plan"])
        self.assertIn("--ple-io", self.words())
        self.assertEqual(self.path.read_bytes(), before)

    def test_without_a_config_file(self):
        cli = "--model", str(self.dir / "one.basalt"), "--kv", "fp8"
        self.assertEqual(self.ask({}, *cli, config=False), {"models": [{"model": "one.basalt", "context": None, "kv": "fp8"}], "packs": [],
                                                            "fixed": {"kv": "fp8"}})
        self.ask({"model": "one.basalt", "kv": "int8"}, *cli, config=False)
        self.assertEqual(self.words()[2:], ["--serve", "--kv", "fp8", "--kv", "int8", "--gpu-plan"])

    def test_what_is_not_planned(self):
        self.path.write_text(json.dumps({**CONFIG, "models": [{**CONFIG["models"][0], "gpu": "0,1", "gpu-mode": "pool"}]}))
        self.refused({"model": "one"}, "gpu-mode pool")
        self.path.write_text(json.dumps(CONFIG))
        self.refused({"model": "one"}, "--mock-engine", "--mock-engine")
        for req in ({"model": "one", "pack": "x"}, {"kv": "int8"}, {"model": "one", "gpu": "1"}):
            self.refused(req, "send {")
        for context in (0, -1, 1.5, True, "9", 2**31):
            self.refused({"model": "one", "context": context}, "context: a whole number")
        for kv in ("--gpu", "nope", 7, ["int8"]):
            self.refused({"model": "one", "kv": kv}, "kv")
        (self.dir / "one.basalt").unlink()
        self.refused({"model": "one"}, "file not found")

    def test_only_the_servers_own_list_is_planned(self):
        """A file that is there and one that is not get the same answer."""
        (self.dir / "sub").mkdir()
        (self.dir / "sub/four.basalt").touch()
        for pack in (str(self.dir / "sub/four.basalt"), "/nowhere.basalt", "three.basalt", str(self.dir / "sub/../three.basalt"),
                     str(self.dir / "one.basalt"), str(self.path), None, 1, ["x"]):
            with self.assertRaises(ValueError) as e:
                self.ask({"pack": pack})
            self.assertEqual(str(e.exception), UNKNOWN)
        for model in (str(self.dir / "one.basalt"), "ONE", "models[0]", str(self.dir / "three.basalt"), None, {}):
            with self.assertRaises(ValueError) as e:
                self.ask({"model": model})
            self.assertEqual(str(e.exception), UNKNOWN)

    def test_a_model_without_a_dry_run(self):
        (self.dir / "plan").write_text(json.dumps({**PLAN, "memory": None, "memory_reason": "it sizes as it loads"}))
        out = self.ask({"model": "one"})
        self.assertEqual((out["memory"], out["memory_reason"]), (None, "it sizes as it loads"))


class Loaded(Engine, unittest.TestCase):
    """What the processes a start ends hold counts as free; what stays, or can't be read, is named."""

    def setUp(self):
        self.make()
        self.router = Router([], shared=Shared([]))

    def run_with(self, *procs, vram, ram=1000, visible=None, pool=(), model="one", cards=(0,), **router):
        """procs: (engine pid, asleep, encoder pid or None, encoder mode), each loaded and on the card of its place. The planned
        start needs `cards`; `router`: its max_loaded and cache_mib."""
        alive = lambda pid: pid and mock.Mock(pid=pid, poll=lambda: None)
        self.router = Router([], shared=Shared([]), **router)
        self.svcs = [mock.Mock(loading=False, model="one" if i == 0 else f"m{i}", gpu_indices=[i], vision_card=None, engine=mock.Mock(proc=alive(pid), asleep=asleep),
                               vision=mock.Mock(proc=alive(enc), mode=mode, asleep=False)) for i, (pid, asleep, enc, mode) in enumerate(procs)]
        self.router.engines = self.svcs
        self.router.services = [s for i, s in enumerate(self.svcs) if i not in pool[1:]]
        self.router.pools = {self.svcs[pool[0]]: [self.svcs[i] for i in pool]} if pool else {}
        self.router.primary = {self.svcs[i]: self.svcs[pool[0]] for i in pool}
        self.router.active.update(dict.fromkeys(self.router.services))
        return self.plan(vram, ram, visible, model, cards)

    def plan(self, vram, ram=1000, visible=None, model="one", cards=(0,)):
        (self.dir / "plan").write_text(json.dumps({**PLAN, "devices": ",".join(map(str, cards)), "cards": [{"visible": c, "smi": c} for c in cards]}))
        env = {k: v for k, v in os.environ.items() if k != "CUDA_VISIBLE_DEVICES"} | ({"CUDA_VISIBLE_DEVICES": visible} if visible else {})
        req = {"model": model} if model else {"pack": str(self.dir / "three.basalt")}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("serve.fit.process_by_gpu", side_effect=vram.get), \
             mock.patch("serve.fit.process_ram_mib", side_effect=ram.get if isinstance(ram, dict) else lambda pid: ram):
            self.loaded = Fit(self.router, self.editor()).answer(req, threading.Event())["loaded"]
        words = self.words()
        return (self.loaded and {k: self.loaded[k] for k in ("vram_mib", "ram_mib")},
                words[words.index("--plan-reclaim-mib") + 1] if "--plan-reclaim-mib" in words else None)

    def test_a_model_on_another_card_stays(self):
        procs, vram, ram = [(1, False, None, None), (2, False, None, None)], {1: {0: 20000}, 2: {1: 20000}}, {1: 1000, 2: 60000}
        self.assertEqual(self.run_with(*procs, vram=vram, ram=ram, max_loaded=2), ({"vram_mib": 20000, "ram_mib": 1000}, "0:20000,host:1000"))
        self.assertEqual((self.loaded["stays"], self.loaded["parks"]), (["m1"], []))
        # a new entry on the other card, or on both; with one model at a time both end wherever the start is
        self.assertEqual(self.plan(vram, ram, model=None, cards=(1,)), ({"vram_mib": 20000, "ram_mib": 60000}, "1:20000,host:60000"))
        self.assertEqual(self.loaded["stays"], ["one"])
        self.assertEqual(self.plan(vram, ram, cards=(0, 1)), ({"vram_mib": 40000, "ram_mib": 61000}, "0:20000,1:20000,host:61000"))
        self.assertEqual(self.loaded["stays"], [])
        self.assertEqual(self.run_with(*procs, vram=vram, ram=ram), ({"vram_mib": 40000, "ram_mib": 61000}, "0:20000,1:20000,host:61000"))
        self.assertEqual(self.loaded["stays"], [])

    def test_the_router_picks_what_a_full_count_ends(self):
        self.run_with(*[(i + 1, False, None, None) for i in range(3)], vram={i + 1: {i: 10} for i in range(3)}, max_loaded=3, model=None, cards=(5,))
        self.assertEqual((self.loaded["stays"], self.loaded["vram_mib"]), (["m1", "m2"], 10))
        self.router.active.move_to_end(self.svcs[0])            # used last now
        self.plan({i + 1: {i: 10} for i in range(3)}, model=None, cards=(5,))
        self.assertEqual(self.loaded["stays"], ["one", "m2"])

    def test_the_card_of_a_numbered_encoder_is_needed_too(self):
        self.path.write_text(json.dumps({**CONFIG, "models": [{**CONFIG["models"][0], "vision": "1"}]}))
        self.run_with((1, False, None, None), (2, False, None, None), vram={1: {0: 5}, 2: {1: 7}}, max_loaded=2)
        self.assertEqual((self.loaded["stays"], self.loaded["vram_mib"]), ([], 12))

    def test_ram_that_the_model_cache_may_keep_is_not_counted(self):
        vram, ram = {1: {0: 300}, 2: {0: 40}, 3: {}}, {1: 1000, 2: 60000, 3: 7000}
        self.assertEqual(self.run_with((1, False, None, None), (2, False, None, None), (3, True, None, None), vram=vram, ram=ram, cache_mib=90000),
                         ({"vram_mib": 340, "ram_mib": 1000}, "0:340,host:1000"))
        self.assertEqual((self.loaded["stays"], self.loaded["parks"]), ([], ["m1", "m2"]))
        del self.router.active[self.svcs[2]]                    # parked before: no start ends it, but for its own
        self.plan(vram, ram)
        self.assertEqual((self.loaded["stays"], self.loaded["parks"]), (["m2"], ["m1"]))
        self.svcs[0].model, self.svcs[2].model = "m0", "one"
        self.assertEqual(self.plan(vram, ram), ({"vram_mib": 340, "ram_mib": 7000}, "0:340,host:7000"))
        self.assertEqual((self.loaded["stays"], self.loaded["parks"]), ([], ["m0", "m1"]))

    def test_engines_and_encoders_on_one_card_are_summed(self):
        got = self.run_with((1, False, 2, "gpu"), (3, False, None, None), vram={1: {0: 100, 1: 5}, 2: {0: 20}, 3: {0: 3}})
        self.assertEqual(got, ({"vram_mib": 128, "ram_mib": 3000}, "0:123,1:5,host:3000"))

    def test_the_cards_have_the_numbers_of_gpu(self):
        self.assertEqual(self.run_with((1, False, None, None), vram={1: {3: 100, 1: 5}}, visible="3,1")[1], "0:100,1:5,host:1000")
        self.assertEqual(self.run_with((1, False, None, None), vram={1: {0: 100}}, visible="GPU-aa"), ({"vram_mib": None, "ram_mib": 1000}, "host:1000"))

    def test_what_cannot_be_read_is_named_and_never_zero(self):
        self.assertEqual(self.run_with((1, False, None, None), (2, False, None, None), vram={1: {0: 9}}),
                         ({"vram_mib": None, "ram_mib": 2000}, "host:2000"))
        self.assertEqual(self.run_with((1, False, None, None), vram={1: {0: 9}}, ram={}), ({"vram_mib": 9, "ram_mib": None}, "0:9"))
        self.assertEqual(self.run_with((1, False, None, None), vram={}, ram={}), ({"vram_mib": None, "ram_mib": None}, None))

    def test_a_sleeping_engine_and_a_cpu_encoder_hold_no_vram(self):
        self.assertEqual(self.run_with((1, True, 2, "cpu"), vram={}), ({"vram_mib": 0, "ram_mib": 2000}, "host:2000"))

    def test_the_ram_replicas_share_is_not_counted_twice(self):
        self.assertEqual(self.run_with((1, False, None, None), (2, False, None, None), vram={1: {0: 9}, 2: {1: 9}}, pool=(0, 1)),
                         ({"vram_mib": 18, "ram_mib": None}, "0:9,1:9"))

    def test_nothing_loaded(self):
        self.assertEqual(self.run_with((None, False, None, None), vram={}), (None, None))

    def test_places(self):
        for visible, want in (("2,0", {2: 0, 0: 1}), ("GPU-1,0", {}), ("", {})):
            with mock.patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": visible}):
                self.assertEqual(gpu_places(), want)


class Held(Engine, Base):
    """The server while a plan runs, and after it ended any way it can."""

    def setUp(self):
        self.make()
        super().setUp()
        self.fit = self.router.shared.fit = Fit(self.router, self.editor())
        self.wait = self.dir / "wait"

    def tearDown(self):
        self.wait.unlink(missing_ok=True)
        super().tearDown()

    def start(self, gone=None):
        """A plan that runs until `wait` goes, and where its end is put."""
        self.wait_until(lambda: self.router.drained(None))       # the last reply's request has left
        self.wait.touch()
        out, before = {}, len(self.procs)

        def run():
            try:
                out["end"] = self.fit.answer({"model": "one"}, gone or threading.Event())
            except Exception as e:  # noqa: BLE001
                out["end"] = e
        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.wait_until(lambda: len(self.procs) > before and self.router.hold)
        return t, out

    def assert_free(self):
        r = self.router
        self.assertEqual((r.hold, r._unloading, r.swap), (None, None, None))
        for s in r.engines:
            self.assertTrue(s.fifo.acquire(blocking=False))
            s.fifo.release()
        self.assertTrue(all(p.poll() is not None for p in self.procs))

    def test_requests_wait_and_then_go(self):
        self.chat("A")
        t, out = self.start()
        got = {}
        a, b = self.chat_later("A", got), self.chat_later("B", got)
        self.wait_until(lambda: len(self.router.waiting()) == 2)
        by = {n: len(self.router.waiting(s)) for n, s in self.svcs.items()}
        self.assertEqual(by, {"A": 1, "B": 1})
        self.assertEqual(self.order(), [("start", "A")])
        self.wait.unlink()
        for x in (t, a, b):
            x.join(10)
        self.assertEqual((got["A"][0], got["B"][0], out["end"]["memory"]), (200, 200, MEMORY))
        self.assert_free()

    def test_nothing_else_touches_an_engine(self):
        self.chat("A")
        t, _ = self.start()
        r, a = self.router, self.svcs["A"]
        self.assertEqual([str(x) for x in (r.unload(a), r.sleep_model(a), r.sleep_control(), a.unload())], ["busy"] * 4)
        self.assertIn("a memory check", r.unload(a).reason)
        load = r.preload(self.svcs["B"])                        # waits in the queue
        self.assertFalse(r.wait(load, 0.3))
        for call in (lambda: r.hold_server("x", "y"), lambda: r.hold_model(a, "x", "y"), lambda: self.fit.answer({"model": "one"}, threading.Event())):
            with self.assertRaisesRegex(ModelBusy, "the server is held by a memory check"):
                call()
        self.assertEqual(self.order(), [("start", "A")])
        self.wait.unlink()
        t.join(10)
        self.assertTrue(r.wait(load, 10))
        self.wait_until(lambda: r.swap is None)
        self.assert_free()

    def test_refused_while_anything_runs(self):
        r, a = self.router, self.svcs["A"]

        def busy(error=ModelBusy):
            with self.assertRaises(error):
                self.fit.answer({"model": "one"}, threading.Event())
            self.assertEqual((r.hold, self.procs), (None, []))
        r.enter(a)
        busy()
        r.exit(a)
        a.loading = True                                        # the load at start, which the router does not know of
        busy()
        a.loading = False
        self.svcs["B"].fifo.acquire()                           # an idle sleep or a resize; A's turn is given back
        busy()
        self.assertTrue(a.fifo.acquire(blocking=False))
        a.fifo.release()
        self.svcs["B"].fifo.release()
        r._unloading = a
        busy()
        r._unloading = None
        r.pause()
        busy(ServerPaused)
        r.paused, r.slept = False, [a]
        busy(GpuBusy)
        r.slept = []
        self.fit.reloader = mock.Mock(lock=threading.Lock(), job=mock.Mock(running=True, model="A"))
        busy()
        self.assert_free()

    def test_an_error_leaves_nothing_held(self):
        (self.dir / "plan").write_text('{"error": "gpu 3: no such card"}')
        with self.assertRaisesRegex(ValueError, "no such card"):
            self.fit.answer({"model": "one"}, threading.Event())
        with mock.patch("serve.fit.lifeline.popen", side_effect=OSError), self.assertRaisesRegex(ValueError, "could not check"):
            self.fit.answer({"model": "one"}, threading.Event())
        with mock.patch.object(self.fit, "_loaded", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.fit.answer({"model": "one"}, threading.Event())
        self.assert_free()
        self.assertEqual(self.chat("A")[0], 200)

    def test_a_timeout_ends_the_engine(self):
        self.wait.touch()
        with mock.patch("serve.fit.LIMIT_S", 0.3), \
             self.assertRaisesRegex(ValueError, "did not answer within 0.3 s"):
            self.fit.answer({"model": "one"}, threading.Event())
        self.assert_free()

    def test_a_client_that_leaves_ends_it(self):
        gone = threading.Event()
        t, out = self.start(gone)
        gone.set()
        t.join(10)
        self.assertIsInstance(out["end"], ClientGone)
        self.assert_free()

    def test_the_questions_about_the_flags_are_held_ended_and_timed_too(self):
        with mock.patch("serve.fit.flag_refused", flag_refused):
            gone = threading.Event()
            t, out = self.start(gone)
            self.wait_until(lambda: len(self.procs) == 2)       # one for each shared flag
            with self.assertRaisesRegex(ModelBusy, "a memory check"):
                self.fit.answer({"model": "one"}, threading.Event())
            self.assertEqual(len(self.procs), 2)
            gone.set()
            t.join(10)
            self.assertIsInstance(out["end"], ClientGone)
            self.assert_free()
            with self.assertRaises(ClientGone):
                self.fit.answer({"model": "one"}, gone)
            self.assertEqual(len(self.procs), 2)
            with mock.patch("serve.fit.LIMIT_S", 0.3), self.assertRaisesRegex(ValueError, "did not answer within 0.3 s"):
                self.fit.answer({"model": "one"}, threading.Event())
            self.assertEqual(len(self.procs), 4)
            self.assert_free()

    def test_a_closed_page_ends_it(self):
        self.wait.touch()
        own = f"127.0.0.1:{self.port}"
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("POST", "/api/fit", json.dumps({"model": "one"}), {"Content-Type": "application/json", "Origin": f"http://{own}"})
        self.wait_until(lambda: self.procs and self.router.hold)
        c.sock.close()
        c.close()
        self.wait_until(lambda: self.router.hold is None)
        self.assert_free()

    def test_a_shutdown_ends_it(self):
        t, out = self.start()
        got = {}
        a = self.chat_later("A", got)
        self.wait_until(self.router.waiting)
        self.router.stop()
        t.join(10)
        a.join(10)
        self.assertIsInstance(out["end"], EngineDied)
        self.assertEqual(got["A"][0], 503)
        self.assert_free()

    def test_a_pause_meanwhile_stands(self):
        t, out = self.start()
        self.assertEqual(self.router.pause(unload=True), "busy")
        self.wait.unlink()
        t.join(10)
        self.assertEqual((out["end"]["memory"], self.router.paused), (MEMORY, True))
        self.assert_free()


class Routes(Engine, unittest.TestCase):
    """Who may ask: the rules of a save, tested in test_salty_api; here that they hold."""
    post, lan = test_salty_api.Changes.post, test_salty_api.Changes.from_lan

    def start(self, web_port=None, **shared):
        self.make()
        out = mock.patch("builtins.print")
        out.start()
        self.addCleanup(out.stop)
        test_salty_api.Changes.start(self, web_port=web_port, **shared)
        router = self.httpd.router
        router.shared.fit = Fit(router, self.editor())

    def test_the_page_plans(self):
        self.start()
        self.assertEqual(self.post("/api/fit", {})[1]["models"][0]["model"], "one")
        code, out = self.post("/api/fit", {"model": "one"})
        self.assertEqual((code, out["memory"]), (200, MEMORY))
        self.assertEqual(self.post("/api/fit", {"model": "one"}, **self.lan())[0], 200)
        code, out = self.post("/api/fit", {"pack": "/etc/passwd"})
        self.assertEqual((code, out["error"]["message"]), (400, UNKNOWN))
        self.httpd.router.enter(self.httpd.router.services[0])
        self.assertEqual(self.post("/api/fit", {"model": "one"})[0], 409)

    def test_others_do_not(self):
        self.start(allowed_hosts=["*"])
        evil = f"evil.example:{self.port}"
        for how in ({"Origin": "https://evil.example"}, {"Sec_Fetch_Site": "cross-site"}, {"Host": evil, "Origin": f"http://{evil}"},
                    self.lan("8.8.8.8"), self.lan(X_Forwarded_For="192.168.1.9")):
            for body in ({}, {"model": "one"}):
                with self.subTest(how=how, body=body):
                    self.assertEqual(self.post("/api/fit", body, **how)[0], 403)
        self.assertEqual(self.procs, [])

    def test_the_key_and_the_ports(self):
        self.start(web_port=0, api_key="k")
        self.assertEqual(self.post("/api/fit", {"model": "one"})[0], 401)
        self.assertEqual(self.post("/api/fit", {"model": "one"}, Authorization="Bearer k", **self.lan("8.8.8.8"))[0], 200)
        self.assertEqual(self.post("/api/fit", {}, port=self.httpd.server_address[1], Authorization="Bearer k")[0], 404)

    def test_not_while_the_models_register(self):
        self.start()
        with mock.patch.object(type(self.httpd.router), "registering", mock.PropertyMock(return_value=True)):
            self.assertEqual(self.post("/api/fit", {"model": "one"})[0], 503)


if __name__ == "__main__":
    unittest.main()
