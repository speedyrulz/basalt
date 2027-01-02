"""The speeds kept by day: the days and groups, the file with its damage and limits, two servers on it, and what a request adds."""
import errno
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from serve import daily_speeds as ds
from serve.bench_history import setup_hash
from serve.engine.mock import MockEngine
from serve.frontend import ChatTemplate
from serve.handler import serve
from serve.service import Service
from serve.util import history_file
from serve.util.atomic_file import locked
from serve.util.text import ByteTokenizer

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "serve" / "chat_template.jinja"
BUILD = {"version": "0.12.0", "commit": "bbbb"}
NOON = time.mktime((2026, 3, 10, 12, 0, 0, 0, 0, -1))
DAY = 86400


def sums(n=1, tokens=300, ms=3000.0, low=100.0, high=100.0):
    return {"n": n, "tokens": tokens, "ms": ms, "low": low, "high": high}


def line(day="2026-03-10", **more):
    return {"day": day, "build": BUILD, "setup": "s", "size": 0, "beside": False, "decode": sums(), "prefill": None, **more}


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.path = self.dir / "c.totals.speeds.jsonl"
        self.out = io.StringIO()

    def open(self, path=True, build=BUILD, setup=("m",), **more):
        return ds.DailySpeeds(str(self.path) if path else None, list(setup), lambda: (build, ["RTX"]), **more)

    def days(self, d, reserve=None):
        with redirect_stdout(self.out):
            return d.view(reserve)["days"]

    def save(self, d):
        with redirect_stdout(self.out):
            return d.save()

    def lines(self):
        return [json.loads(x) for x in self.path.read_text(encoding="utf-8").splitlines()]


class Groups(Case):
    def test_a_day_is_the_average_over_all_tokens_with_its_slowest_and_fastest_request(self):
        d = self.open()
        d.record(NOON, 5000, False, None, decode=(300, 3000.0), prefill=(5000, 1000.0))
        d.record(NOON + 60, 5000, False, None, decode=(1000, 20000.0))
        row, = self.days(d)
        self.assertEqual((row["day"], row["build"], row["size"], row["beside"]), ("2026-03-10", BUILD, 0, False))
        self.assertEqual(row["decode"], {"n": 2, "tok_s": 56.5, "low": 50.0, "high": 100.0})
        self.assertEqual(row["prefill"], {"n": 1, "tok_s": 5000.0, "low": 5000.0, "high": 5000.0})

    def test_only_comparable_requests_share_a_row(self):
        d = self.open()
        for at, prompt, beside, reserve in ((NOON, 0, False, None), (NOON, 8191, False, None), (NOON, 8192, False, None), (NOON, 32768, False, None),
                                            (NOON, 0, True, None), (NOON, 0, False, 2000), (NOON + DAY, 0, False, None)):
            d.record(at, prompt, beside, reserve, decode=(300, 3000.0))
        rows = self.days(d)
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["day"], "2026-03-11", "the newest day first")
        self.assertEqual(sorted(r["size"] for r in rows), [0, 0, 0, 0, 8192, 32768])
        self.assertEqual(len({r["setup"] for r in rows}), 2, "a VRAM reserve is another setup")
        self.assertEqual(max(r["decode"]["n"] for r in rows), 2)

    def test_another_build_or_setup_is_another_row_and_the_view_names_todays_setup(self):
        for build, setup in ((BUILD, "a"), ({"version": "0.13.0", "commit": None}, "a"), (None, "a"), (BUILD, "b")):
            d = self.open(build=build, setup=[setup])
            d.record(NOON, 0, False, None, decode=(300, 3000.0))
            self.save(d)
        rows, view = self.days(d), d.view(None)
        self.assertEqual(len(rows), 4)
        self.assertEqual([r["setup"] == view["setup"] for r in rows], [True, False, False, False])
        self.assertIn(None, [r["build"] for r in rows])

    def test_the_cards_are_asked_again_until_each_has_a_name(self):
        said = [[None, "RTX"], ["RTX", "RTX"], ["never asked"]]
        d = ds.DailySpeeds(str(self.path), ["m"], lambda: (BUILD, said.pop(0)))
        d.view(None)
        for _ in range(2):
            self.assertEqual(d.view(None)["setup"], setup_hash(["m"], ["RTX", "RTX"], None))
        self.assertEqual(said, [["never asked"]])

    def test_a_speed_that_cannot_be_is_not_counted(self):
        d = self.open()
        for tokens, ms in ((300, 0.0), (300, 1e-9), (300, float("nan"))):
            d.record(NOON, 0, False, None, decode=(tokens, ms))
        self.assertEqual(self.days(d), [])
        self.assertFalse(self.path.exists())

    def test_running_marks_every_request_that_had_another_beside_it(self):
        r = ds.Running()
        r.start(1)
        self.assertFalse(r.beside(1))
        r.start(2)
        r.end(2)
        self.assertTrue(r.beside(1), "also after the other one ended")
        r.end(1)
        r.start(3)
        self.assertFalse(r.beside(3))


