# MV 歌词逐句时间对齐与演唱者绑定 —— 实施报告

> 日期：2026-12-12
> 范围：方案 `docs/plan_20261212_mv_lyrics_alignment_singer_binding_v1.md` 的 P0–P6 建设与收尾。
> 口径：本报告只写实际跑过的结果。没跑的写 **NOT RUN**，没定位的写「原因未定位」，
> 拿不准的写「未验证 / 未校准」。分层报告见
> `docs/ACCEPTANCE_20261212_MV_LYRICS_SINGER_BINDING.md`；本机证据留在
> `<测试根>\acceptance\20261212-mv-lyrics-binding\evidence\`，不入库。
> 代码基线：`main`，接手时 HEAD `e07b5c91b5bb700ee97732d1fc5172ae366a349d`；
> 本轮全部成果在工作区，提交范围见 §9。

## 1. 这一轮把什么做成了

一句话：**母带解码样本是唯一时钟 → 后台给出歌词逐句时间与声部候选 → 用户在原排片页试听、修正、一次映射到画面角色并采用 → 原时间轴 revision 落库 → 原 `H3PromptCompiler.compile_mv` 按明确人物分工出提示词 → 原 Worker 与本地 H3 生产 → 原母带封装成片。**

没有新增产品门禁、没有第二套调度器、没有第二个提示词出口、没有新的分析就绪票。
增强能力缺失、失败或声部未知时，原手动 MV 制作完全不受影响。

## 2. 唯一事实 / 裁决 / 执行者（与 `AGENTS.md` §3.3 登记一致）

| 事项 | 唯一位置 |
| --- | --- |
| 音频时间 | `MVMusicMaster` 的解码样本坐标；一切区间为 `[start_sample, end_sample)` |
| 后台任务台账 | `AgentTaskRecord`（`role_id="mv_audio_analysis"`），resident Worker 领取 |
| 机器建议 | `MVMusicAnalysis`（按完整输入身份 `input_sha256` 关联，`source_task_id` 唯一） |
| 用户采用的歌词与声部 | `MVTimelineRevision.music_performance_json` |
| 画面表演意图 | `MVSegment.performance_plan_json` |
| 采用与投影 | `mv/service.py::save_timeline_segments`（一次事务）→ `resolve_mv_performance` → `_segment_performance_facts` |
| 候选是否仍有效 | `mv/service.py::_CandidateScope.verdict`（唯一裁决口，未新增第二处） |
| H3 演唱合同 | `H3PromptCompiler.compile_mv`；新行为只进 `shine-h3-mv-compiler/1.4.0` |
| 物理窗口投影 | `mv/lyrics_alignment.py::project_master_span_to_render_window`（含 `trim_start_frame`、预热、padding、`latent_hold` 39 帧保留区） |
| 本机模型阶段 | `ResourceScheduler` + 受管 SDK 子进程（复用 `voiceops` 的 `align` adapter） |
| 最终音轨 | `mv/delivery.py::mux_mv_with_master(expected_master_sha256=…)`，母带哈希为准 |

## 3. 数据与版本

- 迁移 `f180f0010016`（`backend/alembic/versions/f180f0010016_mv_lyrics_singer_binding.py`）只加可空列，不建平行表：
  `mv_music_analyses.{source_task_id,input_sha256,schema_version,report_json,derived_artifacts_json}`、
  `mv_timeline_revisions.music_performance_json`、`mv_segments.performance_plan_json`，
  外加 `source_task_id` 唯一索引（同一任务的成功输出不重复入库）。
  `downgrade` 在已采用数据或任务引用存在时**拒绝执行**并报出被拒的列与行数。
- 旧作品列全为 NULL，保持原语义；只有用户主动采用增强方案后才进入新合同。
- 编译器版本：`1.3.0` 的既有文案**逐字节保留**（用户已批准作为历史输出），
  明确人物演唱分工走新占用的 `1.4.0`；已发布版本按版本重放。

## 4. 算法模块（只做分析，不排队、不批准、不写主素材）

| 模块 | 职责 | 明确不做的事 |
| --- | --- | --- |
| `mv/lyrics_alignment.py` | LRC 解析（offset、多标签、元数据、重复句 occurrence、越界告警）、中英混合规范化与可回溯 token 位置、长歌分块、词→句聚合与异常标记、母带样本↔渲染窗口投影 | 不改歌词原文、不翻译、不把下一句起点当句尾 |
| `mv/singer_analysis.py` | 短窗 embedding → 聚类、拒判、多声部候选、簇迁移建议、同曲锚点比对 | 不做真人身份识别、不由音高推性别、不自动采用 |
| `mv/audio_analysis.py` | 在既有 `AgentTaskRecord` 上推进分离/ASR/对齐/embedding 阶段，租约覆盖阶段、写回校验版本、崩溃恢复、分离缓存、分离延迟实测 | 不另建队列、不另起 HTTP 服务 |

## 5. 表演投影与编译器

- `resolve_mv_performance` 把两件不同的事实分开：**谁客观在唱**（采用方案的 `vocal_spans`）与
  **这一镜里谁动嘴**（段落模式 + 该镜 `performance_plan`）。
  - `singing`：在画内且被指派的角色对口型；画外的人只是「音轨上还有一个声音」。
  - `narrative` / `dance`：采用的声音一律留在画外，只有该镜显式指派区间才对口型。
  - `plate`：空镜永远不对唱，即使有显式指派。
- 编译器 `1.4.0`：演唱镜的表演条款换成逐区间条款（含时码）；**非演唱镜保留原模式从句**，
  只追加「Inside this shot, …」的显式指派区间，并写明区间外无人对口型。
- 未确认声部（`vocal_role="unknown"` 或空 `singer_ids`）不硬分配任何人：
  投影给出「声部归属未确认（沿用导演提示词）」，编译器退回 `1.3.0` 的原措辞。

## 6. 前端

`frontend/src/mv/MVStudioApp.tsx`、`LyricsPerformancePanel.tsx`、`SegmentPerformanceEditor.tsx`、
`api.ts`、`mv.css`：在原四阶段排片页内完成逐句时间与声部起止编辑、添加歌手、
试听母带与分离轨、拆分与重叠、画内/画外选择、`on_screen_refs` 与分段 `singing_assignments` 编辑，
「采用并保存」一次写时间轴并回显受影响片段；普通保存不暗中采用。
已取消/废弃任务显式 `force_retry`；音轨切换用媒体元数据事件。

## 7. 模型、运行时与许可（钉住来源）

登记在 `config/deployment/mv-audio-analysis-windows-x64.json`（本轮 19/19 文件哈希核对通过）：

| 对象 | 钉住 revision | 许可 | 用途 |
| --- | --- | --- | --- |
| MelBand RoFormer（分离主权重） | `ac9b0614ab3cd7f77219e18ba494dfd93956c348` | MIT（模型卡声明） | 人声分离 |
| Qwen3-ForcedAligner-0.6B | `c7cbfc2048c462b0d63a45797104fc9db3ad62b7` | Apache-2.0 | 歌词强制对齐 |
| CAM++（`campplus_cn_common.bin`） | `e4b6ede7ce16997aff4ae69fbca1f0175e2afede` | Apache-2.0 | 声纹候选 |
| Qwen3-ASR-0.6B（复用既有） | `5eb144179a02acc5e5ba31e748d22b0cf3e303b0` | Apache-2.0 | 转写草稿 |
| `python-audio-separator` | `3f93d6c8751347da3e1d8a2e63897cc18fb8a636`（0.49.1） | MIT | 分离 adapter |
| `beartype` | 0.18.5 | MIT | 运行时依赖 |

上游源码 revision：Qwen3-ASR `7c6daf77a2421100f5fb066495372c00129d39ff`、
3D-Speaker `065629c313eaf1a01c65c640c46d77e61e9607b4`。
权重不随安装包分发；分离轨仅供分析与试听，H3 驱动与成片继续用原母带。

## 8. 实测指标（样本量与标注局限一并写出）

### 8.1 P0 真音频（单曲，44.1 kHz 立体声，12,895,938 样本 ≈ 292.4 s）

来源 `evidence/p0-audio-real-audit.json`、`p0-real-full-report.json`。

- 能力就绪：READY，模型文件 19/19 齐备，ASR 复用既有整备。
- 分离：MelBand（`cuda:0`），产出 vocals.wav；**分离延迟无法可靠测量**（估计 0.0 ms，置信 2.45，
  `needs_manual_sync=true`），界面与报告都要求人工对时——这是**如实标记**，不是假定同步。
- ASR / ForcedAligner：CPU 各 5 块，全部 completed；19 句均有区间，6 句无自动异常、13 句异常。
- 声纹：324 窗 CAM++。
  - 旧算法（允许重叠样本共享同一窗）：76 簇、221 窗接受、103 窗不确定、100 窗疑重叠，自动覆盖 **64.82%**。
  - 新算法 v1.2（评估窗与提供证据的窗不共享样本，无法确认即拒判）：**29 簇、59 窗接受、265 窗拒判、17.45% 覆盖**。
  - 结论：**在真实歌上自动声纹覆盖率远低于方案 §16.3 的 70% 目标**，拒判是正确行为而不是缺陷。
    覆盖率口径必须与准确率一起报告，否则全拒判会得到虚高准确率。
- 人工听辨标注的三段真值上，新算法分别留 **1.3 s / 5.96 s / 3.0 s** 为未知；
  旧算法把 21.08–22.38 s 的人声低音段判给了另一角色（用户听辨确认是本人）。
- `leakage_ratio` 阈值 0.78：抽到的 12 个真值窗**无一触发**，样本量不足以校准强伴奏，阈值**原样保留**。

### 8.2 分离延迟符号验证

用已知偏移的 PCM 在 44.1/48 kHz 验证 `+4096` / `-3072` / `0`：
实测延迟与真实偏移符号一致、样本数一致、置信 8.34–8.38、`reliable=true`。
真实歌曲的偏移估计为 0 但置信仅 2.45，**按不可靠处理**。

### 8.3 长歌分块

315 s 真实音频在 Worker 分块回归下通过（模型替身 + 真实 FFmpeg）。
**> 5 分钟真实歌曲的整曲模型效果：NOT RUN**——本机只有一首歌（292.4 s）。

### 8.4 声纹覆盖率的局限声明

只有 1 首有权使用的真实歌曲、1 位歌手对唱、无多首独唱/轮唱/和声/>5 分钟样本。
本节所有指标都是**单样本**结果，**不构成对任意歌曲的准确性声明**；
方案 §16.3 的阈值指标在没有多歌样本时保持 NOT RUN。

## 9. 本轮实际验证（接手后跑过的命令与回执）

### 9.1 定向回归与新增反例

| 项目 | 结果 | 回执 |
| --- | --- | --- |
| 12 个 MV / 生命周期相关模块 | 203 例全绿，退出码 0 | `<测试根>\manual\20261212-mv-lyrics-dev\pytest-check1.log` |
| 本轮新增 `backend/tests/test_mv_lyrics_singer_binding_matrix.py` | 13 例全绿，退出码 0 | `manual/20261212-mv-lyrics-dev/pytest-matrix-final.log`（收尾时重跑一次） |

矩阵用例逐条对应方案 §16.2 的剩余反例：画内主唱 / 画外声音 / 纯画外 / 和声、句内换人、
未确认声部不硬分配、非演唱镜保留原模式从句、空镜永不唱、`latent_hold` 39 帧保留区守卫、
无关修正不使无关镜失效、替换上游候选使接续镜 `dependency_broken`（独立镜不受影响）、
文件归属与删除作品全链（`_referenced_paths` 覆盖 MV 媒体；`delete_project` 后本作品目录消失、
另一作品目录保留、MV job 行归零）。

### 9.2 全量回归

| 项目 | 结果 |
| --- | --- |
| 后端全量（8 分片，`run_backend_shards.ps1 -WorkRoot F:\ShineTest -Shards 8`） | 见 §9.5 |
| 前端 `vitest run` | 116 文件 / 625 例通过 |
| 前端 `tsc --noEmit` | 退出码 0 |
| 前端 `npm run build` | 退出码 0（仅 >500 kB chunk 警告） |
| Alembic（隔离 scratch 库） | `upgrade head` → `f180f0010016`；`current` → `f180f0010016 (head)`；`check` → “No new upgrade operations detected”，三项退出码均为 0 |
| `generate_shine_copilot_contracts.py --check` / `generate_copilot_knowledge.py --check` | 两项退出码 0：`contracts ok: app=2.2.0 actions=40 knowledge=22 discovered=498` |
| Ruff（全部改动路径） | `All checks passed!`，退出码 0 |

### 9.3 真实审片校准（当前源码、真实模型调用）

本轮改动了 `client_review_identity()` 钉住的 27 个文件中的 13 个
（`shine/worker.py`、`shine/comfyops/handoff_startup.py`、`shine/quality/*`、`shine/schemas.py`、
`shine/comfyops/native.py` 等），按 `AGENTS.md` §3.2 的红线必须重做真实 VLM 正负校准并发布新修订。

- 当前源码身份 `2c8656284c2ffecad12d11b08a6b1970c49f4f160e7fc8214ef7494886a31336`；
  接手时（HEAD `e07b5c91`）身份 `4fe32e22ed9945adcad0536a12c2e54eb3e721c6ee96e17492efe045f3474d87`。
- **旧证据不可复用**（`evidence/client-identity-staleness.json`）：把真实已发布修订的绑定换成旧身份后，
  `native_errors` 返回 `NATIVE_REVIEW_CLIENT_CHANGED`；换成当前身份则错误列表为空。
- VLM 真实校准（`qwen3-vl-8b-fp8`，受管审片运行时，端口 8116）：
  - 正样本（`xiangji-B1_est_standoff-d379fd58.mp4` 三帧 + 七字段风格）：`passed`，置信 0.98，0 条 finding；
  - 负样本（`study-A0_est_anchor-1562c47e.mp4` 三帧 + 明显矛盾的风格）：`failed`，置信 1.0，15 条 finding；
  - 两次调用都进入真实调用台账：`role_id=model_call:VLM:review`、`status=COMPLETED`，
    `is_mock / provider_is_mock / result_is_mock` 全为 False；
  - 新修订 `257a8a6e-1208-4d4d-b22b-f87d0b740abb`，sha256 `06ec29c183b0e968d2f11276e4d40f5701b9fd7acf05f91579108dfc769a5d95`，
    状态 **PRODUCTION_APPROVED**。
- ASR 真实校准（`qwen3-asr-0.6b`，端口 8117）：
  - `xiangji-B3_reverse_plate-ada6a481.mp4` 的台词精确匹配「那便看你的刀快不快。」；
  - `xiangji-B2_left_plate-696f9fed.mp4` 的转写为「今日相机四前，绝不后退半步。」，
    与剧本「今日香积寺前，绝不后退半步。」**不一致**，如实留档，不做归一化掩盖；
  - 新修订 `0bc54428-7386-49bb-9e80-d19260637dbd`，sha256 `737c6880499c6f864b0a60fea2c71e68c3da7f56c79a38b2a626b20425b08909`，
    状态 **PRODUCTION_APPROVED**。
- 两个受管审片进程都经 `OwnedProcessGroup`（命名 Job Object）停止，取证
  `active_processes=0`、`named_members=0`、端口空闲。

### 9.4 制片计划重冻：NOT RUN

原因与影响见验收报告 §6.5；结论是本轮**没有**任何已冻结制片计划需要重冻，
且在当前隔离环境无法诚实地产出「H3_REF2VA 已 PRODUCTION_APPROVED」这一前置条件。

**用户裁定（2026-12-12）**：接受 NOT RUN 结论，文档写清即收尾，不再另起一轮真实 H3 生产。

### 9.5 后端全量 8 分片

见验收报告 §5.3。

## 10. 收尾与提交范围

- 证据只留在本机 `<测试根>\acceptance\20261212-mv-lyrics-binding\evidence\`（媒体、JSON、日志）；
  入库的只有 `docs/` 下的 `.md` 报告。
- 隔离栈停机走受管停止链；停机后逐项核对端口、租约、任务与进程归属。
- 测试根清理先演练（dry run）再 `--apply --prune-links`，只拆 junction，不进入目标目录。
- 日常环境交还：仓库根 `.env` 保持 `SHINE_DATA_DIR=D:\Shine\data`、
  `SHINE_SETUP_RECIPE=D:\Shine\data\comfyops\setup\managed_recipe.json`
  （SHA-256 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`，与接手时一致，本轮未改动），
  并用原入口「启动 Shine 工作台.cmd」复验。
- 提交：只在 `main` 提交本任务相关路径，**不推远端**。
  明确排除（保留在工作树，不进本次提交）：
  `backend/shine/asset_center/character_sheet.py`、
  `docs/ACCEPTANCE_20261212_MV_VOICE_ATTRIBUTION.md`、`docs/handoff-mv-voice-attribution.md`，
  以及 `backend/shine/mv/service.py::get_mv_workspace_overview` 中另线的「参考图按上传顺序」
  注释与 `.order_by(Asset.created_at.asc())`。

