# H3 表演精控与分档语速验收

2026-11-30 · `shine-h3-compiler/2.11.0`

**代码离线回归通过，8 镜真机技术交付通过。对白完整性待听审，句间闭口和高潮平起部分达成。**

按 [V1.1 方案](../plan_20261130_h3_acting_pacing_v211.md) 在本机 `main` 原地实施。方案基线为 `9e884f6`，实际检出为直系后继 `61d21c3`。开工时核对了方案所列六个业务文件，它们在两个 commit 间内容一致。

## 代码与离线验证

| 验收项 | 证据 |
| --- | --- |
| 三处语速同源 | `speech_rate_for_energy()` 统一提供 `4.6 / 3.5 / 4.2` 字/秒。29 字 `erupt` 用例通过文学验时、机械排时和落镜评审。同一条台词改为 `calm` 后，文学与落镜均按慢档给出具名拒绝。独立用例覆盖同镜内切前后的不同节拍。 |
| 正向表演 | 表演导演与 Phase 2 Stage B-2 共用平起点、逐窗递进、逐句表情锚定和 `pauses with lips pressed closed` 的提示词。编剧和排镜提示读取同一个语速映射。 |
| 编译版本与合同 | 从 `9e884f6` 加载已发布编译器，逐项比较 18 个历史版本 × 11 组输入的完整编译结果，198 组一致。`2.10.0` 的 11 条 prompt SHA-256 另外固化在回归测试中。`2.11.0` 清洗时间轴动作与表情，确认保留 `<d>` 台词、前置 4D 声线、角色定妆图优先和默认 `non_diegetic_music = N/A`。 |
| 正反打覆盖 | 4 镜站桩加 1 镜 `erupt` 仍返回 `MISSING_REVERSE_ANGLE_COVERAGE`。单人主导且具备 8 秒高潮特写时可豁免单一机位判定。覆盖测试同时检查 75% 边界、8 秒下界、机位与节拍类型，以及双人交替反例。 |

现行镜头时长为 4–15 秒，正反打裁决适用于至少 3 镜的场次。按这两条约束，单镜占比的上界约为 65.2%（15÷23）。75% 分支通过独立裁决用例覆盖，整体镜头时长仍由原有门禁裁决。

- 新增 [专项回归](../../backend/tests/test_h3_compiler_v211_and_pacing.py) 38 例全部通过。连同 2 个更新后的既有契约用例，定向复跑 40/40。
- 后端全量通过 `run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8 -KeepRuns 100` 执行。最终 338 文件、4,173 例纳入运行，8/8 分片退出码为 0，无 `FAILED` / `ERROR` 标记，墙钟 749.5 秒。日志归档为 `shards-20261130-211952-274`。首轮发现两条旧提示词断言，定向复跑通过后执行了这轮全量回归。
- `tsc --noEmit` 和 Vite 构建通过。Vitest 默认进程池遇到 `Worker exited unexpectedly`，以 `--no-file-parallelism --pool=threads --maxWorkers=1` 复跑，101 文件、539 例通过。
- 修改文件 `ruff check`、`git diff --check`、Copilot 契约与知识清单 `--check` 通过。Alembic 单头 `f180f0010010`。全仓 Ruff 有 154 条既存诊断，涉及 20 个与 `61d21c3` 无 Git 内容差异的文件。

## 真机样本与参数

隔离作品 `4c261c80-f235-41ff-bab3-ccb877341553` 使用一组专为本轮编写的对白与表演样本，复用两张仓库验收素材作为 Ref2VA 定妆参考。文学验时、机械排时、落镜评审和最终 `2.11.0` 编译均经过现有实现。表演分窗使用固定输入，以便复核时间和 prompt 行为。

RTX 5080 通过既有本地 MiniMax-H3 / ComfyUI `h3-ref2va-int8-convrot` 配方执行。整备任务 `setup-382702568d3f` 已完成运行合同验证，预检待下载量为 0。8 镜串行生产批次 `6d7a6f2b-c1d4-40a3-94e4-32305f83ebb5` 于全量回归通过后提交。固定选项为横屏 `0.5×`（`672×384 @ 24 FPS`）、`pdd8`、`second_pass.enabled=false`、`upscale.enabled=false`。

| 镜头 | 节拍 / 分档 | 计划 / 实际时长 | 验收焦点 |
| --- | --- | ---: | --- |
| S01 | `calm` / 3.5 | 4.0 / 4.458 s | 双人静默与定妆参考 |
| S02 | `calm` / 3.5 | 5.6 / 5.874 s | 慢档整句与 4.83 s 后的闭口 |
| S03 | `pressure` / 4.6 | 4.5 / 5.166 s | 快档质问与句尾余量 |
| S04 | `turn_pause` / 3.5 | 6.1 / 6.583 s | 两句对白，计划 2.55–3.55 s 句间闭口 |
| S05 | `erupt` / 4.6 | 8.5 / 8.706 s | 29 字台词，计划 1.00–7.42 s，平起到爆发再收尾 |
| S06 | `aftermath` / 3.5 | 5.0 / 5.166 s | 双人同框中的说话人和沉默听者 |
| S07 | `turn_pause` / 3.5 | 4.0 / 4.458 s | 无对白，来源时间轴含被清洗的否定短句 |
| S08 | `aftermath` / 3.5 | 4.8 / 5.166 s | 慢档收束与句后余韵 |

