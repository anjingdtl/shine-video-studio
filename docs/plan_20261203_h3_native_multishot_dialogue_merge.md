# Shine Video Studio — 同场景正反打「单次 10–14s 原生 Multi-Shot 合并」架构设计规范

**文档版本**：v1.0（2026-12-03）  
**基线提交**：`e282c9c`（`shine-h3-compiler/2.19.0`）  
**目标编译器版本**：`shine-h3-compiler/2.20.0`（`<= 2.19.0` 全 27 个历史版本逐字节冻结）  
**核心定位**：作为已验收的 `same_scene_cut`（单镜独立切镜）的**互补能力**，专门用于同场景核心对话正反打 / 反应短镜组，通过单次 10–14s MiniMax-H3 `Ref2VA` 扩散采样共享全局时空注意力，同时解决“自由换机位/反打”与“服化几何/背景零漂移”。

---

## 1. 背景与现状瓶颈（基于仓库实查）

R1–R5 真机验收已证实 MiniMax-H3 `Ref2VA` 在多段独立 5s 请求下的物理边界：
- 喂带人实拍参考（`<Video>` / `<Picture>`）会触发构图吸附（shot-type collapse），只适合同景别延续或 `carry_prev_tail=True` 连续调度；
- 喂无人空景板能干净切镜，但独立请求间人物重新摆位仍有跨种子细微波动（如头盔冠饰几何、头顶留白、暗影落点）。

仓库**已具备**多镜头单次生成底座（`schemas.py::InternalCut` 已允许 `max_length=19`，`H3PromptCompiler` 已原生输出 `[Shot 1] / [Shot 2]`），当前阻碍 10–14s 重场戏正反打落地的只有 **4 处精确瓶颈**：
1. **`scene_director.py` 写死了 `internal_cuts` 上限为 `max_length=1`**（最多 1 个内切 = 2 个子镜），无法容纳 3 镜正反打节奏（如 A 问 → B 180° 反打答 → A/双人反应）。
2. **`services.py::resolve_scene_angle_views()` 只看开镜 `shot_spec.camera` 选视角板**，不检查 `internal_cuts[].visual_description` 中是否出现 180° 反打，导致单次多镜头正反打只带了正面空景板、缺反打墙面参考。
3. **`H3PromptCompiler` 对 `[Shot 2]` / `[Shot 3]` 缺少显式硬切与子镜视角板绑定声明**（当前仅拼 `[Shot 2] At 00:04.500, {visual_description}`），容易弱化成慢摇或丢失 180° 轴线/反打板绑定。
4. **RTX 5080（16 GB VRAM）下 10–14s（`243–328 frames`）显存边界尚未实机标定**（5s `124 frames` 峰值约 `15.5 GB`），需在 Phase 2 首步做显存与时长阶梯探测，严防 OOM。

---

## 2. `AGENTS.md` 三原则与红线审计

| 原则 / 红线 | 本方案落点 | 审计结论 |
| :--- | :--- | :--- |
| **一套事实** | 复用既有 `ShotSpec.internal_cuts`（`InternalCut`）与 `shot.bindings`（4-view `scene_sheet` 绑定）。**不修改 `schemas.py`，不新增数据库列或迁移，不新增平行切镜表。** | PASS |
| **一个裁决** | 正反打视角识别统一复用 `media/continuity.py::is_reverse_scene_view()`；双视角空景板展开统一由 `services.py::resolve_scene_angle_views()` 裁决；分镜合并资格与节拍校验统一由 `agents/continuity_engine.py::review_scene_board()` 与 `scene_director.py` 裁决。 | PASS |
| **一个执行者** | 提示词编译唯一入口 `H3PromptCompiler`（`2.20.0`）；图编译唯一入口 `comfy/graph_compiler.py`；排产唯一入口 `ProductionSeries` / 常驻 Worker。 | PASS |
| **红线：零触碰 `client_review_identity._FILES` 全部 27 个文件** | **本次不修改 `schemas.py`、`worker.py`、`native.py`、`preproduction.py` 等全部 27 个钉住文件**，`review_client_identity()` 保持 `1e5bb88a7412...` 逐字节不变，**零触发 VLM/ASR 重校准**。 | PASS |
| **红线：零触碰 `literary/drama.py`** | 剧本正文、编剧/场记解耦零改动。 | PASS |
| **红线：用户既定不变量** | 1) 角色参考图 `<Subject N>` 100% 保留；2) BGM 禁用（`N/A`）；3) 零全局 UI 开关（通过分镜导演自动识别重场戏正反打组路由）；4) `director7` 与 `manual4` 保持严格隔离。 | PASS |

---

## 3. 核心架构设计

