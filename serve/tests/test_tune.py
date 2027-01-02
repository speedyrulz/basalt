"""The console's auto-tune (serve/tune.py, serve/tune_pick.py): the decision on measured runs, what the benchmark is asked, who may
start it, and that nothing of a run is left however it ends."""
from __future__ import annotations

import itertools
import json
import os
import signal
import stat
import subprocess
import sys
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from serve.engine import lifeline
from serve.engine.errors import EngineStuck, GpuBusy, ModelBusy, ServerPaused
from serve.fit import UNKNOWN, Fit
from serve.router import Router
from serve.startup import Shared
from serve.tests import test_salty_api
from serve.tests.test_fit import CONFIG, Engine
from serve.tests.test_router import Base
from serve.tune import Tuner
from serve.tune_pick import candidates, compare, gain, leader, mixed, order

ROOT = Path(__file__).resolve().parents[2]


def rates(*rows):
    return [dict(zip(("conv", "struct", "prose"), row)) for row in rows]


# basalt-bench on an RTX 5090 at 400 W, Qwen4-35B-A3B: tok/s of conv, struct and prose, in the order they ran
DEFAULT = rates((568.0, 1432.1, 466.9), (609.1, 1447.4, 487.0), (547.3, 1400.7, 485.3), (584.4, 1444.3, 468.4), (568.2, 1416.5, 461.9),
                (572.8, 1447.5, 462.7), (592.5, 1445.5, 459.9), (559.0, 1424.5, 361.4), (556.6, 1442.1, 476.5), (596.1, 1448.0, 486.8))
TRIED = {("spec", 0): rates((344.1, 382.8, 337.3), (345.8, 382.2, 338.5)), ("spec", 4): rates((569.1, 1258.1, 467.8), (570.7, 1258.3, 491.7)),
         ("spec", 7): rates((586.6, 1434.6, 488.5), (590.2, 1419.8, 497.6)), ("spec", 12): rates((597.4, 1948.5, 471.5), (611.4, 1922.2, 343.2)),
         ("suffix-draft", 0): rates((568.8, 1442.7, 469.2), (542.8, 1431.0, 483.3)),
         ("suffix-draft", 6): rates((563.1, 1439.1, 474.0), (568.9, 1433.4, 483.9))}