class Clock(Case):
    def test_a_request_counts_on_the_local_day_it_ends_on_even_when_written_later(self):
        d = self.open()
        midnight = time.mktime((2026, 3, 11, 0, 0, 0, 0, 0, -1))
        d.record(midnight - 1, 0, False, None, decode=(300, 3000.0))
        d.record(midnight, 0, False, None, decode=(300, 3000.0))
        self.assertEqual([r["day"] for r in self.days(d)], ["2026-03-11", "2026-03-10"])

    @unittest.skipUnless(hasattr(time, "tzset"), "the time zone cannot be set")
    def test_a_day_with_a_clock_change_is_one_day(self):
        before = os.environ.get("TZ")

        def restore():
            os.environ.pop("TZ") if before is None else os.environ.update(TZ=before)
            time.tzset()
        self.addCleanup(restore)
        os.environ["TZ"] = "CET-1CEST,M3.5.0,M10.5.0/3"
        time.tzset()
        for year_day, hours in (((2026, 3, 29), 23), ((2026, 10, 25), 25)):
            start = time.mktime((*year_day, 0, 0, 0, 0, 0, -1))
            days = [ds.local_day(start + h * 3600) for h in range(-1, hours + 1)]
            self.assertEqual(len(set(days)), 3)
            self.assertEqual(days.count("%04d-%02d-%02d" % year_day), hours)

    def test_a_clock_that_was_wrong_for_a_while_costs_no_history(self):
        d = self.open()
        d.record(NOON, 0, False, None, decode=(300, 3000.0))
        self.save(d)
        for at in (NOON + 90 * 365 * DAY, 10 * DAY, NOON + 1):     # far ahead, far back, right again
            d.record(at, 0, False, None, decode=(300, 3000.0))
            self.save(d)
        rows = self.days(d)
        self.assertEqual([(r["day"], r["decode"]["n"], r["decode"]["tok_s"]) for r in rows],
                         [("2026-03-10", 2, 100.0), ("1970-01-11", 1, 100.0)], "a day that is still to come is not shown")
        self.assertEqual(len(self.lines()), 3)


