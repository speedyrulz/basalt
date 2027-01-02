"""The files that keep a model's figures beside its totals file: one JSON object a line, written whole and replaced at once.

A line that does not read is left out, and the file as it was is kept aside before it is written over. What a field may hold
is checked here as well: known types only, else ValueError.

    python -m unittest serve.tests.test_bench_history serve.tests.test_daily_speeds -v
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from serve.util.atomic_file import create_temp_file

TEXT_MAX = 200                  # characters of a stored name
LIST_MAX = 64


def history_path(totals_path: str | None, kind: str) -> str | None:
    """The file of one kind beside a model's totals file ('c.totals.json' -> 'c.totals.bench.jsonl', another name whole:
    'run.a' -> 'run.a.bench.jsonl'); None where none is kept."""
    return totals_path.removesuffix(".json") + f".{kind}.jsonl" if totals_path else None


def number(value, what: str, low, high, whole=False):
    if type(value) is not int and (whole or type(value) is not float) or not low <= value <= high:
        raise ValueError(f"{what}: a {'whole ' if whole else ''}number from {low} to {high}")
    return value


def text(value, what: str) -> str | None:
    if value is not None and not (isinstance(value, str) and len(value) <= TEXT_MAX):
        raise ValueError(f"{what}: a text of at most {TEXT_MAX} characters, or null")
    return value


def flag(value, what: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{what}: true or false")
    return value


def listing(value, what: str) -> list:
    if not isinstance(value, list) or len(value) > LIST_MAX:
        raise ValueError(f"{what}: a list of at most {LIST_MAX}")
    return value


def fields(value, what: str, keys, exact: bool) -> dict:
    if not isinstance(value, dict) or not set(keys) <= set(value) or exact and len(value) > len(keys):
        raise ValueError(f"{what}: an object with {', '.join(keys)}")
    return {k: value[k] for k in keys}


def read_lines(path: Path, parse) -> tuple[list, bytes, int]:
    """The file's rows as `parse` returns them (ValueError: a damaged line), its bytes and how many lines were damaged.
    OSError when it cannot be read; no file has no rows."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return [], b"", 0
    rows, bad = [], 0
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            rows.append(parse(json.loads(line)))
        except (ValueError, RecursionError):
            bad += 1
    return rows, raw, bad


def as_lines(rows) -> bytes:
    return "".join(json.dumps(r) + "\n" for r in rows).encode()


def keep_damaged(path: Path, raw: bytes) -> Path:
    """Keep the damaged file's bytes as '<name>.bad.jsonl', or '.bad2.jsonl' and on beside an earlier damage's copy."""
    kept, n = path.with_suffix(".bad.jsonl"), 1
    while kept.exists() and kept.read_bytes() != raw:
        n += 1
        kept = path.with_suffix(f".bad{n}.jsonl")
    replace_file(kept, raw)
    return kept


def warn_damaged(path: Path, bad: int, kept: Path) -> None:
    print(f"[server] warning: {path}: {bad} damaged line{'s' if bad > 1 else ''} left out, the file before is {kept}", flush=True)


def replace_file(path: Path, data: bytes) -> None:
    fd, tmp = create_temp_file(path.parent, prefix=".basalt-history-")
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
