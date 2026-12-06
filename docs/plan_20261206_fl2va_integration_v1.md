# Shine Video Studio — MiniMax-H3 FL2VA 融入设计方案（v1）

> **状态**：已评审批准，供下一轮按 `F0 → F4` 实施。
> **制定日期**：2026-12-06
> **工程最高依据**：严格遵守 `AGENTS.md` 三原则——**一套事实、一个裁决、一个执行者**。不新增数据库表、不建第二套执行流水线、不静默降级、不修改历史冻结提示词与历史成片。

---

## 1. 背景与已核实事实

1. **为什么引入 FL2VA**：
   - 在第二轮导演收敛真机实拍（RTX 5080，35 条 Ref2VA 样片）中，两类场景暴露出纯 Ref2VA 的结构短板：
     1. **纯环境空镜（T04）**：底图 100% 无人，Ref2VA 仍仅 1/3 种子做到 0 人（其余种子在古建旁脑补路人/群演）；且单张场景图空镜目前会触发 `I2VA -> PROJECT_REQUIRES_REF2VA` 拦截。
     2. **连续性尾帧接续**：`Ref2VA` 的 `last_frame` 是软参考（`SOFT_REFERENCE_CONTINUITY`），无法像素级锁死第 0 帧；而 `FL2VA`（首帧/首尾帧模型）可对第 0 帧（及可选尾帧）进行像素级锁定。
2. **ComfyUI 原生节点硬边界（已核实）**：
   - 本机已安装 `MiniMaxH3ImageToVideo` 节点，驱动 `minimax_h3_fl2va_pruned_int8_convrot.safetensors`（19.53 GB）。
   - 该节点输入槽位**仅有** `clip`, `vae`, `first_frame`, `last_frame`, `prompt`, `width`, `height`, `length`——**不支持 `<Subject>` 多参考图、不支持 `<Audio>` 音色参考、不支持 `<Video>` 参考视频**。
   - `FL2VA` 与 `Ref2VA` 共用 Qwen3-VL 32B 文本编码器与 H3 Video/Audio VAE，但主 UNet 独立（各 ~19.5 GB），且 `FL2VA` **不能**使用 Ref2VA 专用的 `PDD8` 加速器，需配 `fl2v_turbo` LoRA 或原生采样。
3. **本机权重现况（已核实，0 下载即可验收）**：
   - 主模型：`models/diffusion_models/Minimax-H3/minimax_h3_fl2va_pruned_int8_convrot.safetensors`（19.53 GB）
   - 默认加速 LoRA：`models/loras/MiniMax-H3/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors`（1.82 GB，与 LibTV `h3-turbo-frame` 一致）
   - 可选加速 LoRA：`models/loras/MiniMax-H3/minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors`（1.82 GB）

---

## 2. 已拍板的 7 项核心产品与架构决策

