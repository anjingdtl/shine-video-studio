# Shine Video Studio — H3 LMS Sharpness LoRA 接入建设方案 V1.0
> 2026-12-05 | 方案分支：docs/h3-lms-sharpness-integration-20261205
> 远端 main 基线：39695e37928f38398cb5cfc39d510b0feec1d3a5（2026-12-05 08:14:39 UTC）
> 在开发机最新本地 main 上建设；本文为设计合同，不代表已经实现或真机通过。不得因方案基线较旧回退新代码。

## 0. 目标与约束

在现有 H3 Ref2VA 二次采样能力中增加同分辨率 LMS 细节精修配方，七阶段和四阶段共享基础底座。用户可关闭、选择标准二采或 LMS，RelayVSR X2 仍独立可选。改善自然清晰度、材质、人物细节，而非承诺修复主体生成时的错位、变性、人数错误等内容问题。LMS 是生成式修复，可能引入身份漂移、闪烁、错误纹理；必须同源 A/B 验证。V1 不接入 LMS Latent Upscaler，不建设额外全片一致性引擎，不改文学、分镜、素材清单、参考上限、镜头时长控制器，不新增默认必选配置，不强制升级旧设备。
 
三原则：
- 一套事实：现有受管资源目录/登记/资源身份、GenerationStrategy 与冻结任务、现有执行回执和候选视频是权威。LMS 作为专业功能权重，不伪装为风格 LoRA，不新建平行资产表、状态表、检查结果库；前端不持有能力真相。
- 一个裁决：现有 strategy_options / strategy_blockers 及其底层资源/变体裁决链给出每配方能力、有效参数和原因；两线、整备、提交及重试消费同一裁决/冻结合同。既有底层 /object_info 验证仅作为同一链的输入或真实提交防御，不增加第二套准备门禁。关闭/未选择的配方不产生任何下载、节点探测、登记、启动或生产阻滞。
- 一个执行者：现有动态编译器 + H3 公共执行基础 + 现有 ComfyUI 调度/所有权/队列/恢复链。不得另开 ComfyUI、独立渲染服务、独立调度器或另一个工作流管理入口。作者 workflow 是研发参考，不作为生产第二工作流注册。
 
## 1. 上游技术证据与完整资源下载

来源（开发机必须读取完整文件，不以网页截断预览或本文替代实际节点契约）：
- https://huggingface.co/Alissonerdx/Minimax-H3-ComfyUI
- https://huggingface.co/Alissonerdx/Minimax-H3-ComfyUI/blob/main/docs/lms.md
- https://huggingface.co/Alissonerdx/Minimax-H3-ComfyUI/blob/main/workflows/minimax_h3_lms_workflow.json
- https://huggingface.co/Alissonerdx/Minimax-H3-ComfyUI/blob/main/loras/minimax_h3_lms_v1.0_r64.safetensors
- https://huggingface.co/Comfy-Org/MiniMax-H3

已核实：rank64、约1.24 GB、源视频以 MiniMaxH3AddGuide + 视频 VAE + frame_idx=0 时空对齐引导；输入与输出同分辨率同帧数，作者建议从强度1.0起步；训练主要面向 ref2va guide-only，额外原生参考是实验性。不是普通 ref_video_N，也不是首帧引导。固定 caption 直接从 docs/lms.md 下载并校验，不由 LLM 润色、不加对白/风格 trigger、不经首采提示词重写器。模型页显示 SHA256 = 16f3195bc6bffa431c0598dc2031e520ba058b4fcbc9f104db9e3fdfdeacf60c（不要用 Xet hash 冒充文件 SHA256）。作者库显示 mixed-asset-licenses，核验目标权重、工作流、示例、底模和依赖的实际许可及使用/分发条款；不能假定整个仓为 MIT。生产包仅分发符合许可的清单/代码，权重经既有下载器获取。
 
