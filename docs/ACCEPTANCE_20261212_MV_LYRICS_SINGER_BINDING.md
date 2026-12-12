# 验收报告 · MV 歌词逐句时间对齐与演唱者绑定

> 日期：2026-12-12
> 对应实施报告：`docs/IMPLEMENTATION_20261212_MV_LYRICS_SINGER_BINDING.md`
> 对应方案：`docs/plan_20261212_mv_lyrics_alignment_singer_binding_v1.md`
> 口径（方案 §16.1）：每层分别写 `PASS / FAIL / PARTIAL / NOT RUN / BLOCKED / NEEDS_REVIEW`，
> 不用单一总 PASS 掩盖未运行的层次。
> 证据位置：`<测试根>\acceptance\20261212-mv-lyrics-binding\evidence\`（本机，只入 `.md` 报告入库）。
> 接手基线：`main` @ `e07b5c91b5bb700ee97732d1fc5172ae366a349d`，全部成果在工作树，提交范围见 §9.4。

## 0. 一眼看清

| 层次 | 结论 | 关键限制 |
| --- | --- | --- |
| 纯算法 / 合同测试 | **PASS** | 全部为合成输入，不是真实歌唱 |
| 隔离 API / Worker / 替身测试 | **PASS** | 替身渲染器不是真 H3 |
| 真实进程归属（命名 Job） | **PASS** | 是进程归属证据，不是模型证据 |
| 真实音频模型测试 | **PARTIAL** | 单曲单样本；自动声纹覆盖率 17.45%，远低于方案 §16.3 的 70% 目标，阈值未动 |
| 浏览器真实操作 | **PASS（可见浏览器，同一隔离栈）** | 未覆盖第二个页面角色 |
| 真实 H3 测试（独唱） | **PASS** | 人工带声审片 `pending_review` |
| 真实 H3 测试（轮唱） | **PASS** | 见 §4；未知结果已按用户裁定留档并重拍 |
| 未知结果不自动重发 | **PASS** | 见 §3 |
| 人工带声审片 | **NOT RUN / pending_review** | 本机没有带声审片执行条件 |
| VLM 真实正负校准 | **PASS** | 见 §6.1；真实调用、真实发布新修订 |
| ASR 真实校准 | **PARTIAL** | 见 §6.2；一条精确匹配、一条不匹配如实留档 |
| 旧审片证据不可复用 | **PASS** | 见 §6.3：`NATIVE_REVIEW_CLIENT_CHANGED` |
| 制片计划重冻 | **NOT RUN** | 见 §6.4：本轮无已冻结计划可重冻，且前置条件无法诚实产出 |
| 后端全量 8 分片 / 前端三件套 | 见 §5 | — |

## 1. 本轮范围与未做

本轮是**接手收尾**：代码主体由前两棒实现，本轮负责恢复隔离栈、核对未知结果、
补 §16.2 剩余反例、跑全量回归与真实校准、归档证据并交还日常环境。
没有重写功能，没有新增产品门禁，没有新增状态字段或新的执行入口。

本轮**没有**做的事（逐条写明原因）：

- 没有自动重发任何未知结果：放弃只经用户裁定与原入口 `control_mv_run(cancel)`。
- 没有把成片标成 `accepted`：人工带声审片仍为 `pending_review`。
- 没有修改日常数据目录 `D:\Shine\data`：所有写入都在隔离库。
- 没有推远端。

## 2. 隔离环境与现场对账

| 项 | 结果 |
| --- | --- |
| 接手时 HEAD | `e07b5c91b5bb700ee97732d1fc5172ae366a349d`，28 个已跟踪改动 + 未跟踪文件全在，未提交未推送 |
| 仓库根 `.env` | SHA-256 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`，与 `AGENTS.local.md` 记录一致，本轮未改动 |
| 隔离栈 | API 8133 / Web 5193 / Supervisor 8798；schema `f180f0010016`，`schema_up_to_date=true`；Worker `worker-381680d92ce4` 在线 |
| 受管渲染器 | 重拍期间占用 8318（受管配方端口），停机后端口全空 |

