# Shine Video Studio — MiniMax H3 同场景切镜视觉记忆（`same_scene_cut`）架构设计规范

**文档版本**：v1.0（2026-12-03）\
**目标编译器版本**：`shine-h3-compiler/2.18.0`（基线 `2.17.0` 逐字节冻结）\
**适用业务线**：`director7`（七阶段导演主线）与 `manual4`（四阶段独立管线，保持严格隔离）\
**硬件目标**：本地 RTX 5080（16 GB VRAM）+ `MiniMax-H3` `ref2va-int8`（native 768p）

---

## 1. 问题根因与设计目标

### 1.1 现状根因（基于仓库代码核实）
当前 Shine 在同场景多镜头切换时，连续性策略实际退化为“全断”和“硬续拍”两档：
1. **`cut` 模式（默认）**：`backend/shine/media/continuity.py::continuity_source_job()` 直接返回 `None`，`manual4/production/service.py` 同样跳过上游媒体派生。下一镜只接收静态角色图与场景空景图，H3 每次独立重建三维空间，导致人物左右站位、景深比例、家具陈设与光影色温漂移。
2. **`last_frame` 模式**：`backend/shine/h3/compiler.py` 将其编译为 `At 0.0s, continue directly from ... with identical framing, posture...`（必要时挂载 `MiniMaxH3AddGuide(frame_idx=0)`）。它适用于同机位动作续拍，一旦用于同场景换机位（如全景切正反打/特写），模型会被首帧构图锁死或发生畸变拉镜。
3. **已有底座未启用**：`backend/shine/comfy/graph_compiler.py` 已完整接线 `VHS_LoadVideo` → `MiniMaxH3ReferenceToVideo` 的 `ref_videos` 通道（且已刻意断开 `ref_video_audio` 防止音轨泄漏），`media/continuity.py::derive_continuity_media()` 已实现 2–15 秒无音频 MP4 提取。

### 1.2 核心目标
在不破坏既有 `cut` 与 `last_frame` 语义、不增加全局 UI 开关、不触碰 `literary/drama.py` 和 `client_review_identity` 钉住文件的前提下，新增 **`same_scene_cut`（同场景换机位切镜视觉记忆）**：
- **视觉层**：不锁首帧，将同场景定场锚点镜（`<Video 1>`）及按需附带的上一镜尾段（`<Video 2>`）作为原生 `Ref2VA` 视频参考输入。
- **素材层**：同步衔接 `build_reference_manifest()` 的 12 文件预算与场景 4 视图展开策略，避免静态空景图与实拍 `<Video 1>` 冲突，反打镜自动补全定场镜盲区视角。
- **分镜书层**：轻量补齐场次空间拓扑、定场锚点指定、三档切镜语义与镜级 180° 轴线锚点，消除上游调度自相矛盾。
- **排程层**：定场镜先行，同场景无显著走位切镜可独立重抽，避免退化为全串行长链。

---

## 2. `AGENTS.md` 三原则与红线审计

| 原则 / 红线 | 本方案落点 | 审计结论 |
| :--- | :--- | :--- |
| **一套事实** | 连续性意图唯一落点为 `ShotSpec.continuity`（`manual4` 为 `M4Shot` 对应列）；派生媒体唯一落点为 `MediaArtifact(artifact_kind="continuity", lineage.kind="continuity_derivative_v1")`；素材绑定唯一落点为 `shot.bindings`。不新增平行表或同步状态字段。 | PASS |
| **一个裁决** | 渲染模式仍由 `h3/mode_policy.py` 裁决（Ref2VA only）；能力映射由 `comfy/capabilities.py::continuity_capability()` 统一映射 `same_scene_cut -> video_reference_continuity`；参考清单与槽位预算分别由 `services.py::build_reference_manifest()`（`director7`）与 `manual4/prompts/service.py::build_shot_reference_manifest()`（`manual4`）裁决；分镜书空间与锚点由 `agents/continuity_engine.py::review_scene_board()` 裁决。 | PASS |
| **一个执行者** | 连续性切片唯一执行者为 `media/continuity.py::prepare_continuity_artifact()`；提示词唯一输出为 `H3PromptCompiler`（`2.18.0`）；图编译唯一入口为 `comfy/graph_compiler.py`。 | PASS |
| **红线：不改 `literary/drama.py`** | 剧本正文生成、编剧/场记解耦、`expected_exit_state`、`StoryMemorySnapshot` 保持零改动。 | PASS |
| **红线：不触碰 `client_review_identity` 钉住文件** | 不修改 `worker.py`、`comfyops/preproduction.py`、`comfy/client.py`、`quality/client_identity.py` 及 handoff 模块；`director7` 连续性派生调用留在 `comfyops/production_series.py`，`manual4` 留在 `manual4/worker.py`。 | PASS |
| **红线：用户既定设计不变量** | 1) 角色参考图至上（`<Subject N>` 100% 保留）；2) BGM 保持禁用（`N/A`）；3) 零全局 UI 负担（自动路由，前端仅按现有枚举展示）。 | PASS |