M1 开工先用 HF API /api/models/Alissonerdx/Minimax-H3-ComfyUI 获取完整 revision SHA、tree、文件大小及 LFS/Xet 文件 SHA；本次页面短 revision 6121334 不是完整锁定值。若上游新 main 已改变目标权重哈希，不自动替换本版本，查找对应历史 revision 并记录。以完整 revision 下载：
- loras/minimax_h3_lms_v1.0_r64.safetensors（真实权重，不是 pointer；校验上述 SHA、大小及 safetensors header）
- workflows/minimax_h3_lms_workflow.json（完整 JSON，约115 kB；包含子图/链接/Set/Get 等 UI 表达，不能直接当 API graph）
- docs/lms.md、README.md、workflows/README.md、适用 LICENSE/资产许可文件；上游 pin 和每文件 SHA、来源、路径写入现有 lock/manifest 约定。
- 下载 docs/lms.md 引用的 comparison-1.mp4、comparison-2-audio.mp4 或当前锁定 revision 实际示例源/比较视频（先按 tree 验证路径/许可；没有干净源就只作为展示证据，不将已增强或拼接对比视频误当源）。生成/使用本机拥有权利的六类首采源片做正式 AB。
- 解析作者完整 JSON 的实际 model、CLIP、视频/音频 VAE、turbo/加速 LoRA（若存在）、采样器、sigmas、steps、CFG、噪声/denoise、guide 输出和子图；输出 upstream-node-map.md 逐节点对照本机 /object_info、现有依赖及替代节点。只补齐选中配方和作者基线确实缺失的权重/依赖，不全量下载作者库中无关的 character swap、TARA、upscaler 等。
- 作者工作流、文档、示例、测试报告置于现有忽略的测试/缓存目录；不把 1.24GB 模型、私人素材、输出视频提交 Git。权重位于已选 ComfyUI 根可解析的 models/loras 或受管 extra_model_paths 目录；使用既有安装器的断点续传/镜像/原子落盘/哈希/登记机制。记录下载实际结果；失败不得写 ready。可手动下载/定位后走同一发现登记流程。

## 2. 远端代码锚点及现状

已读基线：
| 路径（backend/shine/ 下，除前端/config） | 已有职责 / 差异 |
|---|---|
| strategy.py | SecondPassConfig(enabled, recipe_id, denoise, latent_scale) -> SecondPassSpec；GenerationStrategy 冻结及 hash；strategy_options、strategy_blockers；标准二采能力检查当前包含 latent upscaler；LMS 同分辨率不能沿用这项无关依赖 |
| comfy/graph_compiler.py | SecondPassSpec.recipe_hash、compile_ref2va_workflow；节点31 Ref2VA、32 首帧 AddGuide、53 首采；标准二采55首采音频、60 VRAM_Debug、61/62 PDD Scheduler/Apply、63 3D RefineHandoff、64-66 解码/合成/SaveVideo；candidate 变体当前禁止二采；不可简单挂 LoRA 到62或63 |
| foundation/h3.py | 公共 H3ExecutionRequest、ComfyH3Executor、编译及 /history/queue 恢复、continuity frame、technical QC、RelayVSR X2 公共执行 |
| director/package.py | 由 strategy_contract.second_pass_spec() 生成冻结图；需保证 recipe/graph/hash 联动 |
| manual4/api/production_routes.py | M4SecondPassBody、三处 model_dump 转发；需同一合同 |
| manual4/production/service.py | 目前独立构造 M4SecondPassSpec(denoise/latent_scale/nfe)，保存 config；改为共享解析/冻结，保持历史 API 兼容 |
| manual4/comfy/h3_adapter.py | 公共 H3 编译适配器，不能自建 LMS 编译器 |
| comfyops/loras.py | 既有 LoRA 导入、发现、hash、live names；专业 LMS 资源使用既有身份/资源机制，不混入普通风格选择和 trigger |
| comfyops/requirements.py、resource_resolver.py、resource_inventory.py、registry.py、deployment.py、variant_readiness.py、mode_capabilities.py、setup_reconcile.py | 现有资源、变体和整备入口；按调用实际职责扩展，不凭文件名另建裁决 |
| runtime_orchestrator/、comfy/provider.py、comfyops/production_series.py、scheduler.py | 现有调度、幂等、恢复与生产系列，开发前核对 worker 的冻结图执行链 |
| production/runner.py、production/episode_delivery.py、comfyops/relay_stage.py、relayvsr.py | 已有候选与集交付/RelayVSR 串行阶段；只消费有效 LMS 结果 |
| frontend/src/components/DirectorShootPanel.tsx | 当前二采 checkbox、rememberShootStrategy、options.second_pass.supported；存在 enabled: secondPass && secondPassReady 的静默降级风险 |
| frontend/src/manual4/pages/ScheduleProduceStagePage.tsx | 当前 secondPassEnabled/Scale、local snapshot、旧 run config、提交及历史展示 |
| frontend/src/components/SetupCenter.tsx、ResourceScanCard.tsx、SetupEnvironmentStatus.tsx | 已有整备入口，核实实际挂载后复用 |
| config/deployment/、config/deployment/_upstream-pins/models.json | 现有受管依赖与锁定清单约定 |
 
