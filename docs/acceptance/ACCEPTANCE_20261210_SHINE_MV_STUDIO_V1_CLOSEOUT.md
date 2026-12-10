# Shine MV Studio V1.0 收尾修复与最终验收报告

- **验收日期**：2026-12-10
- **基线提交**：`8f75acd8c9c2f07ffb1825cce6a763ebdce98d2b`（本机 `main`，与远端验收基准一致；原地建设，未新建 worktree，未回退任何已有建设成果）
- **依据**：`docs/plan_20261209_shine_mv_studio_v1.md`、`docs/acceptance/ACCEPTANCE_20261209_SHINE_MV_STUDIO_V1.md`、`AGENTS.md`
- **真机环境**：Windows 11 x64 · NVIDIA GeForce RTX 5080 (16,303 MiB VRAM) · FFmpeg 8.1 · 本机现有 MiniMax-H3 Ref2VA INT8 + PDD8 工作流
- **本机证据目录**（仅本机保留，不入库）：`F:\ShineTest\acceptance\20261210-mv-closeout\evidence\`
- **日常环境隔离校验**：仓库根 `.env` 开工基线 SHA-256 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`；日常数据目录全程未打开、未读写。

---

## 1. 结论总览（严格区分三类验收边界）

| 验收维度 | 状态 | 说明 |
| --- | --- | --- |
| **软件合同与全量回归** | **PASS** | 后端 8 分片全绿（386 文件 / 941.2s / exit 0）；专项 77/77；前端全量通过、`tsc`/构建 exit 0；Ruff、Copilot 契约与知识 `--check`、Alembic 全链升级全部通过。 |
| **真实 H3 RTX 5080 能力验证** | **OBSERVED（最终代码真机实证）** | 隔离栈真机跑通 4 段 14.39s 短曲（首段独立、后三段 `internal_cut` 接续）：四镜真实 H3 渲染全部 PASSED，镜内切点证据、GPU 等待与死租约自动对账、无损/有损双档交付、母带权威哈希与事实变更的具名拒绝、局部重拍与历史版本显式采纳均在真机成立（§5）。`RENDER_VERIFIED` 事实字段仍为 false（未回写）。 |
| **用户艺术与主观口型验收** | **FAILED_USER_REVIEW（四轮）→ 未解决** | 第一轮：4 段切被判「剪辑非常混乱、完全没有衔接上」；第二轮：60s `last_frame` 切被判「镜间 0.5s 卡顿、逐段变暗、前奏无人声却动嘴」三项，均复核成立；第三轮：只给视频上下文的接续被判「第二段首帧与第一段没有衔接」，复核成立并改为组合接续 `tail_context`；**第四轮：用户实看判定「逐镜亮度变暗与画质劣化依旧严重，到最后一镜已完全模糊」，怀疑是复用上一镜尾帧导致的代际劣化，要求重新评估接续策略。** 本轮修复与真机数据见 §5.7、§5.9、§5.10；其中我先前「衔接良好」的结论只覆盖段界差异与前 24 帧亮度，**没有任何清晰度指标，不足以支持画质结论**（§5.10 更正）。 |

---

## 2. 五个问题：根因、修复与唯一归属

每个问题都按同一方式收敛：先找到这件事的唯一事实、裁决与执行者，把分裂的链路并回那一处；没有新增平行的检查链路、状态同步机制、小门禁或操作入口。

### 2.1 P1-01 镜内 CUT 的音画偏移

- **现象**：`internal_cut` 段落实测硬切点晚于计划预热点时，成片出现约 250 ms 的音画偏移。
- **根因**：`mv/driver.py::_resolve_internal_cut_trim` 在检出「切点晚于计划」后把裁剪起点后移到实测切点。七阶可以这样做，是因为七阶的入点与音频同裁；MV 的母带独立于视频裁剪——驱动音频是按冻结的 `trim_start_frame` 切片的（片段首个母带采样精确落在该帧），只移动视频起点等于让画面相对母带整体滑动。
- **修复**：裁剪起点恒等于冻结请求里的 `trim_start_frame`。实测切点保留为**非阻断的审片证据**（`mv_render_jobs.seam_analysis_json`：检出帧、残余预热帧数、中文审片提示），进入工作台总览、交付证据与前端提示；不再改动裁剪，也不做变速、补帧或母带位移。
- **唯一归属**：
  - 事实：冻结请求的 `trim_start_frame` / `trim_frame_count`（`plan_mv_render_window` 建任务时裁决一次并落库）
  - 裁决：时间轴窗口规划（建任务时）；`_resolve_internal_cut_trim` 只测量、不裁决
  - 执行者：`MVNativeDriver.execute` 的裁剪落盘
- **专项测试**：`backend/tests/test_mv_closeout_p101_av_sync.py`（7 项，真实 FFmpeg 解码帧）
  - 切点早于 / 等于 / 晚于计划点（7 / 12 / 20 帧）三种情形，裁剪起点恒为第 12 帧；
  - 无切点与叠化两种无法识别的情形，映射不变并给出审片提示；
  - 经真实驱动链路验证裁剪从原始第 12 帧开始；驱动音频起点落在 16000 样本（= 第 12 帧），误差 ≤ 160 样本。
- **红绿验证**：把判定退回旧逻辑后，「切点晚于计划」两例以 `assert 18 == 12` 失败（即 250 ms 偏移被重新引入），证明测试有鉴别力。

### 2.2 P1-02 候选有效性裁决

- **现象**：制片事实（提示词、参考素材、表演模式、音频驱动方式、种子、项目设置）变更后，旧候选与「帧数碰巧相同」的候选无法被区分；下游接续候选在上游被替换后仍可被采用。
- **根因**：有效性判定分散在多处，且只比较帧数，没有把「候选还能不能放在这段音乐上」和「候选是不是按当前制片事实生成的」分开。
- **修复**：新增唯一裁决器 `mv/service.py::_CandidateScope.verdict`，一次回答四件事：

  | 结论 | 含义 | 可选用 | 可交付 |
  | --- | --- | --- | --- |
  | `current` | 按当前制片事实生成，且位置与接续都成立 | 是 | 是 |
  | `superseded` | 仍落在同一段音乐上，但制片事实已变（或从未冻结）——历史艺术版本 | 是（须用户明确采纳） | 否 |
  | `invalid` | 母带 / 音乐区间 / 帧区间不一致，或接续的上游已不是上游当前采用版本 | 否 | 否 |
  | `incomplete` / `missing` | 未完成 / 未选用 | 否 | 否 |

  - 请求冻结时落库原始制片事实 `production_facts_json`；用户明确采纳历史版本时落库当时的制片事实哈希 `selection_facts_sha256`（接续携带与 Worker 自动采纳都不写它）。
  - 接续依赖由两个既有事实派生（本候选接续的上游任务 ID、上游片段当前采用的候选），所以上游被替换、时间轴被改、上游选择被恢复都会自动跟随，不需要新的状态字段。
  - 五个消费点全部改为调用同一裁决：工作台总览与候选列表、候选采纳、接续源选择、Worker 首个候选自动采纳、成片交付。成片对非 `current` 的选用具名拒绝（`MV_TIMELINE_INCOMPLETE` / `MV_CANDIDATE_NOT_CURRENT`）。
- **唯一归属**：
  - 事实：`mv_render_jobs.production_facts_json`（请求冻结时的原始制片事实）、`mv_segments.selection_facts_sha256`（用户明确采纳历史版本时的制片事实哈希）、`mv_segments.active_candidate_job_id`（上游当前采用的候选）
  - 裁决：`_CandidateScope.verdict`（唯一）
  - 执行者：`select_segment_candidate` / `adopt_passed_candidate` / `assemble_mv_delivery` / `start_mv_production_run`（只消费裁决）；持久化的 `stale` 标志只由 `_refresh_continuity_stale` 按裁决刷新，裁决本身不读它
- **专项测试**：`backend/tests/test_mv_closeout_p102_candidates.py`（14 项，真实台账与逐帧片段）
- **红绿验证**：把裁决器退回旧规则（仅比帧数、不比事实、不派生依赖）后，14 项中 12 项失败。
- **前端**：工作台只渲染服务端的裁决（`MVStudioApp.tsx`、`api.ts`、`mv.css`），不自行推导；片段胶囊、③/④ 阶段提示与候选按钮按 `validity.status` 显示「当前采用 / 历史版本（变更项）· 采纳 / 不可用于当前片段」。真机页面复核发现并修正一处文案：未选中但裁决为 `current` 的候选曾被误标为「历史版本」，现按裁决显示「当前版本可用」（仅 `superseded` 显示历史版本），补前端测试用例。

