# Shine H3 分镜级双权重路由与导演表达收束建设方案 V1.0

- 日期：2026-12-06
- 仓库：anjingdtl/shine-video-studio
- 方案基线：main @ 8bb29afb4a240c12048d4224d98872cb4e0a56ba
- 前置能力基线：FL2VA F0–F3 提交 14ae4599；RTX 5080 F4 真机验收见 docs/ACCEPTANCE_20261206_H3_FL2VA_INTEGRATION.md
- 建设性质：既有能力贯通、策略冻结与提示词链路收束；不是新建一套视频生产系统
- 核心决定：只使用现有 Ref2VA INT8 与 FL2VA INT8 两套权重；不建设 Hybrid，不增加第三套权重

---

## 0. 结论先行

本轮不再增加模型权重，也不再增加独立导演 Agent、第二套提示词编译器或第二套工作流。

Shine 已经具备两套互补的 H3 权重及受控模式：

| 分镜生成模式 | 实际权重 | 主要用途 | 执行策略 |
|---|---|---|---|
| Ref2VA | h3-ref2va-int8-convrot | 人物、群像、战争场面、对白/音色参考、多参考素材、复杂动作 | 使用项目已选的 Ref2VA 加速方案；可使用当前支持的二次精修、LoRA 与高清后处理 |
| I2VA | h3-fl2va-int8-convrot | 单首帧空镜、无新入画人物的安全尾帧续镜 | 使用 FL2VA 对应加速方案；只投递一张首帧 |
| FL2VA | h3-fl2va-int8-convrot | 明确指定首帧与尾帧的构图/动作过渡 | 使用 FL2VA 对应加速方案；只投递一组首尾帧 |

I2VA 与 FL2VA 是同一套 FL2VA 权重的两种输入模式，不是第三套模型。

本轮必须完成的核心工作：

1. 让现有唯一分镜模式裁决口真正贯通七阶段导演包、ProductionRun、ProductionSeries、Worker。
2. 每一镜在导演包冻结时确定自己的生成模式、实际权重和有效策略；后续排片、续拍、重启、重试均使用同一份冻结结果。
3. 修复七阶段导演包仍按 Ref2VA-only 检查的旧逻辑，使 I2VA/FL2VA 镜头可以进入真实导演包和整集生产。
4. 让四阶段已有的逐镜策略快照与七阶段采用同一套策略投影语义，消除二次精修等可选能力在两条流水线上的行为差异。
5. 继续收束 H3 提示词的硬事实与软表达边界，但复用 main 已有的 M1/M2/M3 能力，不再叠加新的约束链。

本轮不是让 AI 再做一次模型选择。模型模式由现有确定性规则根据分镜、素材绑定、首尾帧槽位和连续性事实裁决；策略投影只负责把裁决结果映射到正确的权重与可用执行参数。

## 1. main 现状核对

### 1.1 已经完成、必须复用的能力

| 现有能力 | main 状态 | 本轮处理 |
|---|---|---|
| Ref2VA INT8 | 已接入 | 保留 |
| FL2VA INT8 | F0–F3 已接入 | 保留，不重复建设 |
| I2VA / FL2VA 模式 | shine/h3/mode_policy.py 已有唯一裁决函数 | 复用并贯通 |
| GenerationStrategy.for_shot_mode | 已有基础模式投影 | 补齐策略校验、可选能力告知与全链路使用 |
| foundation.h3.compile_h3_graph | 已统一 Ref2VA/FL2VA 图编译 | 保留 |
| ComfyH3Executor / Worker | 已具备跨 UNet 家族执行与卸载保护 | 保留，不另建执行器 |
| 七阶段单镜请求 | services.make_render_request 已按镜头解析模式并投影 FL2VA 策略 | 保留，修复顺序和策略冻结边界 |
| 四阶段逐镜路由 | manual4 已在 ExecutionSnapshot.items_json 保存模式、权重、加速方案、FrameRole 和裁决原因 | 作为逐镜快照参考实现 |
| H3PromptCompiler 2.22.0 | 已包含空镜表达、连续性、可见人物、硬/软约束等收束 | 作为本轮提示词基线 |
| SceneShotBoard / ShotSpec / continuity_engine | 已具备可见人物、人物/场景关系、空间与连续性表达 | 复用 |
| ShotSpatialPromptInspector | 已有只读检查界面 | 复用，不另建检查器 |
| 8 分片回归与前端全量回归 | 仓库已有统一入口 | 按 M1→M2→M3 分阶段执行，最后只跑一次全量 |

FL2VA 前置验收已在 RTX 5080 16GB 隔离栈完成：F0–F3 通过，F4 四项真机实验 15/15 镜一次通过、0 OOM、FFmpeg 完整解码成功。显存峰值 15,507 MiB / 16,303 MiB，最低剩余 471 MiB。该证据仅代表 RTX 5080 16GB，不得外推为 RTX 4070、RTX 5090 或其他设备已通过。

### 1.2 本轮核对发现的关键缺口

**缺口 A：七阶段导演包仍有 Ref2VA-only 的旧门禁。**

当前 backend/shine/director/package.py 的 _compiled_shot_blockers 仍使用 REQUIRED_GENERATION_MODE 判断 compiled.mode，并保留“项目只允许 Ref2VA”的旧注释。它会把编译结果为 I2VA / FL2VA 的镜头按 PROJECT_REQUIRES_REF2VA 拒绝。

这与 AGENTS.md 2026-12-06 已批准的“Ref2VA 主链 + 受控 I2VA/FL2VA”规则不一致，必须修正。导演包不能继续使用旧的 Ref2VA-only 规则。