开发机先 git status、git fetch origin main、git log、rg second_pass / SecondPassSpec / strategy_sha256 / compile_ref2va_workflow / RelayVSR，输出实际 call graph 与 UI 入口、当前 main 差异和冻结消费者列表。上表是已查到的基线，不是穷尽调用点；不能覆盖本机未提交工作，不能 git reset --hard 或强制切分支。若名称有变化，以现有所有者为准。特别检查 director 直接生成、批次/series/worker、预检、恢复/重放、手动单镜/多镜、候选预览、同场 CUT/尾帧、交付等路径，确保无遗漏。

## 3. 一套策略合同（不新增平行配置）

沿用 SecondPassConfig / SecondPassSpec。唯一模式来源为 enabled + recipe_id（off、h3-tail-refine-v1、h3-lms-sharpness-v1 的 UI 投影）；不要另设独立 lms_enabled 布尔字段。关闭时 to_spec=None；历史 enabled=true 且缺 recipe_id 保留标准二采。拒绝未知启用 recipe，不自动回落。仅 LMS 专属可选字段建议为 lms_strength（0<strength<=1；作者1.0是起始参考，0.6/0.8/1.0测试，0 UI映射关闭而非空跑采样），固定同尺度1.0、固定上游 caption 版本、锁定模型身份及采样配方 revision。若历史 latent_scale!=1 切到 LMS，提示同分辨率并由用户确认保存当前模式；标准模式保留原有设置。LMS 不复用标准 denoise/nfe 的语义；真实采样字段由下载的作者图验证，固定为配方锁而非让用户随意组合。UI 输入不直接传任意权重文件名或 prompt。后端解析校验、规范化、计算哈希；前端只呈现权威 options。
 
建议冻结事实包含：既有 variant/accelerator、recipe_id、lms_strength、权重 resource_id/sha256/有效 ComfyUI 相对路径、配方 revision/节点契约、实际采样配置、源图与参数、首采音频策略。新增字段只在 LMS 激活时进入 canonical hash，关闭和旧标准二采不改变历史 strategy/recipe/graph hash（通过老 fixture 字节级回归验证）；禁止旧冻结任务读取新默认参数重新编译。LMS 实验阶段兼容矩阵按实际变体（INT8/W6A8 若存在/NVFP4/low-end 等）和真实加速节点能力判定；未实测或现有禁止二采的 candidate 维持不支持，不能默认解除 guard。变体切换只通过现有策略能力裁决。可用性区分已安装/已验证/实验性/不支持，不能以磁盘有文件等同真实可投产。
 
冻结边界：七阶段在导演包/拍摄策略既有冻结事务；四阶段在排片生产请求/run config 既有冻结事务。项目默认仅用来生成未来任务；正在执行、暂停、恢复及已完成任务均按原冻结合同。若现有架构已有单镜覆盖则接入同一 parser 并冻结有效策略；若没有，不新增第二套镜级数据库/策略，V1 以现有单镜/选中镜范围提交不同策略实现覆盖，批次/集仍用原有选择器。前端 localStorage 仅草稿，服务端冻结值优先；UI 不因 unavailable 隐式把 enabled 改 false。已选择但缺依赖，应显示一次现有整备入口/原因，让用户完成整备或主动换模式。
 
## 4. 单一动态工作流编译与执行