## 真机结果

**技术交付通过。** 21:32:43 至 21:48:29，8 镜各一次真实尝试，均为 `PASSED`，批次 `COMPLETED / RELEASED`。逐镜核对了 ComfyUI 回执、实际提交图哈希、冻结 prompt 与产物 SHA-256。8 张实际图均为 `PDD 8 steps`，`SamplerCustomAdvanced` 各 1 个，显示尺寸均为 `672×384 @ 24 FPS`。8 条 prompt 保有角色定妆图优先句，`non_diegetic_music` 均为 `N/A`。每个分片和合成件的音视频流均经 FFmpeg 完整解码。

交付单 `f1db3ea9-1aec-4835-acfe-97d1f1f304ba` 为 `DELIVERED`。成片产物 `5fa36d3b-865b-407a-b4d7-8319195682c3` 为 45.604329 秒、1,094 帧、6,352,821 字节，SHA-256 为 `03cec660b3dce5b01cd8b1600ba244579ee5e188fd02fd4e0f1b89fa8348331c`。本机文件为 `<测试根>/acceptance/20261130-h3-acting-pacing-v211/evidence/media/h3-acting-v211-8shots.mp4`。[逐镜执行与产物档案](../evidence/20261130-h3-acting-pacing-v211/real-h3-audit.json)

| 检查项 | 结论 | 样片观察 |
| --- | --- | --- |
| 快慢档的对白完整性 | `NEEDS_REVIEW` | Windows 本地中文 ASR 对校准语音已出现同音错字。S02–S06 的样片转写置信度低于 0.14，S08 未取得转写。吞字及加词尚无可靠的逐字结论。 |
| 句间停顿和闭口收尾 | `PARTIAL` | S04 在 3.05、3.45 s 的抽帧闭口，2.65 s 仍张口。计划第二句 5.38 s 结束，5.75 s 仍张口，6.50 s 已闭口。S03 与 S08 也在各自计划的句尾后抽到张口。 |
| 否定式短句误念 | 编译检查 `PASS`，音轨抽查未检出 | S07 的 `don't say anything` 和 `never speak` 均从实际提交图清除，整镜零 `<d>`。本地 ASR 在 S07 未检出语音，抽帧可见闭口。 |
| 高潮特写的递进 | `PARTIAL` | S05 在 0.16 s 已闭口但眉间微蹙，0.65 s 眉眼收紧，2.00–5.90 s 有发声口型与前倾，7.75 s 恢复闭口。能看到蓄力到释放，开头的放松程度仍偏弱。 |

8 镜均保留 `acceptance_status=pending_review`，产品终审门为 `needs_review`。Windows ASR 是本轮音轨的本机诊断，产品审片台账记录按实际可用性保留。[抽帧总览](../evidence/20261130-h3-acting-pacing-v211/contact-sheet.jpg) · [ASR 原始结果](../evidence/20261130-h3-acting-pacing-v211/speech-asr-final.json) · [ASR 校准结果](../evidence/20261130-h3-acting-pacing-v211/speech-asr-calibration.json) · [历史编译对照](../evidence/20261130-h3-acting-pacing-v211/legacy-compiler-replay.json)

## 清理与日常入口交还

- 隔离栈由 `stop_shine.py --data-dir <本轮 data>` 按身份停机。退出码为 0，隔离 API、Web、Supervisor 与渲染器的四个端口均无监听，`processes.json` 已移除。隔离台账 14 条资源租约全部 `RELEASED`。
- `clean_test_workspace.py` 先演练再执行。首轮失败分片的临时文件清理 4,613.2 MiB，本轮隔离及定向测试文件清理 568.4 MiB，错误为 0。剩余日志转存本轮 `evidence`，隔离 `data` 与 `manual` 目录均已移除。
- 清理后本轮证据占 19.85 MiB，测试根总占盘为 2,411.86 MiB，超出 2 GiB 预算。主要既有保留项为 `20261129-chunked-shotboard-v1`（1,484.24 MiB）、`relayvsr-core-20261122`（164.95 MiB）、`20261128-immersion-foley`（117.02 MiB）和 `mig-c-bt`（107.36 MiB）。本机 `test-root-size.json` 记录其余较大条目。
- 原入口 `启动 Shine 工作台.cmd` 已实启。日常 API `8000` 与 Web `5173` 均返回 HTTP 200，实际监听 PID 与启动记录一致，Worker 在线，库指向 `<日常数据目录>/shine.db`。API、SQLite 与开工快照的 20 个原作品 ID 完全一致，仓库根 `.env` 逐字节一致。启动核验证据在本机 `daily-relaunch-verification.json`。
- 改动与验收文档保存在本地 `main` 工作区。实际视频、运行日志与原始调度回执保存在本机证据目录。