### 2.3 P1-03 GPU 被占时任务被错误暂停

- **现象**：另一条生产线占用显卡时启动 MV，批次被置为 `PAUSED`，显卡空闲后也不会自动继续，必须人工恢复。
- **根因**：租约申请被拒后批次回到结算，而结算把「有排队任务但没有在途任务」一律判成 `PAUSED`。等待显卡既不是失败也不是暂停，却被当成了暂停。
- **修复**（全部在既有 Worker 与既有租约台账内，不新增等待状态、轮询器、调度器或第二套租约）：
  1. 认领批次之前先**只读**查看同一张 `resource_leases`（`mv/worker.py::_gpu_ledger_busy` → 既有 `inspect_gpu_status`）：显卡未空就不认领、不写入，批次留在队列；真正的准入仍由 `ResourceScheduler.admit` 裁决。
  2. 万一在「查看」与「申请」之间输掉竞态，被拒（`GPU_BUSY_OTHER_LINE` / `GPU_RECONCILE_REQUIRED`）的批次交还队列并归还 tick，由 Worker 自身的轮询节奏重新认领；不再写结算审计，也不再被结算成暂停或失败。
  3. 每次申请使用唯一租约 owner（`mv:<run_id>:<随机>`）。调度器对同一 owner 的已释放行不再复用，固定 owner 被拒一次后将永远无法再准入。
  4. MV 渲染器随 Worker 死亡后遗留的租约接入共享对账：`release_dead_renderer_lease` 新增 `mv:` 分支，与四阶同一套「租约已过期 + 进程 / 命名 Job Object / 端口三证」证明（`platform_gpu.py::is_mv_renderer_gone_for_lease`）。此前 MV 租约没有任何自动对账路径，会把七阶、四阶、MV 三条线的显卡一起锁死。
- **唯一归属**：
  - 事实：全局唯一 `resource_leases` 表
  - 裁决：`ResourceScheduler.admit`（三条线共用）；死渲染器证明 `is_mv_renderer_gone_for_lease`
  - 执行者：`ResourceScheduler.admit` / 每个 tick 的 `reconcile_dead_renderer_leases` → `release_dead_renderer_lease`
- **专项测试**：`backend/tests/test_mv_closeout_p103_gpu_wait.py`（5 项，真实 Worker 代码 + 真实租约台账）
  - 显卡被占：批次保持 `QUEUED` 且零写入，共享台账不因等待多出一行，无结算审计，无提交；
  - 显卡释放：同一 Worker 的下一次查看自动继续并完成；生产期间另一条线被具名拒绝（`GPU_BUSY_OTHER_LINE`，`blocking_line = mv`）；租约整批只申请一次、结束时释放一次；
  - 输掉准入竞态：批次回到队列（不是暂停、不是失败），下一次查看以新 owner 进入；
  - 等待期间的暂停 / 恢复 / 取消都被尊重；
  - 待核对租约：批次等待而不是失败；`mv:` 租约过期且渲染器已逝时由 Worker 的对账 tick 自动释放。
- **红绿验证**：四项变异均被测出——竞态落败不交还队列、去掉认领前的只读查看、固定租约 owner、去掉 `mv:` 对账分支。

### 2.4 P2-05 暂停、恢复、取消与异常恢复边界

- **现象**：恢复发生在渲染器拆机期间会被结算覆盖成暂停；暂停请求未生效时取消会把批次变成失败；Worker 崩溃后可能遗留 `SUBMITTING` / `RUNNING` 任务；回执丢失的处理不完整。
- **修复**：
  1. **一个结算裁决**：`mv/worker.py::_settle_mv_run`。Worker 自己的 `finally` 与 `recover_mv_interrupted_runs` 都走它，正常收尾与崩溃恢复按同一套规则闭合。状态优先级：有待核对任务 → `NEEDS_REVIEW`；请求取消 → `CANCELLED`；全部通过 → `COMPLETED`；请求暂停且有排队 → `PAUSED`；已回到队列（用户恢复或崩溃后恢复）→ 保持 `QUEUED`。
  2. **所有权守卫**：只结算仍归本 Worker 所有的批次，用户在此期间的恢复 / 取消不会被过期的结算覆盖。
  3. **在途任务收口**：提交意图落盘前中断（可证明从未发出）→ 重新排队；过了提交边界 → `NEEDS_REVIEW`，保留提交身份，永不重投。
  4. **控制动作幂等**：重复的暂停 / 恢复 / 取消返回当前状态而不是报错；`NEEDS_REVIEW` 批次不可恢复（`MV_RUN_UNRESOLVED`），只能由用户取消来明确放弃未知结果（`_abandon_mv_unknown_results`，保留 prompt id / 图哈希 / 提交意图，且租约须已 `RELEASED`，否则 `MV_RENDERER_NOT_STOPPED`）。
  5. **回执丢失按身份找回**：`/prompt` 回执丢失时，用落盘的图哈希 + 幂等键在 ComfyUI 的 history / queue 里找回原任务并继续；找不回才挂起核对。任何情况下不重发。
  6. **任务级内部错误**：Worker 自身在单个任务上出错时，已过提交边界的挂起核对并写明真实错误，提交前的按失败处理；不再笼统记成「Worker 中断」，也不再把任务留在 `RUNNING`。
  7. 批次失败时，尚未提交的排队任务如实记为「所属批次已失败，未提交」，不再永远显示排队中（与四阶既有做法一致）。
- **唯一归属**：
  - 事实：`mv_production_runs` + `mv_render_jobs` + `mv_job_attempts`（提交意图先落盘、prompt id 随后落盘）
  - 裁决：`_settle_mv_run`（唯一）
  - 执行者：唯一常驻 Worker → `run_mv_production_once` / `recover_mv_interrupted_runs`
- **专项测试**：`backend/tests/test_mv_closeout_p205_lifecycle.py`（32 项）
  - 暂停在任务边界生效；渲染中立即暂停再恢复不打断批次；恢复落在拆机期间时批次保持排队并由下一次认领继续；渲染中取消（含暂停未生效时取消）让在途任务跑完、如实记录，批次以 `CANCELLED` 结束而非失败；
  - 崩溃恢复矩阵（已知 prompt id / 已落盘意图 / 意图前中断 / 请求暂停 / 请求取消）与任务间隙崩溃后从第一个未完成任务续跑；无人认领批次里的在途任务被挂起核对；
  - 回执丢失：可找回时按身份继续且只提交一次；不可找回时挂起，Worker 与恢复路径都不再触碰，只有用户的明确决定能放弃；
  - 内部错误（提交后 / 提交前）、渲染帧数不足及其下游、重复请求与终态、死渲染器租约三证真值表与「过期且已逝才释放」。
- **红绿验证**：五项变异均被测出——结算不再保持排队、把已落盘意图当成未发送、去掉任务级内部错误处理、未释放租约也允许放弃、去掉按身份找回。
- **前端**：③ 阶段为待核对批次提供「放弃未知结果并结束批次」（二次点击确认，调用既有 `controlRun(cancel)`，不新增入口）；已请求的暂停 / 取消按钮禁用并显示「本段结束后…」；5 项前端测试。

### 2.5 P1-04 母带权威哈希

- **现象**：`mv_deliveries.master_sha256_before/after` 只证明母带文件在封装期间没有变化，从未与导入时冻结的权威哈希比对；母带文件在导入之后被替换或改写时，仍能通过校验并交付。
- **根因**：封装函数只把文件和自己比较，调用方没有把台账里的权威哈希传进去。
- **修复**：`mv/delivery.py::mux_mv_with_master` 增加必填参数 `expected_master_sha256`（调用方传入 `MVMusicMaster.sha256`），封装前后都与它比对；不符具名拒绝 `MV_MASTER_HASH_MISMATCH`，映射为 409（母带与台账冲突，不是服务端故障），不写任何字节。同时把「不引入额外偏移」写进同一验证块：成片音轨起点须落在 0 的一帧之内（`MV_DELIVERY_AUDIO_OFFSET`）。
  - 起点基准是「解码后的第 0 个母带采样落在第 0 帧」，而不是源容器的 `start_time`：MP3 等有损母带自带的编码器延时只是容器元数据，若以源 `start_time` 为准会误拒所有 MP3 母带（实测源 `0.023s`、封装后 `0.000s`，听感位置未变）。
