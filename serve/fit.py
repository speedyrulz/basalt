"""The console's "Will it fit?" check (POST /api/fit): the engine's dry run (`--gpu-plan`) of a start the config could ask for.

What is planned is the start itself: the entry as the config file has it, or one for a pack no entry uses, with the command line
and the cards it names. The asked context and KV type come after every other word, so the answer is for them even when the
command line sets them. Nothing is written.

The dry run opens a CUDA context on each card, so the whole server is held meanwhile (RouterHold.hold_server): it is refused
while anything runs, and what comes waits. What the loaded models hold counts as free, since the planned start takes their place;
what can't be read is named in the answer instead.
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
from serve.engine.vision import flag_refused, gpu_text, model_plan
from serve.start_checks import check_settings, model_file_problems
from serve.start_models import plan_words
from serve.util.vram import process_by_gpu

OWNER, REASON = "a memory check", "new requests wait until it ends"
ASKED = {"context": "max-context", "kv": "kv"}          # a request's names for the config's keys
UNKNOWN = "model: one of the config's entries, or pack: one of the unused model files beside them"
POLL_S = 0.25                                           # how soon a dry run ends after its client left or the server stops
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
        self.router.may_hold()                          # before the engine is asked about the flags
        given = {ASKED[k]: req[k] for k in ASKED if req.get(k) is not None}
        if "max-context" in given and (type(given["max-context"]) is not int or not 0 < given["max-context"] < 2**31):
            raise ValueError("context: a whole number of tokens, 1 or more")
        asked = [w for key, value in (checked_changes("entry", given) if given else {}).items() for w in engine_words(key, value)]
        a, words = self._start(req)
        hold = self._hold()
        try:
            loaded, reclaim = self._loaded()
            got = model_plan(a.engine_bin, a.model, a.gpu, [*plan_words(a, words), *asked, *reclaim], a.gpu_mode, a.gpu_share,
                             lambda cmd, **kw: self._run(cmd, gone, **kw))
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

    def _start(self, req: dict) -> tuple:
        """(its settings, its engine words) of the asked start, checked as a start checks them."""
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
        a, _, file, cli = self._settings(text, lambda path, group: path == a.model and flag_refused(a.engine_bin, path, group))[place]
        return a, file + cli

    def _hold(self, owner=OWNER, reason=REASON):
        if self.reloader is None:
            return self.router.hold_server(owner, reason)
        with self.reloader.lock:                        # a reload that only checks its file so far holds nothing yet
            job = self.reloader.job
            if job is not None and job.running:
                raise ModelBusy(f"{job.model} is being reloaded; try again once it is done")
            return self.router.hold_server(owner, reason)

    def _loaded(self) -> tuple[dict | None, list[str]]:
        """What the running engines and image encoders hold, as the answer's {"vram_mib", "ram_mib"}, None for a figure that can't
        be read, and as the dry run's words; (None, []) when nothing is loaded."""
        places = gpu_places()
        procs, cards, ram = {}, Counter(), 0
        for r in self.router.engines:
            for owner in (r.engine, r.vision):
                proc = getattr(owner, "proc", None)
                if proc is not None and proc.poll() is None:
                    no_vram = getattr(owner, "asleep", False) is True or owner is r.vision and r.vision.mode == "cpu"
                    procs[proc.pid] = no_vram, r in self.router.primary
        for pid, (no_vram, shares) in procs.items():
            held = process_by_gpu(pid) or ({} if no_vram else None)
            cards = None if cards is None or held is None or any(g not in places for g in held) else \
                cards + Counter({places[g]: mib for g, mib in held.items()})
            mine = None if shares else process_ram_mib(pid)     # a pool's replicas share tables, which each of them counts
            ram = None if ram is None or mine is None else ram + mine
        if not procs:
            return None, []
        items = [f"{card}:{mib}" for card, mib in sorted((cards or {}).items()) if mib] + ([f"host:{ram}"] if ram else [])
        return ({"vram_mib": None if cards is None else cards.total(), "ram_mib": ram},
                ["--plan-reclaim-mib", ",".join(items)] if items else [])

    def _run(self, cmd, gone, *, timeout: float, capture_output: bool, **kw) -> subprocess.CompletedProcess:
        """subprocess.run for the dry run, which also ends with its client or the server."""
        proc = lifeline.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
        end = time.monotonic() + timeout
        try:
            while True:
                try:
                    out, err = proc.communicate(timeout=POLL_S)
                    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
                except subprocess.TimeoutExpired:
                    if self.router.stopping:
                        raise EngineDied("the server is stopping") from None
                    if gone.is_set():
                        raise ClientGone from None
                    if time.monotonic() >= end:
                        raise ValueError(f"the engine did not answer within {timeout:g} s") from None
        finally:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=5)                # its memory is back before the next request goes
                except subprocess.TimeoutExpired:
                    pass


def gpu_places() -> dict[int, int]:
    """nvidia-smi's number of each card to its `--gpu` number: the same, or the place in CUDA_VISIBLE_DEVICES. Empty where that
    names cards otherwise."""
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    try:
        numbers = range(64) if visible is None else [int(x) for x in visible.split(",")]
    except ValueError:
        return {}
    return {number: place for place, number in enumerate(numbers)}
