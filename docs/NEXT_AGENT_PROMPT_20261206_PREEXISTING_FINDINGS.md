# 下一轮 agent 提示词：收尾 LMS 验收报告第 6 节的五项既有问题

> 用法：把下面「提示词正文」整段发给下一个 agent。五项问题的原始记录见
> [LMS 验收报告](ACCEPTANCE_20261205_H3_LMS_SHARPNESS.md) 第 6 节。前四项是 LMS 验收时上报的既有问题；
> 第 5 项是 2026-12-06 验收后提交时新发现的，按用户指示并入这同一份提示词。

---

## 提示词正文

你在 `anjingdtl/shine-video-studio` 的本地 `main` 上原地接手一轮收尾工作。开工前先完整读
`AGENTS.md`（唯一权威规范）和本机的 `AGENTS.local.md`（取 `<仓库根>`、`<日常数据目录>`、`<测试根>`
的实际值），再读 `docs/ACCEPTANCE_20261205_H3_LMS_SHARPNESS.md` 第 6 节。记下开工时的
`git log -1` 与 `git status`，作为本轮基线写进报告。

**任务**：修复下面五项「既有问题」。它们都不是 LMS 接入引入的：前四项是上一轮验收时如实上报、
当时决定不在那一轮修的；第 5 项是验收后提交时新发现的。五项互相独立，按 4 → 1 → 2 → 3 → 5 的顺序做
（从确定性最强、风险最小的开始；第 5 项动的是启动与停止链路，放在最后单独做），每项独立提交或至少
独立成段，方便回退。

### 第 4 项：两个 Copilot 生成器在 Windows 上写出 CRLF

- 现象：`backend/scripts/generate_shine_copilot_contracts.py`（`write_text`，约 L416–418）与
  `backend/scripts/generate_copilot_knowledge.py`（约 L67）用文本模式写产物，在 Windows 上把 `\n`
  写成 `\r\n`，与仓库 `.gitattributes` 的 `eol=lf` 约定不一致（提交时 Git 会归一，所以 `--check`
  不受影响，但工作树里的产物字节不对）。
- 期望：生成器在任何平台上都直接写出 LF；在当前已提交的产物上重新生成，结果必须与已提交文件
  **逐字节一致**（不产生任何 diff）；两个生成器的 `--check` 通过。
