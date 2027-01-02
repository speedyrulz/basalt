"""A model's changed settings taken without a restart (serve/reload.py): what runs ends on the old ones, what comes waits, a load
that fails brings the old ones back, and nothing else gets between."""
from __future__ import annotations

import json
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from serve.config import model_settings
from serve.config_check import raising_parser
from serve.config_edit import ConfigEditor
from serve.config_text import ConfigText, ModelChange, NeedsRestart
from serve.engine.errors import EngineStuck, GpuBusy, ModelBusy, ServerPaused
from serve.frontend import ChatTemplate
from serve.reload import Reloader
from serve.router import Router
from serve.service import Service
from serve.startup import Registry, Shared, Slot
from serve.tests.test_router import MSGS, ROUTES, TEMPLATE, Base, SwapEngine
from serve.util.text import ByteTokenizer

CHAT = "/v1/chat/completions"


class FakeText:
    """ConfigText of a file that changes `kv` of every model."""

    def __init__(self):
        self.applied, self.raises, self.editor = [], None, mock.Mock(engine_bin=None, cli=[])

    def reload_of(self, index, revision=None):
        if self.raises:
            raise self.raises
        return ModelChange(["kv"], [], "", index, "r1")

    def reloaded(self, index, settings, loaded):
        self.applied.append(index)


class ReloadBase(Base):
    REPLICAS = 1

    def make_router(self):
        registry = Registry([(n, f"{n}.basalt") for n in self.NAMES])
        router = Router([], shared=Shared([]), registry=registry)
        for i, s in enumerate(self.svcs.values()):
            router.add_service(s, i, [s, *self.more(s)] if self.REPLICAS > 1 else ())
        registry.finish()
        self.text, self.fresh, self.retired, self.built = FakeText(), [], [], lambda engines: None
        router.shared.reloader = self.reloader = Reloader(router, self.text, build=self.build, retire=self.retired.extend,
                                                          settled=lambda replicas: None)
        self.reloader._settings = lambda change: (mock.Mock(model=f"/packs/{self.NAMES[change.place]}.basalt"),)
        return router

    def more(self, first):
        tok = ByteTokenizer()
        more = [Service(self.engine(f"{first.model}{i}"), tok, ChatTemplate.from_file(TEMPLATE), model_name=first.model)
                for i in range(1, self.REPLICAS)]
        for i, s in enumerate([first, *more]):
            s.gpu_index = i
        for s in more:
            s.share_model_state(first)
        return more

    def engine(self, name, reply=None):
        e = SwapEngine(ByteTokenizer(), name, self.events, reply)
        e.model_path = f"/packs/{name[:1]}.basalt"
        return e

    def build(self, old, settings):
        """The new replicas: their engines are called like the old ones with a prime."""
        new = [Service(self.engine(f"{r.engine.name}'"), ByteTokenizer(), ChatTemplate.from_file(TEMPLATE), model_name=old.model)
               for r in self.router.replicas_for(old)]
        self.fresh = [s.engine for s in new]
        self.built(self.fresh)
        for i, s in enumerate(new):
            s.gpu_index = i
        for s in new[1:]:
            s.share_model_state(new[0])
        return new, []

    def tearDown(self):
        for e in self.fresh:
            e.release.set()
            e.gate.set()
        super().tearDown()

    def phase(self):
        return self.reloader.status()["phase"]

    def ended(self):
        self.wait_until(lambda: not self.reloader.job.running)
        return self.reloader.status()

    def reload(self, name="A", **more):
        self.reloader.start(name, **more)
        return self.ended()

    def assert_free(self):
        """Nothing of a hold or a request is left, once the last request's thread has ended."""
        self.wait_until(lambda: (self.router.hold, self.router._unloading, self.router.running, dict(self.router.inside)) == (None, None, 0, {}))