class Decision(unittest.TestCase):
    def test_the_measured_runs_suggest_spec_12(self):
        self.assertEqual(leader(DEFAULT[-2:], TRIED), ("spec", 12))
        for base in itertools.combinations(DEFAULT, 2):         # also with the stalled run among the two
            self.assertEqual(leader(list(base), TRIED), ("spec", 12))

    def test_the_gain_is_on_structured_output_only(self):
        for base in itertools.combinations(DEFAULT, 3):
            for third in TRIED["spec", 12]:
                got = compare(list(base), [*TRIED["spec", 12], third] if third["prose"] > 400 else [*TRIED["spec", 12], TRIED["spec", 12][0]])
                self.assertEqual({t: c["clear"] for t, c in got.items()}, {"conv": False, "struct": True, "prose": False})
                self.assertTrue(0.3 < got["struct"]["change"] < 0.4)

    def test_equal_settings_are_never_faster_or_slower(self):
        for n in (2, 3):
            for base in itertools.combinations(range(len(DEFAULT)), n):
                for runs in itertools.combinations([i for i in range(len(DEFAULT)) if i not in base], n):
                    got = compare([DEFAULT[i] for i in base], [DEFAULT[i] for i in runs])
                    self.assertFalse(any(c["clear"] for c in got.values()), (base, runs, got))

    def test_a_stall_on_either_side_changes_nothing(self):
        slow = lambda run: {t: v * .74 for t, v in run.items()}
        base, runs = DEFAULT[-3:], [TRIED["spec", 12][0]] * 3
        for b, r in ((base, [slow(runs[0]), *runs[1:]]), ([slow(base[0]), *base[1:]], runs), ([slow(base[0]), *base[1:]], [slow(runs[0]), *runs[1:]]),
                     (base[:2], [slow(runs[0]), runs[1]]), ([slow(base[0]), base[1]], runs[:2])):
            self.assertGreater(gain(compare(b, r)), 1.3)
        self.assertEqual(gain(compare([slow(base[0]), *base[1:]], base)), 0)

    def test_a_gain_with_a_loss_is_no_win(self):
        both = compare(DEFAULT[-2:], rates((590, 1900, 400), (590, 1900, 400)))
        self.assertEqual((gain(both), mixed(both)), (0, True))
        self.assertEqual([s for s, runs in TRIED.items() if mixed(compare(DEFAULT[-2:], runs))], [])
        self.assertIsNone(leader(DEFAULT[-2:], {("spec", 4): TRIED["spec", 4]}))
        self.assertIsNone(leader(DEFAULT[-2:], {}))

    def test_a_noisy_machine_needs_more_than_the_margin(self):
        base = rates((600, 1400, 480), (600, 1900, 480), (600, 1420, 480))
        self.assertEqual(gain(compare(base, rates(*[(600, 1600, 480)] * 3))), 0)

    def test_what_is_tried(self):
        none = {"spec": None, "suffix-draft": None}
        self.assertEqual(candidates("qwen35moe", none, []), [("spec", 0), ("spec", 4), ("spec", 12), ("suffix-draft", 0), ("suffix-draft", 6)])
        self.assertEqual(candidates("qwen35moe", {"spec": "12", "suffix-draft": "0"}, []), [("spec", 0), ("spec", 4), ("suffix-draft", 6)])
        self.assertEqual(candidates("qwen35moe", none, ["spec"]), [("suffix-draft", 0), ("suffix-draft", 6)])
        self.assertEqual(candidates("mistral5", none, []), [("spec", 0), ("spec", 4), ("spec", 12)])     # no prompt lookup
        self.assertEqual(candidates("other", none, []), [])
        self.assertEqual(order([1, 2, 3]), [None, 1, 2, 3, 3, 2, 1, None])


EXPERTS = {"expert_slots": "10240", "spill_experts": "0"}      # of every run above, and pinned
# basalt-bench: notes its words, starts an engine that ignores TERM, waits while `wait` is there and prints the next measured run
BENCH = """#!{python}
import json, os, pathlib, signal, subprocess, sys, time
here = pathlib.Path(__file__).parent
words = sys.argv[1:]
engine = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(600)"],
                          stdout=subprocess.PIPE)
engine.stdout.readline()
with open(here / "ran", "a") as f:
    f.write(json.dumps({{"words": words, "pids": [os.getpid(), engine.pid], "tmp": os.environ["TMPDIR"]}}) + "\\n")
while (here / "wait").exists(): time.sleep(.02)
runs = json.loads((here / "runs").read_text())
key = " ".join(words[-2:])
got = runs[key if key in runs else "base"].pop(0)
(here / "runs").write_text(json.dumps(runs))
if isinstance(got, str):
    print("basalt-bench: error: " + got + " (engine log: " + os.environ["TMPDIR"] + "/basalt-bench-1/engine.log)", file=sys.stderr)
    os._exit(1)
info = runs["experts"].get(key, runs["experts"]["base"])
print(json.dumps({{"power_limit": "400 W", "lossy": got[3:], "engine_info": info, "results": [{{"test": "tg " + t, "tok_s": v}} for t, v in zip(("conv", "struct", "prose"), got)]}}))
"""


def gone(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] == "Z"
    except OSError:
        return True


