# Shine 视频工作台接入 Tela 的建设与验收方案

**状态**　待实施，供本地开发机直接执行。本文约定实现范围、待验证假设和取证方法，不代表已完成接入或真机验收。

**基准**　2026-12-17 · [Shine main · 6f34dc8](https://github.com/anjingdtl/shine-video-studio/commit/6f34dc843af171b2cba878c96875fac8a475f56b) · [Tela v0.5.23 发布页](https://github.com/sfumato-ai/tela/releases/tag/v0.5.23) · [上游源码 b834b2b](https://github.com/sfumato-ai/tela/tree/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c)

## 1. 本轮要交付什么

给 Shine 增加一个**可选的本地推理后端**。保留 MiniMax-H3、现有项目数据和使用习惯。第一项可交付结果是三条流水线都能用 Tela 为验收版做 RelayVSR X2。第二项是四阶和七阶能用 Tela 拍摄符合条件的独立 Ref2VA 镜头。跨镜接续和 MV 拍摄各自取证后再开放。

用户只在已有三个位置接触新能力。在基础配置绑定一次 Tela。在四阶排片页或七阶导演包选择本批出镜后端。在原验收后高清化面板单独选择本单超分后端。两种选择互不改写。历史项目、未安装及未选择 Tela 的用户保持原路径，默认 ComfyUI。没有第四条流水线、第二个整备向导或额外确认弹窗。

| 阶段 | 本轮工作与交付物 | 可以开放的范围 | 失败时怎么办 |
|---|---|---|---|
| M0 | 版本和文件核验、隔离样片、真实 HTTP 契约、同机对照、故障样本 | 开发验证 | 逐项记清缺口，继续无关能力和模拟测试 |
| M1 | 一份受管运行时、任务对账、验收后 RelayVSR X2 | 七阶、四阶、MV 的验收版衍生单 | 保留原版和已有 ComfyUI 超分，单独推进 H3 |
| M2 | 统一 H3 适配器、四阶冻结与恢复、独立镜真机出片 | 先单图，再扩至被验证的多参考组合 | 不支持的批次维持原能力，明示具体冲突与镜号 |
| M3 | 七阶复用适配器，另做原始潜变量接续验证 | 先开放七阶独立镜，接续链单列 | 潜变量通道不足时整条接续链继续用原方案 |
| M4 | MV 驱动音频、连续镜、母带与重拍验证 | 仅在接续和锁音均有证据后开放 MV 出镜 | 可单独使用 M1，MV 拍摄仍用现行驱动 |
| M5 | 逐项评估量化、缓存、LoRA 等增益，完成回归和交还 | 只展示实测支持的组合 | 关掉相应实验项，其他功能不受影响 |

M1 和 M2 共用 M0 的运行时成果，超分试验失败不阻断独立镜验证。M3 分为独立镜和接续两项，前者不依赖后者。M4 如缺上游接口，完成隔离契约测试、未开放回归和缺口记录即可，验收表仍标记未通过。M5 中不依赖接续的试验、回归与交还继续做。阶段划分只用于开发和验收，不进入用户操作流程。

### 1.1 必须验证的假设

| 编号 | 假设 | 能支持或否定它的证据 |
|---|---|---|
| H1 | 现有 INT8、文本编码器、音视频 VAE 及 RelayVSR 可只读复用 | 离线冷启动且实际加载文件的完整 SHA-256 与部署清单一致，逐项记录是否发生额外下载、转存或替换 |
| H2 | 在 16 GiB 显存、32 GiB 内存的目标机上更划算 | 同配方比较引擎，再与当前 PDD8 成片比较。统计可用片耗时、峰值、溢写、失败和重拍，见第 10 节 |
| H3 | HTTP 独立超分能接入现有交付合同 | 三模式标准母版逐段跑通，帧界、时间戳、原声、字幕、章节和原文件哈希均合格 |
| H4 | 独立镜的参考顺序、说话人和最终提示词可保持 | 比较冻结清单、真实请求和可解码结果。用可区分的双人双声和带声视频反例取证 |
| H5 | 原采样尾段能无损回填并锁定 | 同次采样取原始张量，下一次按位回填并验证掩码。仅拿到 MP4、重编码或视觉相似均不足以证明 |
| H6 | 任务断线、取消和换引擎时不会重复提交或抢卡 | 注入丢回执、重启、过期、占端口和双 Worker 竞争，核对外部提交次数及单一租约 |

### 1.2 不改动的约束

- 保留剧本、分镜、导演包、提示词版本、角色资产、素材中心、原生剪辑、质检和人工采纳。保持默认钉住续写和镜内 CUT 表达。不得为了使用 Tela 自动改成独立镜、缩短时长、删参考、改台词或丢声音。
- 真实拍摄仍须有真实参考媒体。保留 Ref2VA 主线和现有受控 I2VA、L2VA、FL2VA。禁止纯文本 T2VA。模拟环境不得因选择 Tela 产生真实推理。素材中心的 ComfyUI、MOSS、Krea2 与 Shine 的 Python 服务照常使用。
- 不改装用户的 ComfyUI，不从节点内嵌套调用 Tela。生产仅由原 Worker 调本机 `tela serve`。`tela render` 限隔离取证，不能成为另一个生产入口。
- 不恢复已撤销的 PTD、旧像素尾帧策略或默认风格 LoRA。不捆绑权重、运行时、私有素材或机器配置。不加入云端转发、自动换后端、静默降配或全局自动更新。

## 2. 先定位现状，再改原入口

开工按 [AGENTS.md](../AGENTS.md) 的阅读顺序、[历史细则](AGENTS_HISTORY.md) 和本机约定核对实际代码。本文引用的路径均相对仓库根，下面后端路径省略 `backend/shine/`。如本地主线已有后续重构，以实际唯一职责入口为准，在验收记录写明差异，避免把旧入口另建回来。

当前 `AGENTS.md` 第 3.1 节将正式视频执行限定在 ComfyUI。M0 在隔离环境取证。实施本次用户指定的可选接入时，先在 [上游审计](upstream-audit.md) 登记版本、许可、接口和限制。在同一改动内为已实施范围更新第 3.1、3.3、4 节、README、设置说明和相关测试。明确 ComfyUI 保持默认，Tela 仅承接明确选择且已验证的本地任务。未验能力继续按现行约定执行，不扩大到其他模型或自动改默认值。

| 归属 | 需阅读和改造的入口 | 本轮职责 |
|---|---|---|
| 基础配置 | [setup_summary.py](../backend/shine/comfyops/setup_summary.py)、[environment.py](../backend/shine/foundation/environment.py) | 在 `_capability_verdict`、`sealed_optional_capabilities`、`capability_report` 等现有投影增加分用途事实，沿用已绑定文件和原整备流程 |
| 生成策略 | [strategy.py](../backend/shine/strategy.py)、[mode_policy.py](../backend/shine/h3/mode_policy.py) | `resolve_shot_generation_mode` 决定生成模式。`strategy_options` 与 `strategy_blockers` 共享一份后端能力矩阵，交给现有 `h3_strategy_options`、`h3_strategy_blockers` 对外投影 |
| H3 调用 | [foundation/h3.py](../backend/shine/foundation/h3.py)、[schemas.py](../backend/shine/schemas.py) | 扩展现有请求和回执，按冻结值选一个适配器。ComfyUI 保持原工作流编译和提交 |
| 显卡与进程 | [scheduler.py](../backend/shine/comfyops/scheduler.py)、`platform_gpu.py`、`comfyops/renderer_release.py`、`runtime_orchestrator/identity.py` 和 `status.py` | 同一张租约表承担占用、续租、等待、交接和退出。登记受管实例身份 |
| 后期 | [api_post_enhancement.py](../backend/shine/api_post_enhancement.py)、[relay_stage.py](../backend/shine/comfyops/relay_stage.py)、[post_media.py](../backend/shine/media/post_media.py) | 同一衍生工单、同一分段、同一装配，按单选超分适配器 |
| 四阶 | [生产快照](../backend/shine/manual4/production/service.py)、[四阶 Worker](../backend/shine/manual4/worker.py)、`manual4/storage/models.py` | 在生成图与拉起实例前确定后端，保留排片、尝试、采纳与恢复 |
| 七阶 | [services.py](../backend/shine/services.py)、[worker.py](../backend/shine/worker.py)、`director/package.py`、`production/runner.py`、`comfy/provider.py` | 保留导演包、系列归属、依赖失效和恢复入口，复用四阶验证过的适配器 |
| MV | [service.py](../backend/shine/mv/service.py)、[worker.py](../backend/shine/mv/worker.py)、[driver.py](../backend/shine/mv/driver.py)、`mv/timeline.py`、`mv/delivery.py` | 保留独立业务调度、原时钟、驱动、候选和母带。只替换满足合同的渲染调用 |

**一套事实**。基础配置保存已绑定运行时和能力，原批次或工单冻结所选配置，原尝试保存提交证据。前端、管家和恢复逻辑读同一份数据。

**一个裁决**。将已绑定能力和本次请求需求输入已有策略裁决。后期复用 `relayvsr_machine_readiness` 对应的可用性投影。前端只显示选项、原因和定位。执行时发现文件真实变化或服务错误按原错误链返回，不再扫描机器、重审节点或生成第二份就绪判定。

**一个执行者**。现有 Worker 按冻结值只调用一个后端。建议在 `backend/shine/tela/` 内集中实现受管实例、协议客户端和请求映射，保持模块小而可测。业务状态迁移、租约、质检和产物归属留在原有代码。禁止新建业务队列、常驻轮询 Worker、旁路数据库或替代排片器。

## 3. M0 · Windows 环境与运行时验证

### 3.1 开工与安装

1. 在现有主仓记录 `git status --short --branch`、`git rev-parse HEAD`、远端地址和主线差异。保留已有改动。对照本机 `AGENTS.local.md` 留存日常配置、数据目录、启动身份及可打开的原作品基线。隔离数据和证据按 `scripts/shine_test_root.py`、`SHINE_TEST_ROOT` 和仓库第 6 节分配。源码使用当前检出。先将 `SHINE_DATA_DIR` 和 `SHINE_RUNTIME_ENV_PATH` 指向本轮隔离数据目录及其 `.env`，再导入应用模块或操作基础配置。
2. 使用附录 A 列出的固定发行版和现有完整权重清单。先识别已绑定文件、已有解压目录和本地缓存。优先外置安装，通过原设置入口选版本目录，保留 DLL 和 FFmpeg 工具链。校验发布资产来源、归档摘要、程序摘要、架构、版本和驱动兼容性。本地计算摘要只能标识文件，不能冒充上游签名。
3. 缺组件时仅显示所选项缺口和合法来源。沿用现有下载、续传、校验和手动定位。未建可信清单的外部程序先支持手动绑定与离线导入，不给全体用户自动下载。权重不移动、不覆盖、不因大小写或目录差异再复制一套。不修改日常环境变量、全局 PATH 或旧版启动项。
4. 隔离执行 `tela --version`、`tela doctor --json`、附录 B 的 dry-run，再做一个真实 CLI 样片及一个真实服务样片。用同样方法验证独立 X2。命令返回成功仅证明对应步骤。服务必须能通过 HTTP 上传、返回任务号、下载并完整解码，CLI 单独成功不能开放产品选项。
5. 记录系统、GPU、驱动、运行包、程序和模型摘要，采集启动输出中实际选择的模型、精度、默认预设及 LoRA。阻止隐式加载 `presets/default.txt` 导致的模型、步数或缓存变化。服务启动若要求默认主模型，测清是否真实占用 H3 显存、是否仅有 X2 文件也可运行，不能宣称纯超分免装 H3，不能偷偷补装 H3。

### 3.2 将 Tela 纳入原整备与受管进程

- 在已有基础配置下提供可选 Tela 绑定，分别投影“验收后超分”“独立 Ref2VA”和未来能力。共用同一运行时身份和同一份文件证据。X2 查 X2 及其真实启动依赖，H3 查对应主模型和编解码器。未选时不启动服务、不扫盘、不影响全局 `READY`、不强制跑小样。
- `relayvsr_machine_readiness` 当前包含 ComfyUI 的节点核验。提取共用文件证据，按所选后端组合运行时证据。保留原返回值供旧调用使用。`available` 必须与用户当前选项一致，禁止将“两种后端都齐”当准备完成，禁止用 Tela 就绪替代尚未装好的 ComfyUI 节点。
- 用参数数组启动受管的 `tela serve`，监听 `127.0.0.1` 上由现有管理器分配的空闲端口。固定子进程工作目录、设备、程序路径与启动配置摘要。由子进程环境传入一次实例密钥 `TELA_API_KEY`，客户端使用 Bearer。需要跨 Worker 恢复时沿用本机受限凭据机制，数据库只存引用。无法重新证明身份或取回凭据时进入原对账流程。
- 子进程限定 `TELA_OFFLINE=1`、独立 `TELA_MODELS`、`TELA_CACHE`、`TELA_SPILL_DIR`、`--work-dir`。以 `COMFYUI_MODELS` 只读复用原模型根。显式 `--models` 会关闭 ComfyUI 回退查找。隔离目录残留同名文件时以实际解析摘要核对。主动清除继承的开放监听、跨域、代理和远程下载配置。禁用任意本地路径、外部 URL、旧 `/render` 路由和浏览器直连。
- 单实例内的启动级选项包括主模型、文本编码器、音视频 VAE、量化、设备、显存预算。批内仅相同启动配置复用实例。切换配置或从 H3 切到超分、图片、审片时由原管理器完成交接。配置变化不影响已经冻结的任务，无法复原原版本则给出具体原因。
- 复用 `ResourceScheduler.admit`、现有资源槽、租约心跳和所有权令牌。任何时刻全局最多一个本机模型阶段占卡。等待显卡不报失败。先取得租约再启动，未获准时保持原队列。网络等待、上传、采样、下载和装配期间持续续租，丢失所有权立即停止新提交与发布。
- 保留 `POST /api/v1/setup/managed-processes/release`、停止 Worker、停止后台、重启及意外退出的同一收尾链。仅操作归属本安装的实例。`POST /free` 只请求卸载。按原规则核实 PID 与出生时间、Windows Job Object、端口释放及显存交接，完成租约结算。核实不了就保留待对账身份，禁止按进程名或端口杀进程。用户主动停止后禁止 watchdog 拉起。

## 4. 数据、策略与接口约定

### 4.1 决策顺序

先由现有模式策略和排片关系计算完整批次的每镜需求，再用绑定能力判断哪些后端满足全部需求。需求包括模式、真实素材、音频职责、是否读前镜、是否为后镜存尾、上下文窗口、加速、LoRA、二采、制片期 X2、帧网格和设备能力。跨集、跨批已指定的接续源和下游也要纳入。**不能先按后端关闭接续字段，再用缺失字段判定该镜是独立镜。**

已有选项缺失时维持原预设。用户主动选 Tela 后，界面清楚展示实际配方和差异。原预设有 PDD8 等冲突时，在现有策略区提供可明确选用的 Tela 基础配方，选择前不篡改旧预设或既有批次。未解决的冲突在原策略返回中集中列出，例如“第 1 镜需为第 2 镜保存原始尾段。当前 Tela 版本无法交接，请为本批选择 ComfyUI”。禁止镜间自动切引擎。修改后端只作用于新冻结的计划。

### 4.2 建议持久化合同

下表是本轮拟议变更。优先复用已有字段，新增名称可按现有规范收束，不能重复存两份可独立编辑的后端选择。

| 落点 | 变更 | 兼容约定 |
|---|---|---|
| `config.py`、`schemas.py` 及前后端请求类型 | 保留 `SHINE_RENDER_PROVIDER` 现有模拟或真实环境语义。H3 的显式批次选择映射到冻结 `provider`，扩展 `RenderProvider`、`RenderRequest.provider` 和相关类型支持 `tela` | 不把全局环境变量改为 `tela`。`mock` 和离线模拟绝不透传真实执行。只有明确支持的业务请求接受新值 |
| `GenerationStrategy`、导演包、四阶和 MV 快照 | 选择只从原策略入口进入。冻结后只读批次 `provider`，各镜按需投影。附带不可变的运行时配置、配方与输入摘要 | 不增加另一个全局默认开关。原 `strategy_sha256()`、旧包、旧快照及未传字段的序列化须逐字节兼容 |
| `H3ExecutionRequest`、`H3ExecutionReceipt` 和尝试记录 | 复用提示词、参考、seed、尺寸、帧、加速、音频、`hold_latent`、`tail_latent`。分开记录请求摘要、服务实例、外部 ID、结果、错误及产物哈希 | 现有 `prompt_graph_sha256` 只描述真实 ComfyUI 图。新增可辨识的请求摘要或带类型的证据，调整只允许图哈希的约束，禁止伪造空图 |
| 后期 `PostRequest`、`PostEnhancementOrder.plan` | `engine=relayvsr` 表示算法，新增可选 `backend` 表示执行方。新单的 Tela 配方用 `post-enhance-v2` | 默认和显式 ComfyUI 仍走原 `post-enhance-v1` 及原摘要。旧单可查、续跑、取消和复用 |
| 各模式现有提交记录 | 复用 `provider_job_id` 或既有 `prompt_id` 槽位保存外部 ID，按后端和实例区分，透传原尝试编号、租约代次和意图 | 历史 ComfyUI 对账不接收 `vid_…`。不靠 ID 前缀猜后端，避免不同实例复用任务号时串单 |

区分三类摘要，沿用项目确定性 JSON 和 SHA-256 规范。

1. **计划身份**包含原业务身份、后端、协议版本、二进制和权重完整摘要、实际精度、采样与缓存选项、LoRA 顺序和强度、媒体及最终提示词摘要、帧与裁切、输出编码和后期目标。摘要与可复原的冻结内容一起保存。使用稳定资产标识，不把机器路径、端口、令牌、时间或临时文件名写入新增配方身份。
2. **尝试证据**在实际素材就绪后生成，包含计划身份、尝试号、上镜真实尾段摘要、实际提交参数和有序输入字节摘要。实例代次、租约、提交意图及外部 ID 关联到该尝试。后镜在建单时只能冻结依赖关系，不能捏造尚未产出的上镜哈希。
3. **产物证据**包含原始视频及需要的尾段摘要、媒体探测、最终交付版本和质检结果。核验已存字节后方可续跑、采纳和发布。相同计划已存在时复用原单，换引擎、模型或生效参数生成新身份，端口变化不新建业务单。

数据库优先沿用现有不可变 JSON 和尝试记录。逐项查枚举、校验约束、索引、API 响应、导出、恢复和前端类型。确需新列时用增量 Alembic 迁移，旧记录按原规则读取，禁止重算历史哈希和批量重写项目。在空库、含旧作及在途任务的隔离库执行升级和回读，检查唯一 head 与 `alembic check`。不在日常库上试验降级。

## 5. 受管 HTTP 提交与故障恢复

协议以固定版本的 [服务手册](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/docs/cli.md#server-flags)、[路由](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/apps/tela/serve/routes.cpp)、[任务管理](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/apps/tela/serve/jobs.cpp)、[通用选项](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/src/engine/options.cpp#L422-L457)和 [H3 选项](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/src/models/h3/options.cpp#L645-L708)为准。适配器对本项目实际使用的字段做允许清单。启动参数与单次请求分开组装。

| 顺序 | 操作 | 持久化与约束 |
|---|---|---|
| 1 | 读取 `GET /health`、`GET /readyz`、`GET /v1/models` | 启动时核对实例和模型绑定。HTTP 可达不证明属于本次任务，也不证明模型可用 |
| 2 | 准备请求 | 复查原尝试、租约和取消状态，提交包含 `intent_sha256` 或等价证据的数据库事务，提交成功才可发包。网络调用期间不持有 SQLite 写事务 |
| 3 | `POST /v1/videos` | 关闭 HTTP 客户端、代理和重定向造成的隐式重试。收到 202 后立即记录返回的 `id`、实例身份、回执时间和尝试号，再开始等待。校验 ID 格式并安全构造路径 |
| 4 | `GET /v1/videos/{id}` | 处理 `queued`、`in_progress`、`completed`、`failed`。可读 `/events` 取进度，断流后查询原 ID。只读调用可有限退避，设置独立连接、读取和总等待预算 |
| 5 | `GET /v1/videos/{id}/content` | 完成后立即限量流式写入尝试专属临时文件，完整解码、探测、哈希，经原所有权校验后原子落盘并登记。禁止将部分文件标为完成 |
| 6 | `DELETE /v1/videos/{id}` | 正常完成时先确认本地产物和数据库回执均持久化，再清远端临时结果。清理失败只记待清理。取消时另按下表处理 |

服务的完成或失败任务默认保留 3600 秒，默认 64 条记录，队列或工作目录预算也会提前淘汰历史。服务重启后不能依赖内存中的任务。上传体默认上限 256 MB，JSON 的 Base64 和 multipart 边界都要计入。大文件优先直接传 multipart。必要时在已验证的启动配置中调预算。无法容纳时显示具体段和大小，禁止暗中降低质量、重切已冻结的帧界或开启任意路径。

### 5.1 两个最小请求

下例均发往本机 `POST /v1/videos`。占位符用冻结内容和真实媒体在内存中替换，不把 Base64、凭据、私有正文或本机路径写入诊断报告。

**独立 Ref2VA 样例**。服务已显式绑定对应 H3 模型和编解码器。初始测试关闭所有辅助加速。核对选项实际生效和默认值覆盖情况。

```json
{
  "prompt": "FROZEN_PROMPT_WITH_<Picture 1>",
  "refs": [{"data": "data:image/png;base64,PNG_BASE64"}],
  "size": "672x384",
  "frames": 175,
  "seed": 77,
  "sampler": "euler",
  "steps": 20,
  "cfg": 1.0,
  "shift": "12/3",
  "audio": "generate",
  "lora": "none",
  "spark": "off",
  "spectral": "off",
  "step-cache": "off",
  "ref-cache": "off"
}
```

**独立 RelayVSR 样例**。仅上传一段无声视频。`upscaler` 的模型名称需要能被服务模型根解析。省略 `model` 和 `prompt`，不填默认 H3 模型名。以 `standalone_up` 分支、实际加载文件和输出帧数验证服务走到独立超分。

```json
{
  "videos": [{"data": "data:video/mp4;base64,MP4_BASE64"}],
  "upscaler": "relayvsr:x2:detail=1:interval=15"
}
```

HTTP 模型参数受裸模型标识限制。验证别名、参数后缀及 Flash VAE 实际解析结果。若服务仅支持注册文件名或不接受上述后缀，就使用已实测且冻结相同配方的合法形式。不能映射时记录精确版本、字段、状态码和脱敏报错，不发送本机绝对路径，不把 `model=relayvsr` 当替代。默认 MP4 编码可能影响画质，分别记录实际 CRF、色度采样、色彩范围和重编码次数。探测中间片和交付片的嵌入元数据，防止泄露提示词或路径。

### 5.2 对账与取消必须通过的故障表

复用现有 `classify_external_outcome`、状态机与对账入口。表中是处置语义，不新增另一套业务状态。上游生成任务号，不能把 `X-Request-Id`、种子、时间或提示词当作幂等保证。

| 现场 | 应有处理 | 禁止动作 |
|---|---|---|
| 原尝试无提交意图且能证明未发出 | 原规则记录 `NOT_SENT_PROVEN`，在原预算内继续 | 用网络超时冒充未发送 |
| 收到明确参数拒绝或鉴权失败 | 留存脱敏状态、字段和错误，提示修复对应配置 | 无限重试或换模型 |
| 已发请求丢回执、202 缺 ID、回执写回失败、超时或 5xx 且无法证明未受理 | 记录 `UNKNOWN`，保留身份，无法核实时 `UNCONFIRMABLE`。仅有明确拒绝且证据符合原策略时才处理退避 | 自动重发、改投 ComfyUI、凭列表相似度认领 |
| 已知 ID 且仍是同一受管实例 | 只读查询原任务，按原序继续取回。丢连接不创建新任务 | 换实例追同名 ID |
| 实例变更、404、过期、文件缺失 | 先核对原尝试已登记的本地字节。无可靠证据时沿用未知结果对账 | 将 404 解释为未执行 |
| 已完整落盘但 Worker 崩溃 | 以尝试、内容摘要和所有权匹配为前提，恢复原质检或装配，不访问新服务 | 重新出镜或覆盖已通过成片 |
| 在途取消、停机、租约失效 | 记录取消意图，按已知 ID 请求取消，处理 409、404 和取消与完成竞态。核实物理退出，过期 Worker 不得写最终结果 | 将 DELETE 200 当作显卡释放或业务成功 |
| 用户明确要求另起一次尝试 | 原入口一次性消费授权，原提交身份与结果保留。按原有 `USER_AUTHORIZED_NEW_REQUEST` 记录，有效范围限该尝试 | 给所有未知任务批量重发或伪造未发送 |

MV 维持 `control_mv_run(cancel)` 和 `_abandon_mv_unknown_results` 的专有规则。必须满足其租约已释放等原条件，不给 MV 增加新的未知任务重投入口。

## 6. M1 · 先打通三模式验收后高清化

**使用路径**　用户打开已验收的标准版，在原高清化面板选原比例 2 倍或 2K 适配、选择执行后端并创建衍生版。原版仍可播放、下载和重新选择。只生成衍生件，不回写已通过的镜头，不重新调用 H3 拍摄。

1. 扩展 `api_post_enhancement.py` 的 `freeze`、`create`、`history`、`projection` 及重试入口。保留原 `/api/v1/platform/projects/{project_id}/post-enhancement-orders` 资源和 `expected_source_sha256`。沿用 `lossless_mkv`、`prores_mov` 的源格式约束与 MV 采纳语义。已有同身份订单优先返回，不因当前绑定变化丢失历史。
2. `media/post_media.py::recipe_digest` 现含 ComfyUI 图身份。按计划版本区分旧摘要和新摘要。新配方固定 RelayVSR、Flash VAE、各自摘要、模型参数、编码、引擎版本和输入时基。原 [RelayVSR 图](../backend/shine/comfyops/relayvsr.py) 的噪声 seed 为 0，detail 为 1。核对 Tela 的 seed、时域间隔和边界处理，能够显式匹配的参数写进请求，不能等效的差异记录在对照结果中。`relay_stage.py::_execute_item` 的执行前配方比对也要按版本读取，否则新单会被旧图摘要拒绝。
3. `run_pending_relay_items` 和原 `RelayUpscaleItem` 继续领取、续租、结算。仅 `order_id` 非空且订单选择 Tela 才进入新适配。`order_id` 为空的制片期 X2 逻辑保持原样。分派点放在 `image_renderer`、`ComfyUIClient`、`reconcile_submission` 之前，排查外层因缺 ComfyUI 客户端提前返回的分支。
4. 保留 `segment_input` 的半开区间 `[start,end)`、逐帧裁切、时间戳归零和无声无损中间片。进入同一显卡槽后提交一次 X2。提交钩子沿用 `_persist_intent`、`_record_prompt_id` 和 `_record_unknown` 的原子写入语义，对账按所选协议分派。禁止用外层 ComfyUI 回执替代 Tela ID。
5. 每段通过 `contract` 核对完整解码、原始帧数、帧率、时间戳、宽高恰为 2 倍，记录输出摘要再进入原段落缓存。段落失败只处理原规则允许重试的部分。已完成段按原身份和字节复用。已取消单或旧租约的迟到响应不得发布。
6. `finish` 继续按原顺序拼接。`x2` 保留原比例两倍，`qhd_fit` 使用现有 `geometry` 调整交付画幅。普通作品从原片封装音轨、字幕、章节。MV 用 `mux_mv_with_master` 整曲只封装一次。核验逐轨摘要及原片、母带 SHA 后由原最终事务发布。界面写明 RelayVSR 增强，不能标为 H3 生成式 2K 重建。

**建议的 Shine 建单请求**。以下字段发给 Shine，`backend` 是本轮拟新增字段。`accept_mv` 仍按既有 MV 语义处理。后端根据绑定事实解析并冻结版本与配方，前端不能指定可执行文件、绝对路径或任意服务地址。

```json
{
  "source_delivery_id": "ACCEPTED_DELIVERY_ID",
  "expected_source_sha256": "SOURCE_SHA256_HEX",
  "engine": "relayvsr",
  "backend": "tela",
  "target_profile": "qhd_fit"
}
```

**M1 通过条件**　七阶、四阶、MV 各跑一张真实订单。覆盖两种目标、重复点击、半途取消、恢复、篡改缓存、源片变化、原音字幕、锁定母带及相同输入的旧单兼容。确认零额外 H3 调用、零误启 ComfyUI、原版哈希不变、帧数和轨道核验全部通过。X2 推理画面仍须检查闪烁、锯齿和色偏，不能只凭交付容器无损断言推理中间片无损。

## 7. M2 · 四阶独立 Ref2VA

### 7.1 先把“独立”判对

在 `manual4/production/service.py::_build_snapshot_payload` 中复用现有模式和镜间关系。当前 `tail_latent` 包含 `provider == "comfyui"` 判断，且随后会调用 `compile_m4_h3_workflow`。将“是否为后镜保留尾段”从具体引擎中提取，在能力筛选前算好。只有提交给 ComfyUI 的实际请求才需要 ComfyUI 图编译及节点契约。

| 读上一镜原始尾段 | 为下一镜写尾段 | 举例 | M2 能否选 Tela |
|---|---|---|---|
| 否 | 否 | 真正独立的单采镜头 | 满足本节其余条件时可选 |
| 否 | 是 | 三镜接续的第一镜 | 不可，必须交付尾段 |
| 是 | 是 | 三镜接续的中间镜 | 不可，必须接入再传出 |
| 是 | 否 | 最后一镜或跨批承接的单镜重拍 | 不可，仍须锁定头部 |

无读写尾段仍可能有跨镜视频上下文、首尾关键帧、镜内切接承载片段、长镜窗口或其他外部依赖。M2 只覆盖整批均无此类依赖的单次采样 Ref2VA。已有逻辑将某批判为连续拍摄时，不论开始和结束选中几镜，都不得自动拆批或重写接续方式。普通用户视频参考与来自前镜的接续视频必须分别识别。

### 7.2 统一映射和真实执行

1. 首个明确可选的基础配方沿用现有 `native20` 的业务语义，采用现有 Ref2VA INT8 主权重、显式绑定的编码和解码 VAE、20 步 Euler、CFG 1、shift 12/3，无额外 LoRA、二采、制片期超分和跳步。将 Tela 的实际参数与执行后端一起纳入配方摘要，不复用 `pdd8` 名称。先用单张图通过，再验证多图、音色和视频。
2. 复用原导入、素材版本、提示词冻结、`reference_manifest` 和 `H3ExecutionRequest`。最终正文只使用编译后的版本，逐条比对 `<Picture n>`、`<Audio n>`、`<Video n>` 到素材角色和哈希的映射。应用现有 9 图、3 音、3 视频和合计 12 的上限及业务占位规则。未验证的混合顺序不开放，不能按文件名重排、截断或自动补角色。
3. 单图再到双人双声、带声视频和同视频静音版分别实测。上游对单一音轨可能默认强制复用，普通对白生成显式传 `audio=generate`。视频声明不带声时使用现有无声技术派生件，保留原资产。声明带声时核对其在音频序号中的位置。不得把音色参考变成整段照搬原声，也不得将 MV 的演唱驱动挪用至对白。
4. 由现有 `comfy/vram_guard.py::align_h3_frame_count` 和对应业务时钟确定宽高、帧数、帧率及裁切。冻结实际帧数并传 `frames`，避免再传 `seconds` 诱发第二次取整。24 fps 下，目标 5 秒、7 秒的样例原片分别为 124、175 帧。四阶是否保留整条原片、七阶是否按剪辑出点取 168 帧、MV 怎么去预卷均由原装配决定。
5. `M4ExecutionSnapshot.config_json/items_json/snapshot_sha256` 必须反映实际后端和请求摘要。预览与冻结共用构建函数。冻结后改设置、重新绑定程序或更换素材不能偷换旧任务输入。任务创建、批次恢复和重拍同样读取冻结内容。
6. `manual4/worker.py` 现在在逐镜执行前进入 `managed_m4_comfyui` 并读取 `object_info`。把分派前移到进入受管上下文之前。保留 `M4ProductionRun`、`M4Job`、`M4JobAttempt`、`_persist_submit_intent`、`_persist_submitted` 和 `reconcile_stalled_m4_runs`。让 `ComfyH3Executor` 和新适配器服从同一调用合同。共用回执、技术 QC、回放、重拍、采纳和交付，不创建 Tela 专用业务表。
7. 覆盖无 ComfyUI 连接时的 Tela 任务处理、过期快照、模拟模式、暂停、取消、已保存结果恢复、旧项目重开、单镜失败后独立镜继续。确认不会因 `provider != "comfyui"` 进入 mock、绕开真实质检或错误释放租约。

**通过条件**　从浏览器四阶排片页真实发起，完成单图和已申报的每类参考组合，页面能回放、重拍指定镜、采纳、导出。请求、服务日志和回执能证明使用正确模型、输入顺序、步数与音频职责。接续首镜、重拍末镜、PDD8、二采等反例在原策略区得到准确解释，无外部误提交。

## 8. M3 · 七阶与跨镜接续

### 8.1 七阶先复用独立镜能力

- `director/package.py` 和 `services.py::make_render_request` 在原导演包和任务冻结点投影后端与能力需求。保留 `H3PromptCompiler`、模式裁决、风格与对白冻结、原镜头预算、重拍依赖和系列归属。禁止另写一套七阶 Tela 提示词或把整集交给上游自动拆镜。
- 从 `production/runner.py` 到 `worker.py` 逐处追踪任务领取、`_run_managed_loop`、`run_managed_once`、`_run_comfy_job`、`ComfyUIRenderService.submit_prepared` 和恢复分支。先抽出已有尝试、所有权、租约、准备、回执、审片交接和最终落盘，再分派传输协议。不能只替换最后一次 POST，避免上层提前启动 ComfyUI 或漏领 Tela 任务。
- 将“真实任务”和“特定 ComfyUI 图或节点”分开判断。遍查 `job.provider`、`settings.render_provider`、`offline_simulation`、`prompt_graph_sha256` 和 `provider_job_id` 的读取点，覆盖异常处理、受管重启、超时、模型卸载、续拍、系列释放及崩溃恢复。禁止全仓机械替换条件。
- 至少实拍一个真实独立镜，从导演包冻结到质检、后期、导出，再验证系列中独立失败与下游依赖失效。另选一批需要接续的镜头进行验证。在新协议未获证时保持原选择，整个批次不能悄悄被拆开执行。

### 8.2 原始潜变量是单独的兼容性问题

Shine 的 [latent_tail.py](../backend/shine/comfy/latent_tail.py) 和 [graph_compiler.py](../backend/shine/comfy/graph_compiler.py#L1010-L1084) 保留上一次采样的末尾视频潜变量。按现有网格 `17k+5` 帧对应 `5k+2` 行，39 帧对应 12 行。下一镜从第 0 行开始写入这 12 行，噪声蒙版为 0，后续位置才重新采样。保留区只处理视频，不将上镜对白作为下一镜音轨续播。

Tela v0.5.23 的 [extend 实现](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/src/models/h3/pipeline/encode.cpp#L356-L416) 从输入开头读取指定帧并经过 VAE 编码。`--extend full.mp4:39` 不能提取结尾。预先裁尾同样会经过像素往返。[潜变量画布](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/src/models/h3/pipeline/inpaint.cpp#L29-L59)要求整段形状，并有单独掩码限制。普通 HTTP 视频回执提供 MP4，目前缺乏同任务原始尾段导出和下一次无损注入的完整证据。

**建议未来协议，不能作为 v0.5.23 的现有字段发送。** 若后续上游公开接口支持，或在隔离原型中验证，可参考 [C API 输出](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/include/tela/engine.h#L55-L92) 和 [stamp_mask_bridges](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/src/models/h3/pack.cpp#L591-L639)。本轮不要求维护上游分支，不将第三方源码移入 Shine。

1. 同一次采样完成后，在 VAE 解码前按时间轴取末 12 行，返回视频和独立的尾段件。仅有后继接续的镜头保存。记录来源尝试、格式版本、模型摘要、轴顺序、空间尺寸、dtype、缩放与归一化、原始张量及文件摘要。
2. 下一镜验证源候选仍有效且身份、维度和格式兼容。以同精度导入，核对首 12 行数值和噪声蒙版，证明采样后锁定区域未被更新。不能仅凭容器 SHA 代替对张量内容的验证。没有跨后端互通证据时不混接历史 ComfyUI 尾段。
3. 用 A→B→C 三镜真人或角色动作测试。A 只存，B 读后再存，C 只读。比较两处实际送入的字节、回填张量、掩码、预卷、裁切和结果。补测跨批接拍、重拍 B 后 C 失效、尾件缺失或篡改、分辨率变化、接续取消，以及超出 `needs_context_window` 阈值的长镜。长镜仍由同次采样处理，禁止自动拆成外部多次出镜。
4. 正常播放并逐帧复核接缝的身份、肤质、亮度台阶、站位、动作方向、服装和重复帧。确认没有逐段变暗、美颜蜡化和角色突变。任一关键证据缺失时，保留现有 `STRATEGY_BLOCKED` 说明和原 ComfyUI 接续，不能用像素重编码、最后一帧或 `--shots` 兜底。

## 9. M4 · MV 与母带

不改变 MV 的独立调度。M1 仅接触已验收成片。要开放 MV 出镜，先取得第 8.2 节证据，再单独证明驱动音轨能约束采样、输出和交付时钟。

- 在 `mv/service.py::start_mv_production_run` 原事务冻结 `MVRenderJob.production_facts_json`，包含实际选择、声部、角色、驱动 WAV 摘要、时间区间、预卷、尾部填充、`trim_start_frame`、LoRA 和接续来源。`mv/worker.py::_build_job_references` 继续唯一装配。在 Worker 进入 `managed_mv_comfyui` 之前分派受管实例，让 `MVNativeDriver` 保留原时钟与驱动职责。原候选与恢复规则保持不变。
- 逐项核对 `latent_hold`、`video_context`、`internal_cut`、`independent`，保持默认 `latent_hold`。兼容性按实际使用模式呈现。退役模式不重新引入。`_resolve_internal_cut_trim` 只记录切点偏差，禁止改写冻结时钟。上游 `audio=forced` 可以保留输入声轨，仍须证明采样阶段的锁音、歌手对应和口型时点。导出时替换音轨不足以证明通过。
- 连续母带的解码样本是唯一时钟。驱动片段只服务采样，最终使用 `mux_mv_with_master` 一次封装完整母带。验收对照 [六镜连续 30 秒记录](acceptance/ACCEPTANCE_20261212_MV_CLOCK_AND_CONTINUITY.md) 和 [短段预卷记录](ACCEPTANCE_20261213_H3_LORA_PTD_OPTIMIZATION.md)。不要把声部分类用的拼接样本拿来验收连续听感。

| 验证样例 | 必须复现的时序事实 |
|---|---|
| 六镜连续 30 秒，24 fps | 原始帧数 124、192、175、124、107、209。第 2 至 6 镜各去 39 帧预卷，末镜另去 16 帧。成片分段 124、153、136、85、68、154，共 720 帧 |
| 双声道 44.1 kHz 母带 | 每声道 1,323,000 样本。无损交付解码 PCM 与连续母带逐样本一致。预览验证无跳回、漏唱、重复和断拍 |
| 两段各 3.5 秒 | 原始 90、124 帧，分别取 84 帧。第一段末尾有 6 帧补齐，第二段从第 33 帧开始取，不能一概裁 39 帧 |
| 角色、歌词与重拍 | 逐接缝看站位、麦克风、视线和换唱。指定重拍中段后复查下游候选失效、未改镜保留和锁定段落。双人轮唱不能代表合唱已验 |

若缺失原生接口，MV 页面继续显示当前真实能力。对原后端完成上述时钟回归，明确标注 Tela MV 尚未实拍，不以原后端通过代签新后端。

## 10. M5 · 同机对照与扩展能力

### 10.1 可复现的对照

在同一台 Windows 开发机上先用 RTX 5080 16 GiB、32 GiB 系统内存的目标环境实测。设备变化要单列。没有其他显卡时可用能力夹具验证界面与策略，不能声称已通过 4070 或 5090 真机测试。参考 [T07 与 T10 的旧验收](ACCEPTANCE_20261213_H3_LORA_PTD_OPTIMIZATION.md) 和 [后期验收](ACCEPTANCE_20261213_POST_ENHANCEMENT.md)。旧 T07 的 7 秒 PDD8 执行中位数 66.428 秒仅有两组双热样本。六镜 MV 的 402.1 秒含后期其他环节。两者都不能直接当本轮对照。

| 组别 | 固定输入 | 需要回答的问题 |
|---|---|---|
| A 引擎 | 参考 T07 场景，672×384、24 fps、124 和 175 帧，seed 77、1327、2841。同一正文、图、INT8 主权重、FP16 视频 VAE、20 步 Euler、CFG 1、shift 12/3，关闭 LoRA、二采、超分、跳步 | 两端尽量同配方时，加载、编码、采样、解码和落盘分别变化多少 |
| B 实际生产 | 现有 ComfyUI PDD8 对同秒数、同输入的 Tela 可用配方，另测一镜中文对白、一镜双人动作 | 实际可用成片是否更省时，人物、动作、口型和声音有没有恶化 |
| C 后期 | 同一验收版、同一组无声段、相同 X2 目标，含标准横幅、竖幅、短末段和六镜 MV | 总耗时是否包含切段、等卡、上传、装配和校验，细节有没有闪烁或过锐 |
| D 连续生产 | 同一有效批次连续运行，加入一次取消恢复与一次服务切换 | 热机复用、内存增长、显存卸载、临时盘占用、重复出片及对账是否稳定 |

每端独立记录一次冷启和一次预热。热机用受管服务连续执行，每种时长至少三对种子。单卡按整组串行，复测时交换两组先后顺序。记录是否复用模型、系统缓存和服务实例。种子仅用于配对，相同数值并不保证跨引擎得到相同噪声或画面。若实际采样器、注意力、精度或编码仍有差异，写在对照表中并限制结论。

- 同时采集提交至可播放、领取至完成、单阶段计时、显存峰值、进程和系统内存、共享显存、分页或溢写峰值、峰值盘占用、失败类别、重试次数及成片秒数。原始样本保留，不掩盖 OOM 或长尾。未知指标标未采集。
- 计算每条可用片成本时，以同组含失败、重拍、调度的总耗时除以通过同口径审片的片数。全部失败记无可用片。另列成片每秒耗时，说明总耗时和纯采样时间的区别。跨引擎提速按 `1 − Tela 耗时 / ComfyUI 耗时` 计算，基准不为零才报告。
- 正常速度看全片，再看接缝、帧序和关键动作。盲评角色与衣着、肢体和脚底滑动、站位、视线、动作因果、镜内转场、偏色、曝光、嘴型、台词、额外人物、旁白和外语乱入。技术 QC 和人工审片分开记录，不得替用户勾选采纳。没有人工结论写待复核。
- **建议的工程判断标准**只用于是否值得推荐。先满足所有对应技术合同和无明确质量退化，再比较热机端到端中位数和可用片成本。优先推荐可用片成本降低至少 15% 的组合。若峰值显存至少降低 20% 且可用片成本增幅不超过 10%，或同条件下原方案反复 OOM 而候选稳定完成，可作为节省显存的备选。小样本只给初步判断，不能写入用户运行门禁，不据此自动改默认后端。

### 10.2 扩展项一次只改一个变量

| 项目 | 验证方法 | 开放边界 |
|---|---|---|
| 显存预算 | 先测原配置，再单独测 `--vram-budget 12gb`。同时记录内存、磁盘和解码峰值 | 16 GiB 机器能启动不代表长时间连续生产稳定。不把 12 GB 写死给所有设备 |
| Spark、TeaCache | 基准全关，再分测 `--spark on` 和 `--step-cache tea`，记录实际阈值、跳步与命中情况，最后才测组合 | 核实所选采样器是否实际支持，禁止把未生效的选项算入收益 |
| NVFP4、INT4、W4A8 | 明确区分文本编码器与主 DiT。匹配显卡、权重格式、实际内核、显存、口型和肤色 | 首轮复用 INT8，额外大模型仅按已有下载授权和实际需求准备。W6A8 不直接替代 W4A8 |
| 现有 PDD8 | 逐项核对 `MiniMax-H3-Ref2VA-Acc-8Step.safetensors`、补丁、输出头、采样调度与结果 | `--steps 8` 和 FastH3 Omni 的内置 PDD 头均不足以证明等价。未验证前只由原后端执行此配方 |
| 风格与动作 LoRA | 沿用已批准预设、通道、强度、注词和顺序。热实例测 A 开、全关、B 开、再关，观察残留和色偏 | 不默认附加任何风格或修复。没有同等支持时返回原策略冲突，不默默移除 |
| 关键帧、二采与制片期 X2 | 分别对照现行 FL2VA Turbo、标准二采、LMS 和制片期超分的输入、输出与许可 | 逐项另取证。M1 合格只覆盖验收后超分，不能同时标为这些功能已经可用 |

## 11. 原界面、自动化与回归

### 11.1 用户看到的变化

| 页面 | 实现位置 | 预期行为 |
|---|---|---|
| 基础设置 | [SetupCenter.tsx](../frontend/src/components/SetupCenter.tsx) | 一处可选绑定，显示版本、复用文件、实际待下载量、分项支持范围和处理建议。未安装不出现全局红色故障 |
| 验收后高清化 | [PostEnhancementPanel.tsx](../frontend/src/shared/PostEnhancementPanel.tsx) | 三模式共用。目标画幅与执行后端分开选，历史单显示原版本、原后端、分段进度、可恢复状态和播放下载 |
| 四阶排片 | [ScheduleProduceStagePage.tsx](../frontend/src/manual4/pages/ScheduleProduceStagePage.tsx) | 原生成策略区选择本批后端。预览显示镜号、冲突和实际配方。活动批次只读快照，刷新后不漂移 |
| 七阶导演包和视频生产 | [DirectorShootPanel.tsx](../frontend/src/components/DirectorShootPanel.tsx)、[DirectorProductionRunPanel.tsx](../frontend/src/components/DirectorProductionRunPanel.tsx) | 第⑤步选择并冻结，第⑥步显示运行值及恢复动作。切换项目、历史包和深链接时不串配置 |
| MV 工作台 | [MVStudioApp.tsx](../frontend/src/mv/MVStudioApp.tsx) | 先复用原后期面板。M4 通过前不展示可开拍的 Tela MV 选项。通过后只在原排片区选择 |

页面使用同一后端返回的可选项和原因。禁用项指明受影响镜号、冲突功能与可行操作。没有实际能力时不硬编码“已就绪”“提速 81%”或“低至 3 GB”。原 API 客户端遗漏新增字段时仍按旧行为工作。同步更新类型、接口示例、审计、诊断导出和错误文案。已有管家动作如需读写该选择，只在 `copilot/declarations.py` 扩展原声明，调用同一业务入口并重新生成契约，不给外部 Agent 直接控制 Tela 进程或任意文件的接口。

### 11.2 专项测试与最终回归

以下是测试主题。优先补进现有测试模块，涉及假权重时用 `tests.conftest.make_sparse_file`。模拟服务只用于测试协议和异常，禁止在产品中展示为真实出片。

| 专项 | 必测断言 |
|---|---|
| 配置与快照 | 未安装、旧记录、缺文件、同名错哈希、配置变更、模型目录迁移、显式选用和模拟模式。旧请求与旧摘要不变，改变后端只影响新身份 |
| 服务与调度 | 端口冲突、假冒实例、令牌过期、两条流水线竞争、启动失败、切换与卸载、取消与主动停机、租约过期、代理环境。无越权停止、无双占卡 |
| HTTP 故障 | 202 丢 ID、超时、400、401、413、429、503、409、404、断流、过期、破损内容、磁盘满、回执落库失败。在测试服务端计数，未知结果不得发生第二次提交 |
| 三模式后期 | 旧单和新单幂等、音画和章节、竖横版、重复提交、取消与恢复、源片变更、段缓存损坏、临发布丢租约、未选用不误启 |
| 四阶与七阶 | 独立镜全链路、多参考顺序、带声视频、无实物参考、前后关联、首镜需存尾、旧包重放、重拍失效、停止后恢复、ComfyUI 原配方与离线模拟 |
| 接续与 MV | 三镜读写矩阵、张量与掩码、前镜补齐、换唱、母带时钟、历史策略、未支持功能不得开放。缺上游支持时原链回归与隔离试验分列 |
| 前端与真实浏览器 | 新用户未安装、绑定后刷新、选择预览与冻结、切换作品、恢复旧单、错误提示、取消恢复、播放与下载。核对页面、API、数据库、渲染器和交付文件对应同一尝试 |

各阶段先跑对应定向测试及前端用例。代码合拢后在最终源码状态完成一次全量。若修复改变已测行为，补跑受影响测试并对最终版本重新确认，不能拿修复前结果结项。

1. 遵循 `AGENTS.md` 第 5.3、5.4、6 节。先设置隔离 `SHINE_DATA_DIR` 再导入应用或运行生成器，环回请求免代理。在仓库根用 `.\run_backend_shards.ps1 -WorkRoot <测试根>` 按文件并行 8 分片，检查每片退出码 0 且无 FAILED 或 ERROR。记录分片日志目录。定向 pytest 需自设本轮 basetemp。
2. 在 `frontend/` 执行 `npx vitest run --no-file-parallelism`、`npx tsc -b --noEmit` 和生产构建，构建输出按仓库规范隔离。运行 Ruff 覆盖 `backend/shine`、`backend/alembic`、`backend/tests`、相关脚本及变更文件。
3. 在 `backend/` 用项目解释器运行 `scripts/generate_shine_copilot_contracts.py --check`、`scripts/generate_copilot_knowledge.py --check`。检查隔离库 Alembic 升级到唯一 head 及 `alembic check`。核对 `git diff --check` 和新增文件。
4. 用正式入口和隔离栈进行真实浏览器穿测。真机操作复用原受管入口，不手工另起 ComfyUI。每个申报可用的能力至少留下真实业务请求、外部回执、媒体核验和可播放结果证据。确保未安装 Tela 的原用户仍能整备、出片、超分和交付。
5. 按第 5.6 节核验日常入口干净重启、端口占用、半启动残栈、显式停止。动过更新链路还要验证更新行为。停止隔离栈并确认没有遗留实例与 GPU 租约，再清理本轮临时数据。

## 12. 升级、回退与交还

**升级**　以已验证的完整版本和配置为一个可复现组合。未来版本先旁路验证程序身份、服务参数、HTTP 样例、旧提交恢复和同机样片，再更新可选版本。程序升级不能改变原工单，也不能要求工作台、ComfyUI 和模型同时升级。上游按 [BUSL-1.1](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/LICENSE) 授权，生产用途、实体规模和托管场景有条件。首期只绑定外置程序，发布、捆绑、对外托管或商业生产前分别复核对应版本许可与第三方模型条款。

**回退**　新批次和新订单在原选择处改回 ComfyUI 即可。停止向故障版本派发新任务，已提交的任务先对账，已保存的结果从原产物继续。需要重拍时明确新建尝试并保留原记录。已有订单不得改写为另一后端。保留旧版程序、旧配置、历史媒体与兼容读路径，不清空数据库、不删除旧项目。发布回退前先验证上一版能否安全读取新增类型，不能识别时优先用本版停用可选能力并完成在途结算。

**本机交还**　按 `AGENTS.md` 第 5.3、6.4、6.5 节执行。隔离验收通过 `start_shine.ps1 -DataDir` 启动，`SHINE_RUNTIME_ENV_PATH` 指向本轮隔离目录自己的 `.env`。工作开始前保存根 `.env` 原始字节及摘要，若原先没有则记不存在。全程保留用户并发修改。退出时经 `scripts/stop_shine.py --data-dir` 收尾，复核端口、租约与进程记录。用 `scripts/clean_test_workspace.py` 先演练并核对归属，再按仓库规范清理本轮临时文件、溢写和大文件，记录释放空间与剩余占用。恢复日常配置，以 `启动 Shine 工作台.cmd` 复核原库、原作品和三服务。交还失败要写明原因，不能把隔离库当日常库留下。

### 12.1 验收记录模板

在 `docs/` 形成一份脱敏验收 Markdown。填写实际日期、Shine 起始提交和最终源码摘要、Tela 版本和校验值、显卡驱动、变更模块、迁移结果、原用户回归、真机数据、失败复现、可用范围和交还结果。以下表可直接复制。先将所有状态保留为“未测”，以真实证据更新。

| 能力 | 实现范围 | 模拟或专项 | Windows 真机 | 人工复核 | 对外可用范围与遗留问题 |
|---|---|---|---|---|---|
| M0 复用、启动、鉴权与释放 | 待填 | 未测 | 未测 | 未测 | 待填 |
| M1 七阶、四阶、MV 超分 | 待填 | 未测 | 未测 | 未测 | 分三项记录 |
| M2 四阶独立镜 | 待填 | 未测 | 未测 | 未测 | 按参考组合记录 |
| M3 七阶独立镜 | 待填 | 未测 | 未测 | 未测 | 待填 |
| M3 原始尾段接续 | 待填 | 未测 | 未测 | 未测 | 列出协议证据或缺口 |
| M4 MV 出镜与锁音 | 待填 | 未测 | 未测 | 未测 | 与 MV 超分区分 |
| M5 低显存与提速组合 | 待填 | 未测 | 未测 | 未测 | 按配方记录 |

每行附本机证据索引。性能附表至少列出组别、时长、原片帧数、种子、真实配方摘要、冷或热、端到端耗时、显存与内存峰值、质量结论、失败及重拍。自动测试、真机执行和人工观感各自独立报告。未测、外部能力缺失、测试失败、已实现未开放分别说明。

截图、日志、请求样本、视频、数据库、令牌和本机路径只留本机受控目录。公开仓仅保留脱敏报告、源码、契约和测试。不要提交权重、运行包、业务素材或测试缓存。除非另获明确指示，本轮建设在现有本地 `main` 原地完成，不创建其他检出或工作树，不发版、不推送主分支、不提交 PR。

## 附录 A · 安装与文件对照

从 [v0.5.23 发布页](https://github.com/sfumato-ai/tela/releases/tag/v0.5.23) 选 Windows x64 包。按 `nvidia-smi` 显示的驱动支持能力，驱动支持 CUDA 13.0+ 时优先 `tela-windows-x86_64-cu134.zip`，支持 CUDA 12.8+ 但未到 13.0 时选 `tela-windows-x86_64-cu128.zip`。保留完整解压目录，确认 FFmpeg、FFprobe 在子进程 PATH。缓存、临时输出和溢出文件放在测试根下的高速盘。记录安装包和程序 SHA-256，升级只替换候选版本，保留回退版本。

下表来自 [Shine H3 部署清单](https://github.com/anjingdtl/shine-video-studio/blob/6f34dc843af171b2cba878c96875fac8a475f56b/config/deployment/h3-ref2va-windows-x64.json#L1550-L1684) 和 [RelayVSR 清单](https://github.com/anjingdtl/shine-video-studio/blob/6f34dc843af171b2cba878c96875fac8a475f56b/config/deployment/relayvsr-x2-windows-x64.json)。哈希前缀方便人工对照，整备沿用清单的完整校验结果。它们不证明某台机器已经装齐。

| 组件 | 文件名 | GB | SHA-256 前 12 位 |
|---|---|---:|---|
| Ref2VA 主模型 | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | 20.97 | `9255f52b6677` |
| Qwen3-VL 文本编码器 | `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` | 15.69 | `35a88d510442` |
| 视频 VAE | `minimax_h3_video_vae_fp16.safetensors` | 5.21 | `7c1f131492e7` |
| 音频 VAE | `minimax_h3_audio_vae_fp32.safetensors` | 0.61 | `8e505d95dd15` |
| Shine PDD8 加速包 | `MiniMax-H3-Ref2VA-Acc-8Step.safetensors` | 1.37 | `111c82e669f6` |
| RelayVSR X2 | `relayvsr_x2_lightx2v_int8_convrot.safetensors` | 5.16 | `240e75e0c17c` |
| Flash VAE X2 | `relayvsr_flash_vae_x2_fp32.safetensors` | 0.13 | `b5bb0339acb5` |

前四项约 **42.47 GB**，最后两项约 **5.29 GB**，按清单核对后原地只读复用。Tela 的[默认视频解码 VAE](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/src/models/h3/options.h#L66-L75)指向 INT8，Shine 的常规视频 VAE 为 FP16。首轮显式指定编码和解码使用同一份 FP16 文件。Qwen 的 NVFP4 文本编码器与 NVFP4 视频主权重是两种文件。首轮不额外下载 DiT，W6A8 和 W4A8 分开标识。

## 附录 B · Windows 单镜试跑模板

以下 CLI 仅用于隔离验证。命令为实施模板，需在目标机验证。按基础配置解析真实文件路径，若安装目录已重排，以已绑定的完整路径为准。使用新 PowerShell 会话，在独立测试目录放置 `person.png` 和 UTF-8 的 `prompt.txt`，正文只引用一张已绑定的 `<Picture 1>`。设置 `SHINE_TEST_ROOT`、`COMFYUI_MODELS`（指向 models 目录），把已校验解压包中的 `tela.exe` 所在目录加入该进程 PATH，并确认 `ffmpeg` 和 `ffprobe` 的实际路径。确认 GPU 空闲，不与正在生产的工作台抢占显卡。本例的 `text=nvfp4a8` 只面向匹配的 Blackwell 设备。其他架构按实际已验证的文本编码器和量化能力处理，不照搬该参数。

```powershell
$ErrorActionPreference = 'Stop'
$tela = (Get-Command tela.exe -CommandType Application).Source
$models = (Resolve-Path -LiteralPath $env:COMFYUI_MODELS).Path
$round = (Get-Date -Format 'yyyyMMdd') + '-tela-h3'
$root = (Resolve-Path -LiteralPath $env:SHINE_TEST_ROOT).Path
$work = Join-Path $root "manual/$round"
New-Item -ItemType Directory -Force -Path $work | Out-Null
$env:TELA_OFFLINE = '1'
$env:TELA_CACHE = Join-Path $work 'cache'
$env:TELA_SPILL_DIR = Join-Path $work 'spill'
$env:TELA_MODELS = Join-Path $work 'models'
New-Item -ItemType Directory -Force -Path $env:TELA_CACHE,$env:TELA_SPILL_DIR,$env:TELA_MODELS | Out-Null
$dit = Join-Path $models 'diffusion_models/Minimax-H3/minimax_h3_ref2va_pruned_int8_convrot.safetensors'
$enc = Join-Path $models 'text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors'
$vv = Join-Path $models 'vae/MiniMax-H3(1)/minimax_h3_video_vae_fp16.safetensors'
$av = Join-Path $models 'vae/MiniMax-H3(1)/minimax_h3_audio_vae_fp32.safetensors'
$ref = (Resolve-Path -LiteralPath './person.png').Path
$promptPath = (Resolve-Path -LiteralPath './prompt.txt').Path
$clip = Join-Path $work 'ref2va-175f.mp4'
if (Test-Path -LiteralPath $clip) { throw '请保留既有样片，为本次试跑选择新文件名' }
foreach ($file in @($dit, $enc, $vv, $av)) {
  if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "未找到绑定文件 $file" }
}
& $tela --version
if ($LASTEXITCODE -ne 0) { throw '版本读取失败' }
& $tela doctor --json
if ($LASTEXITCODE -ne 0) { throw '请检查诊断报告，记录缺失组件' }
$render = @(
  'render', '--offline', '--checkpoint', $dit, '--text-encoder', $enc,
  '--video-vae', $vv, '--video-vae-decode', $vv, '--audio-vae', $av,
  '--quant', 'dit=int8', '--quant', 'text=nvfp4a8',
  '--quant', 'vae-video-enc=fp16', '--quant', 'vae-video-dec=fp16',
  '--lora', 'none', '--sampler', 'euler', '--steps', '20', '--cfg', '1',
  '--shift', '12/3', '--spark', 'off', '--step-cache', 'off', '--ref-cache', 'off',
  '--spectral', 'off', '--preview', 'off', '--metadata', 'none',
  '--ref', $ref, '--size', '672x384', '--frames', '175', '--seed', '77',
  '--audio', 'generate', '--prompt', ('@' + $promptPath), '-o', $clip
)
& $tela @render --dry-run
if ($LASTEXITCODE -ne 0) { throw '请核对文件路径、版本及参数' }
```

检查 [dry-run](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/apps/tela/render.cpp#L429-L497) 中的版本、实际 checkpoint、提示词、参考顺序和 175 帧。诊断输出可能含本地路径和提示词，仅在本地保留。上面到此为止不会生成视频。下列命令才执行一次真实推理，产生独立样片。后续热机比较用常驻服务执行，单次 CLI 用时单列。

```powershell
$timer = [System.Diagnostics.Stopwatch]::StartNew()
& $tela @render
$timer.Stop()
if ($LASTEXITCODE -ne 0) { throw 'Tela 出镜失败，请保留日志' }
$timer.Elapsed.TotalSeconds
ffprobe -v error -count_frames -show_entries stream=codec_type,width,height,avg_frame_rate,nb_read_frames,sample_rate -of json $clip
if ($LASTEXITCODE -ne 0) { throw '媒体探测失败' }
ffmpeg -v error -xerror -i $clip -f null -
if ($LASTEXITCODE -ne 0) { throw '样片未通过完整解码' }
```

只试验后期时，可独立对现有的无声标准分段执行 `tela render --offline -i input.mp4 --upscaler relayvsr:x2:detail=1:interval=15 --metadata none -o trial-x2.mp4`。前提是两份超分文件位于 Tela 可查到的目录。Shine 的隔离包可能在不同目录，届时把参数换成 `模型完整路径:x2:vae=解码器完整路径:detail=1:interval=15`。参阅 [Tela 的模型匹配规则](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/src/models/relayvsr/options.cpp#L287-L325)。使用单独的测试输出名，禁止覆盖原件。
