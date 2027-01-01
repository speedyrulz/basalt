# What fills the VRAM: formats and the reserve

The values of [`kv`](index.md#context-and-kv-cache) and [`vram-reserve-mib`](index.md#expert-cache-and-memory), model by model.

## Formats by model

| Model | Values | Default |
| --- | --- | --- |
| Qwen3.8-Flash-Next, Qwen4-35B-A3B | `fp16`, `int8`, `nvfp4`, `k8v4`, `k8v5` (experimental) | `fp16` |
| DeepSeek | `fp8`, `fp16` | `fp8` |
| Qwen3.8-27B | `fp16`, `int8`, `nvfp4`, `k8v5` (experimental) | `fp16` |
| Qwen3.6-35B-A3B | `fp16`, `int8`, `nvfp4`, `k8v5` (experimental) | `fp16` |
| Hy4-flash | `fp16`, `fp8`, `int8` (experimental), `nvfp4` (experimental), `f32` | `fp16` |
| Inkling 2 Mini | `fp16`, `fp8`, `int8`, `nvfp4` | `fp16` |
| ERNIE-5.5-Flash | `fp8`, `fp16` | `fp8` |
| Gemma 4 | `fp16`, `fp8`, `nvfp4` | `fp16` |
| Mistral 5 Nano | `fp8`, `int8` | `fp8` |
| Muse Glimmer 1.5 | `fp16`, `fp8`, `int8`, `nvfp4` | `fp16` |

<details><summary>What each format stores, and its size</summary>

- **Qwen3.8-Flash-Next, Qwen4-35B-A3B:** `int8` halves VRAM (recommended for Qwen4-35B-A3B; `fp16`, `int8` and `nvfp4` are the measured values, [guide](../models/qwen4-35b-a3b.md#memory-and-cards)); `nvfp4` is 4-bit after rotation (E2M1 codes with an E4M3 scale per 16 values), about half of `int8`'s memory, and shares windows resident or streamed; `k8v4` keeps K int8 and V 4-bit (816 bytes per cell against `int8`'s 1,056); `k8v5` rotates both sides and packs K as Q8_0 and V as Q5_1 (Flash-Next 928 bytes per cell, 45.3% of fp16; Qwen3.8-27B 29 KiB per position against `int8`'s 33; Qwen3.6-35B-A3B 9.1 KiB against 10.3); `k8v4` does not run with `kv-resident`, and `k8v5` keeps every cell on one card.
- **DeepSeek:** `fp8` rounds as the model's reference (FP8 window rows, FP4 compressed rows and index keys, 920 bytes per position); `fp16` keeps the unrounded values (3,200 bytes per position).
- **Qwen3.8-27B:** `int8` takes about half of `fp16`'s memory per position, `nvfp4` about a quarter. `nvfp4` supports one card, `peer` and `split` and cannot be combined with `kv-resident` ([guide](../models/qwen38-27b.md#memory)).
- **Hy4-flash:** `fp8`, `int8` and `nvfp4` compress the sparse layers' latent rows (INT8 and NVFP4 experimental), `f32` keeps them in fp32 (twice `fp16`'s memory).
- **Inkling 2 Mini:** `fp8` halves the full-attention caches (E4M3, unit scale), `int8` stores signed 8-bit codes with an fp16 scale per 64 channels (18 KiB per position), and `nvfp4` stores E2M1 codes with an E4M3 scale per 16 channels on the 8 full-attention visits (10 KiB per position; fixed sliding-window rings stay FP8; [guide](../models/inkling2.md#memory)).
- **ERNIE-5.5-Flash:** `fp8` stores compressed HCA rows (128:1), FP8 MLA-DSA latent rows and MXFP4 indexer keys (~4.5 KB per position vs. ~8.7 KB in `fp16`; [guide](../models/ernie55.md#memory)).
- **Gemma 4:** `fp8` stores the attention caches as unit-scale E4M3 ([guide](../models/gemma4.md)).
- **Mistral 5 Nano:** `fp8` stores the sparse attention's rows as the release does (E4M3 with a power-of-two scale per 128 channels, 528 bytes per position and layer), `int8` the same rows as signed 8-bit codes with a scale per 128 channels.
- **Muse Glimmer 1.5:** `int8` stores signed 8-bit codes with an fp16 scale per 64 channels (272 bytes per position and layer against `fp16`'s 512), `fp8` unit-scale E4M3, `nvfp4` Meta's recipe: the 13 global layers store E2M1 codes with an E4M3 scale per 16 channels (144 bytes per position and layer) and the 39 window layers keep fp16 ([guide](../models/museglimmer.md#memory)).

</details>

## VRAM reserve by model

What `vram-reserve-mib` leaves free on the main card when it is not set:

| Model | MiB | Exception |
| --- | --- | --- |
| Flash-Next | 700 | 300 on a card with too few slots |
| Qwen4-35B-A3B | 544 | 700 on Windows and WSL2, which page device memory; 300 on a card with too few slots |
| Gemma 4, Inkling 2 Mini, Muse Glimmer 1.5 | 1024 | |
| Hy4-flash, Mistral 5 Nano | 512 | |
| DeepSeek, ERNIE-5.5-Flash, GLM-5.3-Flash, Qwen3.8-27B, Qwen3.6-35B-A3B | 0 | only the floor the model needs |

<details><summary>How the reserve is applied</summary>

- **What it covers:** VRAM kept free on the main card for graphs, scratch and the head. Flash-Next and Qwen4-35B-A3B count what they load after the expert cache (the windows' buffers and graphs, what the first requests allocate) beside it, so that much is free once the engine is ready and between requests, and only a request's scratch comes out of it.
- **A value given:** A value given means the same on every model and is kept, 0 included. The one exception is a floor the model needs (128 MiB on Linux, 256 on Windows and WSL2, which a driver pages below; GLM's late-loading room can set it higher): a smaller value is raised to it, and the start log's `VRAM reserve` line says so.
- **Inkling 2 Mini:** Inkling-2-Mini sizes its spill and sessions against the asked reserve and refuses a load that cannot meet it.

</details>
