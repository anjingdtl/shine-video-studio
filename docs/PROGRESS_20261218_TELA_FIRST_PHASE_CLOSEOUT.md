# Shine 视频工作台 Tela 首期收尾进度报告（2026-12-18）

> 本报告按 `AGENTS.md` §2「验收证据」口径编制：仅本 `.md` 入库；探针脚本、日志、测试数据库与分片日志均留存本机受控 `<测试根>`，
> 不含本机绝对路径、用户目录、令牌、密钥或未脱敏日志。

## 1. 基线与本轮范围

| 项目 | 取值 |
|---|---|
| 独立复验基线（`main`） | `3a043e11c14a443d23677f7c352f1781c10ff0bf` |
| Tela 接入提交 | `ecb42660` |
| 本轮代码提交 | `bcbec21f4f81cc4a7947d418238954c8352fa5b9`（32 个文件，+1360 / −247） |
| 本报告提交 | 见 git 历史（在代码提交之后单独提交） |
| 范围 | Tela v0.5.23 外置环回服务、验收后 RelayVSR X2（`tela_upscale`）、四阶与七阶独立 `native20` Ref2VA（`tela_h3`）；默认 ComfyUI 以及跨镜原始潜变量接续、MV 拍摄、PDD8、FL2VA、LoRA、二采、产中超分沿用现行路径 |
| 复验方法 | 独立复验脚本 `test_tela_review_probes.py`（本机 `<测试根>`），仓库根运行，`-c backend/pyproject.toml` |

## 2. 五项要求逐项结果

### 2.1 对账与落盘 — 完成

- 七阶 `worker.py` 恢复路径按冻结 provider 分派；真实 Tela 作业即使有回执，也必须以真实产物与 QC 证据结算。
- 四阶与 RelayVSR 在 202 之后遇到状态或内容 404、断流、实例切换、ACK 写入失败时保留原提交，按既有 UNKNOWN 规则对账；查询只针对有归属证明的原实例与原任务号。
- RelayVSR 远端 DELETE 改为在产物、SHA 与回执落库之后发出，实例存活到落库之后（手动 `__enter__/__exit__`）。
- 回归对 POST 计数：四阶重建与 RelayVSR 普通重试都不绕过未结清提交。

### 2.2 受管实例与 GPU 租约 — 完成

- `tela/managed_server.py` 启动前异常结算已获取的租约；进程启动后仍以 PID/birth、命名 Job Object、端口空闲三证为释放依据，证据缺失保留待核对。
- 后期借用的租约、七阶 series、四阶批次与实际实例代次绑定；丢失所有权即停止新提交与发布。
- GPU 忙由 `comfyops/scheduler.py::is_resource_busy_refusal` 唯一裁决，命中即回原队列，不写 `NEEDS_REVIEW`。
- 覆盖双 Worker 抢卡、启动失败、停止失败、端口占用、暂停、取消、进程崩溃，以及显式停机后 watchdog 不重拉。

### 2.3 离线、权重与冻结身份 — 完成（含别名核对补齐）

- 离线模拟与 mock 在建单与执行入口都不拉起、不上传 Tela。
- 基础配置复用既有文件核验回执；就绪投影不再以文件名与大小冒充 SHA 核验（`verified` 只认回执）。
- **本轮补齐的缺口**：`tela/client.py::list_models`（`/v1/models`）此前从未被产品调用，而实例按 `relayvsr:x2` 别名自行解析权重。
  现新增唯一裁决 `tela/binding.py::_relayvsr_alias_proof`：
  - 就绪投影直接给出具名阻断 `TELA_RELAYVSR_ALIAS_UNRESOLVED` / `_AMBIGUOUS` / `_MISMATCH`，经既有能力门在起实例前停步；
  - 实际加载的文件记进实例身份（`model_identity.relayvsr_alias_model` / `_vae`）与尝试证据；
  - 实例自带的 `TELA_MODELS` 与只读 `COMFYUI_MODELS` 一并纳入核对；
  - 配方摘要（`post-enhance-v2`）不变，重绑不会作废旧计划。
- 计划冻结 Tela 运行时：系列行新增可空列 `frozen_tela_runtime` 与幂等迁移 `f180f0010019`；重绑只影响新计划，旧计划用可证明的原运行时。

### 2.4 重拍与媒体合同 — 完成

- `api_segments.py` 七阶重拍沿用源任务冻结的执行后端与配方（`RenderProvider(source.provider)` + `frozen_tela_runtime`）。
- 四阶与七阶按同一冻结画幅、名义帧数、帧率与音频职责做技术 QC：错尺寸或少帧不得通过；缺 FFprobe/FFmpeg 仍是 `unavailable`，不是 pass，也不是 fail。
- 帧数合同定为名义帧数 `nominal_frame_count(duration_s, fps)`（冻结请求要求的最少帧数）；真实渲染按 17k+5 网格只会多帧不会少帧。
- 沿用既有装配与人工采纳；历史 ComfyUI 请求与 `post-enhance-v1` 哈希不变。

### 2.5 回归与验证 — 完成（真机穿测未运行，见 §4）

## 3. 验证数据

| 检查 | 结果 |
|---|---|
| 独立对抗探针 | **15/15 通过**（基线为 14 failed / 1 passed） |
| 后端 8 分片（最终树） | **8/8 clean，5074 项，wall 841s，0 失败标记**；过程中失败数 28 → 5 → 0 |
| 前端 vitest | **119 文件 / 659 项通过** |
| TypeScript 与构建 | `tsc -b && vite build` 成功 |
| Ruff | 本轮改动 **0 新问题**；10 处 `I001` 全部落在测试文件且与基线逐条对应（CI 只对 `scripts/verify_v13_web.py` 跑 Ruff） |
| Copilot 契约与知识 | 由生成器重建（未手改），`--check` 在两个不同隔离数据目录、以及别名改动之后均通过 |
| 隔离 Alembic | `test_alembic` / `test_migrations_windows` / `test_global_workflow_name_migration` 共 **15 项通过**，迁移头 `f180f0010019` |