---

## 3. 数据契约与核心连续性协议

### 3.1 `schemas.py` 契约扩展（严格向后兼容）
1. `ContinuityMode` 新增枚举值：
   ```python
   SAME_SCENE_CUT = "same_scene_cut"
   ```
   `normalize_continuity_requirement` 兼容别名 `"SAME_SCENE_CUT_CONTINUITY": "same_scene_cut"`。
2. `ContinuitySettings` 新增可选字段（默认值保证历史 `ShotSpec` 序列化与哈希零变化，省略空默认值）：
   - `anchor_shot_id: str | None = None`：同场景定场空间锚点镜 ID。
   - `anchor_job_id: str | None = None`：服务端解析写入的已通过定场镜 Job ID。
   - `carry_prev_tail: bool = False`：仅当上一镜发生显著走位、起身、换座或道具移交时置 `True`，触发额外附带上一镜尾段 2.5s 作为 `<Video 2>`。
   - `blocking_anchor: str = Field(default="", max_length=240)`：镜级 180° 轴线与固定地标站位短句（英文或由编译期规范化）。

### 3.2 `media/continuity.py` 多源视觉记忆派生
1. 新增 `continuity_source_jobs(db, project_id: str, spec) -> list[tuple[str, Job]]`（保留原 `continuity_source_job` 作为单源兼容包装）：
   - `cut`：返回 `[]`。
   - `last_frame` / `hard_frame_anchor` / `video_reference` / `audio_reference`：返回单元素 `[("primary", job)]`，行为与现有一致。
   - `same_scene_cut`：
     - 必选主源 `("scene_anchor", anchor_job)`：优先取 `spec.continuity.anchor_job_id` / `anchor_shot_id` 对应的最新 `PASSED` 且未 `stale` 且 `shot_revision` 匹配的 Job；若 `anchor_shot_id` 未填则回退到 `previous_shot_id`。
     - 可选次源 `("prev_tail", prev_job)`：仅当 `spec.continuity.carry_prev_tail is True` 且 `previous_shot_id != anchor_shot_id` 时附加。
2. `derive_continuity_media()` 扩展支持 `mode="same_scene_cut"`：
   - 输出格式：`video/mp4`（复用 `-map 0:v:0 -an -c:v libx264 -pix_fmt yuv420p`，严格剥离音频）。
   - 默认切片窗口（严守 H3 单视频 2–15s、总视频 ≤ 15s 限制）：
     - `scene_anchor`：若源视频 ≤ 5.0s 则取全片（要求 ≥ 2.0s）；若 > 5.0s 则取前 4.0s（或 `[0.5, 4.5]` 避开首帧渐变），时长恒在 `[2.0, 5.0]` 秒。
     - `prev_tail`：取源视频最后 2.5s（若源视频 < 2.5s 且 ≥ 2.0s 则取全片），时长恒在 `[2.0, 3.0]` 秒。
     - 两段合并总参考视频时长 ≤ 8.0s，远低于 H3 15s 上限且显存编码开销可控。
   - `lineage` 记录 `"role_slot": "scene_anchor" | "prev_tail"`，保持内容寻址复用，不重复跑 FFmpeg。
3. **不锁首帧**：`same_scene_cut` 在 `comfy/graph_compiler.py` 中 `guide_slot` 恒为 `None`，绝不挂载 `MiniMaxH3AddGuide(frame_idx=0)`；能力检查通过 `comfy/capabilities.py::continuity_capability("same_scene_cut") -> "video_reference_continuity"` 复用现有校验。

