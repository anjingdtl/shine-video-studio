# 四阶默认操作、风格编辑、执行身份与停止控制修复

日期：2026-12-07。基线：`c2eb3aea`，主仓 `main` 原地修改。按用户追加授权提交并推送 `main`。

## 四阶默认选项与项目规则

- 移除辅助解析、分镜/提示词文本远端发送、按各镜时长汇总冻结的三个确认控件。
- 已配置模型默认参与解析；没有可用配置时保留本地结构化解析。请求携带文本发送授权，冻结请求直接采用实际镜头时长之和。
- 素材提示词编译直接携带文本发送授权，移除对应 checkbox、sessionStorage 授权缓存、前置阻拦及重复发送确认弹窗。
- 更新 `AGENTS.md` 的个人工作台默认操作规则；主素材采纳、用户锁定内容覆盖、作品删除、素材字节外传和未知提交对账的既有边界保持原有含义。

## 风格选择回退

根因是 `MaterialsStagePage.load` 依赖父组件不断更新的 `onMessage`，每次触发重新读取都会将服务端旧值写回表单；无关素材操作的响应也会覆盖未保存的风格选择。

读取逻辑改为使用回调 ref，未保存的风格编辑保留在当前表单，只有初始读取与显式保存成功才同步三个风格字段。作品切换使用项目 key 隔离表单。

隔离浏览器实操：选择 `animation`、`hayao-miyazaki`、`strong`，经过轮询仍保持；点击应用后经真实本地 API 回读并重新加载页面，三项均一致。

## 全局 H3 参数与单镜实际执行身份

- 全局变体明确标为「Ref2VA 权重」，解释 I2VA / FL2VA 共用的 FL2VA 权重及默认采样。
- 四阶状态预览复用 `project_strategy_for_shot_mode`；不另写一套模式到权重的规则。
- 每个 Job 的 `execution` 只投影原 `M4ExecutionSnapshot.items_json` 中的模式、变体、采样和策略 hash，不新增数据库字段或平行执行状态。
- 活跃批次的全局权重/采样与单镜模式读取冻结值；单镜明确显示「本次执行」，待提交编辑显示「待提交」。

离线混合批次页面与服务端回读一致：

| 镜头模式 | 冻结权重 | 冻结采样 |
|---|---|---|
| Ref2VA | `h3-ref2va-int8-convrot` | `native20` |
| I2VA | `h3-fl2va-int8-convrot` | `fl2v-turbo-8step` |
| FL2VA | `h3-fl2va-int8-convrot` | `fl2v-turbo-8step` |

## Worker 与后台停止

根因包含三处：手动停止被空闲门直接拒绝；四阶渲染器未接入整栈关闭链；页面只根据七阶 Worker 判断启停，且停止回执只显示在另一面板。

- 显式停止先沿 `stop_shine.stop_manifest` 核对并停止两个已登记 Worker，再复用 `release_managed_processes_guarded` 和 `reconcile_m4_renderer`。
- 用户显式停止允许中断归属明确的活跃渲染器；普通释放、重启及无人值守空闲退出仍按各自既有裁决执行。
- 七阶在途租约保留 `RECONCILE_REQUIRED`、原 owner、ACK、图 hash 与请求；不制造成功、未发送证明或自动重提。已有未知提交仍保留待核对。
- 四阶终止进程前核对 PID/birth 与命名 Job Object，停止后再次核对进程、Job Object 与端口；原运行、作业、attempt 及提交身份不改写。
- watchdog 尊重手动停止；服务核验的自动恢复用原停止回执作栅栏，不能覆盖后来发生的手动停止。
- 停止面板区分两条线的 Worker，列表、在线计数都读取各线原 Worker 台账，停止状态立即生效；在 Worker 面板内显示回执。整栈停止跟读真实完成结果，部分失败不冒充显存已全部释放。

Windows 定向测试真实启动两个普通 Python 子进程，登记为 `worker` / `worker-m4`，通过 supervisor HTTP 停止两者并核实退出；这不是真实 H3 中断验收。

隔离浏览器在一个 `PENDING` 混合批次存在时点击「停止后台并退出」并确认，supervisor 回执 `ok=true`，API/Web 的实际端口均关闭。最后使用 `stop_shine.py --data-dir` 收尾 supervisor。

## 四阶与七阶运行耗时

