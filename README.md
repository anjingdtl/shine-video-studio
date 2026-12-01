# Shine视频工作台 · Shine Video Studio

> 安装盘可在设置中选择；首次引导先选择非系统盘，工具、Python 与依赖缓存不再默认落入 C 盘。使用方法和验证边界见 [下载与安装目录](docs/LOCAL_STORAGE_SETTINGS.md)。

> 2026-11-01 P0 收口：新机向导新增真实服务与工作流验证；启动已安装的 ComfyUI、VLM、ASR 读取 live `object_info` 和审片协议后停止，L4 改由密封证据计算，审片路由按实际安装模型（8B/0.6B）自动绑定；同时修复 `TMPDIR` 和磁盘/包数文档。完整 60.8GB 干净机下载与真实 H3 推理仍未执行，见 [修复记录](docs/NEW_MACHINE_DEPLOYMENT_FIX_20261101.md) 和 [验收清单](docs/NEW_MACHINE_ACCEPTANCE_CHECKLIST.md)。

> V1.3 对抗审查的软件修复与收尾实现已补齐，按 **TESTED_OFFLINE / MOCK_VERIFIED** 验收；
> 最终提交 CI、逐项证据及真机边界见 [对抗审查与重验](docs/V1.3_ADVERSARIAL_REVIEW.md)。真实 GPU/视听质量不由 Fake 结果代替。

> Local-first short-drama production workbench built around **MiniMax-H3 via local ComfyUI**, with an independent, provider-configurable LLM Agent runtime.

**Current status: M1 hardened; M2/M3 offline foundations implemented and tested; the offline production loop is closed and reproducible.** The backend, SQLite migrations, React workbench, per-shot asset bindings, frozen style versions, concurrency-safe worker, project audit, worker health, independent LLM gateway, Agent planning runtime, official-format H3 prompt compiler, ComfyUI HTTP adapter with strict reference-media transfer, Fake ComfyUI server, five named quality gates, request-revision repair engine, automatic recovery of finished external tasks, and the Offline Production E2E all run without a GPU. Mock and fake-HTTP evidence never counts as real MiniMax-H3 validation. See [`docs/OFFLINE_FINAL_ACCEPTANCE_REPORT.md`](docs/OFFLINE_FINAL_ACCEPTANCE_REPORT.md).

## 2026-12-01 更新 · Manual4 独立四阶生产线（提示词直导 + 自动预填）与双线演进

本轮在保持七阶导演主线零侵入的前提下，持续完善 **Manual4（H3 自主四阶）独立生产线** 并同步推进七阶主线与工程底座：

- **Manual4 阶段①提示词直导逆向解析分镜 + 确认自动预填阶段③草稿**（规格书见 [docs/plan_20261201_manual4_prompt_to_storyboard.md](docs/plan_20261201_manual4_prompt_to_storyboard.md)）：
  - ① 阶段支持「分镜书导入」与「提示词直导（逆向建分镜）」双模式切换，与 ③ 阶段共享 `split_prompt_document` 保真切段入口，**绝不改写、润色或翻译用户提示词原文**（经 `verify_prompt_verbatim` 逐字核验）。
  - 单镜时长执行三级裁决：头部显式秒数（`header`）→ 正文显式时间轴区间/时码最大尾秒（`timeline` + 黄色核对提示 `M4_DURATION_INFERRED_FROM_TIMELINE`）→ 均缺失严格留空（`M4_MISSING_EXPLICIT_DURATION`，禁止 LLM 猜测秒数）；手改时长与原提示词秒数偏差超 ±2s 时行内标黄提醒。
  - 可选 LLM 仅做只读结构抽取（画面摘要、角色/场景/道具需求、对白说话人补全），非环回模型强制校验 `remote_consent=True`（`409 M4_REMOTE_LLM_CONSENT_REQUIRED`），环回调用固定 `trust_env=False`，长文本按批抽取不静默截断。
  - 确认分镜时默认在同一事务内逐镜委派唯一执行者 `save_prompt_draft` 自动预填 ③ 阶段草稿，并无缝衔接 `batch-freeze`；重确认时若镜头已存在 `DRAFT` 或 `FROZEN` 提示词则自动跳过保留，绝不覆盖用户修改。
- **Manual4 阶段③整份提示词批量导入与 ±2s 时长门禁**：支持一次性导入多镜 H3 提示词、按镜号/顺序匹配、逐镜保真校验及超 ±2s 时长偏差拦截。
- **平台与七阶主线演进**：
  - 项目管理页支持清单式批量删除作品（定向释放受管后台栈、仅按台账引用删文件、进行中/未知结果作品具名保护）。
  - H3 提示词编译器升级至 `2.12`（跨镜姿态延续、道具接地、节拍感知与正向表演），文学/分镜板推进 V5.1 并行分镜与 L0 门禁，Shine AI Copilot 推进至 V4。

