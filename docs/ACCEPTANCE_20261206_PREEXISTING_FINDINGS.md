# 五项既有问题收尾建设与验收报告（2026-12-06）

2026-12-06 在本机主仓 `main` 原地收尾 `docs/ACCEPTANCE_20261205_H3_LMS_SHARPNESS.md` 第 6 节登记的五项既有问题。按 `4 → 1 → 2 → 3 → 5` 顺序独立提交，未推送远端、未新建分支或 worktree。

## 0. 开工基线

- **基线提交（`git log -1`）**：`1d13a2b82a38e375049e657a3b53d9a98bd3e75d`（`docs: 把启动器新发现并入同一份下一轮提示词`，2026-12-06 11:31:35 +0800）
- **基线工作树（`git status --short --branch`）**：
  - `## main...origin/main`
  - `?? .tmp-facts/`（未动、未删、未提交）
  - `?? docs/HANDOFF_20261205_STORYBOARD_BLOCKED.md`（未动、未删、未提交）
- **日常配置基线**：仓库根 `.env` SHA-256 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`；日常库 12 部作品、API 8000 / Web 5173 / Supervisor 8790；开工与交还快照留存本机 `<测试根>\acceptance\20261206-preexisting-findings\evidence\`。

---

## 1. 五项收尾详情（按实施顺序 `4 → 1 → 2 → 3 → 5`）

### 1.1 第 4 项：两个 Copilot 生成器在 Windows 上写出 CRLF（提交 `e38b7f3b`）

- **根因**：`backend/scripts/generate_shine_copilot_contracts.py`（L416–418）与 `backend/scripts/generate_copilot_knowledge.py`（L67）调用 `Path.write_text(..., encoding="utf-8")` 时未指定 `newline="\n"`，Windows 默认把 `\n` 翻译为 `\r\n`，与 `.gitattributes` 的 `eol=lf` 约定冲突。
- **改动**：
  - `backend/scripts/generate_shine_copilot_contracts.py`、`backend/scripts/generate_copilot_knowledge.py`：全部 3 处 `write_text` 显式加 `newline="\n"`。
  - `backend/tests/test_support_copilot_v21.py`：新增 `test_generators_write_lf_line_endings`，覆盖两个生成器（含 `--output` 单文件模式）写出字节不含 `b"\r"` 且以 `b"\n"` 结尾。
- **测试证据**：
  - 将 `SHINE_DATA_DIR` 指向隔离目录重新运行 `generate_shine_copilot_contracts.py` 后，已提交产物 `copilot_contracts.json`（SHA-256 `5FA06890...10BAA`）与 `knowledge_manifest.json`（SHA-256 `5EFF2BC4...182D7`）逐字节一致、`git diff` 为空、两文件均不含 CR（`0x0D`）。
  - 两个生成器 `--check` 均通过（`contracts ok: app=2.2.0 actions=40 knowledge=22 discovered=477`），单文件模式 `--output` 与 `--check` 通过，不含 CR。
  - 定向 `pytest backend/tests/test_support_copilot_v21.py -k "test_generation_is_deterministic or test_generators_write_lf_line_endings"` 通过。
- **未验证边界**：非 Windows（Linux/macOS）实机未跑，但 `newline="\n"` 在 Python 标准库跨平台等价。

### 1.2 第 1 项：派发被拒时，原因对用户不可见（提交 `931026d5` + `a592bbf5`）

- **根因（两处透传缺失 + 一处顺带发现的事务残留）**：
  1. `services.py::make_render_request` 在官方规则包拒绝时抛出 `HTTPException(422, detail=report.model_dump(mode="json"))`，其 `RuleValidationReport` 只有 `violations` 列表，没有顶层 `code` / `message` 字段。
  2. `production/runner.py::_create_series_for_batch` 只读 `detail.get("code", "")`，导致 `RunBlocked("BATCH_DISPATCH_REFUSED", "")` 与 `BATCH_BLOCKED` 事件丢失规则报告；`run_blockers()` 对无 `series` 的阻塞批次只查 `RUN_PACKAGE_NOT_STARTABLE`，不读 `BATCH_BLOCKED`。
  3. `comfyops/production_series.py::_record_item_creation_failure` 在 `SERIES_ITEM_JOB_BLOCKED` 审计里同样只取 `detail.get("code") / detail.get("message") / detail.get("details")`，落库消息为 `null`。
  4. **顺带发现的隐蔽根因**：`production_series.py::create_series` 先插入并 `flush` 了 `ProductionSeries(status="QUEUED")` 与 `ProductionSeriesItem(status="PENDING")`，再调用 `create_render_job`；当后者抛出 `422` 且调用方捕获异常提交外层事务时，孤儿 `QUEUED` 序列留在库里，导致 `run_blockers()` 命中的 `shot_ownership(...)` 误报「本批镜头还被另一项拍摄占用」。
  5. **首轮全量回归捕获并收敛**：初版曾在 `rulebook.py` 给 `H3_ENGLISH` 的 `evidence` 拼接前 3 段中文采样，导致 `test_h3_compiler_v29_immersion.py::test_the_official_rule_pack_judges_290_exactly_as_it_judged_280` 因 2.8.0/2.9.0 段落排序差异而报 `evidence` 不等；提交 `a592bbf5` 恢复 `H3_ENGLISH` 规范 `evidence` 字面（`CJK found outside dialogue or quoted visible text`），保持跨编译器版本完全一致。
- **改动**：
  - `backend/shine/h3/rulebook.py`：新增唯一共享解释器 `summarize_rule_report(detail)`，从 `RuleValidationReport` 抽取 `code`、中文汇总 `message`、可操作 `next_step` 与规范化 `violations`（`rule_id`、`affected_field`、`evidence`、`remediation`）。
  - `backend/shine/comfyops/production_series.py`：`create_series` 用 `with db.begin_nested():` 包裹建序列与首镜建单，拒绝时自动回滚不留孤儿占用；`_record_item_creation_failure` 消费 `summarize_rule_report` 并把非空 `code` / `message` / `details`（含 `violations` 与 `next_step`）写入 `SERIES_ITEM_JOB_BLOCKED`。
  - `backend/shine/production/runner.py`：`RunBlocked` 承载结构化 `payload`；`_create_series_for_batch` 与 `_dispatch_next_batch` 将规则报告与违规镜头写入 `BATCH_BLOCKED`（保留 `batch.failure_code == "BATCH_DISPATCH_REFUSED"` 以兼容既有恢复链）；`_series_blocker` 与 `run_blockers` 透传 `code`、`message`、`next_step`、`violations` 及镜头定位。
  - `frontend/src/api.ts`、`frontend/src/components/DirectorShootPanel.tsx`、`frontend/src/components/DirectorProductionRunPanel.tsx`、`frontend/src/styles.css`：`RunBlockerNotice`（`.required-action`）展示结构化违规列表（规则 ID、字段、证据、整改建议）与下一步；`DirectorProductionRunPanel` 运行视图同样挂载 `RunBlockerNotice`。
  - 测试：先写失败复现测试 `backend/tests/test_rulebook_dispatch_visibility.py`（确认修复前 `BATCH_BLOCKED` 缺 `H3_ENGLISH`、`SERIES_ITEM_JOB_BLOCKED` 退化为通用码），修复后转绿并补充无孤儿 `ProductionSeries` 断言；新增前端 `frontend/src/test/stuckRunRecovery.test.tsx` 规则拒绝展示用例。
- **测试证据**：`test_rulebook_dispatch_visibility.py`、`test_stuck_run_recovery.py`、`test_h3_compiler_v29_immersion.py`、`stuckRunRecovery.test.tsx`、`directorRun.test.tsx` 与最终全量回归均通过。
- **未验证边界**：未在真机浏览器中实际触发一次真实 H3 规则拒绝派发截图（由真实 FastAPI + SQLite 端到端测试与 React Testing Library 覆盖前后端投影与渲染）。

### 1.3 第 2 项：镜头编译预览不校验规则包（提交 `e8a5489f`）

- **既有裁决口关系核查**：
  - `backend/shine/h3/rulebook.py::H3RulebookRegistry.validate(request, pack)` 是建任务/派发（`services.py::make_render_request`）与 `POST /api/v1/h3-rulebook/validate` 的**唯一官方规则裁决口**（手写提示词分支内由它调用 `backend/shine/h3/spec_review.py::review_h3_prompt`）。
  - `backend/shine/manual4/h3/spec_review.py` 是四阶隔离镜像，专供 `manual4/` 使用，不能跨线混用。
  - 因此七阶预览直接挂接 `H3RulebookRegistry.validate`，未写第三套校验。
- **根因**：`POST /api/v1/shots/{shot_id}/compile` 调用 `make_render_request`；当作品尚未通过 `freeze_rulepack` 建立 `ProjectRuleLock` 时，`registry.for_project(db, project.id)` 返回 `None`，规则校验被完全跳过。
- **改动**：
  - `backend/shine/h3/rulebook.py`：在 `H3RulebookRegistry` 增加纯内存只读方法 `builtin_pack()`（基于 `builtin_manifest()` 构造内存对象，不写 `RulePack` 表、不建 `ProjectRuleLock`）。
  - `backend/shine/services.py`：`make_render_request` 新增可选参数 `enforce_rulepack: bool = True`（所有建单/派发调用保持默认 `True` 不变）；仅预览传 `False` 时用 `pack or registry.builtin_pack()` 询问同一个 `registry.validate(...)`，把 `rule_validation`（含 `rulepack_locked`、`passed`、`violations`、`warnings`、`next_step`）与可读提示附在 `compiler_meta` 中，不抛 `422`。
  - `backend/shine/main.py`：`POST /api/v1/shots/{shot_id}/compile` 传 `enforce_rulepack=False`，返回新增字段 `rule_validation`（仍执行 `db.rollback()` 确保零写库）；未改 `H3PromptCompiler` 版本与规则包内容。
  - `frontend/src/api.ts`、`frontend/src/components/ShotPanel.tsx`、`frontend/src/useStudio.ts`：预览区用 `.required-action` 展示规则预检违规列表与 `next_step`；状态提示如实提示规则项数。
  - 测试：`backend/tests/test_rulebook_dispatch_visibility.py` 新增两项用例（未锁规则包违规镜头返回 200 + `H3_ENGLISH` + `ProjectRuleLock is None`；合规通过与已锁规则包建单仍 422 拒绝）；新增 `frontend/src/test/shotCompilePreview.test.tsx`。
- **测试证据**：上述后端/前端用例、`test_bindings.py`、Copilot 双契约 `--check` 与全量回归均通过。
- **未验证边界**：未改 `FilmCrewPanel.tsx` 按钮的 `disabled={busy || !pin}`（保留既有规则中心面板语义）；未做真实浏览器手工录屏。

### 1.4 第 3 项：多镜成片装配的接缝时间戳（提交 `8d79acce`）

- **合成素材复现与根因定位**：
  - 用纯合成 FFmpeg 视频（`testsrc2` 24fps + `sine` 32kHz AAC，不碰任何真实权重或用户素材）成功精确复现原现象：
    - 107 帧（4.458333 s）+ 4.458 s 音频 → 拼接 3 段复现 `avg_frame_rate = 493056/20543` 与 `[null] Application provided invalid, non monotonically increasing dts to muxer in stream 0: 107 >= 107`。
    - 104 帧（4.333333 s）+ 4.333 s 音频 → 拼接 3 段复现 `avg_frame_rate = 479232/19967` 与 `104 >= 104`。
    - 107 帧（4.458333 s）+ 4.479 s 音频（H3 典型音长于画）→ 复现 `avg_frame_rate = 986112/41215`（每处接缝多出 21 ms 空隙）。
  - **逐项排查确认的根因**：
    1. `_normalise_clip` 使用 `libx264 -preset medium`（含 B 帧）输出 MP4，容器 `mvhd`/`elst` 时间基固定为 `1000`（1 ms 整数量化）。当末尾 B 帧重排导致 `elst` 将 `4.458333 s` 向下取整为 `4458 ms`（`54780/12288`，比 `107×512=54784` 少 4 ticks）且 `concat.txt` 未提供 `duration` 时，`concat` 解复用器按该容器时长推进下一段偏移；同时 AAC 1024 采样 priming（`-0.021333 s`）使视频整体右移 `+258` ticks（`+0.5039` 帧，紧贴半帧四舍五入边界），少 4 ticks 后第 2 段首帧由 `107.5039` 落到 `107.4961`，与前段末帧 `106.5039` 同向舍入为 `107`，直接触发 `107 >= 107` 告警与非整 24 帧率。
    2. 当输入音轨略长于视频（如 4.479 s vs 4.458333 s）且未限制音频时长、`concat.txt` 无 `duration` 指令时，`concat` 按更长的音频时长推进下一段视频偏移，造成接缝拉长与非整 24 帧率；同时 `-t` 按 `:.3f` 截断也会引入毫秒舍入误差。
- **改动（零整片重编码、不改写任何历史成片）**：
  - `backend/shine/media/assembly.py`（及同源四阶镜像 `backend/shine/manual4/delivery/assembler.py`，保持四阶静态隔离）：
    1. 规范化单段时通过 `ffprobe` 读取源视频轨时长，用 `atrim=0:<cap>` 把规范化音频上限对齐到有效视频时长，并将 `-ss`/`-t` 精度从 `:.3f` 提升至 `:.6f`。
    2. 规范化完成后用 `ffprobe` 读取该段实际 CFR 视频帧数 `nb_frames`，在 `concat.txt`（以及多页折叠的顶层 `concat.txt`）为每条 `file` 写入精确 `duration <nb_frames / fps:.6f>`；拼接仍保持 `-c copy` 纯流复制，不对成片做二次视频重编码。
  - `backend/tests/test_delivery_assembly.py`：新增参数化测试覆盖 `(107, 4.458, page_size=100)`、`(107, 4.479, page_size=2)`、`(104, 4.333, page_size=100)` 及四阶 `assemble_m4_episode_reel`，逐包校验音视频 DTS 严格递增、`avg_frame_rate == "24/1"`、帧数精确、全解码退出码 0 且零 stderr 告警。
- **测试证据**：`test_delivery_assembly.py`、`manual4/test_isolation_static.py` 与最终全量回归均通过。
- **未验证边界**：未用真实 H3 渲染视频实拍再装配（根因与复现完全由 FFmpeg 容器/时间戳机制决定，合成素材已按真实帧数与音视频比例逐位复现并锁死）。

### 1.5 第 5 项：监督进程重启 Worker 后，启动器把活着的 Worker 判成死的（提交 `84eeddc8`）

- **复现与根因证实**：
  - 实测证实 PowerShell `(Get-Process -Id $PID).StartTime.ToUniversalTime().ToFileTimeUtc().ToString()` 与 Python `shine.comfyops.installer.process_identity(pid)` 产出完全一致的 18 位 Windows FILETIME UTC 字符串（实测 `134410052458773820`）。
  - 复现分裂现场：构造监督进程重启 Worker 后的 `processes.json` 条目（更新了 `pid`/`birth`/`owners`，留存旧 `start_time`）时，修复前启动器 `Test-ShineRecordedProcessAlive` 返回 `False`，而监督进程 `_worker_state` 返回 `running`。
- **「收尾旧栈」在有任务正在渲染时的影响审计（如实汇报，未改停止语义、未新增入口）**：
  - 审阅 `scripts/start_shine.ps1`（L466–496、L656–665）、`scripts/stop_shine.py`（L123–200）与 `scripts/release_residual_backends.py` 确认：**会打断正在渲染的任务**。
  - 路径：`start_shine.ps1` 判「缺 Worker」后直接调用 `stop_shine.py --data-dir`，后者没有「存在在途任务/GPU 租约则拒绝停止」的门禁，会立即按身份终止 `web / worker-m4 / worker / api / supervisor`；随后新启动流程调用 `release_residual_backends.py` 释放本安装受管 ComfyUI 渲染器与审片器。若此时有真实 H3 或生图任务在途，渲染会被中途切断并使该任务/序列进入 `NEEDS_REVIEW` / `RECONCILE_REQUIRED` 待人工对账。
  - 按任务要求，本轮**未自行修改 `stop_shine.py` 停止语义，也未新增入口**，先将上述结论如实上报，同时通过本项修复消除了「监督进程重启 Worker 后误触发收尾旧栈」这一直接诱因。
- **改动**：
  - `scripts/shine_startup_guard.ps1`（保持纯 ASCII 兼容 PS 5.1）：`Test-ShineRecordedProcessAlive` 收敛到与 `shine_supervisor.py::_worker_state`、`stop_shine.py` 同一份 OS `birth` 身份事实——优先校验 `owners[].birth` 与 `birth`（FILETIME UTC 字符串），仅对无 `birth` 的历史记录回退 `start_time`。
  - `scripts/shine_supervisor.py`：`_start_worker` 更新 `pid`/`birth`/`owners`/`command` 时同步写入由 `birth` 派生的 `start_time`，不再遗留已退出进程的旧时间戳。
  - `backend/tests/test_startup_guard.py`、`backend/tests/test_installation_scripts.py`：新增测试覆盖「旧 `start_time` + 新 `birth/owners` 仍判活」「复用 PID 且 `birth` 不匹配判死」。
- **实机复验（§5.6 A 四条验收 + 第 5 项专项场景，执行前均确认 0 排队 / 0 运行任务）**：
  - **第 1 条（干净重启）**：通过。原入口启动后 API `/health` 200、Web `5173` 200、`worker_online=True`、日常库 12 部作品、代码身份 `git:84eeddc8`（日志 `launcher-1-clean-start.out.log`）。
  - **第 5 项核心场景（监督进程重启 Worker 后再走原入口）**：通过。调用 `POST http://127.0.0.1:8790/stop-worker` → `POST http://127.0.0.1:8790/start-worker`（Worker PID 由 `39092` 变为 `5136`，新 `birth` 与 `start_time` 同步落盘，`worker_online=True`），随后再次执行原入口 `scripts/start_dev.ps1 -Update`：判定「已在运行并匹配当前代码」直接接回，**零 `reconciling it first` 告警**，API PID（`32904`）与 Worker PID（`5136`）及 `birth` 保持不变（日志 `launcher-item5-reattach.log`）。
  - **第 3 条（半启动残栈）**：通过。仅终止 `web` 进程（API 保持存活），再走原入口：准确检出 `missing: Web`，收尾并干净重启，重启后 Web 200、`worker_online=True`（日志 `launcher-3-half-dead.log`）。
  - **第 4 条（停止）**：通过。`stop_shine.py --data-dir <日常数据目录>` 退出码 0，`run/processes.json` 消失，8000 / 5173 / 8790 均不再监听（日志 `launcher-4-stop.log`）。
  - **第 2 条（默认端口 8000 被非本栈进程占用）**：通过。外部监听占住 8000 后走原入口，自动换用 API `8001` / Web `5173` 并均返回 200；停栈后外部 8000 监听完好无损（日志 `launcher-2-port-taken.log`、`launcher-2-post-stop.log`）。