@unittest.skipUnless(lifeline.LINUX, "Linux")
class Bench(Engine):
    """A config folder with a stand-in for the engine and one for basalt-bench beside it."""

    def make(self):
        super().make()
        (self.dir / "engine").touch()
        bench = self.dir / "basalt-bench"
        bench.write_text(BENCH.format(python=sys.executable))
        bench.chmod(bench.stat().st_mode | stat.S_IXUSR)
        self.wait = self.dir / "wait"
        row = lambda r: [r["conv"], r["struct"], r["prose"]]
        self.measured({"base": [row(r) for r in DEFAULT[-3:]], **{f"--{k} {v}": [row(r) for r in [*runs, runs[0]]] for (k, v), runs in TRIED.items()}})
        for p in (mock.patch("serve.tune.ModelFile", lambda path: mock.Mock(read=lambda name: '{"gguf_kv": {"general.architecture": "qwen35moe"}}')),
                  mock.patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: self.wait.unlink(missing_ok=True))

    def measured(self, runs):
        (self.dir / "runs").write_text(json.dumps({"experts": {"base": EXPERTS}, **runs}))

    def cli(self, *more, config=True):
        editor = self.editor(*more, config=config)
        editor.cli[editor.cli.index("engine")] = str(self.dir / "engine")
        return editor

    def ran(self):
        try:
            return [json.loads(x) for x in (self.dir / "ran").read_text().splitlines()]
        except OSError:
            return []

    def end(self, tuner):
        tuner.thread.join(30)
        self.assertFalse(tuner.thread.is_alive())
        return tuner.status()


