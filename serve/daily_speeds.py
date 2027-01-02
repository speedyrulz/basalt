"""How fast a model's finished requests were, by day: a small summary kept beside its totals file.

One row holds the sums of one local day's comparable requests: the same build and setup (serve/bench_history.py), the same
class of prompt size, and alone or beside other requests. Times are the engine's own durations, so a moved clock changes no
speed, only the day a request counts on. Nothing of a request but its counts and times is kept. How much these figures move
from day to day by themselves has not been measured, so nothing here judges a difference.

Requests add numbers in memory; one thread of the server writes them every SAVE_S seconds, and the stop writes the rest. The
file is the sum of what every server on it wrote: each write reads it again under a lock and adds its own.

    python -m unittest serve.tests.test_daily_speeds -v
"""
from __future__ import annotations

import contextlib
import threading
import time
from datetime import date, timedelta
from pathlib import Path

from serve.bench_history import MAX_TOK_S, setup_hash
from serve.util.atomic_file import locked
from serve.util.history_file import as_lines, fields, flag, keep_damaged, number, read_lines, replace_file, text, warn_damaged

DAYS = 400                      # days with requests kept, the newest
DAY_ROWS = 24                   # rows kept of one day, the last ones used
SIZES = (0, 8192, 32768)        # a prompt's class: the largest of these it reaches, in tokens
SAVE_S = 600                    # a crash loses at most this much
LOCK_S = 2.0                    # the wait for another server's write
SPEEDS = ("decode", "prefill")
MAX_SUM = 1 << 53
ROUNDING = 1e-6                 # how far many added times may move an average past the slowest or fastest request


def local_day(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(at))


class Running:
    """The requests running now, of every model of this server, and which of them had another beside it at any time."""

    def __init__(self):
        self._lock = threading.Lock()
        self._beside: dict[int, bool] = {}

    def start(self, key: int) -> None:
        with self._lock:
            self._beside[key] = False
            if len(self._beside) > 1:
                self._beside = dict.fromkeys(self._beside, True)

    def beside(self, key: int) -> bool:
        with self._lock:
            return self._beside.get(key, False)

    def end(self, key: int) -> None:
        with self._lock:
            self._beside.pop(key, None)


# ---- rows: {(day, version, commit, setup, size, beside): {"decode": sums, "prefill": sums}}, the last one used at the end
def _sums(tokens: int, ms: float) -> dict:
    rate = tokens / ms * 1000
    return {"n": 1, "tokens": tokens, "ms": ms, "low": rate, "high": rate}


def _add(rows: dict, key: tuple, more: dict) -> None:
    """Add `more` to the row `key` and make it the last one used."""
    row = rows.pop(key, {})
    for name, b in more.items():
        a = row.get(name)
        row[name] = b if a is None else {**{k: a[k] + b[k] for k in ("n", "tokens", "ms")},
                                         "low": min(a["low"], b["low"]), "high": max(a["high"], b["high"])}
    rows[key] = row


def _prune(rows: dict) -> None:
    """Counted in days that have rows, not from today: a clock that is wrong for a while costs no history."""
    days: dict[str, list] = {}
    for key in rows:
        days.setdefault(key[0], []).append(key)
    for i, day in enumerate(sorted(days, reverse=True)):
        for key in days[day] if i >= DAYS else days[day][:-DAY_ROWS]:
            del rows[key]


def _stored(row) -> tuple[tuple, dict]:
    """A line of the file as (key, sums); ValueError for a damaged one."""
    row = fields(row, "a day", ("day", "build", "setup", "size", "beside", *SPEEDS), exact=False)
    day, build = row["day"], row["build"]
    if not isinstance(day, str) or not isinstance(row["setup"], str) or date.fromisoformat(day).isoformat() != day:
        raise ValueError("day and setup: texts, the day as YYYY-MM-DD")
    build = (None, None) if build is None else \
        tuple(text(v, "build") for v in fields(build, "build", ("version", "commit"), exact=False).values())
    if type(row["size"]) is not int or row["size"] not in SIZES:
        raise ValueError(f"size: one of {SIZES}")
    sums = {}
    for name in SPEEDS:
        if row[name] is not None:
            s = fields(row[name], name, ("n", "tokens", "ms", "low", "high"), exact=False)
            for k in s:
                whole = k in ("n", "tokens")
                number(s[k], f"{name}.{k}", 1 if whole else 0, MAX_TOK_S if k in ("low", "high") else MAX_SUM, whole)
            if not s["ms"]:
                raise ValueError(f"{name}.ms: a time above 0")
            if not s["low"] * (1 - ROUNDING) <= s["tokens"] / s["ms"] * 1000 <= s["high"] * (1 + ROUNDING):
                raise ValueError(f"{name}: an average from low to high")
            sums[name] = s
    if not sums:
        raise ValueError("a day without a speed")
    return (day, *build, text(row["setup"], "setup"), row["size"], flag(row["beside"], "beside")), sums


def _row(key: tuple, sums: dict) -> dict:
    day, version, commit, setup, size, beside = key
    return {"day": day, "build": None if version is None and commit is None else {"version": version, "commit": commit},
            "setup": setup, "size": size, "beside": beside, **{name: sums.get(name) for name in SPEEDS}}


def _shown(s: dict | None) -> dict | None:
    """The average over all tokens, and the slowest and the fastest single request."""
    return s and {"n": s["n"], "tok_s": round(s["tokens"] / s["ms"] * 1000, 1), "low": round(s["low"], 1), "high": round(s["high"], 1)}