**缺口 B：七阶段导演包没有冻结逐镜路由结果。**

当前 DirectorPackage 的 shot manifest 主要冻结 shot_id、revision、spec_sha256、素材 bindings 等事实；binding.strategy 冻结的是项目/系列级基础策略。它没有把每镜实际 mode、mode_resolution、effective strategy 和 effective strategy hash 一起冻结。

当前 ProductionRun 在批次派发时把同一份 frozen_strategy 传给 ProductionSeries；ProductionSeries 后续通过 _create_body 为每一镜复用同一份基础策略，再由 services.make_render_request 按当时的机器就绪情况和当前素材重新解析模式。

这意味着：导演包确认时的策略与真正创建后续 Job 时的策略之间仍存在重新裁决窗口。设备能力、配置或素材变化时，可能出现包已确认、后续镜头却使用另一种模式的情况。

**缺口 C：导演包预检没有按逐镜实际模式编译图。**

当前 package.py 的动态策略预检仍调用 compile_h3_ref2va_graph，并使用策略合同中的基础 variant_id / accelerator_id。它不能证明 I2VA / FL2VA 的真实图可编译，也不能证明逐镜首帧/尾帧投影正确。

**缺口 D：服务端策略校验发生在逐镜模式投影之前。**

services.make_render_request 当前先对基础 GenerationStrategy 调用 strategy_blockers，再解析本镜 mode；FL2VA 路由后才调用 for_shot_mode。策略校验、LoRA 兼容性与实际执行模式可能不一致。必须以“先确定本镜模式，再生成本镜有效策略，再校验有效策略”为顺序。

**缺口 E：四阶段和七阶段的可选策略行为不一致。**

四阶段已把逐镜 mode、variant_id、accelerator_id、FrameRole 和 mode_resolution 冻结进现有 ExecutionSnapshot.items_json；但当项目启用了二次精修，而批次里出现 I2VA/FL2VA 镜头时，当前四阶段会以 SECOND_PASS_UNSUPPORTED_FOR_MODE 拒绝整个快照。

七阶段的 GenerationStrategy.for_shot_mode 则会把 FL2VA 镜头的 second_pass 关闭，但没有把未应用原因完整呈现给用户。两条流水线必须统一为逐镜有效策略和明确的未应用说明，不能一条整批阻塞、一条静默关闭。

**缺口 F：FL2VA 接入验收尚未等同于七阶段导演包混合模式端到端验收。**

现有 test_fl2va_f3_pipelines.py 验证了七阶段 make_render_request 的空镜 I2VA 路由和四阶段快照路由；现有 dynamic strategy 测试验证了导演包基础策略冻结。但本轮仍需补齐真实导演包 → readiness → ProductionRun → 批次 → ProductionSeries → 多镜 Job → Worker 的混合 Ref2VA/I2VA/FL2VA 端到端用例，不能用单镜请求测试替代整条导演链验收。

## 2. 三原则与建设红线

### 2.1 一套事实

- 分镜内容、人物、空间、时间、动作和连续性仍以现有 SceneStage / SceneShotBoard / ShotSpec 为权威。
- 每镜参考素材仍以现有 shot.bindings 和 ReferenceManifest 为权威；不得另建一份可独立编辑的素材清单。
- 用户对单镜的模式覆盖仍使用 ShotSpec.generation_mode_override。
- 新建七阶段导演包时，逐镜有效生成合同只写入现有 DirectorPackageVersion / DirectorPackageEpisode 的不可变 manifest，不新建表、不增加第二份可编辑状态。
- 四阶段继续使用现有 M4ExecutionSnapshot.items_json 保存逐镜执行合同，不增加平行台账。
- Job.request 继续保存本次实际执行的 generation_mode、effective strategy、reference manifest 和 graph hash；Worker 不再重新决定模式。

### 2.2 一个裁决

- 模式裁决唯一使用 shine/h3/mode_policy.py 的 resolve_shot_generation_mode。
- 本轮可以完善一个“策略投影”纯函数：输入基础 GenerationStrategy 和已经裁决好的 mode，输出逐镜有效 GenerationStrategy 及未应用能力说明。该函数不得再次判断镜头应该使用哪一种 mode。
- services、director/package、production/runner、production_series、manual4 都必须复用同一模式裁决和同一策略投影语义。
- 不允许在 package.py、runner.py、Worker、前端各自编写一套 I2VA/FL2VA 自动判断。
- 前端只展示服务端的 mode_resolution 和 effective strategy 摘要，不自己推断模式、不自己决定权重。
- package readiness 可以核验冻结结果是否仍可执行，但不得重新路由。能力缺失时具名阻塞，不能静默改用另一套权重。

### 2.3 一个执行者

- H3 图仍由 shine/foundation/h3.py 门面及现有 compile_h3_graph 编译。
- 真正提交 H3 的仍是现有 ComfyH3Executor 和 Worker。
- 七阶段、四阶段只以不同的业务快照调用同一底座。
- 复用现有 ComfyUI 根目录、自定义节点目录、模型登记、哈希校验、UNet 主动卸载和 GPU 租约机制。
- 不新增第二个 ComfyUI 工作流、第二个执行器、第二个 Worker 或第二套 GPU 管理器。

### 2.4 明确禁止

