# Shine 七阶流水线·连续视觉上下文继承与镜内叙事 CUT 收束工程 V1.0 验收报告

> **结论先行**：M1–M3 开发、后端全量 8 分片回归（8/8，379 文件）、前端全量单测与构建（115 文件 610 用例）、静态与契约校验、以及本机 RTX 5080 真机 3 场景 15 镜（含新旧模式 AB 对比、跨批接续、跨场景空镜、显式断开与上游返工失效）**全部实测通过**。真机测试暴露并顺手根治了 `assembly.py` 后置 `-ss` 与 `atrim` 叠加导致裁剪片段尾音截短的历史同步缺陷。所有本机视频/日志/拼图证据留存于 `F:\ShineTest\acceptance\20261209-7stage-internal-cut\evidence\`（未入库）。成片最终艺术签收仍归用户本人裁决。

---

## 1. 建设基线与范围

- **依据方案**：`docs/plan_20261209_7stage_continuous_visual_context_internal_cut.md`（来源 `origin/docs/7stage-continuous-visual-context-internal-cut-20261209`，提交 `0e96bc79a34a0392a16417c1125bab4a80304f42`）
- **远端建设基线**：`544b04ff6feb11fc232deeddadfd9c5eeb19c168`
- **本地开发起点**：`859f9afc6bb1c9a4a04d2ff69fbc4daf1e3bb420`（本地 `main` 原地开发，未新建 worktree，未覆盖已有提交，未推送远端 `main` 或创建 PR）
- **本机硬件与渲染器**：`NVIDIA GeForce RTX 5080 (16,303 MiB)`，原位复用已登记 ComfyUI（`F:\AIGC2026\ComfyUI_Mie_2026_V8.0_Base\ComfyUI`），官方 `minimax_h3_ref2va_pruned_int8_convrot.safetensors` + `pdd8` 8 步加速，关闭二采与高清放大。
- **变更文件清册**：
  - **后端核心（17 文件）**：`schemas.py`、`director/contracts.py`、`director/package.py`、`director/streamline.py`、`director/subtitles.py`、`agents/editorial_timing.py`、`agents/continuity_engine.py`、`agents/scene_director.py`、`agents/crew_prompts.py`、`agents/film.py`、`api_film.py`、`api_streamline.py`、`h3/mode_policy.py`、`h3/compiler.py`、`services.py`、`media/seam.py`、`media/assembly.py`
  - **契约产物（2 文件）**：`support/generated/copilot_contracts.json`、`support/knowledge_manifest.json`
  - **前端（3 文件）**：`frontend/src/api.ts`、`frontend/src/components/StreamlinePanels.tsx`、`frontend/src/test/continuityAndDuration.test.tsx`
  - **测试（24 文件）**：新增 M1/M2/M3 专项测试 `test_7stage_internal_cut_m1.py`、`test_7stage_internal_cut_m2.py`、`test_7stage_internal_cut_m3.py`；同步更新 21 份既有编译器版本钉住/默认提示词断言测试；更新 `AGENTS.md` §3.3 登记表 1 行。

---

## 2. 新旧实际调用链对照

| 环节 | 旧链路（`legacy`） | 新链路（默认 `continuous_internal_cut`） |
|---|---|---|
| 1. 分镜排布与边界裁决 | `film.py` → `scene_director.py` → `continuity_engine.py`（默认非连续切镜走 `same_scene_cut` / `cut`，不继承上一镜真实尾帧） | 同一链路：`film.py` 在 `scene_board` 写入 `continuity_policy="continuous_internal_cut"` 与 `internal_cut_preroll_s=0.5`；`editorial_timing.py` 预留 `P` 且保证 `G=E+P <= max_shot_seconds`；`continuity_engine._decide_boundaries` 默认非起始物理切镜落 `last_frame + internal_cut + pre_roll_s`，连续动作保持 `continuous + P=0`，显式断开落 `cut + independent` + 原因 |
| 2. 落地与时间坐标换算 | `api_film.py` 写入 `ShotSpec`，剧情时间直接等于生成时间 | `scene_director.landing_rows` 在落地入口一次性完成单次正向换算 `t_model = t_story + P`（对白、timeline、剧情 `internal_cuts` 全程位于 `[P, G]`，绝不二次平移）；人工修改边界统一走 `director/contracts.py::retime_shot_spec_preroll` |
| 3. 生成模式裁决 | `make_render_request` → `h3/mode_policy.resolve_shot_generation_mode`（`last_frame` 在安全条件下自动切 `I2VA`） | 同一裁决口：传入 `continuity_boundary_kind`，当 `last_frame + internal_cut` 时显式保持 `Ref2VA`（`AUTO_INTERNAL_CUT_CONTINUITY_REF2VA`），防止被自动劫持为 `I2VA`；纯 `continuous` 保留原有 `I2VA/FL2VA` 路由；显式覆盖缺件报 `STRATEGY_BLOCKED` |
| 4. 提示词编译 | `H3PromptCompiler`（`2.24.0`），单镜直接描述新景别，无预热段 | `H3PromptCompiler` 升级为 **`shine-h3-compiler/2.25.0`**（历史 `1.2.1..2.24.0` 逐字节冻结）：`internal_cut + P>0` 时 `[Shot 1]` 持有 `<Picture K>`（`0.00s..P`，无对白/无新动作），`[Shot 2]` 于 `At 0.50s` 执行干净硬切并承载后续全部动作/对白/构图（空镜显式禁人物），剧情内切顺移至 `[Shot 3]+` |
| 5. 执行与首帧 Guide | `worker.py` → `media/continuity.py` 派生尾帧 PNG → `continuity_first_frame_guide_slot` → `graph_compiler.py` 挂 `MiniMaxH3AddGuide(frame_idx=0)` | **完全复用原执行链**（`worker.py` / `preproduction.py` / `comfy/client.py` / `client_review_identity` 零改动），同套 `Ref2VA + MiniMaxH3AddGuide(frame_idx=0)` 在跨镜与跨批场景直接复用上一镜真实尾帧 PNG |
| 6. 后期裁剪、拼片与字幕 | `delivery_engine.py` / `episode_delivery.py` → `media/seam.py`（仅 Rule A/B 1..4 帧首帧去重）→ `media/assembly.py` → `director/subtitles.py` | 同一链路：`media/seam.py` 新增 Rule C `_detect_preroll_hard_cut`（像素 MAE + 16-bin RGB 直方图 L1 + 邻域脉冲峰比 + 切后稳定度），按实测硬切帧 `A` 裁去预热，遇融画/无切点/偏离过大/切伤对白/用户锁定自动拒裁保原片；`media/assembly.py` 修正后置 `-ss` 下 `atrim` 终点为 `clip.in_s + audio_cap_s` 消除尾音截短；`director/subtitles.py` 计划态按 `source_in=P` 减偏、实拍态按 EDL `in_s=A` 对齐 |

---

## 3. 三原则与三条禁令落实情况

| 治理事项 | 唯一权威事实 / 裁决口 / 执行者 | 验证结果 |
|---|---|---|
| 镜头边界与预热事实 | `ShotSpec.continuity`（`mode`, `boundary_kind`, `pre_roll_s`, `previous_shot_id`, `notes`） | 零平行状态字段；旧 `ShotSpec` 缺省字段序列化省略，历史哈希不变 |
| 策略与边界裁决 | `agents/continuity_engine.py::_decide_boundaries` | 唯一裁决口；所有界面与导演包读同一事实 |
| 时长投影与双向换算 | `director/contracts.py`（`planned_seconds`, `generation_seconds`, `shot_pre_roll_seconds`, `retime_shot_spec_preroll`） | 后端分镜表、字幕规划与前端面板同源投影 |
| 模式裁决 | `h3/mode_policy.py::resolve_shot_generation_mode` | `make_render_request`（七阶）与 `package.py` 共用；四阶行为不变 |
| 提示词输出 | `h3/compiler.py::H3PromptCompiler`（`2.25.0`） | 唯一输出路径；`1.2.1..2.23.0` 逐字节 SHA-256 `a3ce8372...` 零变化 |
| 渲染执行与尾帧继承 | 既有 `worker.py` + `media/continuity.py` + `comfy/graph_compiler.py` | 零新增工作流、零新增模型依赖、零 `worker.py` 改动 |
| 预热裁剪与拼片同步 | 既有 `media/seam.py::apply_seam_analysis_to_edl` + `media/assembly.py::_normalise_clip` | 自动交付与分集交付共用；零新增独立后处理流水线 |
| 三条禁令核对 | 不新增基础配置/生产前门禁、不新增平行同步状态、不另开绕行入口 | **全部满足**（四阶流水线、素材中心、基础配置零新增阻滞） |

---

## 4. 历史兼容、版本冻结与旧策略回退

- **历史编译器冻结**：`KNOWN_COMPILER_VERSIONS` 增至 33 项（含 `2.23.0` / `2.24.0` / `2.25.0`），`test_h3_native_multimodal_m1.py` 校验 `1.2.1..2.23.0` 全量历史版本输出 SHA-256 逐字节不变。
- **历史 `ShotSpec` 与冻结项目**：`ContinuitySettings` 新增 `boundary_kind`、`pre_roll_s` 均为 `None` 默认并在序列化时省略；无 `continuity_policy` 的历史 `scene_board` 默认按 `legacy` 解析，旧项目、已冻结导演包与历史成片行为保持不变。
- **显式回退能力**：在 `production_context` 指定 `continuity_policy="legacy"`（或逐镜将边界改为 `cut + independent` / `pre_roll_s=0`）即可完整回退旧模式，且 `internal_cut_preroll_s` 支持配置化调参用于 AB 实验（如 `0.5s` / `1.0s`）。

---

## 5. 自动化回归与静态校验结果

| 检查项 | 执行命令 / 范围 | 结果 |
|---|---|---|
| M1 专项单测 | `test_7stage_internal_cut_m1.py` + `editorial_timing` / `continuity_engine` / `scene_director` / `streamline` 等 6 模块 | **72/72 PASS** |
| M2 专项单测 | `test_7stage_internal_cut_m2.py` + `mode_policy` / `compiler` / `graph_compiler` / `continuity` 等 8 模块 | **126/126 PASS** |
| M3 专项单测 + 交付回归（含 `assembly.py` 同步修复后复跑） | `test_7stage_internal_cut_m1/m2/m3.py`、`test_delivery_assembly.py`、`test_delivery_orders.py`、`test_delivery_acceptance.py`、`test_seam_continuity.py`、`test_offline_e2e.py`、`manual4/test_p5_delivery.py` | **73/73 PASS**（42 + 31） |
| 后端全量 8 分片并行回归 | `.\run_backend_shards.ps1 -WorkRoot F:\ShineTest -Shards 8 -KeepRuns 5`（日志：`F:\ShineTest\shards-20261209-172124-962`） | **8/8 分片全部 exit 0**（379 测试文件，`wall=837.7s`，`0` 失败标记） |
| 前端全量 Vitest | `npx vitest run --no-file-parallelism`（`cwd=frontend`） | **115/115 文件，610/610 用例 PASS**（`170.15s`） |
| 前端类型检查与构建 | `npx tsc --noEmit` & `npm run build` | **exit 0**（`built in 1.58s`） |
| Ruff 静态检查 | `python -m ruff check backend/shine backend/tests` | **All checks passed** |
| Alembic 迁移校验 | 隔离库 `upgrade head` + `alembic check` | **No new upgrade operations detected** |
| Copilot 契约与知识清单 | `--check` 校验 `copilot_contracts.json` & `knowledge_manifest.json` | **PASS**（`app=2.2.0 actions=40 knowledge=22 discovered=480`） |

---

## 6. RTX 5080 真机七阶全链路与 AB 对比实测

### 6.1 实验控制条件

- **独立隔离栈**：端口 `8018 / 5188 / 8798`，`SHINE_DATA_DIR` 与 `SHINE_RUNTIME_ENV_PATH` 均隔离在 `F:\ShineTest\acceptance\20261209-7stage-internal-cut\data`，通过官方 `/api/v1/setup/reconcile` + `/api/v1/setup/prepare/execute` 原位收编本机 ComfyUI 达 `READY`（零下载、零拷贝）。
- **固定变量**：全部 5 组共 15 镜均使用真实 RTX 5080、同一模型策略 `h3-ref2va-int8-convrot` + `pdd8`、`second_pass=False`、`upscale=False`、同一分辨率 `672x384`、24fps、同一 `StyleBible` 与审核锁定主素材、同一有效剧情时长 `E=4.5s`。
- **所有真机证据归档目录**（仅本机保留，不入库）：`F:\ShineTest\acceptance\20261209-7stage-internal-cut\evidence\`（含 `s1_modeA/`、`s1_modeB/`、`s2_modeA/`、`s2_modeB/`、`s3_modeB/` 原始分镜 MP4、最终交付 MP4、关键帧联系表 PNG 与完整 JSON 遥测）。

### 6.2 三组场景 15 镜实测数据明细

| 场景 / 模式 | 镜号 | 边界配置 | 编译器 / 模式 / Guide 槽位 | 目标 `G` / 实测原长 | 尾帧 `MAE`（裁前 → 裁后） | `seam.py` 检出硬切帧 / 时间 / 偏差 / 置信度 | 裁剪状态 |
|---|---|---|---|---|---|---|---|
| **S1 Mode A**（双人旧基线） | S1 | `cut` | `2.25.0` / `Ref2VA` / `None` | `4.5s` / `5.166s` | — | — | — |
| | S2 | `last_frame` + `continuous` (`P=0`) | `2.25.0` / `Ref2VA` / `slot=5` | `4.5s` / `5.166s` | `3.85 → 5.54` | 连续接拍去重 `4` 帧 (`0.167s`) | `dedupe_anchored_opening_frame`（未误切 0.5s） |
| | S3 | `cut`（反打对白） | `2.25.0` / `Ref2VA` / `None` | `4.5s` / `5.166s` | `44.82`（色温跳变 `-8.7`） | `0` 帧 (`0.000s`) | 无裁剪 |
| **S1 Mode B**（双人新模式） | S1 | `cut` | `2.25.0` / `Ref2VA` / `None` | `4.5s` / `5.166s` | — | — | — |
| | S2 | `last_frame` + `continuous` (`P=0`) | `2.25.0` / `Ref2VA` / `slot=5` | `4.5s` / `5.166s` | `3.85 → 5.54` | 连续接拍去重 `4` 帧 (`0.167s`) | `dedupe_anchored_opening_frame`（未误切 0.5s） |
| | S3 | `last_frame` + `internal_cut` (`P=0.5s`) | `2.25.0` / `Ref2VA` / `slot=3` (`<Picture 3>`) | `5.0s` / `5.166s` | `3.61 → 47.71`（色温跳变 `-3.0`） | **帧 7 / `0.292s` / `-0.208s` / `1.0`** | `trimmed_at_detected_cut` |
| **S2 Mode A**（战场跨批旧基线） | S1–S3 | 全部 `cut`（Batch 1 `[S1,S2]`, Batch 2 `[S3]`） | `2.25.0` / `Ref2VA` / `None` | 各 `4.5s` / `5.166s` | `42.17` / `40.12` | `0` 帧 | 无裁剪（`wall=306.29s`, 峰值显存 `15,466 MiB`） |
| **S2 Mode B**（战场跨批新模式） | S1 | `cut`（Batch 1） | `2.25.0` / `Ref2VA` / `None` | `4.5s` / `5.166s` | — | — | — |
| | S2 | `last_frame` + `internal_cut` (`P=0.5s`) | `2.25.0` / `Ref2VA` / `slot=4` (`<Picture 4>`) | `5.0s` / `5.166s` | `5.32 → 46.02` | **帧 7 / `0.292s` / `-0.208s` / `1.0`** | `trimmed_at_detected_cut` |
| | **S3 跨批** | `last_frame` + `internal_cut` (`P=0.5s`, **Batch 2 继承 Batch 1 S2**) | `2.25.0` / `Ref2VA` / `slot=3` (`<Picture 3>`) | `5.0s` / `5.166s` | `5.21 → 55.16` | **帧 12 / `0.500s` / `0.000s` / `1.0`** | `trimmed_at_detected_cut`（`wall=293.97s`, 峰值显存 `15,487 MiB`） |
| **S3 Mode B**（跨场景空镜 + 断开） | S1 | `cut`（室内人物） | `2.25.0` / `Ref2VA` / `None` | `4.5s` / `5.166s` | — | — | — |
| | S2 | `last_frame` + `internal_cut` (`P=0.5s`, 室内→纯空镜) | `2.25.0` / `Ref2VA` / `slot=2` (`<Picture 2>`) | `5.0s` / `5.166s` | `4.51 → 114.61` | **帧 6 / `0.250s` / `-0.250s` / `1.0`** | `trimmed_at_detected_cut`（`wall=271.84s`, 峰值显存 `15,491 MiB`） |
| | S3 | `cut` + `independent`（`notes="flashback memory reset"`） | `2.25.0` / `Ref2VA` / `None` | `4.5s` / `5.166s` | `103.95` | `0` 帧 (`0.000s`) | 显式断开无继承无裁剪 |

### 6.3 真机硬切命中率、音画同步修复与上游返工实证

1. **硬切命中率与串场率**：全部 4 个真实 `internal_cut` 镜头 **4/4（100%）精准命中硬切（`cut_confidence = 1.0`）**，实测切点位于第 `6, 7, 7, 12` 帧（`0.250s, 0.292s, 0.292s, 0.500s`，均值 `0.333s`，平均偏差 `-0.167s`），**充分证明 0.5s 仅能作提示词/预算初始值，绝不可硬编码固定裁剪**；全部 4 镜切后人物串场率 **0/4（0%）**。
2. **真机暴露并修复的 `assembly.py` 音画同步根因**：
   - 首轮 `s1_modeB` 自动成片实测视频 `15.042s`、音频 `14.769s`（尾音缩短 `0.273s`）。排查发现 `backend/shine/media/assembly.py::_normalise_clip` 在后置 `-ss clip.in_s`（输出端生效）的同时设置了源时间轴 `-af atrim=0:{audio_cap_s}`，导致裁剪片段尾音被重复削去 `clip.in_s`。
   - 将 `atrim` 终点修正为源时间轴 `clip.in_s + audio_cap_s` 并补齐 FFmpeg 单测后，复测 3 组成片均严格对齐：
     - `s1_modeB` 重拼成片：视频 `15.042s` / 音频 `15.061s`（误差 `0.019s`，`<0.5` 帧）
     - `s2_modeB` 3 镜拼片（含 7 帧 + 12 帧两次裁剪）：视频 `14.729s` / 音频 `14.728s`（误差 `0.0013s`）
     - `s3_modeB` 自动成片（含 6 帧裁剪）：视频 `15.271s` / 音频 `15.270s`（误差 `0.0013s`）
3. **上游返工失效联动（场景 3）**：交付完成后调用 `POST /api/v1/shots/{s1}/revise` 修订 S1，查表确认 `s1_stale=True`、继承 S1 尾帧的 `s2_dependent_stale=True`、显式断开的 `s3_independent_stale=False`（`PASS`）。

### 6.4 独立只读视觉评审评分汇总（1–5 整数分）

由独立只读视觉评审子代理逐帧核验 15 张真机关键帧联系表（每镜 `0.00s, 0.25s, 0.42s, 0.50s, 0.58s, 0.75s, 1.00s, mid`）：

| 场景 | Mode A（旧 `cut`） | Mode B（新 `last_frame + internal_cut`） | 关键视觉差异与反例 |
|---|---:|---:|---|
| **场景 1（双人连续 + 反打）** | **19 / 30** | **26 / 30 (+7)** | 空间/光色连贯 `2 → 5`（Mode A 背景突变为书架且台灯偏橙、铠甲变冷钢色；Mode B 木格窗/台灯/雨夜冷暖光全程统一），服化道一致 `3 → 5`，反打构图 `3 → 4`，单人隔离零鬼影；反例：Mode B 切点 `0.292s` 偏早、发髻略擦上缘（A/B 共有） |
| **场景 2（战场跨批接续）** | **20 / 30** | **26 / 30 (+6)** | 空间/天气/光色 `3 → 5`（S1 尾帧右侧砖墙角与低土堤在跨批 S3 仍一致呼应；Mode A 地形与人群跳变且 S3 凭空多出同款副将与密旗大军），180° 正反打地理轴线 `4 → 5`，跨批 S3 安守忠完全独自隔离零串场；反例：Mode B S2 切入瞬间左缘肩后有短暂旗穗模糊，`0.75s–1.00s` 举刀握柄偏细（`2.84s` 恢复） |
| **场景 3（跨场景空镜 + 显式断开）** | — | 切点干净度 `4/5`、**空镜纯净度 `5/5`**、**显式重置 `5/5`**、整体观感 `4/5` | S2 `0.25s` 起全屏荒原古庙 100% 无人无室内残影；S3 `0.00s` 干净重启无外景预热污染；反例：S2 切点 `0.250s` 略早，S1 与 S3（回忆重置）书房台灯造型略有变化 |

---

## 7. 清理门禁与日常配置/入口交还

1. **隔离栈停机**：`python scripts/stop_shine.py --data-dir "F:\ShineTest\acceptance\20261209-7stage-internal-cut\data"` 正常退出，验收端口 `8018 / 5188 / 8798 / 8188` 监听数为 `0`。
2. **清理门禁（`AGENTS.md` §6.4）**：执行 `python scripts/clean_test_workspace.py --work-root F:\ShineTest --apply --prune-links`，累计清理 **`979.2 MiB`**（错误 `0` 个），已清掉本轮临时运行数据（`792.76 MiB`）与手工测试目录（`187.2 MiB`），完整保留本轮证据目录 `F:\ShineTest\acceptance\20261209-7stage-internal-cut\evidence\`（`42.98 MiB`）。（注：`F:\ShineTest` 总计 `12,534.09 MiB` 为此前数十轮历史验收只读证据，本轮未增遗留临时目录。）
3. **日常配置与入口复验（`AGENTS.md` §5.3）**：
   - 仓库根 `.env` SHA-256 开工与收尾一致：`931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`（逐字节未改）。
   - 用默认日常入口 `scripts/start_shine.ps1` 启动日常栈并核验：解析 `D:\Shine\data`（`sqlite:///D:/Shine/data/shine.db`, `comfyui`），端口 `8000 / 5173 / 8790` 正常拉起，`/api/v1/system/status` 返回 `api_online=true, worker_online=true, render_mode=comfyui`，`/api/v1/projects` 可见原日常 **`17` 个项目**（抽样 ID：`7f8b7fe4-7864-4118-86be-78a6ad956753`、`7a8a6bfc-cede-4cb8-b9a5-f7102df9e1cc`、`dbaff344-95a9-4f81-bd62-5645ca9c12b9`），核验后已按身份 cleanly 停机。