class Files(Case):
    def test_a_restart_goes_on_with_the_day(self):
        for _ in range(2):
            d = self.open()
            d.record(NOON, 0, False, None, decode=(300, 3000.0))
            self.save(d)
        self.assertEqual(self.days(self.open())[0]["decode"]["n"], 2)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["c.totals.speeds.jsonl", "c.totals.speeds.lock"])
        self.assertEqual(set(self.lines()[0]), {"day", "build", "setup", "size", "beside", "decode", "prefill"})
        self.assertEqual(self.out.getvalue(), "")

    def test_counting_writes_nothing_and_starts_no_thread(self):
        d = self.open()
        with d._io, mock.patch.object(history_file, "replace_file", side_effect=AssertionError("written")), \
                mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            for _ in range(500):                        # the writer holds the file all along: nobody waits for it
                d.record(NOON, 0, False, None, decode=(300, 3000.0))
        self.assertFalse(self.path.exists())
        self.save(d)
        self.assertEqual(self.lines()[0]["decode"]["n"], 500)

    def test_the_writing_thread_writes_what_is_new_and_goes_on_after_an_error(self):
        broken, d, idle = ds.DailySpeeds(None, [], mock.Mock(side_effect=ValueError("no facts"))), self.open(), mock.Mock(**{"waiting.return_value": False})
        for x in (broken, d):
            x.record(NOON, 0, False, None, decode=(300, 3000.0))
        rounds = mock.Mock(**{"wait.side_effect": [False, False, True]})
        with redirect_stdout(self.out):
            ds.save_regularly([broken, d, idle], rounds)
        rounds.wait.assert_called_with(ds.SAVE_S)
        self.assertEqual((len(self.lines()), d.waiting(), broken.waiting()), (1, False, True))
        idle.save.assert_not_called()
        self.assertIn("ValueError: no facts", self.out.getvalue())

    def test_the_newest_400_days_and_the_last_24_rows_of_a_day_stay(self):
        first = date(2024, 1, 1)
        old = [line((first + timedelta(days=i)).isoformat()) for i in range(450)]
        busy = [line("2026-03-10", setup=f"s{i}") for i in range(40)]
        self.path.write_text("".join(json.dumps(r) + "\n" for r in old + busy), encoding="utf-8")
        d = self.open()
        d.record(NOON, 0, False, None, decode=(300, 3000.0))
        self.save(d)
        rows = self.lines()
        days = {r["day"] for r in rows}
        self.assertEqual((len(days), min(days)), (400, (first + timedelta(days=51)).isoformat()))
        today = [r["setup"] for r in rows if r["day"] == "2026-03-10"]
        self.assertEqual((len(today), today[:-1]), (24, [f"s{i}" for i in range(17, 40)]))

    def test_damaged_lines_are_left_out_and_the_file_before_is_kept(self):
        good = json.dumps(line())
        bad = [line("2026-3-1"), line("20260310"), line(7), line(size=5), line(size=True), line(beside=1), line(decode=None), line(setup=None),
               line(build="x"), line(decode=sums(n=0)), line(decode=sums(ms=0)), line(decode=sums(ms=float("inf"))), line(decode=sums(tokens=1.5)),
               line(decode=sums(ms=1e-320, low=1, high=1)), line(decode=sums(tokens=9, low=50, high=5)), line(decode=sums(low=101, high=110)), line(decode=sums(low=1, high=99)), {"day": "2026-03-10"}]
        damaged = b"\n".join([good.encode(), b"garbage", b"\xff\xfe", b"[" * 100_000, *(json.dumps(b).encode() for b in bad), good[:60].encode()])
        self.path.write_bytes(damaged)
        d = self.open()
        self.assertEqual(self.days(d)[0]["decode"]["n"], 1)
        self.assertEqual((self.dir / "c.totals.speeds.bad.jsonl").read_bytes(), damaged)
        self.assertIn(f"{len(bad) + 4} damaged lines", self.out.getvalue())
        self.days(d)
        self.assertEqual(self.out.getvalue().count("warning"), 1, "the file reads clean from then on")
        self.assertEqual(self.lines(), [line()])

    def test_a_row_of_a_later_build_reads_without_what_it_added(self):
        later = line(added=1, build={**BUILD, "added": 1}, decode={**sums(), "added": 1})
        self.path.write_text(json.dumps(later) + "\n", encoding="utf-8")
        self.assertEqual(len(self.days(self.open())), 1)
        self.assertEqual(self.out.getvalue(), "")

    def test_a_failed_write_loses_nothing_and_warns_once(self):
        for patch in (mock.patch.object(history_file.os, "replace", side_effect=PermissionError(13, "Access denied")),
                      mock.patch.object(history_file, "create_temp_file", side_effect=OSError(errno.ENOSPC, "No space left on device")),
                      mock.patch.object(Path, "read_bytes", side_effect=PermissionError(13, "Access denied"))):
            with self.subTest(patch=patch.attribute):
                self.path.write_text(json.dumps(line("2026-03-09")) + "\n", encoding="utf-8")
                self.out.seek(self.out.truncate(0))
                d = self.open()
                with patch:
                    for _ in range(2):
                        d.record(NOON, 0, False, None, decode=(300, 3000.0))
                        self.save(d)
                    with redirect_stdout(self.out):
                        view = d.view(None)
                shown = [(r["day"], r["decode"]["n"]) for r in view["days"]]
                self.assertEqual((view["saved"], shown), (False, [("2026-03-10", 2), ("2026-03-09", 1)][:1 if patch.attribute == "read_bytes" else 2]))
                self.assertEqual(self.out.getvalue().count("warning"), 1)
                self.assertEqual(self.lines(), [line("2026-03-09")])
                self.assertEqual([r["decode"]["n"] for r in self.days(d)], [2, 1])
                self.assertTrue(d.saved)
                self.assertEqual(len(self.lines()), 2)

    def test_without_a_file_the_days_last_until_the_server_stops(self):
        d = self.open(path=False)
        for _ in range(2):
            d.record(NOON, 0, False, None, decode=(300, 3000.0))
            view = d.view(None)
        self.assertEqual((view["saved"], view["days"][0]["decode"]["n"]), (False, 2))
        self.assertEqual(list(self.dir.iterdir()), [])


