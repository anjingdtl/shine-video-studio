# Upstream source and license audit

## 2026-12-19 FourBunny / JOKER141 MV 舞蹈导演资源

- [原作者模型卡](https://huggingface.co/JOKER141/H3-Dance-LoRA_Beat-Sync-Concept-Slider)和[最初权重上传提交](https://huggingface.co/JOKER141/H3-Dance-LoRA_Beat-Sync-Concept-Slider/commit/5227c902cc02eef3a619da1037bcca7cd2ac5534)。制品固定至 revision `b16583c0cac42993210d7a4465513aa55919ffc9`，分别记录源清单、完整下载校验、受管落位。
- Groove 源名 `DANCE-minimax-h3.safetensors`，155,111,592 B，SHA-256 `b671d0f9cef4f9f2400d55e73c552a7371b3eb43ddc0413c9b12f8ebdac7efa1`；Beat 源名 `Dance Beat-Sync Slider.safetensors`，38,815,752 B，SHA-256 `c80ee0a613b23b6c42a139ee12590e53183b0312863f47ea6f4c13a017c8a122`。RunningHub 对应文件实查同 SHA，正常来源仍用作者固定仓。
- 两件各 416 个 BF16 tensor，分别 rank 16 和 rank 4；都与真机受管 ComfyUI H3 Ref2VA INT8 ConvRot 底座核对 208/208 个 A/B 层组，没有形状冲突。可选下载，不随仓库或发行包分发；文件就绪与真实主采样通过分别举证。
- 适用[固定版 MiniMax H3 Community License](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/12253298adb81e36757eabebb81d2ba1c0cc70cc/LICENSE)。按其地域、用途和责任条款使用；本轮仅作本机技术验证，不宣称无条件商用、云端部署或再分发。
- [公开的单人编舞提示词方法](https://github.com/lj350201364/MiniMaxH3_Single_Dancer_Prompt_Skill/blob/3fbb1e07a977efc4df7d7644524a5e3de86b549d/SKILL.md)与[原厂参考能力示例](https://github.com/MiniMax-AI/MiniMax-H3/blob/main/skills/h3-prompt-writing/references/ref-en.txt)仅作研究参考。项目编舞规则为自主实现，无复制第三方 Skill、脚本、节点或运行时；未验证作者社群内容不作为证据。

## 2026-12-17 Tela (`sfumato-ai/tela`) v0.5.23 可选推理后端审计

- **Repository**: <https://github.com/sfumato-ai/tela>
- **Pinned release & commit**: tag `v0.5.23` (`2026-12-16T15:08:31Z`), commit `b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c`.
- **Inspected release archive (Windows x64 CUDA 13.4)**:
  - `tela-windows-x86_64-cu134.zip` (480,180,803 bytes), SHA-256 `7b345092fd3275c417b1a3fb90b2b7b94cc9ca97d015395399b573aedf60bc0a` (matches upstream `SHA256SUMS.txt` and GitHub Release digest).
  - Unpacked `bin/tela.exe` SHA-256 `de655646f8d664f0b0ccfdbffcadc7fa3e480c412a0893065a11b4cd2dc87702`, `sfumato tela 0.5.23 (abi v5)`.
- **License**: **Business Source License 1.1 (BUSL-1.1)**, Licensor `ScrapeGraphAI Inc. (d/b/a Sfumato AI)`, Change Date `2030-12-07` → `Apache-2.0`. Additional Use Grant permits personal/non-commercial use, academic/non-profit non-commercial research, or individual/entity production use with consolidated Total Finances strictly under USD \$1,000,000; excludes white-label/managed hosting for entities ≥ USD \$1,000,000 and standalone hosted model inference APIs competing with Licensor. Third-party model weights remain governed by their own licenses.
- **Reuse decision**: **External locally-bound process only; zero upstream source files or binaries bundled into Shine**. Shine keeps ComfyUI as the default video execution backend and invokes a user-bound external `tela.exe serve` strictly over loopback HTTP (`127.0.0.1`, Bearer `TELA_API_KEY`, `TELA_OFFLINE=1`).
- **Inspected source files (read-only at commit `b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c`)**:
  - `LICENSE`, `docs/cli.md`
  - `native/apps/tela/serve/routes.cpp`, `native/apps/tela/serve/jobs.cpp`
  - `native/src/engine/options.cpp` (L422-464), `native/src/models/h3/options.cpp` (L641-703), `native/src/models/relayvsr/options.cpp` (L238-361)
  - `native/src/models/h3/pipeline/encode.cpp` (L356-417), `native/src/models/h3/pipeline/inpaint.cpp` (L29-90), `native/include/tela/engine.h` (L55-130)
- **Observed interfaces & verified upstream boundaries**:
  - HTTP API (`/health`, `/readyz`, `/v1/models`, `POST /v1/videos` → `202`, `GET /v1/videos/{id}`, `GET /v1/videos/{id}/content`, `DELETE /v1/videos/{id}`, `POST /free`).
  - Standalone RelayVSR X2 over HTTP: `validate_http_upscaler_and_prompt` (`routes.cpp` L330-346) enters `standalone_up` when `model` is omitted and `upscaler` is passed (bare model ID policy, e.g. `relayvsr:x2:detail=1:interval=15:seed=0`, `requires_prompt=false`).
  - Startup-only (`HttpPolicy::deny`) flags: `--text-encoder`, `--video-vae`, `--video-vae-decode`, `--audio-vae`, `--quant`, `--device`, `--vram-budget`, `--ram-budget`, `--spill-dir`, `--models`.
  - Default preset risk: unpacked `presets/default.txt` forces `checkpoint=Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors`, `lora=pika_h3_flex_ref2va_v1_bf16.safetensors:1`, `knots=...`, `spark=on`; explicit `--checkpoint` + `--lora none` + `--steps 20` + `--spark off` is required to prevent silent recipe drift.
  - **Raw latent tail continuity gap (H5 / M3 §8.2)**: `tela_outputs` (`engine.h` L85-86) exposes raw host `latent` only in C API memory; `tela serve` `GET /v1/videos/{id}/content` (`routes.cpp` L1134-1157) only serves `variant=video` (`video/mp4`) with no raw latent tail export endpoint. `--extend` (`encode.cpp` L356-417) reads frames from the start of a clip and re-encodes through Video VAE (pixel round-trip). `--canvas` (`inpaint.cpp` L29-90) requires a full-duration `[24, T, H, W]` latent matching the entire output frame count rather than a 12-row tail bridge. Therefore, cross-shot `latent_hold` continuity and MV continuity chains remain on ComfyUI until upstream provides native raw tail-latent export and lossless head-lock injection.

## 2026-11-14 H3 资源自整备增量

审计基线 `23467957ab7e6c6b9dee10cf0d1b6db011e7dcc1`，实施分支已合入 main `10585e3d752a4496acb8222107c9a004f62752bf`。本轮复用仓库已有 `existing_installation`、`ControlledDownloader`、变体 manifest 和固定工作流，未复制第三方代码、引入新下载源或 CUDA wheel。候选资源沿用 manifest 中 `Comfy-Org/MiniMax-H3` 固定 revision `54472221d27c695fca9621b0c3ed52f06c4af707` 及其已登记的许可证链接；本轮未重新核实上游当前许可证或 SageAttention wheel。RelayVSR 权重 SHA 仍缺失，不开放自动下载或声称真机通过。详细状态见 [阶段报告](H3_RESOURCE_V2_PROGRESS_20261114.md)。

## 2026-11-08 四阶段流水线对照

基线为 `7081104a79e6758228eb98e96d74e0bb36da52f8`。本轮核对 Toonflow-app 的章节事件与分镜审阅、Huobao Drama 的集内成员资格校验、NarratoAI 的脚本解析边界和 Temporal 的 Activity 幂等合同。仓库修订、对应模块、许可证与适用范围见 [四阶段对抗审查](ADVERSARIAL_REVIEW_FOUR_STAGE_PIPELINE_20261108.md#4-高星-github-模块的可移植做法)。本轮只记录设计借鉴，产品依赖与上游代码均未变动。

## 2026-11-02 director acceptance V2 and core LLM preparation

Baseline `5b06f5e17784d899230b91a6fd6c438c7bc6e57a`. Reused this repository's
SetupPanel approval contract, FastAPI routes, lifecycle state machines, Gateway,
SecretStore and provider/role routing. No external source code copied, model or
workflow pin changed, or existing ComfyUI modified. The shared LLM form was
extracted from SettingsPanel, not copied from a third-party product.
Playwright 1.64.1 is a temporary test-only overlay; it is not an application
runtime dependency. Browser fixtures explicitly isolate external OS/service
ports and use synthetic bytes, never real-H3 or real-provider acceptance.
See [V2 acceptance](FINAL_DIRECTOR_WORKBENCH_ACCEPTANCE_V2_20261102.md).

## 2026-11-02 existing-installation detection repair

Baseline `351067f`: independently implemented bounded filesystem discovery and pinned-file cache import.
Reused only this repository's `ControlledDownloader.valid`, deployment catalog and isolated installer contracts.
No upstream code copied, dependencies added, pinned revisions changed, or existing ComfyUI code executed.
Runtime adoption is not inferred from discovery; source/node licensing and existing managed installation gates remain.
Validation and limits: [repair report](EXISTING_COMFYUI_FIX_20261102.md).

## V1.1 recheck (2026-10-21)

Re-read the official SKILL.md, base-en.txt and ref-en.txt through the GitHub connector at the
same exact `d21241f0a4b3acbb34c97dae47fa417b7065e438` revision. Independently fetched those
fixed public URLs into memory and recomputed SHA-256: all three matched the digests below.
Also re-read the pinned README and recorded Git blob SHA
`bdfd2473d24434599913d8d9edb9b96a6dc13603` and SHA-256
`7964f3044d3c7efaa054bb823644ad98cf9ea43389f994c51e08977822f16bac`.
Capability limits cite its System Overview / Model Variants tables as OFFICIAL_H3,
separately from Shine policy and local workflow evidence.
Git blob SHAs are now recorded in `shine/h3/rulebook.py`; source section locators accompany
the independently authored rules. No official guide text, upstream implementation, GPL
plugin, model weight or example workflow was copied into this V1.1 distribution. The raw
documentation redistribution license is still unconfirmed. Import of legally acquired
bytes is local-only, user-initiated and hash-checked. No upstream code is reused in V1.1.
Actual workflow/node/checkpoint compatibility and all H3 inference remain PENDING_LOCAL_H3.

Read-only source review on 2026-10-20. Each revision below is the exact shallow-clone `HEAD` inspected. No upstream code, model weights, generated media, prompts, example workflows, or user data were copied into Shine.

## `qiukaihui/comfyui-auto-drama`

- Repository: <https://github.com/qiukaihui/comfyui-auto-drama>
- Inspected commit: `362c8fd860bbbafda4b504de4f7bbe0c9a3d0d24`
- License: the checked-in root `LICENSE` is MIT.
- Inspected code: `console/batch_console.py`, `console/chain_daemon.py`, `workflows/build_api_graphs.py`, and `workflows/assemble.py`.
- Observed interfaces: the console builds API graphs from workflow templates, uploads image references through ComfyUI `/api/upload/image`, submits jobs through `/prompt`, checks `/queue` and `/history`, and downloads outputs through `/view`. Its independent daemon polls the console every 20 seconds and advances waiting chain segments. The console also keeps its own local SQLite task state.
- Reuse decision: **reference only; no files copied**. Shine owns its own job state and ComfyUI adapter boundary. Reusing the console would add a second state store and its submission/retry behavior would need redesign around Shine's durable intent and reconciliation records.
- Risk: this project contains image-generation endpoints and code (`image_gen`, `boogu_generate`, related configuration and helpers). That path is outside Shine's approved-asset policy and is excluded. The current branch also has a Ref2VA-to-FL2VA model fallback when a selected checkpoint is missing; Shine must fail closed instead of silently changing the requested generation mode.
- Verification: the above source paths and the MIT license were read at the inspected commit; no upstream tests or workflows were executed because no code is imported.

## `civilcoco/ComfyUI-MiniMaxH3-Myang`

- Repository: <https://github.com/civilcoco/ComfyUI-MiniMaxH3-Myang>
- Inspected commit: `78d6792bd8415fbf45c5f4daaa7aa12627787492`
- License: repository README and `pyproject.toml` identify the node code as **GPL-3.0-only**. Its README says the continuity implementation includes GPL code adapted from `ComfyUI-H3-Motion-Context`; `THIRD_PARTY_NOTICES.md` records its upstream boundaries.
- Inspected code: `agent_media.py`, `agent_nodes.py` LLM configuration routes, `tools/build_director_workflow.py`, `tools/build_loop_workflow.py`, `example_workflows/Minimax_H3_Myang_Director_CN.json`, and `example_workflows/Minimax_H3_Myang_LongVideo_CN.json`.
- Observed interfaces: the package exposes ComfyUI custom nodes and registers local routes under `/minimax-h3-agent/` for skills and LLM configuration. Its Director workflow keeps per-shot media lists and maps editor references to H3 labels; the README documents segmented continuation, temporal context, trimming, and AV joining.
- Reuse decision: **license isolation**. Do not copy or link GPL implementation files into Shine's source distribution. A separately installed, optional ComfyUI plugin may be evaluated later through ComfyUI's documented workflow/API boundary after distribution-specific license review. No Myang code or workflow was copied.
- Compatibility and risk: its Director expects the plugin, supported ComfyUI nodes, checkpoints, and any optional enhancement packs to be installed locally. Its prompt/media labels and continuation machinery are useful references, but they do not replace Shine's approval ledger, frozen style version, task lease, or external submission reconciliation.
- Verification: source/notice/license metadata was inspected; optional GPU nodes and real workflows were not installed or executed.

## `benjiyaya/Calliope`

- Repository: <https://github.com/benjiyaya/Calliope>
- Inspected commit: `858569cb100eb620e21ec184d50bffd2ba53c785`
- License: the checked-in root `LICENSE` is MIT.
- Inspected code: `calliope-backend/src/calliope/agent/llm.py`, `agent/harness/orchestrator.py`, and `agent/harness/registry.py`.
- Observed interfaces: `LLMClient` accepts a configurable `base_url` and model and sends OpenAI-compatible chat-completion requests. The runtime plans work and invokes a registry of project-scoped tools; the registry filters tools by session origin and user approval policy. The wider checkout also contains its own ComfyUI worker and application subsystems.
- Reuse decision: **architecture reference only; no files copied**. Shine's `ProducerAgentRuntime` accepts an injected structured-model port and returns Pydantic-validated `ShotSpec` data. It has no database handle or tool registry. A broader Agent/LLM integration remains future work; Calliope is not a Shine runtime dependency.
- Compatibility and risk: adopting its runtime or worker would create a second orchestration path and broaden the permissions surface. Shine will retain one job state machine and add only explicit, reviewed tools and provider profiles.
- Verification: the listed source and root MIT license were inspected; Calliope services and its test suite were not installed or executed.

## `MiniMax-AI/MiniMax-H3`

- Repository: <https://github.com/MiniMax-AI/MiniMax-H3>
- Inspected commit: `d21241f0a4b3acbb34c97dae47fa417b7065e438`
- Code/license scope: this GitHub source snapshot has no checked-in root `LICENSE` file. Its README links the H3 model/checkpoint terms to the separate **MiniMax H3 Community License Agreement** hosted with the Hugging Face model. Review that agreement before model download or redistribution; the code repository, model weights, ComfyUI nodes, and generated media have distinct licensing scopes. No official source or prompt guide was copied into Shine.
- Inspected material: `README.md`, `skills/h3-prompt-writing/SKILL.md`, `skills/h3-prompt-writing/references/base-en.txt`, and `skills/h3-prompt-writing/references/ref-en.txt`.
- Observed contracts: the skill requires base mode fields `integrated_multimodal_description`, `overall_soundscape`, and `non_diegetic_music`; Ref2VA uses six ordered sections and stable `<Subject N>`, `<Picture N>`, `<Video N>`, and `<Audio N>` labels. The README states 4–15 second outputs at 24 FPS; Ref2VA limits of 9 images, 3 videos, 3 audio clips, and 12 mixed files; local H3-Base produces 768p-class output, while the complete 2K workflow uses H3-Context-IR and H3-Regenerate-2K services.
- Prompt source digests at the inspected commit: `SKILL.md` SHA-256 `a7000443588ca3f145e3b3fd8900f14e0325dc460bd811268fac89a9dc8e56d0`; `base-en.txt` `2cfebc096a6e08370f288d468d90b60f7f9bcb938f94bf090816e910e48e75fc`; `ref-en.txt` `1e574f356716ad55612247ffb7bbccbcdb484ad96599d63c7dca1af186b1fab7`.
- Reuse decision: **authoritative reference; implemented as a format contract, not copied code**. Shine's `H3PromptCompiler` pins the inspected commit, skill/rule hashes, and official base/Ref2VA section names and label families. It does not copy upstream text into the runtime or embed a "universal suffix". The compiler is deterministic and tested offline; real H3 output quality remains `PENDING_LOCAL_H3`.
- Local validation: **PENDING_LOCAL_H3**. No weights were downloaded and no GPU, ComfyUI instance with H3 nodes, real prompt execution, or real generated output was tested in this build. The real H3 API workflow mapping is `BLOCKED` until the user exports their own workflow JSON.

## Shine license decision

The initial Shine repository contained only project-authored planning documents and no source license. M0 adds an MIT license for the original Shine code because this implementation copies no upstream code. The separate MiniMax H3 model terms and the GPL-only plugin boundary remain applicable to their own components; this choice does not grant rights to those components.


## V1.2.1 local read-only integration check (2026-10-21)

Inspected the installed ComfyUI checkout at commit
`b0b743566f65daafc423b4fea8a2fbda94b3384a`; the inspected file
`comfy_extras/nodes_minimax_h3.py` is clean relative to that checkout and has SHA-256
`5999ed8c22b13c8251084c0629fd82137d2fb52b55106abfc73bf5cafc73841d`.
Read only the ReferenceToVideo autogrow schema/bounds and AddGuide schema/conditioning
behavior. No upstream source or full-text guide was copied. No ComfyUI file, model,
workflow or cache was modified. AddGuide's existence is not HARD_FRAME_ANCHOR acceptance.
Static validation checks the actual 9 image / 3 video / 3 audio bounds. Dynamic graph
expansion stays disabled; video transfer and hard continuity stay pending real testing.
The previous V1.1 acceptance claims above remain historical and are superseded for current
local Ref2VA scope by H3_REF2VA_V1.2.1_FINAL_CLOSEOUT.md. No license conclusion was expanded.

## 2026-10-25 local review models

- [unsloth/Qwen3-VL-4B-Instruct-unsloth-bnb-4bit](https://huggingface.co/unsloth/Qwen3-VL-4B-Instruct-unsloth-bnb-4bit),
  source revision `24b9da6f9f8fddac102e2240fa0d073f98c65b75`; model card declares Apache-2.0.
  Existing local safetensors SHA-256 `69c94bb8382216e327c6a08064497609042d69baeeea6540348a8770f43c417c`,
  4,298,914,465 bytes, matches upstream LFS metadata. No weights downloaded or copied into Git.
- [openai/whisper-tiny](https://huggingface.co/openai/whisper-tiny), revision
  `169d4a4341b33bc18d8881c4b69c2e104e1cc0af`; model card declares Apache-2.0.
  Existing safetensors SHA-256 `7ebd0e69e78190ffe1438491fa05cc1f5c1aa3a4c4db3bc1723adbb551ea2395`;
  matching tokenizer/configuration files fetched at that revision into an ignored acceptance directory.
- A separately installed Transformers 4.57.6 / tokenizers 0.22.2 overlay supports the existing Qwen3-VL
  model without replacing the installed ComfyUI runtime packages. `local_review_server.py` is original
  Shine adapter code using library APIs; no upstream implementation or full-text guide was copied.
- These source/license facts are an audit, not a human grant for asset rights, voice cloning,
  master promotion, production workflow publication or complete audiovisual acceptance.

## 2026-10-25 Qwen SDK role separation

Read official distribution metadata for [qwen-tts 0.1.1](https://pypi.org/project/qwen-tts/0.1.1/)
and [qwen-asr 0.0.6](https://pypi.org/project/qwen-asr/0.0.6/): they pin Transformers 4.57.3 and
4.57.6 respectively. The exact wheel SHA-256 digests are
`11a290d8dabc7ef91a90c54478c8ab19b3edb1d85c0882313721892bdc4af15d` and
`b9c55a38413298f3a990a4475467399daec6e8f4172363053fc42e2166c2dfd3`.
Both were installed from PyPI only into separate ignored dependency directories, sharing the existing
unmodified Torch runtime. Original Shine stdin adapters use their public SDK APIs; no upstream source
or guide was copied into the repository. No package install status or human approval was fabricated.

Official model-card metadata was inspected at these exact model revisions; Apache-2.0 is the
declared card license, not an asset/voice-cloning permission grant:

| Model | Revision | Planned bytes |
| --- | --- | ---: |
| Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign | `5ecdb67327fd37bb2e042aab12ff7391903235d3` | 4,520,162,313 |
| Qwen/Qwen3-TTS-12Hz-0.6B-Base | `5d83992436eae1d760afd27aff78a71d676296fc` | 2,516,104,532 |
| Qwen/Qwen3-ASR-0.6B | `5eb144179a02acc5e5ba31e748d22b0cf3e303b0` | 1,880,618,159 |
| Qwen/Qwen3-ForcedAligner-0.6B | `c7cbfc2048c462b0d63a45797104fc9db3ad62b7` | 1,840,070,940 |

LFS hashes/sizes came from pinned Hugging Face metadata; small metadata files were read from the
same official revision and checked against Git blob identities before calculating SHA-256.
These are pending installation proposals. SDK import success is not checkpoint execution or voice acceptance.

## 2026-10-26 T2VA source preparation (no model execution)

Inspected Comfy-Org/workflow_templates commit `67984637eefcd4825dcf5c134e39034785be1682`,
`templates/video_minimax_h3_t2v.json` blob `b99a270eadd74c371c3c4facd9322da6a99ca4db`.
The repository LICENSE blob `ec6ae8a4821329f417a3e74e6dd108f499d08290` declares MIT.
The original template and LICENSE are in ignored local evidence, not bundled guides or third-party runtime source.
The API draft follows its native false branch, 20 steps, Base FL2VA INT8 ConvRot, no Turbo LoRA or first/last frames.
Native 1344x768 and five seconds are explicit draft choices; structure checks do not verify an actual render.

Comfy-Org/MiniMax-H3 revision `e5eb578a89295337b8ff433a035929ce0279e0b6` identifies the missing
`diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors`, 20,970,379,616 bytes,
SHA-256 `e889202c41dafb67b10d67b97f0d8541508036a6090af23425a5c2615d03c47a`.
Its card declares the custom MiniMax H3 Community License, not MIT/Apache-2.0.
The linked MiniMaxAI/MiniMax-H3 LICENSE was independently pinned at revision
`42ed227ee7df40d41602854ae760620d6eb651fe`, Git blob `c389b45855337ccec8ddeb389f4fe902abcd0b19`,
SHA-256 `59b99642b95ea21630e311198ddbfffbfe05aadba0c2f5d884cbdf4efcc90f44`.
No acceptance of those terms, download approval, model execution or modification of original ComfyUI is inferred.


## 2026-10-26 Qwen installation/runtime follow-up

The four pinned Qwen packages above completed 42 exact file size/SHA-256 checks under plan
`9a844b71-c4e1-48f8-9e1a-41ddb3bbf635`. Actual isolated SDK design, clone, new-utterance synthesis,
ASR and alignment ran and exited; no original ComfyUI dependency was upgraded. Windows torch import
required standard username environment variables; business secrets remain excluded. Model outputs
include a preserved zero-duration alignment failure. A separately hashed same-utterance tempo derivative
passed real text/timing checks; no model timestamp was fabricated and no human voice-quality approval is inferred.
See `docs/evidence/local-closeout-20261025/real-qwen-sdk-and-alignment.json` for exact scope and limits.
The fixed T2VA model/license proposal is being downloaded under explicit delegated operator authority for
local research only; neither Apache/MIT licensing nor real T2VA render acceptance is inferred.


## 2026-10-26 native review file identity preparation

Re-read the fixed Hugging Face repository trees for the two local review revisions above.
All 13 declared upstream Qwen3-VL files and 12 declared upstream Whisper files matched
existing local sizes and upstream LFS SHA-256 or Git blob SHA-1. The local VLM
`configuration.json` and Whisper `source-audit.json` are not files in those fixed trees;
they are excluded from the proposed pinned install scopes, without editing the originals.
The ignored proposals have not yet been registered or installed as native capability
packages. Canonical executor file identities additionally include checked relative names,
SHA-256 and actual byte sizes; they are independent of the old supplied manifest label.
No model source, license conclusion, master-asset grant or human acceptance was expanded.


## 2026-10-26 stronger local VLM candidate and sharded loading

The existing pinned 4B bitsandbytes model was withdrawn from production capability matching
following recorded real false-positive/false-negative style, identity and continuity controls.
Do not reinterpret its old basic calibration as broader semantic acceptance.

The official `Qwen/Qwen3-VL-8B-Instruct-FP8` candidate is pinned to
`9cdc6310a8cb770ce18efaf4e9935334512aee45`; the fixed model card declares Apache-2.0.
The complete upstream file tree lists 13 files totaling 10,605,572,552 bytes.
Weight shards have upstream LFS SHA-256
`e2dea2e85e643ef7045c31a485a426631a1e0a84e463f8b2c7e9c6682a06eafd` and
`3dc64ec934af27a7007d265014e907aff9e16658d409e5cd4cf79869bf2bd8c1`.
Metadata is checked against the fixed tree's Git blob IDs before deriving install SHA-256 values.
Source: https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-FP8/tree/9cdc6310a8cb770ce18efaf4e9935334512aee45

RTX 5080 / 16,303 MiB and the existing isolated Transformers/Triton FP8 adapter were inspected.
14,000 MiB is an ESTIMATED admission budget, not measured consumption or proof the model fits.
No new dependency source is copied into this repository; model files stay in the isolated ignored directory.
Model installation, actual execution, complete adversarial calibration and production publication remain
separate gates. No production-role substitution, new asset, rights claim or human review is inferred.

The owned local executor previously required a monolithic `model.safetensors` file. It now also accepts
a hash-verified `model.safetensors.index.json` only when every declared shard exactly matches the
index's weight map. Missing/unverified/extra shards and mixed monolithic/indexed weights are rejected.
The index and all shard bytes enter the canonical executor identity and cold-load checks.
Nine added structural counterexamples first failed; 44 targeted executor/runtime/offline tests pass after the fix.
These use synthetic bytes, not model inference.

## 2026-10-27: isolated structured review decoder

`lm-format-enforcer`0.11.3 and `interegular`0.3.3: MIT, fixed wheel URLs/SHA-256 and all 37 installed file hashes pinned in `config/review-decoder-lock.json`. Dependencies pydantic/packaging/PyYAML already existed in the separate ML runtime; no third-party source copied into main project, no global environment/model weights changed. Primary sources: https://github.com/noamgat/lm-format-enforcer and versioned PyPI metadata. Qwen tokenizer CPU compatibility passed; numeric ranges are not fully grammar-enforced, so application QC validation remains mandatory. GPU quality/runtime acceptance is separate and pending.
## 2026-10-28: ComfyUI handoff interface investigation

The installed ComfyUI checkout reports commit `b0b743566f65daafc423b4fea8a2fbda94b3384a`,
version 0.39.0, with a GPL-3.0 license file. Read-only inspection found that both
`/prompt` and `/api/prompt` ultimately use the same `PromptQueue.put` method, and that
queue insertion and queue snapshots use the queue's own lock. An optional self-authored
adapter is being developed separately under `integrations/shine_comfy_handoff`; no
ComfyUI source was copied. It is not installed in the user's instance or registered
as a validated production component. Distribution or combined-use license obligations
still require legal review. Other installed extensions may bypass or replace this guard;
the adapter alone is not proof of exclusive ownership or safe process termination.

Windows API 参考（2026-10-29）：[Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)、[OpenJobObjectW](https://learn.microsoft.com/en-us/windows/win32/api/jobapi2/nf-jobapi2-openjobobjectw) 和 [Job Object Security and Access Rights](https://learn.microsoft.com/en-us/windows/win32/procthread/job-object-security-and-access-rights)。命名 Job 可由其他进程按权限打开，kill-on-close 仅在最后一个句柄关闭时触发；因此只读检查应及时关闭句柄，不能把监督进程退出直接等同于资源已释放。本项目自行实现调用，未复制第三方代码；实际 Worker 接入和 ACL 边界尚待验证。

## 2026-10-31: new-machine deployment catalog pins

New-machine deployment requires a versioned material catalog. All pins below were
read from the upstreams' own published metadata on 2026-10-31 and recorded under
`config/deployment/_upstream-pins/` (archives/tools/wheels/models). Nothing was
copied into Shine source; source archives are installed as isolated ComfyUI
instance trees under the existing controlled installer, never linked into the
main project. No large model weights were downloaded; HF LFS metadata
(SHA-256/size) and small non-LFS files (bytes downloaded and hashed) provide the
recorded digests.

### Source archives (installed as isolated instance trees, never copied into Shine)
| Component | Pinned revision | License (checked) | Verification |
|---|---|---|---|
| Comfy-Org/ComfyUI (v0.39.0 line) | `b0b743566f65daafc423b4fea8a2fbda94b3384a` | GPL-3.0-only | codeload zip downloaded, SHA-256 recorded |
| kijai/ComfyUI-KJNodes | `ab72eda7ffad6280422d71ab7d54d3fb87c0ba18` | GPL-3.0-only | same |
| Kosinkadink/ComfyUI-VideoHelperSuite | `4d907bee61e92c2e65af3bd6383a4e4d356126d1` | GPL-3.0-only | same |
| Jalen-Brunson/ComfyUI-MiniMax-H3-PDD-Acc | `311a65dd53832d8a5f8177a9d5fb923c09e35a90` | Apache-2.0 | same |
| kijai/ComfyUI-SolAttn_triton | `26d816ebd4f1e43a2c6e4d4759be3137f10a7a73` | Apache-2.0 | same |
| LBH-123-AI/Comfyui_Minimax_h3_latent_Upscaler | `40316cf008b2fd8663263270669eb4da23f89d2c` | MIT | same |

KJNodes/VHS/ComfyUI
stay GPL-isolated: they are downloaded and installed into the isolated ComfyUI
instance only, exactly like the Myang plugin boundary. The PDD weights load from
`models/pdd_acc` (verified against the pack's own `nodes.py`), so the isolated
BIND_MODELS families now include `pdd_acc`.

### Wheels (93, Windows py3.12, 4.2GB)
Full dependency closure compiled with `uv pip compile --python-platform windows
--python-version 3.12 --generate-hashes`; per-package win/cp312 (or abi3 /
py3-none) wheel digests fetched from PyPI JSON and cross-checked against the
compiled lock hashes. torch/torchvision/torchaudio 2.7.1+cu128 pins come from
the official cu128 index anchors (`download-r2.pytorch.org` CDN hashes). All 93
digests are real upstream-published values; no hash was computed from partial
bytes. qwen-asr/qwen-tts SDKs are excluded from the closure (sdist-only `sox`,
gradio); they remain optional manual voiceops overlays.

### Models (7 components, 56.5GB planned)
| Component | Repo @ revision | License (checked from card metadata) | Planned bytes |
|---|---|---|---:|
| Ref2VA UNet pruned INT8 ConvRot | Comfy-Org/MiniMax-H3 @ `e5eb578a89295337b8ff433a035929ce0279e0b6` | minimax-h3-community-license | 20,970,379,616 |
| Text encoder nvfp4/awq (its own pinned quantized form) | same | minimax-h3-community-license | 15,687,142,551 |
| video VAE fp16 + audio VAE fp32 | same | minimax-h3-community-license | 5,813,063,304 |
| h3-realism-people LoRA | fal/MiniMax-H3-Realism-People-LoRA @ `039cc8579d7aa357a882d7f4111b25da4f72dccc` | minimax-h3-community-license (card) | 131,229,656 |
| PDD Acc 8-step (original alibaba-pai keys) | alibaba-pai/MiniMax-H3-Acc-LoRAs @ `335001fb9e5455d68a0caa18ec2e319072150328` | minimax-h3-community-license-agreement (card) | 1,372,450,680 |
| Qwen3-VL-8B-Instruct-FP8 (VLM review) | Qwen @ `9cdc6310a8cb770ce18efaf4e9935334512aee45` | Apache-2.0 (card) | 10,605,572,552 |
| Qwen3-ASR-0.6B (ASR review) | HF tree read at `5eb144179a02acc5e5ba31e748d22b0cf3e303b0` | Apache-2.0 (card) | 1,880,619,678 |

Card license names were read from the HF card metadata (`expand[]=cardData`) at
the pinned revisions; community-license cards link the MiniMax H3 Community
License. These are source/license facts, not rights approval, download approval,
or human quality acceptance.

### Tools (bootstrap manifest)
uv 0.9.5 (GitHub release digest), Node 20.19.5 (SHASUMS256.txt), PowerShell
7.4.12 (GitHub release digest), FFmpeg 8.1.3 BtbN build pinned at tag
`autobuild-2026-10-31-12-59` (GitHub release digest). Downloaded archives are
verified by SHA-256 + exact size before extraction; user-level install, no
system-wide changes.

The vendored `shine_h3_sampling_mode.py` is project-authored (operator's own
file), verified byte-identical in its code body to the original on the
developer machine; no third-party code is involved.


## 2026-11-01 审片服务 wheel 补齐

固定来源为 PyPI 各版本 JSON（https://pypi.org/pypi/{name}/{version}/json），记录实际发行 wheel URL、大小及 SHA-256 至 config/deployment/_upstream-pins/wheels.json；生成目录同时更新。新增 fastapi 0.116.1、httpx 0.28.1、uvicorn 0.35.0、starlette 0.47.2、anyio 4.9.0、h11 0.16.0、httpcore 1.0.9、sniffio 1.3.1、click 8.2.1、python-multipart 0.0.20。仅补入受控下载清单，没有复制第三方源码或下载模型。

Qwen-ASR SDK 完整构建/安装闭包仍未验收；不将上述服务依赖补齐称为 ASR 已可运行。详见 NEW_MACHINE_DEPLOYMENT_FIX_20261101.md。

### 2026-11-01 后续：SDK 固定闭包与实际安装

新增 51 个精确发行包，总输入 154 个，实际大小/哈希全部核验。`review-runtime-metadata.lock` 是 Windows CPython 3.12 元数据解析证据，不替代实际 cu128 文件钉点；`review-runtime-audit.json` 保存从已校验发行包中读取的许可证元数据、依赖元数据及其哈希。sox 1.5.0 的 BSD-3-Clause 源包采用受控离线构建；其产物身份、包输入和构建命令进入原安装尝试审计。未将任何第三方源码收编到项目源码树。

2026-11-28：`review-runtime-metadata.lock` 的源输入清单（生成该锁的精确版本列表）从本机验收目录迁入同目录的 `review-runtime-metadata.in`，与原文件逐字节一致（SHA-256 `211779b83bb57594f90add4fb4899bcab83f412cc69777e4a3ba268b1d8c7aa9`）。锁文件未改动；其头部由 uv 自动生成的命令记录里的 `.local-acceptance/...` 路径是生成当时的位置，仓库不再依赖该目录。

PyTorch 官方索引 https://download.pytorch.org/whl/cu128/torch/ 明确链接 download-r2.pytorch.org 的 2.7.1+cu128 Windows CPython 3.12 wheel；三个 CUDA 包仍保留原精确版本和 SHA-256，只统一目录/安装器主机校验规则。

soynlp 0.0.493 的已校验 wheel 自报 License=UNKNOWN。另核验上游 LGPL v3 许可证，精确 revision=264a05c96f0ccd1961f1a669a9df132076a67a15、文件哈希和 47/51 个 Python 文件对照结果见审计 JSON。四个文件未与该历史快照逐字节吻合，未把该快照冒称为发布 wheel 的完整源码身份；发布输入的身份仍是 PyPI wheel 的精确哈希。soxr 是 LGPL-2.1-or-later；这些依赖只在单独安装环境中使用，没有复制 GPL/LGPL 源码到主项目。该记录不构成额外的发行授权结论。

完整 SDK 安装与 pip check/类导入验证已通过，真实权重加载仍 NOT_RUN。下载主机拒绝和 setuptools vendor 元数据误判的原始失败日志均保留于 .local-acceptance/new-machine-goal-20261101/，修复后使用相同已验证输入重验。


## 2026-11-03 分镜交接与制作入口修复

在本仓库 `0aa6246` 的既有 Gateway、FilmAgentDispatcher、人物绑定、React 工作台上修复；没有引入或复用第三方源码，没有变更上游节点、工作流或许可证边界。验证与实机限制见 WORKBENCH_HANDOFF_FIX_20261103.md。


## 2026-11-05 Qwen-Image-2.1 文生图（导演 AI 素材准备）

基线 `bff25ad`（分支 `codex/director-ai-material-preparation`）。本节记录本机 AI
素材准备所使用的上游工作流模板、节点、权重与许可。没有复制任何第三方源码进本仓库，
没有改动既有 H3 钉点，也没有把权重打进发布包。

### 工作流模板（官方 ComfyUI 文生图模板）

- 来源：<https://github.com/Comfy-Org/workflow_templates/blob/main/templates/image_qwen_image_2_1_t2i.json>
- 固定 commit：`9fae1041be7ecb53bbd7c06533c80aa038f4af93`（2026-09-30，"Qwen Image 2.1: Update PE settings (#1298)"，
  经 GitHub commits API 按 path 查询得到，是该文件最近一次变更）
- 文件：78,494 字节，SHA-256 `5f2b50eeaf27e56a45456681ad5319df1ae51243d9653ac3f92c7dc05d1e1503`
- 已核验：按固定 commit 取回的字节与 `main` 分支当次取回的字节逐字节相同（`cmp` 通过）。
  执行仍只认固定 commit，漂移的 `main` URL 仅作发现入口。
- 格式：**UI 工作流 `version 0.4`，含 1 个 subgraph 实例**（外层节点 `459`，类型
  `c291ceec-b98f-4751-9d0b-7bc288f27b30`，名称 "Text to Image (Qwen Image 2.1)"）。
  UI JSON 不能直接提交 `/prompt`；必须展开子图并转成 API 图后再固定 hash。
- 声明的最终输出节点：外层 `461` `SaveImageAdvanced`（输入 `images` ← 子图输出 `IMAGE` ← 内层 `457` `VAEDecode`）。
- **必须排除的预览节点**：内层 `472` `PreviewAny`。它只把提示词字符串透传给
  `TextEncodeQwenImage21.prompt`，不是图片输出；取图只认 `461`，任何"遍历 history 取第一张
  type=output"的实现都会引入歧义。

### 模板节点与本机可用性（已核验源码存在）

本机既有安装 `F:\AIGC2026\ComfyUI_Mie_2026_V8.0_Base\ComfyUI`，ComfyUI `v0.39.0`，
git commit `b0b743566f65daafc423b4fea8a2fbda94b3384a`。模板所需节点全部已在该版本
**核心 `comfy_extras`** 中，无需安装任何自定义节点包，因此不需要为兼容性升级或隔离 H3 环境：

| 节点 | 本机源码文件 | 文件 SHA-256 |
| --- | --- | --- |
| `TextEncodeQwenImage21`、`QwenImage21Cache` | `comfy_extras/nodes_qwen.py` | `61a5e27f90bb786cd4f6e76ee86920582ffef2ee3e65cde7b2278c7171c559e8` |
| `TextGenerate` | `comfy_extras/nodes_textgen.py` | `36f219001683e4227cef164506360859740107ba6f6c09477d6171bccc548d3b` |
| `SaveImageAdvanced` | `comfy_extras/nodes_images.py` | `7ba09d1d52b34405eb261f7a91b1cd1de37de28ced4f59f077d42d5925d1bd8c` |
| `ComfySwitchNode` | `comfy_extras/nodes_logic.py` | `e565280ed7afb89c46857ed332f11a45e7dfbf80a94c721fb977b4232d74e4f8` |
| `ResolutionSelector` | `comfy_extras/nodes_resolution.py` | `32549929a0b774cb3fe3bee3ae9a704a59c1e0952997ee2260617b33749f9292` |
| `PrimitiveStringMultiline`、`PreviewAny` | `comfy_extras/nodes_primitive.py` | `58c1a304ea206850ab76c8f572afb7d3ebbd405106108b894428ca1150d464d2` |
| `UNETLoader`、`CLIPLoader`、`VAELoader`、`EmptyLatentImage`、`VAEDecode`、`KSampler` | ComfyUI 核心节点 | 随 `v0.39.0` |

`TextEncodeQwenImage21` 的实机输入（源码 `nodes_qwen.py:111-141`）：`clip`、`prompt`、
`negative_prompt`、`vae`(可选)、`resolution`(默认 1024，0–4096，步长 32)、`images`
(Autogrow `image_1..image_16`，可选)。输出 `positive`/`negative`/`latent`。本轮首版为纯文生图，
不绑定 `images`，因此 `vae` 槽留空（模板中该槽本身未连线）。

### 模板审计出的基线参数（不是猜测，来自模板 widget 值与子图输入顺序的确定映射）

子图 18 个输入按序为 `prompt, switch, thinking, max_length, negative_prompt, cfg, steps,
width, height, scheduler, scheduler_1, seed, unet_name, clip_name, vae_name, clip_name_1,
device, dtype_1`；外层 `459` 的 widget 值按同一顺序给出：

| 参数 | 模板值 | 实际落点 |
| --- | --- | --- |
| `switch` / `thinking` | `false` / `false` | **提示词扩写（PE）关闭**，`ComfySwitchNode` 取 `on_false`，用户提示词经 `PreviewAny` 原样进入 `TextEncodeQwenImage21.prompt` |
| `cfg` | `1` | `KSampler.cfg` |
| `steps` | `25` | `KSampler.steps` |
| `scheduler`（COMBO） | `euler` | `KSampler.sampler_name`（模板命名与落点错位，已核对连线） |
| `scheduler_1`（COMBO） | `simple` | `KSampler.scheduler` |
| `seed` | `447606998181262` | `KSampler.seed`；**48 位**，因此台账 seed 列必须是 BIGINT |
| `width`/`height` | 由外层 `13` `ResolutionSelector`（`1:1 (Square)`）连到子图 → `EmptyLatentImage` | 1024×1024 |
| `max_length` | `4096` | `TextGenerate.max_length`（PE 关闭时不生效） |
| `negative_prompt` | `""` | `TextEncodeQwenImage21.negative_prompt`（图支持独立 negative，可用于 `avoid`） |
| `device`/`dtype_1` | `auto` / `default` | `QwenImage21Cache` |

PE 默认关闭这一点对本产品是决定性的：服务端用确定性模板追加构图规则，若 PE 打开，
模型会先改写提示词，确定性就不成立。本轮保持 `switch=false`。

### 权重来源与许可

模板引用的四个文件名**不在** Qwen 官方仓库中，官方仓库发布的是 diffusers 分片格式。
它们的权威来源是 ComfyUI 官方转换仓库（与本机既有 H3 `int8_convrot` 权重同一发布方
`Comfy-Org`）：

- 仓库：`Comfy-Org/Qwen-Image-2.1`，固定 revision `aacf31a6d48e707f352ecba714cee0680da3479b`
- 下表 SHA-256 取自该 revision 的 HF LFS 元数据（LFS `oid` 即文件内容 SHA-256）

| 文件 | 字节 | SHA-256 | 是否必需 |
| --- | --- | --- | --- |
| `diffusion_models/qwen_image_2.1_int8_convrot.safetensors` | 7,256,783,064 | `cb74113cb03faecd79611b01fd7fd642f0aa60d6f0b95086abee214d75eaa57d` | 必需 |
| `text_encoders/qwen3vl_8b_int8_convrot.safetensors` | 9,350,798,360 | `8bfd0f6e12abf2d2d697ecc888e5e90b0d6741d6708f05799f53afa560452e8f` | 必需 |
| `text_encoders/qwen3.5_9b_qwen_image_2.1_pe_t2i.int8_convrot.safetensors` | 9,471,072,252 | `9182abae56fe05459840a86d22abd21f972061c92fce032630af680c8c5178d3` | **不需要** |
| `vae/qwen_image_2.1_vae_bf16.safetensors` | 675,509,688 | `bb21f7473051e1ac368515dd3f2e15cd44d7a11748ee8823e1ddca3e4876b7c9` | 必需 |
| **必需合计** | **17,283,091,112（16.10 GiB）** | | |

**第四个文件（提示词扩写编码器）本产品不安装**：模板出厂 `switch=false`，而 `ComfySwitchNode`
的两个分支都是 `lazy=True`，`check_lazy_status` 只在开关为真时才请求 `on_true`。
既然 PE 关闭（见上节，本产品的确定性模板要求它关闭），该分支永不被求值，API 图里也没有它。
留下这份 9.47 GB 权重只会让 ComfyUI 把它列为可选模型并可能被误选，而且本机那份下载不完整
（9,370,058,752 / 9,471,072,252），故已从 `models/` 删除。上表的「不需要」一行保留它的
字节数与 SHA-256，作为该 revision 的事实记录，不是安装清单。

产品侧的安装清单是 `config/deployment/qwen-image-2.1-windows-x64.json`（3 个必需权重，
逐文件钉死 SHA-256 与字节数，标注研究用途），走既有受控安装路径；
`backend/tests/test_image_installation_catalog.py` 锁住「目录与工作流钉点逐字节一致」。

官方模型仓库（许可与出处，不作为 ComfyUI 单文件权重的来源）：

- `Qwen/Qwen-Image-2.1`，revision `d26bb61231c349cf6b7896fa83353113880e1ba3`，
  lastModified `2026-09-30T02:14:09Z`，仓库总存储 47,363,299,961 字节，28 个文件
  （`transformer/`、`text_encoder/`、`vae/` 分片 + processor/scheduler 配置）。
- 许可证原文已取回核验（7,821 字符）：**"Qwen RESEARCH LICENSE AGREEMENT"，Release Date
  September 20, 2026**，版权方 Hangzhou Tongyi Laboratory Technology Co., Ltd.
  - 第 1.i 条："Non-Commercial" shall mean **for research or evaluation purposes only**。
  - 第 2.a 条：非独占、全球、不可转让、免版税的有限许可。
  - 第 2.b 条：未经另行取得商业许可**不得用于任何商业目的**（联系 model-business@）。
  - 第 2.c 条：再分发副本须在 "Notice" 文本中保留归属声明。
- 本轮用途严格限定为**本地研究与评估**。资产晋升不产生任何商业授权证明，UI 不得宣称
  商业可用。`Comfy-Org` 转换权重的许可边界按其仓库声明执行，安装前须逐文件复核；
  转换件的许可证文本尚未单独取回核验，记为 `PENDING_VERIFICATION`。

### 网络事实（影响安装器）

本机**无法访问 `huggingface.co`**（`curl` 返回 `http=000`，连接失败），
`hf-mirror.com` 可访问并提供同一 LFS 对象（VAE 文件已按上表 SHA-256 完整校验通过）。

安装器本身已具备**逐字节镜像回退**：`installer.mirror_url()` 把 `huggingface.co/<owner>/<repo>/resolve/<rev>/<path>`
改写为同源的 `hf-mirror.com` 地址，`hf-mirror.com` 与 `cas-bridge.xethub.hf.co` 都在
`TRUSTED_DOWNLOAD_HOSTS` 内，回退只允许跟随这两个主机，**每个字节仍按钉死的 SHA-256 与字节数校验**。
因此新的图片安装目录 `config/deployment/qwen-image-2.1-windows-x64.json` 可以继续使用
`huggingface.co` 作为权威来源地址：主站可达时直连，不可达时走镜像，且镜像给出不同字节会**响亮失败**
而不是被接受。既有 `config/deployment/h3-ref2va-windows-x64.json` 同样适用该回退。

### 本节验证边界

已核验：模板字节与固定 commit 一致；模板所需节点全部存在于本机 ComfyUI `v0.39.0` 核心源码；
四个权重文件的权威来源、精确 revision、字节数与 SHA-256；官方许可证原文条款；**三个必需权重已下载到本机
ComfyUI 的 `models/` 并逐文件 SHA-256 校验通过**（VAE、扩散模型、文本编码器，合计 16.10 GiB），
第四个 PE 编码器按上节判定不需要并已从本机 `models/` 删除。

已用**协议忠实的替身渲染器**验证（`backend/tests/test_material_render_e2e.py`）：本地回环 HTTP 服务按
ComfyUI 的真实报文形状回答 `/object_info`、`/prompt`、`/history`、`/view`、`/queue`、`/system_stats`，
工作台用**真实** `ComfyUIClient` 走完全链路——活体节点校验 → 提交意图落库 → `/prompt` → prompt_id 落库 →
轮询 → 只取声明输出节点 → 字节校验 → 候选登记 → 技术质检 → 第四层就绪证据由台账推导。
**这一段验证的是工作台侧，替身渲染器不是真机。**

`PENDING_VERIFICATION`（不得声称已完成）：受管实例的实机 `object_info` 节点校验；真机 `/prompt` 提交与
真机确实产出声明输出节点；三类（角色/场景/道具）真实出图；实际显存占用与
生成耗时（本机 RTX 5080 16 GB、系统内存 31.7 GB，必需权重合计 16.10 GiB，必然涉及 offload，
**未实测前不得给出显存下限数字**）；`Comfy-Org` 转换权重的许可证文本。

### 本轮实际采用范围（2026-11-08 收尾轮）

上节记录的是设计借鉴。本轮在 Shine 既有合同内**独立实现**，未复制上述任一项目的代码、
prompt、UI 或素材；许可证与使用领域约束未因此变化。

| 上游模块 | 实际采用的可验证约束 | 落地位置 |
| --- | --- | --- |
| Toonflow-app（事件来源、分集剧本、分镜回读） | 蓝图输入必须是当前计划逐卷的有序大纲集合；分镜按「集→场→片段→镜」保留场到镜头的映射 | `backend/shine/director/pipeline.py`（`resolve_plan_outlines`、`storyboard_units`、`_section_shot_groups`） |
| Huobao Drama（`validateStoryboardBindings`） | 交付前对卷/集/场/Shot revision 做集合校验，越界在写副作用前拒绝 | `build_volume_handoff`（`PIPELINE_SCENE_WITHOUT_SHOT`、`PIPELINE_SHOT_CLAIMED_TWICE`） |
| NarratoAI（解析与内容验收分层） | 结果分类（NOT_SENT / RESPONSE_RECEIVED / UNKNOWN）与内容验收分离，截断进入未完成 | `backend/shine/materialprep/agent_call.py`、`director/pipeline.py`（`_send_outcome_unknown`） |
| Temporal（Activity 幂等与崩溃窗口） | SQLite 本地 fence + 持久回执 + 孤儿结果唯一采纳；外部副作用从不盲目重放 | `_commit_pipeline_result`、`_adopt_orphan_result`、`start_pipeline_new_attempt` |

### 2026-11-09 素材中心图生图尺寸

- 本机 ComfyUI `b0b743566f65daafc423b4fea8a2fbda94b3384a` 的 `comfy_extras/nodes_qwen.py` 中，`TextEncodeQwenImage21` 将 `resolution²` 作为像素预算，按首张参考图比例对齐到 32 像素，首张参考的尺寸决定编辑 latent。
- 同一版本 `nodes.py` 提供 `ImageScale` 的 Lanczos 和中心裁切。Shine 通过 API 图调用该节点，把成品归一到明确请求的宽高，再由输出节点 `461` 写入 PNG。编辑图的能力证据继续绑定 adapter hash，图变化后需要新样例。模板 commit 仍为 `21d7cc4fb9afd983957f2d2d6b1d583860ccb40b`。
- 本机 RTX 5080 上通过受管 ComfyUI 实测 512×512 文生图和带真实底图的 640×448 图生图。两项均由 Worker 获取节点 `461` 的结果并完成技术质检。复用本机节点和原有锁定模型文件，通过 ComfyUI API 调用。

### 2026-11-18 已有安装与运行配方收敛

- 复核本机 ComfyUI `b0b743566f65daafc423b4fea8a2fbda94b3384a` 的
  `utils/extra_config.py`、`folder_paths.py`、`main.py` 与 `nodes.py`。
  读取其分组 YAML、多行模型路径、`clip/unet` aliases、
  `--extra-model-paths-config` 和自定义节点 whitelist 的实际接口。
- Shine 用已有锁定版本 `PyYAML 6.0.3` 解析配置，并将其声明为直接依赖。
  现有安装检测、文件 presence、H3 绑定与出图核验复用同一解析器。
  受管进程通过自己的数据目录加载 Shine handoff 与 sampling 节点。
- 本轮按接口独立实现，无上游源码复制，未改上游 revision 或许可证边界。
  具体回归与真机范围见 `ACCEPTANCE_20261118_SETUP_RUNTIME_CONVERGENCE.md`。

### 2026-11-21 V3 P1 Ref2VA 基础图

- 只读核对本机 ComfyUI `b0b743566f65daafc423b4fea8a2fbda94b3384a` 的
  `comfy_extras/nodes_minimax_h3.py`。`MiniMaxH3ReferenceToVideo` 与
  `MiniMaxH3SigmaShift` 由 ComfyUI 提供，逐镜图片和音频插槽仍沿用已有 Autogrow 契约。
- 本机 KJNodes `d3cfe21625e5170126ce06fbfcfe1d88108688c3` 提供
  `MiniMaxChunkFeedForward`、`MiniMaxLowVRAMAttention` 和原生采样的 Sage Attention patch。
  本机 SolAttn `26d816ebd4f1e43a2c6e4d4759be3137f10a7a73` 提供 `SolAttnPatch`。
  这两个节点包是 INT8 单采基础图的第三方节点来源。
- PDD Acc、VideoHelperSuite 与 latent upscaler 的本机目录缺少 Git 元数据。实际节点由
  `object_info` 与作业图留证。仓库发布清单继续使用前文记录的上游固定 revision。
  Shine 通过既有 ComfyUI 接口调用节点，上游文件、权重和许可证边界保持原样。
- 真实运行与已安装组合见 [P1 验收](ACCEPTANCE_20261121_V3_P1_SINGLE_REF2VA.md)。

### 2026-11-22 RelayVSR 2X 核心整备与真机运行

- 对照本机 ComfyUI `b0b743566f65daafc423b4fea8a2fbda94b3384a` 和官方
  `2f8943324e1eae89a5ee6c7db93602299246b5f1`，检查了
  `comfy_extras/nodes_wan.py`、`comfy/ldm/wan/model_vsr.py`、
  `comfy_extras/nodes_video.py`、`main.py`、`folder_paths.py` 与 `requirements.txt`。
  `LoadVideo.file` 返回 `VIDEO`，`GetVideoComponents` 从中提取 `IMAGE`，
  两个 RelayVSR 节点都读取该帧序列。成片从 `SaveVideo` 返回的文件名及子目录取回。
  [官方合并记录](https://github.com/Comfy-Org/ComfyUI/commit/2f8943324e1eae89a5ee6c7db93602299246b5f1)
- 整备清单固定官方源码 ZIP、`comfy-kitchen 0.2.41` 和 `comfy-aimdo 0.6.0` 的
  URL、字节数和 SHA-256，共 79,233,787 字节。ZIP 与 aimdo 授权为 GPL-3.0，kitchen 为
  Apache-2.0。Shine 通过既有安装器按需下载和校验，第三方源码及 wheel 留在本机数据目录。
  [ComfyUI 许可证](https://github.com/Comfy-Org/ComfyUI/blob/2f8943324e1eae89a5ee6c7db93602299246b5f1/LICENSE)、
  [kitchen 发布](https://pypi.org/project/comfy-kitchen/0.2.41/)、
  [aimdo 发布](https://pypi.org/project/comfy-aimdo/0.6.0/)
- 复用原安装的 Python、模型目录、节点包及模型路径配置。受管渲染器将官方核心和两份
  依赖加载到自身进程，基础 Ref2VA 与可选 RelayVSR 共用同一次活体节点探测和服务回执。
  基础配置和拍摄策略读取同一就绪裁决。权重继续使用 Apache-2.0 的固定 X2 模型清单。
  [Comfy-Org/RelayVSR](https://huggingface.co/Comfy-Org/RelayVSR)
- Windows RTX 5080 上通过基础配置的整备按钮提交任务。两份权重已在盘并通过核验。
  核心 ZIP 的后台传输曾中断，`ControlledDownloader` 在隔离缓存中从官方源下载并验哈希，
  同一整备任务复用该缓存继续，当前卡片与策略均为可用。再次预检所需下载为 0 字节。
- 常驻 Worker 使用官方节点完成 416×224 → 832×448 的真实 X2 超分。源视频和输出
  均为 96 帧、24 fps、4.000 秒。FFmpeg 完整解码通过，AAC 音轨复制前后的包数据
  SHA-256 一致，渲染器退出后 GPU 租约已释放。
- 同一受管启动入口用新版核心新拍了一条 H3 Ref2VA 原片。原片和随后超分的任务均为
  `PASSED`。输出从 448×256 放大到 896×512，完整保留 107 帧与 141 个 AAC 包，
  音轨 SHA-256 一致，成片 4.458 秒。核对完成时没有活动或待对账的 GPU 租约。
- `run_backend_shards.ps1 -WorkRoot F:\ShineTest -Shards 8 -KeepRuns 20` 的 8 个分片
  均退出 0，`shards_with_failure_markers=0`，日志目录为 `shards-20261122-115951-734`。
  最后的启动路径调整通过了 49 项定向用例，音轨调整通过了 `test_relay_upscale_stage.py`
  的 8 项用例。前端 `npx vitest run --no-file-parallelism` 通过 473 项，
  `npm.cmd run build` 和涉及 Python 文件的 Ruff 检查通过。
## 2026-11-25 生图风格 LoRA V1

Shine 复用 ComfyUI 的 `LoraLoaderModelOnly` 节点和 `extra_model_paths` 配置，使用项目现有安装器落位。4 个 Hugging Face LFS 文件的公开 revision、字节数和 SHA-256 已逐项核对，固定值维护在 `config/deployment/qwen-image-loras-windows-x64.json`。

- Fix v2.0 的钉定模型卡未声明许可，清单记录为 `upstream-unspecified`，只用于本机研究验证。[Fix 作者模型卡](https://huggingface.co/e-n-v-y/Qwen-Image-2.1-Fix-v2.0/blob/045f682888e1f32977d1d7358e5022228fbac4f8/README.md)
- Natural Exposure 声明 `qwen-research`，模型卡给出自然曝光触发词。[Natural Exposure 作者模型卡](https://huggingface.co/prithivMLmods/Qwen-Image-2.1-Natural-Exposure-LoRA/blob/382d066d079854a86c9513f3c5a4026ada21ddbe/README.md)
- Anything2Real 和 Multiple-Angles 的钉定模型卡声明 Apache 2.0。Multiple-Angles 使用 `<mva>` 开头的相机指令。[Anything2Real 作者模型库](https://huggingface.co/WarmBloodAban/Qwen-Image-2.1-LoRAs/tree/c4ab5473bfdf585fc19cfd1e280f79d2b0c79947)、[Multiple-Angles 作者模型卡](https://huggingface.co/akhaliq/Qwen-Image-2.1-Multiple-Angles-LoRA/blob/175b29b6eb41307473eebc363fca8fc198216b60/README.md)

图谱复用既有 Qwen-Image-2.1 适配器和 ComfyUI 公开节点合同。本机 ComfyUI revision 为 `b0b743566f65daafc423b4fea8a2fbda94b3384a`。包含 LoRA 的图谱在 `QwenImage21Cache` 前串联模型补丁。Shine 仓库交付部署清单和配方。RTX 5080 的节点、推理和视觉结果见本轮验收记录。[ComfyUI 节点实现](https://github.com/Comfy-Org/ComfyUI/blob/b0b743566f65daafc423b4fea8a2fbda94b3384a/nodes.py)

## 2026-12-06 H3 LMS 细节精修 LoRA 的上游与许可核实

Shine 把 LMS Sharpness LoRA 作为可选、默认关闭的二次精修配方接入：权重只经既有受控下载器按需获取，
上游代码与 UI 工作流都没有复制进仓库。安装清单是 `config/deployment/h3-lms-sharpness-windows-x64.json`，
其中来源、修订、字节数与 SHA-256 沿用 2026-12-05 接入时钉住的值，本轮没有改动；本轮补做的是许可核实与登记。

**来源与钉点**（与接入时一致）

- 作者仓库 `Alissonerdx/Minimax-H3-ComfyUI`，revision `6121334513f6d8d406f2d36118a3845d602c13e2`
  （lastModified `2026-10-12T20:58:19Z`，未设访问门禁）
- LMS 权重 `loras/minimax_h3_lms_v1.0_r64.safetensors`，`1,239,664,536` 字节，
  SHA-256 `16f3195bc6bffa431c0598dc2031e520ba058b4fcbc9f104db9e3fdfdeacf60c`
- Turbo 加速权重来自 `Comfy-Org/MiniMax-H3@e5eb578a89295337b8ff433a035929ce0279e0b6`，
  许可 `minimax-h3-community-license-agreement`（本轮未改）
- 上游指南 `docs/lms.md` 本轮重新取回，SHA-256 `d3f165b8f50b536298a9b34dd4e842e0908d929266b48bf5980ce23533771bdb`，
  与清单 `dependency_policy.upstream_guide_sha256` 钉住的值逐字节一致

**许可原文**（2026-12-06 取回；当时本机可直连 `huggingface.co`，`raw` 地址返回 200）

| 文件 | SHA-256 | 与本权重有关的原文 |
| --- | --- | --- |
| `README.md`（模型卡） | `dd391da25e447570a8cfa11730738cdeb5c4e42922ab10cf71f07a02c38b0ecd` | `license: other`、`license_name: mixed-asset-licenses`、`license_link` 指向 `LICENSES.md`、`base_model: MiniMaxAI/MiniMax-H3`；"These are research models, not finished tools."；"Licenses are specified by asset. … it does not apply to the other LoRAs, workflows, docs, or examples. Check each asset's applicable terms before use." |
| `LICENSES.md` | `09c0e2f7dd958e815608be32fe9c774a76455c46322f2c405cd20dc68daafdf3` | 自定义的 Character Swap 许可只覆盖两个 Character Swap 权重；"This custom license does not cover the workflow JSON, documentation, example videos, ComfyUI or MiniMax H3 base-model files, or any other LoRA in this repository. Those assets retain their own applicable licenses and upstream terms." |
| `LICENSE_CHARACTER_SWAP.md` | `05f40d615a6da3270b6997a8f02fbc3f9196de5b329878a307546499f24d427b` | 开头写明不许可 "MiniMax H3, ComfyUI, this repository's workflow, documentation, example videos, or other models"，"Their respective terms continue to apply"。**不适用于 LMS**，读它只为确认范围 |
| `docs/lms.md` | `d3f165b8f50b536298a9b34dd4e842e0908d929266b48bf5980ce23533771bdb` | 没有许可或用途条款；作者建议的起点是 LoRA 强度 1.0 |
| `MiniMaxAI/MiniMax-H3` 的 `LICENSE`（`main`，取回时点 2026-12-06） | `59b99642b95ea21630e311198ddbfffbfe05aadba0c2f5d884cbdf4efcc90f44` | MiniMax H3 COMMUNITY LICENSE AGREEMENT：适用地域为全球但排除欧盟、英国、韩国、美国；"Model Derivatives" 包括 "any modification of MiniMax H3" 与 "any work based on MiniMax H3"；第 III 节规定对修改件与 Model Derivatives "you may not impose additional or different terms and conditions on the use, reproduction, or distribution"；第 IV 节是商业条款（年收入超过 2000 万美元须另行书面授权；商业产品界面须显著标注 "MiniMax H3"） |

**核实结论**（对原文的事实读法，不构成法律意见）

1. 作者没有为 LMS 权重单独授牌。仓库级声明是 `other / mixed-asset-licenses`；`LICENSES.md` 把 LMS 在内的
   其他 LoRA 排除在自定义许可之外，交由「各自适用的许可与上游条款」。
2. 这个权重的适用上游条款是《MiniMax H3 社区许可协议》：作者声明其基座为 `MiniMaxAI/MiniMax-H3`，
   协议对 "Model Derivatives" 的定义覆盖对基座的修改与基于基座的作品，并且不允许对它们的使用附加不同条款。
3. 用途：作者称其 LoRA 为研究模型；本仓库对全部 MiniMax H3 系权重一律登记 `research`，LMS 沿用同一口径。
   协议本身含商业条款，是否按商业用途登记是用户的决定，本轮不改。

**登记**

- 目录清单里 LMS 组件的 `license_id` 由占位的 `UNVERIFIED_ASSET_TERMS` 改为
  `mixed-asset-licenses+minimax-h3-community-license-agreement`；`license_url` 仍指向该修订版的
  `LICENSES.md`；`usage` 保持 `research`。`backend/tests/test_h3_lms_strategy.py` 锁住这一登记。
- 许可字段在产品里属于包的内容身份（`comfyops/deployment.py` 中 `DECLARATION_FIELDS` 之外的字段都是
  内容）。按 `register_catalog_packages` 的规则，已经用旧占位登记过该包的库，下次整备会得到
  `CATALOG_COMPONENT_CHANGED`。权重钉点、校验回执（`component_identity` 只含修订与文件）与冻结图哈希
  （`lms_recipe_identity()` 不含许可）都不含许可字段，所以已核验的字节不需要重新下载。
- 权重不随安装包分发。是否放开由用户决定，见 [验收报告](ACCEPTANCE_20261205_H3_LMS_SHARPNESS.md) 第 10 节。

## 2026-12-09 Shine MV Studio V1.0 原生 Audio Lock 与社区工作流核实

Shine MV Studio 的音频锁（Audio Lock）完全使用本机 ComfyUI 核心与已安装受管 `relay-core` 内置节点实现，**零 GPL 第三方代码复制到主仓库，不新增额外权重或自定义节点包**：

- **核心节点来源与源码核对**：
  - 本机基础 ComfyUI `v0.42.1`（commit `63be2f9b8`）与受管 `relay-core`（commit `2f8943324e1eae89a5ee6c7db93602299246b5f1`）均内置完整链路：
    `VHS_LoadAudioUpload`（复用既有 `ComfyUI-VideoHelperSuite`）→ `VAEEncodeAudio`（`comfy_extras/nodes_audio.py`）→ `SolidMask(value=0.0, width=64, height=2)` + `SetLatentNoiseMask`（`comfy_extras/nodes_mask.py` / `nodes.py`）→ `LTXVConcatAVLatent`（`comfy_extras/nodes_lt.py`）→ `SamplerCustomAdvanced`（`MiniMaxH3Model._forward` 对 `audio_denoise_mask == 0` 的行直接钳制到干净时间步 `1.0` 并由 `scale_latent_inpaint` 保持原音频 latent 不重采样）。
  - 可选备选档位 `add_guide` 使用同源内置 `MiniMaxH3AddGuide`（`comfy_extras/nodes_minimax_h3.py`），通过多参考音频潜变量引导。
  - 输出阶段复用内置 `LTXVSeparateAVLatent` + `VAEDecode` + `CreateVideo`（省略可选 `audio` 输入，不调用 `VAEDecodeAudio`）+ `SaveVideo`，从根源上保证 H3 推理输出即无音轨。
- **社区工作流与许可边界**：
  - 方案调研阶段参考了社区关于 MiniMax-H3 Audio Latent Mask / AddGuide 思路与工作流原理，但 Shine 侧全部按 ComfyUI 公开节点接口独立编译（`backend/shine/comfy/graph_compiler.py::compile_mv_ref2va_workflow`），未复制任何第三方 GPL 源码、脚本或模板 JSON。
  - 底层权重与 ComfyUI 许可边界沿用既有 H3 Ref2VA 登记，无新增模型下载项。
- **验证边界**：详见 [Shine MV Studio V1.0 验收报告](acceptance/ACCEPTANCE_20261209_SHINE_MV_STUDIO_V1.md)。

## 2026-12-13 · H3 动作增强与 PTD Compact 预研（试验已撤除，不随包分发）

本记录只描述此次锁定的公开版本；上游推荐并非本机质量结论，实际范围见[本轮验收报告](ACCEPTANCE_20261213_H3_LORA_PTD_OPTIMIZATION.md)。PTD 未进入产品；依用户决定，隔离权重、源码、试验入口与专属配置均已撤除，只保留审计与对比证据。

| 对象 | 精确来源 | 复核结果 |
|---|---|---|
| Motion Repair V2 | [JOKER141 / General Motion Continuity Repair](https://huggingface.co/JOKER141/MiniMax-H3-General-Motion-Continuity-Repair/tree/1676b352bb9f62407f76aee2ad55db2f36d04471) | SHA256 `edfa0e2858caeba7be9108883f61da8525d3c58af998c94ac7a449d9603d7574`，复用现有 `h3-motion-repair-v2`；作者的单挂建议约 0.9，本轮只对照原生与首筛 0.5，未见稳定收益，不自动添加。 |
| 原有两种表演动作权重 | [Base V2](https://huggingface.co/JOKER141/MiniMax-H3-Combat-Base-V2/tree/5ebb6e5bbb870a46961898eea9cebe346cd9df10)、[V1](https://huggingface.co/JOKER141/MiniMax-H3-Weapon-Combat-LoRA/tree/5979d9fac7937fd2f5204e1613fa508253d856e5) | SHA256 分别为 `5b3edb09e9d6029439badf9bc9db4ba4a355ae679b0810888de82c4793c0bac8`、`d49de2902f3ea5e6889d9489c031ed64694de93d6a77c111d164f83c0dc359df`。上游示例及组合建议不作为更换原默认的证据。 |
| Realism People | [fal / MiniMax-H3-Realism-People-LoRA](https://huggingface.co/fal/MiniMax-H3-Realism-People-LoRA/tree/039cc8579d7aa357a882d7f4111b25da4f72dccc) | SHA256 `acc529601d2da117fb81179e76c56e488a3beab1171659d305f04fa3655b787e`。作者建议在提示开头使用 `r34l1sm`，强度 1.0、较轻用 0.6–0.8；本次不改历史触发词、注词路径或登记默认值，不自动挂载。 |
| PTD Compact | [Nynxz / ComfyUI-PTD-Compact](https://github.com/Nynxz/ComfyUI-PTD-Compact/tree/f9eb8914a9ee39d69ac097979d49e86bb423380d) | Apache-2.0，固定源树逐文件核对 Git blob 及 SHA256。LICENSE/NOTICE SHA256 分别 `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30` / `52645623e643cc0be382db10f005dea49f90302089425d9464a5984f721645e9`。使用运行时自带依赖，不执行转换工具、安装脚本或渐进式 SelfLift。 |
| EPFL VITA | [PTD-inference](https://github.com/vita-epfl/PTD-inference/tree/65e593ff0cb0e68f885caa412cdd1c4c6cb08e6b) | 本轮读取到分支头 `bd18d971467bad3c996702404de3bc7b81b4b227`，但 Compact 实际内嵌的是 `65e593ff0cb0e68f885caa412cdd1c4c6cb08e6b`，相对导入以其 `ptd_inference/__init__.py` 为据，不叠装另一个 pip 版本。所带 LICENSE/NOTICE SHA256 为 `3733abdbdcf808bdd34e30446340e9993780f7c3f9990a03e22ddfc7ab3e7d66` / `1582b4cc1b5ac2e5b0987340aa614eccbf61d5a434e1f0a6959c8b89f96f9258`。 |
| RefAsymOPD 8 步 | [原版](https://huggingface.co/taobao-content-ai/MiniMax-H3-PTD-RefAsymOPD-LoRAs/tree/d1f88c89c352e7751b56b5f32c7b657fb3e0f2c5)、[INT8 重编码版](https://huggingface.co/nynxz/MiniMax-H3-PTD-LoRAs/tree/fa6aea511f451a2ecad7566ed766220325f7ae91) | 只取 `ptd/ptd_h3_ref2va_refasymopd_8step_int8.safetensors`，LFS 5,681,243,424 字节，SHA256 `3c14e6c4b3721c98edcddc838847f3aaa82392e9ac1770d6f86bba15c90f7c4a`。原版未下载；NOTICE 说明重编码的是逐行缩放低秩因子，头部和元数据保留。 |

- [原始 API 例图](https://huggingface.co/taobao-content-ai/MiniMax-H3-PTD-LoRAs/blob/56a28ad9fb0352fc6f9ddf9cb1d945e5cd960b54/comfyui_node/ComfyUI-MiniMaxH3-PTD/examples/ptd_ref2va_case5_api.json) SHA256 `b0447ec180fea0e5b3757c513ffc65e93807faea0f4e5b36b9d9fdcea94433c0`。原节点要求原始未裁剪基座，不能拿其兼容性为 Compact 作证明。只参考原图的联合音视频合同，本轮固定既有 pruned INT8 ConvRot、NVFP4 AWQ 编码器、两路 VAE、24 FPS 与 32 kHz；不采用上游示例内容。
- Compact 合同：`PTDH3CompactLoader` 输入 MODEL、checkpoint、`exact (PTD reference)`，返回 MODEL；用同一返回值驱动 BasicGuider、`PTDH3CompactSampler`（SAMPLER）和 `PTDH3CompactSigmas`（SIGMAS），后两者直接接 SamplerCustomAdvanced。BasicGuider 无单独负条件 CFG；不得再用 Euler、PDDAccApply、普通 Style LoRA 代替训练时步长或输出头。8 跳来自 32 区间头，视频/音频 shift 12/3，共享时钟上界 0.999，逐跳融合两路头并进行音频弦切修正，不改项目母带。
- `pdd.py::sample` 复用内嵌 `ptd_comfy/sampling.py::_validate_initial_inputs`，明确拒绝非空起始 latent 和 denoise mask；不能以去掉遮罩或偷偷改接续策略完成「钉住续写」/MV latent_mask。运行时会改动所在进程的 PTD 模块方法，故使用独立受管试验进程和单一排他租约，以停止该进程清除改动，不向日常节点树或全局依赖写入。
- 上述权重卡指向 MiniMax H3 Community License，并非 Apache 模型。INT8 版本所附 [许可](https://huggingface.co/nynxz/MiniMax-H3-PTD-LoRAs/blob/fa6aea511f451a2ecad7566ed766220325f7ae91/LICENSE-MiniMax-H3.txt) SHA256 `59b99642b95ea21630e311198ddbfffbfe05aadba0c2f5d884cbdf4efcc90f44`、[NOTICE](https://huggingface.co/nynxz/MiniMax-H3-PTD-LoRAs/blob/fa6aea511f451a2ecad7566ed766220325f7ae91/NOTICE) SHA256 `31e8190a2731c65dc163c7960df90355f69a301d487338d1ceebaece12b93a5e`。按受限研究用途记录；授权地域排除欧盟、英国、韩国、美国，另有商业营收、界面标注、分发及可接受用途条款。此次仅本机隔离测试，未作产品再分发许可结论，未向仓库/安装包加入上游源码、权重、原图或示例。
