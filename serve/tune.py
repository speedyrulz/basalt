"""The console's auto-tune (POST /api/tune): basalt-bench runs a few drafting settings of one configured model, and the fastest is
suggested as a change to the config file. Nothing is written here: the config editor's Save does that, and its Reload applies it.

Every run is a fresh engine with the words of a real start (serve/fit.py's way to them), so the whole server is held from the first
run to the end (RouterHold.hold_server) and what was loaded is ended for it. The run is a thread of its own: a page that closes ends
nothing, Stop does. However it ends, the benchmark with its engine is gone first (lifeline.end_tree), then the models that were
loaded are loaded again, then the hold goes. A server paused before is refused, and one paused meanwhile stays paused.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from serve.config import bench_words, engine_groups
from serve.engine import lifeline
from serve.engine.errors import EngineDied, EngineStuck, ModelBusy
from serve.engine.flags import flag_value
from serve.engine.modelfile import ModelFile
from serve.fit import LIMIT_S, Fit
from serve.start_models import plan_words
from serve.tune_pick import CANDIDATES, MARGINS, candidates, compare, gain, leader, mixed, order

OWNER, REASON = "an auto-tune", "it measures drafting settings, which takes 5 to 10 minutes and longer for a big model"
RUN_S, TOTAL_S = 900, 3600              # what one run with its load, and all of them, may take
POLL_S = 0.25                           # how soon a run ends after Stop or with the server
EXPERTS = {"vram": "expert_slots", "ssd": "spill_experts"}      # where the engine put a model's experts: its words for the counts
STARTING, MEASURING, RESTORING = "starting", "measuring", "restoring"
DONE, FAILED, STOPPED = "done", "failed", "stopped"
# what would write over the server's own files: the learned experts, the conversations on disk, its traces and dumps
WRITES = ("--expert-profile-save", "--expert-profile-save-every", "--conversation-cache-dir", "--conversation-cache-disk-mib",
          "--conversation-cache-disk-min-tokens", "--conversation-cache-disk-queue-mib", "--trace-ring", "--trace-dir",
          "--trace-gap-ms", "--draft-log", "--dump-residual", "--dump-routing", "--dump-mixed", "--dump-final-r", "--ppl-out",
          "--diag-dump", "--diag-gpu-trace", "--diag-logits")


class Stopped(Exception):
    """The person stopped it."""


class Tune:
    def __init__(self, model: str, cmd: list[str], now: dict, tried: list[tuple], entry: list[str] | None):
        self.model, self.cmd, self.now, self.tried = model, cmd, now, tried
        self.entry = entry                              # what the config gave the model, to tell a later change of it
        self.phase, self.error, self.restore_error, self.verdict = STARTING, None, None, None
        self.since, self.running_now, self.power = time.time(), None, []
        self.lossy: list = []                           # the present settings' flags that change the output: every run has the same
        self.compared = False                           # whether a setting other than the present one ran twice
        self.mixed: list[dict] = []                     # without a verdict: the settings that won on one test and lost on another
        self.runs: list[dict] = []                      # in the order they ran; a failed one has an "error" and no rates
        self.total = len(order(tried)) + 2
        self.stop = threading.Event()

    @property
    def running(self) -> bool:
        return self.phase in (STARTING, MEASURING, RESTORING)

    def rates(self, setting) -> list[dict]:
        return [r for r in self.runs if (r["key"], r["value"]) == (setting or (None, None)) and "error" not in r]

    def left_s(self) -> int | None:
        """About how long the other runs take, once one has ended."""
        return round(sum(r["seconds"] for r in self.runs) / len(self.runs) * (self.total - len(self.runs))) if self.runs else None


class Tuner:
    def __init__(self, router, fit: Fit):
        self.router, self.fit = router, fit
        self.lock = threading.Lock()                    # guards `job`
        self.job: Tune | None = None                    # the one under way, else the last one
        self.thread: threading.Thread | None = None

    def answer(self, req: dict) -> dict:
        """{} tells the models that can be tuned and how the run goes, {"model": NAME} starts one, {"stop": true} ends it."""
        if req == {}:
            try:
                return {"models": self.fit._listed()[1], "job": self.status(changed=True)}
            except ValueError as e:                     # a config file with an error hides no run, nor its Stop
                return {"models": [], "error": str(e), "job": self.status()}
        if set(req) == {"model"}:
            return self.start(req)
        if set(req) == {"stop"} and req["stop"] is True:
            return self.stop()
        raise ValueError('send {"model": NAME}, {"stop": true} or an empty JSON object')

    def start(self, req: dict) -> dict:
        with self.lock:
            if self.job is not None and self.job.running:
                raise ModelBusy(f"{self.job.model} is being tuned already")
            hold = self.fit._hold(OWNER, REASON)        # before the engine is asked about the flags
            try:
                job = self._job(req)
            except BaseException:
                self.router.release(hold)
                raise
            self.job = job
            self.thread = threading.Thread(target=self._run, args=(job, hold), daemon=True, name="tune")
            try:
                self.thread.start()
            except RuntimeError:                        # no thread to end it
                self.router.release(hold)
                job.phase, job.error = FAILED, "no thread could be started"
                raise EngineDied(job.error) from None
        return {"job": self.status()}

    def stop(self) -> dict:
        job = self.job
        if job is None or not job.running:
            raise ModelBusy("nothing is being tuned")
        job.stop.set()
        return {"job": self.status()}

    def close(self) -> None:
        """The server is stopping (Router.stop came before): the run ends by itself, wait for it."""
        if self.thread is not None:
            self.thread.join(timeout=60)

    def status(self, changed: bool = False) -> dict | None:
        """The job for the page; with `changed` also whether the model's entry is no longer the one that was measured."""
        job = self.job
        if job is None:
            return None
        return {**({"changed": self._entry(job.model) != job.entry} if changed else {}),
                "model": job.model, "phase": job.phase, "since": int(job.since), "total": job.total, "current": job.running_now,
                "left_s": job.left_s() if job.phase == MEASURING else None, "stopping": job.stop.is_set() and job.running,
                "now": job.now, "power": job.power, "runs": list(job.runs), "verdict": job.verdict,
                "compared": job.compared, "mixed": job.mixed, "error": job.error, "restore_error": job.restore_error}

    def _entry(self, name: str) -> list[str] | None:
        """What the config and the command line give the model `name`, as the benchmark takes it; None when there is no such entry."""
        text, names, _ = self.fit._listed()
        if name not in names:
            return None
        a, _, file, cli = self.fit._settings(text)[names.index(name)]
        return bench_words(a, plan_words(a, file + cli))

    def _job(self, req: dict) -> Tune:
        """The checked run: its benchmark command and the settings it tries."""
        end, gone = time.monotonic() + LIMIT_S, threading.Event()
        _, a, words = self.fit._start(req, lambda cmd, **kw: self.fit._run(cmd, gone, end, **kw))
        bench = Path(a.engine_bin).resolve()
        bench = bench.with_name("basalt-bench" + bench.suffix)
        if not bench.is_file():
            raise ValueError(f"{bench.name} is not beside the engine: the benchmark comes with every release and every full build")
        now = {key: flag_value(words, f"--{key}") for key in CANDIDATES}
        cli = self.fit._settings(self.fit._listed()[0])[0][3]
        fixed = [key for key in CANDIDATES if flag_value(cli, f"--{key}") is not None]
        meta = json.loads(ModelFile(a.model).read("meta"))
        tried = candidates((meta.get("gguf_kv") or {}).get("general.architecture"), now, fixed)
        if not tried:
            raise ValueError("there is nothing to try: the command line sets " + " and ".join(fixed) if fixed else
                             "there is nothing to try: this model has no drafting settings")
        saved = flag_value(words, "--expert-profile-save")
        kept = [w for g in engine_groups(plan_words(a, words)) if g[0] not in ("--serve", *WRITES) for w in g]
        if saved and "--expert-profile" not in kept and Path(saved).is_file():      # a start places the experts by it
            kept += ["--expert-profile", saved]
        where = bench_words(a, [])                      # what follows "--" is the engine's, also where basalt-bench has an option of the name
        cmd = [str(bench), *where, "--engine", str(Path(a.engine_bin).resolve()), "-t", ",".join(MARGINS), "-o", "json", "--seed", "1",
               "--no-windows", "--", *bench_words(a, kept)[len(where):]]
        return Tune(req["model"], cmd, now, tried, self._entry(req["model"]))

    def _run(self, job: Tune, hold) -> None:
        print(f"[server] auto-tune of {job.model}: {len(job.tried)} drafting settings, {job.total} runs at most", flush=True)
        end, error = DONE, None
        try:
            self.router.end_server(hold)
            job.phase = MEASURING
            self._measure(job, hold)
        except Stopped:
            end = STOPPED
        except Exception as e:  # noqa: BLE001 - the run ends with its reason; the server goes on
            end, error = FAILED, str(e) or type(e).__name__
        finally:
            job.running_now, job.phase, job.error = None, RESTORING, error
            try:
                if not self.router.stopping:
                    self.router.load_ended(hold)
            except Exception as e:  # noqa: BLE001 - told; the next request tries the load again
                job.restore_error = str(e) or type(e).__name__
            finally:
                self.router.release(hold)
                job.phase = end                         # last: the next one may start from here on
        found = job.verdict and f"{job.verdict['key']} {job.verdict['value']} is faster on this machine"
        print(f"[server] auto-tune of {job.model}: {error or (found or 'nothing was faster' if end == DONE else end)}"
              + (f"; loading what was loaded before failed: {job.restore_error}" if job.restore_error else ""), flush=True)

    def _measure(self, job: Tune, hold) -> None:
        limit = time.monotonic() + TOTAL_S
        with tempfile.TemporaryDirectory(prefix="basalt-tune-", ignore_cleanup_errors=True) as scratch:
            env = {**os.environ, **{name: scratch for name in ("TMPDIR", "TMP", "TEMP")}}     # a killed benchmark's files go with it
            for setting in order(job.tried):
                if any((r["key"], r["value"]) == setting and "error" in r for r in job.runs):
                    job.total -= 1                      # it failed once: no second try
                    continue
                self._one(job, hold, setting, env, limit)
            tried = {s: job.rates(s) for s in job.tried if len(job.rates(s)) == 2}
            job.compared = bool(tried)
            best = leader(job.rates(None), tried)
            if best is None:
                job.total = len(job.runs)
            else:
                for setting in (best, None):            # a third run of both decides
                    self._one(job, hold, setting, env, limit)
        changes = {s: compare(job.rates(None), job.rates(s)) for s in tried}
        if best is not None and len(job.rates(best)) == 3 and gain(changes[best]):
            job.verdict = {"key": best[0], "value": best[1], "changes": changes[best]}
        else:
            job.mixed = [{"key": s[0], "value": s[1], "changes": c} for s, c in changes.items() if mixed(c)]

    def _one(self, job: Tune, hold, setting, env: dict, limit: float) -> None:
        """One run of basalt-bench with `setting` (None: the present settings), which have to work; another setting that fails is noted."""
        key, value = setting or (None, None)
        if job.runs and job.left_s() > limit - time.monotonic():        # else the server would be held for nothing
            raise RuntimeError(f"its {job.total} runs would take longer than the hour they may: one takes about "
                               f"{sum(r['seconds'] for r in job.runs) / len(job.runs) / 60:.0f} minutes")
        job.running_now = {"key": key, "value": value}
        row, began = {"key": key, "value": value}, time.monotonic()
        try:
            got = self._bench(job, [*job.cmd, *([f"--{key}", str(value)] if key else [])], env, min(limit, began + RUN_S))
        except ValueError as e:
            if setting is None:
                raise
            row["error"] = str(e)
        else:
            if setting is None:
                job.lossy = got["lossy"]
            row.update(got["rates"] if got["lossy"] == job.lossy else {"error": "it changes the model's output, so its speed does not compare"})
            row["experts"] = got["experts"]
            if got["power"] and got["power"] not in job.power:
                job.power.append(got["power"])
        row["seconds"] = round(time.monotonic() - began, 1)
        job.runs.append(row)
        left = max(1, round(job.left_s() / 60))
        with self.router.cv:
            hold.reason = f"it measures drafting settings, about {left} more minute{'s' if left > 1 else ''}"

    def _bench(self, job: Tune, cmd: list[str], env: dict, limit: float) -> dict:
        """{"rates", "experts", "power", "lossy"} of a run; ValueError with the benchmark's reason when it fails."""
        proc = lifeline.popen_tree(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env)
        try:
            while True:
                if self.router.stopping:
                    raise EngineDied("the server is stopping")
                if job.stop.is_set():
                    raise Stopped
                if time.monotonic() >= limit:
                    raise RuntimeError("the time limit ran out: a run may take 15 minutes, all of them an hour")
                try:
                    out, err = proc.communicate(timeout=POLL_S)
                    break
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if not lifeline.end_tree(proc):
                raise EngineStuck("the benchmark's engine did not end")
        try:
            report = json.loads(out)
            rates = {test: next(float(r["tok_s"]) for r in report["results"] if r["test"] == f"tg {test}") for test in MARGINS}
        except (ValueError, KeyError, TypeError, StopIteration):
            rates = {}
        if proc.returncode != 0 or not rates or min(rates.values()) <= 0:
            lines = [ln.strip() for ln in err.splitlines() if ln.strip()]
            why = next((ln.split("error: ", 1)[1] for ln in reversed(lines) if "error: " in ln), lines[-1] if lines else "")
            why = why.partition(" (engine log: ")[0]    # the log goes with this run's folder
            raise ValueError(why or f"basalt-bench ended with exit code {proc.returncode} and no result")
        info = report.get("engine_info") or {}
        experts = {place: int(info[word]) for place, word in EXPERTS.items() if word in info}
        return {"rates": rates, "experts": experts, "power": report.get("power_limit"), "lossy": report.get("lossy")}