1. 不新增 Hybrid 权重、不新增第三套正式 H3 权重、不下载或安装 Hybrid 模型。
2. 不把 W6A8 candidate 提升为正式生产权重；它继续遵循现有候选验收规则。
3. 不接入付费 H3-Context-IR API，不增加远端提示词推理依赖。
4. 不增加新导演 Agent、新的全片一致性引擎、新的空间裁决器或新提示词编译器。
5. 不新增数据库表、列、状态字段或迁移；优先复用现有 manifest、ExecutionSnapshot 和 Job.request。
6. 不增加安装器、基础配置、模型下载或节点整备的新入口。
7. 不把 FL2VA 的可选能力缺失变成 Ref2VA 用户的基础配置阻断。
8. 不因本轮建设增加新的全链路检查链。发现重复检查时，应收敛到已有唯一裁决口。
9. 不修改历史已产出的 Job.request、视频、人工冻结提示词或已确认素材。
10. 不允许 AI 自动补齐、替换、批准或重新绑定人物主素材。

## 3. 两套权重的唯一策略映射

### 3.1 固定映射

| resolved mode | variant_id | accelerator_id | 参考输入 |
|---|---|---|---|
| Ref2VA | 基础策略选定的已验收 Ref2VA 变体，默认 h3-ref2va-int8-convrot | 基础策略的 Ref2VA accelerator_id | 完整 ReferenceManifest：人物、场景、道具、音频/视频参考等合法槽位 |
| I2VA | h3-fl2va-int8-convrot | fl2va_accelerator_id；未显式配置时沿用 FL2VA_DEFAULT_ACCELERATOR_ID | 仅一个首帧图片槽位 |
| FL2VA | h3-fl2va-int8-convrot | fl2va_accelerator_id；未显式配置时沿用 FL2VA_DEFAULT_ACCELERATOR_ID | 一个首帧和一个独立尾帧槽位 |

项目级策略是“策略模板”，不是对全片所有镜头强制使用同一生成模式。实际模式以逐镜 ModeResolution 为准。

I2VA / FL2VA 使用同一 FL2VA 权重，但分别编译单首帧图和首尾帧图。禁止把 I2VA 错误地编译为双帧图，也禁止把 FL2VA 的尾帧槽位丢失后继续提交。

### 3.2 自动路由规则

严格复用当前 resolve_shot_generation_mode，不扩大自动切入范围：

| 条件 | 自动模式 | 规则 |
|---|---|---|
| 本机 FL2VA 未就绪 | Ref2VA | 保持主链，reason_code 必须可见 |
| same_scene_cut | Ref2VA | 保持现有同场景切机位语义 |
| 明确纯空环境、零可见人物、无 Subject/Audio/Video、只有一张场景底图 | I2VA | 单首帧锁定空镜，不补入人物 |
| last_frame / hard_frame_anchor 有真实前镜来源、无 Audio/Video、无首帧之外的新入画人物 | 有尾帧目标图时 FL2VA；否则 I2VA | 首帧来自真实连续性来源 |
| 显式 FrameRole.FIRST + FrameRole.LAST，且无 Subject/Audio/Video | FL2VA | 首尾帧必须是不同素材 |
| 其他情况 | Ref2VA | 保留多参考与人物/音频身份控制 |

用户单镜手动覆盖仍由 ShotSpec.generation_mode_override 表达。显式选 I2VA / FL2VA 但本机缺少 FL2VA 权重或节点，或缺少必要帧槽位，必须具名阻塞，不允许偷偷降级为 Ref2VA。

用户显式强制 I2VA / FL2VA 且该镜绑定了会被该模式忽略的主体、音频或视频参考时，沿用当前 ModeResolution.warning 机制，明确列出忽略内容；不允许静默丢失引用。

### 3.3 策略投影规则

完善现有 GenerationStrategy.for_shot_mode 或其内部纯函数，统一按以下规则生成 effective strategy：

- Ref2VA：保留用户选定的 Ref2VA 变体、accelerator、二次精修、高清后处理及经验证兼容的 LoRA。
- I2VA / FL2VA：映射到 FL2VA_VARIANT_ID；使用独立 FL2VA accelerator 配置或当前默认方案；保留经目标变体兼容性验证的高清后处理。
- 二次精修 / LMS 当前只支持 Ref2VA。若项目基础策略开启二次精修，而某镜自动或手动路由到 I2VA / FL2VA：不得把整批任务阻断，也不得静默伪装成已执行。该镜 effective strategy 将该能力标记为未应用，并写入明确的 excluded_features / warnings，说明当前 FL2VA 模式不支持该能力；Ref2VA 镜头继续正常使用 LMS。
- 风格 LoRA 必须在模式裁决后，按本镜实际 variant_id 校验。目标变体不支持的显式 LoRA 选择，给出具名阻塞，不静默删除。
- Motion LoRA 等只在 Ref2VA 支持的能力，若本镜为 FL2VA，应在逐镜策略摘要中明确标记未应用；不得把它显示为已生效。
- RelayVSR X2 等经当前能力目录确认跨模式可用的后处理，继续复用现有能力门禁和执行链。
- 不能为了保持两种模式的策略字段完全相同而强行把不支持的节点塞入工作流。

策略投影不是第二个模式裁决口。它只接收已经确定的 Ref2VA / I2VA / FL2VA，并据此映射权重和能力。

## 4. 逐镜执行合同与冻结规则

### 4.1 七阶段导演包

在现有 shot manifest 中增加一个只读、不可独立编辑的 generation 执行快照，建议结构如下。若本地代码已有等价结构，必须复用现有结构，不得再增加第二份。

- mode：本镜最终生成模式。
- mode_resolution：完整 ModeResolution，包括 source、reason_code、reason、warning、帧素材 ID、continuity 标记。
- effective_strategy：本镜策略投影后的完整 GenerationStrategy。
- effective_strategy_sha256：有效策略哈希。
- variant_id / accelerator_id：供 UI 和日志快速读取的摘要，必须与 effective_strategy 一致。
- excluded_features：本镜未应用的可选能力及原因。
- reference_manifest_sha256：本镜实际参考素材合同的哈希。
- route_schema_version：仅用于该快照字段的兼容读取；不得另建策略状态表。

