# Shine MV V1.0 最终工程收束与旧接续策略退役验收报告

- **验收日期**：2026-12-11
- **基线**：本机 `main`（HEAD `62f7998f`，其上原地建设；未新建 worktree，未回退既有建设成果）
- **依据**：用户 2026-12-11 任务书（M1 母带权威哈希 / M2 服务端并发与幂等 / M3 历史作品极简提示 / M4 彻底退役 `tail_context` 与 `last_frame`）、`AGENTS.md`、`docs/plan_20261209_shine_mv_studio_v1.md`、`docs/acceptance/ACCEPTANCE_20261210_SHINE_MV_STUDIO_V1_CLOSEOUT.md`、`docs/ACCEPTANCE_20261211_MV_ONE_TAKE_CONTINUITY.md`
- **真机环境**：Windows 11 x64 · NVIDIA GeForce RTX 5080（16,303 MiB）· FFmpeg 8.1 · 本机 ComfyUI（H3 Ref2VA INT8 + PDD8）· 隔离栈端口 `19601 / 19602`，数据目录 `work/real-mv-20261211/data`
- **最终回归**：后端官方 8 分片 **8/8 clean**（393 个测试文件，wall `1332.1s`，失败标记 `0`）；前端 `116/116` 文件 `623/623` 用例；Ruff、`tsc --noEmit`、`vite build`、Copilot 契约 `--check`、隔离浏览器 E2E 全通
- **本机证据目录**（不入库）：`F:\ShineTest\acceptance\20261211-mv-final\`（真机流水与成片）、`F:\ShineTest\regression\20261211-mv-final2\shards-20261211-152353-617\`（最终 8 分片日志）

---

## 1. 结论总览

| 验收维度 | 状态 | 依据 |
| --- | --- | --- |
| M1 母带权威哈希贯通 | **PASS** | 母带在导入、生产冻结、驱动音频切片、最终交付四处都按文件内容核验；批次只核验一次、切片只读私有副本；专项 7 项 + 真机 §9 |
| M2 服务端并发与幂等 | **PASS** | 唯一批次入口在 `BEGIN IMMEDIATE` 写事务内裁决；项目作用域幂等键 + 请求身份哈希 + 部分唯一索引；真实 SQLite 多连接并发专项 9 项 |
| M3 历史作品极简提示 | **PASS** | 工作台总览与生产入口读同一投影，提示文案与拒绝同一来源；不迁移、不补拍、不改历史行；后端 2 项 + 前端 2 项 |
| M4 旧接续策略彻底退役 | **PASS** | 有效接续只剩 `latent_hold`（默认）/ `internal_cut` / `video_context` / `independent`；编译器、Worker、时间轴、前端、契约、文档、测试均已收口 |
| 后端全量回归（最终代码） | **PASS** | 官方 `run_backend_shards.ps1 -Shards 8`：8/8 clean，`shards_with_failure_markers=0`（§7.1） |
| 前端 / 类型 / 构建 | **PASS** | vitest `623/623`、`tsc --noEmit` exit 0、`vite build` exit 0（§7.2） |
| 静态检查与契约 | **PASS** | `ruff check backend scripts` All checks passed；Copilot `contracts ok: app=2.2.0 actions=40 knowledge=22 discovered=496`（§7.3） |
| 数据库升级链 | **PASS** | 新迁移 `f180f0010015`；`test_alembic` / `test_global_workflow_name_migration` / `test_migrations_windows` 在最终分片中通过；隔离栈真机启动时实际升级到 head（§7.3） |
| 浏览器 E2E | **PASS** | `MOCK_VERIFIED`，21 个流程，`api_errors: []`（§7.4） |
| 真机能力（RTX 5080） | **PASS（有限范围，见 §10）** | 新项目 → Audio Lock → 默认 `latent_hold` 连续三段 → 单段重拍 → 无损母带交付 → 租约释放（§9） |
| 七阶 / 四阶 / 共享底座 | **PASS（未被本轮改动影响）** | 首尾帧家族 `L2VA`、视频参考、镜内 CUT 全部保留；仅删除 MV 接续策略分支；全量回归覆盖其既有用例（§6） |

---

## 2. 四项问题：根因、修复与唯一归属

四个问题都按同一条方式收敛：先找到这件事的**唯一事实**、**唯一裁决**与**唯一执行者**，把分散的链路并回那一处；没有新增平行检查服务、补偿调度器、重复状态字段、小门禁或用户入口。

### 2.1 M1 母带权威哈希：从「传一个哈希参数」改为「按内容核验并只从核验过的字节切片」

- **现象**：`MVMusicMaster.sha256` 在导入时记录、在交付封装时比对，但驱动音频切片直接按存储路径读母带；同名改写、同名同大小替换、批内换文件都不会被发现，且每段都要重读一遍母带。
- **根因**：哈希只是**台账里的一列 + 一个入参**，从未成为「切片实际读的那份字节」的身份。核验与读取是两个时刻、两条路径，中间任何一次替换都不会进入任何判断。
- **修复**（不新增门禁，只在既有的唯一批次入口内多做一次正确的事）：
  - `mv/timeline.py::open_verified_master`：**一次读取完成哈希与复制**——`读 → 更新 sha256 → 写私有副本`，结束后 `tmp.replace(staging)`；缺失 `MV_MASTER_FILE_MISSING`、读失败 `MV_MASTER_READ_FAILED`、内容或字节数不符 `MV_MASTER_HASH_MISMATCH`（details 带 expected/actual 的 sha 与字节数）。
  - `VerifiedMasterSource`：批次级一次性核验的句柄（`path` = 私有副本、`sha256` = 权威哈希、`source_path` = 台账文件）。批次结束 `close()` 删除私有副本。
  - `slice_driving_audio(master: VerifiedMasterSource, ...)`：签名即约束——切片只能从核验过的副本切，返回值 `DrivingAudioSlice.source_master_sha256` 记录这份字节的身份。
  - `mv/service.py::start_mv_production_run`：在**写事务内、建 run/job 之前**核验（失败即 409，`details` 带哈希，不消耗 GPU 时间）；`_freeze_run_jobs` 每段切片后把 `source_master_sha256` 写进 `mv_render_jobs.production_facts_json`，成为这次提交「对着哪份母带唱的」的冻结证据。
  - `mv/delivery.py::mux_mv_with_master`：封装前 `probe_music_master` 对**文件本身**做哈希、封装后再 `_sha256_file` 复核，不符分别 `MV_MASTER_HASH_MISMATCH` / `MV_MASTER_MUTATED`，并删掉半成品输出。
- **为什么不再每段重扫**：核验是批次级的（一次全量读 + 私有副本），切片是段级的（读私有副本）。同一份字节既是核验对象又是切片来源，核验与读取之间不存在可被替换的窗口。
- **唯一归属**：事实 `MVMusicMaster.sha256`；裁决 `start_mv_production_run`（拒绝在 GPU 之前）；执行 `_freeze_run_jobs` 的切片与 `mux_mv_with_master` 的封装。
- **专项测试**：`backend/tests/test_mv_master_authority.py`（7 项，见 §8.1）。

### 2.2 M2 服务端并发与幂等：裁决点在数据库，不在进程内

- **现象**：「有没有活动批次」「这个幂等键是否已经建过批次」都是先读再写；两个 HTTP 请求、两条连接、两个事务，读到的都是「没有」，于是同一个作品出现两个活动批次，或同一个键产出两个批次。
- **根因**：`start_mv_production_run` 的检查与创建之间没有共同裁决点。任何进程内锁都不跨连接、不跨进程、重启即失效，因此不能作为不变量。
- **修复**：
  - `mv/service.py::_begin_mv_write`：SQLite 上先 `PRAGMA busy_timeout=30000` 再 `BEGIN IMMEDIATE`，**在数据库层拿到写锁**后才开始裁决；非 SQLite 直接跳过；已在事务中则不重复开启。第二个请求会等第一个提交，然后读到已提交的答案，而不是与它竞争同一个「空」。
  - 入口 `start_mv_production_run` 在一次写事务内按序完成：项目校验 → 幂等键长度校验（>64 返回 400 `MV_IDEMPOTENCY_KEY_INVALID`）→ 片段范围解析 → **旧策略拒绝** → 请求身份哈希 → **幂等识别** → **活动批次裁决** → **母带核验** → 冻结样式与时间轴 → 建 run（`IntegrityError` → rollback + 409）→ `_freeze_run_jobs`。
  - 幂等键归属：`_mv_run_key(project_id, client_key)` 存成 `"{project_id}:{client_key}"`。`idempotency_key` 列沿用既有全局唯一列，**不重建父表**（SQLite 重建父表会级联删除 `mv_render_jobs`，等于用迁移制造历史丢失）。
  - 请求身份：`request_sha256` = 规范化 JSON 的 sha256（project / timeline_revision / master_sha256 / scope_kind / segment_keys / seed_override）。**同键同请求**返回同一批次并标 `reused: True`；**同键不同请求**返回 409 `MV_IDEMPOTENCY_KEY_REUSED`（带原 `run_id`），绝不静默复用。
  - 不变量下沉为数据库约束：`uq_mv_run_active_project` 是 `mv_production_runs(project_id)` 上的**部分唯一索引**（`status IN ('QUEUED','PENDING','RUNNING','PAUSE_REQUESTED','CANCEL_REQUESTED')`）。上面的检查回答「为什么拒绝」，索引保证「不可能发生」。
  - 回滚不留半成品：`_freeze_run_jobs` 抛错 → `_discard_tree(driving_dir)` 再抛出；`IntegrityError` → `db.rollback()` + 409；staging 私有副本在 `finally` 中删除。异常路径不会留下批次行、孤立任务、错误冻结的时间轴或无主切片。
  - 恢复走同一规则：`control_mv_run` 也先 `_begin_mv_write`；`resume` 前检查同项目是否存在另一个活动批次（409 `MV_RUN_ALREADY_ACTIVE`），并对该批次自己的时间轴重新执行旧策略拒绝（409 `MV_LEGACY_CONTINUITY_RETIRED`）；结尾 `flush` 的 `IntegrityError` 同样 rollback + 409。
  - 迁移 `backend/alembic/versions/f180f0010015_mv_run_authority.py`：加 `request_sha256` 列 + 建部分唯一索引；**若库里已存在同项目多个活动批次，迁移具名 `RuntimeError` 停止升级**（那是有真实提交的记录，迁移不替用户做取消决定）。
- **唯一归属**：事实 `mv_production_runs.request_sha256` 与 `idempotency_key`；裁决 `start_mv_production_run`（写事务内）；执行 `_freeze_run_jobs` 与既有唯一 Worker / GPU 租约 / ComfyUI 执行体系（未改动）。
- **专项测试**：`backend/tests/test_mv_concurrency_idempotency.py`（9 项，真实 SQLite、独立连接、线程 `Barrier`，见 §8.2）。

### 2.3 M3 历史作品：只提示，不迁移、不补拍、不改历史

- **现象**：仍带旧策略的 MV 作品可以打开、可以继续点生产（旧模式在入口没有拦截），用户拿不到「这条路线已经停了」的明确说法。
- **根因**：没有一处把「台账里这一行还是旧策略」投影成用户能看见的结论；工作台与生产入口各读各的。
- **修复**：
  - `mv/service.py::retired_continuity_segments`：对**现有片段行**做投影，不新增状态字段、不新增检查服务。
  - `get_mv_workspace_overview` 增 `legacy_continuity`（`retired_modes` / `segment_keys` / `message`）与 `summary.legacy_continuity_segments`；现行策略作品为 `null`。
  - 生产入口与恢复入口共用 `_refuse_retired_continuity` → 409 `MV_LEGACY_CONTINUITY_RETIRED`，`message` 与工作台**同一常量** `MV_RETIRED_CONTINUITY_MESSAGE`。
  - 前端 `frontend/src/mv/MVStudioApp.tsx`：`data-testid="mv-legacy-continuity"` 告警卡，显示原文案、涉及的片段与旧模式，并给「新建 MV 项目」按钮（复用既有返回项目列表的回调，不加新页面）。
  - 历史行一律不迁移、不补拍、不静默改写；当前时间轴若切回带旧模式的版本，同一条投影会再次提示。
- **唯一归属**：事实 `mv_segments.continuity_mode`；裁决 `retired_continuity_segments`；执行 工作台总览 + 生产/恢复入口 + 前端告警卡。

### 2.4 M4 彻底退役 `tail_context` / `last_frame`

- **根因**：两种旧策略都让每一段从**自己的噪声**重画上一段的像素（`tail_context`）或只钉一张静帧（`last_frame`），连续多段逐代向模型的理想化脸漂移（2026-12-10 实测：自然 → 美颜 → 蜡像）。它们已经不该出现在任何生产路径上，但仍散落在枚举、请求校验、时间轴规划、提示词编译、工作流组装、Worker 参考装配、前端类型与文案、契约与测试配置里。
- **修复**（有效接续只剩四种，默认 `latent_hold` 由服务端唯一常量裁决）：

| 层 | 落点 | 处置 |
| --- | --- | --- |
| 枚举 / 默认 | `mv/__init__.py::MV_CONTINUITY_MODES`、`mv/timeline.py::MV_DEFAULT_CONTINUITY_MODE` | 四模式；旧模式移入 `MV_RETIRED_CONTINUITY_MODES` 仅用于识别历史作品 |
| 请求校验 / 时间轴规划 | `mv/service.py::_create_timeline_revision` | 旧模式 → `MV_CONTINUITY_RETIRED`（API 400）；未知模式仍 `MV_CONTINUITY_MODE_INVALID` |
| 提示词编译 | `h3/compiler.py::compile_mv` | 删除 `tail_context` 条款与 `continuity_video_label`；图像接续角色集 `{"continuity","continuity_derivative"}` |
| 工作流组装 | `comfy/graph_compiler.py::compile_mv_ref2va_workflow` | 未改动（`latent_hold` 采样、噪声蒙版链、长镜头窗口原样保留） |
| Worker 参考装配 | `mv/worker.py::_build_job_references` | 遇到旧模式**具名失败** `MV_CONTINUITY_RETIRED`，绝不静默按独立处理；分支只判 `internal_cut` / `video_context` |
| 前端 | `frontend/src/mv/api.ts`、`MVStudioApp.tsx` | `MVContinuityMode` 四值；下拉改为消费 `overview.capabilities.continuity_modes`，不再硬编码 |
| 契约 / 审计 / 文档 | `AGENTS.md`、Copilot 契约生成器 `--check` | 接续模式行改为四模式 + 退役说明；新增「批次能否开始 / 幂等键归属 / 母带完整性」登记行 |
| 测试 | 删 `test_mv_tail_context_continuity.py`；改 `test_mv_exposure_untouched.py`（`internal_cut` + `video_context` 双分支）、`test_mv_m2_pipeline.py` 等 | 不保留旧策略的正向用例 |

- **明确保留、不得误删**：七阶 / 四阶首帧尾帧与 `L2VA` / `FL2VA` 家族（`last_frame` 作为 H3 参考角色、`extract_last_frame_png`）、视频参考、镜内 CUT（`internal_cut`）、`video_context`、共享接缝分析器选择器（`mv/driver.py::_resolve_internal_cut_trim` 里的 `continuity_mode="last_frame"` 是共享 seam 分析器的选择参数，不是 MV 接续策略，已加注释固定）、`latent_hold` 的采样安排与 24 秒长镜头窗口机制。
- **唯一归属**：事实 `MV_CONTINUITY_MODES` / `MV_RETIRED_CONTINUITY_MODES`；裁决 时间轴保存 + 生产入口 + Worker 参考装配；执行 `compile_mv` 与 `compile_mv_ref2va_workflow`（未改采样）。

---

## 3. 三原则落点

| 原则 | M1 母带 | M2 并发与幂等 | M3 历史作品 | M4 旧策略退役 |
| --- | --- | --- | --- | --- |
| 单一事实 | `MVMusicMaster.sha256` | `mv_production_runs.request_sha256` + `idempotency_key` | `mv_segments.continuity_mode` 的现有行 | `MV_CONTINUITY_MODES`（默认由 `MV_DEFAULT_CONTINUITY_MODE` 唯一裁决） |
| 单一裁决 | `start_mv_production_run`（GPU 之前） | `start_mv_production_run`（`BEGIN IMMEDIATE` 内） | `retired_continuity_segments` | `_create_timeline_revision` / `_refuse_retired_continuity` / `_build_job_references` |
| 单一执行者 | `_freeze_run_jobs` 切片、`mux_mv_with_master` 封装 | `_freeze_run_jobs`（既有 Worker / GPU 租约体系未改） | 工作台总览投影 + 前端告警卡 | `compile_mv` + `compile_mv_ref2va_workflow` |

没有新增：平行检查服务、补偿调度器、重复状态字段、独立门禁、新的用户入口。

---

## 4. 修改模块

### 4.1 后端

| 文件 | 改动 |
| --- | --- |
| `backend/shine/mv/timeline.py` | 新增 `VerifiedMasterSource`、`open_verified_master`；`DrivingAudioSlice` 增 `source_master_sha256`；`slice_driving_audio` 改收 `VerifiedMasterSource` |
| `backend/shine/mv/service.py` | `_begin_mv_write` / `_mv_run_key` / `_mv_run_request_sha` / `retired_continuity_segments` / `_refuse_retired_continuity` / `_discard_tree` / `_freeze_run_jobs`；`start_mv_production_run` 重写为唯一原子入口；`control_mv_run` 加写锁与恢复裁决；`get_mv_workspace_overview` 增 `legacy_continuity`；`_create_timeline_revision` 拒绝旧模式 |
| `backend/shine/mv/models.py` | `MVProductionRun.request_sha256`；部分唯一索引 `uq_mv_run_active_project` |
| `backend/shine/mv/__init__.py` | 四模式常量 + `MV_RETIRED_CONTINUITY_MODES` + `MV_RETIRED_CONTINUITY_MESSAGE` |
| `backend/shine/mv/worker.py` | 旧策略任务具名失败；参考装配只保留现行分支 |
| `backend/shine/mv/driver.py` | 注释固定「共享 seam 分析器选择器 ≠ MV 接续策略」 |
| `backend/shine/h3/compiler.py` | 删除 `tail_context` 条款与 `continuity_video_label` |
| `backend/alembic/versions/f180f0010015_mv_run_authority.py` | 新增迁移（列 + 部分唯一索引 + 冲突时具名停止升级） |

### 4.2 前端

| 文件 | 改动 |
| --- | --- |
| `frontend/src/mv/api.ts` | `MVContinuityMode` 四值；`MVOverview.legacy_continuity`、`summary.legacy_continuity_segments` |
| `frontend/src/mv/MVStudioApp.tsx` | 删除 `tail_context` 标签；下拉消费服务端能力；`mv-legacy-continuity` 告警卡 + 「新建 MV 项目」 |

### 4.3 测试与脚本

| 文件 | 改动 |
| --- | --- |
| `backend/tests/test_mv_master_authority.py` | 新增 7 项 |
| `backend/tests/test_mv_concurrency_idempotency.py` | 新增 9 项 |
| `backend/tests/test_mv_continuity_retirement.py` | 新增 7 项 |
| `backend/tests/mv_closeout_support.py` | 增 `open_test_master` |
| `backend/tests/test_mv_tail_context_continuity.py` | **删除** |
| `backend/tests/test_mv_m1_driver.py` 等 6 个模块 | 改用 `open_verified_master` / `open_test_master`；旧模式用例改为 `internal_cut` / `video_context` |
| `backend/tests/test_alembic.py`、`test_global_workflow_name_migration.py`、`test_migrations_windows.py` | `HEAD_REVISION = "f180f0010015"` |
| `frontend/src/test/mvStudio.test.tsx` | 能力四模式 + `legacy_continuity: null`；新增 2 项（历史作品提示 / 现行作品不误判） |
| `scripts/verify_v13_web.py` | 模型切换器定位器 `button` → `tab`（该控件已改为 tablist，可访问名含状态 pill） |
| `scripts/verify_four_stage_browser.py` | 清理 Ruff 报告的未使用导入与赋值（F401 / F841） |
| `AGENTS.md` | 接续模式行改四模式 + 退役说明；新增批次/幂等/母带登记行 |

---

## 5. 删除的废弃分支与「不得误删」清单

**已删除（不再有任何生产路径）**

1. 时间轴规划与请求校验中的 `tail_context` / `last_frame` 接受与组合接续分支（`_create_timeline_revision`）。
2. 提示词编译器中的 `tail_context` 提示条款与 `continuity_video_label` 派生。
3. Worker 参考装配中的 `tail_context`（尾帧构图 + 上镜视频）与 `last_frame`（静帧钉首帧）分支。
4. 前端 `tail_context` 标签与硬编码接续下拉。
5. 旧策略的正向测试模块 `test_mv_tail_context_continuity.py` 与相关用例参数。

**保留（本轮一字未改其能力）**

- 七阶 / 四阶首帧、尾帧与 `L2VA` / `FL2VA` 家族（`last_frame` 作为 H3 参考角色、`extract_last_frame_png`）。
- 视频参考（`video_context`）、镜内 CUT（`internal_cut`）、独立生成（`independent`）。
- `latent_hold` 的采样安排（39 帧保留区 + 噪声蒙版链）与 24 秒长镜头窗口机制（`ContextWindowSpec`）。
- 共享接缝分析器与 `_resolve_internal_cut_trim` 的测量语义（只测量、不移动切点）。
- 单 Worker、GPU 租约（`resource_leases`）、ComfyUI 执行体系。

---

## 6. 历史作品的提示机制（M3）

1. 打开作品 → `GET /api/v1/mv/projects/{id}/overview` → `legacy_continuity` 非空 → 工作台顶部告警卡显示原文案「该MV作品使用的旧版接续策略已停止支持。请新建MV项目，使用新版钉住续写能力重新开始制作。」、涉及片段与旧模式，并提供「新建 MV 项目」。
2. 若用户仍点生产 / 恢复 → 同一复制来源的 409 `MV_LEGACY_CONTINUITY_RETIRED`，不会排队、不会消耗 GPU、不会改动历史行。
3. 现行四模式作品 → `legacy_continuity: null`、`summary.legacy_continuity_segments = 0`，不出现任何提示（有回归测试防误判）。
4. 不迁移、不兼容、不补拍：旧批次与旧候选原样留在台账里，只是不再被执行。

---

## 7. 全量回归（最终代码）

### 7.1 后端 8 分片（官方脚本）

命令：`powershell -NoProfile -ExecutionPolicy Bypass -File .\run_backend_shards.ps1 -WorkRoot 'F:\ShineTest\regression\20261211-mv-final2' -Shards 8`

| 分片 | 结果 | 耗时 | 文件数 |
| --- | --- | --- | --- |
| chunk-0 | clean（exit 0） | 371.5s | 49 |
| chunk-1 | clean（exit 0） | 895.5s | 48 |
| chunk-2 | clean（exit 0） | 711.6s | 49 |
| chunk-3 | clean（exit 0） | 909.5s | 48 |
| chunk-4 | clean（exit 0） | 848.2s | 49 |
| chunk-5 | clean（exit 0） | 616.1s | 52 |
| chunk-6 | clean（exit 0） | 781.6s | 49 |
| chunk-7 | clean（exit 0） | 1327s | 49 |

- 合计 **393 个测试文件**，wall `1332.1s`，`shards_with_failure_markers=0`，`basetemp removed (all passed)`。
- 上一轮（`20261211-mv-final`）7 个分片 clean，chunk-0 只有两处 `test_migrations_windows.py` 的 head 常量断言失败（`f180f0010014`）；常量已改 `f180f0010015` 并在本轮全量中通过。**本轮结果才是最终验收依据，未用修订前的结果替代。**

### 7.2 前端

| 检查 | 命令 | 结果 |
| --- | --- | --- |
| 全量测试 | `npx vitest run`（`frontend/`） | **116 文件 / 623 用例全部通过** |
| 类型检查 | `npx tsc --noEmit` | exit 0 |
| 生产构建 | `npm run build` | exit 0（1678 modules，`dist/` 产出） |

### 7.3 静态检查、契约与数据库

| 检查 | 命令 | 结果 |
| --- | --- | --- |
| Ruff（按 CI 实际范围，含 Alembic 与脚本） | `python -m ruff check backend scripts` | `All checks passed!` |
| Copilot 契约 | `python backend/scripts/generate_shine_copilot_contracts.py --check` | `contracts ok: app=2.2.0 actions=40 knowledge=22 discovered=496` |
| 迁移链 | `test_alembic` / `test_global_workflow_name_migration` / `test_migrations_windows`（在 8 分片内） | 通过；head `f180f0010015`，无漂移 |
| 实际升级 | 隔离栈启动时 `alembic upgrade head` | 真实库从 `f180f0010014` 升到 `f180f0010015`（启动日志） |

### 7.4 浏览器 E2E

命令：`uv run --project backend --with playwright==1.62.0 python scripts/verify_v13_web.py --work-dir F:\ShineTest\e2e\20261211-mv-final --screenshot work\e2e\v13-web.png`

- 结果：`{"status": "MOCK_VERIFIED", "flows": [21 项], "api_errors": []}`。
- 本轮修掉远端 CI 的定位器失效：`② 文本模型` 切换器已从按钮改成 tablist，脚本按 `get_by_role("tab", name="② 文本模型")` 定位（可访问名含状态 pill，故不再 `exact=True`）。

---

## 8. 母带与并发专项证据

### 8.1 母带权威哈希（`backend/tests/test_mv_master_authority.py`，7 项）

| 用例 | 断言要点 |
| --- | --- |
| 导入母带以落盘字节定身份 | `sha256` 与实际文件内容一致 |
| 正常批次切片携带权威哈希与冻结音频 | job `production_facts_json.source_master_sha256` == 台账哈希；切片可解码 |
| 母带被改写 → 出片前拒绝 | 409 `MV_MASTER_HASH_MISMATCH`；**0 个 run、0 个 job** |
| 同名同大小替换 → 拒绝 | 仅比字节数无法发现，内容哈希拒之 |
| 切片期间换文件 → 仍从核验副本切片 | 提交内容不受替换影响（切片峰值 > 1000，证明非静音） |
| 母带被删除 → 具名拒绝 | 409 `MV_MASTER_FILE_MISSING` |
| 单段重拍同样核验 | `seg-01` 重拍批次同样走核验 |

### 8.2 并发与幂等（`backend/tests/test_mv_concurrency_idempotency.py`，9 项）

真实 SQLite 文件、每线程独立连接、`Barrier` 同步起跑：

1. 同项目 3 个不同键并发 → 恰好 1 个批次成功，其余 409 `MV_RUN_ALREADY_ACTIVE`。
2. 同键并发 → 全部返回**同一个** `run_id`（不产生第二个批次）。
3. 跨项目相同客户端键 → 互不可见，各自建批次（键按项目归属）。
4. 同键不同请求 → 409 `MV_IDEMPOTENCY_KEY_REUSED`（带原 `run_id`）。
5. 全曲批次与单段重拍并发 → 只能有一个活动批次。
6. 冻结中途异常 → 回滚后无批次、无孤立任务、时间轴未冻结、无残留切片目录。
7. 服务重启后同键同请求 → 仍返回原批次（幂等来自台账，不来自内存）。
8. 暂停 / 恢复 / 取消与新批次并发 → 始终只有一个活动批次；未知提交不被重投。
9. 母带已不是记录里的那份 → 同一入口具名拒绝。

### 8.3 历史作品与退役（`backend/tests/test_mv_continuity_retirement.py`，7 项）

四模式常量、时间轴保存拒绝旧模式、编译器无旧策略分支、Worker 具名拒绝、参考装配无旧分支、历史作品提示且生产 409 且台账不迁移、现行作品不误判。

前端对应 2 项：`tells a work frozen on a retired continuation strategy to start a new MV project`、`shows no legacy notice for a work on the current strategies`。

---

## 9. 真机穿测（RTX 5080，隔离栈）

**范围**：新建 MV 项目 → 导入母带 → 确认时间轴（`independent` + 2×`latent_hold`）→ Audio Lock `latent_mask` → 连续生产 → 单段重拍 → 采纳候选 → 无损交付 → 租约释放。证据：`F:\ShineTest\acceptance\20261211-mv-final\real-mv-20261211\evidence\real_mv_summary.json`（测试结束后已整体移出仓库，见 §11）。

| 项 | 实测 |
| --- | --- |
| 项目 / 母带 | `e1996a2f…`；`7747a925…`（48 kHz / 2ch / 10.0s），生产与交付后 `unchanged=true` |
| 时间轴 | revision 2，模式 `[independent, latent_hold, latent_hold]` |
| 三段连续生产 | `0721f0e5`（90 帧 / 75.38s）、`023ec341`（124 帧 / 78.78s）、`68cd0390`（107 帧 / 55.44s），全部 `PASSED` |
| 单段重拍 | 首轮重拍 `seg-01`（`869ffe3c`）PASSED，但两个下游 `latent_hold` 候选被上游版本依赖判为无效 → 恢复原 take，改重拍末段 `seg-03`（run `c6435eb0` / job `f9d5ac1e`）PASSED |
| 最终采纳 | `seg-01 0721f0e5` / `seg-02 023ec341` / `seg-03 f9d5ac1e` |
| 无损交付 | `mv_v001_lossless_mkv.mkv`，15,948,915 字节，`a3cc6c34…`；视频 `h264 640x384 yuv420p`（crf 0）、音频 `flac 48000Hz 2ch` |
| 母带无损 | 母带 PCM sha `1ef57fa8…` == 成片 PCM sha `1ef57fa8…`（音轨是原始母带，未被重编码） |
| 台账 | leases `RELEASED×3`、runs `COMPLETED×3`、jobs `PASSED×5`、attempts `SUCCEEDED×5` |
| 进程 | `scripts/stop_shine.ps1 -DataDir work/real-mv-20261211/data` → web / worker / worker-m4 / api / supervisor 全部 Stopped |

真机同时实证了本轮语义：默认接续由服务端裁决为 `latent_hold`；重拍走同一批次入口（幂等键 `real-retake-*`）；下游候选在上游版本变化后被正确判为不可用（既有 `_CandidateScope.verdict`，本轮未改其规则）；交付母带哈希与文件内容一致。

---

## 10. 未验证项与剩余限制（如实记录）

1. **并发测试的边界**：覆盖同机、同库、多连接线程的真实 SQLite 竞争，不覆盖多进程 / 多机；本项目是单 Worker + 单 GPU 租约架构，本身不存在跨机调度。
2. **幂等键形态**：键长上限 64 字符；存储值内嵌 `project_id`（列仍全局唯一），是为避免重建父表导致 `mv_render_jobs` 被级联删除。跨项目隔离由该前缀与查询条件共同保证。
3. **升级的冲突处理**：若某个真实库里已存在同项目多个活动批次，迁移会具名停止而不是替用户取消。本机库无此数据，未实测该分支的真机表现（单元断言覆盖）。
4. **母带核验成本**：每批一次全量读 + 一份私有副本（≈母带大小，批内删除）。10 秒测试曲目 1.9 MB；曲目越长线性增长，这是「核验与读取同一份字节」的必要成本。
5. **本轮真机范围**：10 秒 3 段、640×384、单条重拍；未在本轮重跑 24 秒长镜头窗口真机（该机制本轮未改，沿用 `ACCEPTANCE_20261211_MV_ONE_TAKE_CONTINUITY.md` 的真机结论）。未做整首商用曲目长跑。
6. **`RENDER_VERIFIED` 回写**：沿用既有边界，仍为 `false`，本轮未改。
7. **仓库内既有未跟踪文件**：`.tmp-facts/`、`docs/HANDOFF_*`、`docs/PLAN_20261208*` 不属于本轮改动，未纳入提交、未删除。
8. **自建分片脚本的旧失败**：本机系统 Python 3.14 手工拼的分片命令曾出现 `No module named 'pypdf' / 'shine'` 与 relay 用例失败，属环境假象（未设 `PYTHONPATH`、解释器不对）；官方脚本下本轮 relay 与全部 393 个文件通过，**未据此修改任何测试预期**。

---

## 11. 工作区清理与进程 / GPU 状态

| 项 | 状态 |
| --- | --- |
| 隔离栈进程 | 已停止（web / worker / worker-m4 / api / supervisor） |
| GPU | 无 CUDA 计算进程；`nvidia-smi` 占用均为桌面合成（`C+G`），无 ComfyUI / torch 上下文 |
| GPU 租约 | `resource_leases` 全部 `RELEASED`（真机台账） |
| 真机工作目录 | `work/real-mv-20261211/` 已整体移到 `F:\ShineTest\acceptance\20261211-mv-final\`，仓库内不再保留渲染产物与临时数据 |
| 分片回归日志 | 保留 `F:\ShineTest\regression\20261211-mv-final2\shards-20261211-152353-617\`（最终证据）；上一轮 `20261211-mv-final` 删除 |
| 临时 E2E 目录 | `F:\ShineTest\e2e\20261211-mv-final`（脚本自建自删的 `shine-v13-web-qa-*`） |