**本轮验证边界**：Manual4 提示词直导与自动预填已完成离线单测（`backend/tests/manual4` 12 模块 62 用例含静态隔离守卫）、Ruff、Copilot 契约 `--check`、前端 Vitest 与 `tsc -b && vite build` 构建验证；**未执行**本机真实 LLM 浏览器实测、干净新机 60.8 GB 全量下载及 W6A8 低显存真机试镜，上述边界仍维持历史口径不变。

### 发布包构建（2026-12-01 · `v0.1.0-test.20261201`）

- 由 `pwsh -File scripts\build_test_package.ps1 -OutDir releases -Verify` 从已提交干净树产出 `ShineVideoStudio-20261201-<short>-win64.zip` 与同名 `.sha256`（`TEST_BUILD / PARTIAL`，逐文件 SHA-256 校验）。
- 包内**不含**模型权重、数据库、密钥、生成视频与验收证据；仍沿用单入口 `一键安装并启动.cmd`（乱码回退 `SETUP.cmd`）。

## 2026-11-17 三原则收口 · 真实六镜出片（导演模式穿测）

本轮以「一套事实 / 一个裁决 / 一个执行者」收口导演模式③→④→⑤→⑥→⑦链路，并在本机
（RTX 5080 · INT8 · 8 步加速）完成**一集 6 镜、每镜约 10 秒**的真实 H3 出片穿测：

- **④素材准备归一为按镜头需求的唯一面板**：移除「按场次分析剧本与候选批次(高级)」、
  重叠的「上传与确认项目素材」与「打开素材中心」引导；清单只从已确认镜头派生，
  出图→「选用并晋升」→回绑镜头全在本页完成（复用同一晋升执行者，不引去素材中心）。
- **素材必需性唯一裁决**：需求页 critical 直接消费 journey 的 `_shot_material_problems`
  （Ref2VA 每镜至少一个参考、点名人物须有主体主素材），不再按方案槽位另判一套。
- **拆镜完成态口径一致**：journey 与制作页同读逐场落镜事实；合并进邻场的标题不再被
  错报成「还有 N 场没拆成镜头」；素材未准备确认时旅程如实停在④，不 premature 指向导演包。
- **⑥生产页统计读同一份任务事实**：顶部排队/生成/等人/失败不再混入系统全局/它项目历史。
- **字幕装配移⑦后期**：③只逐镜撰写/冻结；字幕轨在后期按真实成片时长生成后再选版本装配。
- **⑦剪辑方案按集出一版 + 按镜网格**：分集成片之外复用生成分段组件按镜网格展示各镜文件。
- **素材按真实需求复用**：统揽目录的真实场景/人物/道具跨镜复用；只有无参考的镜头才
  用该场原文派生场景底图，不再为凑 Ref2VA 最低参考每场强造一张无关场景图。
- **⑥页投影实时收敛**：journey/overview 随运行每 5s 跟读、停止后一次收敛，运行卡同节奏
  刷新——后台拍完后集卡/右轨不再残留「拍摄中 / 没有当前有效成片」的旧事实。
- **最终验收提示归位⑦**：⑥只留事实与指向⑦的指针（「最终验收在⑦后期成片」），
  「观看并确认」与待审清单只在⑦后期成片与成片库。
- **安全门保留**：UNKNOWN 外部提交不重发；NEEDS_REVIEW 须先核对（曾放宽后已回退）。

**真实出片证据**：6/6 镜 `PASSED`（`quality_verification=real`，非 mock），分集成片
`1a678d1e…` SHA-256 `660a4f40…`，h264 1344×768 · 24fps · 58.6s，`DELIVERED`。
抽帧目检：人物跨镜一致、雨夜实拍光效与冻结风格一致、影片类型 live-action 固定句进入
H3 提示词。**技术 QC 通过 ≠ 艺术验收**：成片仍待人工「观看并确认」（0 集已确认）。

## 最新 tester 安装包（2026-11-17 · 三原则收口 + 真实六镜出片）

