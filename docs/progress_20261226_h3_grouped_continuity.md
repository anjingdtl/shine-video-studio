# H3 多镜接续优化 · 建设进度与交接（2026-12-26 中途交接）

> **状态：建设中途交接，未竣工、未提交、未验收。** 本文只记录截至 2026-12-26 17:40 的事实，
> 这是接手前的历史快照，最终证据和剩余限制请看[本轮验收报告](acceptance_20261226_h3_grouped_continuity.md)。方案见 [plan_20261226_h3_grouped_continuity.md](plan_20261226_h3_grouped_continuity.md)。
> 落点写法：`<测试根>`、`<仓库根>` 的取值见本机 `AGENTS.local.md`；本轮目录指
> `<测试根>\acceptance\20261226-h3-grouped-continuity\`，本轮定向目录指 `<测试根>\manual\20261226-h3-grouped-continuity\`。
> 证据（截图、视频、日志、JSON）只留本机，不入库。

## 1. 现状一览

| 方面 | 状态 |
|---|---|
| 代码 | 全部在本地 `main` 工作区，**未提交**。`HEAD` = `1a841d11`（开工前已把 `origin/main` 合并进本地）。32 个已跟踪文件修改（+3100 / −265），10 个本轮新增文件未跟踪 |
| M1 分组接续与物理边界 | 七阶、四阶、MV 三线代码建成，专项测试通过；四阶与 MV 浏览器走通，七阶集表界面未在真实浏览器验证 |
| M2 组首关键帧（开场图） | 三线代码建成；四阶真机验证（B′ / C / D 三档对照）完成 |
| M3 首帧引导执行链路 | 建成并真机验证：首帧引导与钉住尾段互斥、引导图丢失具名拒绝；Pika6 / Mie-Tela / 原生 20 步的正反例未拍 |
| 真机出片 | 四阶 16 个批次、33 个任务全部 `PASSED`；七阶三镜、MV 四段各一段完成并交付 |
| 最终回归 | **后端 8 分片全量只有 12:51 的中间检查点**，早于两处后续改动，必须在最终代码上重跑；其余检查已在当前工作区通过 |
| 验收报告 | 未写（`docs/acceptance_20261226_h3_grouped_continuity.md`） |
| 环境 | 隔离栈已停、显卡已归还；日常启动配置与日常库和开工基线一致；日常栈开工时即未运行，交接时保持停止 |

## 2. 代码改动（未提交）

**新增文件（本轮）**

| 文件 | 职责 |
|---|---|
| `backend/shine/foundation/grouped_continuity.py` | 三线共用的分组接续纯投影：组号、组内序号、链长、是否组首、读尾与存尾全部由各线既有边界字段派生；不建组表、不写可写组号、不查库 |
| `backend/shine/h3/grouped_boundary.py` | 七阶 `ContinuitySettings` 的边界规范化（分组独立起拍 / 组内钉住续接 / 特殊切法），清除残留的预卷与陈旧上游 |
| `backend/shine/director/grouped_continuity.py` | 七阶分镜边界批量建议 / 预览 / 应用；唯一写入口仍是 `streamline.revise_director_shot`，预览与正式写入同一事务内同源 |
| `backend/shine/manual4/production/continuity.py` | 四阶边界批量预览与原子应用；复用既有 `update_shot_render_options` 与 `put_shot_bindings` |
| `backend/shine/mv/grouping.py` | MV 边界提议 / 预览 / 原子应用；复用 `save_timeline_segments`，不改分段起止、歌词、表演计划与母带时钟 |
| `backend/tests/test_grouped_continuity_7stage.py` | 七阶专项 18 例 |
| `backend/tests/manual4/test_grouped_continuity_m1.py` | 四阶专项 11 例 |
| `backend/tests/test_mv_grouped_continuity.py` | MV 专项 6 例 |
| `frontend/src/test/groupedContinuityBoundary.test.tsx` | 七阶集表组件 5 例 |
| `docs/plan_20261226_h3_grouped_continuity.md` | 建设方案 |

**新增接口**：七阶 `POST /projects/{id}/director/storyboard/episodes/{episode_id}/boundaries/{suggest,preview,apply}`；
四阶 `POST …/manual4/projects/{id}/shots/{boundary-suggest,boundary-preview,boundary-apply}`；
MV `POST /projects/{id}/continuity/boundaries/{suggest,preview,apply}`。

**已跟踪文件的修改**覆盖 `api_segments.py`、`api_streamline.py`、`comfyops/production_series.py`、
`director/{contracts,package,prompt_revisions,streamline}.py`、`foundation/h3.py`、`h3/compiler.py`、
`manual4/{api/production_routes,delivery/service,materials/service,production/service,prompts/service}.py`、
`mv/{__init__,api,service}.py`、`schemas.py`、`services.py`、`worker.py`、`copilot/declarations.py` 及其两个生成产物，
前端 `api.ts`、`StreamlinePanels.tsx`、四阶 `client.ts` 与 `ScheduleProduceStagePage.tsx`、MV `MVStudioApp.tsx` 与 `api.ts`、
`styles.css`、`continuityAndDuration.test.tsx`。逐项行为以源码与专项测试的用例名为准。

**交接前最后两处改动**：15:33–15:49 的首帧引导补丁（引导图丢失具名拒绝、不被当作多余场景图裁掉）；
17:13 的 MV 分组建议修正（原先「只断开不接回」，从每 3 段改成每 2 段会得到 `[1,1,2,3]`；现改为非分组点一律接回组内，
选区第一段保持当前边界）。**隔离栈最后一次启动早于 17:13，MV 修正尚未在任何运行中的栈里加载过。**

`docs/acceptance_20261218_tela_cold_start_residency.md` 是开工前就存在的未跟踪文件，不属本轮，未处理。

## 3. 测试情况

| 检查 | 结果 | 时间 | 是否对应当前代码 | 证据 |
|---|---|---|---|---|
| 三线分组专项 + MV 续接专项（6 个文件：七阶 18、四阶 11、MV 分组 6、MV 钉住续接 12、MV 退役策略 7、MV 时间轴批次 5，共 59 例） | exit=0 | 17:35 | 是 | 本轮定向目录 `handoff-grouped.log` |
| 首帧引导补丁后的既有回归三批（42 个文件） | 全部 exit=0，无 FAILED / ERROR | 16:20–16:25 | 是（之后只改了 `mv/grouping.py`） | `t06-r1.log`、`t06-r2.log`、`t06-r3.log` |
| 后端 8 分片全量（410 个文件） | 8 个分片 exit 0、无 FAILED / ERROR，墙钟 956 秒 | 12:51 | **否**：早于首帧引导补丁与 MV 分组修正 | `<测试根>\shards-20261226-125115-645` |
| 前端 Vitest 全量 | 121 个文件 673 例通过 | 15:29 | 是（前端最后改动 15:22） | 本轮目录 `evidence\checks\vitest-final.log` |
| 前端 `tsc --noEmit` | exit 0 | 17:36 | 是 | — |
| 前端 `npm run build` | exit 0 | 17:36 | 是 | — |
| `ruff check shine tests` | All checks passed | 17:35 | 是 | — |
| Copilot 能力声明与知识索引 `--check` | 通过，discovered=518 | 17:37 | 是 | `copilot-contracts-check5.log`、`copilot-knowledge-check3.log` |
| Alembic 头 | 单头 `f180f0010019` | 17:35 | 是 | — |
| `git diff --check` | exit 0 | 17:33 | 是 | — |
| M2 回归（10 个文件） | exit=0 | 14:00 | 早于首帧引导补丁 | `m2-regress.log` |

未做：最终代码上的后端 8 分片全量；嵌套目录 `backend/tests/manual4/` 的覆盖核对；若再改前端则前端全量与构建需重跑。

## 4. 真机出片（四阶 · Ref2VA INT8 convrot · PDD8 · 1344×768 · 原始 1 倍 · 关闭二采 / 超分 / 风格 LoRA）

| 批次 | 作品 | 镜数 | 结果 | 耗时 | 峰值显存 | 执行图 | 交付 |
|---|---|---|---|---|---|---|---|
| 续接跳变提示词对照 P0 / P0@77 / PC / PS（`join1`） | `f841b050…` | 2 / 1 / 1 / 1 | 全部 PASSED | 423–818 秒 | 15471–15617 MiB | 全部取回 | 未合成 |
| 首帧引导与钉住尾段互斥（`join1`：独立 + 引导 / 续接 + 引导标记） | `f841b050…` | 1 / 1 | PASSED | 353 / 454 秒 | 15535 / 15471 MiB | 2/2 | — |
| 第一轮上游（双人全景 / 合书起身） | `bb64a34f…` | 2 | PASSED | 630 秒 | 15490 MiB | 2/2 | — |
| 第一轮 A（全程钉住，种子 77，每镜重新声明景别） | `3cc2b26d…` | 6 | COMPLETED | 未记录 | 未记录 | **3/6** | DELIVERED |
| 第一轮 B（1 / 3 / 5 独立、2 / 4 / 6 钉住，种子 77） | `b12c333d…` | 6 | COMPLETED | 2103.7 秒 | 15592 MiB | 6/6 | DELIVERED |
| 困难切镜 cut1（双人全景 → 沈晴反打中近景）B′ / C / D | `a30acc40…` / `2d806690…` / `f58e4b20…` | 各 1 | PASSED | 326–389 秒 | 15491–15493 MiB | 各 1/1 | — |
| 困难切镜 cut2（合书起身 → 李伟站姿持书中景）B′ / C / D | `1442f10d…` / `4b0a0d41…` / `a228ef40…` | 各 1 | PASSED | 357–392 秒 | 15472–15489 MiB | 各 1/1 | — |
| 第二套种子 A（全程钉住，种子 2027，承接式提示词） | `c3ab81e2…` | 6 | COMPLETED | 台账时间戳 37 分 32 秒 | 未采样 | **0/6** | DELIVERED |

B′ = 不带开场图；C = 开场图作普通参考；D = 开场图引导第 0 帧。

**七阶三镜**（作品 `dc1d3ce3…`，批次 `afb0b759-1576-409d-8805-87d289f276f0`）：COMPLETED、3/3 PASSED、分集 DELIVERED
（成片 19.541 秒）；1282.7 秒，峰值显存 15495 MiB，执行图 3/3。独立起拍 → 组内续接（读尾 39 帧、预卷 1.625 秒）→
新组重起（第 0 帧引导）。请求 144 / 183 / 144 帧，实际 158 / 192 / 158，交付 158 / 153 / 158，合计 19.542 秒，无重复裁剪。
续接切点帧间差 4.7（平滑），镜内最大 7.59 / 6.04 / 2.72。

**MV 四段**（作品 `c5a7503e…`，批次 `7ee976f8-6930-41f1-a29a-0fe408ee2d5d`）：COMPLETED、4/4 PASSED、
组 `[1 独立, 1 续接, 2 独立, 2 续接]`、交付 COMPLETED（lossless_mkv v001）；756.6 秒，峰值显存 15513 MiB，
**执行图 0/4**。预卷 = 39 − 上游补齐，逐段吻合；交付 79 + 106 + 80 + 81 = 346 帧 = 14.417 秒；
音轨与母带 690720 个样本逐样本相同，7 个窗互相关滞后均为 0；成片各段首末帧与裁切视频逐像素一致。

任务 QC 一律 `needs_review`：审片是 advisory，本轮未校准、未运行。

## 5. 画质结论（截至交接；证据在本轮目录 `evidence\round1\`、`evidence\round2\`）

1. **分组接续阻断了单向累积（第一轮，种子 77）。** A 全程钉住：后三镜饱和度掉到 94、人脸宽 60 → 182 单向放大、
   第 4 镜起背景换成浅灰墙与挂画；B 分组：每组从自己的参考重新起拍，饱和度 130–152。A 与 B 的前两镜解码后逐像素相同
   （175 / 175、209 / 209 帧），对照严格成立。
2. **六镜链上蜡化差异不显著。** 三分制盲看：A 第 4 镜身份 1 / 蜡化 1 / 起步 2，第 5 镜蜡化 1；B 后三镜全 0。
   评审者事先知道分组，未原速播放，只能算弱证据。
3. **首帧引导确实生效，并继承整张开场图。** D 第 0 帧与开场图结构相关 0.997 / 0.998，执行图有 `MiniMaxH3AddGuide`
   且无 `LoadLatent`；继承的包括构图、站位、道具、亮度与**人物朝向和视线**（cut2 的视线没有按提示词望向窗）。
   开场图景别与提示词不一致时 1–3 秒内向提示词靠拢。开场图必须按目标机位与表演状态制作；生图时把空场景机位图放第 1 位、
   定妆照放第 2 位。只作普通参考（C）已能保住空间关系与切点亮度，优于不带（B′ 在 cut2 左右颠倒）。
4. **续接起始的瞬间换景别没有解决——这是接手后优先级最高的画质问题。** 真实原帧已确认：
   - 第一轮 A（续接镜重新声明景别）：第 2 镜切进来后第 13 帧、第 4 镜第 6 帧从中景硬跳近景（帧间差 52.5 / 57.5）；
     B 第 6 镜 s05 → s06 切点 53.4。
   - 第二套种子 A（续接镜写「同一构图、不切」）：第 2 镜在**切点本身**从中景跳到面部特写（54.3，镜内最大帧间差仅 4.15），
     第 6 镜成片第 12 帧从书桌中景跳到特写（57.8）；第 4 镜第 57–105 帧多次 15–19。
     人脸宽 129 → 346 → 298 → 99 → 60 → 503，景别在远景与特写之间反复跳。
   - 此前「跳变是提示词原因」的判断依据是同上游的两个单镜重拍（种子 77：承接式镜内最大 5.03，承接式 + 保留景别声明 1.46）
     与七阶 / MV 各一次续接。**第二套种子上承接式提示词没有带来平滑切点，这个判断不能当作定论。**
     已知事实是钉住只约束前 39 帧，其后模型可以立刻重新构图；原因未定位。
5. 第二套种子的分组对照（B）与 13 镜长链（B13 / A13）未跑，「分组优于全程钉住」目前只有一轮六镜的证据。

## 6. 浏览器穿测（agent-browser 0.27.3，隔离栈 Web）

| 线 | 已走通 | 未做 |
|---|---|---|
| 四阶 `#m4/production` | 分组行读数；单镜衔接下拉即时重算组号；按连续表演分组 → 预览 → 保持现状 / 取消不写入 → 应用 → 刷新保持 → 恢复；续接镜把图标为首帧 → 冲突警示与两个去向；同场参考切的定场镜与「引用前镜尾段视频」 | 小分辨率真实重拍（脚本 `ui_m4_retake.py` 只跑过只读的 `probe` 步）；交付页 |
| 七阶 `#d/run` | 已交付集的只读查看（COMPLETED、范围 1 集 3 镜、「技术完成不等于艺术认可」） | `#d/deliver` 的单镜重拍；集镜头表的分组 / 开场图界面 |
| MV `#mv/timeline` | 默认排片读数；每组 3 段 → 预演（逐镜原 → 新）→ 忽略不落库 → 放入草稿 → 保存 → 刷新保持 | MV 分组修正（17:13）后的复验；MV 穿测作品 `5b0f38b4…` 当前保存的是修正前建议造成的 `[组首独立, 第 1 组第 2 段, 第 2 组组首, 第 3 组组首]`，应恢复成两两一组 |