generation 快照必须参与：
- DirectorPackageVersion.manifest_sha256；
- DirectorPackageEpisode.manifest_sha256；
- package scope / execution identity；
- ProductionRunBatch.input_digest 或等价幂等输入身份；
- package readiness 的一致性核验。

同一份 shot manifest 中的 generation 是唯一冻结结果。不要再向 Shot、ProductionSeriesItem 或另一个新表写一份可独立变化的 generation_mode。

### 4.2 冻结时机

新建导演包时，在素材 bindings、ShotSpec revision 和 ReferenceManifest 已确定后，逐镜调用唯一模式裁决口，随后执行策略投影，生成 generation 快照。

- package build 时 FL2VA 可用、自动规则命中：冻结 I2VA / FL2VA。
- package build 时 FL2VA 不可用、自动规则命中：按当前规则冻结 Ref2VA，并记录 FL2VA_NOT_READY_KEEP_REF2VA。
- package build 时用户显式选择 I2VA / FL2VA 但能力缺失：在包 readiness 中给出 STRATEGY_BLOCKED。
- 已冻结为 FL2VA 的包后来发现本机 FL2VA 不可用：阻塞，不得改为 Ref2VA。
- 已冻结为 Ref2VA 的包后来发现 FL2VA 已可用：仍按 Ref2VA 执行，不得重新路由。
- ShotSpec、bindings、FrameRole 或连续性来源发生变化：现有 revision/hash 机制判定 package stale，要求重新生成/确认包；不得悄悄修改已冻结合同。

### 4.3 连续性来源

模式裁决必须使用真实的连续性依赖事实，而不是“前一镜存在”这种猜测：

- 使用现有 shot_continuity_dependency_ids、previous_shot_id、previous_job_id 和 ProductionRun 自己的 passed job 归属规则。
- 包构建时可以冻结“计划依赖的来源镜头/帧角色”；真正的媒体字节仍由 Worker 在依赖通过后按现有连续性流程解析。
- 不得在 package build 阶段伪造尚未生成的前镜视频或尾帧素材。
- 不得把 unrelated latest passed job 当作连续性来源。
- same_scene_cut 继续沿用当前多个依赖槽位和真实来源规则，不转成单首帧 I2VA。

### 4.4 旧包兼容

- 历史已确认 package、已完成 run、已冻结 Job.request 一律不改写。
- 旧 package 没有 generation 快照时，按 legacy package 读取路径兼容；第一次真正创建 Job 时使用既有 make_render_request 路径裁决并将结果冻结进 Job.request，同时在 package/overview 中显示 legacy advisory。
- 不得为了补 generation 快照而自动重写旧 package.manifest 或其 hash。
- 新 package 必须有完整逐镜 generation 快照；缺失时不能被当作新合同的 READY。

## 5. 七阶段生产链路改造

### 5.1 package.py：唯一逐镜预检与冻结

改造 backend/shine/director/package.py：

1. 在 build_package 构建 shot manifest 时，使用当前包的素材绑定和 shot spec，构建与 services.make_render_request 一致的 ReferenceManifest。
2. 提取前镜可见人物、continuity dependency、first_frame / last_frame、audio/video/subject 引用事实。
3. 使用当前 fl2va_machine_readiness 结果（每次 package build 尽可能只读取一次）调用 resolve_shot_generation_mode。
4. 调用策略投影函数，得到本镜 effective strategy。
5. 按有效策略调用 strategy_blockers，并按本镜实际模式调用统一 compile_h3_graph 做预检；不得再把所有镜头固定编译为 compile_h3_ref2va_graph。
6. 将 mode_resolution、effective strategy、hash、variant、accelerator、excluded_features 写入该 shot 的现有 manifest。
7. 让 package readiness 读取并校验已冻结 generation，不重新调用自动路由覆盖原结论。
8. 删除 Ref2VA-only 的 REQUIRED_GENERATION_MODE 旧阻断。无参考的 T2VA 仍按现有规则拒绝；有合法素材的 I2VA/FL2VA 不得被当成无参考 T2VA。

### 5.2 services.py：统一单镜请求创建顺序

改造 backend/shine/services.py 的 make_render_request：

1. 先完成当前镜头 ReferenceManifest 和连续性参考投影。
2. 先调用唯一模式裁决口，得到 mode_resolution。
3. 根据 mode_resolution 调用策略投影，生成 effective strategy。
4. 对 effective strategy 执行 strategy_blockers、LoRA 兼容性与图编译。
5. 以实际 mode 编译 compile_h3_graph，生成实际 graph hash。
6. RenderRequest 冻结 generation_mode、effective strategy、mode_resolution、参考清单 hash 和 workflow_profile_hash。
7. 不允许先校验 Ref2VA 基础策略，再在后面把它改成 FL2VA；也不允许校验通过后未经目标变体核验就保留 LoRA。
8. 对导演包派发的内部请求，支持传入 package 已冻结的 generation 合同；传入时只验证合同与当前 ShotSpec/reference hash 一致，不重新自动路由。
9. 普通单镜 API / 普通 ProductionSeries 没有 package 冻结合同的，仍在请求创建时调用唯一裁决口，并把结果冻结到 Job.request。

### 5.3 runner.py + production_series.py：贯通首镜、后续镜、恢复与重试

