"""Persistent token counts and pricing for the basalt server.

The counts the /metrics endpoint returns (requests, prompt tokens, output tokens, etc.) live only in
the process, so a restart loses them. This module keeps them in a small JSON file next to the config,
read when the server starts and written when a request ends. Pricing turns those counts into a dollar
figure: what an API would have charged for the same work.

    python -m unittest serve.tests.test_totals_paths serve.tests.test_totals_uptime -v
"""
from __future__ import annotations
import json
import math
import time
from pathlib import Path

from serve.util.atomic_file import write_file

TOTALS_KEYS = ("requests", "prompt", "reused", "written", "prompt_ms", "decode_ms")


def new_totals() -> dict:
    """The sums of a model's finished requests, or of one API key's on it, before the first."""
    return {"prompt": 0, "reused": 0, "written": 0, "prompt_ms": 0.0, "decode_ms": 0.0}


def new_key_totals() -> dict:
    """What one named API key used of a model, before its first request. `last`: when its latest one ended, 0 before."""
    return {"requests": 0, **new_totals(), "last": 0}


def key_totals_saved(saved: dict) -> dict[str, dict]:
    """The counts per named API key of a saved file, under each key's id; what is not a finite number counts as none."""
    rows, out = saved.get("keys"), {}
    for key, row in rows.items() if isinstance(rows, dict) else ():
        if isinstance(row, dict):
            out[key] = totals_add_saved(new_key_totals(), {k: v for k, v in row.items() if k in TOTALS_KEYS})
            out[key]["last"] = int(row["last"]) if _finite_number(row.get("last")) else 0
    return out


def totals_path_of(given: str, config: str | None) -> str | None:
    """Where the lifetime counters live: --totals-file, else '<config>.totals.json' next to the config.
    'none' or 'off' disables persistence. No config and no --totals-file: nowhere to keep them."""
    if given and given.lower() in ("none", "off"):
        return None
    if given:
        return given
    if not config:
        return None
    return str(Path(config).with_suffix("")) + ".totals.json"


def totals_path_for_model(path: str, model: str) -> str:
    """With several models each keeps its own file: the model's name lowercased, with only ASCII letters, digits and dots kept
    ('Qwen 3.8 FN' -> '<config>.totals.qwen3.8fn.json'). A name with no ASCII letter or digit keeps the letters and digits
    it has. ValueError for a name with none."""
    slug = "".join(c for c in model.lower() if c.isascii() and (c.isalnum() or c == "."))
    if not slug.strip("."):
        slug = "".join(c for c in model.lower() if c.isalnum())
    if not slug:
        raise ValueError(f"model name {model!r} has no letters or digits to name its totals file")
    return str(Path(path).with_suffix("")) + f".{slug}.json"


def totals_load_file(path: str | Path) -> dict:
    """Read a saved totals file. A missing or broken file is a first start: returns {}.
    A file whose top-level value is not a dict (a list, string, number, etc.) is treated the same way."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def _finite_number(v) -> bool:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def totals_add_saved(totals: dict, saved: dict) -> dict:
    """Add a saved file's counts into the live totals dict. Only finite numbers are added; a file another
    version wrote or a hand-edit cannot spoil a start. The 'since' timestamp moves back to the
    saved one so the printed window covers every start the file remembers."""
    for key in TOTALS_KEYS:
        v = saved.get(key)
        if _finite_number(v):
            totals[key] = totals.get(key, 0) + v
    since = saved.get("since")
    if _finite_number(since) and since < totals.get("since", float("inf")):
        totals["since"] = since
    return totals


def totals_write_file(path: str | Path, totals: dict, key_totals: dict[str, dict] | None = None) -> None:
    """Write the totals, and the counts per named API key if there are any, to a file atomically."""
    data = {"since": totals.get("since", time.time())}
    for key in TOTALS_KEYS:
        data[key] = totals.get(key, 0)
    # pricing fields (informational, not reloaded as config)
    for key in ("cost_input_per_million", "cost_output_per_million",
                "cost_cache_write_per_million", "cost_cache_hit_per_million", "cost_usd"):
        if key in totals:
            data[key] = totals[key]
    if key_totals:
        data["keys"] = key_totals
    write_file(path, json.dumps(data, indent=2).encode(), prefix=".basalt-totals-", sync=False)


def totals_reset_file(path: str | Path) -> Path | None:
    """Close a costing window: move the current file to .prev.json and return its path, or None
    if there is nothing to reset."""
    path = Path(path)
    if not path.is_file():
        return None
    prev = path.with_suffix(".prev.json")
    path.replace(prev)
    return prev


def totals_cost(totals: dict, in_per_million=0, out_per_million=0,
                cache_write_per_million=None, cache_hit_per_million=None) -> float:
    """The prices applied to the counts, in US dollars. A prompt splits into cache-write (new tokens)
    and cache-hit (reused tokens), each at its own rate. A cache rate left as None takes the plain
    input price — an API priced without prompt caching."""
    given = totals.get("prompt", 0) or 0
    held = min(totals.get("reused", 0) or 0, given)
    plain = float(in_per_million or 0)
    write = plain if cache_write_per_million is None else float(cache_write_per_million or 0)
    read = plain if cache_hit_per_million is None else float(cache_hit_per_million or 0)
    written, output = totals.get("written", 0) or 0, float(out_per_million or 0)
    cost = ((given - held) * write + held * read + written * output) / 1e6
    # Keep normal rounding, scaling first only when the intermediate sum overflows.
    if not math.isfinite(cost):
        cost = (given - held) / 1e6 * write + held / 1e6 * read + written / 1e6 * output
    return cost


def totals_with_cost(totals: dict, in_per_million=0, out_per_million=0,
                     cache_write_per_million=None, cache_hit_per_million=None) -> dict:
    """Add the prices and computed cost to totals for the /metrics response."""
    plain = in_per_million or 0
    totals["cost_input_per_million"] = plain
    totals["cost_output_per_million"] = out_per_million or 0
    totals["cost_cache_write_per_million"] = plain if cache_write_per_million is None else cache_write_per_million
    totals["cost_cache_hit_per_million"] = plain if cache_hit_per_million is None else cache_hit_per_million
    cost = totals_cost(totals, in_per_million, out_per_million, cache_write_per_million, cache_hit_per_million)
    totals["cost_usd"] = round(cost, 4) if math.isfinite(cost) else None
    return totals