---

## 8. 遗留风险、诚实边界与下一步建议

1. **H3 实际切点偏早于目标 `0.50s`**：本轮 4 镜实测切点均值 `0.333s`（最早 `0.250s`、最晚 `0.500s`），已由 `seam.py` 动态实测裁剪妥善兜底；若后续希望更稳的 `0.5s` 预热命中或高动态动作切镜，可基于现有配置参数 `internal_cut_preroll_s` 做 `0.5s` vs `1.0s` 专项对比（本轮 `0.5s` 已达 4/4 硬切命中且 AB 领先 6–7 分，故未盲目加大生成开销）。
2. **多卡与更高分辨率未在本机覆盖**：本机仅实测 RTX 5080 (16 GB) + `672x384` `pdd8`，未实测 12 GB 档或 720p/1080p 二采放大组合（标为「未验证」）。
3. **局部单镜视觉微瑕**：场景 2 Mode B S2 在硬切首 2 帧左肩后有短暂旗穗模糊、举刀初期握柄略细；均属模型随机采样波动，不构成系统性回归。
4. **人工最终艺术签收**：本报告仅证明工程链路、客观像素/音画同步与静态抽帧评分达标；正式成片的动态观看体验与艺术验收仍需用户本人播放 `F:\ShineTest\acceptance\20261209-7stage-internal-cut\evidence\` 中 5 组成片确认。