@contextlib.contextmanager
def _file_lock(path: Path):
    """Hold the history for one read and write; it is replaced, so the lock is a file of its own. OSError after LOCK_S."""
    end = time.monotonic() + LOCK_S
    while True:
        try:
            f = locked(path.with_suffix(".lock"))
            break
        except OSError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.02)
    with f:
        yield


class DailySpeeds:
    """One model's days and their file. `facts()` gives the engine's build and the names of the model's cards, None for one
    that is not known now; it is asked by the write, as the names may take a while, until every card has one. Without a file,
    or while it cannot be read or written, what was counted lasts until the server stops and `saved` is False; the next write
    tries again with all of it."""

    def __init__(self, path: str | None = None, setup: list | None = None, facts=lambda: (None, []), running: Running | None = None):
        self.path, self.setup, self.facts = Path(path) if path else None, setup or [], facts
        self.running = running or Running()             # shared by the models of one server
        self.saved = self.path is not None
        self._lock = threading.Lock()                   # `_new`: held for an addition only
        self._new: dict[tuple, dict] = {}               # since the last write, by (day, VRAM reserve, size, beside)
        self._io = threading.Lock()                     # everything below, and the file
        self._unsaved: dict[tuple, dict] = {}           # rows the file does not have yet
        self._known = None                              # what facts() said
        self._warned = False

    def record(self, at: float, prompt: int, beside: bool, reserve: int | None, **speeds: tuple[int, float]) -> None:
        """Count a request that finished at `at`: `decode` and `prefill` as (tokens, ms), each only when big enough to say
        something. Adds numbers and returns; save_regularly() writes the file."""
        sums = {name: _sums(*s) for name, s in speeds.items() if s[1] > 0 and s[0] / s[1] * 1000 <= MAX_TOK_S}
        if not sums:
            return
        key = (local_day(at), reserve, max(s for s in SIZES if s <= prompt), beside)
        with self._lock:
            _add(self._new, key, sums)

    def change(self, setup: list, facts) -> None:
        """The model runs with other settings from here on; what was counted before stays with the ones it ran with."""
        with self._io:
            self._gather()
            self.setup, self.facts, self._known = setup, facts, None

    def waiting(self) -> bool:
        """Whether something was counted that the file does not have."""
        return bool(self._new or self._unsaved)

    def _hash(self, reserve: int | None) -> str:
        return setup_hash(self.setup, self._known[1], reserve)

    def _gather(self) -> None:
        """Move what was counted since the last write to the unsaved rows. Call with `_io` held."""
        if self._known is None or None in self._known[1]:
            self._known = self.facts()
        with self._lock:
            new, self._new = self._new, {}
        build = self._known[0] or {}
        for (day, reserve, size, beside), sums in new.items():
            _add(self._unsaved, (day, build.get("version"), build.get("commit"), self._hash(reserve), size, beside), sums)
        _prune(self._unsaved)

    def _with_unsaved(self, lines: list) -> dict:
        """The file's `lines` as rows, with the unsaved ones added. Call with `_io` held."""
        rows: dict[tuple, dict] = {}
        for key, sums in [*lines, *self._unsaved.items()]:
            _add(rows, key, sums)
        _prune(rows)
        return rows

    def _write(self) -> dict:
        """Add the unsaved rows to the file, which has them from then on; all its rows. Call with `_io` held."""
        with _file_lock(self.path):
            lines, raw, bad = read_lines(self.path, _stored)
            rows = self._with_unsaved(lines)
            if bad:
                kept = keep_damaged(self.path, raw)
            if bad or self._unsaved:
                replace_file(self.path, as_lines(_row(*r) for r in rows.items()))
        if bad:
            warn_damaged(self.path, bad, kept)
        self._unsaved = {}
        return rows

    def _readable(self) -> list:
        """The file's good lines without its lock, which a file that is only ever replaced does not need; none when it
        cannot be read."""
        try:
            return read_lines(self.path, _stored)[0]
        except OSError:
            return []

    def save(self) -> dict:
        """Add what was counted to the file; all rows, also while it cannot be written."""
        with self._io:
            self._gather()
            if self.path is None:
                return dict(self._unsaved)
            try:
                rows = self._write()
                self.saved, self._warned = True, False
                return rows
            except OSError as e:
                self.saved = False
                if not self._warned:
                    self._warned = True
                    print(f"[server] warning: could not save the daily speeds to {self.path}: {e}", flush=True)
                return self._with_unsaved(self._readable())

    def view(self, reserve: int | None) -> dict:
        """What the page shows, the newest day first. `setup`: today's, to tell the rows of other settings. A day after
        tomorrow comes from a clock that was wrong."""
        rows, last = self.save(), (date.today() + timedelta(days=1)).isoformat()
        out = [{**r, **{name: _shown(r[name]) for name in SPEEDS}} for r in (_row(*i) for i in reversed(rows.items())) if r["day"] <= last]
        return {"saved": self.saved, "setup": self._hash(reserve), "days": sorted(out, key=lambda r: r["day"], reverse=True)}


def save_regularly(models: list[DailySpeeds], stop: threading.Event) -> None:
    """The server's writing thread, until `stop`: a request only ever adds to memory and starts nothing."""
    while not stop.wait(SAVE_S):
        for m in models:
            if m.waiting():
                try:
                    m.save()
                except Exception as e:                  # the next models and the next time go on
                    print(f"[server] warning: daily speeds: {type(e).__name__}: {e}", flush=True)