- **未验证边界**：§5.6 A 第 5 条（临时克隆回退提交的快进更新分支）与 §5.6 B 安装包构建 `-Verify` 本轮未涉及更新链路改动、未执行。

---

## 2. 三原则与三条禁令自查

| 事项 | 唯一事实 / 裁决 / 执行者 | 自查 |
|---|---|---|
| Copilot 产物格式 | `generate_shine_copilot_contracts.py`、`generate_copilot_knowledge.py` | 通过。仅修正两处写文件换行符参数，无新产物、无手改生成文件。 |
| 规则包拒绝原因透传 | `h3/rulebook.py::summarize_rule_report` + 既有 `BATCH_BLOCKED` / `SERIES_ITEM_JOB_BLOCKED` / `run_blockers()` / `RunBlockerNotice` | 通过。未在派发前叠新预检，未新增数据库状态字段，未新开入口；仅将既有裁决报告透传到既有事件、投影与 `.required-action` 卡片，并修复 `create_series` 失败留孤儿序列的原子性缺陷。 |
| 镜头编译预览规则校验 | `h3/rulebook.py::H3RulebookRegistry.validate` | 通过。预览直接复用唯一规则裁决口，未写第三套校验，未在预览时建 `ProjectRuleLock`，未新增拦截门，未改编译器版本与规则包内容。 |
| 多镜成片接缝时间戳 | `media/assembly.py::DeliveryAssembler.assemble`（及四阶镜像 `manual4/delivery/assembler.py`） | 通过。仍保持单次视频编码 + 流复制拼接，未改写任何历史成片。 |
| Worker 存活身份判定 | `processes.json` 的 OS `birth` / `owners[].birth`（`shine_startup_guard.ps1::Test-ShineRecordedProcessAlive` 与 `shine_supervisor.py::_worker_state` 同读） | 通过。收敛为同一份 OS `birth` 身份事实，未新增状态或入口，未改动 `stop_shine.py` 停止语义。 |

