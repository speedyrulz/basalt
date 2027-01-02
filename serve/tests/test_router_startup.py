"""Several models behind one server: what the start checks of each entry, and the names two entries may share."""
from __future__ import annotations

import json
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from serve.engine.mock import MockEngine
from serve.frontend import ChatTemplate
from serve.service import Service
from serve.util.text import ByteTokenizer

TEMPLATE = Path(__file__).resolve().parents[1] / "chat_template.jinja"


class Startup(unittest.TestCase):
    """main() over a config of two models: what each entry's checks do, with no engine and no weights."""

    def run_main(self, cfg, plan=None, refused=None, argv=(), listen=None, lazy=True):
        """main() to the end of the registration: (exit code, stderr, the plan calls, the registry). The server's own
        HTTP listener is a stand-in; the loop ends once every model has been checked."""
        import io
        import sys
        import tempfile
        from serve import server
        err, made = io.StringIO(), []

        class Spy(server.Registry):
            def __init__(self, *a):
                super().__init__(*a)
                made.append(self)
        real_sleep = time.sleep
        real_thread = threading.Thread
        checks = []                                     # the thread that runs the start's model checks

        def thread(*a, **k):
            t = real_thread(*a, **k)
            if k.get("name") == "register":
                checks.append(t)
            return t

        def sleep(seconds):
            if threading.current_thread() is not threading.main_thread():
                return real_sleep(seconds)               # the helper threads' own waits
            if made[0].done:
                # the checks are over: join the thread that ran them, so nothing it records is still in flight.  A start
                # that failed (`fatal`) is then left to main()'s own loop, which returns 2 for it - interrupting here
                # would race it and hand back 0 (issue #1252).
                if checks:
                    checks[0].join(30)
                    if made[0].fatal is not None:
                        return
                raise KeyboardInterrupt
            real_sleep(0.01)
        with tempfile.TemporaryDirectory() as d:
            eng = Path(d) / "eng"
            eng.write_bytes(b"")
            conf = Path(d) / "c.json"
            conf.write_text(json.dumps(cfg))
            for entry in cfg.get("models", []):                  # the launch check wants every model file to exist
                (Path(d) / entry["model"]).write_bytes(b"")
            # port 0: the start's port probe never meets a server already running on the box
            args = ["server", "--config", str(conf), "--engine-bin", str(eng), "--port", "0", *argv]
            if lazy:
                args.append("--lazy")
            tok = {"vocab.json": b"{}", "merges.txt": b"", "token_type.json": b"[]"}
            # Later converter tests fork pool workers that must not inherit the server's SIGTERM handler.
            with mock.patch.object(sys, "argv", args), mock.patch.object(sys, "stderr", err), mock.patch.object(sys, "stdout", sys.stdout), \
                    mock.patch.object(server, "signal"), \
                    mock.patch("serve.engine.modelfile.model_config", side_effect=lambda spec, binary: {
                        "args": list(spec.engine_words), "engine_bin": str(eng), "log": None, "tokenizer": tok, "model_name": spec.alias or Path(spec.path).name}), \
                    mock.patch("serve.start_models.model_plan", side_effect=plan or (lambda *a: {"devices": "0", "cards": [{"smi": 0}]})) as p, \
                    mock.patch.object(server, "flag_refused", side_effect=refused or (lambda *a: False)), \
                    mock.patch.object(server, "engine_flags_of", return_value={"--kv", "--max-context", "--spec", "--pool-workers", "--ram-reserve-mib"}), \
                    mock.patch.object(server, "Registry", Spy), mock.patch.object(server.threading, "Thread", thread), \
                    mock.patch.object(server.time, "sleep", sleep), \
                    mock.patch.object(server, "serve", side_effect=listen or (lambda *a, **k: mock.MagicMock())):
                try:
                    code = server.main()
                except SystemExit as e:
                    code = e.code
        return code, err.getvalue(), p.call_args_list, made[0] if made else None

    def wait_for(self, what):
        end = time.monotonic() + 10
        while not what() and time.monotonic() < end:
            time.sleep(0.01)

    def run_reloads(self, cfg, then, plan=None, name="a"):
        """main() with `then(router, reload)` at the end of the registration, where `reload(**entry)` puts settings into the
        first model's entry of the file, reloads `name` and gives how that ended. Returns the plan calls."""
        from serve.startup import Registry
        finish, routers, ended = Registry.finish, [], []

        def reload(**entry):
            shared = routers[0].shared
            path = Path(shared.config_editor.path)
            now = json.loads(path.read_text())
            now["models"][0].update(entry)
            path.write_text(json.dumps(now))
            shared.reloader.start(name)
            self.wait_for(lambda: not shared.reloader.job.running)
            return shared.reloader.status()

        def at_the_end(registry):
            finish(registry)
            then(routers[0], reload)
            ended.append(True)
        with mock.patch.object(Registry, "finish", at_the_end):
            code, err, plans, _ = self.run_main(cfg, plan=plan, listen=lambda router, **k: routers.append(router) or mock.MagicMock())
        self.assertEqual((code, ended), (0, [True]), err)
        return plans

    def test_open_is_armed_even_if_the_engine_finishes_before_start_load_returns(self):
        events = []

        def fast_load(svc):
            events.append("load")
            svc.on_loaded()
            events.append("return")

        with mock.patch.object(Service, "start_load", fast_load), \
                mock.patch("webbrowser.open", side_effect=lambda url: events.append("open")):
            code, err, _, _ = self.run_main({"models": [{"model": "a.basalt"}]}, argv=("--open",), lazy=False)
        self.assertEqual(code, 0, err)
        self.assertEqual(events, ["load", "open", "return"])

    def test_a_reload_builds_the_model_from_the_file_as_a_start_does(self):
        """Two models, the first one's entry changed after the start: its new engine has the new words and the checks of a
        start, what they refuse leaves it as it is, and the whole server's settings stay."""
        from serve import server
        seen = {}

        def then(router, reload):
            seen["old"] = router.registry.slots[0].svc
            seen["done"] = reload(**{"max-context": 16384, "idle-unload": 50})
            seen["new"] = router.registry.slots[0].svc
            seen["pending"] = router.shared.config_text.pending()
            seen["refused"] = reload(gpu="7")
            seen["after"] = router.registry.slots[0].svc

        def plan(*args):
            if args[2] == "7":
                raise ValueError("no GPU 7")
            return {"devices": "0", "cards": [{"smi": 0}]}
        plans = self.run_reloads({"engine": {"kv": "fp8"}, "models": [
            {"model": "a.basalt", "alias": "a", "max-context": 32768}, {"model": "b.basalt", "alias": "b"}]}, then, plan)
        self.assertEqual((seen["done"]["phase"], seen["done"]["loaded"], seen["pending"]), ("done", False, None), seen)
        self.assertEqual([c.args[3] for c in plans][2], ["--kv", "fp8", "--max-context", "16384"])
        self.assertIsNot(seen["new"], seen["old"])
        self.assertTrue(seen["old"].stopping.is_set())
        self.assertEqual((seen["refused"]["phase"], seen["refused"].get("restored")), ("failed", None))
        self.assertIn("no GPU 7", seen["refused"]["error"])
        self.assertIs(seen["after"], seen["new"])
        self.assertFalse(any(seen["old"].engine in engines for engines in server._LOG_ENGINES.values()))

    def test_a_reloaded_model_has_the_timers_the_floor_and_the_lines_of_a_start(self):
        import io
        from serve import server
        asked, seen = [], {}

        def then(router, reload):
            old, seen["floor before"] = router.registry.slots[0].svc, router.ram_floor_mib
            self.wait_for(lambda: old in asked)
            seen["status"] = reload(**{"ram-reserve-mib": 4096})
            new, seen["floor"] = router.registry.slots[0].svc, router.ram_floor_mib
            self.wait_for(lambda: new in asked)
            time.sleep(0.2)                             # past a last look of the old one's timer, which was under way
            asked.clear()
            self.wait_for(lambda: asked.count(new) > 1)
            seen["old asks"], seen["new asks"] = old in asked, new in asked
            new.engine.max_context = 4096
            with mock.patch.object(server.sys, "stdout", io.StringIO()) as out:
                new.on_loaded()
            seen["said"] = out.getvalue()
        with mock.patch.object(server.Router, "unload", lambda router, svc, idle_for=None: asked.append(svc) or "not loaded"), \
                mock.patch("serve.start_checks.suspend.available", return_value=True), \
                mock.patch.object(server, "meminfo_mib", return_value=65536):
            self.run_reloads({"server": {"model-cache-mib": 1000}, "models": [
                {"model": "a.basalt", "alias": "a", "idle-unload": 1}, {"model": "b.basalt", "alias": "b"}]}, then)
        self.assertEqual(seen["status"]["phase"], "done", seen)
        self.assertEqual((seen["new asks"], seen["old asks"]), (True, False))
        self.assertEqual((seen["floor before"], seen["floor"]), tuple(r + server.RAM_FLOOR_BEAT_MIB for r in (server.RAM_RESERVE_DEFAULT_MIB, 4096)))
        self.assertIn("loaded a, ctx=4096", seen["said"])

    def test_a_reload_keeps_the_models_name_and_a_card_of_its_own(self):
        """What the pack calls itself now, and cards that would leave no two models side by side, are refused before the
        engine in use ends."""
        seen = {}

        def then(router, reload):
            old = router.registry.slots[0].svc
            with mock.patch("serve.engine.modelfile.model_config", side_effect=lambda spec, binary: {
                    "args": [], "engine_bin": binary, "log": None, "tokenizer": {"vocab.json": b"{}", "merges.txt": b"", "token_type.json": b"[]"},
                    "model_name": "renamed"}):
                seen["name"] = reload(kv="int8")
            seen["cards"] = reload(gpu="1")
            seen["same"] = router.registry.slots[0].svc is old and not old.stopping.is_set()
        self.run_reloads({"server": {"max-loaded-models": 2}, "models": [{"model": "a.basalt", "gpu": "0"}, {"model": "b.basalt", "gpu": "1"}]},
                         then, lambda *a: {"devices": a[2], "cards": [{"smi": int(a[2])}]}, name="a.basalt")
        for key, why in (("name", "the model's name is renamed now"), ("cards", "no two models run on separate cards")):
            self.assertEqual((seen[key]["phase"], seen[key].get("restored")), ("failed", None), seen)
            self.assertIn(why, seen[key]["error"])
        self.assertTrue(seen["same"])

    def test_every_entry_is_checked_with_its_own_words(self):
        code, _, calls, _ = self.run_main({"engine": {"pool-workers": 8},
                                        "models": [{"model": "a.basalt", "gpu": "all", "gpu-mode": "peer", "kv": "int8", "max-context": 262144},
                                                   {"model": "b.basalt", "gpu": "0,1", "gpu-mode": "split", "gpu-share": "3,1", "max-context": 1048576}]})
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].args[2], "all")
        self.assertEqual(calls[0].args[4:], ("peer", None))                      # the mode and the shares go with the cards
        self.assertEqual((calls[1].args[2], calls[1].args[4:]), ("0,1", ("split", "3,1")))
        self.assertEqual(calls[0].args[3], ["--pool-workers", "8", "--kv", "int8", "--max-context", "262144"])
        self.assertEqual(calls[1].args[3], ["--pool-workers", "8", "--max-context", "1048576"])

    def test_a_flag_an_entry_refuses_leaves_that_model_out_and_the_others_serve(self):
        def plan(engine_bin, path, gpu, words, mode=None, share=None):
            if path.endswith("b.basalt"):
                raise ValueError("unknown argument: --spec")
            return {"devices": "0", "cards": []}
        code, err, _, reg = self.run_main({"models": [{"model": "a.basalt", "spec": 7}, {"model": "b.basalt", "spec": 7}]}, plan)
        self.assertEqual(code, 0)
        self.assertIn("b.basalt: unknown argument: --spec", err)
        self.assertEqual([s.state for s in reg.slots], ["ready", "failed"])
        self.assertIn("unknown argument: --spec", reg.slots[1].error)

    def test_a_name_that_cannot_name_a_totals_file_leaves_only_that_model_out(self):
        names = ["Qwen4", "千问", "智谱", "\U0001f642", "千 问"]
        code, err, _, reg = self.run_main({"models": [{"model": f"{i}.basalt", "alias": n} for i, n in enumerate(names)]})
        self.assertEqual(code, 0, err)
        self.assertEqual([s.state for s in reg.slots], ["ready", "ready", "ready", "failed", "failed"])
        self.assertEqual([Path(s.svc.totals_path).name for s in reg.slots[:3]],
                         ["c.totals.qwen4.json", "c.totals.千问.json", "c.totals.智谱.json"])
        self.assertIn("no letters or digits", reg.slots[3].error)
        self.assertIn("would share the totals file", reg.slots[4].error)

    def test_the_kv_formats_in_the_engines_plan_reach_the_models_row(self):
        kv = {"supported": ["fp16", "int8", "k8v5"], "default": "fp16", "experimental": ["k8v5"]}

        def plan(engine_bin, path, gpu, words, mode=None, share=None):
            return {"devices": "0", "cards": [], **({"kv": kv} if path.endswith("a.basalt") else {})}
        code, _, _, reg = self.run_main({"models": [{"model": "a.basalt"}, {"model": "b.basalt"}]}, plan)
        self.assertEqual(code, 0)
        self.assertEqual(reg.slots[0].svc.model_entry()["kv"], kv)
        self.assertNotIn("kv", reg.slots[1].svc.model_entry())      # a model that takes no --kv: the plan names none

    def test_every_model_failing_stops_the_start(self):
        def plan(engine_bin, path, gpu, words, mode=None, share=None):
            raise ValueError("unknown argument: --spec")
        code, err, _, reg = self.run_main({"models": [{"model": "a.basalt", "spec": 7}, {"model": "b.basalt", "spec": 7}]}, plan)
        self.assertEqual(code, 2)
        self.assertRegex(err, "no model passed its checks: .*a.basalt: unknown argument: --spec")

    def test_removed_kv_in_final_error(self):
        def plan(*args, **kwargs):
            raise ValueError("bad format")
        code, err, _, _ = self.run_main({"models": [{"model": "a.basalt", "kv": "q4_0"}]}, plan)
        self.assertEqual(code, 2)
        self.assertIn("requested --kv q4_0", err.split("no model passed its checks")[-1])
        from serve.config import slots_text
        self.assertIn("requested --max-running 2", slots_text(1, 786432, "full", 2))

    def test_a_kv_the_entry_cannot_take_fails_it_and_a_top_level_one_is_skipped(self):
        def plan(engine_bin, path, gpu, words, mode=None, share=None):
            if path.endswith("b.basalt") and "--kv" in words:
                raise ValueError("unknown argument: --kv")
            return {"devices": "0", "cards": []}
        code, err, _, reg = self.run_main({"models": [{"model": "a.basalt", "kv": "int8"}, {"model": "b.basalt", "kv": "int8"}]}, plan)
        self.assertEqual(code, 0)
        self.assertIn("b.basalt: unknown argument: --kv", err)
        code, _, calls, _ = self.run_main({"engine": {"kv": "int8"}, "models": [{"model": "a.basalt"}, {"model": "b.basalt"}]}, plan,
                                       refused=lambda bin_, path, group: path.endswith("b.basalt") and group[0] == "--kv")
        self.assertEqual(code, 0)
        self.assertEqual(calls[0].args[3], ["--kv", "int8"])
        self.assertEqual(calls[1].args[3], [])

    def test_a_context_past_the_maximum_stops_the_start(self):
        def plan(engine_bin, path, gpu, words, mode=None, share=None):
            raise ValueError("--max-context 2097152 is past the model's maximum context of 1048576 tokens")
        code, err, _, reg = self.run_main({"models": [{"model": "b.basalt", "max-context": 2097152}]}, plan)
        self.assertEqual(code, 2)
        self.assertIn("past the model's maximum", err)

    def test_a_top_level_flag_a_model_refuses_is_left_out(self):
        code, _, calls, _ = self.run_main({"engine": {"spec": 7},
                                        "models": [{"model": "a.basalt"}, {"model": "b.basalt"}]},
                                       refused=lambda bin_, path, group: path.endswith("b.basalt") and group[0] == "--spec")
        self.assertEqual(code, 0)
        self.assertEqual(calls[0].args[3], ["--spec", "7"])
        self.assertEqual(calls[1].args[3], [])

    def test_a_flag_no_model_has_stops_the_start(self):
        code, err, _, reg = self.run_main({"engine": {"spc": 7}, "models": [{"model": "a.basalt"}]})
        self.assertEqual(code, 2)
        self.assertIn("--spc is not an engine flag", err)

    def test_the_models_are_checked_after_the_server_listens(self):
        order = []

        def plan(*a):
            order.append("plan")
            return {"devices": "0", "cards": []}

        def listen(*a, **k):
            order.append("listen")
            return mock.MagicMock()
        code, _, _, _ = self.run_main({"models": [{"model": "a.basalt"}]}, plan, listen=listen)
        self.assertEqual(order, ["listen", "plan"])