class Reloads(ReloadBase):
    def test_the_old_engine_ends_before_the_new_one_loads(self):
        self.assertEqual(self.chat("A")[0], 200)
        old = self.router.service_for("A")
        out = self.reload()
        self.assertEqual((out["phase"], out["loaded"], out.get("error")), ("done", True, None))
        self.assertEqual(self.order(), [("start", "A"), ("end", "A"), ("start", "A'")])
        self.assertIn("answer of A'", self.chat("A")[1])
        self.assertEqual((self.text.applied, self.retired), ([0], [old]))
        self.assertIs(self.router.registry.slots[0].svc, self.router.service_for("A.basalt"))
        self.assertNotIn(old, [*self.router.services, *self.router.engines, *self.router.active])
        self.assert_free()

    def test_the_figures_go_on(self):
        self.chat("A")
        old = self.router.service_for("A")
        old.cost_input_per_million = 2.5
        before = (dict(old.totals), old.requests_done, len(old.history), old.started_at)
        self.reload()
        new = self.router.service_for("A")
        self.assertEqual((dict(new.totals), new.requests_done, len(new.history), new.started_at), before)
        self.assertEqual((new.cost_input_per_million, new.monitor.svc), (2.5, new))
        self.chat("A")
        self.assertEqual(new.requests_done, before[1] + 1)

    def test_the_histories_and_the_keys_use_go_on(self):
        """The benchmark runs, the daily speeds and each key's use, and a speed counts for the settings it ran with: also for the
        old ones, when a failed load puts them back."""
        self.chat("A")
        old, build = self.router.service_for("A"), self.reloader.build
        old.setup, old.facts, old.key_totals = ["old"], lambda: (None, ["card"]), {"key_1": {"requests": 3}}
        old.bench.setup = old.setup
        old.daily.change(old.setup, old.facts)
        kept = old.bench, old.daily, old.key_totals

        def rebuilt(*args):
            new, adapted = build(*args)
            new[0].setup, new[0].facts = ["new"], lambda: (None, ["card"])
            return new, adapted
        self.reloader.build = rebuilt

        def spoken():
            """The setup a request that ends now is counted for."""
            svc = self.router.service_for("A")
            self.assertEqual([a is b for a, b in zip((svc.bench, svc.daily, svc.key_totals), kept)], [True] * 3)
            svc.daily.record(time.time(), 10, False, None, decode=(1000, 1000))
            return svc.bench.setup, svc.daily.view(None)["setup"]
        first = spoken()
        old.daily.record(time.time(), 10, False, None, decode=(1000, 1000))         # counted, and not filed before the reload
        self.built = lambda engines: setattr(engines[0], "fail", "out of memory")
        self.assertEqual(self.reload()["phase"], "failed")
        self.assertEqual(spoken(), first)
        self.built = lambda engines: None
        self.assertEqual(self.reload()["phase"], "done")
        second = spoken()
        self.assertEqual((first[0], second[0]), (["old"], ["new"]))
        self.assertEqual({d["setup"]: d["decode"]["n"] for d in kept[1].view(None)["days"]}, {first[1]: 3, second[1]: 1})

    def test_a_vram_reserve_goes_on(self):
        """One set since the start, applied or still queued: the new engine keeps that much free too."""
        self.chat("A")
        self.assert_free()
        asked = []
        self.built = lambda engines: setattr(engines[0], "vram", asked.append)
        self.engines["A"].vram = lambda mib: {"vram_free_mib": mib}
        self.assertEqual(self.post("/v1/vram", {"model": "A", "reserve_mib": 512})[0], 200)
        self.reload()
        new = self.router.service_for("A")
        self.assertEqual((new.vram_reserve, new.vram_state()["applied"]["reserve_mib"], asked), (512, 512, [512]))
        new.vram_queued = {"reserve_mib": 1024}
        self.reload()
        self.assertEqual((self.router.service_for("A").vram_reserve, asked), (1024, [512, 1024]))

    def test_a_running_reply_ends_on_the_old_settings_and_new_ones_wait(self):
        self.chat("A")
        self.engines["A"].release.clear()
        out = {}
        first = self.chat_later("A", out, "first")
        self.wait_until(lambda: self.engines["A"].generating)
        self.reloader.start("A")
        self.wait_until(lambda: self.phase() == "waiting")
        self.assertEqual(self.reloader.status()["requests"], 1)
        later = self.chat_later("A", out, "later")
        self.wait_until(lambda: self.router.hold.kept)
        with self.router.cv:
            self.assertEqual(len(self.router.waiting(self.router.service_for("A"))), 1)
        self.assertNotIn(("end", "A"), self.events)
        self.engines["A"].release.set()
        first.join(10)
        later.join(10)
        self.assertIn("answer of A", out["first"][1])
        self.assertNotIn("answer of A'", out["first"][1])
        self.assertIn("answer of A'", out["later"][1])
        self.assertEqual(self.ended()["phase"], "done")
        self.assert_free()

    def test_a_request_read_before_the_hold_is_waited_for(self):
        self.chat("A")
        svc = self.router.service_for("A")
        self.assertIsNone(self.router.enter(svc))               # its prompt is still being read: no turn yet
        self.reloader.start("A")
        self.wait_until(lambda: self.phase() == "waiting")
        time.sleep(0.3)
        self.assertEqual(self.phase(), "waiting")
        turn = self.router.join(svc)                            # and may still take its turn
        self.assertTrue(self.router.wait(turn, 5))
        self.router.leave(turn)
        self.router.exit(svc)
        self.assertEqual(self.ended()["phase"], "done")

    def test_a_model_that_is_not_loaded_uses_them_at_its_next_load(self):
        self.chat("A")
        out = self.reload("B")
        self.assertEqual((out["phase"], out["loaded"]), ("done", False))
        self.assertEqual(self.order(), [("start", "A")])
        self.assertIn("answer of B'", self.chat("B")[1])

    def test_another_model_swaps_in_while_it_waits_and_nothing_hangs(self):
        self.chat("A")
        self.engines["A"].release.clear()
        out = {}
        a, b = self.chat_later("A", out), None
        self.wait_until(lambda: self.engines["A"].generating)
        self.reloader.start("A")
        b = self.chat_later("B", out)
        self.wait_until(lambda: self.queued() == ["B"])
        self.engines["A"].release.set()
        a.join(10)
        b.join(10)
        self.assertEqual((out["A"][0], out["B"][0], self.ended()["phase"]), (200, 200, "done"))
        self.assertIn("answer of A'", self.chat("A")[1])
        self.assert_free()

    def test_no_swap_starts_in_front_of_an_idle_model_that_is_claimed(self):
        self.chat("A")
        self.assert_free()
        r, svc, seen, out = self.router, self.router.service_for("A"), [], {}
        r.enter(svc)
        turn, hold = r.join(svc), r.hold_model(svc, "a test", "it looks")
        b = self.chat_later("B", out)
        self.wait_until(lambda: self.queued() == ["B"])
        claimed = threading.Event()

        def claim():
            r.claim(hold, lambda: seen.append((r.drained(hold.svc), r.swap or r._next_swap())))
            claimed.set()
        threading.Thread(target=claim, daemon=True).start()
        self.wait_until(lambda: seen)
        with r.cv:                                              # idle from one moment to the next, with B's swap due
            r.leave(turn)
            r.exit(svc)
        self.assertTrue(claimed.wait(5))
        self.assertEqual([step for idle, step in seen if idle], [None])
        self.assertIsNone(r.swap)
        r.unclaim(hold)
        r.release(hold)
        b.join(10)
        self.assertEqual(out["B"][0], 200)
        self.assert_free()

    def test_a_reload_waits_for_another_models_swap(self):
        """A is idle at once, but B's engine is starting: nothing of A is exchanged before that swap is over."""
        self.chat("A")
        self.engines["B"].hold_start = True
        out = {}
        b = self.chat_later("B", out)
        self.wait_until(lambda: ("start", "B") in self.events)
        old = self.router.service_for("A")
        self.reloader.start("A")
        self.wait_until(lambda: self.phase() == "waiting")
        time.sleep(0.6)                                         # two looks of claim()
        self.assertEqual((self.phase(), self.router.hold.claimed, self.fresh), ("waiting", False, []))
        self.assertIs(self.router.service_for("A"), old)
        self.engines["B"].gate.set()
        b.join(10)
        self.assertEqual((out["B"][0], self.ended()["phase"]), (200, "done"))

    def test_a_client_that_leaves_the_wait_leaves_nothing(self):
        self.chat("A")
        self.router.enter(self.router.service_for("A"))
        self.reloader.start("A")
        self.wait_until(lambda: self.router.hold)
        c = self.conn()
        c.request("POST", CHAT, body=json.dumps({**ROUTES[CHAT], "model": "A"}).encode(), headers={"Content-Type": "application/json"})
        self.wait_until(lambda: self.router.hold.kept)
        c.sock.close()
        c.close()
        self.wait_until(lambda: not self.router.hold.kept)
        self.router.exit(self.router.service_for("A"))
        self.ended()
        self.assert_free()

    def test_waiting_requests_count_for_the_queue_limits(self):
        self.router.max_queue = 1
        self.router.enter(self.router.service_for("A"))
        self.reloader.start("A")
        self.wait_until(lambda: self.router.hold)
        out = {}
        t = self.chat_later("A", out)
        self.wait_until(lambda: self.router.hold.kept)
        self.assertEqual(self.chat("A")[0], 429)
        self.router.queue_timeout = 0.2
        t.join(10)
        self.assertEqual(out["A"][0], 503)
        self.assertEqual(self.router.refused, {"full": 1, "timeout": 1})
        self.router.exit(self.router.service_for("A"))
        self.ended()

    def test_the_wait_goes_on_behind_a_busy_slot(self):
        """One wait, a part of it for the reload and the rest for a slot: one queue-timeout from the arrival and one place,
        which newcomers do not take."""
        r, now = self.router, [1000.0]
        r.clock = lambda: now[0]
        self.chat("A")
        r.max_queue, r.queue_timeout = 2, 100
        self.built = lambda engines: engines[0].release.clear()
        r.enter(r.service_for("A"))
        self.reloader.start("A")
        self.wait_until(lambda: r.hold)
        out = {}
        waiting = [self.chat_later("A", out, k) for k in "xy"]
        self.wait_until(lambda: len(r.hold.kept) == 2)
        now[0] += 60
        r.exit(r.service_for("A"))
        self.ended()
        self.wait_until(lambda: self.fresh[0].generating and len(r.queue) == 1)
        self.assertEqual(r.queue[0].at, 1000.0)
        now[0] += 39
        time.sleep(0.3)
        self.assertEqual((len(r.queue), out), (1, {}))
        now[0] += 1
        self.wait_until(lambda: out)
        self.assertEqual([v[0] for v in out.values()], [503])
        self.fresh[0].release.set()
        for t in waiting:
            t.join(10)
        self.assertEqual(sorted(v[0] for v in out.values()), [200, 503])
        self.assert_free()

    def test_a_request_that_waited_keeps_its_place(self):
        r, svc = self.router, self.router.service_for("A")
        self.chat("A")
        self.assert_free()
        r.max_queue = 1
        hold = r.hold_model(svc, "a test", "it looks")
        waited = r.enter(svc)
        r.release(hold)
        running = r.join(svc, generation=True)
        newcomer = r.join(svc, generation=True)
        self.assertIsNone(r.enter(svc, waited))
        kept = r.join(svc, generation=True, after=waited)
        refused = r.join(svc, generation=True)
        self.assertEqual([t.state for t in (running, newcomer, kept, refused)], ["granted", "waiting", "waiting", "failed"])
        for t in (running, newcomer, kept):
            r.leave(t)
        r.exit(svc)
        self.assert_free()

    def test_cancel_and_the_wait_limit_change_nothing(self):
        self.chat("A")
        svc = self.router.service_for("A")
        for end in ("cancel", "limit"):
            self.router.enter(svc)
            self.reloader.start("A", **({} if end == "cancel" else {"wait_s": 0.2}))
            out = {}
            waiting = self.chat_later("A", out)
            if end == "cancel":
                self.wait_until(lambda: self.phase() == "waiting" and self.router.hold.kept)
                with self.assertRaises(LookupError):
                    self.reloader.cancel("B")
                self.reloader.cancel("A")
            status = self.ended()
            self.assertEqual(status["phase"], "cancelled")
            self.assertEqual("error" in status, end == "limit")
            waiting.join(10)
            self.assertEqual(out["A"][0], 200)
            self.router.exit(svc)
        self.assertIs(self.router.service_for("A"), svc)
        self.assertEqual(self.order(), [("start", "A")])
        self.assertEqual(self.text.applied, [])
        self.assert_free()

    def test_one_reload_at_a_time_and_none_to_cancel_once_it_loads(self):
        self.chat("A")
        self.built = lambda engines: setattr(engines[0], "hold_start", True)
        self.reloader.start("A")
        self.wait_until(lambda: ("start", "A'") in self.events)
        for name in ("A", "B"):
            with self.assertRaisesRegex(ModelBusy, "A is being reloaded already"):
                self.reloader.start(name)
        with self.assertRaisesRegex(ModelBusy, "can't be cancelled"):
            self.reloader.cancel("A")
        self.fresh[0].gate.set()
        self.assertEqual(self.ended()["phase"], "done")

    def test_unload_sleep_and_pause_are_refused_meanwhile(self):
        self.chat("A")
        svc = self.router.service_for("A")
        self.router.enter(svc)
        self.reloader.start("A")
        self.wait_until(lambda: self.phase() == "waiting")
        status, body = self.post("/v1/unload", {"model": "A"})
        self.assertEqual(status, 409)
        self.assertIn("held by a reload", body)
        self.assertEqual(self.router.unload(svc, idle_for=0), "busy")
        self.assertEqual(self.router.sleep_model(svc), "busy")
        self.assertEqual(self.router.sleep_control(), "busy")
        self.assertEqual(self.router.pause(unload=True), "busy")
        self.assertEqual(self.router.unload(self.router.service_for("B")), "not loaded")
        self.router.exit(svc)
        self.assertEqual(self.ended()["phase"], "done")

    def test_a_sleep_that_waits_gets_the_gpu_after_the_reload(self):
        self.chat("A")
        svc, out = self.router.service_for("A"), []
        self.router.enter(svc)
        self.reloader.start("A")
        self.wait_until(lambda: self.phase() == "waiting")
        t = threading.Thread(target=lambda: out.append(self.router.sleep_control(wait_s=10)))
        t.start()
        self.wait_until(lambda: self.router._sleep_control)
        self.router.exit(svc)
        t.join(15)
        self.assertEqual(self.ended()["phase"], "done")
        self.assertNotIn("busy", out)
        with self.assertRaises(GpuBusy if self.router.slept else AssertionError):
            self.reloader.start("A")
            raise AssertionError

    def test_a_paused_server_refuses_one_and_a_pause_ends_the_wait_of_requests(self):
        self.chat("A")
        svc, out = self.router.service_for("A"), {}
        self.router.enter(svc)
        self.reloader.start("A")
        t = self.chat_later("A", out)
        self.wait_until(lambda: self.router.hold and self.router.hold.kept)
        self.router.pause()
        t.join(10)
        self.assertEqual(out["A"][0], 503)
        self.router.exit(svc)
        self.assertEqual((self.ended()["phase"], self.reloader.status()["loaded"]), ("done", False))
        with self.assertRaises(ServerPaused):
            self.reloader.start("B")
        self.router.sleep_control(wake=True)
        self.assertIn("answer of A'", self.chat("A")[1])

    def test_a_load_that_fails_brings_the_old_settings_back(self):
        self.chat("A")
        old = self.router.service_for("A")
        self.built = lambda engines: setattr(engines[0], "fail", "out of memory")
        self.reloader.start("A")
        out = self.ended()
        self.assertEqual((out["phase"], out["restored"], out["loaded"]), ("failed", True, True))
        self.assertIn("out of memory", out["error"])
        self.assertEqual([e for e in self.order() if e[0] == "start"], [("start", "A"), ("start", "A'"), ("start", "A")])
        self.assertIs(self.router.service_for("A"), old)
        self.assertEqual((self.text.applied, [s.engine for s in self.retired]), ([], self.fresh))
        self.assertIs(old.monitor.svc, old)
        self.assertNotIn("answer of A'", self.chat("A")[1])
        self.assert_free()
        self.built = lambda engines: None
        self.assertEqual(self.reload()["phase"], "done")        # and the next one may work

    def test_a_pause_before_the_old_settings_are_back_leaves_them_unloaded(self):
        self.chat("A")
        self.built = lambda engines: (setattr(engines[0], "fail", "no room"), setattr(engines[0], "hold_start", True))
        self.reloader.start("A")
        self.wait_until(lambda: ("start", "A'") in self.events)
        self.router.pause()
        with mock.patch("builtins.print") as said:
            self.fresh[0].gate.set()
            out = self.ended()
            self.wait_until(lambda: any("are back, its next request loads them" in str(c) for c in said.call_args_list))
        self.assertEqual((out["phase"], out["restored"], out["loaded"]), ("failed", True, False))
        self.assertFalse(self.router.service_for("A").loaded())
        self.router.sleep_control(wake=True)
        self.assertNotIn("answer of A'", self.chat("A")[1])

    def test_requests_that_waited_are_served_by_the_restored_model(self):
        self.chat("A")
        svc, out = self.router.service_for("A"), {}
        self.built = lambda engines: setattr(engines[0], "fail", "out of memory")
        self.router.enter(svc)
        self.reloader.start("A")
        t = self.chat_later("A", out)
        self.wait_until(lambda: self.router.hold and self.router.hold.kept)
        self.router.exit(svc)
        t.join(10)
        self.assertEqual(out["A"][0], 200, out)

    def test_a_way_back_that_fails_too_says_both_and_the_next_request_tries_again(self):
        self.chat("A")
        old = self.engines["A"]
        self.built = lambda engines: (setattr(engines[0], "fail", "out of memory"), setattr(old, "fail", "the card is gone"))
        out = self.reload()
        self.assertEqual((out["phase"], out["restored"]), ("failed", False))
        self.assertIn("out of memory", out["error"])
        self.assertIn("the card is gone", out["error"])
        self.assertNotEqual(self.chat("A")[0], 200)
        old.fail = None
        self.assertEqual(self.chat("A")[0], 200)
        self.assert_free()

    def test_what_the_checks_refuse_costs_no_reload(self):
        self.chat("A")
        old = self.router.service_for("A")

        def refuse(engines):
            raise ValueError("no such card")
        self.built = refuse
        out = self.reload()
        self.assertEqual((out["phase"], out["error"], out.get("restored")), ("failed", "no such card", None))
        self.assertIs(self.router.service_for("A"), old)
        self.assertEqual(self.order(), [("start", "A")])
        self.assert_free()

    def test_an_engine_that_does_not_end_stays(self):
        self.chat("A")
        old = self.router.service_for("A")
        with mock.patch.object(old, "swap_out", side_effect=EngineStuck("the engine did not exit")):
            out = self.reload()
        self.assertEqual((out["phase"], out["error"]), ("failed", "the engine did not exit"))
        self.assertIs(self.router.service_for("A"), old)
        self.assert_free()

    def test_a_shutdown_ends_it_in_every_phase(self):
        self.chat("A")
        svc, out = self.router.service_for("A"), {}
        self.router.enter(svc)
        self.reloader.start("A")
        t = self.chat_later("A", out)
        self.wait_until(lambda: self.router.hold and self.router.hold.kept)
        self.router.stop()
        t.join(10)
        self.assertNotEqual(out["A"][0], 200)
        self.assertEqual(self.ended()["phase"], "failed")
        self.assertIs(self.router.service_for("A"), svc)

    def test_a_shutdown_while_it_loads_puts_nothing_back(self):
        self.chat("A")
        self.built = lambda engines: setattr(engines[0], "hold_start", True)
        self.reloader.start("A")
        self.wait_until(lambda: ("start", "A'") in self.events)
        self.router.stop()
        self.fresh[0].fail = "stopped"
        self.fresh[0].gate.set()
        self.wait_until(lambda: not self.reloader.job.running)
        self.assertEqual(self.events.count(("start", "A")), 1)
        self.assertEqual([s.engine for s in self.retired], [self.engines["A"]])

    def test_a_shutdown_just_before_the_load_ends_it_too(self):
        self.chat("A")
        old, preload = self.router.service_for("A"), self.router.preload

        def stop_first(svc):
            self.router.stop()
            return preload(svc)
        with mock.patch.object(self.router, "preload", stop_first):
            out = self.reload()
        self.assertEqual((out["phase"], out["error"]), ("failed", "the server is stopping"))
        self.assertEqual((self.retired, self.order()), ([old], [("start", "A"), ("end", "A")]))

    def test_a_parked_model_is_ended(self):
        self.chat("A")
        self.router.set_cache(1000, 0)
        svc = self.router.service_for("A")
        with self.router.cv:
            self.router.active.pop(svc)
        with self.router.park_lock:
            self.router.cache.add(svc, 10)
        svc.engine.asleep = True
        with mock.patch.object(self.router, "_evict", side_effect=lambda r, why: self.router.cache.take(r)) as evict:
            out = self.reload()
        self.assertEqual((out["phase"], out["loaded"], evict.call_count), ("done", False, 1))

    def test_many_in_a_row_leave_no_trace(self):
        self.chat("A")
        threads = threading.active_count()
        for _ in range(8):
            self.assertEqual(self.reload()["phase"], "done")
        self.assertEqual((len(self.router.services), len(self.router.engines), len(self.router.active)), (2, 2, 1))
        self.assertLessEqual(threading.active_count(), threads + 1)
        self.assert_free()

    def test_requests_and_reloads_together(self):
        """Every request of a busy server is answered, whichever settings it meets."""
        stop, bad = threading.Event(), []

        def ask(name):
            while not stop.is_set():
                status, body = self.chat(name)
                if status != 200:
                    bad.append((name, status, body))
        threads = [threading.Thread(target=ask, args=(n,)) for n in ("A", "A", "B")]
        for t in threads:
            t.start()
        for i in range(6):
            self.assertEqual(self.reload("AB"[i % 2])["phase"], "done")
        stop.set()
        for t in threads:
            t.join(20)
        self.assertEqual(bad, [])
        self.assert_free()

    def test_a_reload_and_a_deletion_of_one_model_exclude_each_other(self):
        r, svc = self.router, self.router.services[0]
        hold = r.hold_model(svc, "a test", "it looks")
        self.assertEqual(r.hold_for_delete(svc), ("busy", svc.model))
        r.release(hold)
        self.assertEqual(r.hold_for_delete(svc), (None, None))
        with self.assertRaises(ModelBusy):
            r.may_hold(svc)
        r.finish_delete(svc)
        with self.assertRaises(ModelBusy):
            r.may_hold(svc)


