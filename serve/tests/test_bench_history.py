"""The stored benchmark runs: the setup they are compared by, the comparison, the file with its damage and limits, the routes."""
import copy
import errno
import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from functools import partial
from pathlib import Path
from unittest import mock

from serve import bench_history as bh
from serve.config import build_parser, model_settings
from serve.engine.mock import MockEngine
from serve.frontend import ChatTemplate
from serve.handler import serve
from serve.service import Service
from serve.totals import totals_path_for_model, totals_path_of
from serve.util import history_file
from serve.util.text import ByteTokenizer

TEMPLATE = Path(__file__).resolve().parents[1] / "chat_template.jinja"
bench_path = partial(history_file.history_path, kind="bench")
OLD, NEW = {"version": "0.11.0", "commit": "aaaa"}, {"version": "0.12.0", "commit": "bbbb"}


def rows(decode=100.0, prefill=4000.0, est=False):
    return {**{n: {"tps": decode, "n": 900, "acc": 70.5, "len": 2.5, "est": est} for n in bh.DECODE},
            "prefill": {"tps": prefill, "n": 16000, "est": est}}


def run(build=OLD, setup="s1", rev=1, shared=False, at=1000, limits=(300.0,), driver="595.1", **figures):
    return {"at": at, "build": build, "setup": setup, "shared": shared, "rev": rev, "took_s": 60.5, "rows": rows(**figures),
            "facts": {"cards": ["RTX"], "power_limits": list(limits), "driver": driver, "kv": "fp8", "slots": 4, "context": 32768}}


class Setup(unittest.TestCase):
    def hash_of(self, *cli, cards=("RTX",)):
        a, _, file_words, cli_words = model_settings(build_parser(), list(cli))[0]
        return bh.setup_hash(bh.setup_of(a, file_words + cli_words), list(cards), None)

    def test_every_setting_that_changes_the_speed_changes_it(self):
        base = ("--model", "m.basalt", "--max-context", "8192")
        seen = {self.hash_of(*base): "base"}
        for extra in (("--gpu", "1"), ("--gpu", "0,1"), ("--gpu-mode", "split"), ("--gpu-share", "3,1"), ("--vision", "cpu"),
                      ("--vision", "dynamic"), ("--max-running", "4"), ("--max-running", "4,2"), ("--kv", "fp8"),
                      ("--max-context", "4096"), ("--top-p", "0.5"), ("--more-samplers", "on")):
            with self.subTest(extra=extra):
                got = self.hash_of(*base, *extra)
                self.assertNotIn(got, seen)
                seen[got] = extra
        self.assertNotIn(self.hash_of(*base, cards=["RTX", "RTX"]), seen)
        self.assertNotIn(self.hash_of("--model", "n.basalt", "--max-context", "8192"), seen)

    def test_the_order_of_settings_and_the_servers_own_options_do_not(self):
        one = self.hash_of("--model", "m.basalt", "--kv", "fp8", "--max-context", "8192")
        self.assertEqual(one, self.hash_of("--model", "m.basalt", "--max-context", "8192", "--kv", "fp8"))
        self.assertEqual(one, self.hash_of("--model", "/elsewhere/m.basalt", "--kv", "fp8", "--max-context", "8192", "--port", "9", "--alias", "x"))
        # of a flag given twice the engine takes the later one
        self.assertNotEqual(self.hash_of("--kv", "fp8", "--kv", "bf16"), self.hash_of("--kv", "bf16", "--kv", "fp8"))

    def test_the_models_file_counts_by_its_size(self):
        with tempfile.TemporaryDirectory() as d:
            pack = Path(d) / "m.basalt"
            pack.write_bytes(b"1")
            before = self.hash_of("--model", str(pack))
            pack.write_bytes(b"22")
            self.assertNotEqual(before, self.hash_of("--model", str(pack)))


