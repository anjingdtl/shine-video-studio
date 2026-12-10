# Shine MV Studio V1.0 独立音乐驱动流水线建设与真机验收报告

- **验收日期**：2026-12-09 ～ 2026-12-10
- **基线提交（HEAD）**：`dcaa67668a5b07b29ac849cfeaac6c299ae45485`（本地 `main` 工作树直接建设，未新建 worktree，未回退历史提交，未推送远端）
- **建设方案依据**：`docs/plan_20261209_shine_mv_studio_v1.md`、`AGENTS.md`
- **真机环境**：Windows 11 x64 · NVIDIA GeForce RTX 5080 (16,303 MiB VRAM) · FFmpeg 8.1-full_build · ComfyUI `v0.42.1` (`63be2f9b8`) & 受管 `relay-core` (`2f8943324e1eae89a5ee6c7db93602299246b5f1`) · MiniMax-H3 Ref2VA INT8 (`h3-ref2va-int8-convrot` + `pdd8`)
- **本机证据目录**（仅本机保留，不入库）：`F:\ShineTest\acceptance\20261209-mv-studio-v1\evidence\`（25 个文件，77.52 MB）
- **日常环境隔离校验**：
  - 仓库根 `.env` 基线与收尾 SHA-256 一致：`931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`
  - 日常数据目录 `D:\Shine\data` 全程只读引用其受管运行配方，未写入或修改任何日常作品数据
  - 验收结束端口监听核对（`8000/5173/8790/8018/5188/8798/8188/8208`）：0 个残留监听进程，0 个残留活动 GPU 租约

---

## 1. 结论总览（严格区分三类验收边界）

| 验收维度 | 状态 | 说明 |
| --- | --- | --- |
| **软件合同与全量回归** | **PASS** | M1/M2 MV 专项 18/18、项目删除 45/45、后端全量 8 分片回归 **381 文件 / 4,759 用例全绿（0 失败）**、前端 `tsc` + `vitest` **116 文件 / 611 用例全绿** + `vite build` 成功、`ruff` 0 告警、Copilot 路由契约与前端审计码表双向一致、Alembic `f180f0010010 -> f180f0010011` 升降级可逆通过 |
| **真实 H3 RTX 5080 能力验证** | **OBSERVED（主链路已实证）** | 已在 RTX 5080 真机完成 `GPU-01`（6s 单段演唱）、`GPU-02`（31.15s 四段含尾帧接续 + 舞蹈双参考 + 单段重拍 + 候选切换 + 无损 FLAC 流复制交付）、`GPU-03 + UI-01`（14.39s 完整短曲真实浏览器 Web 端到端全流程 + 无损 FLAC / 320k AAC 交付）；所有真机交付均通过帧数精确核验、尾差 `< 1 帧`、母带 SHA-256 不变及解码 PCM 逐样本一致核验 |
| **用户艺术与主观口型验收** | **PENDING_USER_ACCEPTANCE** | 缩略图接触表已核验人物身份稳定与自然口型/动作变化，但最终声画主观艺术品质与口型微同步满意度需由用户亲自审片确认 |

---

## 2. 实际完成的功能与修改模块清单

### 2.1 后端新增模块（`backend/shine/mv/` 与迁移）

| 阶段 | 文件路径 | 核心职责 |
| --- | --- | --- |
| M1 | `backend/shine/mv/__init__.py` | MV 域包入口 |
| M1 | `backend/shine/mv/timeline.py` | 精确整数半入采样→帧坐标映射、向上取整总帧数、有理数 FPS、H3 `17k+5` 帧格唯一裁决（`align_h3_frames` / `plan_mv_render_window`）、FFprobe 音频母带探测（`probe_music_master`）、32kHz 驱动音轨切片（`slice_driving_audio`）、视频解码帧数核验与严格 `-an` 裁剪去音（`trim_and_strip_h3_video`） |
| M1 | `backend/shine/mv/driver.py` | MV 原生制片驱动（`MVNativeDriver`、`MVSegmentRenderSpec`、`prepare_mv_submission`），负责上传参考图/视频与驱动 WAV、编译冻结图、提交 ComfyUI 并强制去音裁帧 |
| M1 | `backend/shine/mv/managed_renderer.py` | 复用 Shine 统一底座的受管 ComfyUI 生命周期（`managed_mv_comfyui`、`reconcile_mv_renderer`），支持 `Local\ShineMVHandoff-*` Job Object 与状态文件追踪 |
| M2 | `backend/shine/mv/models.py` | 单库 SQLite 9 张 MV 业务表（`mv_projects`、`mv_music_masters`、`mv_music_analyses`、`mv_timeline_revisions`、`mv_segments`、`mv_production_runs`、`mv_render_jobs`、`mv_job_attempts`、`mv_deliveries`），全部外键 `ON DELETE CASCADE` 挂载 `projects.id` |
| M2 | `backend/alembic/versions/f180f0010011_mv_studio_v1.py` | 增量可逆 Alembic 迁移（`down_revision = "f180f0010010"`） |
| M2 | `backend/shine/mv/analysis.py` | 本地 FFmpeg 波形峰值、RMS 能量曲线、能量低谷候选切点、节拍/BPM 估算与 LRC 歌词解析（全离线参考信号，不外传音频） |
| M2 | `backend/shine/mv/delivery.py` | 纯视频严格帧数拼接（`concat_mv_video_segments`）与三档原母带封装（`mux_mv_with_master`：`stream_copy` / `lossless_master` / `high_quality_aac`），内置母带 SHA-256 防篡改校验与 s32le 解码 PCM 逐样本比对 |
| M2 | `backend/shine/mv/service.py` | MV 领域唯一业务服务（项目建档、母带版本化、参考上传/素材中心复用、乐观锁时间轴保存、AI 排片提案与锁定保护、生产批次冻结与切片、运行控制、候选采纳与连续性选择性失效、成片交付） |
| M2 | `backend/shine/mv/worker.py` | 接入唯一常驻 Worker 的 MV 执行器（`recover_mv_interrupted_runs`、`run_mv_production_once`），支持崩溃恢复（`UNKNOWN` 绝不盲重提）、逐段串行渲染与尾帧/视频上下文接续 |
| M2 | `backend/shine/mv/api.py` | FastAPI `/api/v1/mv/...` 路由（共 16 个端点，含 Range 音频/视频流接口） |
| M1/M2 | `backend/tests/test_mv_m1_driver.py`、`backend/tests/test_mv_m2_pipeline.py` | 18 项 MV 专项单元、集成与真实 FFmpeg 媒体测试（覆盖 UT-01~03、IT-01~03、MEDIA-01、Alembic 升降级与删除/锁释放） |

### 2.2 后端共享底座最小化合拢修改

| 文件路径 | 改动摘要（保持七阶/四阶默认行为零变更） |
| --- | --- |
| `backend/shine/comfy/graph_compiler.py` | 新增 `compile_mv_ref2va_workflow`（`MV_WORKFLOW_DEFINITION = "shine.mv.ref2va.v1"`），未改动七阶/四阶既有编译器 |
| `backend/shine/h3/compiler.py` | 新增 `H3PromptCompiler.compile_mv`（`shine-h3-mv-compiler/1.0.0`），面向演唱/舞蹈/叙事/空镜模式，未改动短剧既有编译器版本 |
| `backend/shine/platform_gpu.py` | 抽离共享 `_acquire_line_gpu_lease`，新增 `mv:` 线识别及 `acquire_mv_gpu_lease` / `heartbeat_mv_gpu_lease` / `release_mv_gpu_lease` |
| `backend/shine/comfyops/isolated_stage.py`、`owned_process.py` | Job Object 命名正则扩展支持 `Local\ShineMVHandoff-<hex32>` |
| `backend/shine/comfyops/renderer_release.py` | 显式停止/退出入口接入 `reconcile_mv_renderer`，统一覆盖三条生产线的受管渲染器 |
| `backend/shine/platform_projects.py` | 注册第三条线 `WORKFLOW_MV = "mv"` 与 `POST /api/v1/platform/mv-projects` |
| `backend/shine/main.py` | 挂载 `mv_router`、导入 `shine.mv.models`、扩展 `_cross_line_project_guard` 阻止七阶接口误操作 MV 项目 |
| `backend/shine/worker.py` | 在 `_run_configured_once` 接入 `recover_mv_interrupted_runs` 与 `run_mv_production_once` |
| `backend/shine/project_deletion.py` | `_project_leases`、`project_locks`、`_release_project_locks_in_session` 与 `_named_dirs` 纳入 MV 运行、任务、租约及 `mv/<project_id>` 目录 |
| `backend/shine/media/output_layout.py` | `_referenced_paths` 纳入 MV 母带、候选与成片路径 |
| `backend/alembic/env.py` | 导入 `shine.mv.models` 纳入元数据 |
| `backend/shine/support/generated/copilot_contracts.json`、`knowledge_manifest.json` | 同步重新生成 Copilot 路由契约快照 |
| `backend/tests/test_alembic.py`、`test_global_workflow_name_migration.py`、`test_migrations_windows.py` | 同步 `HEAD_REVISION = "f180f0010011"` |

### 2.3 前端新增与合拢修改（M3）

| 文件路径 | 改动摘要 |
| --- | --- |
| `frontend/src/mv/api.ts` | 完整 MV API 客户端与 TypeScript 类型定义 |
| `frontend/src/mv/mv.css` | 独立 MV 四阶段工作台样式（波形时间轴、段编辑、候选矩阵、同步预览与交付卡） |
| `frontend/src/mv/MVStudioApp.tsx` | 独立四阶段 Web UI：`① 音乐与创意`、`② 音乐导演与排片`（波形可视化 + 手动切点拆合并 + AI 排片保护锁定段 + 素材中心跨项目选用）、`③ MV 独立制片`（全曲/单段重拍 + 实时进度 + 多候选切换）、`④ 成片与交付`（原始母带主时钟静音视频同步预览 + 三档封装交付） |
| `frontend/src/test/mvStudio.test.tsx` | 前端 MV 专项组件与路由单测 |
| `frontend/src/api.ts`、`useStudio.ts`、`App.tsx`、`components/ProjectPortfolio.tsx` | 接入 `WorkflowKind = 'director7' | 'manual4' | 'mv'`、作品库三条线创建菜单与 MV 概览统计、`#mv/<stage>` 独立路由挂载（MV 跳过七阶轮询） |
| `frontend/src/auditEventCodes.json`、`constants.ts` | 注册 9 个 `MV_*` 审计事件码及 MV 实体中文标签 |
| `README.md`、`docs/upstream-audit.md` | 同步第三生产线介绍与原生 Audio Lock 源码/许可核实记录 |