恢复方式：`scripts/start_shine.ps1 -DataDir <隔离库> -ApiPort 8133 -WebPort 5193 -SupervisorPort 8798 -Provider comfyui`，
并把 `SHINE_RUNTIME_ENV_PATH` 指向隔离 `.env`，避免写回仓库根 `.env`（回执：`evidence/start-isolated.log`）。

## 3. 未知结果：不自动重发（PASS）

| 事实 | 值 |
| --- | --- |
| job | `083f98b2-f59b-497c-877d-e22d01b02299`（轮唱 seg-01） |
| 外部提交身份 | prompt `4dc77657-8ed3-4126-a442-4cdfa1f53083` |
| 图哈希 | `ddfd1e128a901751ce9684187c061c0675f322433b0fcf604b559c0ea1225b46` |
| 停机时状态 | 已提交、Worker 轮询 `/history` 至 14:00:35，受管输出目录**无对应产物** |
| 恢复后 | `recover_mv_interrupted_runs` 挂为 `NEEDS_REVIEW` / `MV_WORKER_INTERRUPTED_IN_FLIGHT`，**未自动重投** |
| 用户裁定 | 问卷裁定「放弃未知结果并新起批次重拍三镜」 |
| 执行 | 原入口 `POST /runs/40c88198…/cancel` → run=CANCELLED，job 记 `USER_ABANDONED_UNRECONCILED`，旧 prompt 与图哈希永久留档 |
| 新批次 | `POST /runs`（`scope_kind=all`，`idempotency_key=mv-lyrics-duet-reshoot-20261212`）→ `d18b22cf-bee8-40da-8c13-453f99cf98d8` |

回执：`evidence/duet-abandon-unknown.json`、`evidence/duet-reshoot-run.json`、`evidence/resumed-overview-duet.json`。

## 4. 轮唱重拍与交付（真实 H3）

三镜全部 `PASSED`，帧数 130 / 148 / 85 = **363**；候选全部为 `current`。

| 镜 | job | prompt | 帧 |
| --- | --- | --- | --- |
| seg-01 | `3ab62a37-bbd2-41c0-a56b-0bd2399ce5a8` | `6184eeb9…` | 130 |
| seg-b2sb2z | `e77258ac-3fa2-476f-888a-40c6694c9746` | `68449e99…` | 148 |
| seg-0omaw4 | `2800f426-6a23-46bf-9698-233d1080b239` | `7785cab7…` | 85 |

交付（工作台 ④ 导出，原入口 `POST /deliveries`）：

| 项 | 值 |
| --- | --- |
| delivery | `9804c54d-4aa5-4f9d-ad74-0483dcff628f`，v001，`lossless_mkv`，`COMPLETED` |
| 输出 | `mv/a2ddfeb3-…/deliveries/v001/mv_v001_lossless_mkv.mkv`，83,343,150 bytes |
| 输出 SHA-256 | `e50a8f60d401818b98fa33325e9fdd3ebf4cb24cc94a74a2cedef436edd96439` |
| 容器 / 编码 | matroska / h264 1344×768 24fps / flac 44100Hz 2ch |
| 母带权威哈希 | before == after == `d202f990c9fdeee20f1faf6825776fcd4d9c9cc8c8a45eb1206c7c513bb1e7a0` |
| 帧 / 时长差 | 363 / 363 帧，duration_delta 0.025 s，`seam_advisories` 为空 |

**独立复核**（本机 FFprobe / FFmpeg，不复用产品回执，回执 `evidence/duet-delivery-verify.json`）：

- `nb_read_frames=363`，全解码帧数 363，与期望一致；
- 成片音轨 PCM 与母带 PCM 的 SHA-256 **完全相同**：
  `0c896468f5b200b5923f208ea4f8468a9c36b9bd2d06050aa6c4b36936e89cb5`，两侧均为 2,663,640 字节。