生产链（每镜）：现有素材/提示词/参考+尾帧 -> H3 首采（原图原 LoRA 原加速） -> 三选一(off / 原标准二采 / LMS) -> 现有候选质检/连续性 -> 原有 RelayVSR X2（按现有阶段与冻结设置） -> 剪辑交付。LMS 不与原标准二采串成三采。保持现有实际 RelayVSR 时序；若 Relay 在集交付才执行，不为 LMS 移动它。不要改变上游镜头最大时长、9图3视频3音频等既有限制和策略。
 
LMS 编译分支：
1. 共享首采节点53得到真实视频 latent 与首采音频；首采 seed/prompt/参考/guide/风格/运镜/加速图不得受 LMS patch 影响。首采音频沿用现有55解码，禁止精修音频进入最终 mux；若使用落盘源，保留源音轨且不重新合成。先拍后修，不重新调用文学/分镜 Agent。
2. 以作者真实图为准建立 guide-only 的目标 latent/conditioning、将源帧按时间顺序输入 MiniMaxH3AddGuide，frame_idx=0，匹配源视频合法 width/height/实际 frames；同时核对 positive 与 latent 两个输出在下游各自的连接，不能默认沿用节点32仅 positive 的现有首帧写法。原生视频参考槽为空，guide 不占用户的3视频配额。保留原帧时间戳/fps、方向、色彩；严禁强制 resize/crop/插帧改变源。H3 帧数约束用现有 align_h3_frame_count 或经实测的原生规则，源不合法时由原有预检判定，不静默补帧、截帧。LMS 不用标准3D upscaler handoff；若作者图需编码 guide，按真实 VAE 接口接入，禁止假设直接 latent 接口存在。优先 graph 内传无损帧/latent，避免有损转码。
3. 从干净基础模型克隆/隔离模型 patch 链，仅 LMS 及作者验证所需的加速权重进入精修分支，普通风格/运动/PDD 首采 patch 不自动继承。实际量化 LoRA 支持、权重 key 匹配与 apply 顺序需验证；不能零匹配还判成功。作者可能使用与项目 PDD 不同 turbo/scheduler，先复现作者配方再决定兼容项，不能擅自将旧61/62用于 LMS。确认低显存 guard 对精修 token/分辨率也有效，释放/卸载首采阶段不用的资源；不可同时驻留两套 H3 实例。用现有 VRAM guard/恢复，只有确实安全才宣称 16GB 运行。
4. 精修输出画面与首采音频组成单一候选；有效帧数、fps、显示方向、时长、声音、字幕时间基准不变（允许既有封装容差；比对解码 PCM、采样率、时长、同步，不把容器 SHA 当音频等同）。若原始技术 QC 音轨静音策略生效，沿用原有音频合同。首采画面不能假冒 LMS 输出；精修图与 stage 回执必须证明真的加载 LoRA 和执行 sampler。最终 SaveVideo 走原有候选、技术 QC、历史解析，避免多个 SaveVideo 导致 extract_video_output 取错；首采中间结果若落盘，用明确角色/命名/现有 artifact receipt，非最终候选。
5. 连续镜头：原有尾帧/同场 CUT anchor、reference manifest 与候选接受逻辑不重建；LMS 成功且候选通过原有质检/接受后，现有连续性提取从被接受的 H3 镜头画面取帧；不能提前使用未接受的首采或错误候选，保持原有 RelayVSR 后处理和连续性约定。修复后续镜头的引用失效沿用既有候选版本机制，不额外引入全片一致性裁决。
 
执行取舍与恢复：优先同一动态 graph 真二采，只有证实能保存首采中间资产并可靠 resume 才支持“仅重试 LMS”。若必须分两次 prompt 以保留首采/释放显存，使用同一现有调度任务的阶段提交、公共编译器、既有 stage receipt/intent/idempotency/reconcile（参考 Relay stage，不能复制调度器）；同一 ComfyUI 实例和所有权；不是新增独立工作流注册。开发机选择最小可行形式，记录 ADR：首采 hash、LMS recipe hash、源 artifact hash、job/stage 及 prompt id 绑定；暂停/取消/超时/提交不确定/OOM 按既有 guard，先 /history/queue 对账再重试，绝不双提交。单 graph 无可靠 checkpoint 就如实显示重新生成，不虚构仅重试。失败保留可恢复源（若已落盘），既有候选失败回执可重试；经用户主动切换/新任务授权降级才能输出首采，不默默降级或交付假精修。选中 LMS 的任务不应因为标准3D权重缺失而阻塞，反之亦然。
 
