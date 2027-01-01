# Models

**Qwen3.6-35B-A3B is deprecated.** Default builds include its successor [Qwen4-35B-A3B](qwen4-35b-a3b.md).
To run an existing Qwen3.6-35B-A3B pack, [build from source](../building.md#building-only-some-models) with `-DBASALT_MODELS=qwen35moe`.

A model is one `.basalt` file, mixture-of-experts or dense. The server reads the architecture from the
file and picks the chat format, tool syntax and thinking switch. Several models can share one address ([router](../configuration/models.md)).
[models.json](models.json) lists the same models for programs to read. Each entry with a pack lists in `packs` the file names
of the single-file packs published at `pack` (one per quantization, smallest first), plus earlier releases still recognized, and has `recommend`, suggested
defaults for programs that write a config: `kv` is the `--kv` values to try in order, and `context` the `--max-context` the guide's
setups use (never above `maxContext`; a card that holds less takes less). An entry may name a `successor`, the newer model that replaces this one; tools that suggest a model should prefer the successor when it runs. What each model supports:

## Packs and quality

| Model | Architecture id | Packs | Precision | `basalt-bench --quality` |
| --- | --- | --- | --- | --- |
| [Qwen3.8-Flash-Next](qwen38-flash-next.md) | `qwen4exp` | default `Qwen3.8-FN-NVFP4-DQ6_K`, [Hugging Face](https://huggingface.co/jesdga/Qwen3.8-Flash-Next-Basalt) | [precision](../precision/qwen38-flash-next.md) | yes |
| [DeepSeek-V4.1-Flash](deepseek41.md) | `deepseek41` | default `DeepSeek-V4.1-Flash-1214-UD-IQ1_M`, [Hugging Face](https://huggingface.co/jesdga/DeepSeek-V4.1-Flash-1214-Basalt) (1017 packs at [Hugging Face](https://huggingface.co/jesdga/DeepSeek-V4.1-Flash-1017-Basalt)) | [precision](../precision/deepseek41.md) | yes, one row per window |
| [Qwen3.8-27B](qwen38-27b.md) | `qwen35` | `Qwen3.8-27B-QUASAR-NVFP4`, [Hugging Face](https://huggingface.co/jesdga/Qwen3.8-27B-Basalt), built from QUASAR's checkpoint ([model file](../model-file.md#qwen38-27b-pack)) | [precision](../precision/qwen38-27b.md) | yes |
| [Qwen4-35B-A3B](qwen4-35b-a3b.md) | `qwen4exp` | `Qwen4-35B-A3B-NVFP4`, [Hugging Face](https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt), built from Qwen's BF16 checkpoint ([model file](../model-file/qwen4-35b-a3b.md)) | [precision](../precision/qwen4-35b-a3b.md) | yes |
| [Qwen3.6-35B-A3B](qwen36-35b-a3b.md) | `qwen35moe` | `Qwen3.6-35B-A3B-NVFP4`, [Hugging Face](https://huggingface.co/jesdga/Qwen3.6-35B-A3B-Basalt), built from Qwen's BF16 checkpoint ([model file](../model-file.md#qwen36-35b-a3b-pack)) | [precision](../precision/qwen36-35b-a3b.md) | yes |
| [Hy4.1-flash](hy41-flash.md) | `hy4flash` | `Hy4.1-flash-NVFP4`, [Hugging Face](https://huggingface.co/jesdga/Hy4.1-flash-Basalt); standard `Hy4.1-flash-Q6_K-Q5_K`, [convert from BF16](hy41-flash.md#convert-from-bf16); community STQ (`v8`) packs ([STQ](hy41-flash.md#community-stq-packs)) | [precision](../precision/hy41-flash.md) | engine supports scoring, BF16 chat reference unavailable |
| [Hy4-flash](hy4-flash.md) | `hy4flash` | `Hy4-flash-NVFP4`, [Hugging Face](https://huggingface.co/jesdga/Hy4-flash-Basalt), built from Tencent's BF16 checkpoint ([model file](../model-file.md#hy4-flash-nvfp4-pack)) | [precision](../precision/hy4-flash.md) | yes |
| [Inkling 2 Mini](inkling2.md) | `inkling2` | `Inkling-2-Mini-NVFP4-MX8`, [Hugging Face](https://huggingface.co/jesdga/Inkling-2-Mini-Basalt), built from the official release ([guide](inkling2.md#pack)) | [precision](../precision/inkling2.md) | yes |
| [ERNIE-5.5-Flash](ernie55.md) | `ernie55` | `ERNIE-5.5-Flash-Preview-MXFP4`, [Hugging Face](https://huggingface.co/florian862-art/ERNIE-5.5-Flash-Preview-Basalt), built from Baidu's official release ([guide](ernie55.md#pack)) | [precision](../precision/ernie55.md) | yes |
| [Gemma 4](gemma4.md) | `gemma4` | `Gemma-4-26B-A4B-it-NVFP4-F8`, `Gemma-4-31B-it-NVFP4-F8` (MLP NVFP4), `Gemma-4-12B-it-F8`, [Hugging Face](https://huggingface.co/jesdga/Gemma-4-Basalt), built from Google's BF16 checkpoints ([model file](../model-file.md#gemma-4-pack)) | [precision](../precision/gemma4.md) | yes |
| [GLM-5.3-Flash](glm-5-3-flash.md) | `glm5next` | no published pack: `GLM5.3-Flash-UD-IQ1_S` and `-IQ2_XXS`, converted from Unsloth's GGUFs ([pack](glm-5-3-flash.md#pack)) | [parity](../models/glm-5-3-flash.md#parity) | no, and why ([parity](glm-5-3-flash.md#parity)) |
| [Mistral 5 Nano](mistral5.md) | `mistral5` | `Mistral-5-Nano-Preview-MXFP4`, [Hugging Face](https://huggingface.co/jesdga/Mistral-5-Nano-Basalt), or built from Mistral's preview release ([guide](mistral5.md#pack)) | [precision](../precision/mistral5.md) | yes |
| [Muse Glimmer 1.5](museglimmer.md) | `museglimmer` | `Muse-Glimmer-1.5-30B-NVFP4`, [Hugging Face](https://huggingface.co/jesdga/Muse-Glimmer-1.5-Basalt), or built from Meta's NVFP4 release bit for bit ([guide](museglimmer.md#pack)); dense STQ (`PAIR1`) packs supported ([STQ](museglimmer.md#stq-packs)) | [precision](../precision/museglimmer.md) | yes |

## Size and drafting

| Model | Layers, experts | Context | Drafting |
| --- | --- | --- | --- |
| [Qwen3.8-Flash-Next](qwen38-flash-next.md) | 48 (36 GDN, 12 QSA); 512 per layer, top-10 | default 8,192; `--max-context` sets it | MTP drafter in the pack, on; `--spec` default 8 |
| [DeepSeek-V4.1-Flash](deepseek41.md) | 40; 384 per layer, top-6, plus one shared | default 8,192; `--max-context` sets it, 1,024 to 1,048,576 | DSpark drafter in the pack, on; `--spec` default 8 |
| [Qwen3.8-27B](qwen38-27b.md) | 64 (48 GDN, 16 gated attention); dense | default 8,192; `--max-context` sets it, up to 262,144, past it with `--rope-scaling yarn` | DFlash 2 block drafter in the pack (else the MTP layer), on; `--spec` default 16 |
| [Qwen4-35B-A3B](qwen4-35b-a3b.md) | 40 (30 GDN, 10 QSA); 256 per layer, top-8, plus one shared | default 8,192; `--max-context` sets it, up to 1,048,576 | DMTP drafter in the pack on one card or beside a peer, else the DFlash 2 block drafter (else the MTP drafter, or with `--drafter mtp`), on; `--spec` default 8 |
| [Qwen3.6-35B-A3B](qwen36-35b-a3b.md) | 40 (30 GDN, 10 gated attention); 256 per layer, top-8, plus one shared | default 8,192; `--max-context` sets it, up to 262,144, past it with `--rope-scaling yarn` | MTP drafter in the pack, on; `--spec` default 8 |
| [Hy4.1-flash](hy41-flash.md) | 42 (12 sparse MLA with an indexer, 30 sliding-window); layer 0 dense, then 512 per layer, top-16, plus one shared | default 8,192; `--max-context` sets it, up to 1,048,576 | DFly2.1, up to seven drafts per eight-row window |
| [Hy4-flash](hy4-flash.md) | 42 (12 sparse MLA with an indexer, 30 sliding-window); layer 0 dense, then 512 per layer, top-16, plus one shared | default 8,192; `--max-context` sets it, up to 1,048,576 | DFly2 block drafter in the pack, on; `--spec` default 8 |
| [Inkling 2 Mini](inkling2.md) | 24 visited 48 times a token (a core of 12 run three times; 4 full attention, 20 sliding-window); 128 per layer, top-8 | default 8,192; `--max-context` sets it, up to 1,048,576 | DSpark drafter in the pack, on; `--spec` default 16 |
| [ERNIE-5.5-Flash](ernie55.md) | 43 (37 HCA, 6 sparse MLA-DSA with an indexer); layer 0 dense, then 512 per layer, top-10, plus one shared | default 8,192; `--max-context` sets it, 1,024 to 1,048,576 | DSpark drafter in the pack, on; `--spec` default 8 |
| [Gemma 4](gemma4.md) | 26B A4B: 30 (25 sliding-window, 5 full attention); 128 per layer, top-8, beside a dense MLP. 31B: 60 (50, 10); dense. 12B: 48 (40, 8); dense | default 8,192; `--max-context` sets it, up to 262,144 | assistant drafter in the pack, on; `--spec` default its draft count plus one |
| [GLM-5.3-Flash](glm-5-3-flash.md) | 46 blocks (45 plus one next-n); KDA with sparse-MLA blocks between; 3 dense, then 288 per layer, top-8 plus one shared | default 8,192; `--max-context` sets it | the pack's next-n block (`blk.45`), off unless asked; `--spec` default 0 |
| [Mistral 5 Nano](mistral5.md) | 72 sublayers (32 DeltaProduct, 8 sparse attention, 28 expert, 4 dense MLP); 512 per layer, top-10, plus one shared | default 8,192; `--max-context` sets it, up to 1,048,576 | MTP drafter in the pack, on; `--spec` default 4 |
| [Muse Glimmer 1.5](museglimmer.md) | 52 layers (39 with a 2,048 window, 13 global); dense | default 8,192; `--max-context` sets it, up to 1,048,576 | DFlash 2 drafter in the pack, on; `--spec` default 16 |

## Chat and input

| Model | Chat, tools, thinking | Reasoning effort | Images | Video |
| --- | --- | --- | --- | --- |
| [Qwen3.8-Flash-Next](qwen38-flash-next.md) | yes; `<tool_call>` tools | `none`, `low`, `medium`, `high`, `max` (`high` = `max`); a number is refused | `--vision dynamic`, a GPU number or `cpu` | with images, and FFmpeg on the machine ([video](../running.md#video)) |
| [DeepSeek-V4.1-Flash](deepseek41.md) | yes; DSML tools | `none`, `low` (50), `medium` and `high` (75), `max` (100), or 1 to 100 | `--vision dynamic` only | no |
| [Qwen3.8-27B](qwen38-27b.md) | yes; `<tool_call>` tools | as Flash-Next | `--vision dynamic` | with images, and FFmpeg on the machine |
| [Qwen4-35B-A3B](qwen4-35b-a3b.md) | yes; `<tool_call>` tools, Qwen's own encoder | `none` (off), `low`, `medium` and `high` (`high`), `max` (`xhigh`); a number is refused | `--vision dynamic` | with images, and FFmpeg on the machine |
| [Qwen3.6-35B-A3B](qwen36-35b-a3b.md) | yes; `<tool_call>` tools | as Flash-Next | `--vision dynamic` | with images, and FFmpeg on the machine |
| [Hy4.1-flash](hy41-flash.md) | yes; `<tool_calls>` tools | `none` or `high` (default); `low`, `medium` and `max` are `high`; a number is refused | `--vision dynamic` only | no |
| [Hy4-flash](hy4-flash.md) | yes; `<tool_calls>` tools | `none`, `low`, `medium`, `high`, `max` (all but `none` and `max` are `high`); a number is refused | `--vision dynamic` only | no |
| [Inkling 2 Mini](inkling2.md) | yes; JSON tool calls | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, or 1 to 100 | `--vision dynamic` only | no |
| [ERNIE-5.5-Flash](ernie55.md) | yes; `<ernie:tool_call>` XML tools | `none`, `low`, `medium`, `high`, `max` (`high` = `max`); a number is refused | no (text-only preview) | no |
| [Gemma 4](gemma4.md) | yes; `<\|tool_call>` tools | thinking on, or off with `none` | `--vision dynamic` only (26B A4B, 31B; the 12B pack reads text only) | no |
| [GLM-5.3-Flash](glm-5-3-flash.md) | yes; its own dialect, tools and thinking not measured | not measured | not ported | no |
| [Mistral 5 Nano](mistral5.md) | yes; `[TOOL_CALLS]` tools | `low`, `high` (default), `max`; `none` is `low`; a number is refused | `--vision dynamic` only | no |
| [Muse Glimmer 1.5](museglimmer.md) | yes; `<atem:function_calls>` tools | `low`, `medium`, `high`, `xhigh`; `max` is `xhigh`, `none` is `low`, a number the nearest | `--vision dynamic` only | yes, `--vision dynamic` |

## KV cache, slots and cards

| Model | `--kv` | Parallel slots | Cards by default | `gpu-mode peer` | `gpu-mode split` | `gpu-mode tensor` |
| --- | --- | --- | --- | --- | --- | --- |
| [Qwen3.8-Flash-Next](qwen38-flash-next.md) | fp16 (default), int8, nvfp4, k8v4, k8v5 | yes; each slot drafts | the main card alone | up to 4 cards: experts and prompt layers | up to 8 cards | refused |
| [DeepSeek-V4.1-Flash](deepseek41.md) | fp8 (default: FP8 window, FP4 compressed rows), fp16 | yes; each slot drafts | the main card alone | up to 5 cards: experts | 2 cards | refused |
| [Qwen3.8-27B](qwen38-27b.md) | fp16 (default), int8, nvfp4, k8v5 | yes; each slot drafts | the main card alone | 2 cards: the last layers of long prompts | up to 8 cards | refused |
| [Qwen4-35B-A3B](qwen4-35b-a3b.md) | fp16 (default), int8 (recommended), nvfp4; k8v4 and k8v5 are accepted and not measured | yes; each slot drafts; up to 64 (`--max-running`, default 1) | the main card alone; on a 16 GB card the experts it cannot hold in RAM | as Flash-Next (up to 4 cards) | as Flash-Next (up to 8 cards) | 2 cards |
| [Qwen3.6-35B-A3B](qwen36-35b-a3b.md) | fp16 (default), int8, nvfp4, k8v5 | yes; each slot drafts | the main card alone | refused (one card) | refused (one card) | refused (one card) |
| [Hy4.1-flash](hy41-flash.md) | fp16 (default), fp8, int8 and nvfp4 (experimental), f32 | up to 64 (`--max-running`); 2 and 4 slots measured | the main card alone | up to 4 cards: experts, STQ `v8` with `StqPeerPrefill` | 2 cards | refused |
| [Hy4-flash](hy4-flash.md) | fp16 (default), fp8, int8 and nvfp4 (experimental), f32 | up to 64 (`--max-running`), not measured | the main card alone | up to 4 cards: experts, STQ `v8` with `StqPeerPrefill` | 2 cards | refused |
| [Inkling 2 Mini](inkling2.md) | fp16 (default), fp8, int8, nvfp4 | up to 64 (`--max-running`), not measured | the main card, experts in RAM when the context needs their room | 2 cards: the experts that spill from the main card | 2 cards | refused |
| [ERNIE-5.5-Flash](ernie55.md) | fp8 (default: compressed HCA, FP8 MLA-DSA, MXFP4 indexer), fp16 | sequential (1 slot per pass) | the main card alone | up to 6 cards: experts, a block of layers each (MXFP4 and STQ `v8`) | 2 cards | refused |
| [Gemma 4](gemma4.md) | fp16 (default), fp8, nvfp4 | up to 64 (`--max-running`), not measured | the main card; the 26B A4B's experts in RAM when the card cannot hold them | refused | refused | refused |
| [GLM-5.3-Flash](glm-5-3-flash.md) | no `--kv`: the caches are fp32 | no: one sequence, the KDA state is per sequence | the main card alone; experts in RAM, with as many copies a layer as the card's free memory takes | 2 cards: experts | refused | refused |
| [Mistral 5 Nano](mistral5.md) | fp8 (default), int8 | yes, up to 64; one with `gpu-mode tensor` | the main card alone; experts in RAM, with as many copies a layer as the card's free memory takes | up to 6 cards: experts, a share of every layer each | refused | 2 cards |
| [Muse Glimmer 1.5](museglimmer.md) | fp16 (default), int8, fp8, nvfp4 | yes, up to 64 | the main card alone | refused | up to 8 cards, the main card filled first | refused |

## Options and sleep

| Model | Lossy flags | Prompt skip | Idle sleep, wake |
| --- | --- | --- | --- |
| [Qwen3.8-Flash-Next](qwen38-flash-next.md) | `--relaxed-drafting`, `--route-prior`, `--route-tail-skip` (off) | no | yes (Linux); not with `gpu-mode split` |
| [DeepSeek-V4.1-Flash](deepseek41.md) | `--route-prior`, `--route-tail-skip` (off) | yes (`--no-prompt-skip` turns it off) | yes (Linux); a second-card sleep may be refused |
| [Qwen3.8-27B](qwen38-27b.md) | none | no | yes (Linux) |
| [Qwen4-35B-A3B](qwen4-35b-a3b.md) | as Flash-Next (off) | no | yes (Linux); not with `gpu-mode split` |
| [Qwen3.6-35B-A3B](qwen36-35b-a3b.md) | none | no | yes (Linux) |
| [Hy4.1-flash](hy41-flash.md) | `--route-tail-skip`, `--route-prior` | no | yes (Linux) |
| [Hy4-flash](hy4-flash.md) | `--route-prior`, `--route-tail-skip` (off) | no | yes (Linux) |
| [Inkling 2 Mini](inkling2.md) | none | no | yes (Linux) |
| [ERNIE-5.5-Flash](ernie55.md) | `--route-prior`, `--route-tail-skip` (off) | no | yes (Linux); a second-card sleep may be refused |
| [Gemma 4](gemma4.md) | none | no | yes (Linux) |
| [GLM-5.3-Flash](glm-5-3-flash.md) | none | no | no |
| [Mistral 5 Nano](mistral5.md) | none | no | not measured |
| [Muse Glimmer 1.5](museglimmer.md) | none | no | not measured |

GLM-5.3-Flash (`glm5next`) is KDA blocks with sparse-MLA between them and an expert tier of its own; what it
answers and what it does not is on its [page](glm-5-3-flash.md), in
[Not measured](glm-5-3-flash.md#not-measured) - including its number in the [BF16 gate](../precision/quality.md) next to
the engine measured against llama.cpp over the same IQ1_S bytes, and what its expert tier does to the
reproducibility of any measurement in this table.