改造 backend/shine/production/runner.py 与 backend/shine/comfyops/production_series.py：

- _create_series_for_batch 从 DirectorPackage 的 shot manifest 读取当前批次每镜 generation 合同。
- 创建 ProductionSeries 时，series.generation_strategy 仍保存项目级基础策略模板，不得被第一镜 effective strategy 覆盖。
- 首镜 Job 创建时，runner 将该镜冻结合同交给 create_series/create_render_job；这是内部调用参数，不写入新表。
- 后续镜头由现有 ProductionSeries Worker 创建时，通过现有 ProductionRunBatch → ProductionRun → package_id 关系，读取同一份 package manifest 中对应 shot_id 的 generation 合同。
- _create_body 不再把 series.generation_strategy 原样当作每镜最终策略；它必须先取得当前 shot 对应的冻结合同。
- 跨批次、跨集、Worker 重启、series 恢复、单镜重试、未提交任务重建，都必须通过同一个 frozen-shot-generation accessor 读取合同。
- 无法找到 package route 时，只有 legacy package 才允许回退到旧的请求创建路径；新 package 缺合同必须具名阻塞。
- 不得为保存逐镜路由而给 ProductionSeriesItem 增加新列；不要新建 ShotStrategy 表。
- ProductionRunBatch.input_digest / idempotency 输入必须包含逐镜 generation hash，避免同一镜头素材不变但策略不同却复用旧批次。

### 5.4 Worker：只执行，不重新路由

改造 backend/shine/worker.py：

- Worker 只认 Job.request 已冻结的 generation_mode、effective strategy、reference manifest 和 workflow_profile_hash。
- Worker 不调用 resolve_shot_generation_mode，不根据当前 FL2VA 是否可用重新选模式。
- Worker 可调用现有 strategy_blockers 对冻结有效策略做一次当前机器可执行性核验；能力缺失则具名阻塞，不得替换 variant 或 accelerator。
- 按 request.generation_mode + request.strategy 编译 compile_h3_graph，并校验 graph hash / checkpoint identity。
- 保留现有 prepare_renderer_unet_family、free_models、显存决策、GPU lease、submit intent、attempt 和 UNKNOWN 恢复语义。
- 不允许一个 shot 的有效策略泄漏给 ProductionSeries 的下一镜。

## 6. 四阶段策略对齐

四阶段当前已将逐镜 mode_resolution、generation_mode、variant_id、accelerator_id、frame_roles、continuity 标记写入现有 M4ExecutionSnapshot.items_json。本轮以此为基础做策略语义对齐，不复制七阶段的 package 数据库结构。

改造范围：
- backend/shine/manual4/comfy/h3_adapter.py
- backend/shine/manual4/production/service.py
- backend/shine/manual4/worker.py
- frontend/src/manual4/pages/ScheduleProduceStagePage.tsx

要求：

1. 继续使用共享 resolve_shot_generation_mode；不得另写四阶段专属自动路由规则。
2. 逐镜 mode 裁决后，调用与七阶段相同的策略投影语义，生成实际 variant、accelerator 和可选能力清单。
3. 修正当前“批次中出现一镜 FL2VA 且项目开启 second_pass 就阻断整个 snapshot”的行为。二次精修仅 Ref2VA 支持；Ref2VA 镜头继续使用，I2VA/FL2VA 镜头在逐镜合同中标记未应用及原因，不阻断其他独立镜头。
4. LoRA 兼容性按逐镜有效 variant 检查；不支持的用户显式 LoRA 选择给出具名阻塞，不静默丢弃。
5. M4ExecutionSnapshot.items_json 继续是唯一逐镜快照，不增加新表或新列。
6. Worker 继续按 snapshot item 的 generation_mode、variant_id、accelerator_id 编译；不重新路由。
7. 对历史 snapshot 保持兼容，不改写已运行的旧 snapshot。

## 7. H3 提示词与导演表达收束

### 7.1 当前成果不重建

当前 main 已有以下能力，本轮不得另建平行系统：

- SceneStage / SceneShotBoard 的可见人物与分镜信息。
- ShotSpec 的 characters、blocking、timeline、InternalCut、TemporalBeat 等结构。
- continuity_engine 对人物可见范围、空间关系、前后镜连续性和硬/软约束的整理。
- H3PromptCompiler 2.22.0 的唯一提示词输出。
- ShotSpatialPromptInspector 的只读提示词与空间事实检查。

本轮先审计这些能力在最终 H3 prompt 中的真实落地结果；若现有实现已经满足要求，不得为了“优化”而重复实现。

### 7.2 控制原则：硬事实少而准，镜头表达交还 H3

提示词不能因为工程约束不断累积而变成机械的动作说明书。需要坚持：

**硬事实（不可被 H3 改写）：**
- 当前镜头实际可见的人物，不是整集全部人物。
- 当前镜头不应出现的人物，不得因为是主角或有对白就自动进入画面。
- 人物身份、服饰、主素材身份。
- 已明确的空间关系、阵营归属、远近关系、队列/阵型、人物左右位置等物理事实。
- 已冻结的动作主体、时间顺序、首尾帧和连续性依赖。
- 对白内容与说话人身份；但说话人不等于必须在画面中出现。

**软表达（尽量交给 H3）：**
- 具体镜头语言、景别、构图细节、摄影机运动路径。
- 表演节奏、面部微表情、身体细节和非关键环境动态。
- 在不破坏硬事实的前提下的电影化调度与运动幅度。

不得为了控制镜头而在同一 prompt 中重复堆叠多个互相竞争的“必须/禁止/严格锁定”句子。一个物理事实只在唯一权威字段表达一次，由 H3PromptCompiler 统一转成 H3 语言。