## 5. 整备和资源链路

复用 config/deployment 现有组件清单及 _upstream-pins、资源发现/登记/实际节点能力；添加 optional LMS 资源组及精确 pin，依赖闭包按所选配方解析。作者工作流中纯 UI Set/Get、展示节点不得成为生产硬依赖；真正必需节点只在现有资源事实缺失时准备。扫描到已存在同 SHA 权重自动登记，不能反复让用户选路径。受管安装器识别现有 ComfyUI 根及 extra_model_paths，失败时走现有手动下载/定位/修复入口；错误返回资源缺失、哈希不匹配、节点或变体不兼容等真实原因和可行动指引，不暴露内部堆栈给用户。资源 ready 由现有 receipt/实际节点枚举裁决；下载/校验/登记不是三套闸门。冷启动未选 LMS 绝不增加网络请求、文件扫描、节点探测、显存占用、引导步骤；基础设置可主动发现/准备 optional 组件但不改变默认项目策略。对离线用户仅影响已选择 LMS 的任务，其他模式照常生产。
 
## 6. UI / API / 上下游关联

| 入口 | 用户动作 | 权威合同与状态 |
|---|---|---|
| 基础设置/整备中心（现有 SetupCenter 实际挂载入口） | 可选组件 H3 LMS 细节精修，显示未准备/可用/不兼容、版本、约1.24GB、下载/定位/修复、共用资源根 | 现有资源事实、同一能力 options；不设独立页面或强制 setup |
| 七阶段导演包后的拍摄策略 DirectorShootPanel | 将原二采 checkbox 改为三选一；LMS 展开强度及同分辨率/保留音频说明；RelayVSR 开关沿用 | strategy_options 每配方 readiness，现有 GenerationStrategy 冻结；修正 silent disable |
| 四阶段排片生产 ScheduleProduceStagePage | 同一三选一、强度和说明；单镜/选中镜/集范围沿用当前选择；不要求额外导演包 | 同一共享 config/parser/裁决，现有 M4 API 兼容旧 payload |
| 生产进度/镜头候选与历史（DirectorProductionRunPanel、四阶段已有 run 列表） | 显示首采/精修/超分实际阶段；已选 LMS 的失败理由、重试/主动降级；当前策略摘要 | 现有运行状态/回执、冻结配置，不新建状态机 |
| 后期交付 | 正常接受、预览、重做、剪辑 | 现有候选/技术 QC 与 episode delivery 消费，不做第二道强制画质门禁 |
 
建议共享 SecondPassModeSelector（若现有组件可扩展则直接复用）及 API 类型，两线只传 props，视觉/布局遵循已有主题，不增加一级菜单。标准二采显示原参数，LMS 仅显示经验证强度及限制、缺依赖时一个“前往整备”入口；关闭时隐藏额外设置。默认关闭，已有项目标准二采不变；1.0是作者基线、0.8只是 UI 草案，最终默认由 AB 决定。未通过实测的变体不要展示为可用。运行中配置锁定；保存新草稿不修改已冻结任务。API / options 按现有契约兼容旧 supported/recipes 字段，新增 recipe-specific 可用性/原因/参数范围，从同一服务投影；勿在前端硬编码变体白名单或伪造 true。后端统一对 enabled、recipe_id、参数、资源和变体验证。M4SecondPassBody 兼容现有 nfe 旧字段，规范化为同一有效配方；前端历史卡片显示实际 recipe，不能把 LMS 说成原标准精修。测试两套 pipeline 的同等意图得到相同有效配方、图语义和资源依赖。
 
## 7. A/B 真机试验合同（必须真实下载与运行）

机器：Windows 本机项目最新 main，RTX 5080 16GB / 32GB RAM；实际根由既有配置探测，不硬编码其他用户路径。测试前记录 GPU/驱动/Python/torch/ComfyUI 及节点版本、模型/LoRA SHA、可用磁盘、主存、真实 sampler 参数。作者图原样用于隔离研发参考测试，不注册第二套生产工作流、不另启实例；需要的节点先经现有整备安装。确保模型路径正确和全量权重下载校验，不以 mock、空文件、仅编译成功代替推理。下载全部 LMS 实际需要的内容与依赖而非整个作者仓。若网络/许可/显存无法完成，记录真实 blocker 和未测项，保留默认关闭。
 