class Asked(Bench, unittest.TestCase):
    """What is run, and what comes of it."""

    def setUp(self):
        self.make()
        self.router = Router([], shared=Shared([]))

    def tune(self, *cli, model="one", config=True):
        tuner = Tuner(self.router, Fit(self.router, self.cli(*cli, config=config)))
        tuner.answer({"model": model})
        return self.end(tuner)

    def refused(self, text, *cli, model="one"):
        with self.assertRaises(ValueError) as e:
            self.tune(*cli, model=model)
        self.assertIn(text, str(e.exception))
        self.assertEqual((self.ran(), self.router.hold), ([], None))

    def test_the_whole_run(self):
        before = self.path.read_bytes()
        job = self.tune()
        self.assertEqual((job["phase"], job["error"], job["restore_error"], job["total"]), ("done", None, None, 14))
        tried = [(r["key"], r["value"]) for r in job["runs"]]
        one_way = [(None, None), ("spec", 0), ("spec", 4), ("spec", 12), ("suffix-draft", 0), ("suffix-draft", 6)]
        self.assertEqual(tried, [*one_way, *one_way[::-1], ("spec", 12), (None, None)])
        self.assertEqual((job["verdict"]["key"], job["verdict"]["value"]), ("spec", 12))
        self.assertEqual({t: c["clear"] for t, c in job["verdict"]["changes"].items()}, {"conv": False, "struct": True, "prose": False})
        self.assertEqual({(r["experts"]["vram"], r["experts"]["ssd"]) for r in job["runs"]}, {(10240, 0)})
        self.assertEqual((job["compared"], job["mixed"]), (True, []))
        self.assertEqual((job["power"], job["now"]), (["400 W"], {"spec": None, "suffix-draft": None}))
        self.assertEqual(self.path.read_bytes(), before)
        runs = self.ran()
        self.assertTrue(all(gone(p) for r in runs for p in r["pids"]))
        self.assertFalse(any(Path(r["tmp"]).exists() for r in runs))
        self.assertEqual(len({r["tmp"] for r in runs}), 1)
        self.assertEqual(runs[0]["words"], ["--model", str(self.dir / "one.basalt"), "--gpu", "0", "--engine", str(self.dir / "engine"), "-t", "conv,struct,prose",
                                            "-o", "json", "--seed", "1", "--no-windows", "--", "--kv", "fp8", "--ple-io", "ram", "--max-context", "32768"])
        self.assertEqual(runs[1]["words"], [*runs[0]["words"], "--spec", "0"])

    def test_the_servers_own_files_stay_out(self):
        saved = self.dir / "learned.json"
        saved.write_text("{}")
        self.path.write_text(json.dumps({**CONFIG, "models": [{"model": "one.basalt", "alias": "one", "vision": "dynamic", "expert-profile-save": str(saved),
            "expert-profile-save-every": 5, "conversation-cache-disk-mib": 1000, "conversation-cache-dir": str(self.dir), "suffix-draft": 3}]}))
        self.tune()
        words = self.ran()[0]["words"]
        self.assertEqual(words[words.index("--") + 1:], ["--kv", "fp8", "--ple-io", "ram", "--suffix-draft", "3", "--vision", "--expert-profile", str(saved)])
        self.assertEqual(saved.read_text(), "{}")

    def test_a_key_of_the_command_line_is_not_tried(self):
        job = self.tune("--spec", "8")
        self.assertEqual({r["key"] for r in job["runs"]}, {None, "suffix-draft"})
        self.assertEqual((job["verdict"], job["total"], job["now"]["spec"]), (None, 6, "8"))

    def test_what_is_refused(self):
        self.refused("the command line sets spec and suffix-draft", "--spec", "8", "--suffix-draft", "3")
        self.refused(UNKNOWN, model=str(self.dir / "one.basalt"))
        self.refused("--mock-engine", "--mock-engine")
        (self.dir / "basalt-bench").unlink()
        self.refused("basalt-bench is not beside the engine")
        tuner = Tuner(self.router, Fit(self.router, self.cli()))
        for req in ({"model": "one", "spec": 12}, {"stop": 1}, {"stop": True, "model": "one"}, {"values": [1]}):
            with self.assertRaisesRegex(ValueError, "send {"):
                tuner.answer(req)
        with self.assertRaisesRegex(ModelBusy, "nothing is being tuned"):
            tuner.answer({"stop": True})
        self.assertEqual(tuner.answer({}), {"models": ["one", "two.basalt"], "job": None})

    def test_a_setting_that_fails_is_told_and_the_others_go_on(self):
        runs = json.loads((self.dir / "runs").read_text())
        self.measured({**runs, "--spec 0": ["spec 0: refused"], "--spec 4": [[900, 9000, 900, "draft-experts"]]})
        job = self.tune()
        self.assertEqual([r.get("error") for r in job["runs"]][1:4], ["spec 0: refused", "it changes the model's output, so its speed does not compare", None])
        self.assertEqual((job["verdict"]["value"], len(job["runs"]), job["total"]), (12, 12, 12))

    def test_the_experts_of_each_run_are_told(self):
        runs = json.loads((self.dir / "runs").read_text())
        self.measured({**runs, "experts": {"base": {"expert_slots": "798", "spill_experts": "20"}, "--spec 12": {"expert_slots": "672", "spill_experts": "146"}, "--spec 0": {}}})
        got = {(r["key"], r["value"]): r["experts"] for r in self.tune()["runs"]}
        self.assertEqual([got[None, None], got["spec", 12], got["spec", 0]], [{"vram": 798, "ssd": 20}, {"vram": 672, "ssd": 146}, {}])

    def test_no_verdict_says_what_it_was(self):
        flat, slow = [[556, 1442, 476]] * 3, [[344, 383, 337]] * 3
        others = ("--spec 0", "--spec 4", "--suffix-draft 0", "--suffix-draft 6")
        self.measured({"base": flat, **{k: slow for k in others}, "--spec 12": [[590, 1948, 420]] * 3})
        job = self.tune()
        self.assertEqual((job["phase"], job["verdict"], job["compared"], job["total"]), ("done", None, True, 12))
        self.assertEqual([(m["key"], m["value"]) for m in job["mixed"]], [("spec", 12)])
        self.assertEqual({t: (c["clear"], c["change"] > 0) for t, c in job["mixed"][0]["changes"].items()}, {"conv": (False, True), "struct": (True, True), "prose": (True, False)})
        self.measured({"base": flat, **{k: ["refused"] for k in (*others, "--spec 12")}})
        job = self.tune()
        self.assertEqual((job["phase"], job["verdict"], job["compared"], job["mixed"], len(job["runs"])), ("done", None, False, [], 7))

    def test_a_result_of_other_settings_is_told(self):
        tuner = Tuner(self.router, Fit(self.router, self.cli()))
        tuner.answer({"model": "one"})
        self.end(tuner)
        self.assertEqual((tuner.answer({})["job"]["changed"], tuner.job.verdict["value"]), (False, 12))
        kept = self.path.read_text()
        config = json.loads(kept)
        config["models"][1]["spec"] = 3                 # another model's
        self.path.write_text(json.dumps(config))
        self.assertFalse(tuner.answer({})["job"]["changed"])
        config["models"][0]["spec"] = 12
        self.path.write_text(json.dumps(config))
        self.assertTrue(tuner.answer({})["job"]["changed"])
        del config["models"][0]
        self.path.write_text(json.dumps(config))
        self.assertTrue(tuner.answer({})["job"]["changed"])
        self.path.write_text(kept)
        self.assertFalse(tuner.answer({})["job"]["changed"])

    def test_the_present_settings_have_to_run(self):
        self.measured({"base": ["not enough VRAM"]})
        job = self.tune()
        self.assertEqual((job["phase"], job["error"], job["runs"], self.router.hold), ("failed", "not enough VRAM", [], None))

    def test_a_failed_third_run_is_no_win(self):
        runs = json.loads((self.dir / "runs").read_text())
        runs["--spec 12"][2] = "lost"
        self.measured(runs)
        job = self.tune()
        self.assertEqual((job["phase"], job["verdict"], len(job["runs"])), ("done", None, 14))


