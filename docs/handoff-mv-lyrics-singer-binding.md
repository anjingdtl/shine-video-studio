# 交接：MV 歌词逐句对齐与演唱者绑定（第三棒）

> 上一棒（ZCode）因额度用尽于 2026-12-12 中途终止。测试结果与现状以
> `docs/TEST_REPORT_20261212_MV_LYRICS_SINGER_BINDING_TAKEOVER.md` 为准，本文只负责交接。
> **全部工作都在工作区里，未提交、未推送。**

## 1. 动工前按序读完

1. 仓库根 `AGENTS.md`（唯一权威规范）与本机 `AGENTS.local.md`（本机取值）。
2. `docs/plan_20261212_mv_lyrics_alignment_singer_binding_v1.md`（方案，尤其 §6、§10、§13、§16、§19）。
3. `docs/TEST_REPORT_20261212_MV_LYRICS_SINGER_BINDING_TAKEOVER.md`（现状）。
4. `docs/ACCEPTANCE_20261212_MV_VOICE_ATTRIBUTION.md` 与 `docs/handoff-mv-voice-attribution.md`（同期人声归属一轮，compiler 与 service 的未提交改动来自它）。
5. §3.3 登记表与 `docs/AGENTS_HISTORY.md` 里对应主题的历史小节。

## 2. 三十秒版本

- 后台分析链路、表演投影、compiler 非演唱模式、接口概览都已落地；定向 21 例里 19 过 2 败。
- 两个失败大概率只是测试文件漏了两个导入（`make_wav`、`_referenced_paths`），修完复跑才能确认。
- 没做的：余下的 §16.2 用例、前端补齐、真实模型评估、隔离栈真实验收、全量回归、收尾清理、VLM 校准、提交。
- 需要用户裁决：compiler 1.3.0 的文本是否应承载同期那一轮的改动；真实歌唱样本的授权。

## 3. 写测试时踩过的坑（省时间）

- **一次只写一小块。** 整文件一次写入出过一份坏文件（语法错误、夹入无关文本）。分块写，每块先 `py_compile` 再跑。
- 能力置为 READY 后，`MVStudio` 一导入母带就会自动排队一条「无歌词草稿」分析；测试里再显式排队时，第一次 `advance` 返回的是 `mv-audio-analysis:superseded:<草稿任务>`。要么先建 studio 再打 READY 补丁，要么如实断言这一步。
- `resource_leases.owner` 有唯一约束，同一个 owner 不能加两条租约。
- `release_dead_renderer_lease` 只在会话内写，调用方要用会提交的事务包住，否则状态不落库。
- 命名 Job 的 `ActiveProcesses == 0` 略早于进程对象变为已终止；断言进程身份消失要带短轮询。
- 分片回归要传 `-KeepRuns 5`，否则本轮日志会被删。

## 4. 续作提示词（可直接粘贴给下一个 agent）

````text
你接手 Shine Video Studio 的「MV 歌词逐句时间对齐与演唱者绑定」建设。前两棒都因额度用尽中断，
这一棒要把 P0–P6 做完并交付。全程用简体中文与我交流；代码、命令、标识符保持原样。

【动工前】
在仓库 F:\ClaudeWorkSpace\projects\shine-video-studio 里，完整阅读：AGENTS.md、AGENTS.local.md、
产品基线与相关历史小节、docs/plan_20261212_mv_lyrics_alignment_singer_binding_v1.md、
docs/ACCEPTANCE_20261212_MV_VOICE_ATTRIBUTION.md、docs/handoff-mv-voice-attribution.md、
docs/TEST_REPORT_20261212_MV_LYRICS_SINGER_BINDING_TAKEOVER.md（现状，以此为准）、
对应源码、测试与 Git 历史。

【接手基线】
HEAD e07b5c91b5bb700ee97732d1fc5172ae366a349d，分支 main。工作区里全部未提交改动（25 个已跟踪文件
外加若干未跟踪文件）是前两棒积累的成果，不是垃圾：不得 reset、覆盖、回滚，不得顺手提交其他工作的
成果，只做增量。全部建设在当前主仓 main 原地进行，不创建 worktree、克隆、副本或第二套运行环境入口。
MV compiler：1.3.0 已占用，新行为只进下一个未使用 revision；表演分工已用
MV_COMPILER_VERSION_PERFORMANCE = "shine-h3-mv-compiler/1.4.0"，不得覆盖已有版本。