class TwoServers(Case):
    def test_each_adds_to_what_the_other_wrote(self):
        a, b = self.open(), self.open()
        for d in (a, b, a, b):
            d.record(NOON, 0, False, None, decode=(300, 3000.0))
            self.save(d)
        self.assertEqual([self.days(d)[0]["decode"]["n"] for d in (a, b)], [4, 4])

    def test_processes_that_write_at_once_lose_nothing(self):
        code = ("import sys\nfrom serve.daily_speeds import DailySpeeds\nd = DailySpeeds(sys.argv[1], ['m'], lambda: (None, []))\n"
                f"for _ in range(40):\n    d.record({NOON}, 0, False, None, decode=(300, 3000.0))\n    d.save()\n"
                "d.save()\nassert d.saved\n")
        procs = [subprocess.Popen([sys.executable, "-c", code, str(self.path)], cwd=ROOT) for _ in range(3)]
        self.assertEqual([p.wait(60) for p in procs], [0, 0, 0])
        self.assertEqual([r["decode"]["n"] for r in self.lines()], [120])

    def test_a_lock_that_stays_held_is_a_failed_write(self):
        d = self.open()
        d.record(NOON, 0, False, None, decode=(300, 3000.0))
        self.path.write_text(json.dumps(line("2026-03-09")) + "\n", encoding="utf-8")
        with locked(self.path.with_suffix(".lock")), mock.patch.object(ds, "LOCK_S", 0.05):
            self.assertEqual([r["day"] for r in self.days(d)], ["2026-03-10", "2026-03-09"], "the stored days stay in view")
        self.assertFalse(d.saved)
        self.save(d)
        self.assertEqual([r["decode"]["n"] for r in self.lines()], [1, 1])


class TimedEngine(MockEngine):
    """The mock with the engine's own clock in its DONE figures: 100 tok/s out, 5000 tok/s in."""

    def _run(self, ids, *args, **more):
        n = 0
        try:
            for t in super()._run(ids, *args, **more):
                n += 1
                yield t
        finally:                                        # also when the server stops reading at the end token
            read = len(self.last_prompt)
            self.last = {"generated": n, "decode_ms": n * 10.0, "prompt_ms": read / 5.0, "prompt_read": read, "reused": 0, "finish": "stop"}