| 维度 | 已确认方案 |
|---|---|
| **1. 适用场景范围** | **双核心自动切入 + 手动覆盖**：① 同镜延续类连续性镜头（上一镜尾帧作首帧强接续）；② 纯环境空镜（单张场景底图作首帧）；③ 允许用户在单镜手动指定首帧（`I2VA`）或首尾帧（`FL2VA`）。**继续严禁纯文本 `T2VA`**。 |
| **2. 连续性冲突裁决** | **保守安全切换**：自动切入 FL2VA 仅在「无 `<Audio>` 音色参考」且「无首帧外新入画角色」时触发；若本镜需音色参考或有新角色入画，自动留在 `Ref2VA`；`same_scene_cut`（同场景切机位，第 0 帧非前镜尾帧）天然留 `Ref2VA`。允许用户手动强制切 FL2VA，界面明确提示将忽略音色/主体参考。 |
| **3. 裁决时机与缺件策略** | **规划期唯一裁决 + 冻结锁死**：在分镜/绑定阶段由唯一裁决口确定每镜模式（未安装 FL2VA 的机器不自动推荐切 FL2VA，保持 `Ref2VA`），界面明示模式徽章；一旦冻结/开拍即锁死，Worker 绝不在运行期临时改模式。用户手选 FL2VA 但本机缺件时具名阻塞（`STRATEGY_BLOCKED`），绝不静默降级。 |
| **4. 基础配置与默认配方** | **可选增强能力包 + 默认 8-step Turbo**：FL2VA 不作为基础配置 `READY` 的强制前提（不拖累仅用 Ref2VA 的用户），本机已有文件则 0 下载自动识别就绪；默认加速配方为 `fl2v_turbo_8step`（对标 PDD8 质量），同时可选 `fl2v_turbo_4step_768p` 与原生 50 步采样。 |
| **5. 首尾帧绑定形态** | **复用现有 `FrameRole` 槽位（零新表）**：自动切入默认走单首帧 `I2VA`（上一镜 `MediaArtifact` 尾帧或单张场景底图，零新增用户操作）；在现有绑定面板允许给素材标记 `FrameRole.FIRST` / `FrameRole.LAST` 以支持双帧 `FL2VA` 过渡；不新增隐式生图步骤。 |
| **6. 能力组合与显存安全** | **按序串行 + 跨模式释放防 OOM**：严格按镜头依赖顺序串行执行，在 `Ref2VA ↔ FL2VA` 切换前主动释放上一个 UNet 显存防止 16GB 显存 OOM；FL2VA 天然兼容 `RelayVSR` 超分；第一期将 `second_pass`（标准尾段精修 / LMS）限定为仅 `Ref2VA` 可用，避免未验证组合引入风险。 |
| **7. 基线规则与实施节奏** | 将 `AGENTS.md` 中的 `Ref2VA only` 修订为「**禁用无参考 `T2VA`，主链 `Ref2VA` + 受控 `I2VA/FL2VA`**」；按本方案 `F0 → F4` 分阶段实施与真机验收。 |

---

## 3. 架构收敛设计（三原则落地）

```mermaid
flowchart TD
    A["ShotSpec + Bindings + Continuity + Setup FL2VA Ready"] --> B["唯一模式裁决口: h3/mode_policy.py"]
    B -->|Ref2VA| C1["H3PromptCompiler 2.22.0 (Ref2VA)"]
    B -->|"I2VA (单首帧) / FL2VA (首尾帧)"| C2["H3PromptCompiler 2.22.0 (I2VA/FL2VA)"]
    C1 --> D["唯一策略与图编译: strategy.py + comfy/graph_compiler.py"]
    C2 --> D
    D --> E["唯一执行底座: foundation/h3.py"]
    E --> F1["七阶 ProductionSeries / Worker"]
    E --> F2["四阶 manual4 Worker"]
    F1 --> G["ComfyUI (Ref2VA UNet / FL2VA UNet, 切模前释放 UNet 显存)"]
    F2 --> G
    G --> H["TechnicalQC + 可选 RelayVSR 超分"]
```

### 3.1 唯一裁决口：`backend/shine/h3/mode_policy.py` & `backend/shine/strategy.py`