【任务目标】
导入原始歌曲母带 → 后台给出歌词时间与歌手簇建议 → 试听、修正、一次映射到画面角色并采用 →
原时间轴保存新 revision → 原 compiler、Worker 和 H3 按明确人物分工生产 → 原母带完成最终交付。
保留 ffmpeg_energy_v1。接入本地人声分离、Qwen ASR / ForcedAligner、CAM++ 声纹候选；重点完成独唱、
轮唱、句内换人及重叠声部的人工表达和修正。不承诺任意多人合唱全自动准确分离；未知归属必须允许拒判，
不能以音高推断男女，不能把混合声纹硬标成某一个人。

【唯一链路与数据约束】
- 母带解码样本坐标是唯一时钟。后台分析复用 AgentTaskRecord 和 resident Worker；机器建议写入
  MVMusicAnalysis；用户采用的歌词与声部写入 MVTimelineRevision；画面意图由 MVSegment 表达。
- 人物用真实资产 UUID / library version / entity_id，不持久化 Picture/Subject 标签当身份。
- H3 prompt 只从 H3PromptCompiler.compile_mv 输出；候选有效性只扩展 _CandidateScope.verdict，
  不新建审核门；模型阶段复用 ResourceScheduler 和受管子进程。
- 歌词与声部分别建模；歌词空隙不等于器乐间奏。
- 后台分析完成不得自动采用、覆盖锁定镜头、切换候选或触发重拍。局部修正只影响相关制片事实及
  真实接续依赖，不能用全歌 hash 让所有候选失效。历史母带、任务、prompt、provenance 和成片不可变。
- 分阶段：P0 核实并实测；P1–P3 migration、输入身份、长歌分块、对齐、聚合、声纹、聚类、同一后台
  任务推进（复用 voiceops align adapter 与 SDK 子进程，不另起 REST 服务或竞争调度器）；P4 原四阶段内
  完成试听、歌词时间修正、簇映射、句内拆分、多声部、画外演唱、一次采用；P5 新 compiler revision
  接收明确角色与乐句区间（处理真实 trim_start_frame、预热、padding、latent_hold 坐标，不吸附帧格、
  不改成短剧对白、不改写锁定正文、保留现行接续策略）；P6 真实验收与收尾。连续推进，不逐阶段询问。

【环境与停止】
- 基础配置是唯一整备口。增强能力缺失、分析失败、未知归属都不能阻止原手动 MV 制作；不新增分析
  小样门票、重复确认或生产灰按钮。
- 分离人声仅供分析和试听，H3 驱动与成片继续用原母带。
- 所有本机模型阶段（含 CPU）服从串行规则，GPU 忙时排队，不抢占、不报假失败。
- 阶段完成或用户停止时按记录身份核验并结束受管子进程；退出和释放不明就保留身份对账；
  不固定睡眠假释放、不盲杀陌生进程、不自动重发 UNKNOWN。
- 测试、临时脚本、日志、缓存全部进测试根；模型留规范位置，不复制进测试目录。
- 不得将日常作品作为实验库。不得上传音频、embedding 或参考声音到云端。不得执行 npm ci / npm install。
- 涉及启动配置变更前先快照；隔离栈显式设置 DataDir 和 SHINE_RUNTIME_ENV_PATH（SHINE_SETUP_RECIPE
  也要指向隔离目录）；保留日常作品、任务、媒体及配置。

【验证】
定向通过后跑后端全量 8 分片、前端测试、TypeScript、build、Ruff、Alembic、契约检查（生成器导入应用前
先隔离 DataDir）。client_review_identity 钉住的文件（worker.py、comfyops/handoff_startup.py 等）已改动，
交付前须完成真实 VLM 正负校准、新 review revision 与制片计划重冻；没做就明确写「未校准」。
真实音频质量、浏览器流程、H3 执行、技术交付、人工艺术验收分别记录；pending_review 不等于 accepted。
不得用 mock 冒充真实效果；不得用调高容差或改变错误样本预期来制造通过。