- **唯一归属**：
  - 事实：`mv_music_masters.sha256`（导入时冻结）
  - 裁决：`mux_mv_with_master` 内的母带完整性验证（唯一）
  - 执行者：`assemble_mv_delivery` → `mux_mv_with_master`
- **专项测试**：`backend/tests/test_mv_closeout_p104_master_hash.py`（19 项，真实 FFmpeg）
  - 正常交付记录的 before / after / 权威哈希三者同一，音频从 0 开始；
  - 母带被改写 / 被另一首歌替换 / 被截断 / 被删除：具名拒绝且不记录交付；装配过程中被改写：拒绝；
  - WAV / FLAC / MP3 × 三档交付：保留采样率、声道、时长，不引入偏移；无损母带解码 PCM 逐样本一致，有损档位如实标记；
  - 封装把音轨移动超过一帧：拒绝；拒绝不触碰此前的成片。
- **红绿验证**：三项变异均被测出——退回只比封装前后自身、去掉音轨起点裁决、交付不传权威哈希。

---

## 3. 修复中发现并一并收敛的隐患

这些都位于被修复的执行链路内部，属于同一处事实与执行者的缺口，没有另建机制：

| 隐患 | 处理 |
| --- | --- |
| 等待显卡时每个 tick（0.5 秒）申请一次租约，会在三条线共用的台账里每 0.5 秒留下一行已释放记录（另一条线渲染 30 分钟即 3600 行），而每次准入、心跳、状态查询都要扫描它 | 认领前只读查看台账，显卡未空不认领、不写入 |
| 固定租约 owner 被拒一次后永远无法再准入 | 每次申请唯一 owner（与四阶一致） |
| Worker 自身在任务内出错时，任务被笼统记成「Worker 中断」且批次带内部错误码 | 任务级处理：真实错误、真实状态，批次不背不相关的错误码 |
| 失败批次里未提交的排队任务永远显示排队中 | 如实记为未提交 |
| MV 渲染器随 Worker 死亡后租约无自动对账路径 | 接入共享的死渲染器对账（真机已实证：过期且已逝的 `mv:` 外部租约在批次等待期间被主 Worker 自动释放，见 §5.2） |
| ④ 阶段把「未选中、但服务端裁决仍为 `current`」的候选写成「历史版本 · 采纳」 | 按钮文案只按裁决分支：`current` 未选中显示「当前版本可用」，仅 `superseded` 显示历史版本；新增前端测试用例（真机页面复核发现） |
| **自动排片默认接续让每个段界都硬切重置，用户实看判「没有衔接」**；二轮又发现静帧首帧引导造成 0.5s 卡顿；三轮发现只给视频上下文的接续不钉首帧，模型会重新构图（段界 MAE 48.76） | 唯一默认事实收敛为 `timeline.py::MV_DEFAULT_CONTINUITY_MODE`，最终值 **`tail_context`**（尾帧钉首帧 + 上镜片段作视频上下文；服务端自动排片与 AI 初排两处共用）。真机 A/B：段界差异 `video_context` 48.76 / `last_frame` 4.48 / **`tail_context` 8.77**；首 0.5 s 动作 24.41 / 8.92 / **20.78**（§5.9）。`internal_cut` / `video_context` 保留为显式备选，`last_frame` 按用户裁定删除；前端默认标记/拆分动作同步、专项断言更新。另：验收脚本原强制 `max_segment_s=6`（产品默认 8s）把 14s 曲切成 4 段，已改为按产品默认排片（§5.7） |
| **逐段色调变暗（首帧引导链正反馈）** | 交付端逐段曝光对齐（`concat_mv_video_segments` 以首段为基准的 `lutyuv` 平移，证据 `exposure_alignment`，测试 4 项；v3 全片亮度跨度 4.7 vs v1 的 22）+ 渲染端接续参考曝光归一化（`worker._normalize_image_exposure` / `_normalize_video_exposure` 以链首段为目标；测试 2 项；日志已见 offset −1/+4）（§5.7） |
| **前奏无人声却动嘴（系统缺人声/歌词时间识别）** | 复用底层 `qwen_asr`（Qwen3ASRModel，日常安装 qwen3-asr-0.6b；按用户指示只读分析）：滑窗转录定位 “Fly” 首现于约 11–12.5 s、与频谱 12.7 s 一致；前奏两段改 `narrative + audio_lock=none`（闭唇聆听），第 3 段起演唱。产品化为 MV 排片的 advisory 人声/歌词时间分析（下一步，不伪造门禁）（§5.7） |
| **日文/UTF-8 元数据的 MP3 母带被误报「无有效音频流」** | 根因：Windows GBK 控制台下 `subprocess(text=True)` 用本地码页解码 ffprobe 的 UTF-8 JSON，读线程崩溃 → 空 JSON → `MV_MASTER_NO_AUDIO_STREAM`。修复：MV 母带探测、视频帧探测、驱动切片、拼接/封装/成片探测统一 `encoding="utf-8", errors="replace"`（`mv/timeline.py`、`mv/delivery.py`）；新增真实 FFmpeg 回归 `test_mv_master_probe_utf8.py`（2 项：日文标签可探测、可导入并自动建时间轴） |

---

## 4. 自动化测试与全量回归证据

### 4.1 本轮专项测试（77 项，全部新增）

| 文件 | 用例 | 覆盖 |
| --- | --- | --- |
| `test_mv_closeout_p101_av_sync.py` | 7 | 镜内 CUT 音画映射 |
| `test_mv_closeout_p102_candidates.py` | 14 | 候选有效性裁决 |
| `test_mv_closeout_p103_gpu_wait.py` | 5 | GPU 等待、竞态、跨线互斥、死租约对账 |
| `test_mv_closeout_p104_master_hash.py` | 19 | 母带权威哈希与三档交付 |
| `test_mv_closeout_p205_lifecycle.py` | 32 | 暂停 / 恢复 / 取消 / 崩溃恢复 / 回执丢失 / 内部错误 |
| `mv_closeout_support.py` | — | 公共夹具：真实 SQLite 台账、真实 FFmpeg 片段、可编排的 ComfyUI 替身、走真实 GPU 租约的受管渲染器替身 |

### 4.2 变异验证（把修复退回旧逻辑，确认对应测试会失败）

| 问题 | 变异 | 结果 |
| --- | --- | --- |
| P1-01 | 切点晚于计划时移动裁剪起点 | 2 项失败（`assert 18 == 12`） |
| P1-02 | 退回「仅比帧数、不比事实、不派生依赖」 | 14 项中 12 项失败 |
| P1-03 | 竞态落败不交还队列 / 去掉只读查看 / 固定 owner / 去掉 `mv:` 对账分支 | 4 项变异全部被测出 |
| P2-05 | 结算不保持排队 / 意图当作未发送 / 去掉任务级处理 / 未释放租约可放弃 / 去掉身份找回 | 5 项变异全部被测出 |
| P1-04 | 只比封装前后自身 / 去掉起点裁决 / 不传权威哈希 | 3 项变异全部被测出 |

### 4.3 全量回归（最终代码版本）

本轮代码有两次后续改动：第三轮把默认接续改为组合接续 `tail_context`（并新增 `test_mv_tail_context_continuity.py`），随后按用户裁定删除 `last_frame`。因此下表把「改动前」与「最终代码」分开列。