---

## 3. 最终采用的 MV 工作流与原生 Audio Lock 实现方式

### 3.1 核心拓扑与零 GPL 许可核实

经直接核查本机 ComfyUI `v0.42.1`（`63be2f9b8`）与受管 `relay-core`（`2f8943324e1eae89a5ee6c7db93602299246b5f1`）源码（`comfy_extras/nodes_minimax_h3.py`、`nodes_lt.py`、`nodes_audio.py`、`nodes_video.py`、`nodes_mask.py`、`comfy/ldm/minimax/model.py`），MiniMax-H3 在原生核心节点中已完整支持 **Audio Latent Mask Lock（`audio_denoise_mask = 0`）**，无需复制任何第三方 GPL 代码或引入新自定义节点包：

1. **驱动音频潜变量锁定（`audio_lock_mode = "latent_mask"`，默认主路径）**：
   - `VHS_LoadAudioUpload`（复用既有 VideoHelperSuite 节点，读取每段精确切片的 32kHz 立体声 WAV）
   - → `VAEEncodeAudio`（使用 H3 音频 VAE 编码为音频 latent）
   - → `SolidMask(value=0.0, width=64, height=2)` + `SetLatentNoiseMask`（对整段音频潜变量施加全 0 去噪掩码）
   - → `LTXVConcatAVLatent(video_latent=h3_av_latent, audio_latent=masked_audio_latent)`
   - → `SamplerCustomAdvanced`：`MiniMaxH3Model._forward` 将掩码为 0 的音频潜变量时间步强制钳制为干净态 `1.0`，并在每步通过 `scale_latent_inpaint` 保持原曲潜变量，零额外注意力 token 开销，100% 兼容 `pdd8` 加速。