源素材：六类自有或许可源片——人物脸/胡须、铠甲与服饰、战争群像远景、骑兵高速动作、低照度、人物对白（至少一组5s、一组8s/10s，以用户合法时长/帧数为准）。如有《绍宋》现成已接受首采优先复用；另包含一组尾帧衔接的双镜和一组同场 CUT。每个源只首采一次，冻结 seed/variant/原始 prompt、参考、accelerator、fps、尺寸、原视频/latent SHA、音轨；同源 A/B 不能用两次独立首采冒充。必要时用现有测试工具导出首采 latent 或无损帧，再通过同一个执行基础分别试验，确保标准二采能消费同一 latent。若保存 latent 不可行，标准二采对照必须标注不能严格同源，不计入配对主结论。
 
| 组 | 处理 | 目的 |
|---|---|---|
| A | 同源首采，原分辨率、不超分 | 画质基准 |
| B | 同源原标准二采，latent_scale=1，固定已知配置 | 原有能力对照 |
| C | 作者参考 LMS strength=1.0 | 复现作者原生工作流基线，实际参数从 JSON 解析 |
| D | Shine LMS strength=1.0 | 对照 C 核验移植一致性 |
| E | Shine LMS 0.6、0.8 | 强度调优 |
| F | A + RelayVSR X2 vs 选定 LMS + 相同 RelayVSR X2 | 隔离额外精修在最终交付的收益 |
 
先做3-5s短镜 smoke，观察显存/内存再扩展六类完整样本；逐镜串行、无并行渲染，避免交换文件/内存压力误导。先同分辨率对照，再联合超分；不能把 B 的2x分辨率与 A 的原分辨率直接当清晰度公平对比。固定或记录精修 seed、steps、scheduler、CFG、强度、分辨率、LoRA 加载链；记录每组重复次数和 warm/cold 状态、首采/精修/超分分别耗时、峰值VRAM/RAM、磁盘、OOM/重试、真实输出 hash。对不支持的量化组合明确标注 not tested/unsupported，不生成伪结果；5080 实测，不要求本机假装拥有4070/5090。
 
输出包置于本地已有测试产物目录（建议 artifacts/lms-ab/<run-id>/，若现有约定不同则沿用）：
- manifest.json：环境、上游 pin、下载 SHA/大小、源及各变体参数、stage/graph receipt、错误码；
- 每源 A/B/C/D/E/F mp4（未跑组标注）、同帧时间点对照图（首/中/尾及运动帧）、左右同步对比视频（原片音轨）、音轨 PCM 与帧数/时长探测；
- report.md + metrics.csv：完整路径、真实运行耗时、显存、内存、失败和测试命令，推荐配方与强度，不能用主观结论替代原始证据；
- 专项单测结果及最后8分片日志。
 
评分：同帧盲评或打乱标签，清晰/自然材质、身份和服饰、构图/动作/站位、时序闪烁、暗部/肤色、口型/音画，每项1-5；两镜衔接尤其检查末帧与下一镜站位。可采用既有技术 QC、ffprobe、现有客观指标工具，PSNR/SSIM/LPIPS 只作变化辅助（无高清真值不能证明画质）；不新增生产硬门禁。建议放行实验性模式门槛：选定支持变体真实 5080 完成代表性镜头，技术合同全部通过，无严重身份变化/时序闪烁/几何改动/音轨回归；盲评至少4/6类自然细节改善且其余不明显恶化，所有已接受组不能劣于 A 的身份/连贯性；同时记录耗时倍率与显存开销供用户拍板，不预设虚假的硬件性能承诺。默认保持关闭，只有用户确认对比结果后再考虑默认策略变更。未达门槛仍可交付代码/实验入口，但标记未验证，不声称正式投产。
 
## 8. 分阶段建设和验收