- 硬约束：两个生成器都导入 `shine.main`，而 `shine/main.py` 在模块顶层建应用，默认配置会解析到
  **日常数据目录**。运行它们（包括 `--check`）之前必须先把 `SHINE_DATA_DIR` 指到一个隔离目录
  （`<测试根>\manual\<本轮>\` 下），否则会打开日常库。

### 第 1 项：派发被拒时，原因对用户不可见

- 现象：官方规则包因为画面描述含中文（规则 `H3_ENGLISH`）在**建任务时**返回 422，这个 422 的
  `detail` 里没有 `code` 字段。`backend/shine/production/runner.py::_create_series_for_batch`
  的 `except HTTPException`（约 L658）只取 `detail["code"]`，于是运行停在 `BATCH_DISPATCH_REFUSED`
  且原因为空；`backend/shine/comfyops/production_series.py` 里写 `SERIES_ITEM_JOB_BLOCKED` 的那段
  （约 L730–749）记下的 `message` 是 `null`。用户只看到停拍，看不到是哪条规则、哪个字段、怎么改。
- 相关落点：拒绝的来源在 `backend/shine/h3/rulebook.py`（`reject()`，`H3_ENGLISH` 的判定约 L652）、
  `backend/shine/comfyops/preproduction.py::enforce`、`backend/shine/services.py::make_render_request`；
  运行侧的记录在 `runner.py` 约 L743–751（`BATCH_BLOCKED` 事件）。
- 期望：让**既有裁决口**给出的规则报告（规则 ID、字段、证据、整改建议）如实带到运行与批次的阻塞
  原因和审计记录里；前端运行页用 `.required-action` 风格给出可读原因和下一步。
- 性质：这是「让既有裁决的原因可见」，不是新增检查。先写一个失败的测试复现（规则包拒绝 →
  运行原因里有规则 ID 与证据），再改。不要在派发前再叠一层预检。

### 第 2 项：镜头编译预览不校验规则包

- 现象：`POST /api/v1/shots/{shot_id}/compile`（`backend/shine/main.py` 约 L1310）在作品尚未锁定
  规则包时不做规则校验（锁在导演制作启动时才建立：`backend/shine/api_film.py::freeze_rulepack`、
  `backend/shine/h3/rulebook.py` 的 `lock()`、模型 `ProjectRuleLock`）。于是含中文的画面描述能通过
  预览，到派发才被拒——和第 1 项是同一条链路的两头。
- 期望：预览去问**同一个**规则裁决（先查清楚：`backend/shine/h3/spec_review.py` 与
  `backend/shine/manual4/h3/spec_review.py` 已经在把镜头规格映射到规则 ID，确认它和 `rulebook.py`
  的关系，选其中一个作为唯一裁决口挂上去，不要写出第三套校验）；未锁定规则包时也把违规字段与
  整改提示返回给前端。预览只提示，不新增拦截门——开拍、派发仍由原裁决口最终裁决。
- 不要做的：不要为了让预览能校验而在预览时偷偷创建规则锁；不要改 `H3PromptCompiler` 的已发布版本
  或规则包内容。

### 第 3 项：多镜成片装配的接缝时间戳

- 现象：`backend/shine/media/assembly.py::DeliveryAssembler.assemble`（先逐段归一、再流复制拼接，
  约 L277–375）对某些音视频时长比例的输入，接缝处会出现非递增的解码时间戳（ffmpeg 空复用器
  告警），成片的平均帧率不是整 24（例如 `986112/41087`）。解码完整通过，但时间轴不规整。
- 已有复现证据（仅本机，不入库）：`<测试根>\acceptance\20261205-h3-lms\evidence\` 下的
  `concat_repro.py`、`concat_frames.py` 及对应 `.log`。当时的结论是：用**无 LMS** 的原片按同样的
  归一与流复制拼接，104 帧时出现告警、其他帧数不出现，触发条件是输入片的音视频时长比例。
  脚本读的是当时的素材，素材已清理，你需要用合成的小视频（ffmpeg 生成，不用任何真实权重或用户素材）
  自己重建复现。
- 期望：定位根因（归一化参数、时间基、音频长度差、concat demuxer 的行为，逐一排除），给出修复，
  并用确定性的合成素材测试锁住。只影响**新**的装配；已交付成片与历史版本不得重写。无法安全修复时，
  如实写明根因与建议，不要用重编码整条成片这种明显改变画质的办法蒙混过去。

### 第 5 项：监督进程重启 Worker 后，启动器把活着的 Worker 判成死的

- 现象：2026-12-06 11:24 经原入口启动工作台时，入口提示「上一次运行没有留下完整的栈（缺 Worker）」
  并把整套栈收尾重启；而一分钟前 `GET /api/v1/system/status` 显示 `worker_online: true`。前一次
  「一键准备」的运行合同核验在 11:18:31 委托监督进程重启过 Worker。
- 疑似根因（读代码得出，还没有单独复现，你先复现再改）：
  - `scripts/start_shine.ps1` 启动每个进程时，在进程记录 `run/processes.json` 里写下 `start_time`
    （约 L676）；判断 Worker 是否活着走 `Test-RecordedWorkerAlive`（约 L213）→
    `scripts/shine_startup_guard.ps1::Test-ShineRecordedProcessAlive`（约 L68），只拿记录里的
    `start_time` 比对当前进程的启动时间。
  - `scripts/shine_supervisor.py::_start_worker`（约 L497）在服务核验结束后、以及
    `heal_stopped_workers` 发现 Worker 意外退出时重启 Worker，只更新记录里的
    `pid` / `birth` / `owners` / `command`，**留下上一个进程的 `start_time`**。于是新 Worker 的启动
    时间永远对不上这条旧记录。监督进程自己的 `_worker_state` 用的是 `owners` 里的 `birth`，
    和启动器不是同一份判断。
- 后果（推论，未逐条验证）：凡是一键准备触发过运行合同核验，下一次双击入口都会把活着的整套栈
  收尾重启，而不是直接接回。
- 期望：让启动器与监督进程对「Worker 是否活着」读同一份身份事实（改哪一侧由你定，但只能有一份）。
- 必须查清并如实记录：这套「收尾旧栈」在有任务正在渲染时会怎样（`scripts/stop_shine.py` 本身没有
  「有活任务就拒绝」的判断）。如果会打断任务，先把结论报给用户，不要自行改停止语义，也不要新增入口。
- 复验要求：这属于改记录逻辑，`AGENTS.md` §5.6 A 的四条验收入口都要跑；复验会用原入口真实启动、
  停止工作台，所以每一步之前都先确认没有排队或运行中的任务，并按 §5.3 留存基线、做交还核对。
  要覆盖的场景：监督进程重启过 Worker 之后再走一次原入口，应当判定「已在运行」并直接接回。
- 本机证据（不入库）：`<测试根>\acceptance\20261205-h3-lms\evidence\` 下的
  `handback-start-post-commit-followup-zcode.log`（那次启动的完整输出）与
  `lms-register-daily-zcode.log`（核验重启 Worker 的时间线）。

### 工作纪律（必须遵守）

- 主仓原地、当前分支 `main`：不新建 worktree、不克隆副本、不另开分支。不得回退现有代码，不得覆盖
  别人未提交的成果——工作树里可能有不属于你的未跟踪文件（例如 `.tmp-facts\`、
  `docs/HANDOFF_*.md`），不要删、不要提交。
- 三原则与三条禁令（`AGENTS.md` §1）优先于一切具体做法：动手前先问「这件事唯一的裁决与执行者在
  哪」，把分裂的链路收敛到那一处；不要用新增检查、新增状态字段、新增操作入口来修问题。
- 测试顺序：定向 → 后端全量 8 分片（仓库根执行 `.\run_backend_shards.ps1 -WorkRoot <测试根>`，
  8 个分片全部退出码 0 且日志无 `FAILED` / `ERROR` 才算通过）→ 前端全量
  （`npx vitest run --no-file-parallelism`、`tsc --noEmit`、`npm run build`）→ Ruff、两个 Copilot 生成器
  的 `--check`、Alembic（只有新增迁移时）。定向测试的 `--basetemp` 放 `<测试根>\manual\<本轮>\`，
  命令前加 `CODEBUDDY_SAFE_DELETE_ENABLED=0`。
- 不得用改测试预期的方式制造 PASS；拿不准就写「未验证」。假权重只能用
  `tests.conftest.make_sparse_file`。不执行 `npm ci` / `npm install`。
- 日常数据目录不读不写（除非按 `AGENTS.md` §5.3 做交还复验）；不改仓库根 `.env`；不提交权重、
  成片、密钥。证据只留 `<测试根>\acceptance\<YYYYMMDD-主题>\evidence\`，`docs/` 里只放 `.md` 报告。
- 这五项都不需要真实渲染，也就不需要占用显卡。第 5 项的复验要真实启动、停止工作台，按上面写的
  顺序与前提做。如果你判断某项必须真机验证（真实出片），先说明理由，按 §5.3
  起隔离栈，并如实记录「真机验证」的范围。
- 提交只用 `git add <明确路径>`，不 `git add -A`、不 `--force`。**未经用户明确指示不推送远端。**

### 交付

1. 新建 `docs/ACCEPTANCE_<YYYYMMDD>_PREEXISTING_FINDINGS.md`：五项各写清根因、改动、测试证据、
   未验证的边界；附三原则自查。
2. 在 `docs/ACCEPTANCE_20261205_H3_LMS_SHARPNESS.md` 第 6 节每项末尾追加一行
   「已于 <提交短哈希> 收尾，见 <新报告>」（没修完的写明原因）。
3. 最后用中文汇报：每项的根因、改动、验证结果与遗留；提交哈希；做过与没做的事分开写。