### 3.1 分镜导演：重场戏正反打自动合并规则（`scene_director.py`、`continuity_engine.py`、`acting_director.py`）
1. **放宽 `internal_cuts` 上限至 `max_length=2`（最多 3 个子镜）**：
   - `backend/shine/agents/scene_director.py`：`DirectedShot.internal_cuts` 与 `SkeletonShot.internal_cuts` 由 `max_length=1` 放宽为 `max_length=2`。
   - `backend/shine/agents/acting_director.py`：解除对 `internal_cuts[0]` 的单切点硬编码，支持按索引遍历所有内切点及其子镜时间窗。
2. **明确的自动合并准入条件（自动路由、零 UI 负担）**：
   - 仅当同场景连续 2–3 个节拍同时满足以下条件时，鼓励合并为 1 条 Multi-Shot `ShotSpec`：
     1. 属于同一物理空间内的**对话正反打 / 反应短镜组**（如 `MCU A → 180° OTS/MCU B → MCU/CU A`）；
     2. 合并总时长落在 **`8.5s–13.7s`**（对齐 H3 `17k+5` 帧格，不超过项目单镜上限与 15s 硬上限，优先控制在 `10.1s` / `12.25s` 档位兼顾 16GB 显存）；
     3. **每个子镜独立时长 ≥ 2.5s**（给对白口型与情绪反应留足稳定时间，避免闪切）；
     4. 合并组内角色与活跃道具集合稳定（总参考文件数严格 ≤ 12）。
   - **不合并边界（继续交由 `same_scene_cut` / `last_frame` / `cut`）**：大空间长距离走位、跨场景转场、单镜超过 8s 的长调度、或需要超 12 个参考文件的群戏。
3. **`review_scene_board()` 确定性校验补强**：
   - 校验多内切点时间戳严格递增（`0 < cut[0].start_s < cut[1].start_s < duration_s`）且每段子镜时长 ≥ `2.0s`（正反打合并推荐 ≥ `2.5s`）。
   - 校验 `shot.beat_ids` 与 `internal_cuts[i].beat_ids` 互斥无重漏；每条对白严格落在其归属子镜的时间窗内，禁止跨切点截断台词。

### 3.2 素材自动匹配：单镜「正面 + 反打」双视角空景板联动（`services.py`、`media/continuity.py`）
- 在 `media/continuity.py` 提供单一纯函数 `internal_cut_requests_reverse(cut_text: str) -> bool`（复用与 `is_reverse_scene_view()` 同源的反打词表，如 `reverse`、`over-the-shoulder`、`ots`、`180-degree`、`counter-shot`、`反打`、`过肩`）。
- 改造 `services.py::resolve_scene_angle_views()`：
  1. 当 `shot_spec.internal_cuts` 非空，且开镜为 `front`（或非反打视角）而任一 `internal_cut.visual_description` 命中反打需求（或反之：开镜为 `reverse` 而内切切回 `front`），且 `extra_image_slots >= 1`、`extra_total_slots >= 1` 时：
     - **自动展开为 2 张互补空景板**：`[opening_plate (front), complementary_plate (reverse)]`，并在每张 `ReferenceManifestItem` 的 `role` 标记清晰（`scene_angle:front` / `scene_angle:reverse`）。
     - **严格缺失门禁**：若场景带 4-view `scene_sheet` 且内切需要反打板，但 `reverse` 板缺失或文件不可读，复用既有 `SceneAnglePlateError`（HTTP 409）具名阻断，绝不静默塞入 `left`/`right` 退化板或四宫格合图。
     - **不主动塞入质量不稳的 `left`/`right` 侧面板**：正反打多镜头合并优先只配对 `front` + `reverse` 双板（契合 R5 实机复核中左右 3/4 板易退化的经验）。
  2. 槽位预算：角色 `<Subject N>` 与活跃道具优先级最高；若 12 文件预算紧张（`extra_total_slots == 0`），按既定优先级保留主视角板并记告警，绝不裁剪角色图。

### 3.3 `H3PromptCompiler` 升级至 `shine-h3-compiler/2.20.0`（`backend/shine/h3/compiler.py`）
- 冻结 `LEGACY_SHOT_SCOPED_STAGING_V219_COMPILER_VERSION = "shine-h3-compiler/2.19.0"` 并加入 `KNOWN_COMPILER_VERSIONS`；`COMPILER_VERSION` 升至 **`"shine-h3-compiler/2.20.0"`**（所有 `<= 2.19.0` 版本逐字节不变）。
- `2.20.0` 对**多子镜正反打（`len(spec.internal_cuts) >= 1`）**的专属编译增强：
  1. **双视角板明确分工（Subject / Retention 段）**：
     - 当 manifest 同时存在 `scene_angle:front`（如 `<Picture 3>`）与 `scene_angle:reverse`（如 `<Picture 4>`）时，在定义与保留段明确写出：`<Picture 3>` 为正面机位背景，`<Picture 4>` 为 180° 反打机位背景，两者同属同一连续物理空间与光影色温。
  2. **子镜 `[Shot 2]` / `[Shot 3]` 显式硬切与轴线锁**：
     - 每个 `[Shot k]` 开头明确声明为**干净硬切（`hard cut`）**而非摇镜/拉镜，并当子镜命中反打且 manifest 存在反打板时，显式绑定对应反打 `<Picture N>`：
       `[Shot 2] At 00:04.000, hard cut to the 180-degree reverse angle within the same continuous space (referencing <Picture 4> for the reverse background), preserving identical costume geometry, lighting temperature, and screen-left/screen-right axis: ...`
     - 若切回正面（`[Shot 3]`），显式回绑 `<Picture 3>`，确保 3 镜往返正反打背景不漂移、服化不形变。
  3. **对白与口型严格归属子镜**：保留现有 `block_of(seconds)` 归属逻辑，确保每个子镜的发言人只在自己的子镜窗内开口，非说话方闭口/做无声听觉反应（延续 `2.17.0` 闭口铁律）。

