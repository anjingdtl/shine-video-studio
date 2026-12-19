# Shine 四阶 ComfyUI 自动首帧修复与 Tela 性能核查

日期：2026-12-19，北京时间。此文区分本机实测、公开一手证据、待验证方案。不将某个核心的加速换算成整片优势。

## 一、四阶修复：真实用户入口通过

**结论：空场景在自动模式只绑定一张已采用场景普通参考时，不用再手点首帧；按原决策拍得出。** 合法 I2VA 没有取消，硬切没有变成接续。显式首帧绑定仍优先，没有按上传顺序猜图或加新弹窗。

- 基线：本机 main 从 022a8237cfce419c83dcad61ffaf5b554441a3dd 开工。原失败批次 107ecd97… 第三镜已将已采用场景冻结为自动选定的 first_frame_asset_id，前台可拍；原 Worker 只认作者手工标注的 frame_roles，实际渲染提交前报 FL2VA_FRAME_SLOT_MISSING。
- 实现：只在四阶 Worker 既有 I2VA/F2FLVA 首帧入口读取与实际模式一致、来源是 auto 的冻结选择；显式标注、资产完整性验证和原错误边界不改。没有新增路由裁决、门禁或队列。源文件 backend/shine/manual4/worker.py +11 行；专项文件 backend/tests/test_fl2va_f3_pipelines.py 覆盖普通场景与显式另一张图。兼容代码不在审片指纹所列源码，未借用或变更 VLM 校准结论。
- Chrome 隔离项目单次真实 RTX 5080 批次 bf61a3be-0b5d-4977-bb85-2a504643b2e3；排片冻结 SHA af845d6293d31875…。输入原三镜剧本与本次两张正式上传、采用的合成夹具。672×384、24fps、seed77，无二采/2X，前两镜 Ref2VA/PDD8，第三镜原 FL2VA/Turbo 8 步。本批是行为修复对照，不是 Tela 速度用例。

| 镜 | 模式与实际提供给 Comfy 的东西 | 结果 |
| --- | --- | --- |
| 1 | 正式 UI 明确指定人物首帧，实际 AddGuide frame_idx=0；上传原图、暂存图 SHA 一致 | PASS，124 原始帧 |
| 2 | 原生钉住续写，实际读取上一镜物理 tail SHA b8181734…，保留掩膜前 12 行、裁剪 39 帧 | PASS，175 原始帧 |
| 3 | 显式硬切、只用普通场景参考，自动 I2VA；实际 first_frame 等于冻结版本 1a575470…、内容 SHA b6155dd3…；无 tail、无伪下一镜首帧 | PASS，124 原始帧 |

官方 ④ 无损交付 v1 d381614d…，384帧/15.999s，H.264＋48kHz 双声道 FLAC，完整技术解码、Chrome 不静音全播结束。MKV SHA-256 e2ca284d9a1b41fd3a86a635cd8b4f6edb7d5b2a983d9a0a965415cb157e8f06。另备约 13.04 MB 可看片的 MP4，视频复制、仅音轨转 AAC，非对照计时与感官艺术盖章。先以原版本同错路径复现失败，修后含七阶、原生续写、MV、Mie 跨模块定向测试 67/67。证据定位是此轮隔离目录下 evidence/Comfy 的 verified-real-delivery.json、browser-delivery.json 与三条真实图摘要，及 evidence 中 targeted-red-exact.log、targeted-green.log。

## 二、Tela：什么确实有速度证据，什么不符合本机产线

**未找到公开、可复查的资料同时满足 Windows RTX 5080 16GiB＋32GB，Shine 官方入口，完全相同 INT8 Ref2VA / Qwen / VAE 权重、672×384/24fps、原生 Euler 20步、原 latent 钉住五次和同音频、同画质，并证明比原生 ComfyUI 端到端更快。** 这不等同 Tela 永远慢。上一轮本机 A2/B 的 784.038/832.870秒两组都为 Mie-Tela 的制作计时，不能充当 Comfy/Tela A/B；更早的两条独立片样也不足以回答六镜真续写。现有 ComfyUI 保持默认、仍可选 Tela 走已通过的接续。