两条线的生产进度条下方使用同一个 `ElapsedTime` 显示「运行耗时（含排队）」。七阶单镜重拍也显示当前 attempt 的运行耗时。时间起点读取服务端台账，浏览器只驱动秒钟显示，刷新页面不归零；取消收尾期间继续走秒，非运行态使用台账结束/最后更新时间停止计时，缺失时间不编造值。

四阶在既有 `production_progress` 读投影中增加原 Run 的 `created_at` / `updated_at`；没有新增持久化字段。

## 验证

| 检查 | 结果 |
|---|---|
| 定向前端 | 9 文件、44 项通过 |
| 定向后端 | 第一轮 85 项、第二轮 75 项通过；末轮控制链专项 61 项通过 |
| 前端全量 | 111 文件、589 项通过（含取消收尾计时回归） |
| TypeScript / Vite build | 通过 |
| Ruff | `backend/shine`、`backend/tests` 与修改脚本通过 |
| Copilot 契约 / 知识索引 `--check` | 通过，478 个已发现项 |
| Alembic | 隔离空库升级至 `f180f0010010` 通过 |
| 后端全量 | 371 文件、4611 通过、3 项按原条件跳过；8/8 分片 exit 0，失败标记 0，墙钟 876.2 秒 |
| 隔离浏览器 | 风格编辑、保存/刷新、默认控件、混合模式执行身份、动态耗时与忙碌批次下的整栈停止通过 |

浏览器使用明确标记的离线测试夹具，没有调用远端 LLM、生成新真实 H3 视频或进行 VLM/ASR 校准。

## 验收过程中断与恢复

首次隔离启动因新数据目录没有前端依赖回执，启动器触发 `npm ci`，被正在使用的 Rollup 原生模块文件锁拒绝，并打断首次前端全量。已按原 `package-lock.json` 的 integrity 从本机 npm cache 原地恢复 194 个当前平台依赖，保留现有文件，核对版本与关键模块导入后重新运行完整前端全量及构建，均通过；没有修改依赖锁文件。后续隔离启动复用经核验的同一检出依赖回执，不再触发重装。

后端首轮全量 7/8 分片通过，唯一失败是旧 `fake_release` stub 未接收新增的 `interrupt` 参数。同步接口后增加普通释放/显式停止两种情形的锁顺序断言，先通过控制链专项 61 项，再完整重跑全部 8 分片，最终全绿；没有放宽被测进程归属、未知提交或锁顺序约束。

测试与截图仅位于 `<测试根>/acceptance/20261207-pipeline-controls/evidence/`；日志位于 `<测试根>/manual/20261207-pipeline-controls/`，后端全量日志由标准分片脚本管理。证据包括 `style-after-polling.json`、`style-after-reload.json`、`style-server.json`、`storyboard-defaults.json`、`frozen-weights.json`、`stop-stack-ui.json` 及对应截图。

## 日常环境与清理

日常 `.env` 与开工快照逐字节一致，SHA-256 为 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`。原平台库 14 个作品 ID、四阶库 7 个作品 ID 均与快照一致（两库有镜像关系，不相加作为作品总数）。没有对日常作品执行测试操作。

已使用根目录 `启动 Shine 工作台.cmd` 启动，并经同一执行器刷新到当前源码；日常 API/Web 返回 200，七阶与四阶 Worker 都在线，合并监控读投影显示 2 个在线 Worker。默认端口被日常栈占用时，隔离启动自动选取其他空闲端口；按其独立 DataDir 停止后，日常服务保持在线。具体身份、数据目录与端口证据仅保存在本机 `daily-handback-final.json` 和 `occupied-ports.json`。

已通过 `clean_test_workspace.py` 演练后清理本轮定向测试、构建目录、隔离数据及首轮失败分片的 basetemp，累计约 5.2 GiB；最终全量脚本另行自动清除了其全部 basetemp。最后复查删除量 0.0 MiB、错误 0 个。本轮保留证据与日志约 11.3 MiB。

测试根总占用约 15.0 GiB，仍高于 2 GiB 预算，原因是未触碰的其他轮次存量；完整保留清单在本机 `space-final.json`。主要保留项为 `shards-fix-20261207-100648`（约 4.66 GiB）、`shards-relayvsr-20261207-090129`（约 2.94 GiB）、`shards-relayvsr-20261207-080904`（约 2.94 GiB）、`shards-fix-20261207-095458`（约 2.28 GiB）及其他已有验收证据/缓存。本轮不将其他轮次、个人内容或备份纳入删除范围。