---

## 4. 改动范围、净代码量估算与分阶段验收计划

### 4.1 受影响模块与净代码量估算
| 模块 | 改动内容 | 预估净增行数 |
| :--- | :--- | :--- |
| `backend/shine/media/continuity.py` | 抽离共享 `internal_cut_requests_reverse()` 纯函数 | ~30 行 |
| `backend/shine/services.py` | `resolve_scene_angle_views()` 识别多镜头反打内切并配对 `front` + `reverse` 双板（含 409 缺失门禁） | ~75 行 |
| `backend/shine/agents/scene_director.py`、`acting_director.py`、`continuity_engine.py` | 放宽 `internal_cuts` 至 `max_length=2`、多切点动作补丁、正反打合并准入与时间窗校验 | ~140 行 |
| `backend/shine/h3/compiler.py` | 冻结 `2.19.0`，升至 `2.20.0`：双板分工声明 + `[Shot 2]/[Shot 3]` 硬切与轴线/反打板绑定 | ~120 行 |
| `backend/tests/test_native_multishot_dialogue_v220.py`（新增）+ 既有测试微调 | 覆盖 `2.19.0` 逐字节冻结、2 内切（3 子镜）编译、双视角板配对与 409 门禁、12 槽位预算、时间窗/对白防跨切校验 | ~280 行 |
| **合计** | 生产代码 ~365 行 + 测试 ~280 行（**零修改 `schemas.py` / 27 个审片钉住文件 / `drama.py` / 前端 / DB 迁移**） | **~645 行** |

### 4.2 分阶段执行与实机验收口径
- **Phase 1（离线实现与全量回归，预计 Antigravity 30–50 分钟）**：
  - 完成上述 4 个模块改造与专项单测；跑通全量 8 分片后端回归、`ruff`、27 个历史编译器版本逐字节冻结回放、Copilot 双契约、`manual4` 静态隔离与前端 `tsc`/build/Vitest。
  - 严格验证 `review_client_identity()` 与基线 `e282c9c` 逐字节一致。
- **Phase 2（本地 RTX 5080 / ComfyUI 显存阶梯探测 + A/B 实机对照，预计 25–40 分钟）**：
  - **Step 2A（显存可行性阶梯探针，0.5x + PDD 8 步，无二采/无 2X）**：用香积寺双将对峙场景（`front` + `reverse` 双空景板 + 2 个角色图 = 4 `LoadImage`，`seed=77`）先测 **10.1s（243 帧，2 子镜正反打）** 与 **12.25s（294 帧，3 子镜正反打）**，实测峰值显存与耗时，确定 RTX 5080（16 GB）下安全时长上限（若 12.25s 逼近 OOM 则明确记录安全上限为 10.1s 并在 `scene_director.py` 锁定该上限）。
  - **Step 2B（同种子同素材 A/B 对照）**：将 **1 条 10–12s Multi-Shot 3 子镜（`B1/B2/B3` 正反打合并）** 与 **R4b/R5 的 3 条独立 5s `same_scene_cut` 镜头** 在相同主素材与 `seed=77` + `seed=137` 下逐帧对比，重点核查：
    1. 切点前后（`[Shot 1]→[Shot 2]→[Shot 3]`）是否干净硬切（无慢摇、无过渡残影）；
    2. 跨子镜的**头盔冠饰几何、盔甲细节、天色光照、背景地标**是否显著优于独立 5s 切镜；
    3. 正反打 180° 轴线与对白口型归属是否准确；
    4. GPU 租约 100% 干净 `RELEASED`，测试根清理后 `< 2 GiB`。
  - 验收报告入库 `docs/ACCEPTANCE_20261203_H3_NATIVE_MULTISHOT_MERGE.md`（仅 `.md` 入库，原片与拼图留本机 `<测试根>\acceptance\20261203_h3_native_multishot\evidence\`）。