**下载**：[GitHub Release v0.1.0-test.20261117](https://github.com/anjingdtl/shine-video-studio/releases/tag/v0.1.0-test.20261117)
（`ShineVideoStudio-20261117-26ce859-win64.zip` + 同名 `.sha256`）。

- 源码提交 `26ce859`（main `3cabdb1` 合并 PR #54），`TEST_BUILD / PARTIAL`，由 `scripts/build_test_package.ps1 -Verify` 从已提交树构建并逐文件 SHA-256 校验（1128 文件）。
- 包内**不含**模型权重、数据库、密钥、生成视频与验收证据；完整目录约 60.8 GB 需在向导中经明确确认后从固定上游下载。
- 解压后双击 `一键安装并启动.cmd`（文件名乱码时用 `SETUP.cmd`）；支持 Windows 10/11 x64 · NVIDIA ≥15.3 GiB 显存 · ≥30 GiB 内存 · 非系统盘 ≥180 GiB 空闲。
- 本轮收口：低显存候选 **W6A8 可选择并准备资源**（可选择准备 ≠ 可开拍）、新装机离线整备不再要求先有受管 ComfyUI（阶段 A/B 拆分）、W6A8 动态图锁定完整模型栈、旧 Edge WebView 不再误报断线、最新 CI 失败修复。
- **边界**：W6A8 / RTX 4070 真机试镜、RelayVSR X2 真实超分、真实网络跨源下载恢复均 NOT_RUN/BLOCKED；本包不代表低显存候选或人工审片验收通过。
- 验收文档：[工程收尾报告](docs/H3_V2_FINAL_CLOSEOUT_REPORT_20261114.md) · [T01–T24 逐项验收](docs/H3_V2_T01_T24_ACCEPTANCE_20261114.md)。

## 导演模式 V2.0（当前主线）

给**没有 AI 技术背景**的人用的一条路：导入小说／剧本 → 做少量创作确认 → 导演模式逐集产出并交付真正的 AI 短剧。
V2 的改动不是加功能，而是把重复入口、重复分析、重复提交收掉。

### 七个阶段，一个阶段一个入口

| 阶段 | 页面 | 你只需要做 |
| --- | --- | --- |
| ① 创意与剧本 | 剧本入口（四阶段分析移到专业模式） | 填想法/导入剧本 → 确认 → 生成并确认总体大纲 |
| ② 剧本统筹 | 分镜书（集数/风格/画幅/时长） | 填四个参数 → 生成 → 确认这一版 |
| ③ 镜头拆解 | 按集镜头表（表头与分镜对齐、可按集筛选） | 逐集生成 → 确认本集 |
| ④ 拍摄素材准备 | 需求清单（缩略图 + 单项重新生成／上传） | 逐项决策（复用主素材／上传／跳过可选项）→ 确认 |
| ⑤ 导演包 | 拍摄范围 + 本机生成方案（附中文说明） | 勾选要拍的集 → 确认拍摄方案并开始真实制作 |
| ⑥ 视频生产 | 按集真实进度（暂停／继续／安全续跑） | 可离开页面，关浏览器也会继续 |
| ⑦ 后期成片 | 逐集成片（可播放）＋ 成片文件与导出（历史版本） | 播放核对，需要时返修某镜 |

**项目管理**是独立模块，不嵌在七阶段里；**素材中心 / 成片库 / 基础配置**与它一起放在左侧导航
（顺序：项目管理 → 素材中心 → 成片库 → 基础配置）。导演包（⑤）和视频生产（⑥）是两个页面，
不再混在一起。

### V2 的四条硬约束

1. **一份只读投影**：`GET /api/v1/projects/{id}/director/overview` 与 `/director/episodes/{eid}/overview`
   只从既有台账读，不写库、不建第二套状态机；刷新浏览器不会"制造"进度。
2. **按集隔离**：每集的进度、通过镜数、交付指针都回**这一集自己的运行**读。拍第 2 集不会隐藏
   第 1 集的成片，也不会把第 1 集显示成"又在拍"。
3. **一次开拍**：`POST /api/v1/projects/{id}/director/production/start` 一个动作完成建包→确认→启运行，
   幂等键由 `graph_hash(项目, 包 manifest, 集集合)` 决定；重复点击返回同一次运行（`created=false`）。
   已交付的集默认不勾选，重拍必须自己勾并看到「勾选即重拍这一集」。
4. **一次素材交接**：`POST /api/v1/projects/{id}/director/materials/commit` 用确定性请求身份
   （`plan_revision + expected_snapshot + decisions`）＋审计回执，断连重放不会重复出图；
   确认"复用主素材"后自动回绑镜头，已通过的镜头绝不改动。

### 真机结果（本机 RTX 5080 16GB / Ref2VA INT8）

| 集 | Run | 成片 | SHA-256 | 时长 |
| --- | --- | --- | --- | --- |
| 第 1 集（3 镜） | `bd6c59d5…` COMPLETED | `1d7cc435…` | `61cf7134…81daa8a` | 20.479 s |
| 第 2 集（1 镜） | `07d83dcf…` COMPLETED | `3393af06…` | `403152cc…87e61bab` | 12.979 s |

第 2 集是在第 1 集**已交付之后**单独开拍的：第 1 集的 3 个 Job ID、3 个 take artifact、成片哈希
三项全程未变，**没有重拍**。两集 MP4 都是 h264 1344×768 + aac，可在 ⑦ 页内播放。

### 怎么自己跑一遍

```powershell
./scripts/start_shine.ps1          # 或 start_dev.ps1；API 127.0.0.1:8000，Web 127.0.0.1:5173
```

打开 `http://127.0.0.1:5173` → 左侧「项目管理」新建作品 → 按 ①→⑦ 走。真实出片前需要本机
H3 环境 READY（`POST /api/v1/setup/services/validate` → `runtime/activate`），演示模式不会被
当成真实视频。数据目录由 `SHINE_DATA_DIR` 决定。

### 这一轮的验收文档

- [工程实施报告](docs/IMPLEMENTATION_DIRECTOR_AUTOPILOT_V2_20261113.md)
- [完整测试与缺陷修复报告](docs/TEST_REPORT_DIRECTOR_AUTOPILOT_V2_20261113.md)
- [Windows 真实 H3 两集穿测验收报告](docs/ACCEPTANCE_DIRECTOR_AUTOPILOT_V2_20261113.md)
- [V1 / V2 用户操作成本对比](docs/V2_USER_JOURNEY_OPERATIONS_20261113.md)

## V1.2.1 Ref2VA hardening

Two local Ref2VA INT8 ConvRot workflow profiles are registered; three existing real-H3
480×864 artifacts were rechecked for hashes and full decoding. Their low-resolution visual
quality is **not accepted for production**. The user confirmed normal voice, verbatim dialogue
and lip-sync; this feedback is separate from the authenticated per-item approval ledger.
Last-frame image reference is **SOFT_REFERENCE_CONTINUITY**. Hard anchoring and real video
reference transfer remain pending and fail closed. No new GPU render was run.

V1.2.1 adds authenticated loopback operator review, current Attempt/Artifact/hash snapshots,
concurrency and replay protection, graph-derived model identity, conservative continuity gates,
and Web video preview/review. See [the closeout report](docs/H3_REF2VA_V1.2.1_FINAL_CLOSEOUT.md)
and [operator setup](docs/operator-review.md). Original data and successful sampling graphs
are preserved. This is not a declaration of final film-quality acceptance.

## Product boundaries
- **Video model:** only locally deployed MiniMax-H3 through ComfyUI. No silent substitution with another video model, online service, or H3 generation mode.
- **Deployment:** Windows local Web application; FastAPI, React/TypeScript, SQLite WAL, and a separately restartable worker. API/Vite bind to `127.0.0.1`.
- **LLM/VLM:** independent runtime with configurable provider profiles and role routes. Codex is a development tool, never a runtime dependency.
- **Assets:** Agents may create candidates. Masters require authenticated human promotion and locking; Agents cannot approve, replace or mutate them. Fake candidates stay offline-only.
- **Style:** the user freezes a seven-dimension Style Bible before production. New shots bind to the current frozen version; historical shots keep their original version. A new version invalidates unstarted work that used the old style.
- **Production:** structured ShotSpec → deterministic H3 prompt compilation → durable job/attempt state → ComfyUI or explicitly labelled Mock → technical/semantic QC → bounded repair or human review.
- **Multi-shot production:** one production series is the unit of a real H3 run. It owns an ordered list of shots, is claimed by exactly one resident worker, keeps one managed renderer and one exclusive GPU lease across all of its shots, and releases both exactly once at the end.

## What is implemented
- **Shine Assets (standalone workspace):** this feature adds a project-independent asset home, image workshop, sound workshop, global library and project assignments at `#a/home`. Global candidates require technical checks, human review and promotion; project assignment creates a separate project-scoped identity. Qwen edit, inpaint, multi-reference, native alpha, 2K, voice inference and RTX 5080/H3 scheduling remain gated on local evidence. See the [user guide](docs/SHINE_ASSETS_USER_GUIDE_20261108.md), [API/workflow contract](docs/SHINE_ASSETS_API_WORKFLOW_CONTRACT_20261108.md) and [local Qwen validation procedure](docs/SHINE_ASSETS_LOCAL_QWEN_VALIDATION_20261108.md).
- **M1 hardening:** strict style-version gates, frozen-style impact analysis, per-shot binding table and API, project-scoped audit pagination/filters, worker heartbeat table and `/system/status`, worker result-version guards, conditional leases, and crash reconciliation.
- **M2 offline:** OpenAI-compatible/Anthropic/Ollama/Mock LLM adapters, DPAPI (or `0600` file) key storage, role routing, capability probes, script parsing (TXT/Markdown/JSON/DOCX/PDF), deterministic and LLM planners, official `h3-prompt-writing` compiler with pinned rule hashes, ComfyUI HTTP client/adapter, strict workflow profiles, Fake ComfyUI server, and continuity dependency contracts.
- **M3 offline:** structural media probing, optional FFprobe/FFmpeg technical QC, pluggable VLM/ASR reviewer protocol with evidence, confidence-aware fusion, root-cause classification, bounded RepairPlan engine, and passed-job protection.
- **M1/M2/M3 final hardening:** strict per-family ComfyUI reference-media transfer (no silent reference loss, content-type based file extensions, explicit video/audio transport adapters), an intent-first submission protocol that never duplicates an external render, five named quality gates (`technical`, `semantic`, `audio`, `style`, `final`) with a per-project quality policy, automatic repair that produces a genuinely different request revision, automatic collection and re-check of external tasks that already finished, and a repeatable Offline Production E2E.
- **Web workbench:** project status, asset approval/lock/metadata, independent shot bindings, Style Bible freeze/version history, Prompt preview, provider/role settings, ComfyUI test and workflow registration, worker/queue status, QC evidence, per-gate quality ledger, repair suggestions, and audit history.
- **Unattended production series:** the workbench can queue an ordered run of shots for the real renderer. The resident worker claims the series, renders every shot behind one managed renderer, keeps the exclusive GPU lease across the whole run, and releases the renderer and the lease exactly once when the run ends. The series can be paused, resumed and cancelled, and a dependent shot is only created after its source job really passed.

## Explicitly not claimed
- Three local Ref2VA renders exist. Production visual quality is blocked; other generation modes and hard continuity have no acceptance. User playback feedback and authenticated database approvals are distinct evidence sources.
- Two real Ref2VA workflow JSONs are in `config/workflows`, with two image slots and optional one audio slot. No dynamic slot expansion or verified video-reference transfer is claimed. Mock/Fake HTTP results remain software-only evidence.
- Video and audio references have **no default transport**. A workflow profile must declare how those families reach the H3 nodes, otherwise the render is blocked with `PENDING_WORKFLOW_MAPPING` instead of silently dropping the file.
- FFprobe/FFmpeg may be absent on the current machine. Technical QC then reports `unavailable`, never `pass`, for the decode, stream-metadata and silence checks.
- A job that passed every gate with a mock reviewer or a mock ASR is labelled `mock_verified`; it is not a video-quality claim.
- General API authentication is not implemented; operator review has separate server-validated local credentials. Keep the API on loopback. The ComfyUI renderer URL must point at this machine unless `SHINE_ALLOW_REMOTE_COMFYUI=1` is set explicitly, because reference bytes are uploaded to it.

## Run locally

Requirements: Python 3.12, Astral `uv`, Node.js 20+ and npm. FFmpeg/FFprobe are optional but required for decode and silence QC. No API key, GPU, ComfyUI, or Codex runtime is needed for the Mock workflow.

On Windows, double-click `启动 Shine 工作台.cmd`. The one entry runs the whole
cycle in order: check this checkout against its upstream, stop the running stack
only when the code really moved, then start. With the required tools installed,
the launcher also synchronizes the pinned dependencies on first use.

The update step is conservative by design and never blocks a start:

| Situation | What the entry does |
| --- | --- |
| Branch is current | starts without stopping anything |
| Branch is behind and clean | fast-forwards, stops the old stack, starts the new code |
| Tracked files are modified | skips the update, starts your local code untouched |
| Local and remote diverged | skips the update, starts your local code |
| Offline or proxy down (15 s budget) | starts the local code |
| No `.git` (zip or packaged copy) | starts the local code, exactly as before |

It never merges, resets or stashes. Run `scripts/update_checkout.ps1 -Check` to
see the decision without changing anything. A manual pull needs a stop first,
because a running stack keeps serving the old code:

```powershell
./scripts/stop_shine.ps1
git pull --ff-only
./scripts/start_shine.ps1 -AutoPorts -OpenBrowser
./scripts/check_health.ps1
# To stop:
./scripts/stop_shine.ps1
```

The launcher applies Alembic migrations and starts the API, worker, and Web UI.
Use `-Provider comfyui` only after local H3 acceptance. The launcher prints the
actual loopback addresses. With the default ports, the Web UI is on
`http://127.0.0.1:5173` and API health is on `http://127.0.0.1:8000/health`.
If you use a different API port, set `SHINE_API_URL` before running `check_health.ps1`.

To verify the whole local stack without touching an existing project database:

```powershell
./scripts/verify_local_stack.ps1
```

It uses a throwaway data directory, starts the API and the worker in mock mode, creates a project, freezes a Style Bible, runs one mock job to `PASSED` and prints the audit trail.

Manual commands (Linux/macOS or separate terminals):

```bash
uv sync --project backend --locked
npm --prefix frontend ci
uv run --project backend alembic -c backend/alembic.ini upgrade head
uv run --project backend uvicorn shine.main:app --host 127.0.0.1 --port 8000
uv run --project backend python -m shine.worker
npm --prefix frontend run dev -- --host 127.0.0.1
```

First workflow: create a project → upload your authorized assets with role/entity metadata → approve and lock each asset → fill and freeze all seven Style Bible dimensions → create a shot with independent bindings → preview the compiled H3 prompt → add a Mock job. The worker records durable attempts and mock QC. `PASSED` for a Mock job means only that scheduling and mock QC passed; `video_created=false` and `artifact_kind="none"` remain visible.

`SHINE_DATA_DIR` controls the database, assets, artifacts, and secret files. See [`config/environment.md`](config/environment.md).

### Unattended multi-shot production

A real H3 run is an ordered **production series**. In the workbench: open the
*多镜头无人值守生产* panel, choose a registered Ref2VA workflow profile, tick the
shots in production order and press *开始真实生产*. The resident Worker then
claims the series, starts the managed MiniMax-H3 renderer, renders every shot
behind that one renderer, reviews each shot with the local VLM and ASR, creates
the next dependent shot only after its source really passed, and releases the
renderer and the exclusive GPU lease once the run ends. Closing or reloading the
browser does not stop the run.

To drive the same chain from a script against a local stack:

```powershell
./scripts/run_real_acceptance.ps1 -RunName $runName -ComfyRoot $comfyPortableRoot `
  -SourceDb $sourceDb -ReviewManifest $reviewManifest -ReviewRuntimePackages $reviewPackages `
  -Profile local-h3-ref2va-pdd8-2img-1aud -Shots 3
```

It prepares the reviewer routes, starts the normal launcher in ComfyUI mode,
registers the real H3 workflow profiles, drives a real browser through the whole
production chain and writes the evidence to `.local-acceptance/final-local-pass/`.
The scripts need PowerShell 7.

Set the example variables to inputs on the machine doing the acceptance. The two
real production scripts take the root of a ComfyUI portable installation, the
source asset database, and the review manifest and packages. Supply `-ReviewPython`
if the review runtime uses a separate interpreter. `run_real_closure_v3.ps1` also
takes `-SecretSourceDir` and `-SecretRef` for the local DPAPI store.
`run_asr_qualification.ps1` takes the local review manifest, interpreter and
packages plus the explicit TTS and Qwen3-ASR model and package paths.
The negative master-asset test takes `-ScriptPath` and a prior run name.

## Tests and checks

```powershell
# L1 quick
uv run --project backend python scripts/run_tests.py quick

# L2 integration
uv run --project backend python scripts/run_tests.py integration

# L3 full suite on this machine
uv run --project backend python scripts/run_tests.py full

# Slowest tests and modules
uv run --project backend python scripts/run_tests.py profile

npm --prefix frontend run build
```

### 全量回归：后端固定 8 分片并行

单进程串行跑全量要 1.5 小时量级，本项目**一律按测试文件均分 8 片并行**（详见
[AGENTS.md](AGENTS.md)）：

```bash
ls backend/tests/test_*.py > /tmp/all-tests.txt
split -n r/8 /tmp/all-tests.txt /tmp/chunk-
CODEBUDDY_SAFE_DELETE_ENABLED=0 bash -c 'for f in /tmp/chunk-*; do
  (backend/.venv/Scripts/python.exe -m pytest $(tr "\n" " " < "$f") -q -p no:cacheprovider \
    > "$f.log" 2>&1; echo "$f exit=$?" >> /tmp/shards-exit.txt) & done; wait'
grep -H "^FAILED\|^ERROR" /tmp/chunk-*.log      # 无输出 + 8 片退出码全 0 才算通过
```

两个必须知道的坑：

- **`CODEBUDDY_SAFE_DELETE_ENABLED=0` 不能省**：执行环境的 safe-delete 垫片累计删除 50 次后
  会拦截每一次 `unlink`，pytest 清 tmp 目录正好触发，会伪造成大片 `test_v13_*` 失败。
- 本仓库 `conftest.py` 只打 `[shine-module]` 摘要，`-q` 下没有 "N passed" 行，判定看退出码与
  `FAILED`/`ERROR` 行。

前端全量必须串行：`npx vitest run --no-file-parallelism`（本机 tinypool worker 会崩，与代码无关）。

Read [the three-tier strategy](docs/testing/THREE_TIER_TEST_STRATEGY.md) for marker rules, diff selection, platform boundaries, and CI triggers. L3 CI runs all backend tests on Linux and Windows and retains the browser E2E job. A local `full` run covers the current OS only; it is not evidence of Windows, GPU, real-model, or browser acceptance. `imageio-ffmpeg` is a development-only dependency for synthetic test media, never real H3 generation.

## V1.1 professional film crew

After migrating, open **影视制片团队** and **H3 官方规范中心**. Configure each role against an existing provider profile (all roles may share one), then explicitly freeze the project rule pack. Request a style suggestion or freeze your Style Bible, run the scriptwriter, select its artifact for the director, then select the director artifact for the cinematographer. The continuity supervisor reviews both plans. A user may then apply the camera plan, which performs deterministic preflight and creates shots in the existing production system. Editor EDL proposals only use eligible current artifacts; mock/unverified sources require an explicitly labelled offline preview.

Descriptions submitted under V1.1 rules must be English; dialogue remains in its original language. Chinese style/camera descriptions are reported as blockers, never silently translated. Official source files are not redistributed: import legally acquired, fixed-revision files through the local cache controls if desired. Missing originals and real-H3 capability status remain visible. No real LLM or H3 GPU acceptance is implied by the offline suite.

## V1.3: controlled ComfyOps + multi-modal pre-production

V1.3 adds isolated instance lifecycle and read-only external backup, pinned offline wheel/node/model installation, in-process Qwen voice and direct Comfy image adapters, structured critical requirements and typed semantic review, per-subcall persistent model tasks and confirmed resource release, six API-backed preparation workspaces, an eighth controlled ComfyOps proposal role, scoped Windows probes, package/dependency plans, authenticated one-use human grants, a tested local downloader/atomic installer, workflow capabilities, candidate import/generation/QC/promotion, frozen Voice Profiles/TTS/ASR/alignment/subtitles, pre-production manifests and shared GPU leases. The cloud end-to-end path uses explicitly Fake image/voice/ComfyUI/GPU capabilities. Real model inference, Windows host integration and audiovisual quality remain local acceptance items. Historical H3 workflows and review contracts are preserved. See the [cloud implementation report](docs/V1.3_CLOUD_IMPLEMENTATION_REPORT.md) and [local checklist](docs/V1.3_LOCAL_INTEGRATION_CHECKLIST.md) for exact evidence and limitations.

- [V1.3 product and technical blueprint](docs/Shine视频工作台_V1.3_ComfyOps与全资产预制作系统建设方案.md)
- [V1.3 cloud Codex full implementation brief](docs/V1.3_云端Codex实施总提示词.md)

## Documentation
- [2026-11-14 H3 资源自整备 V2.0 工程收尾报告](docs/H3_V2_FINAL_CLOSEOUT_REPORT_20261114.md)
- [2026-11-14 T01–T24 逐项验收与场景 A–F](docs/H3_V2_T01_T24_ACCEPTANCE_20261114.md)
- [2026-10-25 本机最终收尾补充报告（含仍未关闭的产品验收）](docs/LOCAL_FINAL_CLOSEOUT_20261025.md)
- [V1.1 产品修订方案](docs/V1.1_影视专业Agent与H3官方规范中心_修订方案.md)
- [V1.1 contracts and API](docs/v1.1-contracts.md)
- [V1.1 实现与离线验收报告](docs/V1.1_实现与离线验收报告.md)
- [V1.0 项目建设方案](docs/Shine视频工作台_V1.0_项目建设方案.md)
- [AGENTS.md — 开发规范](AGENTS.md)
- [architecture.md](docs/architecture.md)
- [contracts.md](docs/contracts.md)
- [upstream-audit.md](docs/upstream-audit.md)
- [local-h3-acceptance.md](docs/local-h3-acceptance.md)
- [LOCAL_AGENT_BUILD_REPORT.md](docs/LOCAL_AGENT_BUILD_REPORT.md)
- [OFFLINE_FINAL_ACCEPTANCE_REPORT.md](docs/OFFLINE_FINAL_ACCEPTANCE_REPORT.md)

## Security
The repository must not contain `.env` values, provider keys, private assets, model weights, generated videos, local databases, or logs. Provider keys are stored outside SQLite through Windows DPAPI or a permission-restricted local file and never returned by the API. Remote semantic review requires explicit project consent. Third-party source/license audits and the GPL plugin boundary remain traceable.

## 新机部署（第一套正式支持的配置）

**支持范围**：Windows 10/11 x64 · NVIDIA ≥15.3GiB 显存（RTX 5080 16GB 级）· ≥30GiB RAM · ≥180GiB 空闲磁盘。
完整报告与边界见 [docs/NEW_MACHINE_DEPLOYMENT.md](docs/NEW_MACHINE_DEPLOYMENT.md)。

**分发包入口（发给测试用户时用）**：双击包内的 `一键安装并启动.cmd`（文件名乱码时用 `SETUP.cmd`）。
它调用 `scripts/install_once.ps1`，自动挑选剩余空间最大的非系统盘，
按固定版本装工具链与依赖、启动 API/Worker/Web，个人本机使用无需操作员密码，
并直接打开 `http://127.0.0.1:<端口>/#setup` 进入下方的新机设置向导。重复双击是安全的：已安装就只启动，
已在运行就直接开向导。`START_APP.cmd` 重开、`STOP_APP.cmd` 停止、`CHECK_ENVIRONMENT.cmd` 只读体检。
分发包由 `scripts/build_test_package.ps1 -OutDir <目录> -Verify` 从某个已提交的树重建，
产出 zip + SHA-256 + 逐文件清单，不包含模型、数据库、密钥、证据与虚拟环境。

**唯一推荐入口（在仓库里直接装，系统自带 PowerShell 即可，无需预装任何工具）**：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
```

它按固定版本+SHA-256 安装缺失的 uv / Node 20 / PowerShell 7 / FFmpeg（用户级，不改系统），
之后 `./scripts/start_shine.ps1 -Install` 照常启动。然后打开 `http://127.0.0.1:5173` 的
**新机设置**面板：点击「检测本机环境」，检查目录与空间，再确认「下载缺项并自动配置」。
系统会依次下载校验、准备隔离实例、登记工作流、生成配置、验证服务并激活；详细维护入口在高级详情中。
检测本身不下载、不生成视频。基础工具缺失时重新运行一键安装入口补齐；硬件不足需先处理。
素材只需上传后点击「确认使用」，不再手填密码或核验依据；角色名称和标签按需填写。
本机免密仍保留来源与跨站检查、版本绑定的单次授权、文件校验与不确定状态对账。
流程、测试和验收边界见 [个人部署简化说明](docs/PERSONAL_LOCAL_SIMPLIFICATION_20261101.md)。

**自动安装内容**：Shine 自身依赖（uv sync/npm ci）、隔离 ComfyUI 实例（固定 commit b0b74356）、
154 个哈希锁定的 Windows 发行包、5 个节点包、H3 Ref2VA INT8 模型栈（UNet/文本编码器/双 VAE/LoRA/PDD），
以及本地 VLM/ASR 审片模型（Qwen3-VL-8B-FP8 / Qwen3-ASR-0.6B）。清单明细见
`config/deployment/h3-ref2va-windows-x64.json`（14 组件；完整目录 60.8GB，默认生产组件 48.3GB，可选审片组件另计 12.5GB）。

**必须的人工作业**：每张安装/实例计划的一次性批准；LLM provider 凭据录入（DPAPI/0600 本机存储）；
主资产上传与人工晋升；音色/风格冻结；审片 needs_review 的人工裁决与异常对账。
系统不代替用户做资产批准、风格冻结或最终艺术判断。

**恢复/卸载**：所有部署物都在 `SHINE_DATA_DIR` 下（`comfyops/isolated-packages`、`comfyops/instances`、`setup/`）；
删除这些目录 + `backend/.venv` + `frontend/node_modules` + `%LOCALAPPDATA%\Shine` 即恢复原状，
已有外部 ComfyUI 实例从不被触碰（既有保护语义不变）。

**真实验证范围**：本轮为 IMPLEMENTED / TESTED_OFFLINE（含真实小文件下载算法验证与 37MB 归档实测哈希）。
真实全量下载（60.8GB）、干净 Windows 安装、真实 ComfyUI 启动与真实 H3 推理均为 NOT_RUN，需用户授权后执行。