过程中定位并修掉的两类真实缺陷：

1. 缺 FFprobe 时 `probe_file` 退回纯 Python 容器解析，**分辨率仍可测得**，于是画幅检查正确判出 4 处假渲染器出片与冻结请求不符
   （768×1344 / 320×180 对冻结的 672×384）。已让这些假渲染器按冻结请求的 `size`/`frames` 出片，检查与断言均未放松。
2. 假 Tela 客户端硬编码 672×384，而运行默认 `resolution_scale=1.0` 冻结 1344×768；同样改为按请求出片。

## 4. 未运行与未校准

- 隔离栈真机浏览器穿测（四阶与七阶的出镜、回放、重拍、交付）。
- 三模式高清化（横竖幅、短末段、含字幕与章节的原版、六镜 MV、母带 PCM）。
- 同配方与 PDD8 配对数据（冷机含启动、热机端到端、显存、人工盲评）。
- `worker.py` 变更后的 VLM 正负校准复验 —— **记为未校准**，旧证据不得复用。
- 真实渲染器上的提交字节与参考槽顺序核对（对应行为由最终树回归覆盖并全绿）。

阻塞原因：这些都需要真实 ComfyUI/Tela 实例、GPU 时间、真实参考素材与人工盲评；本轮约束不得读写日常数据目录，
而 Tela 安装路径只记在日常库里。只读核对到的前提是 ComfyUI 安装在位、RTX 5080 空闲、无 Tela 绑定路径可查。

## 5. 行为变化与真机复核提示

- **别名核对是新的阻断条件**：此前真机验收过的机器，若实例可读模型根里存在同名多份 RelayVSR 权重（或解析不到已钉住的文件），
  现在会具名停步而不是继续提交；需要一次真机复核确认既有机型仍为 `PINNED`。
- 技术 QC 现在比较冻结画幅与名义帧数：真实渲染按请求出片且按 17k+5 网格只会多帧，理论上不受影响，但仍属未在真机复核的行为变化。
- 既有 `docs/ACCEPTANCE_20261217_TELA_H3_INTEGRATION.md` 中「Alembic 保持单头 `f180f0010018`」与「18/18 `test_tela_integration`」
  在本轮之后分别为 `f180f0010019` 与 20 项；该文档其余真机结论未被本轮改动。

## 6. 交付信息

- **代码提交**：`bcbec21f4f81cc4a7947d418238954c8352fa5b9`；相对基线 1 次提交，本报告为第 2 次。
- **租约**：本轮未启动任何受管实例或渲染器，未占用 GPU 租约；API / Web / Supervisor / ComfyUI 端口空闲，无 ComfyUI、Tela、Worker 进程。
- **产物 SHA**：
  - Copilot 契约 `digests.api_schema` = `cda4bd83dd365587b34f284861f52ddba218fa3e25e35f310278042e41ae9758`
  - Copilot 契约 `digests.contracts` = `701c21666ac30bfdffe6ba12bf8197a10cfedae5255ba5b37136f12fe6f94968`
  - 知识清单 `content_sha256` = `58e139f576e2ca210f10cd04ecc3326149b7b03e859351d055ac7c3442a1778c`
  - `api_contract_version` = `openapi-normalized-2026.11-v1`
  - 前端构建 `index.html` = `777be33cd02c181f3724ea8b573ebbbf520e86cb1e36256243ba3153928e2d37`
  - 前端构建 `assets/index-C5ZfkobK.css` = `bd65fa406d4aa0ea88e4db84ca39ec5526b90f51bebb21e6678c412f4a105722`
  - 前端构建 `assets/index-Df9cK9Fb.js` = `8299fa0ae5f35d705972d155aa2f4a69494275776300d06ef9421bdd5e8e31f3`

## 7. 收尾与证据索引

- **隔离栈**：本轮从未启动，无需停止。
- **临时数据**：按仓库唯一清理执行者 `scripts/clean_test_workspace.py` 删除 **14398.2 MiB、0 错误**，全部是本轮 basetemp；
  46 个分片 chunk 日志已归档，用户明令保留的既有目录完好。
- **日常入口**：仓库根 `.env` 的 SHA-256 与 `AGENTS.local.md` 记录的基线逐字节一致；本轮全程未读写日常数据目录，
  既有作品、历史请求与工作区改动未触碰（按同一约束未做逐作品核对）。
- **归档损失（如实）**：更早一轮的 `shards-20261217-220615-707` 未另存即被分片脚本清理；
  `shards-20261217-222131-491` 的日志已归档后被脚本清理。
- **证据索引（均在 `<测试根>`，未入库）**：
  - `manual/20261217-tela-closeout/test_tela_review_probes.py`（独立复验脚本）
  - `manual/20261217-tela-closeout/probes-baseline.log`、`probes-step1..6.log`
  - `manual/20261217-tela-closeout/tela-alias.log`、`tela-alias2.log`、`fix5.log`、`alembic-isolated.log`
  - `manual/20261217-tela-closeout/frontend-vitest.log`、`frontend-build.log`
  - `manual/20261217-tela-closeout/shards-archive/`（四轮 chunk 日志）
  - 最终轮分片目录 `shards-20261218-001559-727/chunk-0..7.log`

## 8. 交付边界

本轮交付范围：代码提交与本报告由用户于 2026-12-18 授权推送至 `main`；PR 与发版不在本轮授权范围内。