1. **模式准入更新（`mode_policy.py`）**：
   - `ALLOWED_GENERATION_MODES = {GenerationMode.REF2VA, GenerationMode.I2VA, GenerationMode.FL2VA}`。
   - 继续严禁 `GenerationMode.T2VA`（无参考纯文本拒绝码保持显式拒绝，避免静默回落）及未接入的 `L2VA`。
   - 新增唯一模式推荐函数 `resolve_shot_generation_mode(...)`（七阶与四阶共用，前端只读结果、不自算）：
     - **用户显式指定**（非 `auto`）：直接使用指定模式，交由 `strategy_blockers()` 校验素材槽位与本机 FL2VA 安装态。
     - **自动路由**（需本机 `fl2va_ready == True`，否则直接返回 `Ref2VA`）：
       1. **纯环境空镜**：`visible_subjects == []`（显式空画面）、无 `<Audio>` 音色参考、且恰好绑定 1 张场景参考图 → `I2VA`（该场景图作 `first_frame`）。
       2. **尾帧延续连续性镜头**：`continuity.mode in {"last_frame", "hard_frame_anchor"}`、存在有效前序镜头/已通过前序产物、本镜无 `<Audio>` 音色参考、且本镜 `visible_subjects` 是前镜可见人物的子集（无首帧外新入画角色）→ `I2VA`（前镜尾帧作 `first_frame`；若用户同时绑定 `FrameRole.LAST` 尾帧图 → `FL2VA`）。
       3. **显式首尾帧绑定**：用户绑定了 `FrameRole.FIRST` + `FrameRole.LAST` 且无额外 `<Subject>`/`<Audio>`/`<Video>` → `FL2VA`。
       4. **其余所有情况**（含 `same_scene_cut`、多人物参考、带 `<Audio>` 音色对白、镜头内新角色登场）→ `Ref2VA`。
2. **统一策略矩阵与阻塞检查（`strategy.py`）**：
   - `strategy_options()` 增加 `fl2va` 变体与加速器矩阵：
     - 变体：`h3-fl2va-int8-convrot`（对应 `minimax_h3_fl2va_pruned_int8_convrot.safetensors`）。
     - 加速器：
       - `fl2v-turbo-8step`（默认，8 步，`minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors`）
       - `fl2v-turbo-4step`（可选，4 步，`minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors`）
       - `native-50`（可选，无加速 LoRA 原生 50 步采样）
   - `strategy_blockers()` 负责唯一门禁：
     - 选了 `I2VA`/`FL2VA` 但本机未安装对应权重/LoRA → `STRATEGY_BLOCKED`（明确缺失文件名，引导至基础配置可选包）。
     - `I2VA`/`FL2VA` 下开启了 `second_pass`（`h3-tail-refine-v1` 或 `h3-lms-sharpness-v1`）→ 选项矩阵标记不支持并拒绝（第一期仅 `Ref2VA` 开放 `second_pass`）。
     - `I2VA` 缺首帧、或 `FL2VA` 缺首帧/尾帧 → 明确槽位校验错误，不静默替换。

### 3.2 基础配置可选能力包：`backend/shine/comfyops/`

- 遵循 `AGENTS.md` 防叠床架屋补则与 LMS 先例：
  - 基础配置新增可选扩展项 **`H3 FL2VA（首帧 / 首尾帧）`**，不阻塞默认 `Ref2VA` 达到 `READY`。
  - 文件核验只做「文件存在 + 节点 `MiniMaxH3ImageToVideo` 存在」，不强塞验证小样；本机 ComfyUI 已有 `minimax_h3_fl2va_pruned_int8_convrot.safetensors` 与 `fl2v_turbo_8step` LoRA 时自动识别为 `READY`（0 下载字节）。

### 3.3 提示词编译器升级：`H3PromptCompiler 2.22.0`

- **逐字节历史兼容**：冻结 `1.2.1` ~ `2.21.0` 全部历史版本不变（继续通过 `recompile_for_provenance` 逐字节回放）。
- **2.22.0 面向 `I2VA` / `FL2VA` 的精简适配**：
  - 复用 `compiler.py` 既有的 `I2VA`（`<Picture 1>` 首帧锚定）与 `FL2VA`（`<Picture 1>` 首帧 + `<Picture 2>` 尾帧锚定）框架。
  - **禁止在 `I2VA`/`FL2VA` 正文输出 `<Subject N>` / `<Audio N>` / `<Video N>` 标签**：将可见角色改为基于首帧画面的自然视觉指代，避免 Qwen3-VL 误把悬空标签当成未定义实体。
  - **纯空镜首帧强化**：当 `visible_subjects == []` 且模式为 `I2VA` 时，明确要求保持 `<Picture 1>` 构图与无人物状态，仅做运镜与自然环境运动（风、云、光影、尘土），禁止引入人物或群演。
  - **尾帧续镜强化**：当首帧来自前镜 `last_frame` 时，明确第 `0.00s` 从 `<Picture 1>` 的精确构图、姿态与光线自然延续后续动作，不得跳切或重置站位。
  - **Ref2VA 路径在 2.22.0 保持与 2.21.0 语义一致**，不回退任何 M1/M2 已验证能力。