class OneModel(ReloadBase):
    """A server of one model answers to any name, or none, during a reload as before it."""
    NAMES = ("A",)

    def test_any_name_waits_and_gets_the_new_settings(self):
        self.chat("A")
        svc, out = self.router.service_for("A"), {}
        self.router.enter(svc)
        self.reloader.start("A")

        def ask(key, path, body):
            out[key] = self.post(path, body)
        asks = [("named", CHAT, {"model": "A", "messages": MSGS}), ("none", CHAT, {"messages": MSGS}), ("other", CHAT, {"model": "gpt-4", "messages": MSGS}),
                ("raw", "/v1/completions", {"prompt": "hi", "max_tokens": 8}), ("load", "/load", {})]
        threads = [threading.Thread(target=ask, args=a) for a in asks]
        for t in threads:
            t.start()
        self.wait_until(lambda: self.router.hold and len(self.router.hold.kept) == len(asks))
        self.router.exit(svc)
        for t in threads:
            t.join(10)
        self.assertEqual({k: v[0] for k, v in out.items()}, dict.fromkeys(out, 200), out)
        for key in ("named", "none", "other"):
            self.assertIn("answer of A'", out[key][1], key)
        self.assertEqual(self.ended()["phase"], "done")


class Pool(ReloadBase):
    REPLICAS = 2

    def test_every_replica_is_exchanged(self):
        self.chat("A")
        self.assertEqual(self.reload()["phase"], "done")
        new = self.router.service_for("A")
        self.assertEqual([r.engine.name for r in self.router.pools[new]], ["A'", "A1'"])
        self.assertEqual({r for r, s in self.router.primary.items() if s is new}, set(self.router.pools[new]))
        self.assertEqual(len(self.router.engines), 4)
        self.assertIn("'", self.chat("A")[1])

    def test_one_replica_that_fails_brings_all_back(self):
        self.chat("A")
        old = self.router.service_for("A")
        self.built = lambda engines: setattr(engines[1], "fail", "no room")
        out = self.reload()
        self.assertEqual((out["phase"], out["restored"]), ("failed", True))
        self.assertIs(self.router.service_for("A"), old)
        self.assertEqual([r.loaded() for r in self.router.pools[old]], [True, True])
        self.assertFalse(any(e.up for e in self.fresh))
        self.assertEqual(self.chat("A")[0], 200)