七阶集镜头表的既有限制（如实记录，本轮未改）：带衔接 / 分组 / 开场图的集表只在「生成分镜」后台任务产生的集上显示；
手工建的镜或没有模型服务的栈里没有集表可操作，界面部分由组件测试覆盖。

待核实的疑点：未开拍的两镜作品在排片页顶部显示「④ 产出成片 1 项待处理」，未查是否合理。

## 7. 未完成事项（建议顺序）

1. **开工留存**：核对 `git status` 与 `HEAD` 和本文一致、仓库根 `.env` 的 SHA-256 与开工快照一致、日常库作品数 20、无隔离栈残留。
2. **起隔离栈并复核就绪**（重启后才加载 MV 分组修正）：后台运行 `pwsh -NoProfile -File <本轮目录>\drive\start_isolated.ps1`
   （前台常驻，不要设短超时），再 `python drive\setup_ready.py h3,image image <后缀>`。
3. **占显卡窗口的穿测（约 20–25 分钟）**：
   - MV 分组浏览器复验：`python drive\ui_mv.py restore`（应恢复两两一组，保存与刷新后保持）。
   - MV 最小样本补执行图：`backend\.venv\Scripts\python.exe drive\run_mv.py --tag r2 --only 2`（带取图诊断）。
   - 四阶小分辨率真实重拍：`python drive\ui_m4_retake.py run` → `retake` → `deliver-probe`（作品 `fc848d21…` 已备好，未开拍）。
   - 七阶单镜重拍：`#d/deliver` 的「重新生成此段」。