| 一手证据 | 可主张的结果 | 为什么不能搬作本机制作结论 |
| --- | --- | --- |
| [Tela 官方视频对照](https://github.com/sfumato-ai/tela#:~:text=Across%205%20warm%20Dense%20runs) | RTX 4090 24GB，736×1024、73f 的同 INT8、dense、五次暖 I2V：Comfy 26.64 → Tela 18.36s，少 31.1%（1.45倍）；有声 | 单镜暖态 I2V，不是 Ref2VA 原 tail，不含本机每镜争抢、冷启或真实交付 |
| [ai-muninn 原始日志方法与对照](https://ai-muninn.com/en/blog/tela-minimax-h3-rtx5090) | 5090、864×480、243f、14步、同 INT8 模型及两句中文，三次暖执行中位数。作者平时的 Comfy 104.45s，Tela dense 75.43s、Spark 55.67s；把两端都用 Euler，作者其 Comfy 126.17s、Tela dense 75.43s，DiT 78.26 vs 72.32s | 计时排除传输，反复同 prompt。Comfy 固定 FP32 VAE 配置、未隔离这一因子，Euler 的 44.31 vs 2.57s 解码差解释大部分优势；不等于两端采样快同幅度。Tela 内存峰值 36.18/40.51GB，且是独立 HTTP 单镜，当前 Mie 制作图本身由 Comfy 解码，不能直接迁用 |
| [SECourses 作者对照](https://furkangozukara.com/videos/new-tela-engine-minimax-h3-image-to-video-and-references-up-to-1-73x/) | 5090、Tela 0.5.21 集成任务队列，关 Spark 暖态仅 1.02–1.05 倍；开 Spark 单次 8 步 I2V 83.86→48.53s，多参考 217.77→151.20s | 没有认真尾段，后者沿用对照先做的参考编码；为不同画幅、采样条件，不以此宣布同质量 |
| [5080 社区作者实测](https://lcz.me/topic/3668) | 5080 16GB、128GB RAM、1024×576/24、旧 0.5.1 独立服务。10.13 秒镜：Comfy 4步 86.2s，Tela NVFP4＋Turbo 4步 61.0s，8步常驻 86.1s。作者短口播中同 INT8 Tela 45.8s，反慢于 Comfy 39.3s；换 NVFP4 才到 36.6s | 路线、主存、模型/采样器与当前产线不同；证明能用更轻配置赢某场景，不证明原生20步和接续等价 |
| [Mie 项目作者 Spectral](https://github.com/MieMieeeee/ComfyUI-Mie-Tela#spectral-performance-and-visual-comparison) | 同 RTX 5080 16GB，0.5.23 cu128，6步 Pika＋Spark，4场景每项一次。Tela 自身 DiT 137.15→112.42s（−18.0%），全流程172.79→148.59s（−14.0%），最后一场全流程反慢0.39s | **未与 Comfy 比**。降内部采样分辨率，可能改动作、细节与声轨；〔精确接续限制〕同一文档说明仅首镜可用，续镜掩膜被拒，不能拿首镜收益套后五镜 |
| [LiteCa 官方 PR](https://github.com/sfumato-ai/tela/pull/453) | 0.5.24 增加；4090 的 73f Ref2VA、25步 Euler 在 Tela 内 69.04→40.70s（DiT 1.70倍），32.63dB/SSIM 0.9504 | 跨步复用本就非逐像素；官方对 partial-mask 回退不用，所以不适用真钉住五镜；未与 Comfy 整片比 |
| [TimelineDirector 项目说明和独立桥](https://github.com/Songssx/ComfyUI-MiniMaxH3-TimelineDirector#internal-tela-acceleration-drop-in-compatible-with-existing-workflows) | 0.5.22 自有补丁 DLL，宣称 CUDA Graph/PDL 和保留 latent/音频，原流程可做引擎开关 | 文档明确有不支持条件时回走原生 Comfy，必须凭日志区别；无本机等条件耗时。SelfLift 多分辨率亦不同于现在 20 步单级。架构参考，不替换现行 Mie |
| [Tela 最新官方 0.5.25](https://github.com/sfumato-ai/tela/releases/tag/v0.5.25) / [#461 原数据](https://github.com/sfumato-ai/tela/pull/461) | 官方新版本含快路径修复，4090 同 INT8 暖 Ref2VA 73f 45.18→44.62s（−1.2%且该样本像素相同），版本还修复 Spark＋Spectral 的音频问题 | 旧版对新版而非与 Comfy 对比；Mie 对外矩阵目前正式到 0.5.24，Shine 锁的是 0.5.23 cu134 的 exe/DLL 哈希。不能把二者串成一个可直接替换版本，不把其它模型/高清的收益挪给 H3 |

## 三、下一步：按可能收益与扰动排序

1. **先只试同权重的可复用派生缓存，针对冷启动；不是换量化。** 32GB Windows/16GB RTX 5060 Ti 作者及 Tela 维护者已闭环 [#190](https://github.com/sfumato-ai/tela/issues/190) / [#192](https://github.com/sfumato-ai/tela/pull/192)：v0.5.18 同一 NVFP4-AWQ 文本文件，首次 packing 约写14.2GB、55.62秒（含53.00秒编码），复跑整张静帧为16.39/16.17秒，日志命中映射、基本不再重写。同权重的缓存复用证据可靠，画面不是我们的续镜，也没有证明本机必省39秒。现有 0.5.23 已包含此机制，但本机受管 Mie 真图按启动实例 work_dir 隔出 TELA_CACHE（managed_server.py），上一轮多个新宿主各重复生成一个14,908,428,288 B 文本派生缓存。只考虑归属同一私有隔离制作库、同一精确权重哈希/二进制及 ABI/预处理模式/派生格式的专属目录；限定文件范围和容量、确认稳定读写与污染失败回退、持有原权重完整性核验和原执行/租约。提示词、参考图、spill、作业/素材、整个缓存根都不共享。先比同版本同模型跨批冷进程缓存空/命中，记录真实 load/encode 及读写，不拿第二次 OS 文件缓存暖误归因缓存。可望少首镜一类派生开销，不能消除五次视频热镜重载。
2. **再评估 Release After Run，只消耗一次现有两镜控测。** 锁定 Mie 0.22.0 的 [Runtime Settings](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/sampler_v2.py#L138-L173) 暴露 residency_policy；[Segment options](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/segment_node.py#L159-L209) 传递 options；但 **Shine 现图不接此选项，默认 Automatic**。锁定 [residency 源码](https://github.com/MieMieeeee/ComfyUI-Mie-Tela/blob/1785c3e0811a072240afa398c9c7b55adaf55144/residency.py#L342-L382) 证明 Release 在无驻留 worker 时选一次性执行；不让 DiT 跨镜驻留，也不改变文本、原始 latent 或母带。以往 A2/B 活跃接续五次 park 合计 33.12/44.77s，各超时1/2次；这是已观察的等待量（整批约4.2/5.4%），不是新设置的预计净收益。提前关闭的时间和下次重载都记。若 CUDA 后续帧本能复用，Release 反而可慢。两镜净优势不稳就停止，不给 UI 新开关。
3. **解决热镜真正原因需要执行链支持，不是调预算。** 受管 Mie raw-latent replay 按锁版源码回到 Comfy 做实际 H3 编码，然后才交本机 CUDA；Text Refiner Residency=host 仅 empty latent，Preload Codecs 对 Comfy 这段无效。本机五次申请18,299 MiB，大于16GB全卡，两个六镜均六次 DiT重新加载。上轮24GB系统预算真实两镜合计慢76.1秒且未减重载，调更低 VRAM 预算和强行驻留亦不解决超出物理卡。只有可信上游能以同权重、同精度及同输入原样传有谱系的 conditioning、且不压缩声音/错画面，或以记录的原生流式处理降低这段需求，才值得后续做定点剖析。原生静态 [CUDA Graph](https://github.com/sfumato-ai/tela/blob/v0.5.23/docs/cli.md) 文档说 eager 位级一致，但 CLI 默认 off、auto 有 token 和图形约束；锁版 Mie Runtime Settings 不暴露此项，既有两组六镜12/12由日志实证 CUDA Graph 关闭因为 streamed_blocks（每镜17–18/50 DiT 块必须流式），PDL 却早已开启（每镜10,308或12,108次启动）。不是忘了开；不能强制 Graph 或绕过流式限制。不上新守护，不跳 GPU 调度安全。
4. **只能放单独的画质取舍组：** NVFP4/W4A8，Pika/Turbo/Spark、Spectral/Tea/LiteCa、Plato 小文本、改 VAE、分辨率/帧长/步数或软图延续。Mie 的 5080 资料证实 INT4＋NVFP4 文本的某些39帧接续能跑，不是当前 INT8 native20 的画质/声音对照；Ref2VA NVFP4 也不是作者做过的 FL2VA 路径。只有用户愿意增加明确的可选快模式时，另作独立实测，不静默替换或引用为本次解法。

## 四、最小严格 A/B

- 首先用一对独立首镜测派生缓存空→跨新宿主命中，以及同一基准 S1+S2 分别测退出/重载；缓存、释放分别单因子，不同时启用。充分验证缓存数字和实际路径、固定软件/驱动/权重、输入原图音轨及状态；不主动改系统 standby 文件缓存，记录普通冷进程与缓存均衡次序。
- 通过筛选后，至少两对相同六镜、交替 A/B 顺序（条件允许做第三对），原生 Comfy 与待测 Mie 均走真实浏览器→已冻结 H3 图→本地原片，RTX 5080、672×384、24fps、Euler 20、同 DiT/Qwen/VAE 权重 SHA、同 seed77–82 和参考/时长、无二采/2X、无替换 LoRA/注意力/精度；首镜独立、后五 true raw latent hold。须各有999原始、各裁5×39为804帧，保留旧12行实际 F32 和掩膜0、新内容1、不静默回退。另做一组真实说话，语种/对白音画核查；MV两段原母带 PCM 逐样本对照。跨引擎不以同 seed 保证同噪声或相同构图，主光、接缝和表演需盲看原片，候选优化自身若宣称位级一致，则另外对比解码RGB/PCM及精确条件。
- 分开计：打开/交互→开始接单→强校验→宿主/首帧→首镜归档及交付；五处真实重载/park 数、编码/DiT/VAE/装配、每镜墙钟、单批总时长、CPU/RAM/硬页/NVMe。记录同规格镜头中位、慢尾和方差；少量组报告中位/范围，不伪称稳定 p95。保留原片和失败回执；全链稳定有可复现优势且声音与真钉住无退化才讨论采用，否则维持默认。 如另想比较用户日常 Comfy PDD8 与不同的 Tela 快档时，可按各自真实工作负载单列，不把这类比法写为同规格加速。

本轮调研只读公开资料与已认领本机隔离代码/旧证据；**没有**装节点、换 DLL、开性能候选、改日常配置或宣称本机新 20 步头对头已完成。


## 五、最终回归与收尾

- 依仓库正式入口运行 Windows 8 分片：404 个文件，**5,111 通过、3 跳过、0 失败或错误，8/8 退出 0**。Vitest 119 个测试文件、660/660 通过；TypeScript 类型检查和生产构建通过。Vite 仅提示隔离 outDir 在源码外和包体积阈值，未阻塞。
- 全仓 Ruff；Copilot 契约与知识检查；隔离空库 Alembic 升级、无迁移漂移；Git 工作差异空白检查皆通过。回归前后源文件 SHA 一致，日志与每片数在本轮 evidence/final-eight-shards-verified.json。新增两项真正覆盖 Worker 同入口出参，不借用上一轮通过数。本轮没有重跑三条流水线整片或新 Tela 20 步生产比测；各模式的自动回归与唯一实际四阶任务分开计。
- Chrome 只关本轮专属标签，原停止入口关停隔离栈。静态收尾复读无本轮监听、进程或资源租约，日常配置哈希和原验收报告不变；日用栈未启动、未读写日用库。没有真实模型副本作为本轮临时夹具删除。
- 只用正式清理器按先演练后执行，精准处理本轮 pytest 分片与手工 red/green 基准台：13,664 个可再生文件、1 个清理测试专造的 junction（只拆链接不访问其目标），无错误，F 盘实测增加 7,365,595,136 B（约 6.86 GiB）。17 份原片、分镜/latent、记录及观看版清理前后 SHA-256 相同；保留约177 MiB 隔离作品和必要日志/回归结果，没有删除其他轮次、源码、素材、权重或日用数据。
- 本机 main、跟踪 origin/main、实时远端 main 均为 022a8237cfce419c83dcad61ffaf5b554441a3dd（2026-12-19 07:36 北京时间）。只留下两个已验收的源码/测试工作树差异、这份新报告和此前已有的未跟踪报告；暂存区空，没有提交、推送、开 PR 或发布。