---

## 4. 素材自动化匹配与 12 文件槽位预算衔接

### 4.1 槽位预算前置预留（`services.py::build_reference_manifest`）
- MiniMax H3 `Ref2VA` 硬上限：总文件 ≤ 12（图片 ≤ 9、视频 ≤ 3、音频 ≤ 3）。
- 改造 `build_reference_manifest()`：
  1. 在进入 `resolve_scene_angle_views()` 展开 4 视图前，先统计待注入的 `continuity_derivative` 视频数量（`same_scene_cut` 为 1 或 2）并计入 `current_total`。
  2. 若静态绑定 + 连续性视频合计接近 12，优先压缩场景空景图展开数（从 2 降为 1 或 0），**绝不压缩或丢弃角色 `<Subject N>` 与活跃道具**。

### 4.2 静态空景图与实拍 `<Video 1>` 的防冲突与反打互补
当镜头为 `same_scene_cut` 且已绑定 `scene_anchor` `<Video 1>` 时：
1. **角色图（`<Subject N>`）**：100% 保留，维持“角色参考图至上”原则，杜绝换脸与服装漂移。
2. **场景静态图（`<Picture N>`）按机位关系差异化处理**：
   - **同向切镜 / 中近景 / 特写**：`resolve_scene_angle_views()` 最多展开 **1 张**辅助场景图（不展开 2 张），避免空景图覆盖 `<Video 1>` 中已拍实的人物-环境光照与摆位；若槽位紧张（≥ 11），可省略该同向空景图。
   - **180° 反打镜（`reverse` / `over_shoulder` / 反向机位标签）**：`resolve_scene_angle_views()` 优先挑选**与定场镜机位互补的视角板**（定场镜未拍到的那一面背景墙），保留 1 张作为背景补盲参考，实现“实拍 `<Video 1>` 锁空间与人物相对站位 + 空景视角图补反打背景”。
3. **道具图（`<Picture N>`）**：继续沿用现有 `_prop_is_active_in_shot()` 过滤逻辑，只喂本镜活跃/特写道具。

### 4.3 `manual4` 独立管线同步衔接
保持 `manual4` 与 `director7` 严格代码隔离，在 `manual4` 内部同步完成：
- `manual4/storage/models.py`（及对应 Alembic 迁移）：`M4Shot` / `M4Job` 仅在现有 `continuity_mode` 列允许 `"same_scene_cut"`，并补充可选 `anchor_shot_id: str | None`、`carry_prev_tail: bool = False`、`blocking_anchor: str = ""`（默认值向后兼容旧库）。
- `manual4/prompts/service.py`：`continuity_mode` 白名单扩展为 `{"cut", "same_scene_cut", "last_frame"}`；`build_shot_reference_manifest()` 同步预留 `<Video N>` 槽位并计入 `manifest_digest()`，保证定场镜重拍后下游自动失效。
- `manual4/h3/spec_review.py`：同步识别 `same_scene_cut` 的 `<Video 1>` / `<Video 2>` 派生槽位，防止 Stage 3 审查误报未定义标签或漏报超限。
- `manual4/production/service.py` & `manual4/worker.py`：解析 `same_scene_cut` 的定场锚点源作业并调用 `prepare_continuity_artifact(..., mode="same_scene_cut")`，不走 `last_frame` 的首帧 Guide。

---

## 5. 文学流程边界与分镜书轻量适配

### 5.1 剧本层零改动
`backend/shine/literary/drama.py` 及其 Literary V5 / V5.1 产出保持完全不变（继续使用既有 `expected_exit_state`、`StoryMemorySnapshot`、`staging_isolation`）。

### 5.2 分镜书层（`scene_board`）轻量结构化扩展
仅在 `backend/shine/agents/film_contracts.py`、`backend/shine/agents/crew_prompts.py`（`scene_board` 分支）、`backend/shine/agents/continuity_engine.py`（`review_scene_board`）及 `director/streamline.py`（`scene_board -> ShotSpec` 映射）做以下轻量扩展：