class Held(Bench, Base):
    """The server during a run, and after one that ended any way it can."""

    def setUp(self):
        self.make()
        super().setUp()
        self.tuner = self.router.shared.tuner = Tuner(self.router, Fit(self.router, self.cli()))
        self.wait.touch()

    def tearDown(self):
        self.wait.unlink(missing_ok=True)
        super().tearDown()
        self.tuner.close()

    def chat(self, name):
        """A reply that has also left the router, which is some time after its client read it."""
        out = super().chat(name)
        self.wait_until(lambda: self.router.drained(None))
        return out

    def start(self):
        self.tuner.answer({"model": "one"})
        self.wait_until(self.ran)
        return self.ran()[0]["pids"]

    def assert_free(self, loaded):
        r = self.router
        self.assertEqual((r.hold, r._unloading, r.swap), (None, None, None))
        for s in r.engines:
            self.assertTrue(s.fifo.acquire(blocking=False))
            s.fifo.release()
        self.assertEqual([s.model for s in r.active], loaded)
        self.assertEqual([n for n, e in self.engines.items() if e.up], loaded)
        for run in self.ran():
            self.assertTrue(all(gone(p) for p in run["pids"]), run)
            self.assertFalse(Path(run["tmp"]).exists())

    def test_stop_ends_the_engine_that_ignores_it_and_the_model_is_back_first(self):
        self.chat("A")
        self.start()
        self.assertEqual(self.order(), [("start", "A"), ("end", "A")])
        got = {}
        b = self.chat_later("B", got)
        self.wait_until(lambda: self.router.waiting())
        self.assertTrue(self.tuner.answer({"stop": True})["job"]["stopping"])
        self.assertEqual((self.end(self.tuner)["phase"], self.tuner.status()["verdict"]), ("stopped", None))
        b.join(10)
        self.assertEqual(got["B"][0], 200)
        self.assertEqual(self.order()[:4], [("start", "A"), ("end", "A"), ("start", "A"), ("end", "A")])
        self.assert_free(["B"])

    def test_success_loads_what_was_loaded(self):
        self.chat("A")
        self.wait.unlink()
        self.tuner.answer({"model": "one"})
        self.assertEqual(self.end(self.tuner)["verdict"]["value"], 12)
        self.assert_free(["A"])

    def test_nothing_was_loaded(self):
        self.start()
        self.wait.unlink()
        self.end(self.tuner)
        self.assert_free([])

    def test_a_second_start_and_everything_else_is_told_why(self):
        self.chat("A")
        pids = self.start()
        r, a = self.router, self.svcs["A"]
        with self.assertRaisesRegex(ModelBusy, "one is being tuned already"):
            self.tuner.answer({"model": "one"})
        for what in (r.unload(a), r.sleep_model(a), r.sleep_control()):
            self.assertEqual(str(what), "busy")
            self.assertIn("held by an auto-tune: it measures drafting settings, which takes 5 to 10 minutes", what.reason)
        with self.assertRaisesRegex(ModelBusy, "held by an auto-tune"):
            r.hold_model(a, "x", "y")
        self.assertEqual([p for p in pids if gone(p)], [])
        self.wait.unlink()
        self.wait_until(lambda: self.router.hold and "more minute" in self.router.hold.why)
        self.end(self.tuner)
        self.assert_free(["A"])

    def test_the_time_limit(self):
        self.chat("A")
        with mock.patch("serve.tune.RUN_S", 1):
            self.start()
            job = self.end(self.tuner)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("time limit", job["error"])
        self.assert_free(["A"])

    def test_runs_too_slow_for_the_hour_end_after_the_first(self):
        self.chat("A")
        with mock.patch("serve.tune.TOTAL_S", 10):
            self.start()
            time.sleep(1)                               # 14 runs of it are more than 10 s
            self.wait.unlink()
            job = self.end(self.tuner)
        self.assertEqual((job["phase"], len(self.ran()), len(job["runs"])), ("failed", 1, 1))
        self.assertIn("its 14 runs would take longer than the hour they may", job["error"])
        self.assert_free(["A"])

    def test_a_pause_before_and_one_during(self):
        self.chat("A")
        self.router.pause()
        with self.assertRaises(ServerPaused):
            self.tuner.answer({"model": "one"})
        self.assertTrue(self.router.paused)
        self.router.sleep_control(wake=True)
        self.router.slept = [self.svcs["A"]]
        with self.assertRaises(GpuBusy):
            self.tuner.answer({"model": "one"})
        self.router.slept = []
        self.start()
        self.router.pause()
        self.tuner.answer({"stop": True})
        job = self.end(self.tuner)
        self.assertEqual((job["phase"], job["restore_error"], self.router.paused), ("stopped", None, True))
        self.assert_free([])
        self.router.sleep_control(wake=True)
        self.assertEqual(self.chat("A")[0], 200)

    def test_a_busy_server_is_refused_and_left_alone(self):
        self.router.enter(self.svcs["A"])
        with self.assertRaises(ModelBusy):
            self.tuner.answer({"model": "one"})
        self.router.exit(self.svcs["A"])
        self.tuner.fit.reloader = mock.Mock(lock=threading.Lock(), job=mock.Mock(running=True, model="A"))
        with self.assertRaisesRegex(ModelBusy, "A is being reloaded"):
            self.tuner.answer({"model": "one"})
        self.assertEqual((self.ran(), self.tuner.status()), ([], None))
        self.assert_free([])

    def test_a_model_that_does_not_come_back_is_told(self):
        self.chat("A")
        self.start()
        self.engines["A"].fail = "out of memory"
        self.tuner.answer({"stop": True})
        self.assertIn("out of memory", self.end(self.tuner)["restore_error"])
        self.engines["A"].fail = None
        self.assertEqual(self.chat("A")[0], 200)
        self.assert_free(["A"])

    def test_an_engine_that_cannot_be_ended_starts_no_benchmark(self):
        self.chat("A")
        with mock.patch.object(self.svcs["A"], "end", side_effect=EngineStuck("the engine did not exit")):
            self.tuner.answer({"model": "one"})
            self.assertEqual(self.end(self.tuner)["error"], "the engine did not exit")
        self.assertEqual(self.ran(), [])
        self.assert_free(["A"])

    def test_no_thread_leaves_nothing_held(self):
        thread = mock.Mock(start=mock.Mock(side_effect=RuntimeError))
        with mock.patch("serve.tune.threading", mock.Mock(Event=threading.Event, Thread=lambda **kw: thread)), \
                self.assertRaisesRegex(RuntimeError, "no thread"):
            self.tuner.answer({"model": "one"})
        self.assertFalse(self.tuner.job.running)
        self.assert_free([])

    def test_a_parked_engine_is_ended_and_not_loaded_again(self):
        self.chat("A")
        parked = mock.Mock(loading=False, fifo=threading.Lock())
        parked.end.side_effect = lambda parked: self.events.append(("end", "parked" if parked else "woken"))
        self.router.set_cache(1000, 0)
        self.router.cache.add(parked, 10)
        self.router.engines.append(parked)
        self.start()
        self.tuner.answer({"stop": True})
        self.end(self.tuner)
        self.router.engines.remove(parked)
        self.assertEqual((self.order(), len(self.router.cache)), ([("start", "A"), ("end", "A"), ("end", "parked"), ("start", "A")], 0))
        self.router.cache = None
        self.assert_free(["A"])

    def test_the_shutdown_ends_it(self):
        self.chat("A")
        self.start()
        self.router.stop()
        self.tuner.close()
        job = self.tuner.status()
        self.assertEqual((job["phase"], job["error"]), ("failed", "the server is stopping"))
        self.assertEqual(self.order(), [("start", "A"), ("end", "A")])
        self.assert_free([])