| 项目 | 命令 / 范围 | 结果 | 证据 |
| --- | --- | --- | --- |
| 后端全量（8 分片，收尾前基线） | `.\run_backend_shards.ps1 -WorkRoot F:\ShineTest`（386 个测试文件，8 分片按文件均分） | **8/8 clean（exit 0）**，无 `FAILED`/`ERROR`，总墙钟 941.2s（2026-12-10 12:09:56 起） | `F:\ShineTest\shards-20261210-120956-590\chunk-0..7.log` |
| 后端全量（8 分片，组合接续与 `last_frame` 删除**之前**的代码） | 同上；`-Shards 8 -KeepRuns 5`（387 个测试文件） | **8/8 clean（exit 0）**，`shards_with_failure_markers=0`，墙钟 895.8s（14:01:05 起，与 60s 真机渲染并行） | `F:\ShineTest\shards-20261210-140105-223\chunk-0..7.log` |
| **后端全量（8 分片，最终代码）** | 同上；`-Shards 8 -KeepRuns 5`（389 个测试文件） | **7/8 clean**；chunk-0 exit 1，唯一失败 `test_managed_startup.py::test_first_close_fence_refuses_a_service_that_is_not_pristine[not_pristine]`，错误为 `httpx.ReadError: [WinError 10053]`（环回连接被本机中止）。该模块单独复跑 **15/15 通过**。按用户「出片后停手」未再重跑整轮 | `F:\ShineTest\shards-20261210-181530-615\chunk-0..7.log`、`F:\ShineTest\manual\20261210-mv-closeout\managed-startup-rerun.log` |
| MV 全部测试（默认改 `tail_context` 后 / 删除 `last_frame` 后各一次） | `backend/tests/test_mv_*.py`（10 个文件，106 项） | **两次均全绿（exit 0）** | `mv-all-tests2.log`、`mv-all-tests3.log` |
| 组合接续专项 | `test_mv_tail_context_continuity.py`（3 项） | **3/3 passed** | `tailctx-tests2.log` |
| 默认接续改动专项 | `test_mv_m2_pipeline.py` + `test_mv_m1_driver.py`（20 项） | **20/20 passed**（当时默认 `last_frame`） | `defaults-tests.log` |
| UTF-8 母带探测回归 | `test_mv_master_probe_utf8.py`（2 项，真实 FFmpeg + 日文标签 MP3） | **2/2 passed** | `utf8-regression.log` |
| 本轮专项重跑（当时的最终代码） | 5 个 closeout 测试文件，77 项 | **77/77 passed**（`p101` 7 / `p102` 14 / `p103` 5 / `p104` 19 / `p205` 32） | `final-targeted2.log` |
| 前端全量（标签与默认改动后） | `npx vitest run --no-file-parallelism` | **116 个文件 / 620 项通过**，183.02s，exit 0 | `vitest-final4.log` |
| 前端类型检查 / 构建 | `tsc --noEmit`、`npm run build` | 均 exit 0（删除 `last_frame` 后再次 `tsc --noEmit` exit 0） | `tsc-final4.log`、`build-final4.log`、`tsc-final7.log` |
| MV 界面测试（删除 `last_frame` 后） | `src/test/mvStudio.test.tsx` | **10/10 passed** | `vitest-final6.log` |
| Ruff | `backend/.venv/Scripts/python.exe -m ruff check shine tests` | **All checks passed!**（删除 `last_frame` 后复跑） | 本轮收尾复跑 |
| Copilot 契约 / 知识索引 | `generate_shine_copilot_contracts.py --check`、`generate_copilot_knowledge.py --check` | `contracts ok: app=2.2.0 actions=40 knowledge=22 discovered=496`（两项一致；删除 `last_frame` 后复跑） | 本轮收尾复跑 |
| Alembic 全链升级 | 隔离栈启动（全新空库） | `f180f0010007 → 0008 → … → f180f0010011 → f180f0010012` 全部成功；三个迁移测试（`HEAD_REVISION = f180f0010012`）在 8 分片内通过 | `stack-start.log` 迁移行；分片日志 |

**如实说明**：

1. 首次全量（11:54–12:08）第 6 分片 exit 1；该轮日志因 `run_backend_shards.ps1` 的保留口径缺陷（见 §7-13）被误删，失败原文不可得，不宣称其为环境噪声。
2. **最终代码的 8 分片不是 8/8**：唯一失败是环回连接被本机中止的瞬时错误，该模块单独复跑 15/15 通过；当时隔离栈、H3 渲染与 8 分片并行。因用户下达「出片后停手」，未再重跑整轮取 8/8。
3. `CODEBUDDY_SAFE_DELETE_ENABLED=0` 与环回 `NO_PROXY` 均按 §5.4 设置。

---

## 5. RTX 5080 真机验收证据

全部证据保存在本机 `F:\ShineTest\acceptance\20261210-mv-closeout\evidence\`（截图、JSON、ffprobe 输出、母带备份，均不入库）。所有驱动都走隔离栈的真实 HTTP API（与 Web 同一套接口，写操作带 `x-shine-local-action` 头），未直接改库造状态。

### 5.1 环境、隔离与基础配置

- 真机：Windows 11 x64 · RTX 5080（16,303 MiB）· FFmpeg 8.1；真实安装 `F:\AIGC2026\ComfyUI_Mie_2026_V8.0_Base\ComfyUI`（ComfyUI 源码修订 `63be2f9b…`），H3 变体 `h3-ref2va-int8-convrot` + 加速器 `pdd8`，音频锁定 `latent_mask`。
- 隔离栈：`start_shine.ps1 -DataDir F:\ShineTest\acceptance\20261210-mv-closeout\data`（API 8018 / Web 5188 / Supervisor 8798，`SHINE_RUNTIME_ENV_PATH` 指向隔离 `.env`；迁移全链至 `f180f0010012`）。仓库根 `.env` 开工与收尾 SHA-256 均为 `931b8bba…`（未变）；日常数据目录全程未打开、未读写。
- 基础配置（`acc.py verdict` → `acc_setup_verdict.json`；`/setup/summary` 与审计事件）：对既有安装做 reconcile + prepare 后 H3 **READY**——`FILES_FOUND / FILES_VERIFIED / RESOURCE_REGISTERED / INSTANCE_BOUND / WORKFLOW_VALIDATED / RUNTIME_SERVICES_VERIFIED` 全为 true，`missing_files = 0`（无下载）；核对真实节点表 **1299** 个节点，生成配方 `recipe_sha256 = e053564f08c51f41f42f8d9bbd057df38349844b882f9bd53fb79152bd62aacc`。`RENDER_VERIFIED` 事实字段仍为 false（如实保留，由本轮的渲染实跑单独证明）。

### 5.2 GPU 等待与死租约自动对账（P1-03 真机）

1. 以平台调度入口 `acquire_mv_gpu_lease`（owner `mv:acceptance-other-line-1796878488`）持有 **ACTIVE** 租约（12:54:48–12:55:48），之后不再心跳（模拟一条已死去的另一 MV 线）。
2. 12:54:55 启动批次 `35a53646-964a-4dee-aacb-c145dc3001b9`（4 镜）→ `QUEUED`；12:55:06 仍 `QUEUED`，全部任务 `attempt_count = 0`、无提交、共享租约表**没有多出一行**。
3. 12:55:48 租约过期后，主 Worker 的 `reconcile_dead_renderer_leases` 依「已过期 + 渲染器已逝」证明将其置 `RELEASED`；12:55:51 批次被 Worker 认领转 `RUNNING`，并自建 `mv:35a53646…:c105a5c4` 租约。等待 56 秒内批次没有暂停、没有失败、没有重复租约行。
4. 批次结束（13:15:11）后其租约 `RELEASED`；两次局部重拍批次（`d7544871…`）的租约同样以 `RELEASED` 收尾（`acc.py gpu` 查询）。

证据：`watch-run.log`、`watch-rerun.log`、`gpu-hold.log`（假 m4 租约被四阶对账立即释放的探针记录，反证「拿别人的 owner 造假撑不住」）、`initial.json`、`completed.json`。

### 5.3 真实 H3 渲染（最终代码，RTX 5080）

音频分析不依赖 LLM：14.39s 母带（48k/2ch，690,720 采样）自动排为 4 段（3.3s / 4.4s / 3.3s / 3.3s），首段独立、后三段 `internal_cut` 接续。批次 `35a53646…` 于 13:15:11 `COMPLETED`，四镜全部 `PASSED`：

| 段 | 真实 prompt id | 目标帧 / 实生成 / 实测 | 耗时 | 镜内切点审片证据（`seam_analysis_json`） |
| --- | --- | --- | --- | --- |
| seg-01 | `9b766db2-b4f5-41cb-a0a1-94093703dad1` | 79 / 90 / 79 | 150.05 s | 独立段，无切点 |
| seg-02 | `0dd8abcb-e665-43f6-9fb7-c393161be69b` | 106 / 124 / 106 | 224.73 s | 实测切点第 **8** 帧（计划第 12 帧，偏差 −0.167 s，置信 1.0）；**裁剪起点保持第 12 帧**，`audio_video_mapping_locked: true`，残余 0 帧 |
| seg-03 | `b113f3bb-7830-4bfb-ba9c-6d4b86fe56a2` | 80 / 107 / 80 | 207.72 s | 实测切点第 **10** 帧；裁剪起点保持第 12 帧，映射锁定，残余 0 帧 |
| seg-04 | `462e8e78-c63d-48fd-a594-5be46cfe2fea` | 81 / 107 / 81 | 202.11 s | 叠化无法识别切点：保留原始 12 帧预铺、映射锁定（`dissolve_detected_kept_raw`） |

- 四镜均由 Worker 依 `_CandidateScope.verdict` 自动采纳为 `current`（`completed.json`：4 段 `selection.status = current`、`deliverable = true`、无 `changed_facts`、无 `dependency_broken`）。
- 13:21:43 按变更事实对 seg-04 的局部重拍 `d7544871-7eeb-4a56-a56f-618fc2570bf5` 也 `COMPLETED`（prompt `d31f7a8f-91c8-46c1-86e1-46511abeda61`，240.58 s，PASSED），新候选自动采纳、旧候选保留为 `superseded` 历史（`acc_snapshot_after_rerender.json`）。

### 5.4 真实工作台页面（同一最终代码）

浏览器直接打开隔离 Web（`http://127.0.0.1:5188`），从项目管理进入该 MV 作品的四阶段工作台：