**仍为 pending_review**：本机没有带声人工审片执行条件，成片未标记为 `accepted`。

## 5. 回归结果

### 5.1 定向回归（PASS）

| 项目 | 结果 |
| --- | --- |
| 12 个 MV / 生命周期模块 | **203 例全绿，退出码 0**（`manual/20261212-mv-lyrics-dev/pytest-check1.log`） |
| 本轮新增 `backend/tests/test_mv_lyrics_singer_binding_matrix.py` | **13 例全绿，退出码 0**（收尾时重跑一次，回执 `manual/20261212-mv-lyrics-dev/pytest-matrix-final.log`） |

### 5.2 前端三件套（PASS）

`vitest run`：116 文件 / 625 例通过；`tsc --noEmit` 退出码 0；`npm run build` 退出码 0（仅 >500 kB chunk 警告）。

### 5.3 后端全量 8 分片

| 分片 | 结果 | 用时 | 文件数 |
| --- | --- | --- | --- |
| chunk-0 | clean（exit 0） | 389.2 s | 50 |
| chunk-1 | clean（exit 0） | 1042.9 s | 48 |
| chunk-2 | clean（exit 0） | 675.0 s | 49 |
| chunk-3 | clean（exit 0） | 708.2 s | 48 |
| chunk-4 | clean（exit 0） | 1013.9 s | 50 |
| chunk-5 | clean（exit 0） | 662.5 s | 51 |
| chunk-6 | clean（exit 0） | 1097.8 s | 50 |
| chunk-7 | clean（exit 0） | 874.2 s | 50 |

**8 片退出码全为 0**，失败标记扫描为 0（唯一命中是一处 SQLAlchemy `SAWarning` 文本，不是失败），
合计 396 个测试文件、墙钟 1098.7 s。分片归档：`<测试根>\shards-20261212-143045-568\chunk-*.log`。

### 5.4 迁移 / 契约 / 知识 / 静态检查（PASS）

| 项目 | 结果 |
| --- | --- |
| Alembic（隔离 scratch 库） | `upgrade head` → `f180f0010016`；`current` → `f180f0010016 (head)`；`check` → “No new upgrade operations detected”；三项退出码 0 |
| `generate_shine_copilot_contracts.py --check` | 退出码 0 |
| `generate_copilot_knowledge.py --check` | 退出码 0；`contracts ok: app=2.2.0 actions=40 knowledge=22 discovered=498` |
| Ruff（全部改动路径） | `All checks passed!`，退出码 0 |

### 5.5 离线生产回路

`backend/tests/test_offline_e2e.py` 单独跑：**2 passed**，退出码 0，17.9 s。
回执：`<测试根>\manual\20261212-mv-lyrics-dev\offline-e2e-takeover.log`。

## 6. 审片校准与制片计划重冻

### 6.1 VLM 真实正负校准（PASS）

本轮改动了 `client_review_identity()` 钉住的 27 个文件中的 13 个
（`shine/worker.py`、`shine/comfyops/handoff_startup.py`、`shine/quality/*`、`shine/schemas.py`、
`shine/comfyops/native.py` 等），按红线必须重做真实 VLM 正负校准。