1. **场次级空间拓扑（`SceneSpatialLayout`，可选字段）**：
   - `establishing_anchor_shot_id`（或 `establishing_anchor_ordinal`）：显式指定本场承担空间记忆锚点的定场镜。规则：**优先在前 1–2 镜安排一个交代人物相对站位与固定地标的中全景/全景作为锚点**；若艺术上必须大特写开场，则显式标明首个中全景为定场锚点，禁止盲目拿大特写当 `<Video 1>`。
   - `landmarks`（2–3 条固定环境地标）与 `initial_positions`（人物相对地标的初始左右站位）。
2. **镜级三档衔接与轴线字段（`ShotIntentContinuity` 扩展）**：
   - `mode` 三档明确语义：
     - `cut`：新场次开场、时间跳跃或彻底重建空间。
     - `same_scene_cut`：**同场景内换机位/换景别切镜的默认选项**（挂定场镜 `<Video 1>`）。
     - `last_frame`：同机位/连贯运镜下的连续动作无缝续拍。
   - `carry_prev_tail: bool`：仅当上一镜存在显著走位、起身、换座或道具移交时为 `True`（附带 `<Video 2>`）。
   - `blocking_anchor: str`：一句话锁死本镜 180° 轴线与地标关系（例如 `Li Wei on screen-left beside the wooden desk facing screen-right; Shen Qing on screen-right near the window facing screen-left`）。
3. **`continuity_engine.py::review_scene_board()` 确定性检查**：
   - 检查 1（软告警 / 局部修复）：同场景内非首镜若连续出现无原因的 `cut`（非转场、非隔离空间切换），提示改为 `same_scene_cut` 并绑定本场定场镜。
   - 检查 2（硬规则）：被指定为 `establishing_anchor` 的镜头不得为纯局部大特写（`extreme_close_up` / `insert`），若不合规自动回退或提示重选首个中全景。
   - 检查 3（软告警）：同场景相邻 `same_scene_cut` 镜头在无 `carry_prev_tail=True` 走位声明时，若 `blocking_anchor` 出现明显左右站位互换，触发越轴提醒。

---

## 6. `H3PromptCompiler`（`2.18.0`）编译规则与排程并发

### 6.1 编译器版本升级（`backend/shine/h3/compiler.py`）
- 新增 `LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION = "shine-h3-compiler/2.17.0"` 并加入 `KNOWN_COMPILER_VERSIONS`。
- `COMPILER_VERSION` 升至 **`"shine-h3-compiler/2.18.0"`**；所有 `<= 2.17.0` 版本输出逐字节不变。
- `2.18.0` 针对 `ContinuityMode.SAME_SCENE_CUT` 的编译规则：
  1. **Reference / Subject 定义段**：
     - `<Video 1>`（`scene_anchor`）：`{label} is the establishing spatial, lighting, and staging reference for the current scene.`
     - `<Video 2>`（`prev_tail`，可选）：`{label} is the preceding-shot spatial update showing the latest performer positions and held props.`
  2. **Retention 保留职责段**：
     - `<Video 1>`：`partially_preserved - preserve the exact room architecture, set landmarks, prop placement, color grading, lighting temperature, and relative spatial layout of the performers; do NOT continue its camera framing or ending motion.`
     - `<Video 2>`（可选）：`partially_preserved - preserve only the updated performer positions, posture state, and held props at the end of the preceding shot; do NOT continue its camera angle or motion.`
     - 若存在静态场景图 `<Picture N>`：在 `same_scene_cut` 下将其保留职责调整为 `supplementary background/reverse-angle detail consistent with <Video 1>`，明确 `<Video 1>` 的空间主导权。
  3. **`[Shot 1]` 开头切镜声明与 180° 轴线锁**：
     - 句首显式写明硬切新机位：`At 0.0s, execute a fresh hard cut to the new camera angle specified below within the same physical space established in {anchor_label}; keep identical set landmarks, lighting temperature, and 180-degree spatial axis without continuing or replaying the preceding shot's framing.`
     - 若 `spec.continuity.blocking_anchor` 非空，紧随其后注入空间站位锚点句，形成“视觉 `<Video N>` + 文本轴线”双锁。