- 生产进行中：`ui_mv_running.png`、`ui_mv_produce.png`——标题「生产中 · RUNNING」、硬件监控 GPU 100% / 15.0/15.9 GB、seg-01 PASSED 150.1s 带视频预览、seg-02 RUNNING、seg-03/04 QUEUED；「全曲一键开拍」「重拍此段」在批次进行中禁用。
- 制片事实变更后：`ui_mv_delivery_stale.png`——④ 阶段 seg-04 显示「版本已变化：制片事实已变更（表演提示词），这是变更前的历史版本；可重拍，或明确采纳。」，导出按钮说明性禁用（「还有 1 个片段没有当前有效的采用候选（其中 1 个是制片事实变更后的历史版本，可重拍或在上方采纳）」）。
- 收尾终态：`ui_mv_delivery_final.png`——seg-04 两个候选按服务端裁决分别呈现「✓ 当前采用（已按当前制片事实明确采纳的历史艺术版本）」与「当前版本可用」，导出按钮重新可用；导出历史列出 v1–v4。真实页面同时暴露并修正了一处文案缺陷：未选中但裁决为 `current` 的候选曾被写成「历史版本」，现改为「当前版本可用」（见 §3 与前端测试新增用例）。

### 5.5 交付与母带权威哈希（真实 FFmpeg + 真实台账）

| 版本 | 档位 | 文件 | 字节 / sha256 | 核验 |
| --- | --- | --- | --- | --- |
| v001 | lossless_master | `deliveries/v001/mv_v001_lossless_master.mkv` | 9,429,059 / `bae0338a1773e0e1056aafe9716a547b96f37a70c92fbd5121707182a4097a8c` | MKV / FLAC 48k/2ch；PCM 与母带解码**逐样本一致**（源/输出 PCM sha 均 `fb84f6d3…`）；母带三哈希（导入权威/封装前/封装后）均 `4cadff58…`；346/346 帧；音频起点 `0.000000 s`；时长差 0.0267 s（< 1 帧 0.0417 s） |
| v002 | high_quality_aac | `deliveries/v002/mv_v002_high_quality_aac.mp4` | 8,905,430 / `acc_deliveries.json` 记录 | MP4 / AAC 48k/2ch，音频起点 0、时长 14.390 s；346 帧 24fps；母带三哈希一致 |
| v003 | lossless_master | `deliveries/v003/mv_v003_lossless_master.mkv` | `67ae8aad897cca24facb29e49893d1355e3597b74987f6fdec5f0b4ea00cd8ac` | 重拍后交付：346/346 帧，PCM 逐样本一致，母带哈希不变 |
| v004 | high_quality_aac | `deliveries/v004/mv_v004_high_quality_aac.mp4` | `219a33fd3837ce387761eb0464f6cf3a928d7467d27533fdc2a4a7a48342dc83` | 显式采纳历史版本后交付：346 帧；`selection_snapshot` 中 seg-04 `historical_version_adopted: true` |

负向验证（均为真机真实数据）：

- **母带篡改**：改写母带 1 字节（sha 变 `dca26d05…`）后，交付被 **409 `MV_MASTER_HASH_MISMATCH`** 具名拒绝（记录期望/实际哈希），未产生交付记录；随后母带**逐字节还原**（sha 恢复 `4cadff58…`）。证据 `acc_delivery_refused_master_tampered.json`、`master_backup_before_tamper.wav`。
- **制片事实变更**：仅修改 seg-04 表演提示词并保存（时间轴 revision 2→3），seg-04 立即裁决为 `superseded`（`deliverable = false`，变更项「表演提示词」），seg-01–03 保持 `current`；交付被 **409 `MV_CANDIDATE_NOT_CURRENT`** 具名拒绝并逐段给出原因。证据 `acc_snapshot_facts_changed.json`、`acc_delivery_refused_facts_changed.json`。
- **历史版本显式采纳**：重拍后选择旧 take（`1fe91644-096c-4393-bb05-8b7fb157a40f`），裁决 `current` 且原因为「已按当前制片事实明确采纳的历史艺术版本」；随后交付 v004 成功并如实记录 `historical_version_adopted: true`。证据 `acc_select_historical.json`、`acc_snapshot_after_adopt.json`、`acc_deliveries.json`。

### 5.6 技术播放与主观边界

- 已交付文件以 `ffprobe` 逐项核验（音视频流、时长、帧数、起点、采样率、声道，见 `ffprobe_v00*_*.json`）；无损档再做解码 PCM 哈希比对。上述属于**技术证据**。
- 主观口型、演唱表演与听感未由本 agent 判定，保留 `PENDING_USER_ACCEPTANCE`；用户可用工作台 ④ 的「同步播放母带 + MV」以原母带为主时钟试听/试看（首/中/尾），或直接核对 `deliveries/` 下的成片。

### 5.7 用户第二轮实看复核（2026-12-10）与修复

用户实看 60 s 成片（crew 一次 4 段切之后的 `last_frame` 版本）后判定三项问题，全部复核成立，且都属于生成/衔接策略而非软件合同：

| 问题 | 复核证据 | 根因 |
| --- | --- | --- |
| 镜间 0.5 s 卡顿 | 段界抽帧 `fly_audit/boundary_strip_seg01_seg02.png` 显示 seg-01 末 4 帧与 seg-02 头 10 帧几乎同一张静帧；seg-02 首帧动作 0.95（正常段中约 1.8） | `last_frame` 把上一段末帧抽成 PNG 作 `first_frame_guide_slot`，H3 被锚在静帧上，开头约 12 帧（24fps = 0.5s）动作不走 |
| 逐段变黑变暗 | 成片亮度 50.3 → 28.0（时间轴）；逐段平均亮度 44.05 → 39.08 → … → 23.32；末段比首段暗约 34% | 首帧引导链的正反馈：每段以上一段（已偏暗）末帧为参考，曝光逐段累积下滑 |
| 前奏没台词却动嘴 | 频谱 `fly_audit/spectrogram_0_20s.png`：0–12.7 s 纯器乐，人声约 12.7 s 进入；开头抽帧 `intro_mouth_strip.png` 0.5 s 起嘴已开合 | 系统没有「人声/歌词时间」识别；自动排片默认全段 `singing + Audio Lock`，提示词又写 "sings"；本机 qwen_asr 引擎存在但未接入 MV 排片 |

修复（全部代码 + 专项测试）：

