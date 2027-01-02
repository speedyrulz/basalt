"""Changed settings of one running model, taken from the config file without a restart of the server (POST /api/config/reload).

A new Service is built from the file, exactly as a start builds it, and takes the old one's place once that one is idle; the
old one stays whole as the way back. The steps, in a thread of their own, so a client that leaves ends nothing:

  checking   the file and its flags, while the model serves on
  waiting    the model is held (serve/router_hold.py): what runs or waits on it ends with the old settings, what comes waits
  loading    the plan and the other checks that ask the engine, then the old engine ends, the services are exchanged and the new
             one loads. Until the old engine ends a refusal changes nothing
  restoring  the new one did not load: the old one is put back and loaded again

A model that is not loaded takes the settings without a load: the next one uses them, and if it fails that is a load's own failure.
Settings of the whole server stay as the start read them, and are refused by name when nothing else changed.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from serve.adapted import base_of
from serve.config import model_settings
from serve.config_check import raising_parser
from serve.config_text import ConfigText
from serve.engine.errors import EngineStuck, GpuBusy, ModelBusy, ServerPaused
from serve.engine.vision import flag_refused
from serve.router import Router

WAIT_S, WAIT_MAX_S = 600, 3600          # how long the running replies may take, unless the request says otherwise
CHECKING, WAITING, LOADING, RESTORING = "checking", "waiting", "loading", "restoring"
DONE, FAILED, CANCELLED = "done", "failed", "cancelled"
OWNER, REASON = "a reload", "it takes new settings once its running replies end"


class Cancelled(Exception):
    """The person stopped it, or the wait ran out, before anything changed."""


class Reload:
    """One reload's state, as the console and /v1/status show it."""

    def __init__(self, model: str, index: int, names: list[str], restart: list[str], revision: str, wait_s: float):
        self.model, self.index, self.names, self.restart, self.revision = model, index, names, restart, revision
        self.wait_s, self.phase, self.error, self.restored, self.loaded = wait_s, CHECKING, None, None, None
        self.since = time.time()
        self.cancelled = False

    @property
    def running(self) -> bool:
        return self.phase in (CHECKING, WAITING, LOADING, RESTORING)