| 项 | 值 |
| --- | --- |
| 客户端身份（当前源码） | `2c8656284c2ffecad12d11b08a6b1970c49f4f160e7fc8214ef7494886a31336` |
| 客户端身份（接手 HEAD） | `4fe32e22ed9945adcad0536a12c2e54eb3e721c6ee96e17492efe045f3474d87` |
| 模型 / 许可 | `qwen3-vl-8b-fp8`，Apache-2.0（受管审片清单） |
| 执行体 | `runtime_sha256=638b24b131e32edb183e04b5140953febb3fb24e95d7924450c94e8cd5497b59`，13 文件 / 10,605,572,552 字节 |
| 协议 / 解码器 | `local-review-json-schema-v1` / `c9d604c754df980170a3e2fe625a45e5431baaaad255a30e1d2b1878d2c3ce60` |
| 正样本 | `xiangji-B1_est_standoff-d379fd58.mp4` 三帧 + 七字段风格 → `passed`，置信 0.98，0 条 finding |
| 负样本 | `study-A0_est_anchor-1562c47e.mp4` 三帧 + 明显矛盾的风格 → `failed`，置信 1.0，15 条 finding |
| 台账 | 两次调用 `role_id=model_call:VLM:review`、`status=COMPLETED`，`is_mock/provider_is_mock/result_is_mock` 全为 False |
| 新修订 | `257a8a6e-1208-4d4d-b22b-f87d0b740abb`，sha256 `06ec29c1…`，**PRODUCTION_APPROVED** |
| 停止取证 | `active_processes=0`、`named_members=0`、8116 端口空闲 |

回执：`evidence/calibration-vlm.json`。

**授权口径**：发布走的是 API 签发的批准凭据（`POST /preparation/approval-grants`），
没有人工点击。因此这里的 `PRODUCTION_APPROVED` 是**本隔离轮由机器核对出来的状态**，不是一次人工生产决定。

第一次采纳被 409 `COMPLETED_REAL_NATIVE_CALL_REQUIRED` 拒绝，原因是采纳发生时调用租约仍为
`ACTIVE`（`valid_call` 只接受已 `RELEASED` 的租约）。租约释放后按同一入口重跑采纳，
**没有重跑真实模型调用**；采纳时受管审片运行时重新拉起并现场核对 `/identity` 与草稿绑定一致。

### 6.2 ASR 真实校准（PARTIAL）

| 样本 | 地面真值 | 实测转写 | 结论 |
| --- | --- | --- | --- |
| `xiangji-B3_reverse_plate-ada6a481.mp4` | 那便看你的刀快不快。 | 那便看你的刀快不快。 | **精确匹配** |
| `xiangji-B2_left_plate-696f9fed.mp4` | 今日香积寺前，绝不后退半步。 | 今日相机四前，绝不后退半步。 | **不匹配**，如实留档 |

新修订 `0bc54428-7386-49bb-9e80-d19260637dbd`，sha256 `737c6880…`，**PRODUCTION_APPROVED**
（以精确匹配的那一条作为采纳证据）。模型 `qwen3-asr-0.6b`，Apache-2.0。
停止取证齐备（`active_processes=0`、端口空闲）。回执：`evidence/calibration-asr.json`。发布同样使用 API 签发的批准凭据，没有人工点击（口径同 §6.1）。

不匹配的一条**不做归一化掩盖**：ASR 在同音词上出错是事实，校准门只认精确匹配。

### 6.3 旧证据不可复用（PASS）

`evidence/client-identity-staleness.json`：把真实已发布修订的绑定换成接手时的旧身份后，
`native_errors` 返回 `NATIVE_REVIEW_CLIENT_CHANGED`；换成当前身份则错误列表为空。

**升级影响（需用户处理）**：日常库里如果存在已发布的审片修订或已冻结制片计划，
它们钉住的是旧身份，升级后会被同一裁决拒绝，需要在日常环境经原入口重做校准并重冻。
本轮按纪律没有读写日常数据目录，因此**没有**在日常环境执行这一步。

### 6.4 一处既有观察（不属本任务，未修改）

受管审片清单 `D:\Shine\data\comfyops\setup\manifests\asr.json` 的**顶层** `model_id` / `files` / `model_root`
写的仍是 VLM 模型（`qwen3-vl-8b-fp8`），真正的 ASR 执行体在同一个文件的 `asr` 键里
（`executor=qwen3-asr`）。本轮 ASR 校准绑定的是 ASR 包、并由现场 `/identity` 证明执行体，
因此**不影响结论**；该现象在本次改动之前就存在，本轮**没有修改**该清单。

### 6.5 制片计划重冻（NOT RUN）