class Route(ReloadBase):
    def ask(self, body, origin=True):
        c = self.conn()
        try:
            c.request("POST", "/api/config/reload", body=json.dumps(body), headers={
                "Content-Type": "application/json", **({"Origin": f"http://127.0.0.1:{self.port}"} if origin else {})})
            r = c.getresponse()
            return r.status, json.loads(r.read())
        finally:
            c.close()

    def setUp(self):
        super().setUp()
        self.router.shared.config_text = self.text
        self.text.changes = self.text.pending = lambda: None

    def test_the_answers(self):
        self.assertEqual(self.ask({"model": "A"}, origin=False)[0], 403)
        for body in ({}, {"model": 1}, {"model": "A", "cancel": 1}, {"model": "A", "cancel": True, "wait_s": 1}, {"model": "A", "x": 1},
                     {"model": "A", "wait_s": -1}, {"model": "A", "wait_s": True}, {"model": "A", "wait_s": 1e9}, {"model": "A", "wait_s": 10 ** 400},
                     {"model": "A", "wait_s": float("nan")}, {"model": "A", "revision": 1}):
            self.assertEqual(self.ask(body)[0], 400, body)
        self.assertEqual(self.ask({"model": "C"})[0], 404)
        self.assertEqual(self.ask({"model": "A", "cancel": True})[0], 404)
        status, body = self.ask({"model": "A"})
        self.assertEqual((status, body["status"], body["settings"]), (202, "started", ["kv"]))
        self.ended()
        self.assertEqual(self.get("/v1/status")[1]["config_reload"]["phase"], "done")
        self.router.registry.slots.append(Slot("D", "D.basalt", state="failed", error="no such card"))
        self.router.registry.by_id["D"] = self.router.registry.slots[-1]
        status, body = self.ask({"model": "D"})
        self.assertEqual((status, "no such card" in json.dumps(body)), (503, True))
        self.text.raises = NeedsRestart(["port"])
        status, body = self.ask({"model": "A"})
        self.assertEqual((status, body["restart"]), (409, ["port"]))

    def test_the_editor_hears_of_it_with_the_file(self):
        self.ask({"model": "A"})
        self.ended()
        self.text.read = lambda revision, local: {"revision": "r1"}
        for local, phase in ((True, "done"), (False, None)):
            with mock.patch("serve.handler_pages.may_save", return_value=local):
                c = self.conn()
                c.request("POST", "/api/config/read", body=b"{}", headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"})
                job = json.loads(c.getresponse().read())["reload"]
                c.close()
            self.assertEqual(job and job["phase"], phase)

    def test_only_who_may_save_may_reload(self):
        with mock.patch("serve.handler_pages.may_save", return_value=False):
            self.assertEqual(self.ask({"model": "A"})[0], 403)


class File(Base):
    """What a reload takes from the config file, and what the file's state is after it."""
    NAMES = ()
    TEXT = '{"server": {"port": 8080}, "engine": {"kv": "fp8"}, "models": [{"model": "a.basalt", "alias": "a"}, {"model": "b.basalt", "alias": "b"}]}'

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "c.json"
        self.path.write_text(self.TEXT)
        for name in "abc":
            (self.path.parent / f"{name}.basalt").touch()
        self.tab = ConfigText(ConfigEditor(str(self.path), ["--mock-engine", "--config", str(self.path)],
                                           served=lambda: [("a", "a.basalt"), ("b", "b.basalt")]))
        self.tab.runs(model_settings(raising_parser(), self.tab.editor.cli), self.TEXT)

    def tearDown(self):
        pass

    def edit(self, *pairs):
        """Save the file with each (old, new) put in."""
        now = self.tab.read(None, True)
        text = now["text"]
        for old, new in pairs:
            self.assertIn(old, text)
            text = text.replace(old, new)
        self.tab.save(text, now["revision"], True)

    def apply(self, index, loaded=True):
        change = self.tab.reload_of(index)
        self.tab.reloaded(index, model_settings(raising_parser(), self.tab.editor.cli, None, change.text)[change.place], loaded)
        return change

    def test_one_model_at_a_time_and_the_display_clears(self):
        self.assertEqual(self.tab.reload_of(0).names, [])
        self.edit(('"fp8"', '"int8"'))
        self.assertEqual(self.tab.pending()["reload"], {"a": ["kv"], "b": ["kv"]})
        self.assertEqual(self.apply(0).names, ["kv"])
        self.assertEqual(self.tab.pending()["reload"], {"b": ["kv"]})
        self.assertIsNotNone(self.tab.editor.written)
        self.apply(1)
        self.assertIsNone(self.tab.pending())

    def test_the_server_block_stays_the_starts(self):
        self.edit(("8080", "8081"), ('"alias": "a"', '"alias": "a", "kv": "int8"'))
        change = self.apply(0)
        self.assertEqual((change.names, change.restart, json.loads(change.text)["server"]), (["kv"], ["port"], {"port": 8080}))
        self.assertEqual(self.tab.pending(), {"reload": {}, "restart": ["port"], "invalid": False})
        with self.assertRaises(NeedsRestart) as e:
            self.tab.reload_of(0)
        self.assertEqual(e.exception.names, ["port"])

    def test_names_and_entries_need_a_restart(self):
        for edit, names in ((('"alias": "a"', '"alias": "x"'), ["alias"]), (('"model": "a.basalt", "alias": "a"', '"model": "c.basalt", "alias": "c"'), ["models"])):
            self.path.write_text(self.TEXT)
            self.edit(edit)
            with self.assertRaises(NeedsRestart) as e:
                self.tab.reload_of(0)
            self.assertEqual(e.exception.names, names)

    def test_a_bad_file_and_an_old_revision_are_refused(self):
        revision = self.tab.read(None, True)["revision"]
        self.path.write_text(self.TEXT.replace("port", "prot"))
        with self.assertRaisesRegex(ValueError, "changed on disk"):
            self.tab.reload_of(0, revision)
        with self.assertRaisesRegex(ValueError, "prot"):
            self.tab.reload_of(0)

    def test_the_backup_is_what_ran_last(self):
        """Save one, take it, save another that does not load: the version to go back to is the first."""
        self.edit(('"fp8"', '"int8"'))
        self.apply(0, loaded=False)
        self.apply(1, loaded=False)
        self.assertEqual(self.tab.previous(True)["text"], self.TEXT, "no load has shown yet that the new version works")
        self.apply(1)
        with self.assertRaises(ValueError):
            self.tab.previous(True)
        running_text = self.path.read_text()
        self.edit(('"int8"', '"fp16"'))
        self.edit(('"fp16"', '"fp8"'))
        self.assertTrue(self.tab.read(None, True)["previous"])
        self.assertEqual(self.tab.previous(True)["text"], running_text)

    def test_the_version_before_comes_back_with_its_secrets(self):
        self.path.write_text('// "token": "old-secret"\n' + self.TEXT)
        now = self.tab.read(None, True)
        self.tab.save('// "token": "new-secret"\n' + self.TEXT, now["revision"], True)
        before = self.tab.previous(True)["text"]
        self.assertNotIn("old-secret", before)
        self.tab.save(before, self.tab.read(None, True)["revision"], True)
        self.assertIn('"old-secret"', self.path.read_text())


del Base, ReloadBase