### 6.2 排程与依赖并发（`director/contracts.py`、`director/package.py`、`comfyops/production_series.py`）
- **依赖图（DAG）而非纯串行链**：
  - `same_scene_cut` 镜头声明的前置依赖为 `{anchor_shot_id}`（若 `carry_prev_tail=True` 则为 `{anchor_shot_id, previous_shot_id}`）。
  - 在 `production_series.py` 中：定场镜按序先渲染；定场镜 `PASSED` 后，同场景内 `carry_prev_tail=False` 的其余 `same_scene_cut` 镜头互不强依赖，支持单镜独立重抽与局部修复，不再像 `last_frame` 一样一镜重拍牵连整场失效。
  - 若定场镜本身被修订重拍，下游所有引用该 `anchor_shot_id` 的 `same_scene_cut` 镜头通过既有依赖失效机制自动标记待更新。
  - 若前置定场镜尚未 `PASSED`，下游 `same_scene_cut` 镜头按 `AGENTS.md` 既有规则进入 `dependency waiting`，绝不静默降级为无参考 `cut`。

---

## 7. 改动范围、净代码量估算与分阶段计划

### 7.1 受影响模块与净代码量估算
| 模块 | 改动内容 | 预估净增行数 |
| :--- | :--- | :--- |
| `backend/shine/schemas.py` & `comfy/capabilities.py` | `ContinuityMode.SAME_SCENE_CUT`、可选字段与能力映射 | ~45 行 |
| `backend/shine/media/continuity.py` | 多源解析 `continuity_source_jobs` 与 `same_scene_cut` 窗口提取 | ~110 行 |
| `backend/shine/services.py` | `build_reference_manifest` 预算预留、场景图降权/反打互补、多源注入 | ~130 行 |
| `backend/shine/h3/compiler.py` | `2.18.0` 切镜保留职责、硬切句首与 180° 轴线锁（旧版冻结） | ~140 行 |
| `backend/shine/agents/`（`film_contracts.py` / `crew_prompts.py` / `continuity_engine.py`）& `director/`（`streamline.py` / `contracts.py` / `package.py`） | 分镜书空间拓扑/定场锚点/三档语义与 DAG 依赖衔接 | ~220 行 |
| `backend/shine/comfyops/production_series.py` | `same_scene_cut` 1–2 源派生准备与依赖门禁 | ~70 行 |
| `backend/shine/manual4/`（`models.py` / `prompts/service.py` / `h3/spec_review.py` / `production/service.py` / `worker.py` + migration） | 四阶段独立管线同步支持 `same_scene_cut` 与摘要校验 | ~180 行 |
| `backend/tests/`（单测 + 离线 E2E + `recompile_for_provenance` 冻结测试） | 覆盖预算上限、反打互补、分镜书校验、2.17.0 冻结、双管线离线闭环 | ~380 行 |
| **合计** | 生产代码 ~895 行 + 测试 ~380 行（零触碰 `drama.py` 及 `client_review_identity` 钉住文件） | **~1,275 行** |

### 7.2 分阶段执行与实机验收口径
- **Phase 1（离线开发与全量回归，预计 Antigravity 45–75 分钟）**：
  - 完成全量后端改造、Alembic 迁移与离线测试，跑通 `pytest`（含 `test_offline_e2e.py`、`test_v13_*.py`、H3 编译器版本冻结回归、`manual4` 独立回归）、`ruff check` 与前端 `tsc`/`vite build`。
- **Phase 2（本地 RTX 5080 / ComfyUI 真机对照验收，预计 20–35 分钟）**：
  - 严格采用默认快速真机校验配置：**0.5x 分辨率、无二采、无 2X 超分、PDD 8 步加速器、同场景 8 镜**（含 1 个中全景定场镜 + 5 个不同景别/正反打 `same_scene_cut` + 1 个 `carry_prev_tail=True` 走位切镜 + 1 个 `last_frame` 对照）。
  - 同种子 A/B 对比（旧版 `cut` vs 新版 `same_scene_cut`），重点验收：1) 人物左右站位与 180° 轴线零越轴；2) 背景固定地标与光影色温一致；3) 反打镜背景自然无穿帮；4) 0.0s 干净硬切无拖影/卡死首帧；5) 全程 16GB 显存无 OOM。
  - 验收报告 `.md` 入库 `docs/`，视频/截图/日志证据严格留在 `<测试根>\acceptance\<轮次>\evidence\`。