---

## 3. 全量回归门禁结果

| 门禁 | 结果与一手记录 |
|---|---|
| 后端全量 8 分片（第 1 轮，`84eeddc8`） | 7/8 干净，`chunk-4` 捕获 1 项失败：`test_h3_compiler_v29_immersion.py::test_the_official_rule_pack_judges_290_exactly_as_it_judged_280`（792.6 s，`shards-20261206-124711-442`）。按第 1.2 节提交 `a592bbf5` 修复并定向复测通过。 |
| 后端全量 8 分片（最终版，`a592bbf5`） | **通过（8/8 干净）**。`.\run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8 -KeepRuns 4`（`CODEBUDDY_SAFE_DELETE_ENABLED=0`），359 个测试文件、墙钟 802.4 s，8 个分片全部退出码 0、日志零 `FAILED` / `ERROR` 行，进度统计 **4544 通过 / 3 跳过 / 0 失败**。归档目录 `<测试根>\shards-20261206-130207-861\`，入口日志 `full-backend-shards-final.log`。 |
| 前端全量 | **通过**。`npx vitest run --no-file-parallelism`：**108 个测试文件 / 582 个用例全部通过**（165.63 s）；`npx tsc --noEmit` 退出码 0；`npm run build` 退出码 0（1.58 s）。日志 `full-frontend-{vitest,tsc,build}.log`。 |
| Ruff | **通过**。`ruff check --no-cache backend/shine backend/tests backend/scripts scripts/shine_supervisor.py scripts/stop_shine.py`：`All checks passed!`（`ruff-final.log`）；`git diff --check` 无输出。 |
| Copilot 双契约 `--check` | **通过**。隔离 `SHINE_DATA_DIR` 下两个生成器 `--check` 均退出码 0：`contracts ok: app=2.2.0 actions=40 knowledge=22 discovered=477`（`copilot-{contracts,knowledge}-final.log`）。 |
| 数据库迁移（Alembic） | 本轮无模型/表结构改动，无新增迁移。 |

---

## 4. 竣工清理与日常交还复验

### 4.1 竣工清理（§6.4）

- 唯一执行者：`scripts/clean_test_workspace.py --work-root <测试根>`，通过 `--keep` 保护所有其他轮次目录，仅清理本轮临时产物：
  - `shards-20261206-124711-442`（首轮失败保留的 `bt-*`）：删除 **4897.3 MiB**（10,889 个文件，安全拆除 1 个测试目录链接，未进入目标），保留 8 份分片日志。
  - `manual/20261206-preexisting-findings`：规则脚本删除 190.8 MiB（373 个 pytest 临时文件），随后核实无重解析点与权重文件后移除本轮自建的合成视频与临时脚本（276.8 MiB）。
  - 演练（`cleanup-dryrun-scoped.log`）与执行（`cleanup-apply-scoped.log`）逐条一致：**合计经清理脚本删除 5088.1 MiB、0 错误**。
- **量化核对**：首轮定向清理本轮产物后 `<测试根>` 降为 1909.8 MiB（1.87 GiB）；按用户后续指示对 `<测试根>` 其余按规则可回收测试临时目录再执行一轮演练与清理（显式保护本机保留条目与全部证据、`backup-*` 目录），再回收 **277.4 MiB**（0 错误，演练与执行一致，`final-cleanup-{dryrun,apply,after}.log`）。最终 `<测试根>` 真实总占盘 **1632.7 MiB（1.59 GiB）**，复检可删量为 `0.0 MiB`，满足 ≤ 2 GiB 预算。本轮留存证据目录 `<测试根>\acceptance\20261206-preexisting-findings\evidence\` 与最终分片日志 `<测试根>\shards-20261206-130207-861\`。

### 4.2 日常配置与原入口交还复验（§5.3）

- **`.env` 核对**：仓库根 `.env` SHA-256 为 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`，与开工基线逐字节一致。
- **原入口实启核对**：经 `scripts/start_dev.ps1 -Update` 启动日常栈后核对（`handback-daily.json`）：API 端口 `8000`、Web 端口 `5173`（HTTP 200）、`worker_online=True`、待办 `0` / 运行中 `0`、数据目录与 SQLite 与基线一致、代码身份 `git:a592bbf5`、12 部原作品 ID 与标题与开工基线逐一吻合。
- **按用户指示优雅停栈**：核对无在途任务后执行 `scripts/stop_shine.py --data-dir <日常数据目录>`（退出码 0）与 `scripts/release_residual_backends.py --data-dir <日常数据目录>`（退出码 0），确认 `run/processes.json` 与 `run/supervisor.json` 均已移除、端口 `8000 / 5173 / 8790` 均不再监听、仓库根 `.env` 校验值不变（`final-graceful-stop.log`、`final-release-backends.log`）。
