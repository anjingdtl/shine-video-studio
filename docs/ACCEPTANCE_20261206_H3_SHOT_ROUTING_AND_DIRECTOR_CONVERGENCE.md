# 验收报告：Shine H3 双权重分镜路由与导演表达收束（2026-12-06）

- **实施日期**：2026-12-06 / 2026-12-07
- **本地开发分支与基线**：`main`（基线提交 `8bb29afb4a240c12048d4224d98872cb4e0a56ba`）
- **参考方案**：`origin/docs/h3-shot-routing-director-convergence-20261206:docs/plan_20261206_h3_shot_routing_and_director_prompt_convergence_v1.md`（仅通过 `git show` 只读查阅，未 checkout / merge 方案分支）
- **真机实测硬件**：NVIDIA GeForce RTX 5080 16GB（隔离测试根 `F:\ShineTest\acceptance\20261206-h3-routing-ab`，隔离端口 `8168 / 5218 / 8794 / 8192`，未读写日常数据目录）
- **本机二进制证据目录**（按规范不入库）：`F:\ShineTest\acceptance\20261206-h3-routing-ab\evidence\`（`62.39 MiB`）

---

## 1. 架构原则核验（一套事实、一个裁决、一个执行者）

| 约束项 | 核验结论 | 证据 |
|---|---|---|
| 两套正式 H3 权重（无 Hybrid / 第三权重） | **通过** | 仅 `h3-ref2va-int8-convrot`（Ref2VA）与 `h3-fl2va-int8-convrot`（I2VA/FL2VA 共用） |
| 唯一模式裁决口 | **通过** | 仅 `shine/h3/mode_policy.py::resolve_shot_generation_mode`；未新增第二套模式路由 |
| 唯一逐镜策略投影函数 | **通过** | 仅 `shine/strategy.py::project_strategy_for_shot_mode`（`manual4` 经 `shine/foundation/h3.py` 复用） |
| 零数据库迁移 / 零新增表与列 | **通过** | `backend/alembic/` 及所有 ORM `models.py` 均零改动；逐镜合同冻结在现有 `DirectorPackageEpisode.manifest["shots"]` 与 `M4ExecutionSnapshot.items_json` |
| 零新 Agent / 零第二套 Prompt Compiler | **通过** | 仅在真机 A/B 证实 `2.22.0` 空镜缺陷后，将现有 `H3PromptCompiler` 升级至 `2.23.0`；全部 30 个历史版本（`1.2.1..2.22.0`）保持逐字节重放一致 |
| 七阶 / 四阶业务模块静态隔离 | **通过** | `backend/tests/manual4/test_isolation_static.py` 全绿；`manual4` 仅通过 `shine.foundation.*` 导入共享合同 |
| 零新增页面 / 表单 / 检查链 / 下载入口 | **通过** | 前端仅在现有 `ShotEditors`、`DirectorShootPanel`、`ScheduleProduceStagePage` 展示只读实际路由与未应用能力原因，保留 `ShotSpatialPromptInspector` |

---

## 2. M0 只读审计结论

在本地 `main`（`8bb29afb`）逐项核实方案全部 6 项核心缺口，并额外发现 2 处本地遗留耦合：

1. **策略投影缺失**：`make_render_request` 在 `resolve_shot_generation_mode` 前按基础 Ref2VA 策略校验，且 `strategy.py` 缺少纯逐镜策略投影函数，导致混合批次在 I2VA/FL2VA 下误用 Ref2VA 变体或触发整批拒绝。
2. **导演包旧门禁与无逐镜冻结**：`backend/shine/director/package.py` 仍保留 `REQUIRED_GENERATION_MODE`（Ref2VA-only）预检门禁，且仅按 Ref2VA 编译预检、未在 `DirectorPackageEpisode.manifest["shots"]` 中冻结逐镜 `generation` 合同。
3. **ProductionSeries 与 Runner 首镜污染风险**：`runner.py` 缺少逐镜冻结策略传递，`production_series.py` 后续镜/重启/重试需重新调用 `make_render_request`，缺少统一冻结读取口与策略幂等哈希纳入。
4. **Worker 缺少冻结模式/策略一致性防线**：`worker.py` 未显式拒绝模式与变体/二次精修不匹配的损坏请求。
5. **四阶（Manual4）LMS/二次精修整批阻断**：`manual4/production/service.py` 在批次中只要包含 I2VA/FL2VA 镜即直接以 `SECOND_PASS_UNSUPPORTED_FOR_MODE` 拒绝整批，未按单镜投影与显式排除原因处理。
6. **UI 缺少真实逐镜策略与未应用能力透出**：七阶 `ShotEditors`/`DirectorShootPanel` 与四阶 `ScheduleProduceStagePage` 未透出每镜实际权重、加速方案与 `excluded_features`。
7. **额外发现 1（`backend/shine/director/prompt_revisions.py`）**：人工保存/冻结 I2VA/FL2VA 提示词仍被 `REQUIRED_GENERATION_MODE` 拦截。
8. **额外发现 2（`backend/shine/director/streamline.py`）**：动态策略一键开拍仍硬编码 `generation_mode="Ref2VA"` 传入 `build_package`，覆盖了逐镜自动路由。

---

## 3. 修改文件与模块职责清单

### 后端核心模块（20 个文件）
- `backend/shine/strategy.py`：新增 `ShotStrategyProjection`、`project_strategy_for_shot_mode()`、`GenerationStrategy.project_for_mode()`；Ref2VA 保持历史 `strategy_sha256` 逐字节不变，I2VA/FL2VA 映射到 `h3-fl2va-int8-convrot` + `effective_fl2va_accelerator_id()`，关闭 `second_pass`/动作 LoRA 并输出结构化 `excluded_features` 与 `warnings`。
- `backend/shine/comfyops/loras.py`：新增纯函数 `has_specialized_motion_lora_intent()`，供策略投影显式记录动作 LoRA 未应用原因。
- `backend/shine/foundation/environment.py`：`h3_strategy_blockers` 扩展透传 `generation_mode` 与 `fl2va_accelerator_id`。
- `backend/shine/foundation/h3.py`：向 `manual4` 重导出 `GenerationStrategy`、`ShotStrategyProjection`、`UpscaleConfig`、`project_strategy_for_shot_mode`，保持模块静态隔离。
- `backend/shine/schemas.py`：`RenderRequest` 新增向后兼容可选字段 `mode_resolution` 与 `excluded_features`（空值省略以保历史序列化哈希不变）。
- `backend/shine/services.py`：提取 `reference_manifest_identity_sha256`、`extract_shot_mode_inputs`、`project_fl2va_manifest`；修正 `make_render_request` 执行顺序（先裁决模式→再投影策略→再按目标变体校验 LoRA 与策略门禁→再编译）；新增内部参数 `frozen_generation` 供导演包冻结直通（不重新路由）。
- `backend/shine/director/contracts.py`：`scope_digest` 在存在 `generation` 时纳入逐镜 `(mode, effective_strategy_sha256, reference_manifest_sha256)`，旧包保持字节一致。
- `backend/shine/director/package.py`：动态策略导演包在 `DirectorPackageEpisode.manifest["shots"]` 冻结逐镜 `generation` 合同（`route_schema_version="1"`、mode、mode_resolution、effective_strategy、effective_strategy_sha256、variant_id、accelerator_id、excluded_features、warnings、reference_manifest_sha256）；提供唯一冻结读取口 `frozen_shot_generation_for_package` / `frozen_shot_generation_for_series`；移除 Ref2VA-only 门禁并按逐镜真实模式预检 `compile_h3_graph`；兼容旧包并标记 `legacy_generation_contract=True`；`package_public` 透出逐镜只读策略摘要。
- `backend/shine/director/prompt_revisions.py`：以 `require_project_mode(mode)` 替代旧 Ref2VA-only 拒绝，放行 I2VA/FL2VA 提示词保存/冻结；`shot_prompt_view` 透出只读 `strategy_projection`。
- `backend/shine/director/streamline.py`：动态策略开拍改为 `generation_mode=None`，不再硬编码 `"Ref2VA"`。
- `backend/shine/production/runner.py`：批次 `input_digest` 纳入逐镜策略与参考清单哈希；`_create_series_for_batch` 读取导演包冻结逐镜合同，保留 `ProductionSeries.generation_strategy` 为基础策略模板，逐镜透传 `frozen_generation_by_shot` 且不被首镜污染；恢复链路尊重冻结有效策略。
- `backend/shine/comfyops/production_series.py`：`create_series` 与 `_create_item_job`（首镜、后续镜、跨批次、跨集、重启、重试）统一经 `frozen_shot_generation_for_series` 读取同一份逐镜冻结合同；新策略包缺失冻结条目时具名阻塞 `SHOT_GENERATION_CONTRACT_MISSING`。
- `backend/shine/worker.py`：执行前强制核验 `Job.request` 已冻结的模式、变体与 `second_pass` 一致性（`STRATEGY_MODE_MISMATCH` / `SECOND_PASS_UNSUPPORTED_FOR_MODE`），绝不重新路由模式或权重。
- `backend/shine/manual4/comfy/h3_adapter.py`：经 `shine.foundation.h3` 引入共享策略投影契约。
- `backend/shine/manual4/production/service.py`：接入 `project_strategy_for_shot_mode`；消除混合批次开启 LMS/二次精修时的整批阻断，改为按单镜冻结 `second_pass_applied`、`excluded_features`、`strategy_warnings` 与 `effective_strategy_sha256`；按目标变体校验 `style_loras`（不支持时报 `VARIANT_LORA_UNSUPPORTED`）；`get_production_state` 透出 `effective_variant_id`、`effective_accelerator_id`、`second_pass_supported`。
- `backend/shine/manual4/worker.py`：按单镜有效变体校验 LoRA，严格遵守 `second_pass_applied` 并兼容历史快照。
- `backend/shine/h3/film_type.py`：新增 `FILM_TYPE_EMPTY_SHOT_INSTRUCTIONS` 与 `empty_shot_film_type_sentence()`（供纯空镜 I2VA/FL2VA 使用，去除 `real human performers` 人物先验）。
- `backend/shine/h3/compiler.py`：基于 RTX 5080 真机 A/B 实证缺陷升级至 **`shine-h3-compiler/2.23.0`**（新增 `LEGACY_FL2VA_V222_COMPILER_VERSION = "shine-h3-compiler/2.22.0"` 与 `LEGACY_2220_VERSIONS`），纯空镜 I2VA/FL2VA 跳过人物静默表演句、去除全局 `Blocking`/`Editing rhythm`/`Color palette`/`Lighting and tone` 覆盖、FL2VA 去掉 `and posture`、空镜声景保持 `DIEGETIC_SOUNDSCAPE_CONTRACT` 并改为纯环境声学；**Ref2VA 与全部 30 个历史版本（`1.2.1..2.22.0`）保持逐字节不变**。
- `backend/shine/support/generated/copilot_contracts.json` & `backend/shine/support/knowledge_manifest.json`：按新基线重新生成并通过 `--check`。

### 前端 UI 文件（5 个文件，零新页面/表单）
- `frontend/src/api.ts`、`frontend/src/components/ShotEditors.tsx`、`frontend/src/components/DirectorShootPanel.tsx`：展示七阶每镜实际路由模式、权重、加速方案及 `excluded_features` 原因，保留原有 `ShotSpatialPromptInspector`。
- `frontend/src/manual4/api/client.ts`、`frontend/src/manual4/pages/ScheduleProduceStagePage.tsx`：展示四阶每镜自动路由权重、加速方案、二次精修支持与单镜排除提示。

### 新增与更新测试（3 个新增专项模块 + 18 个编译器版本锚定更新）
- 新增：`backend/tests/test_h3_m1_strategy_projection.py`（M1）、`backend/tests/test_h3_m2_director_package_routing.py`（M2）、`backend/tests/test_h3_m3_manual4_and_ui_alignment.py`（M3）。
- 更新：`backend/tests/test_fl2va_f1_mode_policy_and_compiler.py`（新增 `2.23.0` 纯空镜洁净度与 `2.22.0` 逐字节重放验证）、`backend/tests/test_fl2va_f3_pipelines.py` 及 16 个编译器版本锚定测试文件。

---

## 4. 分阶段专项与全量回归测试结果

### 4.1 M1 / M2 / M3 专项单测
- **M1 专项**（`test_h3_m1_strategy_projection.py` + `test_fl2va_f0/f1/f2` + `test_h3_lms_strategy.py`）：**34/34 PASSED**
- **M2 专项**（`test_h3_m2_director_package_routing.py` 6/6 + `test_dynamic_strategy_pipeline.py` 12/12 + `test_strategy_worker_submission.py` 5/5 + `test_fl2va_f3_pipelines.py` 2/2 + `test_director_shoot.py` 5/5 + `test_offline_e2e.py` 2/2）：**32/32 PASSED**
- **M3 专项**（`test_h3_m3_manual4_and_ui_alignment.py` 3/3 + `test_fl2va_f3_pipelines.py` 2/2）：**5/5 PASSED**
- **H3PromptCompiler 2.23.0 与历史重放专项**（`test_fl2va_f1_mode_policy_and_compiler.py` + `test_h3_compiler.py` + `test_director_convergence_m2_constraints_and_compiler.py`）：**68/68 PASSED**（含全部 30 个历史版本 `1.2.1..2.22.0` 确定性重放与 Ref2VA 逐字节一致校验）

### 4.2 最终完整后端 8 分片回归
- **日志归档**：`F:\ShineTest\shards-20261207-001203-556\chunk-{0..7}.log`
- **命令**：`$env:CODEBUDDY_SAFE_DELETE_ENABLED='0'; pwsh -NoProfile -File .\run_backend_shards.ps1 -WorkRoot F:\ShineTest -Shards 8 -KeepRuns 1`
- **结果**：**8/8 CLEAN（`exit 0`，`shards_with_failure_markers=0`，总耗时 `812s`，测试文件 `369` 个）**
  - `chunk-0`：`588 passed, 0 skipped`（`717.1s`）
  - `chunk-1`：`499 passed, 1 skipped`（`760.5s`）
  - `chunk-2`：`618 passed, 0 skipped`（`795.1s`）
  - `chunk-3`：`554 passed, 0 skipped`（`794.7s`）
  - `chunk-4`：`542 passed, 1 skipped`（`760.9s`）
  - `chunk-5`：`566 passed, 0 skipped`（`794.1s`）
  - `chunk-6`：`709 passed, 0 skipped`（`787.6s`）
  - `chunk-7`：`515 passed, 1 skipped`（`811.0s`）
  - **合计**：**`4,591 passed` / `3 skipped` / `0 failed` / `0 errors`**（总收集 `4,594`）

### 4.3 静态与前端全量检查
- **Ruff**：`.\backend\.venv\Scripts\ruff.exe check backend/shine backend/tests` → **All checks passed!（0 错误）**
- **Copilot 合同检查**：`generate_shine_copilot_contracts.py --check` 与 `generate_copilot_knowledge.py --check`（隔离 `SHINE_DATA_DIR`）→ **均 exit 0**（`app=2.2.0 actions=40 knowledge=22 discovered=478`）
- **前端 TypeScript**：`npx tsc --noEmit` → **PASS（0 错误）**
- **前端 Vitest**：`npx vitest run --no-file-parallelism` → **109/109 文件、584/584 用例 PASSED（176.58s）**
- **前端构建**：`npm run build`（Vite build）→ **PASS（1.94s）**

---

## 5. 混合模式导演包逐镜冻结合同与恢复一致性证据

### 5.1 七阶混合导演包逐镜冻结实证
来自 RTX 5080 隔离栈真实创建的 7 阶导演包（`ab_results_v223_3seed.json` & `ab_results_v222.json`，单集 4 镜 `Ref2VA → I2VA → FL2VA → Ref2VA`）：

| 镜序 | 冻结模式 | 路由来源与原因码 | 冻结变体 (`variant_id`) | 冻结加速 (`accelerator_id`) | 有效策略哈希 (`effective_strategy_sha256` 前 12 位) |
|---|---|---|---|---|---|
| S1 | `Ref2VA` | `auto` / `AUTO_DEFAULT_REF2VA` | `h3-ref2va-int8-convrot` | `pdd8` | `64bc412af4da` |
| S2 | `I2VA` | `auto` / `AUTO_EMPTY_SCENE_I2VA` | `h3-fl2va-int8-convrot` | `fl2v-turbo-8step` | `1dacf1559d9f` |
| S3 | `FL2VA` | `auto` / `AUTO_EXPLICIT_FIRST_LAST_FL2VA` | `h3-fl2va-int8-convrot` | `fl2v-turbo-8step` | `14c92763540c` |
| S4 | `Ref2VA` | `auto` / `AUTO_DEFAULT_REF2VA` | `h3-ref2va-int8-convrot` | `pdd8` | `64bc412af4da` |

- `ProductionSeries.generation_strategy` 始终保持基础策略（`h3-ref2va-int8-convrot / pdd8`），首镜与中间镜均未污染后续镜。
- **四阶（Manual4）实时混合 `second_pass` 预检**（`manual4_mixed_second_pass_preview.json`）：对同一 4 镜开启 `second_pass={"enabled": true, "recipe_id": "h3-tail-refine-v1"}` 时，整批放行不阻断：`S1/S4 Ref2VA` 为 `second_pass_applied=true, excluded_features=[]`；`S2 I2VA` 与 `S3 FL2VA` 自动投影为 `h3-fl2va-int8-convrot / fl2v-turbo-8step`，且 `second_pass_applied=false`、`excluded_features=["SECOND_PASS_UNSUPPORTED_FOR_MODE"]`。

### 5.2 Worker 重启、跨批次、重试与旧包兼容证据
由 `backend/tests/test_h3_m2_director_package_routing.py`（6/6 PASSED）及 `test_h3_m3_manual4_and_ui_alignment.py`（3/3 PASSED）锁定：
- **Worker 重启与零重路由**：在执行第 2、3 镜与 Worker 租约重领阶段对 `resolve_shot_generation_mode` 注入抛错探针，确认 Worker、后续镜、跨批次与重试全程只读取导演包/Job 冻结合同，零次调用模式路由。
- **幂等隔离**：修改任一镜冻结策略（如 LMS 开启/关闭）后，`scope_digest` 与批次 `input_digest` 变化，拒绝复用旧批次。
- **旧包与历史快照兼容**：无 `generation` 块的旧版导演包与无 `second_pass_applied` 的旧版 Manual4 快照均正常通过预检与执行，不改写历史记录。

---

## 6. RTX 5080 16GB 真机 A/B 实测结果

### 6.1 隔离环境与基础配置自动识别
- 绑定已有 ComfyUI 根目录，一键整备 `capabilities=["h3"]`（端口 `8192`），`h3` 与 `h3_fl2va` 均以 **0 下载** 自动识别为 **`READY`**。
- 全程在隔离目录与隔离端口运行，未触碰日常数据目录。

### 6.2 Phase 1（基线 `H3PromptCompiler 2.22.0`）：发现真实空镜缺陷并验证 3 轮确定性
- 连续执行 3 轮 7 阶混合 4 镜序列（共 12 条成片，`Ref2VA → I2VA → FL2VA → Ref2VA`，`672×384`, `5s`，默认 `seed=77`）：
  - 3 轮全部 **12/12 `PASSED`**，耗时分别为 `451.80s`、`363.12s`、`353.64s`，跨 6 次实时 `Ref2VA ↔ FL2VA` UNet 切换 **0 OOM**（峰值显存 `15,587 MiB / 16,303 MiB`，最低剩余 `391 MiB`，最高温度 `70.78°C`）。
  - 三轮默认 `seed=77` 产出字节与首尾帧 PSNR 逐轮完全一致（验证了跨权重切换的确定性）。
  - **关键 A/B 视觉发现（触发 `2.23.0` 升级）**：S1/S3/S4 均 PASS，但 **S2（I2VA 纯空镜）三轮稳定 FAIL**——33% 起凭空出现 4+ 支发光火把，66%–98% 中央拱门凭空长出门框并走出 **3 名黑袍人形身影**。根因定位到 `2.22.0` 在纯空镜中仍无条件注入 `"Performers act with closed mouths..."`、`real human performers`、全局 `Blocking`/`Color palette`/`Lighting and tone`（火把/烛光）与 `impact acoustics`。

### 6.3 Phase 2（修复后 `H3PromptCompiler 2.23.0`）：每类 3 个独立 Seeds 真机实测
在升级至 `H3PromptCompiler 2.23.0` 后，执行 **1 轮 7 阶混合序列（`seed=77`）+ 2 轮 4 阶 Manual4 混合序列（`seed=1024..1027` 与 `seed=2048..2051`）**，共 12 条真实成片（每类 3 个独立 seeds，同时打通七阶与四阶两条真实 GPU 混合序列链路）：

- **显存与热稳定性**（`vram_telemetry_v223.csv`，`937` 个 1Hz 采样点）：峰值显存 **`15,556 MiB / 16,303 MiB`**，最低剩余 **`422 MiB`**，最高温度 **`73.34°C`**，**0 次 OOM**。
- **混合序列总耗时**：7 阶 `seed=77` `339.70s`；4 阶 `seed=1024` `292.62s`；4 阶 `seed=2048` `320.56s`。

| 类别 / 镜序 | 链路 | Seed | 模式 / 权重 / 加速 | 图哈希（前 12 位） | 单镜耗时 | FFmpeg 全量解码 & 规格 | 首/尾帧 PSNR (dB) | 音频均电平 | OOM | 视觉核查结论 |
|---|---|---|---|---|---:|---|---|---|---:|---|
| S1 Ref2VA 战场全景 | 7阶 | `77` | `Ref2VA` / `h3-ref2va-int8-convrot` / `pdd8` | `c7823987b2a4` | 111.5s | `exit=0`, `672×384`, `124f`, `5.166s`, `1339.4 KB` | — | `-49.8 dB` | 0 | **PASS**（阵型分离清晰，Adrian 稳定，0 串角） |
| S1 Ref2VA 战场全景 | 4阶 | `1024` | `Ref2VA` / `h3-ref2va-int8-convrot` / `pdd8` | `e1f1f62b42df` | 120.6s | `exit=0`, `672×384`, `124f`, `5.166s`, `1545.2 KB` | — | `-43.4 dB` | 0 | **PASS**（独立庭院列阵与运镜，0 串角） |
| S1 Ref2VA 战场全景 | 4阶 | `2048` | `Ref2VA` / `h3-ref2va-int8-convrot` / `pdd8` | `84bdc5504996` | 92.3s | `exit=0`, `672×384`, `124f`, `5.166s`, `1366.9 KB` | — | `-46.1 dB` | 0 | **PASS**（开阔草地/城墙远距分离，0 串角） |
| S2 I2VA 纯空镜 | 7阶 | `77` | `I2VA` / `h3-fl2va-int8-convrot` / `fl2v-turbo-8step` | `0d2deec05111` | 72.5s | `exit=0`, `672×384`, `124f`, `5.166s`, `680.0 KB` | F0: `28.11` (RMSE `10.02`) | `-50.2 dB` | 0 | **PASS**（对比 `2.22.0` 彻底消除 3 人影与火把） |
| S2 I2VA 纯空镜 | 4阶 | `1025` | `I2VA` / `h3-fl2va-int8-convrot` / `fl2v-turbo-8step` | `03e03c300d12` | 53.8s | `exit=0`, `672×384`, `124f`, `5.166s`, `679.2 KB` | F0: `28.09` (RMSE `10.05`) | `-47.9 dB` | 0 | **PASS**（全程纯空庭院，0 人物/0 火把） |
| S2 I2VA 纯空镜 | 4阶 | `2049` | `I2VA` / `h3-fl2va-int8-convrot` / `fl2v-turbo-8step` | `44062a0a1064` | 59.1s | `exit=0`, `672×384`, `124f`, `5.166s`, `693.0 KB` | F0: `28.13` (RMSE `10.00`) | `-50.7 dB` | 0 | **PASS**（全程纯空庭院，0 人物/0 火把） |
| S3 FL2VA 首尾过渡 | 7阶 | `77` | `FL2VA` / `h3-fl2va-int8-convrot` / `fl2v-turbo-8step` | `296f9c50cb8c` | 74.3s | `exit=0`, `672×384`, `124f`, `5.166s`, `1432.9 KB` | F0: `28.25` / F98: `27.11` | `-19.8 dB` | 0 | **PASS**（平滑穿廊锁定首尾帧，0 幻觉人物） |
| S3 FL2VA 首尾过渡 | 4阶 | `1026` | `FL2VA` / `h3-fl2va-int8-convrot` / `fl2v-turbo-8step` | `8a2b4cc983ac` | 54.4s | `exit=0`, `672×384`, `124f`, `5.166s`, `1406.5 KB` | F0: `28.09` / F98: `27.00` | `-20.5 dB` | 0 | **PASS**（深阴影穿拱平滑收敛祭坛，0 人物） |
| S3 FL2VA 首尾过渡 | 4阶 | `2050` | `FL2VA` / `h3-fl2va-int8-convrot` / `fl2v-turbo-8step` | `38b7b66a5350` | 79.7s | `exit=0`, `672×384`, `124f`, `5.166s`, `1528.3 KB` | F0: `28.23` / F98: `27.09` | `-16.4 dB` | 0 | **PASS**（天光拱门过渡平滑锁尾帧，0 人物） |
| S4 Ref2VA 将领近景 | 7阶 | `77` | `Ref2VA` / `h3-ref2va-int8-convrot` / `pdd8` | `c7823987b2a4` | 74.9s | `exit=0`, `672×384`, `124f`, `5.166s`, `601.4 KB` | — | `-31.3 dB` | 0 | **PASS**（Morrigan 独处稳定，祭坛连贯，0 串角） |
| S4 Ref2VA 将领近景 | 4阶 | `1027` | `Ref2VA` / `h3-ref2va-int8-convrot` / `pdd8` | `da0adf57c520` | 63.1s | `exit=0`, `672×384`, `124f`, `5.166s`, `673.6 KB` | — | `-35.1 dB` | 0 | **FAIL**（单 seed 随机退化：00% 空祭坛后硬切纯白棚拍底，人物身份无串角） |
| S4 Ref2VA 将领近景 | 4阶 | `2051` | `Ref2VA` / `h3-ref2va-int8-convrot` / `pdd8` | `69e135178789` | 87.7s | `exit=0`, `672×384`, `124f`, `5.166s`, `508.8 KB` | — | `-29.2 dB` | 0 | **PASS**（Morrigan 与祭坛/黄铜提灯高度稳定，0 串角） |

> 注：四阶（Manual4）每镜耗时按同批相继完成的相邻作业时间戳差值核算（`m4_jobs.created_at` 为批次入队时刻）。

### 6.4 本机接触表索引（位于 `F:\ShineTest\acceptance\20261206-h3-routing-ab\evidence\`）
- `s2_i2va_ab_v222_vs_v223.png`：S2 I2VA 空镜 `2.22.0`（FAIL）vs `2.23.0` 3-seed（3/3 PASS）前后对照表
- `ref2va_battle_3seed_contact_sheet.png`：S1 Ref2VA 战场全景 3-seed 接触表
- `i2va_empty_3seed_contact_sheet.png`：S2 I2VA 纯空镜 3-seed 接触表
- `fl2va_dual_3seed_contact_sheet.png`：S3 FL2VA 首尾帧过渡 3-seed 接触表
- `ref2va_closeup_3seed_contact_sheet.png`：S4 Ref2VA 将领近景 3-seed 接触表（如实保留 `seed=1027` 失败帧）
- `ab_results_v222.json`、`ab_results_v223_3seed.json`、`manual4_mixed_second_pass_preview.json`、`vram_telemetry_live.csv`、`vram_telemetry_v223.csv`

---

## 7. 未验证事项与遗留问题（诚实边界）

1. **RTX 4070 / RTX 5090 未验证**：本轮所有真机渲染仅在 **NVIDIA GeForce RTX 5080 16GB** 上完成，未在其他型号 GPU 上测试，不声称 RTX 4070 或 RTX 5090 已通过。
2. **VLM / ASR 审片模型未校准**：本轮修改了 `backend/shine/worker.py`，且隔离栈未启用 VLM/ASR 审片模型；语义/音频自动审片均处于 **未运行 / 未校准** 状态。
3. **S4 单 seed 随机退化（`manual4 seed=1027`）**：Ref2VA 在白底角色三视图 + 场景图组合下，个别随机 seed 仍可能吸附角色参考图的纯白底并发生首帧空镜跳切（本轮 3 个 seeds 中出现 1 次，另 2 次 `seed=77 / 2051` 正常通过）；生产中可通过单镜换 seed 重拍规避。
4. **S3 音频电平说明**：FL2VA 首尾帧过渡虽无对白，但 H3 生成了较高响度的环境风声/火把声（`-16.4 ~ -20.5 dB`），后续可结合真实听审判断是否需要进一步压低空镜环境音描述强度。
5. **7 阶与 4 阶真机二次精修（LMS）未做真机成片**：本机隔离环境 `h3_lms` 权重未下载（`MISSING`），LMS 混合批次不整批阻断已由后端集成测试（M1/M2/M3）与四阶 `h3-tail-refine-v1` 实时预览接口验证，但未在真机上执行实际 LMS 精修采样。
6. **艺术主观验收**：本报告仅证明技术管线、逐镜路由冻结、跨权重切换稳定性与逐帧基础视觉核查结果；最终成片艺术质量由人工验收裁决。

---

## 8. 测试清理与日常配置核对记录

- **隔离栈与日常栈状态**：隔离端口（`8168 / 5218 / 8794 / 8192`）无监听进程；按用户明确指令优雅关停的日常工作栈（`8000 / 5173 / 8790 / 8188 / 8198`）保持关停状态（`0` 监听）；RTX 5080 空闲显存 `13,749 MiB / 16,303 MiB`（温度 `44.39°C`）。
- **仓库 `.env` 完整性**：SHA-256 维持 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`，与开工前基线逐字节一致。
- **测试目录清理**：已删除本轮隔离运行数据（`data/`）、临时脚本及临时目录，保留本轮证据 `F:\ShineTest\acceptance\20261206-h3-routing-ab\evidence\`（`62.39 MiB`）；执行 `python scripts/clean_test_workspace.py --work-root F:\ShineTest --apply --prune-links` 输出 `合计: 删除 0.0 MiB，错误 0 个`。