1. **交付端逐段曝光对齐（治标）**：`concat_mv_video_segments` 采样每段平均亮度，以**第一段为基准**用 `lutyuv` 逐段平移 Y（±96 内，limited-range 换算 219/255），帧数、时长、音轨逐字节不变；交付证据新增 `exposure_alignment`（每段 source/target luma、offset、applied）。测试 `test_mv_exposure_alignment.py`（4 项，真实 FFmpeg：亮度收敛、帧数不变、同亮度不动、渲染端参考归一化）。现有 9 段候选**不重渲**重导出 **v3/v4**：全片亮度 46.9–51.6（跨度 4.7），对比 v1 的 28–50（跨度 22）。
2. **接续策略（治本）**：唯一默认常量 `timeline.py::MV_DEFAULT_CONTINUITY_MODE` 由 `last_frame` 改为 **`video_context`**（自动排片与 AI 初排两处共用）；前端标签/拆分动作同步、`test_mv_m2_pipeline` 断言更新。真机 A/B（seg-03 单段重渲）：首 0.5 s 动作 `0.95 → 1.81`（段首不再静滞），段界差异 MAE `3.61 → 10.83`（换来了动作连续，代价是轻微跳变）；取舍已记录，最终由用户复审。
3. **接续参考曝光归一化（治本）**：Worker 在提取尾帧 PNG / 上下文 MP4 后，把参考亮度向**本条接续链的首段**（非上一段）对齐，切断逐段变暗的正反馈；PNG 用 RGB `lutrgb`、MP4 用 limited-Y `lutyuv`；日志 `mv_continuity_exposure_normalized`。测试覆盖图片/视频两种参考。最终测试已见生效：seg-02 `offset=-1`、seg-03 `offset=+4`（目标 51.64）。
4. **人声起唱点识别（复用 qwen_asr）**：底层确有 `voiceops.local_sdk` 的 `Qwen3ASRModel`（qwen_asr 0.0.6）与 `Qwen3ForcedAligner` 接口；日常安装已含 `qwen3-asr-0.6b`（1.79 GB）。按用户明确指示**只读复用**主安装的引擎做分析（未写日常库）：20 s 前奏整段转录得到 “Fly me to the moon, and let me play among the stars.”；2 s 滑窗（每 0.5 s）显示 “Fly” 首次出现在 11.0 s 窗口、12.5 s 窗口为完整首句，与频谱约 12.7 s 起唱一致（证据 `asr_probe.log`、`asr_windows.log`）。据此把前奏两段（0–12.3 s）设为 `narrative + audio_lock=none`（闭唇聆听），第 3 段起恢复 `singing + latent_mask`。产品化（把 ASR 变成 MV 排片的advisory 人声/歌词时间分析）列为下一步，不在本轮伪造门禁。
5. **技能写提示词**：按 `minimax-h3-drama-prompt` 重写 9 段自然语言表演/运镜提示词（正向表述、稳定机位、同一场景/服装、三段情绪弧线；前奏两段写「闭唇聆听」），由 `H3PromptCompiler.compile_mv` 原样嵌入官方六段结构（见 §5.8）。

第二轮真机重出：时间轴 revision 4（前奏两段叙事/无音频，2–9 段全部 `video_context`），批次 `74e984a7-1a99-4045-8eed-567863ac0857`；用户实看已出的 seg-01/02 后判定「第二段首帧与第一段没有衔接」（见 §5.9），该批次按用户指示在 seg-05 渲完后经 `controlRun(cancel)` 取消（seg-01–05 已 PASSED，在途提交未被盲杀或重投）。最终交付与复审结果见 §5.9。

### 5.8 H3PromptCompiler 对技能提示词的保留（用户疑问复核）

`H3PromptCompiler.compile_mv`（`h3/compiler.py:4062`）的约定是「原样保留用户导演提示词，只负责官方结构与引用槽位」。本次 seg-01（narrative 前奏）实际送 H3 的 prompt 中，`detailed_description` 即用户原句逐字（仅加 `[Shot 1] At 00:00.000:` 前缀），编译器额外生成 `subject_definitions / summary / retention_analysis / overall_soundscape / non_diegetic_music` 并按模式追加条款（本例追加 “Natural cinematic acting and expression aligned with the song emotion, without singing unless directed.”）。它只做四件改动：去 Markdown 格式、校验 `<Picture N>` 已绑定、必要时补 “Featuring <Picture 1>:” 锚点、内部切镜头时把用户散文重新定位到 `[Shot 2]`。**不重写、不概括、不替换创作内容。** 使用口径：MV 中只写自然语言表演/运镜，不要自带完整六段 Schema（六段由编译器生成，自带会形成嵌套重复）。

### 5.9 第三轮实看复核：接续段首帧不衔接（2026-12-10）与组合接续

用户实看 revision 4 已出的 seg-01 / seg-02 后提出「第二段的首帧和第一段没有衔接」。复核结论：**不是取帧或参考链路的缺陷，而是默认接续模式的选择后果**（上一轮只治了卡顿，没治衔接，判断不完整）。

证据（本机 `evidence/final_chain/strip_seg01tail_ctxlast_seg02first_seg02half.png`，依次为 seg-01 尾帧 → 实际提取的接续片段末帧 → seg-02 首帧 → seg-02 第 0.5 s）：

- 接续参考**取对了**：上下文片段末帧与 seg-01 尾帧画面一致，且已作为 `<Video 1>` 上传（台账 `continuity/5633d9f4…/ctx_from_2dd292b6_exposure.mp4`，曝光归一化 `offset=-1 target=51.64`）。
- 但 seg-02 首帧被模型**重新构图**：人物从正面中景居中变成侧身立于钢琴边，机位与景别都变了（段界 MAE 48.69）。

根因两层：

1. **模式设计**：`video_context` 只把上一段片段作视频参考，**不钉首帧**（`worker.py::_build_job_references` 的该分支不设 `first_frame_guide_slot`），首帧由模型自由生成；`last_frame` / `internal_cut` 才把上一段尾帧作为首帧引导钉住。
2. **提示词放大跳变**：seg-02 的导演提示词写 “turns gently toward the drummer”，模型直接从侧身构图起步。

用户裁定：**采用组合接续，并立即停批、先单镜验证再整条重出。** 实现（唯一接续参考构造点仍是 `_build_job_references`，未新增并行链路）：

- 新增接续模式 `tail_context`（`MV_CONTINUITY_MODES`）：上一段**真实尾帧 PNG 作首帧引导**（钉住构图/机位/曝光）+ 上一段**片段作视频上下文**（给运动与节奏），两者同时送 H3；图编译器本就支持 `first_frame_guide_slot` 与 `video_count` 共存，无需改图。
- 编译器新增该模式的开场条款（钉首帧、禁换机位/重新构图/姿态重置，并声明 `<Video 1>` 只提供运动与节奏连续性）；按「提示词新行为只进下一个编译器版本」，`MV_COMPILER_VERSION` 升为 `shine-h3-mv-compiler/1.1.0`，既有模式的输出逐字节不变。
- 时间轴校验、排产时的接续源裁决、UI 标签同步；新增专项测试 `backend/tests/test_mv_tail_context_continuity.py`（3 项：模式登记、编译条款与原句保留、参考装配同时给出尾帧引导槽位与上下文片段）。

单镜 A/B（同一上游 seg-01 候选 `2dd292b6`、同一提示词，只改接续模式；口径：320×192 灰度帧的平均绝对差）：

| 接续模式 | 段界差异（vs 上游尾帧） | 首 0.25 s 动作 | 首 0.5 s 动作 | 平均亮度 |
| --- | --- | --- | --- | --- |
| `last_frame`（钉首帧，旧批次） | 4.48 | 5.61 | 8.92（起步滞） | 43.6 |
| `video_context`（不钉首帧） | 48.76（构图跳变） | 15.85 | 24.41 | 53.5 |
| **`tail_context`（组合）** | **8.77** | **12.75** | **20.78** | **48.1** |

抽帧 `evidence/ab_tail_context/strip_2b96f098.png`（上游尾帧 → 新段第 0 / 12 / 24 帧）：首帧构图、机位、姿态与上一段尾帧一致，随后立即有动作。结论：**组合接续同时拿到「首帧钉住」与「段首不停滞」**，段界差异比 `video_context` 低 5.6 倍，首 0.5 s 动作是 `last_frame` 的 2.3 倍。Worker 日志同时确认两个参考都做了曝光归一化（`reference=tail offset=-5`、`reference=context offset=-1`，目标 51.64）。

据此把唯一默认常量 `timeline.py::MV_DEFAULT_CONTINUITY_MODE` 改为 `tail_context`（自动排片与 AI 初排共用），前端拆分动作默认值与标签同步、`test_mv_m2_pipeline` 断言更新。**用户裁定：组合接续设为默认首选接续方案；只钉静帧的 `last_frame` 彻底删除，其余接续保留为备选。** 依据是历次踩坑：它的意图（不切镜、从上一段尾帧续）被组合接续完全覆盖，而它正是「0.5 秒卡顿」与「逐段变暗正反馈」的来源；`video_context` 保留是因为它是唯一允许换机位/重新构图的接续，`internal_cut` 保留是因为它是唯一产生镜内真实硬切的接续。删除范围：`MV_CONTINUITY_MODES`、时间轴校验、排产接续源解析、Worker 参考装配、`compile_mv` 的该模式条款、前端类型与下拉、相关测试断言；界面下拉按「默认首选 → 备选」排序并标注，`AGENTS.md` §3.3 登记表新增该唯一事实与唯一参考装配点一行。