【已验证的事实】
- test_mv_lyrics_singer_binding.py 10/10 通过。test_mv_audio_analysis_lifecycle.py 11 例中 9 过 2 败。
- 两个失败：test_separation_is_done_once_per_master_and_redone_when_its_file_no_longer_verifies 与
  test_a_measured_separation_offset_is_compensated_or_flagged_never_assumed。现象是分离阶段没生效、
  回退到母带。测试报告 §4.3 记了最可能的原因（测试文件漏导入），但没复验。
- Ruff 有 6 处，全部在 test_mv_audio_analysis_lifecycle.py：4 处超长行，make_wav 与 _referenced_paths 未导入。
- compiler 1.3.0 相对接手基线逐字节一致（864 例，0 差异），脚本在测试根本轮目录的 verify\ 下。
  注意：HEAD 上发布的是 1.2.0；1.3.0 的文本已被同期人声归属那一轮改过且未提交，是否保留需要我裁决。
- 孤儿分析租约、双页签排队、取消、崩溃恢复、晚到结果、无模型可用这些路径已有用例并通过。
- 模型、运行时、目录清单等整备事实是第一棒 P0 的结论，本棒没有复核；本棒也没跑任何真实模型。

【已知未完成】
1. 修上面两个失败用例与 6 处 Ruff，复跑确认。
2. 方案 §16.2 余下用例：采用的一次事务与并发 409、锁定镜头内容不变、表演投影与编译（各模式 ×
   画内/画外/和声/句内换人/未确认，latent_hold 与 internal_cut 下的局部时间）、无关修正不使成片失效、
   参考音锚点、无歌词识别草稿路径、长歌分块端到端、文件归属与删除作品、纯函数用例、1.3.0 摘要钉测。
3. 最后三处改动（owned_process.py 挂起恢复、子进程挂起启动、孤儿租约分段数修正）之后，16 个关联
   模块没有复跑。
4. P4 前端（第二棒读代码得出的问题，未修也未复核）：表演计划类型里有后端合同不存在的字段
  （explicit_listeners、span_overrides），cast_migration_suggestions 字段名与后端不符；载入建议时只要有
   一个区间被用户改过就丢掉其它机器区间；声部区间起止不可编辑；缺歌词行歌手标签与新增歌手；采用后
   没有影响范围反馈；对 ABANDONED / CANCELLED 的重试没传 force_retry；试听切换用 setTimeout；
   前端目前没有任何界面产出 singing_assignments 或 on_screen_refs。改完跑 vitest、tsc、build。
5. 真实音频模型评估：需要我提供或授权有权使用的真实歌曲（独唱、轮唱、和声、超过 5 分钟各若干）。
   另有两处未验证：measure_separation_delay 的符号约定；leakage_ratio 阈值 0.78 是否会把强伴奏里的
   正常人声窗大量拒判。阈值须用真实样本校准并公开理由。
6. P6：隔离栈上真实浏览器、真实 H3、母带交付（方案 §16.4 的独唱与轮唱两条短 MV）。
7. 全量回归、Alembic、契约 --check、test_offline_e2e；单独复跑
   test_managed_startup.py::test_first_close_fence_refuses_a_service_that_is_not_pristine[not_pristine]。
8. VLM 校准。
9. 收尾：停隔离栈；clean_test_workspace.py 先演练后 --apply --prune-links（验收轮次 data 目录里有
   指向日常 comfyops 的 junction，只能拆链接）；恢复日常配置并用「启动 Shine 工作台.cmd」复验；
   写实施与验收 MD；AGENTS.md §3.3 登记新的事实/裁决/执行者。
10. 全部做完后按明确路径 git add 并 commit；未经我明确指示不推远端。

【我的偏好】
要根因解法，不要折中菜单。遇到失败先定位、修复、复验，普通实现选择自行判断，不反复确认。
证据如实：没跑的写 NOT RUN，拿不准写「未验证」。

【交付】
完成的功能与操作路径；migration、模型/运行时固定版本与上游许可记录；测试命令与结果；模型指标；
真实 H3 与人工审片证据；所有 FAIL / PARTIAL / NOT RUN / UNKNOWN / 未校准项；隔离栈、进程、租约、
测试产物及日常配置的交还状态；实施与验收 MD 以及续作提示词。只把 MD 报告写进 docs，
媒体、截图、日志和 JSON 证据留在测试根。
````
