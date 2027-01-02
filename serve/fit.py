"""The console's "Will it fit?" check (POST /api/fit): the engine's dry run (`--gpu-plan`) of a start the config could ask for.

What is planned is the start itself: the entry as the config file has it, or one for a pack no entry uses, with the command line
and the cards it names. The asked context and KV type come after every other word, so the answer is for them even when the
command line sets them. Nothing is written.

The dry run opens a CUDA context on each card, so the whole server is held meanwhile (RouterHold.hold_server), from before the first
engine process starts: it is refused while anything runs, and what comes waits. What the start would end counts as free: the
model itself and the ones the router ends for it. What stays loaded or may be parked, and what can't be read, is named in the
answer instead.
"""
from __future__ import annotations

import os
import subprocess
import time
from collections import Counter
from pathlib import Path

from serve.config import engine_words, model_settings, read_config
from serve.config_check import raising_parser
from serve.config_edit import NEW, ConfigEditor, checked_changes, edit_text, entry_name
from serve.engine import lifeline
from serve.engine.errors import ClientGone, EngineDied, ModelBusy
from serve.engine.flags import flag_int, flag_value
from serve.engine.process import process_ram_mib
from serve.engine.vision import flag_refused, gpu_text, gpus_in_play, model_plan, vision_card
from serve.start_checks import check_settings, model_file_problems
from serve.start_models import plan_words
from serve.util.vram import process_by_gpu

OWNER, REASON = "a memory check", "new requests wait until it ends"
ASKED = {"context": "max-context", "kv": "kv"}          # a request's names for the config's keys
UNKNOWN = "model: one of the config's entries, or pack: one of the unused model files beside them"
LIMIT_S = 60                                            # what all engine processes of one plan may take together
POLL_S = 0.25                                           # how soon they end after the client left or the server stops
ANSWER = ("warning", "notes", "kv", "max_context", "memory", "memory_reason")