### 3.4 统一图编译与执行底座：`comfy/graph_compiler.py` + `foundation/h3.py`

1. **`compile_fl2va_workflow(...)`（落在 `comfy/graph_compiler.py`，与 `compile_ref2va_workflow` 同级共管）**：
   - 共用同一套 `CLIPLoader`（Qwen3-VL 32B）、`VAELoader`（H3 Video/Audio VAE）、`MiniMaxLowVRAMAttention` / `MiniMaxChunkFeedForward`、音频解码与 `VHS_VideoCombine` 输出封装。
   - 差异仅在模型主干与编码节点：
     - `UNETLoader` 加载 `minimax_h3_fl2va_pruned_int8_convrot.safetensors`；
     - 按 `accelerator_id` 挂载 `LoraLoaderModelOnly`（`fl2v_turbo_8step` / `fl2v_turbo_4step`）或直连（`native-50`）；
     - 编码节点改为原生 `MiniMaxH3ImageToVideo`：`I2VA` 只接 `first_frame`（`last_frame` 不连），`FL2VA` 同时接 `first_frame` 与 `last_frame`；
     - `recipe_hash()` 与 `execution_identity()` 纳入 `generation_mode`、`variant_id`、`accelerator_id`，保持原有冻结哈希和 OOM 降显存重试（`low_vram_attention`）机制完全一致。
2. **统一执行入口（`foundation/h3.py`）**：
   - `H3ExecutionRequest` 新增显式 `generation_mode: Literal["Ref2VA", "I2VA", "FL2VA"] = "Ref2VA"` 与可选 `last_frame_reference: H3ReferenceInput | None = None`。
   - **跨模式显存防 OOM 机制**：
     - 维护当前托管 ComfyUI 实例上一次执行的 `active_unet_family`（`ref2va` vs `fl2va`，内存态仅用于卸载提示，不新增 DB 表）。
     - 当本次请求的 UNet 家族与上一次不同时，在提交新图前调用一次轻量模型卸载（释放旧 UNet，确保 16GB 显存不会因双 19.5GB UNet 驻留或碎片触发 OOM），再提交新图。

### 3.5 七阶与四阶流水线接入（共用一套事实与执行者）

- **七阶流水线（`services.py` + `worker.py` + `media/continuity.py` + 前端）**：
  - `make_render_request` 调用 `mode_policy.resolve_shot_generation_mode()`，将 `generation_mode`、对应 `variant_id`/`accelerator_id` 冻结进 `Job.request`；`ProductionSeries` 仍严格按序串行，当镜 `k` 为尾帧延续 `I2VA` 时，待镜 `k-1` `PASSED` 后经现有 `load_continuity_reference(..., mode="last_frame")` 取得精确尾帧 PNG 作为 `first_frame` 注入 `foundation/h3.py`。
  - 前端镜头详情 / Prompt Inspector 直接显示该镜模式徽章（`Ref2VA` / `I2VA 首帧` / `FL2VA 首尾帧`）、自动判定原因，并提供手动覆盖下拉框（强切 FL2VA 忽略音色/主体参考时展示醒目提示）。