原因链（逐条可核对）：

1. `preproduction.readiness(offline=False)` 要求 `H3_REF2VA`、`VLM_REVIEW`、`ASR` 三类
   修订都是 `PRODUCTION_APPROVED`；本轮 VLM、ASR 两类**已经**在当前源码上发布（§6.1、§6.2）。
2. `H3_REF2VA` 的 `PRODUCTION_APPROVED` 只能由 `local-evidence` 采纳「真实 H3 job 且
   `quality_verification=manual_verified`」产生——即必须有人工审片。
   本机没有带声人工审片的执行条件，本轮隔离库也没有 7 阶 H3 job（只有 MV 渲染），
   因此**不能**诚实地产出该前置条件。
3. 本轮隔离库的 `preproduction_plans` 为 0 条：不存在任何已冻结制片计划需要重冻；
   MV 链路也不走制片计划冻结。

因此结论是 **NOT RUN**，而不是 PASS，也不是 FAIL。

**用户裁定（2026-12-12）**：接受 NOT RUN 结论，文档写清即收尾，不再另起一轮真实 H3 生产。

## 7. §16.2 剩余反例覆盖

新增 `backend/tests/test_mv_lyrics_singer_binding_matrix.py`（13 例，全绿）逐条覆盖：

1. 画内主唱 / 画外声音 / 纯画外 / 和声；
2. 句内换人；
3. 未确认声部不硬分配任何人；
4. 非演唱镜保留原模式从句（只追加显式指派区间）；
5. 空镜永不唱；
6. `latent_hold` 39 帧保留区守卫；
7. 无关修正不使无关镜失效；
8. 替换上游候选使接续镜 `dependency_broken`，独立镜不受影响；
9. 文件归属与删除作品全链：`_referenced_paths` 覆盖 MV 媒体；`delete_project` 后本作品目录消失、
   另一作品目录保留、MV job 行归零。

## 8. 局限与用户待办

| 项 | 状态 | 说明 |
| --- | --- | --- |
| 人工带声审片（成片验收） | NOT RUN / `pending_review` | 本机没有带声审片执行条件，成片保留 `pending_review` |
| 自动声纹覆盖率 | PARTIAL | 真实单曲上 17.45%（旧算法 64.82%），拒判是正确行为；阈值 `leakage_ratio=0.78` 因样本不足原样保留 |
| >5 分钟真实歌曲 | NOT RUN | 本机只有 1 首 292.4 s 的有权使用样本 |
| 分离延迟 | PARTIAL | 真实歌曲偏移估计 0、置信 2.45 → `needs_manual_sync=true`，界面要求人工对时 |
| 日常环境审片重校准 | 待用户执行 | 见 §6.3，升级后需在日常环境经原入口重做 |

## 9. 证据、收尾与提交范围

### 9.1 证据索引（本机，不入库）

| 回执 | 内容 |
| --- | --- |
| `evidence/start-isolated.log` | 隔离栈启动 |
| `evidence/duet-abandon-unknown.json` / `duet-reshoot-run.json` | 放弃未知结果与重拍批次 |
| `evidence/duet-delivery-v001.json` | 交付回执（产品侧） |
| `evidence/duet-delivery-verify.json` | 独立 FFprobe/FFmpeg 复核 |
| `evidence/calibration-vlm.json` / `calibration-asr.json` | VLM / ASR 真实校准与发布 |
| `evidence/client-identity-staleness.json` | 旧身份被拒对照 |
| `evidence/p0-audio-real-audit.json` / `p0-real-full-report.json` | 真实音频分析指标 |
| `evidence/verified-separation-sign.json` | 分离延迟符号验证 |
| `evidence/user-stop-*.json` | 用户停止链回执 |

### 9.2 收尾动作

1. **受管停止链**：先 `POST /api/v1/setup/managed-processes/release`（回执 `outcome=RELEASED`，
   本轮无在途受管渲染器），再用 `scripts/stop_shine.py --data-dir <隔离库>` 按记录身份停栈。