class Single(Held):
    """The same on a server of one model, which its router counts as the present one also while it is unloaded."""
    NAMES = ("A",)

    def test_stop_ends_the_engine_that_ignores_it_and_the_model_is_back_first(self):
        self.chat("A")
        self.start()
        self.tuner.answer({"stop": True})
        self.end(self.tuner)
        self.assertEqual(self.order(), [("start", "A"), ("end", "A"), ("start", "A")])
        self.assert_free(["A"])

    def assert_free(self, loaded):
        if not loaded and self.svcs["A"] in self.router.active:
            self.assertFalse(self.engines["A"].up)
            del self.router.active[self.svcs["A"]]
        super().assert_free(loaded)


@unittest.skipUnless(lifeline.LINUX, "Linux")
class ServerKilled(unittest.TestCase):
    def test_the_benchmark_and_its_engine_end_with_a_killed_server(self):
        code = textwrap.dedent(f"""
            import subprocess, sys, time
            sys.path.insert(0, {str(ROOT)!r})
            from serve.engine import lifeline
            inner = "import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)']); print(p.pid, flush=True); time.sleep(600)"
            tree = lifeline.popen_tree([sys.executable, "-c", inner], stdout=subprocess.PIPE, text=True)
            print(tree.pid, tree.stdout.readline().strip(), flush=True)
            time.sleep(600)
        """)
        server = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        self.addCleanup(server.stdout.close)
        pids = [int(x) for x in server.stdout.readline().split()]
        self.assertEqual(len(pids), 2)
        self.assertFalse(any(gone(p) for p in pids))
        os.kill(server.pid, signal.SIGKILL)
        server.wait(10)
        end = time.monotonic() + 10
        while not all(gone(p) for p in pids) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(all(gone(p) for p in pids))

    def test_reap_ends_the_whole_tree(self):
        inner = "import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)']); print(p.pid, flush=True); time.sleep(600)"
        tree = lifeline.popen_tree([sys.executable, "-c", inner], stdout=subprocess.PIPE, text=True)
        self.addCleanup(tree.stdout.close)
        engine = int(tree.stdout.readline())
        lifeline.reap()
        self.assertTrue(gone(tree.pid) and gone(engine))

    def test_its_exit_code_and_output_pass_through(self):
        tree = lifeline.popen_tree([sys.executable, "-c", "import sys; print(sys.argv[1:], sys.stdin.read()); sys.exit(7)", "a b", "--c"], stdout=subprocess.PIPE, text=True)
        self.assertEqual((tree.communicate(timeout=30)[0], tree.returncode), ("['a b', '--c'] \n", 7))
        self.assertTrue(lifeline.end_tree(tree))


