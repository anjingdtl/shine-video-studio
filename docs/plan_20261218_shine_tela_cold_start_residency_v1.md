# Shine Video Studio ｜ Mie-Tela 冷启动与连续出镜性能优化建设方案

**V1.0 · 2026-12-18 · 本地开发及验收用**  
**基线** [anjingdtl/shine-video-studio main · 577061a](https://github.com/anjingdtl/shine-video-studio/tree/577061afa87067efa852643b6ebcaee96cd80a00) ｜ Windows · RTX 5080 16 GB · 系统内存 32 GB

> 第一轮先回答两个问题。用户点下生产到首个真实采样步骤，时间花在了哪里？同一批第 2～6 镜之间，哪些资源真的被释放、重新读取或重建？只交付有对照收益且保持原成片合同的改动。本文是建设方案，未报告本轮真机提速。

## 1. 本轮裁决与边界

1. **先量启动前的全量校验。** 现行 Windows 受管 Mie 首次拉起，在创建宿主进程前有约 **39.55 GiB** 的权重逻辑读取。优先分离它与宿主导入、原生模型加载、首步 CUDA 初始化的时间。保留完整性和进程归属保证。
2. **再查批内复用到底断在哪一层。** 三条线已有批级宿主作用域。分别记录受管宿主、Mie 子进程、原生引擎、权重、编解码器、条件编码六层。只在发生断点的层次修复。第 2 镜是生成路径切到回放路径的首次转换，单列。
3. **保持当前制作合同。** ComfyUI 仍为默认，显式 Tela 仍走已冻结协议。维持 Ref2VA INT8、24 fps、原生 Euler 20 步、现有参考与音频、精度、分辨率、随机种、提示词、剪辑和输出。严禁降步、减帧、降分辨率、换量化、删参考、取消必要回放、暗换引擎或改变 LoRA/二采/高清路线。
4. **主方案仅改编排和复用。** 先测无图变更方案。不新增环境复扫、确认、预热任务、按钮、整备状态、数据库、队列、常驻守护或第二审批链。所有性能目标、画质比对及故障注入仅用于研发验收，不参与 READY、开拍、采纳或交付裁决。
5. **保留原有产品行为。** 即使诊断工具缺失、日志损坏、没有可用缓存、候选未显著提速，原有可用能力仍按原通路工作。真实缺件、身份漂移、取消、未知外部提交和归属异常继续走原错误及对账机制。

适用范围包括七阶制片、四阶排片、MV 制片的共同 Mie 路径，以及共享基础设施的回归。HTTP 旧任务、原生 ComfyUI、RelayVSR 和 Linux/Colab 做兼容检查。日用作品、模型部署、安装与发布不在改写范围。开发遵守 [AGENTS.md](../AGENTS.md)、其 §3.1/§3.3/§7 指向的基线与[历史约定](AGENTS_HISTORY.md)，并对照[双引擎合同](SHINE_TELA_DUAL_ENGINE.md)。

## 2. 版本和证据边界

| 对象 | 已核对源码 | 本轮使用方式 |
|---|---|---|
| Shine | [577061afa87067efa852643b6ebcaee96cd80a00](https://github.com/anjingdtl/shine-video-studio/tree/577061afa87067efa852643b6ebcaee96cd80a00) | [从 931f336 到本基线](https://github.com/anjingdtl/shine-video-studio/compare/931f336334a5735ae03222be5228e8b723673656...577061afa87067efa852643b6ebcaee96cd80a00) 已前进 4 个提交，涉及跨平台、进程、绑定与执行。使用当前代码重测，旧样片只作复现参考 |
| Mie-Tela | 生产锁定 [v0.22.0 · 1785c3e](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/tree/1785c3e0811a072240afa398c9c7b55adaf55144)，审查时上游 [v0.23.1 · 4bb5513](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/tree/4bb55139c2e4449691093efeaa4352a46230d2c9) | 以锁定源码和实际部署摘要解释 A。较新版单独评估，勿替换受管目录 |
| Tela | 生产 [v0.5.23 · b834b2b](https://github.com/sfumato-ai/tela/tree/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c)，ABI 5。另核对 [v0.5.24 · 5fd228e](https://github.com/sfumato-ai/tela/tree/5fd228e9062d23fe05c63dc1409cdd8e0e5c1285) 与[后续主线 3fe81c8](https://github.com/sfumato-ai/tela/tree/3fe81c80b3816c9b7093b0194d58de0f2c18cdc5) | 保持绑定程序、DLL 和四权重。遵循 BUSL-1.1，外部绑定、离线、本地回环、只读复用，不打包 |
| TimelineDirector | [afca0c1](https://github.com/Songssx/ComfyUI-MiniMaxH3-TimelineDirector/tree/afca0c174cd84d9972947dd0ce519813eb4638c7) 的 [交接](https://github.com/Songssx/ComfyUI-MiniMaxH3-TimelineDirector/blob/afca0c174cd84d9972947dd0ce519813eb4638c7/tela_handoff.py#L410-L468) 与 [关闭](https://github.com/Songssx/ComfyUI-MiniMaxH3-TimelineDirector/blob/afca0c174cd84d9972947dd0ce519813eb4638c7/tela_handoff.py#L984-L992) | 参考其资源交接。该桥在执行范围打开和关闭资源，不能据此推断跨镜常驻。无需安装或并入生产 |

这里的“最新”以表中提交为准。开工读取远端 main 和当前检出，若前移，先对涉及符号做差异核对，在本地报告中固定实际 A 的提交、工作区差异和版本。主线有变动时不回退用户代码。A/B 衡量优化收益，无法单凭一次 A/B 将历史变慢归因于某次上游更新。

### 2.1 最新社区实现的取舍

逐文件比对生产锁定版与 Mie 上游版本。两版的 [residency.py](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/4bb55139c2e4449691093efeaa4352a46230d2c9/residency.py#L162-L208) 和 [segment_node.py](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/4bb55139c2e4449691093efeaa4352a46230d2c9/segment_node.py#L217-L276) 内容相同。新版本的 [条件编码](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/4bb55139c2e4449691093efeaa4352a46230d2c9/sampler_node.py#L161-L191) 仍调用 `load_clip`，[回放参数](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/4bb55139c2e4449691093efeaa4352a46230d2c9/refine_node.py#L166-L178) 仍把编解码预载设为 off。现有证据不足以支持“升级插件即可消除重载”。

| 社区能力 | 解决的问题 | 本轮取舍 |
|---|---|---|
| Mie Runtime Settings V2、Automatic | 调整设备与主存预算，条件满足时尝试复用 worker | 优先观察当前默认行为，M3 按压力证据单测 |
| [Spectral Speed、LiteCa](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/4bb55139c2e4449691093efeaa4352a46230d2c9/README.md#L17-L28) | 前者可调整粗采样阶段的参考规模，后者在采样步骤中复用计算 | 有采样语义变化，无法消除创建进程前的校验。保持关闭 |
| Tela 新版原生运行时 | [配置计划](https://github.com/sfumato-ai/tela/blob/3fe81c80b3816c9b7093b0194d58de0f2c18cdc5/native/src/models/h3/pipeline.cpp#L1528-L1575) 仍将预算变化列入重载条件。[CUDA Graph 选择](https://github.com/sfumato-ai/tela/blob/3fe81c80b3816c9b7093b0194d58de0f2c18cdc5/native/src/models/h3/dit_graph.cpp#L165-L174) 在块流式执行等条件下会关闭捕获 | 不把切预算、强开图捕获或更新版本作为无损预设。不把 16 GB 设备一概断言为某一执行路径 |

## 3. 调用链与重点排查

### 3.1 拍摄入口已具备批内复用条件

| 入口 | 当前实现 | 本轮核验 |
|---|---|---|
| 七阶 | [单次执行](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/worker.py#L855-L870) 的单镜上限和 [系列解析](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/comfyops/production_series.py#L1392-L1433)、[受管循环](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/worker.py#L1700-L1788) 分属不同作用域 | 记录页面动作实际进入哪一条。六次点单镜与一次点连续制作分组。若连续入口错误拆成六批，修入口到现有系列执行者的映射，不合并六个独立用户意图 |
| 四阶 | [同一 tela_ctx 内逐镜执行](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/manual4/worker.py#L1773-L1823) | 对照每镜 attempt、提交与宿主身份。后面的普通 Comfy 分支清理不能算成 Mie 每镜清理。保持 manual4 经 foundation 调用 |
| MV | [制片入口](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/mv/worker.py#L417-L428)、[受管上下文](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/mv/worker.py#L800-L807) | 核对一份时间轴由同一批次运行，音频及分段来源沿用原主权 |

受管实际顺序为 **冻结运行时与当前绑定比对 → 既有 GPU 仲裁与交接 → 构造启动规格 → 锁定文件并验证 → 创建进程 → 监听者归属和节点能力确认 → 恢复接单 → 逐镜执行 → 排空和释放**。详见 [协议与漂移](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/tela/managed_server.py#L532-L567)、[启动目录与两种规格](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/tela/managed_server.py#L622-L669)、[就绪与收尾](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/tela/managed_server.py#L790-L915)。

- `tela-mie-v1` 通过现有受管 Comfy 图宿主及白名单插件执行。`system_stats`、监听 PID/出生标识、进程组、`object_info` 和 `handoff_resume` 通过只标志宿主可接单。模型可能到首个节点执行才加载。
- `tela-http-v1` 属于另一条兼容路径。`build_tela_serve_spec` 的 `--vram-budget` 和 RelayVSR 的 `--preload-codecs off` 注释不能作为 Mie 已应用的配置或节时证据。
- 正常批末已有 `handoff_drain → free_models → terminate → 进程与端口归属核销 → 归还租约或待对账`。保留边界。批间不保活，不以显存空闲、端口可用、心跳过期或一次 HTTP 成功代替归属证明。

### 3.2 高优先级冷启动路径

[四模型规格](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/tela/binding.py#L29-L66) 合计 **42,470,585,471 字节**。

| 角色 | 当前模型 | 字节 |
|---|---|---:|
| DiT | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | 20,970,379,616 |
| 文本编码器 | `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` | 15,687,142,551 |
| 视频 VAE | `minimax_h3_video_vae_fp16.safetensors` | 5,207,808,496 |
| 音频 VAE | `minimax_h3_audio_vae_fp32.safetensors` | 605,254,808 |

1. [绑定读投影](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/tela/binding.py#L366-L393) 复用 [组件核验回执](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/comfyops/setup_summary.py#L252-L300)。路径、属性、局部采样等服务于已有整备判断，不能代替启动时持锁的全内容证明。
2. [权重解析与启动规格](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/tela/mie_runtime.py#L245-L326) 为四个角色传入 `expected_digests` 和 `pinned_files`。[初次构造 pins](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/comfyops/owned_process.py#L299-L319) 对有预期值的权重跳过初读。无预期值的其他固定文件可能先读一次。
3. [Windows 持锁复核](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/comfyops/owned_process.py#L414-L449) 按顺序用 `CreateFileW` 只允许共享读取，再以流式 SHA-256 逐文件比对，全部成功后才创建挂起进程、加入 Job 并恢复。普通新启动的四权重在这里完整读一遍。重启用的 `_expected_pins` 还有专门复核，另计。
4. [启动与超时起点](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/tela/managed_server.py#L722-L774) 已先启动心跳，默认 240 秒的就绪等待在 `launch` 返回后才起算。只统计“等待 ready”会漏掉前置校验。逻辑读取量、操作系统页缓存命中、实际物理读盘、模型构造和显存搬运分开报告。**不能将 39.55 GiB 乘以镜数，也不能据此认定磁盘是瓶颈。**

### 3.3 连续拍摄中的重复工作与真重载

[Shine 共用图](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/tela/mie_graph.py#L148-L224) 由 `MieTelaH3Models` 提供模型，30 号 `MieTelaSegmentSamplerV1` 负责采样，31/32 切存原始尾段，35/36 加载视频 VAE 并解码。当前图没有向 30 额外接 `options`。模型选择节点执行一次、权重读一次和显存常驻是三件事。

- **首镜与续镜会走不同路径。** [分段分支](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/segment_node.py#L197-L276) 和 [采样入口](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/sampler_node.py#L594-L657) 表明普通空潜变量可经 `generate_latent`。短剧 `video_only` 在支持联合回放、无独立续写模型、无指定源音频且满足其他条件时，可用静音历史前缀一次回放生成新声画。其他分支可能先生成再掩码回放。以实际分支和 `render_calls` 为准，不能把两次调用一律当作重复执行或用户选择的二采。MV 走已准备的 `input latent` 和锁定音频。
- **续镜可重新构建条件。** [encode_conditions](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/sampler_node.py#L161-L191) 会调用 `comfy.sd.load_clip`，参考媒体还可能触发 VAE 编码。`vae_cache` 在分段函数内创建。[回放实现](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/refine_node.py#L166-L201) 对回放明确覆写 `preload-codecs=off`。全局开预载不能消掉这段工作。记录本地文件访问、条件耗时和设备转移，调用计数无法证明完整重读了文本权重。
- **驻留可能被打断。** [Automatic 与一次性进程回退](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/residency.py#L327-L382) 受平台、ABI/功能、内存钩子和 CUDA 设备影响。按设备选择 worker，库路径及其修改时间、媒体工具与 PATH 参与复用。[压力释放](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/residency.py#L162-L208) 可先 park，等待上限 15 秒，仍不足或异常才可能关闭。忙时自保护避免在自己的 prepare 中逐出自己。[生命周期钩子](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/residency.py#L261-L324) 也处理显式释放。区分 park 成功、close、one-shot、进程崩溃以及正常批末释放。
- **同 PID 仍可能重配。** [引擎事件](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/latent_worker.py#L662-L697) 的 `open / updated / reused` 分别表明打开、选项改变后调用 `h3_set`、沿用选项。[Tela 配置计划](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/native/src/models/h3/pipeline.cpp#L1389-L1444) 将权重重载与分支调整、编解码器重置、保留策略重配分开。检查点、设备、显存/内存预算、spill 路径、精度和合并型 LoRA 等可能触发权重重载。`updated` 单独不能证明 DiT 重载，`reused` 也不能证明数据一直在显存。
- **缓存要看产物。** 每个启动有独立工作目录与 `TELA_HOME / TELA_CACHE / TELA_SPILL_DIR`。[上游量化与溢出选项](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/docs/cli.md#L1116-L1136)、[缓存说明](https://github.com/sfumato-ai/tela/blob/b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c/docs/cli.md#L1165-L1169) 中若干转换才有特定磁盘缓存。现用预制 INT8 和 NVFP4 AWQ 未必产生可跨批命中的转换产物。先举证生成与下次命中，当前保持隔离。spill、临时请求、提示词、音频、参考、端口和密钥均不得跨批共享。

### 3.4 用观测决定修正位置

| 可复现的现象 | 进一步证据 | 最小处理 |
|---|---|---|
| 点击很久后才出现宿主 PID | launch 前后、四项摘要耗时、物理读盘、CPU 单核、页错误 | 先试 M1。若耗时在租约等待或宿主导入，分别查前任务释放、实际加载的插件与依赖 |
| 单次连续制作拿到多个 startup_id | 批次边界、目的、提交尝试、退出、取消与交接原因 | M2 只修误拆或过早退出。不改变合法停机、用户单镜和恢复边界 |
| 同宿主但 worker PID 变化 | 一次性回退原因、worker key 差异、压力/关闭事件与每镜 VAE 时间线 | 修可归因的不必要参数漂移或错误清理。真实显存压力按 M3 另测 |
| 同 worker 出现 updated | 对照实际选项差分、原生加载事件或文件读量与时间 | 必要的生成→回放切换保留。确有同一组静态参数反复变化才收敛 |
| DiT 稳定但每次回放前长停顿 | 条件阶段、文本编码器与参考 VAE 分进程读取、GPU 搬运和分页 | 定量报告上游成本，查宿主交接抖动。没有安全复用接口时保持现状，不删除条件或跨镜重用编码 |
| 模型段稳定，镜间空白很长 | 末帧后解码、归档、尾段核验、下一镜领取、图查询、提交时间 | 只处理占比明确的重复查询或等待。保留真实尾段落盘及依赖顺序 |
| 成片耗时主要由稳定的 20 步采样构成 | 比较步时、分辨率、原始帧数和有效帧数 | 如实给出当前可优化时间上限。终止无收益试验，不牺牲画质追数值 |

## 4. 按三原则落实职责

| 事项 | 一套事实 | 一个裁决 | 一个执行者 |
|---|---|---|---|
| 整备与运行身份 | 原有基础配置、验证回执与绑定，计划保存冻结身份 | 原有能力结论，启动复用 `frozen_h3_runtime / h3_runtime_drift` | 既有安装器负责整备。执行端只消费，不另扫描、下载或更换部署 |
| 拍摄内容 | 既有分镜确认、实际前镜、素材、提示词与冻结计划 | 原有模式裁决与 `PinnedContinuationWindow.resolve` | 各原流水线只调其既有执行入口，共用 Mie 编译与 `ComfyH3Executor` |
| GPU 与进程 | 现有租约、启动记录、进程组、PID 及出生标识、提交回执 | 现有资源仲裁和实例归属核验 | `managed_server` 经 `OwnedProcessGroup` 启停，Mie 自己管理其 worker。禁止 Shine 再起 worker 池 |
| 性能数据 | 从原任务、进程和调用事件提取的只读时间线 | 仅离线做 A/B 归因，不参与业务判断 | 原调用点输出最小计时，验收侧离线汇总，失败不影响业务 |

沿用服务层的原事务边界，外部 I/O、哈希、GPU 等待、HTTP 和进程等待均不得占住 SQLite 写事务。取消、幂等、提交意图和提交后回执顺序不变。外部状态不明先对账，禁止因测速超时或收不到日志而重投。

## 5. 施工顺序

### M0 ｜ 原样 A 与可观测性

先留未改代码的 A0，走第 6 节完整真实六镜。优先用已有宿主日志、系统跟踪与离线采集。若需新增计时，在职责所在函数加轻量、失败可忽略的结构日志，同时跑相同观测条件的 A 和 B。用短对照证实计时不会改变图、任务身份和主要耗时。不得为取得时间戳修改部署的 Mie 或 Tela，不在生产热路径逐步同步 CUDA、重哈希文件或串行抓取大对象。

| 阶段 | 最少记录的边界 | 要回答的问题 |
|---|---|---|
| 用户及排队 | 页面发起、后端接受、领取、申请及获得租约、完成先前资源交接 | 等待来自操作、队列还是计算 |
| 启动 | 就绪信息解析、规格构造、launch 入口、各类 pin 初读/持锁复核、进程创建与恢复、首次应答、身份确认、resume 完成 | 创建前耗时是否被日志漏掉 |
| 每镜 | 领取/依赖已满足、输入准备、图信息查询、提交和确认、条件编码、原生打开/更新、第一真实步、末步、解码、视频及尾段归档、下一镜可领取 | 区别图执行、计算、空档与提交开销 |
| 批末 | 最后一镜可用、成片可用、drain、释放请求、进程组退出、端口核销、租约归还或对账 | 提速是否转移了等待或留下进程 |

- 用单调时钟算同进程区间。跨进程记录 UTC 对时锚点、事件来源和精度，以本地观察者的一对时间测端到端。标明实际步开始、首步完成、首个进度事件三种口径。[_emit_tela_summary](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/backend.py#L696-L733) 可能在运行结束后重放日志，打印时刻不可倒推原始开始时刻。拿不到真值时写 `N/A`，首个进度只能作同口径代理。
- 最小离线事件包含 `run_id, arm, pair, batch, shot, attempt, startup_id, host_pid/birth, worker_pid/birth, stage, start, elapsed_ms, role, bytes, outcome, evidence_source`。可关联原有外部任务 ID、引擎事件、调用次数和归一化选项差异。缺失不填零。报告不收集密钥、完整 PATH、用户提示词、素材正文或私有绝对路径。
- 使用现有系统工具约每秒采集 GPU 显存与利用率、系统可用内存及提交量、宿主和子进程工作集与私有字节、硬缺页、磁盘吞吐及队列、spill 读写和峰值。Windows 可用性能监视器及已有的 WPR/WPA 文件 I/O 跟踪短时补证。区分文件映射、CPU 读、物理读、显存分配、主机到设备传输。不得把全机峰值归到单个 PID。
- 输出本地分段耗时、延迟最大项、证据强度及可证伪条件。按关键路径上的非重叠时间排序。没有观测到的部分保留“未归因”，不按总差值猜测某层加载时间。

### M1 ｜ 压缩创建宿主前的等待，保持校验强度

先在测试根用现有只读模型做与现行读取粒度一致的串行/双路流式 SHA-256 微基准。只在 A0 之后运行，单列 OS 缓存和读取顺序，避免把刚读热的文件当作冷启动。保留每文件结果及墙钟总时间。若已受磁盘带宽、内存压力或安全扫描限制且无收益，跳过并行改造。

**M1a 复用可信预期摘要。** 统计非模型 pins 中确有重复完整读且耗时显著的项。`tela/mie_runtime.py::native_mie_launch_spec` 只为能追溯到已冻结的程序、DLL、受管归档成员摘要或刚由本次代码生成的确定字节提供对应预期值。保留其前置身份和来源检查，最终持锁全量复核不动。没有可信预期值的项用原流程。四权重今天已走这一传参，不能把此项算成再省一遍四模型读取。若原先已有进程内命中，按实测净收益取舍。

**M1b 试验同一执行者内的双路读取。** 仅当四项读占比高且微基准获益时，在 `managed_server.py` 的 Windows Mie 调用显式指定来自现有四角色映射的可并行文件集合，默认无集合。`comfyops/owned_process.py::OwnedProcessGroup.launch` 继续独占句柄和创建权限，不从文件名、后缀、大小或所有 `expected_digests` 猜模型。

1. 限 Windows Mie 普通新建，保持路径解析、去重、集合包含关系、既有错误码及锁定顺序。仅将指定模型的持锁摘要延后到其句柄全部取得后。其他调用者、POSIX、恢复重启 `_expected_pins` 的复核次数与路径不变。
2. 最多两个有界读取线程，每个文件按原顺序流式算一个完整 SHA-256，内存与文件大小无关。一个大文件配一个较小任务或按实测顺序排队。不得切分再拼摘要、整文件读入内存、启用永久线程池或并行加载模型。总读取量理论上不变。
3. 在同一个启动调用内汇合，按原文件顺序判错。全部成功才允许 `CreateProcessW`。任一打开、读取、摘要、取消或进程创建异常都沿现有清理路径退出，等待已运行读取结束，再释放已取得的句柄与 Job。保持心跳和现有取消检查点，不得让取消过的任务继续提交。按原生命周期持锁，不能验证完提前放锁。
4. 使用小型合成测试文件（需模拟大尺寸时沿用 `tests.conftest.make_sparse_file`）重现中段篡改且长度/mtime 不变、文件缺失、被占用、替换竞争、部分失败、关闭时仍有读线程及重启漂移。检查无未授权进程启动、无句柄泄漏、无脏租约。禁止改真实模型做故障注入。
5. A/B 既看校验耗时也看**到首步和六镜交付**。若双读导致模型页被挤出、系统换页、取消变慢或延后到首镜重新读盘，撤回该项。不得改用信任文件大小、mtime、首尾采样、旧回执、永久成功标记或等待超时放行。

### M2 ｜ 在现有批内消除可证明的重复工作

- **生命周期。** 以 `production_series` 调用的 `worker._run_managed_tela_loop`、四阶 `tela_ctx`、MV `_run_with_client` 各自现有批范围为准。只在确有误拆时修复外层作用域。已保持同一宿主就不改。保留跨计划、切引擎、独立重试、取消和恢复的新身份，保持单 GPU 顺序执行，禁止并行预生成后镜。
- **身份稳定。** 复用本批已解析的 DLL、设备和工具路径，检查 PATH 拼接、临时目录及预算有无无意义漂移。只固定经证明等价的静态量。每镜真实输入、前镜来源、seed、音频、画布、提示和生成/回放选项按原逻辑变化。不得吞掉真实身份漂移、强制进程驻留、拦截压力回收或手改插件。
- **静态图信息。** 启动检查已经取过 `object_info`，[执行器入口](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/foundation/h3.py#L882-L899) 在未提供时可能再取。只有请求次数和耗时确有影响才在同一已验证 `ManagedTelaInstance` 生命周期复用所需静态节点及输入定义，保留 [校验所用字段和类型](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/comfy/workflow.py#L101-L157)。复用既有 `object_info=` 参数，四阶经 foundation 传递。按启动身份、PID/出生标识和配置绑定，不依赖端口号。缺失或不适用仍走原查询。发现归属丢失按原错误处理。不得缓存动态文件列表、任务状态、额度、素材或校验结论，不改全局 Comfy 客户端行为。
- **边界。** 若确认主要是回放的 `load_clip`、参考 VAE 或原生权重在 32 GB 主存和 16 GB 显存间换入换出，保留证据。Shine 不复制上游模型管理，不跨镜保留张量强引用，不靠猴子补丁替换节点。转入有条件的 M3，或交付可复现的上游问题说明。

### M3 ｜ 有证据才试的社区节点和内存策略

**本期默认不改执行图。** 若已排除宿主重复启动，且事件显示持续 park→close、one-shot 或严重硬缺页，先确定钩子、ABI、CUDA 和受管加载环境。只有压力原因才试预算。[MieTelaRuntimeSettingsV2](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/sampler_v2.py#L138-L173) 是已有运行设置节点。Automatic 已是候选基准，显式重写相同默认值没有可推定的提速。

| 独立试验 | 固定条件 | 观察和退出 |
|---|---|---|
| V | 保持 RAM auto、预载 default，只试 VRAM 14 GB，仍有回收压力才另试 12 GB | 统计关闭次数、步时、spill、空闲显存。更多块流式传输可能降低速度 |
| R | 保持 VRAM auto，只试 RAM 24 GB，系统持续分页才另试 20 GB | 看系统提交量与硬缺页，若仅把开销移到溢写盘则退出 |
| P | 仅当首镜编解码预载占比高时，单测 default 与 off | 同看首步及首镜完成，续镜 replay 已 off。禁止全局强制 on |

表中数值是这台机器的探索点，不是配置建议或准入阈值。按当前节点单位传值，逐臂核对实际生效值。每次试验只改变一个变量，其他选项、注意力、精度与 VAE 保持不变。禁止镜间自动调预算。先用同宿主独立首镜加一次续写做筛选，候选再走完整六镜。避免将几个变量组合后直接宣称因果。

若必须改图试验，限隔离开发数据，按 [动态输入定义](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/sampler_v2.py#L58-L92) 和本机实际 schema 编译设置节点，接入 `30.inputs.options`，检查提交图和 worker 生效参数。**不得在冻结后偷偷注入配置。** 即使是可选设置，生产化前也必须覆盖以下同一条身份链。

1. [冻结描述](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/tela/binding.py#L774-L822) 与 [漂移比较](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/tela/binding.py#L859-L881) 保持兼容。原计划没有选项时生成原图、原配方和原摘要。新增选项只随新测试计划明确冻结，必要时分配新配方版本，无全局缺省注入。
2. 七阶 [make_render_request](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/services.py#L3015-L3051)、四阶 [冻结配方](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/manual4/production/service.py#L1360-L1380)、MV [冻结 Tela 配方](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/mv/service.py#L2953-L2970) 都经同一编译器。[重编译比对](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/foundation/h3.py#L934-L989)、[MV 运行核对](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/mv/driver.py#L424-L473) 继续逐项比对。任何身份不一致都不得跳过确认或改写原任务。
3. 若为此需要新增产品选择、门禁或会破坏旧冻结回放，本轮仅报告试验，不发布该项。Mie v0.23.1 与 Tela v0.5.24 或更高版本属于独立升级验证，分开验证插件、ABI、程序、依赖、声画和回退，不混入性能 B。暂不接入 LiteCa、Spark、频域近似、步缓存、量化转换、PDD8、跨批热池或第二执行桥。

## 6. RTX 5080 16 GB / 32 GB 六镜 A/B 穿测

### 6.1 唯一场景与冻结输入

使用 Windows、本机实际 Chrome、隔离工作台、真实受管 Mie。主对照为**四阶一键连续六镜**。优先复用仍获授权且留在隔离验收区的“晨光六镜”输入，禁止从日常库取作品。若原夹具已清理，在隔离区用获准合成素材重建同规格测试片，注明为新样本。两臂共用只读输入清单，绝不共用生成的候选、前镜尾段、任务 ID 或输出目录。

- 固定中性光、静态灰墙、同一机位与焦距、同一人物与场景参考，灰墙需有无遮挡区域，人物同侧脸颊可追踪。首镜多一张普通开场图，保持普通参考。S2～S6 由已确认分镜关系预填“钉住续写”，不逐镜人工补开关。若新建夹具，可按静立、抬眼、轻微侧头、微笑、回正、平静停留安排小幅连续动作，不切场。
- 每镜冻结实际 H3 编译结果、参考摘要和顺序、音频、负向设置（若有）、机位、计划时长、种子和裁剪。画布 672×384，24 fps，Ref2VA INT8、Euler 20、scheduler default、denoise 1.0、视频/音频 shift 12/3，不启额外 LoRA、二采、VSR、自动调色或补帧。以现有时长对齐器产生帧数，禁止为测试修改产品常量。
- A 为当前基线，B 为候选。M1/M2 同镜图和配方摘要应等价，动态路径及任务身份单列。M3 仅允许预先声明的配置差异。导出实际提交图的脱敏差分，不能把两组不同的前镜内容强制改成相同输入。

| 镜次 | seed | 历史来源 | 原始帧 | 剪掉 | 交付帧 | 主要观察 |
|---|---:|---|---:|---:|---:|---|
| S1 | 77 | 独立 | 124 | 0 | 124 | 冷启动、第一次生成与尾段保存 |
| S2 | 78 | 本组 S1 | 175 | 39 | 136 | 第一次切换到回放、条件编码及重配 |
| S3 | 79 | 本组 S2 | 175 | 39 | 136 | 同模式是否仍反复重载 |
| S4 | 80 | 本组 S3 | 175 | 39 | 136 | 内存、分页、park 与解码 |
| S5 | 81 | 本组 S4 | 175 | 39 | 136 | 重复读、溢写及灰墙变化 |
| S6 | 82 | 本组 S5 | 175 | 39 | 136 | 累积漂移、归档、成片与清退 |
| 合计 | | 5 个接缝 | 999 | 195 | 804 | 名义时长 33.5 秒 |

如本机原素材、帧率或对齐结果不同，记录差异，重做两臂完全匹配的新对照，不能把别的样本写成历史复现。测连续制片时从前端发起并观察真实执行、落库、合成及整片播放。不能拿六次单镜调用、离线跑图或已有成片替代。

### 6.2 运行顺序与隔离

1. **留基线。** 记录 GPU/驱动、Windows、Python、Torch/CUDA、Comfy、Mie、Tela、ABI、实际存储介质及权重所在卷、可用内存、页面文件、后台负载和电源模式。记录日常入口状态。测试时不另起高负载作业，避开已有用户工作，不能强停其他应用。A0 在任何微基准、大文件散列或候选预热之前运行。
2. **区分冷暖。** 主口径为进程冷启动。每臂开始前确认上轮测试宿主和子进程由原机制释放、无前批渲染租约占用。系统页缓存可热，照实记录。自然开机后首次运行另分层，样本不足标未测。禁止强制重启、清系统页缓存、改驱动或关掉系统安全措施。栈启动、首次整备和用户点击生产分别计时。
3. **筛选。** 用一致的隔离输入逐项试 M1a、M1b、M2 等。单项只跑对应专项和必要的短对照。优先保留关键路径实测收益项。若组合多个有效项，再测合并后的 B，保留单项记录，收益不能直接相加。
4. **正式穿测。** 至少给出一对 A→B，各自完整六镜，共 12 次真实出镜。有条件按 B→A 再做反序复测，即 ABBA 共 24 镜。若目标是量化首镜收益，争取至少 3 对独立进程冷启，补做的单首镜只纳入首镜统计。A0 只有在采集、输入和环境相同时才计入配对。每一整组才是一个实验单位，五次接续是有关联的观测。
5. **反序实现。** 同一 main 既有检出中通过测试侧可逆注入或只撤销/恢复本轮自有的候选差异做配对，每次切换后按原机制重启隔离栈并确认实际加载版本。不得为复测另建源码副本、改生产默认值、回滚他人文件或从另一个分支混跑。若不能安全反序，报告实际顺序与页缓存偏差，结论按探索性记录。
6. **失败不消失。** 单独记录 OOM、取消、未知提交、自动重试、退回一次性进程、异常终止与重启。保留该次等待、资源回收和归档成本。成功样本和含失败总成本分开。非本轮任务抢占、环境改变、误用引擎等不可比情况写原因，处理后重跑同一对。

### 6.3 计时与收益判定

令 `t0` 为点击生产，`r` 为宿主 resume 完成，`bᵢ` 为第 i 镜实际领取，`sᵢ/eᵢ` 为首次实际采样开始和最后一次采样完成，`fᵢ` 为该镜媒体及要求保存的尾段已归档，`d` 为目标成片可用，`z` 为受管资源归还。若另需点击合成，单列点击间的人工等待，分别给出生产、合成及总墙钟。

| 指标 | 计算或口径 |
|---|---|
| 首镜等待 | `s₁ − t0`，并列 `r − t0`、`s₁ − r`、首步结束及 `f₁ − t0`。将租约等待、启动规格、全量读与进程启动分别列出 |
| 镜间等待 | `sᵢ − fᵢ₋₁`，拆出领取前空档和领取后准备。若事件重叠，保留实际时间线并标注，不能重复加总 |
| 单镜及非采样 | `fᵢ − bᵢ`，减去该区间内真实采样区间的并集得到镜内非采样时间。多调用时逐次记入，无法采齐则只报可观测分段 |
| 连续吞吐 | S2 单列，列出 S2～S6 各值、中位数、最大值与 S3～S6 稳态中位数。S1 帧数不同，禁止拿 S1 和 S2 的时差当成加载时间 |
| 用户结果 | 六镜生产 `f₆ − t0`、交付 `d − t0`、释放 `z − t0`、全部结束 `max(d,z) − t0`，同时报每交付秒墙钟成本 |
| 复用与资源 | 每批宿主数、worker 数、open/updated/reused、park/close、one-shot、已证实权重重载数、每角色逻辑/物理读、峰值显存、系统提交峰值、最低可用内存、硬缺页和 spill |
| 配对结果 | 每对节省秒数 `A − B`，相对改善 `(A − B) / A × 100%`，仅对 A 大于零的同口径数据计算。列原值、配对中位数与范围，小样本不报伪精确 P95 |

**建议研发目标**为首镜等待减少 20%、后五镜可归因的重复准备时间减少 30%，同时六镜交付和清退不恶化。两项目标独立，供选优排序，不是承诺、硬阈值或产品门禁。结合 A/A 波动判读秒数。若 A 已无重复重载，报告实际占比及能省的上限，不为达标制造预热。若首步提前但整体更慢、显存或分页失控、恢复变差、画质差异无法解释，撤销对应改动。

### 6.4 钉住、画质与音频同验

- **五个接缝逐个验。** [唯一窗口裁决](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/comfy/latent_tail.py#L55-L84) 维持 `shine.h3.pinned-continuation.v1`。每臂逐一核对前镜真实项目、修订、尝试、媒体与尾段摘要、帧率、工作流。对照上镜保存的 F32 视频尾 12 行与下镜**实际采样输入**前 12 行，在相同 dtype、布局与形状下逐字节核对。历史 mask=0，新行 mask=1。只有文件存在、图上连线、两帧目视相似均不足以证明输入一致。拿不到张量证据就记未验证，另做相同输入的隔离诊断复跑，避免重型采集污染计时。
- **裁剪与语义。** 本夹具每处只剪 39 帧，共 804 帧。原始/成片分别计数，核对无双剪、跳帧或重复音轨，不改已锁剪辑。显式硬切独立，显式起始参考走原 `lock_first_frame` 意图，不得伪装成前镜潜变量。原尾段缺失时维持既有具名处置。
- **画质。** 优先对照原始帧、解码后逐帧差分及可用的同镜潜变量摘要，不能以封装文件 SHA 不同直接定性。按实际色彩元数据统一解码到全幅 RGB，按传递函数线性化，计算 D65 CIE L*。同一灰墙区域、经配准的同侧脸颊、全画面分开统计。对每缝用上一镜末 12 帧与下一镜去重后第 1 帧、第 1～12 帧、第 13～24 帧分别做差，再看 S1 开头与 S6 结尾的累计差。检查色偏、饱和度、局部曝光归一后的高频细节及运动拖影。遮挡或配准不可靠标无效，高频指标只作纹理代理。
- **判断。** 两臂各自检查全部接缝，比较同缝 B 相对 A 的新增变化。结果不一致时做同设置 A/A 重复，必要时用同一固定前缀另作单镜诊断，不能计入主对照。随机隐藏组别回看原速全片和接缝慢放，记录人物一致、肤质、暗跳、构图、动作及音画同步。未能排除新增劣化就保留原实现，不以提亮、锐化、调色或改变生成参数掩盖差异。技术通过与艺术签收分开。
- **跨线复核。** 七阶同场两镜验证真实尾段、系列复用及去重，同既有夹具时核 311 帧。四阶再验一次独立起始图和明确硬切。MV 走 `VAEEncodeAudio / MieTelaPrepareContinuation / original_audio` 的两段锁音，原 7 秒夹具应为 168 帧，44.1 kHz 双声道每声道 308,700 样本，与原母带同格式解码 PCM 逐样本比较。短剧听审新对白、环境声和接缝，不把 MV 的 PCM 结果外推给短剧。原生 ComfyUI 做原入口与必要真实烟测，不能替代 Mie 的 A/B。

## 7. 本地执行、专项与回归

### 7.1 开工及数据隔离

1. 在现有仓库根读 `AGENTS.md`、`AGENTS.local.md`（如有）及相关索引，按 §3.1、§3.3、§7 补读。方案分支仅用 `git show` 阅读。检查 `git status --short --branch`、远端 URL、实际 main 及与 origin/main 的差异。仅在干净可快进时同步，保护现有改动。只在现有 main 开发，不切方案分支、不合入文档提交、不另建工作树或源码副本。
2. 依 §5.3 留存启动配置、入口、端口、进程归属和本机原始 `.env` 字节/摘要或不存在事实。绝不将密钥、环境文件和个人数据写进报告。只通过原配置解析与允许的状态接口核对日常入口，不以日常数据库做测试样本。
3. 由本机约定解析固定测试根与解释器。轮次使用 `YYYYMMDD-tela-ab` 一类 ASCII 名称。`manual\<轮次>` 放专项临时文件，`acceptance\<轮次>\data` 为隔离数据，`evidence` 为同级留证目录。A/B 各用独立测试项目，区分组别、次序和文件，隔离目录重用时不能继承已完成任务。权重从已登记模型库只读使用，插件由既有整备流程部署。无源码、模型、依赖或日用数据库副本。
4. **隔离先于 import。** 独立 Python 诊断、生成器或导入 `shine.main` 的脚本在各自子进程先设 `SHINE_TEST_ROOT`、隔离 `SHINE_DATA_DIR` 与 `SHINE_RUNTIME_ENV_PATH`。启动器用单独的干净 PowerShell 进程，传 `-DataDir`，不要先在该进程覆盖日常默认目录，防止默认端口保留判断失效。不要设置系统级变量。

以下命令在仓库根运行。`$TestRoot` 为本机已有固定测试根，`$Round` 为本轮名称，`$Python` 为本仓配置的 Python。先解析这些变量，遇到外置环境沿用现有配置。示例分两段执行，停机命令在验收实际完成后执行。

```powershell
$Run = Join-Path $TestRoot "acceptance\$Round"
$Data = Join-Path $Run "data"
$Evidence = Join-Path $Run "evidence"
$env:SHINE_TEST_ROOT = $TestRoot
$env:SHINE_RUNTIME_ENV_PATH = Join-Path $Data ".env"
New-Item -ItemType Directory -Force -Path $Data, $Evidence | Out-Null
.\scripts\start_shine.ps1 -DataDir $Data -Provider comfyui -AutoPorts
```

核对启动回执、实际 SQLite、端口及 Worker 与隔离目录一致。`-Provider` 是启动器的宿主选择，不能传 `tela`。在界面通过原基础配置复用已登记环境，在作品的七阶⑤、四阶③、MV③明确选择 Tela，核实冻结身份及真实图。禁止依赖 mock、私改数据库、绕过前端选择或只看引擎下拉框。先执行 M0，再按证据选择后续任务。

### 7.2 定向测试和故障注入

下列文件均相对 `backend/tests/`，按实际改动追加覆盖。阶段内只跑相应专项，合拢后跑一次完整回归。

| 阶段 | 复用的专项模块 | 需新增或补足的断言 |
|---|---|---|
| M0 | `test_tela_integration.py`、`test_tela_mie_contract.py` | 开关观测不改变提交数、摘要、错误和释放。丢日志、异常字符、重复事件和多次调用不误算 |
| M1 | `test_owned_process_group.py`、`test_weight_verification_receipts.py`、`test_managed_startup.py`、`test_linux_colab_support.py` | Windows 普通启动每模型一次持锁全读，可信值与路径配对，任一错误无启动，双读上限、重启复核、非 Mie 与 POSIX 不受影响 |
| M2 | `test_managed_series.py`、`test_production_series.py`、`test_managed_process_release.py`、`test_gpu_release_confirmation.py`、`test_comfy_recovery.py` | 六镜一次作用域、相同端口不同实例不会误复用，静态图定义缺失走原查询，批末清退，异常/取消/失联/未知提交不重投 |
| 三线合同 | `test_latent_hold_continuity.py`、`manual4/test_isolation_static.py`、`manual4/test_p4_production.py`、`test_mv_latent_hold_continuity.py`、`test_mv_master_authority.py` | 独立/钉住/显式硬切/指定起始画面、真实尾段来源及缺失处理、MV 原母带、旧图金样和冻结漂移 |
| M3 或共享生命周期 | `test_mv_closeout_p103_gpu_wait.py`、`test_mv_closeout_p205_lifecycle.py`，再跑 Tela、三线和交接相关专项 | 默认缺省图完全不变、新计划显式参数与旧计划隔离、运行时差异仍可检出，预算不得跨镜漂移 |

覆盖启动前取消、采样中取消、两镜之间取消、宿主崩溃、worker 关闭、租约交接、监听者与 Job 不符、提交已发但回执丢失、服务重启恢复。优先用可控测试替身做故障注入，再在隔离栈验证真实两镜之间取消、释放及后续新批。不得在性能样本中混入故障，不得结束非本轮进程。验收后既无重复提交也无未解释孤儿进程，未决对账如实保留。

定向示例在独立测试进程运行。按仓库 §5.4 设置本轮 pytest 环境及环回免代理，不覆盖原有代理例外。测试根和 `--basetemp` 上级先建好，仅复用本轮临时目录。

```powershell
$Manual = Join-Path $TestRoot "manual\$Round"
New-Item -ItemType Directory -Force -Path $Manual | Out-Null
$env:SHINE_TEST_ROOT = $TestRoot
$env:NO_PROXY = (@($env:NO_PROXY, "localhost", "127.0.0.1", "::1") -join ",").Trim(",")
$Cases = @("backend/tests/test_tela_integration.py", "backend/tests/test_tela_mie_contract.py")
& $Python -m pytest -c backend/pyproject.toml @Cases -q -p no:cacheprovider "--basetemp=$Manual\bt" *> "$Manual\m0.log"
if ($LASTEXITCODE -ne 0) { throw "M0 pytest failed. Inspect m0.log." }
```

**共享模块的校准成本。** 先核对 [审片客户端指纹清单](https://github.com/anjingdtl/shine-video-studio/blob/577061afa87067efa852643b6ebcaee96cd80a00/backend/shine/quality/client_identity.py#L8-L36)。`comfyops/owned_process.py`、`worker.py`、`comfy/client.py`、交接模块等也在其中。改动命中时按仓库现有要求重做真实 VLM 正负校准、发布新的校准 revision，并重新冻结隔离制片计划。不能沿用旧证据、删指纹项或改写旧作品。缺条件写“未校准”，不得将 VLM 或测速改成新生产门票。保持两臂审片策略一致，录入因重校准产生的身份差异，审片耗时另外列出。

合拢后执行 `.\run_backend_shards.ps1 -WorkRoot $TestRoot`，核对 8 个退出码为 0、各日志无 FAILED/ERROR，留归档目录名。禁止用串行全量或选跑替代。按仓库口径完成后端 Ruff、契约生成器 `--check`、Alembic 检查和 frontend 的 `npx vitest run --no-file-parallelism`、`npx tsc --noEmit`、`npm run build`。不为过测修改锁文件或跳过失败项。系统相关测试如只能在另一平台运行，单列未运行及原因，不冒称跨平台真机验证。

### 7.3 收尾和回退

```powershell
& $Python .\scripts\stop_shine.py --data-dir $Data
if ($LASTEXITCODE -ne 0) { throw "Inspect ownership and stop result before cleanup." }
& $Python .\scripts\clean_test_workspace.py --work-root $TestRoot
```

- 在成功、失败和中断路径都按 §5.3、§6.3～6.5 收尾。核对隔离栈退出、端口无监听、本轮租约释放和 GPU 进程归属。清理命令默认仅演练，核对清单与证据、真实权重、链接、其他轮次和当前占用后，仅处理本轮可丢弃内容。范围不清不执行广域删除。记录实际清理量和保留量。
- 恢复本轮造成的配置变化并核对原始字节，遇到同时期用户变更禁止盲目覆盖。按原入口复验日常配置、作品与工作栈归属，尊重用户指定停机状态。恢复无法证明时报告具体阻塞。
- 回退以独立改动为单位。M1 恢复原串行持锁路径，M2 移除无效复用并回到原实例作用域，M3 仅停止该实验并保留原冻结解释，不改写已生成候选。保留有用的低开销观测及测试，移除临时诊断和无收益分支。禁止对整个工作区做 reset、clean 或覆盖未提交改动。
- 只允许脱敏验收 Markdown 进入 `docs/`。原片、张量、原始跟踪、日志、截图、输入清单、密钥和机器配置均不提交。既有校准和版本发布按仓库相应职责处理。方案分支仅承载本文，本地实现的远端写入、PR、打包与发布须有相应授权。

## 8. 本地交付模板

在 `docs/acceptance_<日期>_tela_cold_start_residency.md` 汇总本轮，给出可追溯的本机证据相对位置。下面是最低信息量，可在同一报告内按组展开。未测留 `N/A` 并说明原因。

| 项目 | A | B | 配对差值与判断 |
|---|---|---|---|
| 提交、改动、插件/程序/ABI、硬件、顺序、页缓存情况 | | | |
| 点击→拿租约、规格构造、四权重持锁复核、宿主 ready | | | |
| 点击→首个实际采样步骤、首镜可用 | | | |
| S2 转换、S3～S6 稳态、S2～S6 总非采样 | | | |
| 六镜可用、成片可用、清退、最终墙钟 | | | |
| 宿主、worker、engine 事件、确认重载、回退 | | | |
| 各角色读取、显存、主存、硬缺页、溢写与失败成本 | | | |
| 五处真实尾段、mask、帧数、亮度、肤质、盲看及音频 | | | |
| 七阶、四阶、MV、原生 ComfyUI、恢复、校准与回归 | | | |

附每臂 S1～S6 分镜明细、五个接缝明细、每个异常的证据与处理、专项/八分片结果、清理与交还记录。最终逐项回答**确认的瓶颈、排除的推断、节省的秒数、是否引入画质或行为变化、保留和撤销了哪些改动、哪些仍未验证**。如果没有可安全交付的提速项，交付真实基线、定位证据和最小可复现场景即可，不用改变产品来凑成果。