4. **渲染队列**（`Q_START=12 bash drive/queue.sh - "<命令 1>" "<命令 2>"`，约 3 小时）：
   - `run_round1.py ab B --seed 2027 --tag round2 --prompt-style continuing`（约 38 分钟）
   - `run_chain13.py B13 --seed 77 --tag round2`、`run_chain13.py A13 --seed 77 --tag round2`（各约 75 分钟）
   - 期间做不占显卡的事：`drift_report.py`、`blind3.py`、`scan_jumps.py`、`exec_evidence.py` 的对照，写验收报告骨架。
5. **定位续接起始瞬间换景别**（§5 第 4 条）：先用原始 1 倍视频与实际执行图确认，再决定是提示词规则、编译器还是机制层面的问题；
   不改评价口径。Pika6 / Mie-Tela / 原生 20 步的正反例按方案补拍，拍不了的单列「未验证」。
6. **最终回归**：`.\run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8 -KeepRuns 5`（8 个 exit 0 且无 FAILED / ERROR）；
   前端 Vitest 全量、`tsc --noEmit`、`npm run build`；Ruff；两个生成器 `--check`；Alembic 单头；`git diff --check`。
7. **验收报告** `docs/acceptance_20261226_h3_grouped_continuity.md`：工程验收与艺术验收分别结论，方案 §11.2 两张表与 T01–T12 逐条回答。
8. **本地提交**：`git add` 明确路径（含方案、本文件、新测试）；干净树打包 `scripts\build_test_package.ps1 -OutDir releases -Verify`；
   不推远端、不建 PR、不发布。
