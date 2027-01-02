"""The console's benchmark runs, kept beside the model's totals file, and how the newest compares with an earlier build.

The page sends a finished run's figures; the server adds the time, the build, the setup and what else it knows, and
compares. Only runs of one setup are compared: the setup is a hash of the model file, the cards, the settings as the
person wrote them and a VRAM reserve set since the start, never of what the server or the engine derives from those, which
an update may change. One run is a single pass and noisy, so a comparison states a difference and no cause.

    python -m unittest serve.tests.test_bench_history -v
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from pathlib import Path

from serve.config import engine_groups
from serve.engine.vision_env import gpu_text
from serve.util.atomic_file import create_temp_file

KEEP = 200                      # runs kept for each model, the newest
DECODE = ("conv", "struct", "prose")
ROWS = (*DECODE, "prefill")
MAX_TOK_S = 1_000_000           # no machine is this fast: a figure above it is a mistake
MAX_TOKENS = 1_000_000_000
MAX_TOOK_S = 86_400
TEXT_MAX = 200                  # characters of a stored name
CARDS_MAX = 64
EDGE_S = 0.5                    # a request that ended this close to the run's start ran before it


def bench_path_of(totals_path: str | None) -> str | None:
    """The runs' file beside a model's totals file ('c.totals.json' -> 'c.totals.bench.jsonl', another name whole: 'run.a' ->
    'run.a.bench.jsonl'); None where none is kept."""
    return totals_path.removesuffix(".json") + ".bench.jsonl" if totals_path else None


def setup_of(a, words: list[str]) -> list:
    """What one model was asked to run as: its file, the engine `words` as written (the config file's, then the command
    line's) and the server options that change its speed. Flags in another order are the same setup; of a flag given
    twice the order counts, as the engine takes the later one."""
    size = 0
    if a.model:
        try:
            size = os.stat(a.model).st_size
        except OSError:
            pass
    return [Path(a.model).name if a.model else "", size, sorted(engine_groups(words), key=lambda g: g[0]),
            gpu_text(a.gpu), gpu_text(a.gpu_mode), gpu_text(a.gpu_share), a.vision, a.max_running_cards, a.more_samplers,
            sorted(a.sampling_launch.items())]


def setup_hash(setup: list, cards: list[str], reserve_mib: int | None) -> str:
    """`reserve_mib`: the VRAM reserve POST /v1/vram set, which resizes the expert cache; None while the start's applies."""
    return hashlib.sha256(json.dumps([setup, cards, reserve_mib]).encode()).hexdigest()[:16]


# ---- one run's fields, from the page or from the file: known types only, else ValueError. The page's names must match too
# (`exact`); in the file a name this build does not know is left out, so a run a later build stored still reads
def _number(value, what: str, low, high, whole=False):
    if type(value) is not int and (whole or type(value) is not float) or not low <= value <= high:
        raise ValueError(f"{what}: a {'whole ' if whole else ''}number from {low} to {high}")
    return value


def _text(value, what: str) -> str | None:
    if value is not None and not (isinstance(value, str) and len(value) <= TEXT_MAX):
        raise ValueError(f"{what}: a text of at most {TEXT_MAX} characters, or null")
    return value


def _flag(value, what: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{what}: true or false")
    return value


def _list(value, what: str) -> list:
    if not isinstance(value, list) or len(value) > CARDS_MAX:
        raise ValueError(f"{what}: a list of at most {CARDS_MAX}")
    return value


def _object(value, what: str, keys, exact: bool) -> dict:
    if not isinstance(value, dict) or not set(keys) <= set(value) or exact and len(value) > len(keys):
        raise ValueError(f"{what}: an object with {', '.join(keys)}")
    return {k: value[k] for k in keys}


def _row(name: str, row, exact: bool) -> dict:
    what = f"rows.{name}"
    row = _object(row, what, ("tps", "n", "est") if name == "prefill" else ("tps", "n", "acc", "len", "est"), exact)
    out = {"tps": _number(row["tps"], f"{what}.tps", 0, MAX_TOK_S), "n": _number(row["n"], f"{what}.n", 1, MAX_TOKENS, True),
           "est": _flag(row["est"], f"{what}.est")}
    if not out["tps"]:
        raise ValueError(f"{what}.tps: a rate above 0")
    if name != "prefill":                       # the drafter's acceptance and tokens per pass, null without one
        out["acc"] = None if row["acc"] is None else _number(row["acc"], f"{what}.acc", 0, 100)
        out["len"] = None if row["len"] is None else _number(row["len"], f"{what}.len", 1, MAX_TOKENS)
    return out


def measured(req: dict, exact: bool = True) -> dict:
    """What the page measured, from the body of its POST (`model` aside)."""
    req = _object({k: v for k, v in req.items() if k != "model"}, "a benchmark result", ("rev", "took_s", "rows"), exact)
    rows = _object(req["rows"], "rows", ROWS, exact)
    return {"rev": _number(req["rev"], "rev", 1, MAX_TOKENS, True), "took_s": _number(req["took_s"], "took_s", 0, MAX_TOOK_S),
            "rows": {name: _row(name, rows[name], exact) for name in ROWS}}


STORED = ("at", "build", "setup", "shared", "facts", "rev", "took_s", "rows")
FACTS = ("cards", "power_limits", "driver", "kv", "slots", "context")


def stored(run) -> dict:
    """A run as the file keeps it."""
    run = _object(run, "a run", STORED, exact=False)
    facts, build = _object(run["facts"], "facts", FACTS, exact=False), run["build"]
    if build is not None:
        build = {k: _text(v, f"build.{k}") for k, v in _object(build, "build", ("version", "commit"), exact=False).items()}
    if not isinstance(run["setup"], str):
        raise ValueError("setup: a text")
    return {"at": _number(run["at"], "at", 0, 1 << 40, True), "build": build, "setup": _text(run["setup"], "setup"),
            "shared": _flag(run["shared"], "shared"),
            "facts": {"cards": [_text(c, "cards") for c in _list(facts["cards"], "cards")],
                      "power_limits": [None if p is None else _number(p, "power_limits", 0, 1e6)
                                       for p in _list(facts["power_limits"], "power_limits")],
                      "driver": _text(facts["driver"], "driver"), "kv": _text(facts["kv"], "kv"),
                      **{k: None if facts[k] is None else _number(facts[k], k, 0, MAX_TOKENS, True) for k in ("slots", "context")}},
            **measured({k: run[k] for k in ("rev", "took_s", "rows")}, exact=False)}


# ---- the comparison
def clean(run: dict) -> bool:
    """A run whose figures can be compared: the engine timed every row and the server did nothing else meanwhile."""
    return not run["shared"] and not any(r["est"] for r in run["rows"].values())


def _percent(new: float, old: float) -> float:
    return round(100 * (new / old - 1), 1)


def compare(runs: list[dict]) -> dict | None:
    """The newest run against the last clean run of another build with the same setup and the same prompts; None with no
    runs. `status` is "compared", with the differences in percent (`decode` is the geometric mean of its three rows), or
    why there is none: "shared", "estimated" and "unknown_build" are the newest run's own; "first" finds no other build;
    "setup" and "prompts" name the last one, whose settings or prompts were others."""
    if not runs:
        return None
    new = runs[-1]
    if not clean(new):
        return {"status": "shared" if new["shared"] else "estimated"}
    if new["build"] is None:
        return {"status": "unknown_build"}
    earlier = [r for r in reversed(runs[:-1]) if clean(r) and r["build"] not in (None, new["build"])]
    if not earlier:
        return {"status": "first"}
    same = [r for r in earlier if r["setup"] == new["setup"]]
    old = next((r for r in same if r["rev"] == new["rev"]), None)
    if old is None:
        old = (same or earlier)[0]
        return {"status": "prompts" if same else "setup", "build": old["build"], "at": old["at"]}
    ratio = {name: (new["rows"][name]["tps"], old["rows"][name]["tps"]) for name in ROWS}
    return {"status": "compared", "build": old["build"], "at": old["at"],
            "decode": _percent(math.prod(ratio[n][0] / ratio[n][1] for n in DECODE) ** (1 / len(DECODE)), 1),
            "prefill": _percent(*ratio["prefill"]), "rows": {n: _percent(*r) for n, r in ratio.items()},
            # outside the setup, and worth reading beside the figures where both runs know them
            **_changed("power_limits", old, new), **_changed("driver", old, new)}


def _changed(fact: str, old: dict, new: dict) -> dict:
    """{fact: [old, new]} of a fact both runs know and which differs, else {}."""
    pair = [old["facts"][fact], new["facts"][fact]]
    known = all(v and (isinstance(v, str) or None not in v) for v in pair)
    return {fact: pair} if known and pair[0] != pair[1] else {}


# ---- what the server knows of a run that has just ended
def others_ran(router, took_s: float) -> bool:
    """Whether any model of this server ran a request beside the benchmark's own in the last `took_s` seconds."""
    for r in router.engines:
        with r.status_lock:
            if r._running():
                return True
    start, seen = time.time() - took_s + EDGE_S, 0
    for s in router.services:
        with s.status_lock:
            seen += sum(h["time"] + h["duration_s"] > start for h in s.history)
    return seen > len(ROWS)


def facts_of(router, svc) -> dict:
    """The run's readable facts: the cards with their power limits and driver, and the KV type, slots and context."""
    sampler = getattr(svc, "telemetry", None)
    now, static = sampler.current() if sampler is not None else ({}, {})
    used, card = router.cards(svc), getattr(svc, "card", None) or {}
    limits = {g["index"]: g.get("power_limit") for g in now.get("gpus") or []}
    cards = [g for g in static.get("gpus") or [] if g["index"] in used]
    return {"cards": [str(g["name"] or "GPU") for g in cards], "power_limits": [limits.get(g["index"]) for g in cards],
            "driver": static.get("driver"), "kv": card.get("kv"), "slots": card.get("slots"),
            "context": svc.engine.max_context or None}


class BenchHistory:
    """One model's runs, oldest first, and their file: a JSON object a line, written whole and replaced at once.

    A line that does not read as a run is left out; the file as it was is then kept as '<name>.bad.jsonl', or '.bad2.jsonl'
    and on beside earlier ones. A file that cannot be read is never written over. Without a file, or while it cannot be
    written, the runs last until the server stops, and `saved` is False."""

    def __init__(self, path: str | None = None, setup: list | None = None):
        self.path, self.setup = Path(path) if path else None, setup or []
        self.saved = self.path is not None
        self._runs: list[dict] = []
        self._lock = threading.Lock()
        self._warned = False
        if self.path is not None:
            self._load()

    def _load(self) -> None:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return
        except OSError as e:
            return self._give_up(e)
        bad = 0
        for line in raw.split(b"\n"):
            if not line.strip():
                continue
            try:
                self._runs.append(stored(json.loads(line)))
            except (ValueError, RecursionError):
                bad += 1
        del self._runs[:-KEEP]
        if not bad:
            return
        try:
            kept, n = self.path.with_suffix(".bad.jsonl"), 1
            while kept.exists() and kept.read_bytes() != raw:       # an earlier damage keeps its copy
                n += 1
                kept = self.path.with_suffix(f".bad{n}.jsonl")
            self._replace(kept, raw)
            self._replace(self.path, self._text())
        except OSError as e:
            return self._give_up(e)
        print(f"[server] warning: {self.path}: {bad} damaged line{'s' if bad > 1 else ''} left out, "
              f"the file before is {kept}", flush=True)

    def _give_up(self, e: OSError) -> None:
        """Leave the file as it is for as long as this server runs."""
        print(f"[server] warning: the benchmark history {self.path} is left alone, new runs are not saved: "
              f"{e.strerror or e}", flush=True)
        self.path, self.saved = None, False

    def _text(self) -> bytes:
        return "".join(json.dumps(r) + "\n" for r in self._runs).encode()

    @staticmethod
    def _replace(path: Path, data: bytes) -> None:
        fd, tmp = create_temp_file(path.parent, prefix=".basalt-bench-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def add(self, run: dict) -> dict:
        """Keep a run and write the file; what the page shows of it (view). A file that cannot be written warns once and
        is tried again with the next run, which writes this one too."""
        with self._lock:
            self._runs.append(stored(run))
            del self._runs[:-KEEP]
            if self.path is not None:
                try:
                    self._replace(self.path, self._text())
                    self.saved, self._warned = True, False
                except OSError as e:
                    self.saved = False
                    if not self._warned:
                        self._warned = True
                        print(f"[server] warning: could not write the benchmark history {self.path}: {e}", flush=True)
        return self.view()

    def view(self) -> dict:
        """The runs, newest first, and how the newest compares."""
        with self._lock:
            return {"saved": self.saved, "compare": compare(self._runs), "runs": self._runs[::-1]}