class Requests(Case):
    def start(self, script="word " * 80, batch=0, delay=0.0):
        tok = ByteTokenizer()
        self.engine = TimedEngine(tok, script, batch=batch, delay_s=delay)
        self.svc = Service(self.engine, tok, ChatTemplate.from_file(TEMPLATE))
        self.svc.daily = self.open()
        self.svc.api_key = "k3y"
        self.httpd = serve(self.svc, port=0)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]

    def req(self, path="/api/speeds", body=None, key="k3y"):
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=None if body is None else json.dumps(body).encode(),
                                   headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
        try:
            with urllib.request.urlopen(r, timeout=20) as got:
                return got.status, json.load(got)
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def chat(self, text="hi", **more):
        return self.req("/v1/chat/completions", {"max_tokens": 2000, "messages": [{"role": "user", "content": text}], **more})

    def test_a_finished_request_is_counted_and_nothing_of_it_is_kept(self):
        self.start()
        secret = "the quick brown secret "
        self.assertEqual(self.chat(secret * 400, user="someone-private")[0], 200)
        self.assertEqual(self.req("/v1/completions", {"prompt": "hi", "max_tokens": 2000})[0], 200)
        code, view = self.req()
        self.assertEqual((code, view["model"], view["saved"]), (200, self.svc.model, True))
        self.assertEqual({(r["size"], r["decode"]["n"], r["decode"]["tok_s"], r["prefill"] and r["prefill"]["tok_s"]) for r in view["days"]},
                         {(8192, 1, 100.0, 5000.0), (0, 1, 100.0, None)})
        self.assertEqual({(r["day"], r["beside"]) for r in view["days"]}, {(date.today().isoformat(), False)})
        kept = self.path.read_text(encoding="utf-8")
        for word in ("secret", "private", "k3y", "word", "127.0.0.1"):
            self.assertNotIn(word, kept)

    def test_short_cut_off_and_failed_requests_are_not(self):
        self.start("short")
        self.chat()
        self.assertEqual(self.req()[1]["days"], [])
        for finish in ("cancel", "disconnect", "error"):
            self.svc._finish_request({"started": time.time()}, "/v1/chat/completions", ids=[1] * 9000, n=300, finish=finish, cancel=threading.Event(),
                                     last={"generated": 300, "decode_ms": 3000.0, "prompt_ms": 1000.0, "reused": 0}, before=None, reused0=None, prompt_ms0=None, arrived=time.time())
        self.assertEqual(self.req()[1]["days"], [])
        self.assertEqual(set(self.svc.best), {"decode", "prefill"}, "the session's best figures count as before")

    def test_requests_that_ran_together_are_a_group_of_their_own(self):
        self.start(batch=2, delay=0.002)
        both = [threading.Thread(target=self.chat) for _ in range(2)]
        for t in both:
            t.start()
        for t in both:
            t.join(20)
        self.chat()
        self.assertEqual(sorted((r["beside"], r["decode"]["n"]) for r in self.req()[1]["days"]), [(False, 1), (True, 2)])
        self.assertEqual(self.svc.daily.running._beside, {})

    def test_every_kind_of_request_ends_as_a_running_one(self):
        self.start()
        for path, body in (("/v1/completions", {"prompt": "hi"}), ("/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]})):
            self.assertEqual(self.req(path, {"max_tokens": 2000, **body})[0], 200)
            self.assertEqual(self.svc.daily.running._beside, {}, path)
        self.assertEqual([(r["beside"], r["decode"]["n"]) for r in self.req()[1]["days"]], [(False, 2)])

    def test_a_request_that_ends_at_its_token_limit_is_counted(self):
        self.start()
        got = self.chat(max_tokens=300)[1]
        self.assertEqual(got["choices"][0]["finish_reason"], "length")
        self.assertEqual([r["decode"]["n"] for r in self.req()[1]["days"]], [1])

    def test_a_changed_vram_reserve_is_another_setup(self):
        self.start()
        self.svc.vram_reserve = 2000
        self.chat()
        view = self.req()[1]
        self.assertEqual([r["setup"] for r in view["days"]], [view["setup"]])
        self.svc.vram_reserve = None
        self.assertNotEqual(self.req()[1]["setup"], view["setup"])

    def test_the_key_and_the_model_are_checked(self):
        self.start()
        self.assertEqual(self.req(key=None)[0], 401)
        self.assertEqual(self.req("/api/speeds?model=nope")[0], 404)
        self.assertEqual(self.req(f"/api/speeds?model={self.svc.model}")[0], 200)
        self.assertNotEqual(self.req(body={})[0], 200)


class Server(Case):
    """The real start: each model its own file, and a stop that writes what was counted."""

    def test_two_models_keep_two_files_and_a_stop_writes_them(self):
        config = self.dir / "c.json"
        config.write_text(json.dumps({"models": [{"model": "a.basalt"}, {"model": "b.basalt"}]}), encoding="utf-8")
        code = f"""
import json, sys, threading, time, signal
import serve.server as server
from serve.bench_history import setup_hash
from serve.router import Router
def count(router):
    while len(router.services) < 2: time.sleep(.05)
    for s in router.services:                          # --mock-engine knows no card: give the start a list of them
        facts = s.daily.facts
        dict(zip(facts.__code__.co_freevars, facts.__closure__))['known_cards'].cell_contents = \\
            lambda: [dict(index=0, name='RTX'), dict(index=1, name='not its card')]
    for i, s in enumerate(router.services):
        for _ in range(i + 1): s.daily.record({NOON}, 0, False, None, decode=(300, 3000.0))
    same = router.services[0].daily.running is router.services[1].daily.running
    print('shared %s' % same + '\\n', end='', flush=True)
    print('writer %s' % [t.name for t in threading.enumerate()].count('daily-speeds') + '\\n', end='', flush=True)
    print('setups ' + json.dumps([setup_hash(s.daily.setup, ['RTX'], None) for s in router.services]) + '\\n', end='', flush=True)
    signal.raise_signal(signal.SIGINT)
start = Router.start_telemetry
Router.start_telemetry = lambda self: (setattr(self.shared, 'build', {BUILD!r}), start(self), threading.Thread(target=count, args=(self,), daemon=True).start())[1]
sys.argv = ['server', '--mock-engine', '--config', {str(config)!r}, '--port', '0', *sys.argv[1:]]
sys.exit(server.main())
"""
        def run(*args):
            return subprocess.run([sys.executable, "-c", code, *args], cwd=ROOT, capture_output=True, text=True, timeout=60)
        got = run()
        self.assertIn("shared True", got.stdout, got.stdout + got.stderr)
        self.assertIn("writer 1", got.stdout)
        setups = json.loads(re.search(r"setups (\[[^\]]*\])", got.stdout)[1])
        for name, n, setup in (("a", 1, setups[0]), ("b", 2, setups[1])):
            rows = [json.loads(x) for x in (self.dir / f"c.totals.{name}.basalt.speeds.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([(r["decode"]["n"], r["build"], r["setup"]) for r in rows], [(n, BUILD, setup)])
        for f in self.dir.glob("c.totals*"):
            f.unlink()
        self.assertIn("stopped", run("--totals-file", "none").stdout)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["c.json"])


if __name__ == "__main__":
    unittest.main()