- **四阶流水线（`manual4/production/service.py` + `manual4/comfy/h3_adapter.py` + `manual4/api/production_routes.py`）**：
  - 复用完全相同的 `mode_policy.resolve_shot_generation_mode()`、`strategy_options()`/`strategy_blockers()` 与 `foundation/h3.py`。
  - `manual4` 生产页在每镜卡片上支持展示/切换 `Ref2VA` / `I2VA` / `FL2VA` 与 `FrameRole.FIRST`/`LAST` 标记；当 `continuity_mode == "last_frame"` 且满足安全条件时自动标为 `I2VA`，执行时复用现有 `previous_job_id` 提取尾帧并送入 `foundation/h3.py`。

---

## 4. 风险清单与防回归要点

1. **显存换载 OOM 风险（高）**：16GB 显存下 `Ref2VA (19.5GB) ↔ FL2VA (19.5GB)` 交替运行容易碎片化 OOM；需在真机上专门跑一条 **3 镜混编序列（`Ref2VA → FL2VA 尾帧续镜 → Ref2VA`）** 实测显存峰值与稳定性。
2. **连续性误切导致音色/人物丢失（中）**：用单元测试锁死——只要本镜存在已绑定 `<Audio>` 音色参考或 `visible_subjects` 中存在前镜未出现的角色，自动路由 **100% 留在 `Ref2VA`**。
3. **无 `<Subject>` 提示词串标签（中）**：`I2VA`/`FL2VA` 编译后断言正文中不含 `<Subject`、`<Audio`、`<Video` 悬空引用。
4. **历史冻结回放不变（低）**：`Job.request` 冻结 `generation_mode`、`variant_id`、`accelerator_id`、`compiler_version`、`prompt_sha256`、`prompt_graph_sha256`，旧版本（`1.2.1–2.21.0`）逐字节不漂移。

---

## 5. 分阶段实施与验收路线

| 阶段 | 交付内容 | 专项验收标准 |
|---|---|---|
| **F0：基线规则与基础配置** | 修订 `AGENTS.md` 模式条文；`comfyops` 增加可选 `H3 FL2VA` 能力包识别与 `strategy.py` 选项/门禁矩阵。 | 本机 0 下载识别 `FL2VA READY`；无 FL2VA 环境下 `Ref2VA` 仍正常 `READY`，手选 FL2VA 报 `STRATEGY_BLOCKED`。 |
| **F1：唯一裁决口与编译器 2.22.0** | 升级 `mode_policy.py` 自动安全路由 + `H3PromptCompiler 2.22.0`（I2VA/FL2VA 空镜与尾帧续镜优化）。 | 路由冲突单测全绿；29 个历史版本（`1.2.1–2.21.0`）逐字节回放 100% 一致；I2VA/FL2VA 输出零悬空标签。 |
| **F2：图编译与共享执行底座** | `graph_compiler.py::compile_fl2va_workflow` + `foundation/h3.py` 跨模式 UNet 显存释放与统一调度。 | 图拓扑、参数映射、冻结哈希与 OOM 降显存单测全绿。 |
| **F3：七阶与四阶联动 + 轻量 UI** | 接通七阶 `services.py`/`worker.py`、四阶 `manual4` 及现有镜头面板/Prompt Inspector 的模式展示与 `FrameRole` 绑定。 | 七阶/四阶离线端到端 + 前端单测/`tsc`/`vite build` + 后端 8 分片全绿。 |
| **F4：RTX 5080 真机 A/B 验收** | 隔离栈真机对比：① **纯空镜 T04**（Ref2VA vs 单底图 I2VA，3 seeds）；② **跨镜连续动作 T06**（Ref2VA `last_frame` vs FL2VA 尾帧续镜，3 seeds）；③ **首尾帧双图过渡**（FL2VA）；④ **3 镜混编序列**（`Ref2VA → I2VA → Ref2VA`）显存与连贯性压力实测。 | 全部样片 FFmpeg 全解码通过、无 OOM、视觉客观对比结论如实归档至 `<测试根>\acceptance\`。 |
