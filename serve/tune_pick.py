"""What an auto-tune (serve/tune.py) tries, and when a setting counts as faster.

The margins come from repeated runs of one configuration on an RTX 5090 (Qwen4-35B-A3B, ten runs at 400 W). Between equal runs the
conversation moved by 11%, structured output by 3% and prose by 6%; a smaller difference than the margin is noise. One run in ten
also lost a quarter of its prose speed to a stall of the host. So one slow run never decides: the best of two runs counts, and
with three the middle one.

Those runs had every expert in VRAM and pinned there (--expert-cache 10240 --adapt-swaps 0). An auto-tune runs the entry's own
settings, where each start places the experts anew and spec changes the room for them: a model with experts in RAM may vary by more
than the margins, so the experts of every run are shown beside its speeds.
"""
from __future__ import annotations

from math import prod

from serve import flag_table
from serve.config import ENGINE_FLAGS

CANDIDATES = {"spec": (0, 4, 12), "suffix-draft": (0, 6)}
MARGINS = {"conv": 0.12, "struct": 0.05, "prose": 0.10}        # basalt-bench's tests and how far each has to move


def candidates(arch: str, now: dict[str, str | None], fixed) -> list[tuple[str, int]]:
    """The settings to try on a model of `arch`: those it has, without the value it starts with (`now`) and without the keys in
    `fixed`, which the command line sets and a config file can't change."""
    return [(key, value) for key, values in CANDIDATES.items()
            if key not in fixed and arch in flag_table.facts(ENGINE_FLAGS[key]).get("models", (arch,))
            for value in values if str(value) != now[key]]


def order(tried: list) -> list:
    """Each setting twice and mirrored, with the present settings (None) first and last, so a card that warms up or a machine that
    slows down meets all of them alike."""
    return [None, *tried, *reversed(tried), None]


def typical(rates: list[float]) -> float:
    return sorted(rates)[-2] if len(rates) > 2 else max(rates)


def compare(base: list[dict], runs: list[dict]) -> dict[str, dict]:
    """Each test's {"change": how much faster `runs` are than `base`, "clear": whether that is more than noise}. Three runs of a
    faster setting have to beat every run of the present one too, which a machine noisier than the margins fails."""
    out = {}
    for test, margin in MARGINS.items():
        before, after = [r[test] for r in base], [r[test] for r in runs]
        change = typical(after) / typical(before) - 1
        clear = change <= -margin or change >= margin and (len(after) < 3 or typical(after) > max(before))
        out[test] = {"change": round(change, 4), "clear": clear}
    return out


def gain(changes: dict[str, dict]) -> float:
    """The product of the clear gains; 0 when there is none or a test got clearly slower."""
    clear = [c["change"] for c in changes.values() if c["clear"]]
    return prod(1 + c for c in clear) if clear and min(clear) > 0 else 0


def mixed(changes: dict[str, dict]) -> bool:
    """Whether one test got clearly faster and another clearly slower."""
    clear = [c["change"] for c in changes.values() if c["clear"]]
    return bool(clear) and min(clear) < 0 < max(clear)


def leader(base: list[dict], tried: dict[tuple, list[dict]]) -> tuple | None:
    """The fastest setting of `tried`, or None when none is faster than the present one."""
    gains = {setting: gain(compare(base, runs)) for setting, runs in tried.items()}
    best = max(gains, key=gains.get, default=None)
    return best if best is not None and gains[best] else None