class Reloader:
    def __init__(self, router: Router, text: ConfigText, build, retire, settled):
        """`build(old service, one of model_settings())` gives the checked model's replicas and its adapter entries' services,
        unloaded, or raises what keeps it from starting; `settled(replicas)` follows once they serve, and `retire(replicas)`
        ends a set nothing uses any more."""
        self.router, self.text, self.build, self.retire, self.settled = router, text, build, retire, settled
        self.lock = threading.Lock()                    # guards `job`
        self.job: Reload | None = None                  # the one under way, else the last one

    def start(self, name: str, revision=None, wait_s=WAIT_S) -> dict:
        """Begin a reload of the model `name` stands for. LookupError for a name that serves nothing, ModelUnavailable
        for a model whose start failed: only a restart checks it again, ModelBusy while another one
        runs, and what ConfigText.reload_of and Router.may_hold raise; {"status": "unchanged"} when the file says nothing new."""
        if type(wait_s) not in (int, float) or not 0 <= wait_s <= WAIT_MAX_S:
            raise ValueError(f"wait_s must be a number of seconds from 0 to {WAIT_MAX_S}")
        self.router.await_model(name)
        svc = base_of(self.router.service_for(name))
        if svc is None:
            raise LookupError("model not found")
        with self.lock:
            if self.job is not None and self.job.running:
                raise ModelBusy(f"{self.job.model} is being reloaded already")
            self.router.may_hold(svc)
            index = next(i for i, slot in enumerate(self.router.registry.slots) if slot.svc is svc)
            change = self.text.reload_of(index, revision)
            if not change.names:
                return {"status": "unchanged", "model": svc.model}
            job = self.job = Reload(svc.model, index, change.names, change.restart, change.revision, wait_s)
            threading.Thread(target=self._run, args=(job, svc, change), daemon=True, name="reload").start()
        return {"status": "started", **self.status()}

    def cancel(self, name: str) -> dict:
        """Stop a reload that still waits; ModelBusy once the old engine is being ended."""
        svc = base_of(self.router.service_for(name))
        with self.lock:
            job = self.job
            if job is None or not job.running or svc is None or svc.model != job.model:
                raise LookupError("no reload of this model is running")
            with self.router.cv:                        # claimed under this lock, after a last look at `cancelled`
                hold = self.router.hold
                if job.phase not in (CHECKING, WAITING) or hold is not None and hold.claimed:
                    raise ModelBusy(f"{job.model} is loading already: it can't be cancelled any more")
                job.cancelled = True
                self.router.cv.notify_all()
        return {"status": "cancelled", "model": job.model}

    def status(self) -> dict | None:
        """The reload under way, else the last one; None before the first."""
        job = self.job
        if job is None:
            return None
        out = {"model": job.model, "phase": job.phase, "settings": job.names, "restart": job.restart, "revision": job.revision,
               "since": int(job.since)}
        if job.phase == WAITING:
            with self.router.cv:
                hold = self.router.hold
                out["requests"] = self.router.inside[hold.svc] if hold is not None else 0
        return {**out, **{k: v for k, v in (("loaded", job.loaded), ("restored", job.restored), ("error", job.error)) if v is not None}}

    def _run(self, job: Reload, svc, change) -> None:
        router, hold, end = self.router, None, (DONE, None)
        try:
            settings = self._settings(change)
            hold = router.hold_model(svc, OWNER, REASON)
            self._exchange(job, hold, settings)
        except Cancelled as e:
            end = CANCELLED, str(e) or None
        except Exception as e:  # noqa: BLE001 - the reload ends with its reason; the model serves on
            end = FAILED, str(e) or type(e).__name__
        finally:
            if hold is not None:
                router.release(hold)
            self._end(job, *end)                        # last: the next one may start from here on

    def _end(self, job: Reload, phase: str, error: str | None) -> None:
        job.error, job.phase = error, phase
        if phase == DONE:
            what = "reloaded with" if job.loaded else "not loaded; its next load uses"
            print(f"[server] {job.model}: {what} the config file's {', '.join(job.names)}", flush=True)
        else:
            back = ("; the settings before run again" if job.loaded else "; the settings before are back, its next request loads them") \
                if job.restored else "; nothing changed" if job.restored is None else ""
            print(f"[server] {'warning' if phase == CANCELLED else 'error'}: {job.model} was not reloaded: "
                  f"{error or 'cancelled'}{back}", flush=True)

    def _settings(self, change) -> tuple:
        """The model's one of model_settings(), without the "engine" flags it does not have: its engine is asked."""
        editor = self.text.editor
        read = lambda refused=None: model_settings(raising_parser(), editor.cli, refused, change.text)[change.place]
        path = read()[0].model
        if not editor.engine_bin:
            return read()
        return read(lambda other, group: other == path and flag_refused(editor.engine_bin, path, group))

    def _exchange(self, job: Reload, hold, settings: tuple) -> None:
        router, old = self.router, hold.svc
        before = list(router.replicas_for(old)), [v for v in router.adapted if base_of(v) is old], router.registry.slots[job.index].file
        end = time.monotonic() + job.wait_s

        def check():
            if job.cancelled:
                raise Cancelled
            if time.monotonic() >= end and not router.drained(hold.svc):
                raise Cancelled(f"its replies did not end within {job.wait_s:g} s")
        job.phase = WAITING
        router.claim(hold, check)
        job.phase, replicas = LOADING, []
        try:
            replicas, adapted = self.build(old, settings)
            loads = old in router.active and any(r.loaded() for r in before[0])
            try:
                router.end_engines(old)
            except EngineStuck:
                job.restored = False
                raise
            self._put(hold, replicas, adapted, Path(settings[0].model).name if settings[0].model else before[2])
        except Exception:
            self.retire(replicas)
            raise
        finally:
            router.unclaim(hold)
        try:
            job.loaded = loads and self._load(hold.svc)
        except Exception as e:
            if router.stopping:
                self.retire(before[0])                  # the router ends only the services it has
                raise
            raise RuntimeError(self._restore(job, hold, before, replicas, e)) from e
        self.text.reloaded(job.index, settings, job.loaded)
        self.settled(replicas)
        self.retire(before[0])

    def _put(self, hold, replicas: list, adapted: list, file: str) -> None:
        """Exchange the claimed service for `replicas`, which go on with its figures."""
        new = replicas[0]
        new.take_over(hold.svc)
        for r in replicas[1:]:
            r.share_model_state(new)
            r.vram_reserve = new.vram_reserve
        self.router.replace(hold, new, replicas, adapted, file)

    def _load(self, svc) -> bool:
        """Load the held model; False for a server paused meanwhile, whose first request after that loads it."""
        try:
            turn = self.router.preload(svc)
        except (ServerPaused, GpuBusy):
            return False
        return self.router.wait(turn, None)

    def _restore(self, job: Reload, hold, before: tuple, failed: list, error: Exception) -> str:
        """Put the old services back and load them again; the words of the failure, and of a second one on the way back."""
        job.error, job.phase = str(error), RESTORING
        print(f"[server] error: {job.model} does not load with the config file's settings; the ones before are put back", flush=True)
        router, unused = self.router, before[0]
        try:
            router.claim(hold)
            try:
                router.end_engines(hold.svc)            # a replica that did load, or did not end
                self._put(hold, *before)
                unused = failed
            finally:
                router.unclaim(hold)
            job.loaded = self._load(hold.svc)
            job.restored = True
            return str(error)
        except Exception as e:  # noqa: BLE001 - both are told; the next request tries the load again
            job.restored = False
            return f"{error}; the settings before did not load again either: {e}"
        finally:
            self.retire(unused)
