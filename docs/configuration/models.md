# Models and the router

Several models share one server. A request's `model` field picks one, and one is loaded at a time unless
[`max-loaded-models`](#several-models-loaded-at-once) allows more. A swap ends one engine process and starts the next, or
[parks](#parking-models-in-ram) it.

```json
{
  "version": 2,
  "engine": { "conversation-cache-disk-mib": 32768, "conversation-cache-disk-queue-mib": 16384,
              "idle-sleep": 300, "vram-reserve-mib": 500 },
  "models": [
    { "alias": "Flash-Next", "model": "flash-next.basalt", "gpu": "all", "gpu-mode": "peer", "kv": "int8", "max-context": 262144, "max-running": 4,
      "vision": "dynamic" },
    { "alias": "DeepSeek", "model": "deepseek.basalt", "gpu": "all", "gpu-mode": "peer", "max-context": 1048576, "vision": "dynamic",
      "conversation-cache-disk-queue-mib": 4096 }
  ],
  "server": { "host": "127.0.0.1", "port": 8080 }
}
```

- `models`: each entry has a `model` (relative to the file) and an optional `alias`, the name the API reports. An entry with a
  `base` in place of a `model` is an [adapter](adapters.md) on another entry's model, under a name of its own.
- `engine`: applies to every model that takes it. An entry's own value wins. Here both models have a 32 GiB disk
  budget. Flash Next inherits the 16 GiB [write queue](../running.md#conversations-on-disk---conversation-cache-disk-mib)
  limit and DeepSeek overrides it with 4 GiB.
- `server`: shared by the whole server, such as its addresses, its queue limits and `max-loaded-models`.
- An entry takes engine flags and the server options that can differ by model, such as `gpu`, `vision`, `max-running`, `priority-slots`, the
  reasoning settings and the sampling defaults.
- Which of the three places a setting goes in is the **Where** column of the [configuration reference](index.md#server).
- `version` is `2`. A file in the old shape (no `models`) is refused.
- The command line wins for every model.

## Checks at start

Each entry is checked before anything loads, by the engine's own rules:

| | Model entry or command line | Top-level `engine` |
|---|---|---|
| Flag the model does not have | stops the start | left out for that model; a start line says so |
| Value the model refuses (`max-context` past its maximum) | stops the start | stops the start |
| Unknown name | stops the start | stops the start |

`kv` takes each model's own values (`fp8` or `fp16` for DeepSeek); another value stops the start with the model's accepted values named. Two aliases that are the same, or two entries sharing a cache
directory, stop the start too.

What the settings alone can say (a malformed file, a missing model file, a taken port) is checked first and exits at once. The server then
listens, and the checks that ask the engine run in the background, all models at once. Until a model is checked, `/v1/models` lists it
from the config with the status `starting`, `/v1/status` has a `startup` object (`state`, `total`, `checked`, `failed`) and the page shows
how many models are checked. A request for a model not checked yet waits for it, up to a minute, then gets a 503 with `Retry-After`. A
model whose check fails is left out: it is named in the log and listed as `failed` with the reason, requests for it get a 503 with that
reason, and the others serve. The server exits with status 2 only when no model passes. The table above says which checks stop a model.

## Settings changed since the start

The config file is read at the start and when a model is [reloaded](#reloading-a-model). `GET /v1/status` compares it, as it is on disk now, with what the server runs with:

```json
"config": { "reload": { "Qwen4": ["kv", "max-context"] }, "restart": ["max-queue"], "invalid": false }
```

| Field | Meaning |
| --- | --- |
| `reload` | each model that runs with other settings than the file gives, loaded or not, with their names: what its own entry, its adapter entries (`ALIAS.KEY`) and `engine` set for it. A model that is not named runs with the file's settings |
| `restart` | the settings of the whole server that differ, and `models` or `alias` when an entry was added, removed or renamed |
| `invalid` | the next start would refuse the file or one of its models, by every check that needs no engine: a name or value that is wrong, a model file that is not there; the other two are then empty |

Names only, never a value. A setting the command line wins over is not listed. Without a config file, and until the models are checked, there is no `config`.

## Reloading a model

A reload takes a model's own changed settings from the file while the server runs, for the model and its adapter entries together;
unloading and loading it keeps the settings it has. The settings under `restart` wait for the next start. The console's
[config editor](../console.md#reloading-a-model) has a button for it, and the page's route is `POST /api/config/reload`:

| Field | Meaning |
| --- | --- |
| `model` | the model, or one of its adapters |
| `revision` | optional: the file's, as `/api/config/read` gave it; 409 when the file is another one by now |
| `wait_s` | how long the running replies may take, 0 to 3600 seconds, 600 by default. After that nothing changes |
| `cancel` | `true`, with `model` alone: end a reload that still waits |

It answers 202 once the reload is under way, 200 with `unchanged` when the file says nothing new for the model, and 409 while another
reload runs, while the server is paused or its GPUs are given away, and for changes only a restart takes, named in `restart`.
A model whose checks failed at the start gets a 503 with the reason: only a restart checks it again.

1. **Checks.** The file has to pass the checks of a start.
2. **Waiting.** Requests that run or wait for the model finish with the old settings. New ones wait, count for `max-queue` and
   `queue-timeout`, and go on with the new settings. Other models serve as before. Unloading and sleep are refused meanwhile.
3. **Loading.** The engine checks the cards and its flags; what it refuses leaves the model as it is, still loaded. Then the old engine
   ends, which frees its VRAM and RAM, and the new one loads. In-memory conversations are lost; those [on disk](../running.md#conversations-on-disk---conversation-cache-disk-mib)
   are used again where the settings still fit. Counters, history and prices go on.
4. **If the load fails,** the old settings are put back and the model is loaded with them again, or at its next request when the server
   was paused meanwhile (`restored` is then `true` and `loaded` `false`). Should that fail too, both errors are reported and the
   model's next request tries again. The file keeps the change: **the next restart uses it, and may not start with it.**

A model that is not loaded takes the settings at once, and its next load is the first to test them: if that fails, correct the file and
reload again. `GET /v1/status` has the last reload as `config_reload`: `model`, `phase` (`checking`, `waiting`, `loading`, `restoring`, then
`done`, `failed` or `cancelled`), `settings`, `restart`, `since`, `requests` while it waits, `loaded`, `restored` and `error`.

## Requests and turns

A request's `model` is the alias or the file's name on every API. A model or adapter alias takes precedence over a matching
file name, even if that entry is still starting or failed its checks. If the name read from a pack conflicts with an alias,
give that pack its own alias. A pack's own name takes precedence over other file names once its checks finish; use explicit
aliases for stable routing during startup. With several names, chat requests must name a model. With one name, a chat request
may leave `model` out, send it as null or use a different nonblank name.
`/v1/models` lists every model with these fields:

| Field | Type | Meaning |
| --- | --- | --- |
| `status.value` | string | `starting`, `loaded`, `loading`, `unloaded` or `failed` |
| `context_length`, `meta.n_ctx` | integer | the model's context; a row not checked yet carries the config's |
| `reasoning.supported_efforts` | list | the effort tiers the template takes, highest first, `none` (thinking off) last |
| `reasoning.default_effort` | string or null | the level of a request that names no effort |
| `kv.supported`, `kv.default`, `kv.experimental` | list, string, list | the KV cache formats for `kv`, the default first |

<details><summary>How the fields are filled</summary>

- **State:** `/v1/models` shows `starting`, `loaded`, `loading`, `unloaded` or `failed`.
- **Shape:** A checked model's row also names its context as `context_length` (beside `meta.n_ctx`) and the reasoning effort tiers its template takes as `reasoning.supported_efforts`, the two fields following OpenRouter's /models shape: the tiers run highest first and `none` (thinking off) last, so a client already parsing OpenRouter's listing reads the row as is.
- **Effort tiers:** The tiers are read from the model's own template: client tiers it renders the same are one level, named by the dialect's own tier name where it is a client tier (a Qwen4 row lists `xhigh`, `high`, `low`, `none`, a Muse Glimmer 1.5 row lists `xhigh`, `high`, `medium`, `low`, `none`, and an ERNIE 5.5 row lists `high`, `medium`, `low`, `none`; aliased tiers like `max` or Qwen4's `medium` are still accepted on requests), and `minimal` is listed only where the template has that level.
- **Default effort:** `reasoning.default_effort` is the level a request naming no effort gets, one of the listed tiers (`--reasoning-effort` when set, else the template's own default), `none` when thinking is off by default and `null` for a model with no effort levels, whose only tier is `none`.
- **KV formats:** The KV cache formats the model takes for `kv` are the row's `kv` object: `supported` lists them with the default first, `default` names the default and `experimental` lists the supported ones that are experimental (empty for none), as in `"kv": {"supported": ["fp16", "int8", "k8v5"], "default": "fp16", "experimental": ["k8v5"]}`. A model that takes no `kv` has no such field. Each model declares its list once in the engine, and the `kv` row of [the settings table](index.md#context-and-kv-cache) matches it.
- **Before the check:** A row of a model not checked yet carries the config's context alone.

</details>

When a loaded engine reports less elastic KV capacity than one context, its model row also shows `elastic_kv_ceiling`
in tokens. This is the pool shared by all sessions, not the space left for one request. For that model `/health`
adds `context_limited: true` without changing readiness. Neither field appears for replica pools or an unknown ceiling.
The ceiling can change while the engine runs. `context_length` and `max_context` keep their configured values.

Clients wait through a swap; they do not get a 503 for it. A streamed response sends keep-alive comments every 10 s while it waits.

- A request for the loaded model runs at once while nothing waits. Once a request for another model waits, later arrivals queue behind it.
- The head of the queue picks the next model; its swap starts when the running requests finish. The model takes every request queued
  for it at that moment, in one batch.
- With [several models loaded at once](#several-models-loaded-at-once), a request waits only behind a request that needs its
  model gone.
- A failed load answers its batch with a 503 naming the model, and the queue goes on. If the engine exits before `READY` without
  a useful log line for that attempt, the server reports its exit status when available. A swap gets at most two load attempts.
  With one model, a failed start-up load ends the server.

## Several models loaded at once

`max-loaded-models` (server section or command line, default `1`) is the most models loaded at the same time.

```json
{
  "version": 2,
  "models": [
    { "alias": "Qwen4", "model": "qwen4-35b-a3b.basalt", "gpu": "0" },
    { "alias": "Gemma", "model": "gemma-4-31b.basalt", "gpu": "1" },
    { "alias": "Qwen3.6", "model": "qwen3.6-35b-a3b.basalt", "gpu": "0" }
  ],
  "server": { "max-loaded-models": 2 }
}
```

- A request for a loaded model runs at once, whatever the other models are doing, loads included.
- A request for a model that is not loaded loads it. The models on any of its cards end first (or [park](#parking-models-in-ram)).
  With the count still full, the least recently used idle model ends too. A busy model is never ended mid-request: when one has to
  go, its running requests finish first, and its new requests wait behind the one that needs it gone.
- Two loaded models never share a card, as no engine setting caps how much of a card's VRAM an engine takes: a second engine would
  take the room the first needs for its requests. A model's cards are its `gpu` cards (every card of a `pool`) and a numbered
  `vision` card. A setting above `1` with no two models on separate cards stops the start; when a valid configuration still
  has models that share a card, startup notes the pairs that cannot load together. `min-free-vram-mib` still applies to
  each load.
- One model loads at a time; the others serve meanwhile. The console prints `[server] swap A -> C (1 waiting)` for a load that ends
  `A`, and `[server] loading C` for one that ends nothing.
- `/v1/models` shows each model's own `status`, `running` (its requests granted, running or waiting for a slot) and `queued`
  (its requests waiting for a swap). `/health`, `/v1/status` and `/metrics` add `loaded_models`, the loaded models from
  the least recently used to the most; the rest of `/health` describes the model used last.
- `/metrics` describes the model used last, with `live.tok_s` the generation rate of every loaded model together (as a pool's
  is its replicas'); `/metrics?model=NAME` is that model's alone. The Console's decode figure is the combined one. The
  Prometheus series stay one per model. With two or more loaded, `/metrics` adds `live.models` (each loaded model's
  `state`, `tok_s`, `generated` and `elapsed_s`) and `loaded_requests` (their recent requests, newest first, each with
  its `model`): the Console's Requests table shows one Running row per generating model and a Model column.
- `POST /sleep` and `POST /wake` with `{}` take and return every loaded model's cards at once. With `{"model": NAME}` they
  sleep or wake that model alone, as `idle-sleep` does: its next request wakes it and the others keep serving (see
  [running](../running.md#one-model-post-sleep-and-post-wake-with-model-name)). `POST /v1/vram` applies the reserve to every
  loaded model; its answer is the model used last's, with each loaded model's in `models`.
- `idle-sleep` and `idle-unload` apply to each model on its own. `POST /v1/unload` ends the model it names and keeps the others.

## Queue limits

Requests that wait for their model's turn queue without a limit by default: for a swap, for a model that must finish first,
or for a free slot of a model that already runs its `max-running` requests (one, by default). With either limit set, all three
waits are in one queue, by [priority](../running.md#request-priority), then first come first served:

- `max-queue` (server section or command line) is the most requests waiting ahead of a new one. With that many, it is answered at once
  with a `429` and `Retry-After`. Less urgent requests do not count, so a more urgent request can still join a full queue.
  It therefore does not limit how many wait in total when clients choose their own `priority`: one that sends a lower number each
  time is never refused. A [named key](api-keys.md#priority) does not stop that either, as its limit leaves every higher number free.
- `queue-timeout` is the most seconds a request waits. Then it leaves the queue and is answered with a `503` and `Retry-After`. A
  streamed request that already got keep-alive comments ends with an error event instead.
- A request that waits for a [reload](#reloading-a-model), then for a swap and then for a slot waits once: it holds one place in
  the queue, and its seconds count from its arrival. A request that has started is never ended by either limit.
- The error is OpenAI's shape (`"code": "rate_limit_exceeded"` or `"queue_timeout"`), and Anthropic's on `/v1/messages`
  (`rate_limit_error` or `overloaded_error`). The console prints `[server] queue    full: ...` or `[server] queue    timeout: ...`.
- `/v1/status` and `/metrics` show `queue_limits` (the limits, the requests waiting, and the requests each limit answered), and the
  Prometheus output `basalt_queue_refused_total{reason="full"|"timeout"}`.

When a request forces a tool call, thinking and making the call count as one turn even with both limits off.
Later requests can use other free slots, but cannot take that turn's place between the two passes.

## What a swap keeps

| | Across a swap |
|---|---|
| Conversations on disk | kept in each model's folder |
| Conversations in RAM and slots | written to disk at exit when `conversation-cache-disk-mib` is on; otherwise lost |
| Sleeping engine | wakes on the next request for it |
| `POST /v1/vram` | the machine's; applies to each model that can resize its tier |
| Metrics | per model (`GET /metrics?model=NAME`) |

`POST /v1/load` with `{"model": NAME}` swaps ahead of a request. `/health` and `/metrics` show the swap's progress. The console prints
`[server] swap: Flash-Next -> DeepSeek, 2 waiting`.

## Parking models in RAM

`model-cache-mib` (server section or command line, off by default) keeps a model the router switches away from in RAM. Its engine is
put to sleep as `idle-sleep` does it: the VRAM is freed, the process, its RAM copy of the experts and its conversations stay, and the
driver holds the rest of its GPU state in RAM. Its next turn wakes it, a RAM-to-VRAM copy in place of a load from the SSD, with the
same state it had. A swap pays for the model it parks (the driver copies its GPU state to RAM) and for the one it wakes (the copy
back), so parking gains most for a model that loads slowly, such as one with many experts to read, and little for one a fast drive
loads in seconds. The budget counts what each parked model holds in RAM (its process and the GPU state the driver moved), not the
size of its file.

- A swap parks the model it leaves when its state fits: within the budget, with 8 GiB of RAM still free once the state is held (as
  for `idle-sleep`), and above the floor, which is the highest `ram-reserve-mib` of any model plus 1 GiB. Otherwise that model is
  ended as without the setting, and the console says why (`not parked: ...`).
- Parked models over the budget end least recently used first. A model that alone holds more than the budget is never parked.
- While models are parked, the server checks the available RAM every 2 s; under the floor it ends the least recently used one
  (`unparked ...`). The engines' own RAM guard then never has to act for the parked ones.
- Ending a parked model drops the conversations it held only in RAM; those on disk (`conversation-cache-disk-mib`) stay. A parked
  model that is stopped with the server writes its disk conversations as an engine does at exit.
- Parked RAM is not free for the loaded model: engines size their RAM tiers from what is free when they load.
- It needs two or more models. Windows (and any machine whose driver cannot suspend a process) refuses the setting at the start
  (`idle-sleep` only warns there). The start prints `parking`; `/v1/models` shows `parked_mib` for each model when it is on.