2. **可选备选档位**：
   - `add_guide`：调用同源内置 `MiniMaxH3AddGuide` 作为音频条件引导（已通过图编译单测，尚未做真机 AB 对比）。
   - `none`：空镜/非演唱段不挂载驱动音频，走标准 Ref2VA 视频生成。
3. **源头杜绝 H3 音轨进入成片**：
   - 输出段经 `LTXVSeparateAVLatent` → `VAEDecode` → `CreateVideo`（显式省略可选 `audio` 槽，不调用 `VAEDecodeAudio`）→ `SaveVideo`，H3 原始产物即 0 条音轨。
   - Worker 落盘候选前再经 `trim_and_strip_h3_video`（`-an` + 精确帧数裁剪 + FFprobe 零音轨断言）双重把关。

---

## 4. 「一套事实、一个裁决、一个执行者」落实情况

| 域 | 唯一权威事实 | 唯一裁决口 | 唯一执行者 |
| --- | --- | --- | --- |
| **项目与台账** | `shine.db`（`projects` + `project_workflows` + 9 张 `mv_*` 表） | `require_mv_project` + `_cross_line_project_guard` | `shine/mv/service.py` |
| **音乐母带与时间轴** | `mv_music_masters`（不可变原字节 + SHA-256）+ `mv_timeline_revisions`（乐观锁递增） | `shine/mv/timeline.py`（采样→帧映射 & `17k+5` 帧格规划） | `import_music_master` / `save_timeline_segments` |
| **提示词与工作流图** | 冻结落库的 `prompt_sha256` & `prompt_graph_sha256` | `H3PromptCompiler.compile_mv` + `compile_mv_ref2va_workflow`（纯文本 T2VA 具名拒绝 `PROJECT_REQUIRES_REF2VA`） | `start_mv_production_run`（建任务时冻结） |
| **GPU 独占与 ComfyUI** | 全局唯一 `resource_leases` 表 + 基础配置受管配方 | `ResourceScheduler.admit`（跨七阶/四阶/MV 严格互斥） | `managed_mv_comfyui` / `reconcile_mv_renderer` |
| **任务执行与恢复** | `mv_production_runs` + `mv_render_jobs` + `mv_job_attempts` | `recover_mv_interrupted_runs`（`UNKNOWN` 永不盲重提） | 唯一常驻 `shine/worker.py` → `run_mv_production_once` |
| **交付与母带保护** | `mv_deliveries`（含 `selection_snapshot`、`pcm_verified`、`master_sha256_before/after`） | `concat_mv_video_segments` + `mux_mv_with_master` | `assemble_mv_delivery` |
| **防叠床架屋** | 离开基础配置不再埋小样门票或二次审核门；一般保存/分析/排产无重复确认弹窗 | 复用基础配置就绪事实 | — |