class Routes(Bench, unittest.TestCase):
    """Who may start, stop and read it: the rules of a save, tested in test_salty_api; here that they hold."""
    post, lan = test_salty_api.Changes.post, test_salty_api.Changes.from_lan

    def start(self, web_port=None, **shared):
        self.make()
        test_salty_api.Changes.start(self, web_port=web_port, **shared)
        router = self.httpd.router
        router.shared.tuner = self.tuner = Tuner(router, Fit(router, self.cli()))

    def test_the_page(self):
        self.start()
        self.wait.touch()
        self.assertEqual(self.post("/api/tune", {}), (200, {"models": ["one", "two.basalt"], "job": None}))
        code, out = self.post("/api/tune", {"model": "one"})
        self.assertEqual((code, out["job"]["model"], out["job"]["phase"] in ("starting", "measuring")), (200, "one", True))
        self.assertNotIn(str(self.dir), json.dumps(out))
        code, out = self.post("/api/tune", {"model": "one"})
        self.assertEqual((code, out["error"]["message"]), (409, "one is being tuned already"))
        self.assertEqual(self.post("/api/tune", {"stop": True})[0], 200)
        self.end(self.tuner)
        self.assertEqual(self.post("/api/tune", {})[1]["job"]["phase"], "stopped")
        self.assertEqual(self.post("/api/tune", {"stop": True})[0], 409)
        self.assertFalse(self.post("/api/tune", {})[1]["job"]["changed"])
        for bad in ({"model": "one", "spec": 12}, {"model": "/etc/passwd"}, {"model": ["one"]}):
            self.assertEqual(self.post("/api/tune", bad)[0], 400)

    def test_a_config_broken_meanwhile_hides_neither_the_run_nor_its_stop(self):
        self.start()
        self.wait.touch()
        self.post("/api/tune", {"model": "one"})
        text = self.path.read_text()
        self.path.write_text(text[:-3])
        code, out = self.post("/api/tune", {})
        self.assertEqual((code, out["models"], out["job"]["model"], out["job"]["phase"] in ("starting", "measuring")), (200, [], "one", True))
        self.assertIn("not valid JSON", out["error"])
        self.assertTrue(self.post("/api/tune", {"stop": True})[1]["job"]["stopping"])
        self.assertEqual(self.end(self.tuner)["phase"], "stopped")
        self.path.write_text(text)
        out = self.post("/api/tune", {})[1]
        self.assertEqual((out["models"], "error" in out, out["job"]["changed"]), (["one", "two.basalt"], False, False))

    def test_others_do_not(self):
        self.start(allowed_hosts=["*"])
        evil = f"evil.example:{self.port}"
        for how in ({"Origin": "https://evil.example"}, {"Sec_Fetch_Site": "cross-site"}, {"Host": evil, "Origin": f"http://{evil}"},
                    self.lan("8.8.8.8"), self.lan(X_Forwarded_For="192.168.1.9")):
            for body in ({}, {"model": "one"}, {"stop": True}):
                with self.subTest(how=how, body=body):
                    self.assertEqual(self.post("/api/tune", body, **how)[0], 403)
        self.assertEqual(self.ran(), [])

    def test_the_key_and_the_ports(self):
        self.start(web_port=0, api_key="k")
        self.assertEqual(self.post("/api/tune", {})[0], 401)
        self.assertEqual(self.post("/api/tune", {}, Authorization="Bearer k", **self.lan("8.8.8.8"))[0], 200)
        self.assertEqual(self.post("/api/tune", {}, port=self.httpd.server_address[1], Authorization="Bearer k")[0], 404)


if __name__ == "__main__":
    unittest.main()