### 7.3 必须覆盖的真实问题

本轮真实 H3 A/B 验收必须覆盖用户反馈的两类失败：

1. 两军交战的全景镜头，双方军阵距离过近、将领和士兵混成一团。应按分镜中的阵营、空间区域和 DistanceBand 保留真实战场纵深；不得为了把所有人物放进一张画面而压缩两军距离。
2. 镜头不应出现的主要人物被自动塞入当前镜头。应以当前镜头的 visible subjects / blocking 为准；对白说话人、上一镜角色或整集主角不能自动变成当前镜头的可见人物。

同时覆盖：
- 空镜不能凭空补入人物或不存在的建筑结构。
- 同一镜中人物身份、性别、服饰不能在镜头尾部发生突变。
- 同一连续镜头的左右关系、阵营位置、首尾帧和空间轴线不能无依据翻转。
- 摄影机推拉摇移必须有可解释的运动目标和连续路径，不能从地面/墙体中生成角色。
- 旁白、外语和非预期对白不能因镜头路由或 prompt 重构重新出现。

### 7.4 编译器修改边界

- 以 H3PromptCompiler 2.22.0 为基线；先用现有 Inspector 找出事实重复、互相冲突或把软表达写成硬门禁的句子。
- 只有真机 A/B 证明当前 compiler 仍有明确缺陷时，才允许修改现有 H3PromptCompiler 并升级版本；不得直接覆盖 2.22.0 历史版本。
- 新版本必须保留历史版本逐字节回放能力，增加对应 compiler regression tests。
- Ref2VA / I2VA / FL2VA 的提示词投影必须严格匹配实际参考槽位：I2VA 只能使用首帧；FL2VA 必须明确首帧与尾帧；Ref2VA 保留完整合法多参考槽位。
- 不得在 FL2VA prompt 中遗留悬空 Subject / Audio / Video 标签；也不得为了去除标签而丢弃 Ref2VA 的合法人物或音频信息。
- 不新增“全片一致性引擎”、新 prompt IR、新规则包执行器或第二套 prompt inspector。

## 8. UI 与用户体验

只在现有入口展示逐镜策略，不增加新页面和新操作入口。

### 七阶段

- ShotEditors 保留现有 Auto / Ref2VA / I2VA / FL2VA 单镜覆盖。
- 模式徽章旁显示实际权重、加速策略、自动/手动来源和 reason。
- 当二次精修、LoRA 或 Motion LoRA 在该模式下不适用时，显示逐镜原因，不显示为已启用。
- DirectorShootPanel 的策略说明应明确：用户选择的 Ref2VA 变体/加速方案用于 Ref2VA 镜头；I2VA/FL2VA 镜头由分镜路由映射到现有 FL2VA 权重与对应加速方案。
- DirectorPackage / ProductionRun 摘要可查看每镜实际 mode、variant、accelerator 和 warnings；只读展示冻结合同。

### 四阶段

- 复用 ScheduleProduceStagePage 现有逐镜 mode 和 mode_resolution 展示。
- 在同一处补充实际 variant、accelerator、二次精修是否应用及原因。
- 不增加新的模型选择页或逐镜重复配置表单。
- 用户只需在分镜阶段设置必要的模式覆盖和素材帧角色；其他策略由现有路由和策略模板自动映射。

## 9. 具体建设阶段

### M0：只读基线核验

- 读取 AGENTS.md、docs/AGENTS_HISTORY.md 对应章节。
- 核对本地 main 与方案基线差异；若本地 main 已有等价实现，复用，不重复建设。
- 对照本方案第 1 节逐条验证当前缺口。
- 输出简短的实际文件清单、调用链图和需要修改/无需修改的模块。
- 不跑全量回归，不修改代码。

### M1：逐镜策略投影合同

范围：
- shine/strategy.py
- shine/h3/mode_policy.py（仅在确有缺陷时修改；优先保持当前裁决规则）
- services.make_render_request 的策略顺序
- 对应策略和模式测试

交付：
- 一个模式裁决口。
- 一个模式到 effective strategy 的纯投影函数。
- 先裁决 mode，再投影 strategy，再执行 blockers / LoRA / graph compile。
- second_pass、LoRA、Motion LoRA、upscale 的逐镜应用/未应用语义统一。
- 不增加持久化状态和 UI 入口。

M1 专项测试完成后再进入 M2；只跑 M1 对应测试。

### M2：七阶段导演包冻结与生产贯通

范围：
- director/package.py
- production/runner.py
- comfyops/production_series.py
- services.py
- worker.py
- DirectorPackage / ProductionRun 相关 API 与测试

交付：
- package build 为每镜冻结 generation 合同。
- package readiness 按冻结模式和有效策略预检，不再 Ref2VA-only。
- package/episode/run/batch 的 hash 与幂等输入包含逐镜策略合同。
- runner 首镜、series 后续镜、跨批次、跨集、重启、重试统一读取 package 中的同一份逐镜合同。
- Job.request 保存实际模式、有效策略、mode_resolution、参考 manifest hash 和图 hash。
- Worker 只执行冻结结果，不重新路由。
- 历史 package / 旧 Job.request 保持兼容。

M2 专项测试完成后再进入 M3；只跑 M2 对应测试。

### M3：四阶段策略对齐、UI 与最终验收

范围：
- manual4/comfy/h3_adapter.py
- manual4/production/service.py
- manual4/worker.py
- ShotEditors.tsx
- DirectorShootPanel.tsx
- ScheduleProduceStagePage.tsx
- 必要的 api.ts 类型和测试