整条重出：时间轴 revision 6（seg-01 `independent`，seg-02–09 全部 `tail_context`），批次 `6e9ae624-19be-4dc1-932a-8ff267d8c5fd`，9 段全部 PASSED（238 s / 453 s / 497 s / 551 s / 547 s / 536 s / 547 s / 363 s / 358 s）。逐段量化（`evidence/final_chain/chain_metrics.json`，320×192 灰度）：8 个段界差异 2.53–14.80（均值 5.50），首 0.5 s 动作 8.50–28.73（均值 13.36），前 24 帧平均亮度 44.15–50.42（跨度 6.27）。**这批数据只说明段界衔接与段首动作，不说明画质——见 §5.10。** 新链路 9 个候选按设计需用户显式采纳（Worker 只在「该段没有可交付选择」时自动采纳，不覆盖仍有效的旧选择），已在 ④ 页面按 1→9 顺序逐段采纳；**本轮未导出成片**（用户判定画质劣化严重，导出无意义）。

### 5.10 第四轮实看复核：画质代际劣化（严重，未解决）

用户实看后判定：**逐镜亮度变暗与画质劣化依旧严重，到最后一镜已完全模糊**，怀疑是复用上一镜尾帧导致的代际劣化，要求重新评估接续策略。**用户实看的对象就是浏览器 ④ 阶段「同步播放母带 + MV」里刚采纳完的新链路（组合接续 `tail_context`）**，因此组合接续被主观观感直接否定，而不是「尚未验证」。

**对我先前结论的更正**：§5.9 的「衔接良好」只量了段界差异与每段前 24 帧亮度，**完全没有清晰度指标**，因此不能用来支持画质结论；我在第三轮把默认接续改成 `tail_context` 时，只验证了「首帧钉住 + 段首不停滞」，没有验证画质是否可接受。

客观清晰度数据（`drive/sharpness.py`，640×360 灰度拉普拉斯方差；同一口径）：

| 链路 | 锚定段 seg-01 首帧 | 接续段首帧范围 | 接续段中段范围 |
| --- | --- | --- | --- |
| 新链路 `tail_context`（批次 6e9ae624） | **379.0** | 87.3–167.8 | 129.0–186.9 |
| 旧链路 `video_context`（批次 74e984a7，不钉尾帧） | 285.5 | 79.5–179.6 | 96.7–175.9 |
| 旧链路 `last_frame`（批次 d15c6105） | 80.4 | 49.6–93.6 | 61.4–103.6 |

读法与边界：

- **接续段相对锚定段普遍掉到约 1/3 的高频能量**；而且不钉尾帧的 `video_context` 掉得一样多，所以「钉尾帧」是可疑主因，但这个指标**还不能证明它是唯一原因**。
- 段内本身也在掉（`tail_context` 链的 seg-01 首帧 379.0 → 末帧 186.3），链路会把段内损失叠加。
- 拉普拉斯方差只反映高频能量，受内容、运动模糊、景深影响，**不能替代用户的主观清晰度判断**；用户「末镜完全模糊」的观感需要更合适的感知质量指标与受控 A/B 才能定位。
- 尾帧取自**已重编码的裁剪成片**（`trim_and_strip_h3_video` 之后再抽帧），这是可验证的额外一代压缩损失，下一轮应优先排查。

未解决，留给下一轮：接续策略需要重新评估（候选方向：从 H3 原始输出而非重编码成片抽尾帧、尾帧先超分/锐化再作引导、限制链路长度并定期回到原始参考图重新锚定、对比「不钉尾帧」与「钉尾帧」在感知质量上的差异）。本轮按用户指令停手，不做新的策略改动。

---

## 6. 范围与约束的遵守情况

- **七阶 / 四阶**：核心 `shine/worker.py`、`manual4/*`、`director/*` 零改动；共享代码只动了 `platform_gpu.py`（新增 MV 死渲染器证明）、`comfyops/handoff_startup.py`（`release_dead_renderer_lease` 新增 `mv:` 分支，其余分支未动）与 `project_deletion.py`（MV 租约 owner 的匹配）。
- **H3 原生能力**：H3 原生音乐驱动、Audio Lock（`latent_mask`）、镜内 CUT 与表演能力均未改动；图编译、提示词编译器版本与冻结请求未改。
- **没有牺牲音画同步或母带音质来解决视觉接续**：P1-01 的处理是保持冻结映射、把实测切点降为审片证据；三档交付的采样率、声道、时长与无损 PCM 核验全部保留。
- **没有新增**检查链路、状态同步字段、小门禁、整备阻滞或重复操作入口：新增的三列（`production_facts_json`、`seam_analysis_json`、`selection_facts_sha256`）是冻结事实与证据，不是为同步旧状态而加的状态；放弃未知结果复用既有 `controlRun(cancel)`；GPU 等待复用 Worker 自身轮询与既有租约台账。
- **明确不建设**的清单（多人对唱、多表演轨、舞蹈编排、RelayVSR X2 接入、新口型评分、新质检引擎、新环境与资源管理体系、无关重构）均未触碰。

---

## 7. 剩余限制与未验证项（如实记录）

**本轮修复带来的行为变化（升级影响）**

1. **已有 MV 项目的旧候选需要一次明确采纳**：收尾前生成的候选没有冻结制片事实，升级后裁决为 `superseded`（「未冻结制片事实」），不能默认进入成片。用户在 ④ 阶段对每段点一次「确认采纳」即可恢复可交付；接续段随上游的采纳自动恢复，无需重拍。这是有意的：系统不知道旧候选是不是按当前事实生成的，只能由用户确认。
2. **显卡台账未清空时 MV 批次只等待、不失败**：此前 `GPU_RECONCILE_REQUIRED` 会让批次失败，现在批次留在队列，直到 Worker 的对账 tick 证明死渲染器已释放，或用户在基础配置里关闭本机后台并释放显存。
3. **失败批次里未提交的任务记为失败**（`MV_RUN_FAILED_BEFORE_SUBMIT`），不再显示排队中。

**仍然存在的限制**

4. **排队原因不在 MV 页面显示**：显卡被占时批次显示「排队中」，占用方要在基础配置的显卡状态里看。
5. **`NEEDS_REVIEW` 只能放弃、不能找回结果**：系统不会重投，也没有把 ComfyUI 里已完成的任务结果重新挂回任务的入口；用户需自行在 ComfyUI 核对后重拍该片段。
6. **生产阶段不比对母带权威哈希**：切片驱动音频时读取磁盘上的母带文件，不与冻结记录比对；母带若在生产前被改写，会在交付时被 `MV_MASTER_HASH_MISMATCH` 拦下（不会产出错误成片），但那次生产的显卡时间已经花费。
7. **有损母带（MP3/AAC/Opus）不做逐样本 PCM 核验**：记录如实写 `pcm_verified = false`；无损母带（WAV/FLAC）才要求逐样本一致。
8. **`start_mv_production_run` 的服务端并发双击竞态未处理**（界面已用忙碌态禁用按钮）；**失败的批次仍不可恢复**；**「全曲一键开拍」仍重排全部段落**，链上某段失败时其下游以 `MV_CONTINUITY_SOURCE_UNAVAILABLE` 失败。均为既有行为，未改动。
9. **`add_guide` 音频引导**：本轮未做真机实拍，沿用上一轮的 `not_verified`。`last_frame`（已删除）/ `video_context` / `tail_context` 三种接续已在本轮真机同镜对比（§5.9）。
10. **组合接续钉住的是构图，不是逐像素**：实测段界差异 8.77（`last_frame` 为 4.48），首帧由模型按尾帧重绘，细节（发丝、纹理、压缩噪声）不保证一致；它是「不重新构图」而不是「逐像素续帧」。另外该模式比只给视频上下文多带一张参考图，单段渲染 465 s vs 444 s（约 +4.6%），显存吃紧时会更早触发 LowVRAM 注意力。
11. **已保存时间轴里若仍有 `last_frame` 段，升级后无法保存或重拍**：`last_frame` 已按用户裁定从可选模式中删除，时间轴保存会判 `MV_CONTINUITY_MODE_INVALID`；这些段需先改成组合接续（首帧与段首动作都更好）。日常数据目录按规矩本轮未读取，无法确认是否已有此类时间轴。
12. **RelayVSR X2 同步超分**仍未接入 MV 交付（`upscale.applied = false`），本轮明确不建设。