class Compare(unittest.TestCase):
    def test_the_last_clean_run_of_another_build_with_the_same_setup(self):
        runs = [run(decode=50), run(decode=100), run(setup="s2", decode=10), run(shared=True, decode=10), run(est=True, decode=10),
                run(build=NEW, decode=300), run(build=NEW, decode=88, prefill=4200)]
        c = bh.compare(runs)
        self.assertEqual((c["status"], c["build"], c["decode"], c["prefill"]), ("compared", OLD, -12.0, 5.0))
        self.assertEqual(c["rows"], {"conv": -12.0, "struct": -12.0, "prose": -12.0, "prefill": 5.0})
        self.assertNotIn("power_limits", c)
        self.assertNotIn("driver", c)

    def test_decode_is_the_geometric_mean_of_its_rows(self):
        new = run(build=NEW)
        new["rows"]["conv"]["tps"], new["rows"]["struct"]["tps"] = 200.0, 50.0
        self.assertEqual(bh.compare([run(), new])["decode"], 0.0)

    def test_no_percentage_without_a_fair_pair(self):
        for runs, want in (
                ([], None),
                ([run()], {"status": "first"}),
                ([run(build=NEW), run(build=NEW)], {"status": "first"}),
                ([run(build=None), run(build=NEW)], {"status": "first"}),
                ([run(shared=True), run(build=NEW)], {"status": "first"}),
                ([run(), run(build=None)], {"status": "unknown_build"}),
                ([run(), run(build=NEW, shared=True)], {"status": "shared"}),
                ([run(), run(build=NEW, est=True)], {"status": "estimated"}),
                ([run(), run(build=NEW, setup="s2")], {"status": "setup", "build": OLD, "at": 1000}),
                ([run(), run(build=NEW, rev=2)], {"status": "prompts", "build": OLD, "at": 1000})):
            with self.subTest(want=want):
                self.assertEqual(bh.compare(runs), want)

    def test_a_changed_power_limit_or_driver_is_named(self):
        c = bh.compare([run(), run(build=NEW, limits=(250.0,), driver="600")])
        self.assertEqual((c["power_limits"], c["driver"]), ([[300.0], [250.0]], ["595.1", "600"]))
        c = bh.compare([run(), run(build=NEW, limits=(None,), driver=None)])
        self.assertFalse({"power_limits", "driver"} & set(c), "an unknown figure is no change")