class Names(unittest.TestCase):
    def service(self, tok, name, args=(), path=None):
        engine = MockEngine(tok, "x")
        engine.spawn = (None, list(args))
        if path is not None:
            engine.model_path = path
        return Service(engine, tok, ChatTemplate.from_file(TEMPLATE), model_name=name)

    def test_two_entries_cannot_share_a_name_or_a_conversation_folder(self):
        import io
        from serve import server
        tok = ByteTokenizer()
        with self.assertRaisesRegex(server.ModelError, "names two models"):
            server.check_models([self.service(tok, "A"), self.service(tok, "A")])
        shared = ["--conversation-cache-disk-mib", "100", "--conversation-cache-dir", "/x"]
        with self.assertRaisesRegex(server.ModelError, "share the conversation folder"):
            server.check_models([self.service(tok, "A", shared), self.service(tok, "B", shared)])
        server.check_models([self.service(tok, "A", shared), self.service(tok, "B")])

    def test_two_aliases_may_share_one_model_file(self):
        # docs/configuration/models.md: the file's name is a request route, not an identity; two profiles of one
        # file each carry their own alias, so check_models must accept them and only refuse duplicate aliases.
        import io
        from serve import server
        tok = ByteTokenizer()
        one = "models/Qwen3.8-27B.basalt"
        server.check_models([self.service(tok, "qwen3.8-27b", path=one),
                             self.service(tok, "qwen3.8-27b-vision", path=one)])
        with self.assertRaisesRegex(server.ModelError, "names two models"):
            server.check_models([self.service(tok, "same", path=one), self.service(tok, "same", path=one)])


if __name__ == "__main__":
    unittest.main()