---

## 5. 自动化测试与全量 8 分片回归证据

| 测试项 | 命令 / 范围 | 结果 | 证据 / 耗时 |
| --- | --- | --- | --- |
| **M1/M2 MV 专项后端测试** | `pytest backend/tests/test_mv_m1_driver.py backend/tests/test_mv_m2_pipeline.py -q` | **18 / 18 PASS** | 8.2s（UT-01~03、IT-01~03、MEDIA-01、Alembic 升降级、锁释放与删除清理） |
| **项目删除与跨线隔离回归** | `pytest backend/tests/test_project_deletion.py backend/tests/manual4/test_p1_platform_routing_and_isolation.py -q` | **50 / 50 PASS** | 确认七阶、四阶与 MV 三线互不串扰 |
| **后端代码规范与契约检查** | `ruff check backend/shine backend/tests` + `generate_shine_copilot_contracts.py --check` + `generate_copilot_knowledge.py --check` + `test_audit_event_codes.py` | **ALL PASS** | 0 告警；`actions=40 knowledge=22 discovered=496`；前端审计码表与后端 100% 同步 |
| **前端类型检查、全量单测与构建** | `npx tsc --noEmit` + `npx vitest run --no-file-parallelism` + `npm run build` | **116 文件 / 611 用例 PASS** | 构建 `dist/assets/index-*.js` 1.66s–1.82s，0 类型错误 |
| **后端全量 8 分片回归（终验）** | `$env:CODEBUDDY_SAFE_DELETE_ENABLED='0'; .\run_backend_shards.ps1 -WorkRoot F:\ShineTest -Shards 8 -KeepRuns 5` | **8 / 8 分片 CLEAN（exit 0）** | **381 文件 / 4,759 用例**，`shards_with_failure_markers=0`，总耗时 862.5s；日志归档于 `F:\ShineTest\shards-20261210-010256-764\chunk-0..7.log` |