交付：
- 四阶段使用相同策略投影语义。
- 移除“一个 FL2VA 镜头导致整个批次因 LMS 被拒绝”的旧行为，改为逐镜未应用说明。
- UI 只读展示实际 mode / variant / accelerator / excluded_features。
- 现有 ShotSpatialPromptInspector 继续工作，不另建检查器。
- 完成 M1/M2/M3 专项测试后，最后只运行一次后端 8 分片全量回归、前端全量检查与构建。

### 真机艺术 A/B（M3 代码验收后）

- 使用 RTX 5080 16GB 开发机，在隔离测试根和隔离 DataDir 运行。
- 不触碰日常数据目录，不在仓库根或模型目录创建测试副本。
- 至少准备一组 Ref2VA 战场镜头、一组 I2VA 空镜、一组 FL2VA 首尾帧镜头，以及一组混合 Ref2VA → I2VA → Ref2VA 序列。
- 战场镜头至少包含双方阵营远距离全景、单方将领近景、非当前镜头角色不入画的镜头。
- 固定参考素材、分辨率、时长和 seeds，至少 3 个 seeds；记录每镜实际 mode / variant / accelerator / graph hash。
- 输出接触表、逐镜目视结论、FFmpeg 全解码结果、耗时、显存峰值与 OOM 记录。
- VLM / ASR 尚未校准时只作为辅助观察，不作为硬通过门槛。
- 不得宣称已验证 RTX 4070 / RTX 5090。

## 10. 模块改造清单与边界