M1 资源与合同：锁定完整上游资料，实际下载并校验，节点映射，扩展 canonical SecondPassConfig/Spec、配方 readiness、变体能力及现有整备清单。专项：旧 hash/旧 config 兼容、非法配方/参数、关闭无依赖、选 LMS 不依赖标准 upscaler、自动发现同 SHA、缺失/错 SHA/不支持如实裁决。只跑本阶段专项。
 
M2 编译及执行：复现作者 workflow 短片；在共享 compiler 实现 LMS 分支、模型隔离、对齐 guide、音轨保留、同分辨率、资源释放、回执和现有恢复；基线 short smoke、真实 /object_info；专项 test_graph_compiler、H3 公共执行/音频/VRAM/提交恢复相关现有测试和新增 LMS cases。覆盖首采不变、off/standard byte-compatible、recipe/hash 不同、guide 正确连接、无额外 refs、无 LMS style trigger、PDD/3D节点不误入、同音频、candidate guard、失败不重复提交、单图/阶段模式的真实恢复。只跑对应专项。
 
M3 上下游与 UI：贯通 director/package、production worker、manual4 API/service/adapter、策略冻结及回执、尾帧/CUT、RelayVSR、现有 UI 两线三选一和整备入口，历史 payload/任务、前端草稿迁移、单镜/选镜、暂停/取消/恢复、失效候选与交付。专项 test_dynamic_strategy_pipeline / test_strategy_worker_submission / test_relay_upscale_stage / manual4 / style_lora / frontend 对应组件，新增真实 API 合同测试。不得新增第二校验链或静默 enabled=false。只跑对应专项。
 
M4 真机 AB 和收尾：按第7节下载、推理、保存完整对比。针对真机结果修正已选配方、兼容矩阵、文案及参数，复跑受影响专项。全部合拢后仅一次全量后端8分片回归（用仓内最新既有命令），前端全量测试/类型检查/构建一次，必要时针对失败修复后再真实复验。不得每 M 阶段都全量回归。提交 acceptance MD（含 exact commit、实际命令/退出码、AB产物路径、已通过/未测/失败、三原则自查），本地检查 git diff 和 git status，禁止强推、擅自 PR 或 push；由用户决定后续远端提交。
 
## 9. 最终验收清单（必须逐条提供证据）

- [ ] 资源完整 pin、实际文件 SHA 与许可核查；缺依赖不伪造 ready；选中 LMS 可由一次基础配置贯通两线。
- [ ] Off、旧标准二采、旧冻结任务、旧哈希、既有 LoRA/参考/加速和 RelayVSR 行为保持；冷启动无新增强制检查。
- [ ] 七/四阶段同一配方解析、能力裁决、图编译、执行；实际 UI 入口可选、缺失可整备、历史策略可见，无重复事实/门禁。
- [ ] LMS 仅精修、同源时空 guide、无原生重复参考、无首采风格/运动 patch 串扰；真实加载与 sampler 执行可追溯。
- [ ] 首采音轨、帧数、时长、方向、fps、连续镜头、候选选择、RelayVSR、剪辑交付契约保持。
- [ ] 失败、OOM、超时、暂停、重启、重试、提交不确定时无双提交/假成功/未授权降级；不具备 checkpoint 不宣传仅重试。
- [ ] 5080 真机对照与本地 AB 完整产物、失败项和未测组合；不把用户机兼容逻辑测试冒充真机。
- [ ] 各阶段专项与最终8分片、前端验收结果真实；无无关重构/新增服务/新独立工作流或模型大文件提交。
 
## 10. 明确工程决策和待确认项

V1 将原标准二采与 LMS 互斥、同分辨率精修、默认关闭、RelayVSR 独立开关；强度 0.6/0.8/1.0 是试验点而非已证明最优；用原有选镜提交机制覆盖，不为单镜增加额外权威表。远端本次仅核验了关键代码与文件树，完整 worker/API/UI 调用链及 HF JSON 节点级参数由本机 M1 核验，不能将本文建议当已验证节点契约。实际权重 SHA 已在上游文件页核实，完整 revision/依赖/许可和量化/加速组合尚待本机锁定。若发现作者配方无法在当前 H3 变体/16GB 资源内真实复现，优先保持现有生产不变，记录阻塞并交付证据，不绕过已有 guard 或重构架构。最终以 A/B 实片和可重复回执而非宣传效果验收。