> 注：全量回归首轮曾检出 3 处旧迁移测试写死 `HEAD_REVISION = "f180f0010010"` 与 `test_audit_event_codes.py` 缺少 9 个 `MV_*` 前端审计码；均已按规范同步修复并完成干净版 8 分片全绿复验。

---

## 6. RTX 5080 真机样片、生产耗时、音画同步与母带完整性证据

所有真机证据均保存在 `F:\ShineTest\acceptance\20261209-mv-studio-v1\evidence\`（共 25 个文件，77.52 MB）：

### 6.1 `GPU-01`（M1 单段真实演唱 + 口型/动作控制）

- **配置**：`1344×768 @ 24fps` · `h3-ref2va-int8-convrot` + `pdd8` · `audio_lock_mode="latent_mask"`
- **原母带**：`天雷滚滚我好怕怕.wav` 前 6.000s（44.1kHz 立体声 WAV，SHA-256 `c0b5ea4689f0...`）
- **真机回执**（`m1_gpu01_receipt.json`）：
  - `prompt_id`：`f9131a0f-9fc0-4602-9a48-4fd35993ae22`；`prompt_graph_sha256`：`6afc3f29bf2f`
  - 原始输出：**158 帧**（`17×9+5`）、**0 条音轨**；裁切候选：**精确 144 帧（6.000s）**、**0 条音轨**，SHA-256 `417c6ab45f81...`
  - 含受管 ComfyUI 启动总耗时：**329.0s**；退出后 GPU 租约 `cf122526` 已核验 `RELEASED`
  - 视觉核验（`m1_gpu01_contact_sheet.png`）：歌手身份一致，演唱口型张合与情绪、抬手动作及缓慢推镜连贯自然

### 6.2 `GPU-02`（M2 31.15s 四段多模式 + 尾帧接续 + 单段重拍 + 无损 FLAC 流复制交付）

- **原母带**：`m2_test_song_31s_master.flac`（48kHz / 2ch / 16-bit FLAC，`1,495,094` 样本，31.1478s，SHA-256 `f48ff87f5937b3430950e7fca336fff81595dc3dac705822878f6644966c8189`）
  - **音源构成说明（2026-12-10 复核补充）**：该 31.15s 测试母带由本机三段素材拼接而成——0.00–14.39s 为中文歌曲 `天雷滚滚我好怕怕.wav`，14.39–26.64s 为 `song01_沉稳成年男性.wav`（实际内容为**葡萄牙语男声口播**），26.64–31.15s 为 `song02_御姐成年女性.wav`（实际内容为**英语女声叹息对白**）。成片后半段听到的外语呢喃系原输入测试母带本身内容被无损直出所致，并非 H3 生成音轨泄漏（MKV 仅含 1 条 FLAC 音轨，与母带解码 PCM 逐样本一致）。
- **真机回执**（`m2_gpu02_receipt.json`）：

| 片段 | 模式 & 接续 | 目标帧数 | 实测帧数 | Seed | ComfyUI `prompt_id` | 耗时 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `seg-01` (0.00–7.50s) | `singing` / `independent` | 180 | 180 | `20261201` | `4ea1d2e9-85d8-4059-90fb-f22e9336572b` | 388.92s | 含冷启动 |
| `seg-02` (7.50–14.39s) | `singing` / **`last_frame`** | 165 | 165 | `20261202` | `d70cb0dd-9e26-4cdc-a02a-52c65b14cb8c` | 329.69s | 复用 `seg-01` 尾帧，无重启 |
| `seg-03` (14.39–23.00s) | `dance` / 双参考（歌手+场景） | 207 | 207 | `20261203` | `9133c9af-e2f1-45a2-b7a5-4745d7e3b42e` | 371.25s | 切至绑定古建筑夜景舞台 |
| `seg-04` 初版 (23.00–31.15s) | `singing` / `independent` | 196 | 196 | `20261204` | `45ca95ed-b4da-46f1-8d6e-0efdad08aa33` | 314.86s | 保留历史候选不覆盖 |
| `seg-04` **单段重拍** | `singing` / `independent` | 196 | 196 | `20269999` | `8797fa28-0a12-4392-bb15-4b61eef1e1bf` | 326.86s | 显式采纳替换，未触动 1–3 段 |

- **双档最终交付核验**：
  - **`v1 · stream_copy`**（`m2_gpu02_31s_mv_stream_copy_lossless.mkv`，18.28 MB，SHA-256 `c7ea76857fec...`）：
    - `audio_stream_copied = true`（FLAC 原流直接复制进 MKV），`audio_sample_rate = 48000`，`audio_channels = 2`
    - `measured_video_frames = 748 / 748`，成片与母带时长尾差 **`0.018875s`**（< 0.5 帧）
    - `master_sha256_before == master_sha256_after == f48ff87f5937...`
    - `pcm_verified = true`：`source_pcm_sha256 == output_pcm_sha256 == 722f28f11bcde254a498558ec1732e7875ba76fab69580a2d1ea67da3fb573e4`（11,960,752 字节逐样本一致）
  - **`v2 · high_quality_aac`**（`m2_gpu02_31s_mv_hq_aac.mp4`，17.83 MB，SHA-256 `52d4110be181...`）：
    - `mp4 / h264 + aac (320k)`，精确 748 帧，显式标记 `is_lossy_delivery = true`
  - 视觉核验（`m2_gpu02_31s_contact_sheet.png`）：4 段人物身份一致，`seg-01 → seg-02` 尾帧接续光影与构图自然顺承，`seg-03` 场景参考切换清晰，`seg-04` 情绪特写张力完整。

### 6.3 `GPU-03 + UI-01`（M3 实时浏览器全曲端到端：14.39s 完整短曲 + 同步预览 + 双档交付）

- **执行路径**：在隔离实机栈（API `8018` / Web `5188` / 常驻 Worker `comfyui` 模式）通过真实浏览器全手工点击完成：
  1. 作品库确认三条生产线并新建 `天雷滚滚完整短曲MV`（`7822d4de-aefe-457f-b3ac-1725844d65a8`）→ `mv_ui_01_portfolio.png`
  2. 阶段 ① 上传 14.39s 完整原声短曲 `tianlei_14s.wav`（44.1kHz / 2ch / 634,592 samples / BPM ≈ 100）与歌手参考图 `hejianfei_v2.png`，保存创意 → `mv_ui_02_stage1_music.png`
  3. 阶段 ② 校验波形与 2 段划分，双段绑定参考并保存时间轴 `v2`（总 346 帧，尾差 26.8 ms）→ `mv_ui_03_stage2_arrange.png`
  4. 阶段 ③ 点击「全曲一键开拍」，常驻 Worker (`worker-766287a6a41d`) 认领并串行完成两段真实生成 → `mv_ui_04_stage3_running.png`、`mv_ui_05_stage3_completed.png`：
     - `seg-01`：185 帧（生成 192 帧裁切），`prompt_id = 396e5a15-2f20-4e49-8b19-eda14ff19cef`，耗时 **332.2s**
     - `seg-02`：161 帧（生成 175 帧裁切），`prompt_id = e70ec011-3c7d-4959-9013-19e0e22a4f17`，耗时 **291.25s**
     - 完成后唯一 GPU 租约 `6d476392` 状态转为 `RELEASED`
  5. 阶段 ④ 验证原母带主时钟静音视频同步播放（`00:09.14 / 00:14.39` 正常推进），通过 UI 导出双档成片 → `mv_ui_06_stage4_delivery.png`：
     - `v1 · lossless_master`（`m3_gpu03_tianlei_14s_v1_lossless_master.mkv`，10.36 MB）：`matroska / h264 + flac` 44.1kHz/2ch，精确 **346 / 346 帧**，尾差 **26.825 ms**，`exact_pcm_match = true`（5,076,736 字节 PCM SHA-256 `961c642e28b2...` 完全一致）
     - `v2 · high_quality_aac`（`m3_gpu03_tianlei_14s_v2_high_quality_aac.mp4`，9.83 MB）：精确 346 / 346 帧，尾差 26.825 ms
  6. 返回作品库验证 `MV 音乐驱动 · 素材 2/2 项 · 分镜 2 镜 · 产出物 2 个成片 · 全部完成` → `mv_ui_07_portfolio_after.png`
  7. 全程 **0 条浏览器控制台报错**、**0 条 HTTP 4xx/5xx API 报错**；8 帧接触表 `m3_gpu03_14s_contact_sheet.png` 已核验。

### 6.4 `GPU-04`（2026-12-10 修订：单段 4–10s 上限 + 七阶同源 `internal_cut` 镜内切接续真机验证）

按用户要求收紧个人显卡单段上限至 `4.0–10.0s`（默认 `8.0s`，H3 渲染上限 `260` 帧），并将第 2..N 段默认切镜模式由物理独立切镜升级为七阶同源的 **`internal_cut`（0.50s 尾帧预热 + 镜内硬切 + `seam.py` Rule C 实测切点检出）**：

- **原母带**：纯中文歌曲 `天雷滚滚我好怕怕.wav`（14.39s，44.1kHz / 2ch / 16-bit），默认 `max_segment_s = 8.0s` 自动均衡切出 2 段：`seg-01`（185 帧 / `independent`）→ `seg-02`（161 帧 / **`internal_cut`**，含 12 帧 pre-roll 渲染 175 帧，驱动音频自动提前 0.500s 切片以保持 0ms 口型对齐）。
- **真机实测与 `seam.py` Rule C 遥测**（`m4_gpu04_receipt.json`）：
  - `seg-02` `preroll_status = "trimmed_at_detected_cut"`，实测硬切点 **`detected_cut_frame = 10`（`0.417s`，偏差 `-0.083s`）**，**`cut_confidence = 1.0`**，`boundary_mae_raw = 5.02` → `boundary_mae_trimmed = 41.48`。
  - 因硬切已在第 10 帧（≤ 计划预热 12 帧）完成，最终保留 `effective_trim_start_frame = 12`，兼得 **0 预热残留** 与 **0.000ms 口型漂移**。
- **交付与视觉核验**：
  - `m4_gpu04_internal_cut_14s_lossless.mkv`（无损 FLAC-in-MKV）与 `m4_gpu04_internal_cut_14s_aac.mp4` 均为精确 **346 / 346 帧**，`pcm_verified = true`，尾差 **26.825 ms**。
  - 边界逐帧对比图 `m4_gpu04_seam_boundary_sheet.png` 与全片接触表 `m4_gpu04_internal_cut_contact_sheet.png` 清晰呈现跨镜一致的金属舞台桁架、水平金色灯带、暖金逆光、蓝调天际线与人物服化道，从正中推镜平滑硬切至四分之三侧机位。
  - 真机实测并顺手根治了 2 处新代码字段名缺陷（`driver.py` 误用 `seam.mae_raw` 修正为 `seam.boundary_mae_raw`；`worker.py` 误写不存在的 `MVJobAttempt.model_identity_json` 修正为写入 `j.trim_start_frame` + 结构化日志），并已补齐真实 FFmpeg 单元测试（MV 后端 20/20 全绿、`ruff` 0 告警、七阶 `test_7stage_internal_cut_m1/m2/m3` 全绿、Copilot 契约同步、前端构建通过）。

---

## 7. 工作区清理记录

- 隔离实机栈已通过 `.\scripts\stop_shine.ps1 -DataDir F:\ShineTest\acceptance\20261209-mv-studio-v1\data-web` 全部干净停止。
- 已执行 `python scripts/clean_test_workspace.py --work-root F:\ShineTest --apply --prune-links` 并清理本轮临时数据目录（`data`、`data-m2`、`data-web`、`manual/20261209-mv-studio`、`tmp/*`），共回收 **6,145.2 MiB**（0 错误）。
- 本轮验收目录 `F:\ShineTest\acceptance\20261209-mv-studio-v1` 最终仅保留 `evidence/`（25 个文件，**77.52 MB**）与 `env.baseline.bak`；最新全绿 8 分片日志保留在 `F:\ShineTest\shards-20261210-010256-764\`。

---

## 8. 尚未实现或仍需后续优化的能力（如实记录）

1. **可选 Audio Lock 备选档位与视频上下文接续真机对比（`not_verified`）**：`audio_lock_mode = "add_guide"` 与 `continuity_mode = "video_context"` 已完成图编译、驱动与离线单测，但本轮真机验收仅实测了默认主路径 `latent_mask` 与 `last_frame` 接续，尚未开展二者的真机对比实拍。
2. **RelayVSR X2 MV 同步超分执行接线（`deferred`）**：交付入口 `assemble_mv_delivery(..., upscale_enabled=...)` 已预留视频纯流先超分再母带封装的兼容钩子并如实记录 `upscale.applied=false`，但尚未把异步 RelayVSR GPU 队列直接串联进 MV 交付前阶段（避免在 HTTP 请求内阻塞或与母带封装争抢租约）；后续可按异步任务模式接入。
3. **3–5 分钟完整长歌、多角色对唱与 LLM 导演深度编舞（`not_verified`）**：本轮真机实测覆盖 6s 单段、14.39s 完整短曲与 31.15s 四段长序列，已验证长歌分段与跨段稳定性；3–5 分钟整曲长时批产、多角色分镜声部切换、远程 LLM 自动排片与离线精细节拍检测（如 librosa/madmom 级节拍网格）暂未在 V1.0 内做实机长跑验证。
4. **用户艺术验收（`pending_user_acceptance`）**：口型微节奏、情绪表演质感与成片听感需待用户本地播放 `evidence/` 下真实成片后作出最终评判。