| 模块 | 本轮职责 | 不允许做的事 |
|---|---|---|
| shine/h3/mode_policy.py | 唯一逐镜模式裁决 | 再建一个 router |
| shine/strategy.py | 模式到有效策略的确定性投影 | 让策略函数重新判断剧情模式 |
| shine/services.py | 统一单镜请求创建顺序 | 第二套请求编译链 |
| shine/director/package.py | 逐镜合同冻结、预检、readiness | 继续 Ref2VA-only 检查 |
| shine/production/runner.py | 从 package 读取批次逐镜合同 | 自行重新计算 mode |
| shine/comfyops/production_series.py | 首镜/后续镜/重试读取同一冻结合同 | 将第一镜策略污染整个 series |
| shine/worker.py | 验证并执行 Job.request 冻结策略 | 重新路由或静默换权重 |
| shine/foundation/h3.py | 唯一 H3 编译/执行门面 | 新执行器或新工作流 |
| shine/comfy/graph_compiler.py | 现有 Ref2VA/FL2VA 图编译 | 新增 Hybrid 图 |
| shine/manual4/* | 复用逐镜路由与策略快照 | 另建四阶段路由规则 |
| shine/agents/* / h3/compiler.py | 审计和最小化提示词冲突 | 新建 Agent / Prompt IR / 全片引擎 |
| ShotEditors / DirectorShootPanel | 显示逐镜有效策略 | 第二个策略配置入口 |
| ScheduleProduceStagePage | 显示四阶段逐镜执行合同 | 新的配置页或重复表单 |
| ShotSpatialPromptInspector | 继续只读展示事实与提示词 | 变成第二个裁决器 |

## 11. 测试矩阵

### 11.1 模式裁决与策略投影

- 空镜单场景底图 → I2VA + FL2VA 权重 + 单首帧图。
- 显式首尾帧 → FL2VA + FL2VA 权重 + 双帧图。
- 安全 last_frame 续镜、无新人物 → I2VA；有合法尾帧目标时 → FL2VA。
- same_scene_cut → Ref2VA。
- 新入画人物、Subject / Audio / Video 参考 → 自动保持 Ref2VA。
- FL2VA 未就绪时自动路由 → Ref2VA，并有 FL2VA_NOT_READY_KEEP_REF2VA 原因。
- 用户显式选 FL2VA 但权重/节点/首尾帧缺失 → 具名阻塞，不降级。
- I2VA/FL2VA 不会带入音频、视频、Subject 参考的悬空标签。
- Ref2VA 镜头保留原人物、音频、视频合法参考。
- Ref2VA / FL2VA 策略投影后，variant、accelerator、second_pass、LoRA、upscale 语义正确。

### 11.2 七阶段导演包与 ProductionRun

必须新增端到端混合序列：

- Shot 1：多人/战争复杂镜头，Ref2VA。
- Shot 2：纯空镜，I2VA。
- Shot 3：显式首尾帧过渡，FL2VA。
- Shot 4：带新入画人物或音色参考的连续镜头，Ref2VA。

断言：
- package manifest 中四镜各有正确且唯一的 generation 合同。
- package readiness 不再拒绝合法 I2VA / FL2VA。
- 每镜 Job.request 的 generation_mode、variant_id、accelerator_id 与 package 快照完全一致。
- 第一镜与后续镜、跨 batch、跨 episode、Worker restart、retry 均不发生策略串镜。
- package build 时 FL2VA ready，后续机器能力变缺失：具名阻塞，不改用 Ref2VA。
- package build 时 FL2VA 未 ready，自动路由已冻结 Ref2VA；后续能力变 ready 也不改变已确认包。
- package / batch 幂等 hash 包含逐镜 generation hash。
- 旧 package / 旧 series / 旧 Job.request 兼容，不改写历史快照。
- Worker 只执行冻结的 request，不调用模式裁决函数。

### 11.3 可选策略与四阶段

- 混合模式且 second_pass enabled：Ref2VA 镜头正常执行 LMS；I2VA/FL2VA 镜头明确记录未应用原因，整批不被阻断。
- 目标模式不支持的显式 LoRA：具名阻塞，不静默丢弃。
- 支持跨模式的 upscale 继续有效；不支持的能力必须如实说明。
- 四阶段 snapshot 的 mode / variant / accelerator / mode_resolution 与七阶段投影规则一致。
- 四阶段 Worker 只按 snapshot 执行，不重新路由。
- 四阶段旧 snapshot 回放兼容。

### 11.4 提示词与艺术验收

- 战场全景：双方阵营保持足够远的空间间隔、队形和纵深，不压缩为脸对脸。
- 将领近景：只出现该镜头需要的角色，不因其为主要人物而自动塞入其他人物。
- 非画内说话人：对白保留，但人物不被强制放入画面。
- 空镜：无额外人物，不补出参考图不存在的建筑结构。
- 同一人物：镜头内不变性别、不变脸、不突变服饰。
- 连续性：首帧/尾帧、左右站位、阵营方向与空间轴线可追溯。
- 镜头运动：推拉摇移符合物理路径，不从地面或墙体长出角色。
- 音频：不出现旁白乱入、外语乱入或无对白镜头意外说话。
- H3PromptCompiler 历史版本回放测试通过。

## 12. 回归命令与节奏

必须遵循仓库 AGENTS.md 和本机 AGENTS.local.md 的测试根、隔离数据、清理和日常数据保护规则。

- M1：只跑 M1 专项测试，不跑全量 8 分片。
- M2：只跑 M2 专项测试，不跑全量 8 分片。
- M3：只跑 M3 专项测试，不跑全量 8 分片。
- M1/M2/M3 合拢后，后端 8 分片全量回归只跑一次。
- 前端最终执行 npx tsc --noEmit、npx vitest run --no-file-parallelism、npm run build。
- 后端执行 ruff check shine tests。
- 若改动 Worker / gates / repair engine，补跑 AGENTS.md 指定的 offline_e2e.py。
- 若改动 Copilot 可发现动作、权限或知识合同，执行现有 generate_shine_copilot_contracts.py --check 和 generate_copilot_knowledge.py --check；没有变化则不做无意义同步。
- 所有测试产物写入 <测试根>，不读写 <日常数据目录>。
- 真机隔离栈完成后按 AGENTS.md §6.4 清理；验收报告 Markdown 入库 docs，MP4、截图、CSV、日志和 JSON 留本机 acceptance evidence。

## 13. 验收标准

全部满足才算本轮完成：

1. 只使用 Ref2VA INT8 与 FL2VA INT8 两套现有权重，没有 Hybrid 或第三套权重。
2. resolve_shot_generation_mode 仍是唯一模式裁决口。
3. GenerationStrategy 的逐镜策略投影只负责映射，不重新判断 mode。
4. 七阶段新导演包为每镜冻结有效 mode、variant、accelerator、策略 hash 和原因。
5. package readiness 能正确接受合法 I2VA / FL2VA，不能再以 Ref2VA-only 旧逻辑拒绝。
6. 七阶段 ProductionRun / ProductionSeries / Worker 全链路按包冻结结果逐镜执行。
7. 后续镜、跨批次、跨集、重启、重试无模式漂移、无策略串镜。
8. 四阶段使用同一投影语义，保留现有 ExecutionSnapshot，不增加表/列。
9. second_pass、LoRA、Motion LoRA、upscale 的逐镜生效/未应用情况清晰、无静默丢失。
10. Worker 不重新路由，不静默切换权重，不新增执行器。
11. 当前 M1/M2/M3 可见人物、空间与 Inspector 测试全部保留并通过。
12. 战场远近、角色入画、空镜、连续性、旁白/外语等真实 H3 艺术验收有逐镜证据。
13. 后端 8 分片最终回归一次全绿，前端全量检查与构建通过。
14. 无新增数据库迁移、无第二套状态、无新页面、无新基础配置阻滞。
15. 报告明确区分自动化测试、RTX 5080 真机测试、主观艺术验收和未验证设备边界。

## 14. 交付文档

建设完成后新增一份 Markdown 验收报告，至少记录：

- 实际基线 commit 与本地 main commit。
- 修改文件清单与每个文件承担的唯一职责。
- M1/M2/M3 专项测试命令与结果。
- 最终 8 分片测试结果、分片日志目录和前端结果。
- 混合模式导演包的 manifest 关键字段与四镜实际路由。
- 每镜 Job.request 的 mode / variant / accelerator / graph hash 对照。
- Worker restart / retry / cross-batch 复用冻结策略的证据。
- RTX 5080 真机 A/B 的素材、seeds、接触表、FFmpeg、耗时、显存和 OOM 记录。
- 对 RTX 4070 / RTX 5090 等未实测设备明确标记“未验证”。
- 对 VLM / ASR 未校准的边界明确标记“未校准”。
- 无新增数据库迁移、无 Hybrid、无新模型下载的核验结果。

---

## 最终裁决

Shine 不需要 Hybrid 权重，也不需要第三个模型来弥补导演系统的复杂度。

Ref2VA 负责多参考、人物身份和复杂场面；FL2VA 权重通过 I2VA / FL2VA 两种输入模式，负责空镜锁图与首尾帧过渡。由分镜路由逐镜决定使用哪一种模式，再由同一个策略投影函数生成实际权重和执行策略。

本轮真正要修复的是：七阶段导演包尚未把逐镜路由冻结并贯通到后续 ProductionSeries/Worker，且 package readiness 仍残留 Ref2VA-only 旧规则；四阶段则需要统一可选策略的逐镜应用语义。

坚持一套事实、一个裁决、一个执行者。修复已有链路，不增加第二套链路。