**工具链问题（未修改，仅记录）**

13. `run_backend_shards.ps1` 收尾按目录名字符串排序判断「最近一次」，并按 `-KeepRuns`（默认 1）删除旧轮。测试根里存在非标准命名的 `shards-relayvsr-20261207-090129` 时，字符串序排在所有 `shards-2026…` 之后，参与「最新」判定；本轮首次全量（11:54–12:08，第 6 分片 exit 1）的日志目录在第二次全量的收尾阶段被当作旧轮移除（第二次运行日志记录 `old runs removed: 3 (kept latest 1)`），失败原文已不可得。第二次全量（12:09–12:25）同定稿代码 8/8 通过，其日志目录 `shards-20261210-120956-590` 保留为本轮证据。该脚本属于测试工具链，不在本轮建设范围内，未修改。

**未验证**

14. **主观声画艺术验收（`PENDING_USER_ACCEPTANCE`）**：本轮真机验证了帧数、音画映射锁定、母带 PCM 一致、切点证据与交付哈希；演唱口型、动作自然度、运镜审美与听感需用户亲自在 ④ 阶段「同步播放母带 + MV」或成片文件中审看，本报告不据此宣称艺术通过。
15. **有损母带（MP3/AAC/Opus）的真机交付**：本轮真机母带为 WAV；MP3/FLAC/WAV × 三档交付由 `test_mv_closeout_p104_master_hash.py` 的真实 FFmpeg 用例覆盖（19 项通过），未在本轮真机上重复。
16. **3–5 分钟完整长歌、多人对唱、多表演轨、舞蹈编排**：本轮真机为 14.39 s 短曲 4 段与 60 s 曲 9 段；计划内不建设的能力沿用 `not_verified`，不因软件测试通过而改口。
17. **`start_mv_production_run` 的服务端并发双击竞态、失败批次的恢复入口**：仍为既有行为，本轮未建设、未在真机上重复验证（界面以忙碌态禁用按钮）。

**已裁定、留待下一轮（本轮未建设）**

18. **把组合接续复用到七阶与四阶，替代那两条线的尾帧接续模式**：用户裁定方向与范围——七阶只改**纯尾帧延续**边界（`boundary_kind=continuous`），`internal_cut`（镜内硬切 + 0.5 s 预滚）保持现状（它本来就是用真实硬切遮掉静帧起步）；在本轮 MV 收尾后单独开一轮建设。已核实的可行性与收敛方案：
    - 两条线的图入口 `foundation/h3.py::compile_h3_ref2va_graph` → `comfy/graph_compiler.py::compile_ref2va_workflow` 本就同时接受图片参考、视频参考与首帧引导槽位，**无需新图**；
    - 七阶 `last_frame` 目前只绑定一张尾帧 PNG（`services.py::make_render_request` 的接续绑定只追加一个 `continuity_derivative`），视频参考仅存在于 `same_scene_cut` 的 `prev_tail` 槽位，而 `media/continuity.py` 已支持按 `role_slot` 派生与复用，扩槽位即可；
    - 四阶 `manual4/worker.py` 已有尾帧 PNG + 引导槽位与同场景连续性视频片段，但没有「引导槽位 + 连续性视频」并存的用例（`test_p7_video_reference.py` 证明的是连续性视频槽位不与用户槽位冲突、不带原声）；
    - MV 的曝光归一化（`mv/worker.py` + `mv/timeline.py::sample_mean_luma`）是 MV 独有，七阶/四阶只有提示词层面的色彩连续；
    - 落地按三原则收敛为 `foundation/h3.py` 的唯一「组合接续参考构造」执行者（尾帧 PNG 引导槽位 + 上下文片段 + 曝光归一化），MV 改为调用它并删掉自己那一套；参考上限冲突时具名拒绝（`STRATEGY_BLOCKED`），绝不静默丢参考；已冻结请求与已产出镜头不变，只影响新渲染。
    - **本轮未改任何七阶/四阶代码。**

---

## 8. 清理与交还记录

- **隔离验收栈**：**仍在运行**（API `127.0.0.1:8018`、Web `127.0.0.1:5188`、Supervisor `8798`；`/health` 200、Web 200），因未获停机指令而未停。显卡租约 0 条 ACTIVE。停止命令：`backend\.venv\Scripts\python.exe scripts\stop_shine.py --data-dir F:\ShineTest\acceptance\20261210-mv-closeout\data`。
- **测试根清理**：按用户「出片后停手」**未执行**。演练（`scripts/clean_test_workspace.py --work-root F:\ShineTest`，默认演练）结果：可删约 **13479.6 MiB**，其中 `shards-20261210-180217-720` 2171.4 MiB 与 `shards-20261210-181530-615` 6032.7 MiB 是中断/失败分片保留的 `bt-*`。执行命令：`scripts/clean_test_workspace.py --work-root F:\ShineTest --apply --prune-links`（先演练复核再执行）。
- **保留的证据与成片**：`F:\ShineTest\acceptance\20261210-mv-closeout\evidence\`（`final_chain/` 逐段抽帧与 `chain_metrics.json`、`ab_tail_context/` A/B 抽帧、`asr_probe.log` / `asr_windows.log`、UI 截图、`watch-*.log`）与 `data\`（新链路 9 段成片文件与隔离台账）。
- **日常配置交还**：仓库根 `.env` 的 SHA-256 仍为开工基线 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`（未被本轮任何操作改动）；日常数据目录 `D:\Shine\data` 全程未写入（本轮仅按用户明确指示**只读**复用其 qwen_asr 引擎与模型包做前奏起唱点分析）；日常栈开工时即离线、全程未启动。
- **本轮未做的收尾项（如实）**：未导出新链路成片（用户判定画质劣化严重）；未重跑最终 8 分片取 8/8（§4.3）；未执行测试根清理；未停隔离栈。

---

## 9. 提交记录

- 分支 `main`，主仓原地检出，按明确路径 `git add`（未使用 `git add -A`），普通 `git push`（未 `--force`）；用户已明确授权本次 commit + push。
- 提交标题：`feat(mv): 组合接续成默认并删除 last_frame，交付端曝光对齐与 MV 收尾修复`。
- 入库路径：
  - 规范与文档：`AGENTS.md`、`docs/acceptance/ACCEPTANCE_20261210_SHINE_MV_STUDIO_V1_CLOSEOUT.md`
  - 后端：`backend/shine/mv/{__init__,delivery,driver,models,service,timeline,worker}.py`、`backend/shine/h3/compiler.py`、`backend/shine/comfyops/handoff_startup.py`、`backend/shine/platform_gpu.py`、`backend/shine/project_deletion.py`、`backend/alembic/versions/f180f0010012_mv_closeout_frozen_facts.py`
  - 测试：`backend/tests/mv_closeout_support.py`、`backend/tests/test_mv_closeout_p101_av_sync.py`、`test_mv_closeout_p102_candidates.py`、`test_mv_closeout_p103_gpu_wait.py`、`test_mv_closeout_p104_master_hash.py`、`test_mv_closeout_p205_lifecycle.py`、`test_mv_exposure_alignment.py`、`test_mv_master_probe_utf8.py`、`test_mv_tail_context_continuity.py`、`test_mv_m1_driver.py`、`test_mv_m2_pipeline.py`、`test_alembic.py`、`test_global_workflow_name_migration.py`、`test_migrations_windows.py`
  - 前端：`frontend/src/mv/{MVStudioApp.tsx,api.ts,mv.css}`、`frontend/src/test/mvStudio.test.tsx`
- **未入库**（保持未跟踪）：`.tmp-facts/`、`docs/HANDOFF_20261205_STORYBOARD_BLOCKED.md`、`docs/PLAN_20261208_DIRECTOR_STYLE_INTERNALIZATION.md`、`docs/PLAN_20261208_LOCAL_H3_DIALOGUE_SFX_SEPARATION.md`。
- 提交哈希以 `git log` 为准（写入本报告时提交尚未生成）。
- **重要**：本次提交把 `MV_DEFAULT_CONTINUITY_MODE` 设为 `tail_context` 并删除了 `last_frame`，但用户第四轮实看已判定该策略画质劣化严重（§5.10），**默认接续策略处于待重新评估状态**，下一轮可能需要回退或改写；提交说明与交接提示词均已标明，不得当作定论。