class Fit:
    def __init__(self, router, editor: ConfigEditor, reloader=None):
        self.router, self.editor, self.reloader = router, editor, reloader

    def answer(self, req: dict, gone) -> dict:
        """{} lists what can be planned; {model or pack, context?, kv?} is planned. `gone`: the event that the client left."""
        if not req:
            return self.choices()
        if set(req) - {"model", "pack", *ASKED} or ("model" in req) == ("pack" in req):
            raise ValueError('send {"model": NAME} or {"pack": FILE}, with "context" and "kv" as wanted')
        return self.plan(req, gone)

    def choices(self) -> dict:
        """The entries with the context and KV type they start with, the unused packs, and what the command line sets for all of them."""
        text, names, packs = self._listed()
        settings = self._settings(text)
        rows = [{"model": name, "context": flag_int(words, "--max-context"), "kv": flag_value(words, "--kv")}
                for name, words in zip(names, (file + cli for _, _, file, cli in settings))]
        fixed = {key: value for key in ASKED.values() if (value := flag_value(settings[0][3], f"--{key}")) is not None}
        return {"models": rows, "packs": packs, "fixed": fixed}

    def plan(self, req: dict, gone) -> dict:
        given = {ASKED[k]: req[k] for k in ASKED if req.get(k) is not None}
        if "max-context" in given and (type(given["max-context"]) is not int or not 0 < given["max-context"] < 2**31):
            raise ValueError("context: a whole number of tokens, 1 or more")
        asked = [w for key, value in (checked_changes("entry", given) if given else {}).items() for w in engine_words(key, value)]
        end = time.monotonic() + LIMIT_S
        run = lambda cmd, **kw: self._run(cmd, gone, end, **kw)
        hold = self._hold()
        try:
            name, a, words = self._start(req, run)
            ask = lambda more: model_plan(a.engine_bin, a.model, a.gpu, [*plan_words(a, words), *asked, *more], a.gpu_mode, a.gpu_share, run)
            # with one model loaded at a time every other one ends, wherever it is; else the engine says which cards are needed
            got = ask([]) if self.router.max_loaded > 1 else None
            loaded, reclaim = self._loaded(name, start_cards(a, got) if got else frozenset())
            if reclaim or got is None:
                got = ask(reclaim)
        finally:
            self.router.release(hold)
        return {**{k: got.get(k) for k in ANSWER}, "cards": [{"visible": c.get("visible"), "name": c.get("name")} for c in got.get("cards") or []],
                "loaded": loaded}

    def _listed(self) -> tuple[str | None, list[str], list[str]]:
        """(the config file's text, its model entries' names in order, the packs they do not use)."""
        if not self.editor.path:
            a = self._settings(None)[0][0]
            return None, [a.alias or Path(a.model or "").name], []
        text = self.editor._read()[0]
        self._settings(text)                            # a file with an error ends here, by the start's own words
        models = read_config(self.editor.path, text)["models"]
        return text, [entry_name(m) for m in models if "base" not in m], self.editor.packs(models)

    def _settings(self, text: str | None, refused=None) -> list[tuple]:
        return model_settings(raising_parser(), self.editor.cli, refused, text)

    def _start(self, req: dict, run) -> tuple:
        """(its entry's name or None for a pack, its settings, its engine words) of the asked start, checked as a start checks them."""
        text, names, packs = self._listed()
        if "pack" in req and req["pack"] in packs:
            text, place = edit_text(text, NEW, {"model": req["pack"]}), -1
        elif "model" in req and req["model"] in names:
            place = names.index(req["model"])
        else:
            raise ValueError(UNKNOWN)
        settings = self._settings(text)[place]
        a, _, file, cli = settings
        if a.mock_engine:
            raise ValueError("the server runs without an engine (--mock-engine), so there is none to ask")
        check_settings(a, file, cli)
        if gpu_text(a.gpu_mode) == "pool":
            raise ValueError("gpu-mode pool: each card runs its own copy of the model, which is not planned here")
        if missing := model_file_problems([settings]):
            raise ValueError(missing[0])
        # a shared "engine" flag this model does not have is left out, as at a start
        a, _, file, cli = self._settings(text, lambda path, group: path == a.model and flag_refused(a.engine_bin, path, group, run))[place]
        return req.get("model"), a, file + cli

    def _hold(self, owner=OWNER, reason=REASON):
        if self.reloader is None:
            return self.router.hold_server(owner, reason)
        with self.reloader.lock:                        # a reload that only checks its file so far holds nothing yet
            job = self.reloader.job
            if job is not None and job.running:
                raise ModelBusy(f"{job.model} is being reloaded; try again once it is done")
            return self.router.hold_server(owner, reason)

    def _loaded(self, name: str | None, need: frozenset) -> tuple[dict | None, list[str]]:
        """What the engines and image encoders hold that end for a start of the entry `name` (None: a new one) on the cards `need`,
        as the dry run's words and as the answer's {"vram_mib", "ram_mib"}, None for a figure that can't be read; with the
        models that stay ("stays") and the ones whose RAM the model cache may keep ("parks"). (None, []) when nothing is loaded."""
        router, places = self.router, gpu_places()
        own = next((s for s in router.services if s.model == name), None)
        with router.cv:
            ends = {own, *router.victims_on(need, own)}
        cards, ram, stays, parks, running = Counter(), 0, {}, {}, False
        for r in router.engines:
            svc = router.primary.get(r, r)
            procs = {proc.pid: owner for owner in (r.vision, r.engine)
                     if (proc := getattr(owner, "proc", None)) is not None and proc.poll() is None}
            if not procs:
                continue
            running = True
            if svc not in ends:
                stays[svc.model] = None
                continue
            if kept := router.cache is not None and svc is not own:
                parks[svc.model] = None
            for pid, owner in procs.items():
                no_vram = getattr(owner, "asleep", False) is True or owner is r.vision and r.vision.mode == "cpu"
                held = process_by_gpu(pid) or ({} if no_vram else None)
                cards = None if cards is None or held is None or any(g not in places for g in held) else \
                    cards + Counter({places[g]: mib for g, mib in held.items()})
                # a pool's replicas share tables, which each of them counts
                mine = 0 if kept else None if r in router.primary else process_ram_mib(pid)
                ram = None if ram is None or mine is None else ram + mine
        if not running:
            return None, []
        items = [f"{card}:{mib}" for card, mib in sorted((cards or {}).items()) if mib] + ([f"host:{ram}"] if ram else [])
        return ({"vram_mib": None if cards is None else cards.total(), "ram_mib": ram, "stays": list(stays), "parks": list(parks)},
                ["--plan-reclaim-mib", ",".join(items)] if items else [])

    def _run(self, cmd, gone, end: float, *, timeout: float, capture_output: bool, **kw) -> subprocess.CompletedProcess:
        """subprocess.run for the plan's engine processes, which also ends with the client, the server or the plan's time."""
        end = min(end, time.monotonic() + timeout)

        def check():
            if self.router.stopping:
                raise EngineDied("the server is stopping")
            if gone.is_set():
                raise ClientGone
            if time.monotonic() >= end:
                raise ValueError(f"the engine did not answer within {LIMIT_S:g} s")
        check()
        proc = lifeline.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
        try:
            while True:
                try:
                    out, err = proc.communicate(timeout=POLL_S)
                    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
                except subprocess.TimeoutExpired:
                    pass
                check()
        finally:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=5)                # its memory is back before the next request goes
                except subprocess.TimeoutExpired:
                    pass


def start_cards(a, plan: dict) -> frozenset:
    """nvidia-smi's numbers of the cards a start with the settings `a` needs, as its Service has them (Router.cards)."""
    own = gpus_in_play({"gpu": plan.get("devices"), "gpu_smi": [c.get("smi") for c in plan.get("cards") or []]})
    encoder = vision_card(a.vision)
    return frozenset(own if encoder is None else [*own, encoder])


def gpu_places() -> dict[int, int]:
    """nvidia-smi's number of each card to its `--gpu` number: the same, or the place in CUDA_VISIBLE_DEVICES. Empty where that
    names cards otherwise."""
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    try:
        numbers = range(64) if visible is None else [int(x) for x in visible.split(",")]
    except ValueError:
        return {}
    return {number: place for place, number in enumerate(numbers)}
