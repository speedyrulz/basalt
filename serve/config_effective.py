"""The settings a start comes to, and which of them differ between two starts, by name and never by value.

Both sides go through the start's own reading (serve/config.py: model_settings), so the command line has won over the file,
an entry over "engine", and the order and spelling of keys are gone. serve/config_text.py compares what the server runs with
against the file on disk.
"""
from __future__ import annotations

from dataclasses import dataclass

from serve import adapters
from serve.config import ENGINE_FLAGS, MODEL_OPTIONS, engine_groups
from serve.config_edit import SERVER_KEYS


@dataclass(frozen=True)
class ModelSettings:
    alias: str | None
    path: str
    values: dict                                # its options and engine flags
    adapters: dict[str, dict]                   # alias -> the values of each entry that names it as its base


@dataclass(frozen=True)
class Effective:
    server: dict
    models: list[ModelSettings]


def _options(a, keys) -> dict:
    return {k: getattr(a, k.replace("-", "_")) for k in keys}


def _model(a, words: list[str]) -> ModelSettings:
    values = {"model": a.model, **_options(a, MODEL_OPTIONS), "max-running": a.max_running_cards or a.max_running,
              "adapter-routes": [(terms.pattern, name, marker) for terms, name, marker in a.adapter_routes]}
    own = []
    for flag, *given in engine_groups(words):
        name = flag[2:]
        if name == "adapter":                   # summed, not replaced; an adapter entry's has a name and is compared below
            own += [x for x in given if ",name=" not in x]
        elif name in ENGINE_FLAGS:              # max-running and kv-pool are among the options; no model has any other
            values[name] = given                # a later word wins, as in the engine
    return ModelSettings(a.alias, a.model, {**values, "adapter": own}, {
        e.alias: {"adapter": e.words, "auto-route": e.auto_route, **_options(m, adapters.OPTIONS)} for e, m in a.adapters})


def effective(settings: list[tuple]) -> Effective:
    """What model_settings() gives, as values to compare."""
    a = settings[0][0]
    unused = {"host", "port"} if a.listen_fd is not None else set()      # the socket passed in has its own address
    return Effective(_options(a, [k for k in SERVER_KEYS if k not in unused]),
                     [_model(m, file_words + cli_words) for m, _, file_words, cli_words in settings])


def _differ(old: dict, new: dict) -> list[str]:
    return sorted(k for k in {**old, **new} if old.get(k) != new.get(k))


def _model_differs(old: ModelSettings, new: ModelSettings) -> list[str]:
    """An adapter entry's settings are its base's, as ALIAS.KEY; one that comes or goes is ALIAS.adapter."""
    names = _differ(old.values, new.values)
    for alias in sorted({**old.adapters, **new.adapters}):
        one, two = old.adapters.get(alias), new.adapters.get(alias)
        names += [f"{alias}.{k}" for k in (["adapter"] if one is None or two is None else _differ(one, two))]
    return names


def same_models(old: Effective, new: Effective) -> dict[int, int]:
    """{place in old.models: place in new.models}: a model is the one with its alias, else the one with its file under another."""
    left, pairs = list(range(len(new.models))), {}
    for same in (lambda o, n: o.alias == n.alias and (o.alias or o.path == n.path), lambda o, n: o.path == n.path):
        for i, o in enumerate(old.models):
            found = None if i in pairs else next((j for j in left if same(o, new.models[j])), None)
            if found is not None:
                pairs[i] = found
                left.remove(found)
    return pairs


def differences(old: Effective, new: Effective) -> tuple[dict[int, list[str]], list[str]]:
    """({place in old.models: names}, names): the settings of each model that differ, which a new start of that model alone would
    take, and those that belong to the whole server: `alias` for a model with another name, `models` for one that comes or goes."""
    pairs = same_models(old, new)
    models = {i: names for i, j in sorted(pairs.items()) if (names := _model_differs(old.models[i], new.models[j]))}
    server = ["alias"] if any(old.models[i].alias != new.models[j].alias for i, j in pairs.items()) else []
    if len(pairs) < max(len(new.models), len(old.models)):
        server.append("models")
    return models, server + _differ(old.server, new.server)