class Files(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.path = self.dir / "c.totals.bench.jsonl"
        self.bad = self.dir / "c.totals.bench.bad.jsonl"
        self.out = io.StringIO()

    def open(self):
        with redirect_stdout(self.out):
            return bh.BenchHistory(str(self.path))

    def add(self, history, r):
        with redirect_stdout(self.out):
            return history.add(r)

    def ats(self, history):
        return [r["at"] for r in history.view()["runs"]]

    def test_the_path_follows_the_totals_file(self):
        base = totals_path_of("", "/m/c.json")
        self.assertEqual(bench_path(base), str(Path("/m/c.totals.bench.jsonl")))
        self.assertEqual(bench_path(totals_path_for_model(base, "Qwen 3.8")), str(Path("/m/c.totals.qwen3.8.bench.jsonl")))
        self.assertNotEqual(bench_path(totals_path_for_model(base, "bench")), bench_path(base))
        self.assertEqual(bench_path("/x/run.a"), "/x/run.a.bench.jsonl")
        self.assertEqual(bench_path("/x/run.b"), "/x/run.b.bench.jsonl")
        for off in (totals_path_of("none", "/m/c.json"), totals_path_of("off", "/m/c.json"), totals_path_of("", None)):
            self.assertIsNone(bench_path(off))

    def test_a_restart_keeps_the_runs_newest_first(self):
        h = self.open()
        self.assertEqual(h.view(), {"saved": True, "compare": None, "runs": []})
        self.add(h, run(at=1))
        self.assertEqual(self.add(h, run(build=NEW, at=2))["compare"]["status"], "compared")
        again = self.open()
        self.assertEqual(again.view(), h.view())
        self.assertEqual(self.ats(again), [2, 1])
        self.assertEqual([p.name for p in self.dir.iterdir()], [self.path.name], "no temporary file stays")
        self.assertEqual(self.out.getvalue(), "")

    def test_only_the_newest_200_stay(self):
        self.path.write_text("".join(json.dumps(run(at=i)) + "\n" for i in range(250)), encoding="utf-8")
        h = self.open()
        self.assertEqual((len(h.view()["runs"]), self.ats(h)[0], self.ats(h)[-1]), (200, 249, 50))
        self.add(h, run(at=250))
        self.assertEqual(len(self.path.read_text(encoding="utf-8").splitlines()), 200)
        self.assertEqual(self.ats(self.open())[-1], 51)

    def test_damaged_lines_are_left_out_and_the_file_before_is_kept(self):
        good = json.dumps(run(at=1))
        inf = json.dumps(run(at=3)).replace("60.5", "1e999")
        damaged = b"\n".join([good.encode(), b"garbage", b"\xff\xfe", b"[" * 100_000, b"null", b'{"at": 2}', inf.encode(),
                              json.dumps(run(at=4)).replace("60.5", "NaN").encode(), b"", json.dumps(run(at=5)).encode(),
                              good[:80].encode()])
        self.path.write_bytes(damaged)
        h = self.open()
        self.assertEqual(self.ats(h), [5, 1])
        self.assertTrue(h.view()["saved"])
        self.assertEqual(self.bad.read_bytes(), damaged)
        self.assertEqual(self.out.getvalue().count("warning"), 1)
        self.assertIn("8 damaged lines", self.out.getvalue())
        self.out.truncate(0)
        self.assertEqual(self.ats(self.open()), [5, 1])
        self.assertEqual(self.out.getvalue().strip("\0"), "", "the file reads clean from then on")

    def test_a_second_damage_keeps_the_copy_of_the_first(self):
        first = json.dumps(run(at=1)).encode() + b"\nDAMAGE-ONE\n"
        self.path.write_bytes(first)
        self.open()
        second = self.path.read_bytes() + b"DAMAGE-TWO\n"
        for _ in range(2):                              # the same damage again needs no copy of its own
            self.path.write_bytes(second)
            self.assertEqual(self.ats(self.open()), [1])
        self.assertEqual(self.bad.read_bytes(), first)
        self.assertEqual((self.dir / "c.totals.bench.bad2.jsonl").read_bytes(), second)
        self.assertEqual(len(list(self.dir.iterdir())), 3)
        self.assertIn("bad2.jsonl", self.out.getvalue())

    def test_a_run_of_a_later_build_reads_without_what_it_added(self):
        later = copy.deepcopy(run(at=1))
        for part in (later, later["facts"], later["build"], later["rows"], later["rows"]["conv"]):
            part["added"] = 5
        self.path.write_text(json.dumps(later) + "\n", encoding="utf-8")
        self.assertEqual(self.open().view()["runs"], [run(at=1)])
        self.assertFalse(self.bad.exists())
        self.assertEqual(self.out.getvalue(), "")

    def test_a_file_that_is_all_garbage_starts_anew(self):
        self.path.write_bytes(b"\0" * 500)
        h = self.open()
        self.add(h, run())
        self.assertEqual(self.bad.read_bytes(), b"\0" * 500)
        self.assertEqual(len(self.open().view()["runs"]), 1)

    def test_damage_that_cannot_be_kept_aside_is_not_written_over(self):
        self.path.write_bytes(b"garbage\n")
        with mock.patch.object(history_file, "create_temp_file", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            h = self.open()
        self.assertFalse(self.add(h, run())["saved"])
        self.assertEqual(self.path.read_bytes(), b"garbage\n")
        self.assertEqual(self.out.getvalue().count("warning"), 1)

    def test_a_file_that_cannot_be_read_is_left_alone(self):
        self.path.write_text(json.dumps(run(at=1)) + "\n", encoding="utf-8")
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError(13, "Access denied")):
            h = self.open()
        view = self.add(h, run(at=2))
        self.assertEqual((view["saved"], [r["at"] for r in view["runs"]]), (False, [2]))
        self.assertEqual(self.ats(self.open()), [1])

    def test_a_failed_write_warns_once_and_the_next_run_writes_both(self):
        h = self.open()
        with mock.patch.object(history_file.os, "replace", side_effect=PermissionError(13, "Access denied")):
            self.assertFalse(self.add(h, run(at=1))["saved"])
            self.assertFalse(self.add(h, run(at=2))["saved"])
        self.assertEqual(self.out.getvalue().count("warning"), 1)
        self.assertEqual(list(self.dir.iterdir()), [])
        self.assertTrue(self.add(h, run(at=3))["saved"])
        self.assertEqual(self.ats(self.open()), [3, 2, 1])


class Routes(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "c.totals.bench.jsonl"
        tok = ByteTokenizer()
        self.svc = Service(MockEngine(tok, "Hello."), tok, ChatTemplate.from_file(TEMPLATE))
        self.svc.bench = bh.BenchHistory(str(self.path), ["m.basalt"])
        self.svc.api_key = "k3y"
        self.httpd = serve(self.svc, port=0)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]
        self.body = {"model": self.svc.model, "rev": 1, "took_s": 30, "rows": rows()}

    def req(self, path="/api/bench", body=None, key="k3y", **headers):
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=None if body is None else json.dumps(body).encode(),
                                   headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {}), **headers})
        try:
            with urllib.request.urlopen(r, timeout=10) as got:
                return got.status, json.load(got)
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_a_run_is_stored_with_what_the_server_knows(self):
        before = int(time.time())
        code, answer = self.req(body=self.body)
        self.assertEqual((code, answer["saved"], answer["model"]), (200, True, self.svc.model), answer)
        r = answer["runs"][0]
        self.assertEqual((r["rows"], r["rev"], r["shared"], r["build"]), (rows(), 1, False, None))
        self.assertGreaterEqual(r["at"], before)
        self.assertEqual(r["setup"], bh.setup_hash(["m.basalt"], r["facts"]["cards"], None))
        self.assertEqual(r["facts"]["context"], 32768)
        self.assertEqual(answer["compare"], {"status": "unknown_build"})
        self.assertEqual(self.req(), (200, answer))
        self.assertEqual(self.req(f"/api/bench?model={self.svc.model}"), (200, answer))
        self.assertEqual(len(self.path.read_text(encoding="utf-8").splitlines()), 1)

    def test_a_reserve_set_while_running_is_another_setup(self):
        self.svc.engine.vram = lambda reserve_mib: {"reserve_mib": reserve_mib}

        def bench(build):
            self.httpd.router.shared.build = build
            return self.req(body=self.body)[1]["compare"]["status"]

        def reserve(mib):
            self.assertEqual(self.req("/v1/vram", {"reserve_mib": mib})[0], 200)
        self.assertEqual(bench(OLD), "first")
        reserve(20000)
        self.assertEqual(bench(NEW), "setup")
        reserve(None)
        self.assertEqual(bench(NEW), "compared")

    def test_the_key_the_page_and_the_model_are_checked(self):
        self.assertEqual(self.req(key=None)[0], 401)
        self.assertEqual(self.req(body=self.body, key=None)[0], 401)
        self.assertEqual(self.req(body=self.body, Origin="http://evil.example.com")[0], 403)
        self.assertEqual(self.req(body=self.body, **{"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.req("/api/bench?model=nope")[0], 404)
        self.assertEqual(self.req(body={**self.body, "model": "nope"})[0], 404)
        self.assertEqual(self.req(body={**self.body, "model": 3})[0], 400)
        self.assertEqual(self.req(body={**self.body, "pad": "x" * (64 << 10)})[0], 413)
        self.assertFalse(self.path.exists())

    def test_figures_out_of_range_are_refused(self):
        def changed(value, *where):
            body = copy.deepcopy(self.body)
            at = body
            for k in where[:-1]:
                at = at[k]
            at[where[-1]] = value
            return body
        conv = ("rows", "conv")
        for body in ([changed(v, *conv, "tps") for v in (0, -1, 1e7, 10 ** 400, float("nan"), float("inf"), True, "9", None)]
                     + [changed(v, *conv, "n") for v in (0, 1.5, 10 ** 12)] + [changed(v, *conv, "acc") for v in (-1, 101)]
                     + [changed(1, *conv, "est"), changed(1, *conv, "more"), changed({}, "rows"), changed([], "rows"), changed(1, "build")]
                     + [changed(v, "rev") for v in (0, "1", None)] + [changed(v, "took_s") for v in (-1, 1e9)] + [{}]):
            with self.subTest(body=body):
                self.assertEqual(self.req(body=body)[0], 400)
        self.assertEqual(self.req()[1]["runs"], [])

    def test_other_requests_during_the_run_are_noticed(self):
        now = time.time()
        own = [{"time": now - 30 + 7 * i, "duration_s": 6.0} for i in range(4)]
        self.svc.history.extend([{"time": now - 60, "duration_s": 30.0}, *own])     # one that ended as the run began
        self.assertFalse(self.req(body=self.body)[1]["runs"][0]["shared"])
        self.svc.history.append({"time": now - 90, "duration_s": 65.0})
        self.assertEqual(self.req(body=self.body)[1]["compare"], {"status": "shared"})
        self.svc.history.clear()
        self.svc.status["busy"] = True
        self.assertTrue(self.req(body=self.body)[1]["runs"][0]["shared"])

    def test_runs_stored_at_once_are_all_kept(self):
        threads = [threading.Thread(target=self.req, kwargs={"body": self.body}) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(bh.BenchHistory(str(self.path)).view()["runs"]), 12)


if __name__ == "__main__":
    unittest.main()