9. **竣工清理**（**本轮未竣工前不要执行 `--apply`**，隔离库与穿测作品都在本轮目录的 `data\` 下）：
   `scripts/clean_test_workspace.py --work-root <测试根>` 先演练再 `--apply --prune-links`；清理 `tools\face`（取证用人脸小模型，约 37 MiB）
   与 `drive\_probe*.py`。
10. **交还复验**：用 `启动 Shine 工作台.cmd` 启动，核对 API / Web / SQLite 与 20 个日常作品。

## 8. 证据缺口（如实声明）

- **执行图未取回**：第一轮 A 第 4–6 镜、第二套种子 A 全部六镜、MV 第一轮全部四段。原因是渲染器按空闲规则收尾后历史随进程消失。
  第二套种子 A 是因为取证驱动在批次结束前被停止，已取回的图只在进程内存里。冻结事实（读尾 / 存尾 / 重叠帧 / 哈希）台账齐全。
- 第一轮 A 与第二套种子 A 的批次耗时与峰值显存没有采样记录（第二套的时间按台账时间戳推算）。
- 审片（VLM）未校准、未运行；`client_review_identity` 钉住的 `worker.py` 本轮有改动，按规范应重做真实校准。
- 盲看不是严格盲评，也未原速连续播放。
- 取图改进建议：`common.py::run_and_wait` 把执行图攒在内存、批次终态才落盘，驱动一旦中断全部丢失；改成取到即落盘可避免重演。

## 9. 环境与现场

- **隔离栈**：17:31 已用 `stop_shine.py --data-dir` 按身份停掉（封装为本轮目录 `drive\stop_isolated.ps1`，退出码 0）；
  端口 8018 / 5188 / 8798 无监听，`processes.json` 已消失，隔离库 `resource_leases` 26 行全部 `RELEASED`，显卡占用只剩系统进程。
- **日常侧**：仓库根 `.env` 与开工快照逐字节一致（SHA-256 `931b8bba…`）；日常库 20 个作品的 ID 与标题与开工基线一致，库文件未变；
  日常栈开工时未运行，交接时保持停止，**未用日常入口启动复验**。开工快照在本轮定向目录 `baseline\`。
- **测试根占用（真实字节）**：本轮目录 2673 MiB（`data\` 2282、`evidence\` 351、`tools\` 37）；本轮定向目录 2934 MiB
  （25 个 pytest 临时目录）。清理演练显示本轮竣工时可删约 5.2 GiB，整个测试根可删约 21.5 GiB，未执行任何删除。
- **排队任务**：已全部停止。第二套种子 B、13 镜长链 B13 / A13 均未启动；放行哨兵 `_gate-b13.log` 不存在。
- **隔离库里的穿测作品**：四阶六镜 `66cece13…`（未开拍）、四阶两镜 `fc848d21…`（未开拍）、七阶 `0d408a55…`（分集计划已确认、三镜全独立、
  第 3 镜绑开场图）、MV `5b0f38b4…`（见 §6）。

## 10. 驱动与取证脚本（本轮目录 `drive\`，不进仓库）

| 用途 | 脚本 | 解释器 |
|---|---|---|
| 隔离栈启停 | `start_isolated.ps1`、`stop_isolated.ps1` | `pwsh` |
| 就绪复核 | `setup_ready.py` | 用户级 Python |
| 渲染驱动 | `run_round1.py`（`ab` / 困难切镜 / 互斥）、`run_chain13.py`、`run_7stage.py`、`run_mv.py`、`run_join.py`、`run_m4_mini.py`、`common.py`、`queue.sh` | `<仓库根>\backend\.venv\Scripts\python.exe` |
| 补证 | `finish_round2a.py`、`recap.py`、`recollect.py`、`make_stage7_view.py`、`make_mv_view.py` | 同上 |
| 只读取证 | `drift_report.py`、`scan_jumps.py`、`blind3.py`、`analyze_quality.py`、`analyze_cd.py`、`exec_evidence.py`、`contact_sheet.py` | 用户级 Python（带 OpenCV / NumPy） |
| 浏览器穿测 | `ab.py`、`ui_m4.py`、`ui_m4_retake.py`、`ui_mv.py`、`ui_7_run.py` | 用户级 Python |

已知的坑：同地址再次 `open` 不会重载页面，要 `reload`；按钮在忙碌窗口内禁用，点之前等可点；把视频文件直接读成图片的通道会混合相邻多帧，
原速观感一律用自己解码导出的原帧判断；控制台输出中文要设 `PYTHONIOENCODING=utf-8`；内联脚本避免反斜杠与超长命令。

## 11. 接手约束（沿用原任务授权）

- 全程中文；主仓原地、当前分支 `main`，不建 worktree、不克隆副本；不切换或合并方案分支。
- 不推远端、不建 PR、不发布安装包；不 `git add -A`、不 `--force`、不破坏性 reset、不擅自 stash。
- 日常数据目录测试 / 验收 / 清理一律不读写（只读查询可以）；真实穿测只用隔离数据目录、运行配置与端口；
  隔离栈必须把 `SHINE_RUNTIME_ENV_PATH` 与 `SHINE_SETUP_RECIPE` 指向隔离目录（`start_isolated.ps1` 已设置）。
- 不重复下载权重、不装依赖（不跑 `npm ci` / `npm install`）、不起第二套 ComfyUI；渲染器只经工作台受管入口。
- 不改默认策略 / 权重 / 配方 / 影片类型 / 镜长 / 已冻结提示词；不替换主素材、不改历史。
- 不得用改测试预期的方式制造 PASS；假权重只用 `make_sparse_file`；测试根用非系统盘的固定目录。
- `run_backend_shards.ps1` 必须传 `-Shards 8` 与 `-KeepRuns 5`（或 10）。
- 永不盲杀身份不明进程；凭据、私有素材、个人路径不入库。
- 汇报时工程验收与艺术验收分别给结论，未验证的写「未验证」。