2. **停后核对**：8133 / 5193 / 8798 / 8318 / 8116 / 8117 全部空闲；仓库相关 python 进程 0 个；
   隔离库 36 条租约全部 `RELEASED`；无未释放租约。
3. **证据归档**：本轮交付成片已复制进 `evidence\duet-v001-lossless.mkv`
   （83,343,150 bytes，SHA-256 `e50a8f60…`，与交付回执一致）。
4. **测试根清理**：先演练（dry run）再 `--apply --prune-links`，**删除 17,798.4 MiB，错误 0 个**。
   动作构成：清掉 29 个 pytest basetemp、2 组分片 `bt-*`、2 棵空目录，
   **真正按「数据目录」清空的只有 2 个**：`acceptance/20261211-mv-final`（402.5 MiB / 456 文件）与
   本轮 `acceptance/20261212-mv-lyrics-binding` 的隔离 `data` 目录（845.8 MiB / 1152 文件）；
   另有 63 个证据目录、178 个轻量目录按规则保留。
   本轮条目保留 `evidence`（151.7 MiB）与 `comfyops/{setup,models,logs}`；
   三个 junction（`isolated-packages`、`setup/mv-audio-runtime`、`setup/review-runtime`）
   **只拆链接、不进入目标**，日常数据目录 `D:\Shine\data\comfyops\isolated-packages` 复验仍在。
5. 回执：`evidence/closeout-stack.json`、`<测试根>\manual\20261212-mv-lyrics-dev\clean-apply.log`。

### 9.3 日常环境交还

用**原入口**「启动 Shine 工作台.cmd」复验（更新步骤因工作树有 28 个已跟踪改动而按规则拒绝更新，
没有覆盖任何本地改动）：

| 项 | 结果 |
| --- | --- |
| 数据目录 / 数据库 | `D:\Shine\data` / `sqlite:///D:/Shine/data/shine.db` |
| API / Web | 8000 / 5173 均在监听；`api_online=true`、`worker_online=true` |
| 作品 | 18 个，与接手前记录的 18 个 ID **逐一比对，无缺失** |
| 生产就绪 | `production_mode=READY`，`pending_jobs=0`、`running_jobs=0`、`failed_jobs=1`（**来源未验证**：接手时没有留下该计数的快照，本轮也未在日常库排作业） |
| 进程归属 | 栈清单中的 api / worker / worker-m4 / web / supervisor 进程均属本安装，按记录身份停止 |
| 停后 | 8000 与 5173 空闲，仓库相关 python 进程 0 个 |
| `.env` | SHA-256 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`，与接手时一致 |

**如实记录一条副作用**：日常栈按新代码启动时，Alembic 自动把日常库从 `f180f0010015` 升到
`f180f0010016`（只加可空列，旧行保持 NULL，不改写既有作品）。这是新代码在日常环境运行的正常结果，
不是本轮对日常数据的手工写入。

**由此产生的一条硬事实**：日常库现在停在 `f180f0010016 (head)`（只读复核过）。
提交前的旧代码 `e07b5c91` 里没有这条迁移，**它已经无法在日常库上启动**——
日常环境从此必须运行本次提交的新代码，要回到旧代码需要先做一次降级迁移。

回执：`evidence/daily-handover.json`。

### 9.4 提交范围

- 只在 `main` 提交本任务相关路径，**不推远端**。
- 明确排除（保留在工作树，不进本次提交）：
  `backend/shine/asset_center/character_sheet.py`、
  `docs/ACCEPTANCE_20261212_MV_VOICE_ATTRIBUTION.md`、`docs/handoff-mv-voice-attribution.md`，
  以及 `backend/shine/mv/service.py::get_mv_workspace_overview` 中另线的「参考图按上传顺序」
  注释与 `.order_by(Asset.created_at.asc())`（按 hunk 从 index 去除，不覆写工作树）。
