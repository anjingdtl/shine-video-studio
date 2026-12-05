# Shine H3 导演表达与空间调度收束建设方案 V1.0

> 日期：2026-12-05  
> 目标仓库：anjingdtl/shine-video-studio  
> 方案基线：远端 main，commit 5780d1fe1595b3a8079b97606b1a47324a0b0b52  
> 当前 H3 编译器基线：shine-h3-compiler/2.20.0  
> 建设性质：基于现有体系的第二轮收束，不新建平行导演链路  
> 本文档只提交方案，不修改 main，不包含生产代码变更。

---

## 0. 执行摘要与最终裁决

本方案吸收多个 GitHub 参考项目中值得迁移的导演交互、空间规划、提示词结构化和 A/B 验收方法，但不整体复制任何第三方项目，也不把实验性能力直接接入生产链路。

**最终架构裁决：**

1. **一套事实**：继续以现有 SceneStage、SceneShotBoard、ShotSpec、ReferenceManifest 和生产冻结快照为唯一事实来源。不得新增第二套 Scene World IR、Shot IR、独立空间数据库或重复人物清单。
2. **一个裁决**：继续由 backend/shine/agents/continuity_engine.py 中的 review_scene_board 负责分镜事实、人物可见范围、空间关系、物理状态和镜间连续性的唯一裁决。不得再增加一套 Prompt Inspector Validator、Context-IR Validator 或第二连续性引擎来决定能否落镜。
3. **一个执行者**：继续由现有 H3PromptCompiler 作为唯一最终提示词编译器，后续以 2.21.0 版本承接本方案；最终仍走现有 make_render_request、ProductionSeries、Worker 和 ComfyUI Ref2VA 执行链。
4. **先修语义，再放导演自由度，最后补可视化**：M1 修复人物可见性与画外说话者混淆；M2 收束硬约束、放宽电影表达并优化提示词编译；M3 在既有页面增加只读空间示意和提示词检查视图。
5. **不增加关键链路成本**：不增加必经 LLM、不增加本地 Qwen 调用、不增加生产门禁、不增加用户必填步骤、不增加独立工作流、不增加新的数据库表。

本次最重要的目标不是让 H3 接收更多提示词，而是让 Shine 清楚地区分：

- 故事世界中有哪些人、阵营和物理事实；
- 本镜头、当前子镜头、当前时间窗究竟允许谁出现在画面里；
- 谁只是画外说话；
- 哪些参考图只是身份或环境参考，并不意味着对应对象必须入画；
- 哪些是必须遵守的世界事实，哪些只是导演给 H3 的电影表达建议。

**世界事实必须可靠，电影表达不应被过度锁死。**

## 1. 远端 main 基线核查

### 1.1 当前主线已经具备的能力

本方案基于 2026-12-05 远端 main 的实际代码，不重新建设已经存在的能力。

| 现有能力 | 当前代码位置 | 本次处理原则 |
|---|---|---|
| 场景世界事实 | backend/shine/agents/scene_director.py：SceneStage、StageActorAnchor、FormationState | 继续作为场景级空间事实来源 |
| 场景区域与阵营 | backend/shine/schemas.py：WorldRegion、WorldFormation、FormationGap、DistanceBand、ContactStage | 继续使用现有结构，不另建世界模型 |
| 人物世界位置与状态 | backend/shine/schemas.py：WorldActor、PhysicalStateChange、ShotBlocking.state_changes | 继续由现有字段表达 |
| 镜头开场人物 | SceneSkeleton.SkeletonShot.framed_characters、ShotBlocking.placements | 收束其空值语义和下游传递 |
| 镜内切镜人物范围 | SkeletonCut.characters、InternalCut.characters | 修复“未提供”和“明确无人入画”的语义混淆 |
| 时间窗表演主体 | TemporalBeat.subjects、ActingWindowPatch.subjects | 修复显式空数组被丢弃的问题 |
| 唯一连续性裁决 | backend/shine/agents/continuity_engine.py：read_board、review_scene_board、shot_world_snapshot、previous_actor_states | 继续作为唯一裁决口 |
| 唯一提示词出口 | backend/shine/h3/compiler.py：H3PromptCompiler | 在现有编译器上升级，不新增第二编译器 |
| 参考图与同场连续性 | backend/shine/media/continuity.py | 继续沿用现有素材 lineage 和参考装配 |
| 生产执行 | 现有 make_render_request、ProductionSeries、Worker、ComfyUI Ref2VA | 不改成第三方项目的生产执行链 |

2026-12-05 的 68612ea 已将物理连续性能力推进到 H3PromptCompiler 2.20.0，覆盖场景尺度、阵营距离、人物状态继承、内切人物范围和时间窗表演主体。本方案必须从 2.20.0 继续，不得回退或重复实现。

### 1.2 当前验收证据的边界

主线已有 docs/ACCEPTANCE_20261205_PHYSICAL_CONTINUITY_IDENTITY.md。该文档记录了此前一轮全量离线回归 357 个模块、4,506 项通过、3 项跳过、8 个分片退出码均为 0；历史编译器 27 个版本 × 12 组输入共 324 组字节级回放一致。

但需要严格保留以下边界：

- 上述全量后端回归不是 5780d1f 最新提交后的最终全量结果。最新提交说明 JSON 放宽后的 43 项定向回归通过，前端 578 项通过，而最新一轮后端全量复跑按用户指示取消。
- 物理连续性真实 H3 A/B 仅使用 seed 77，样本数量有限。
- 战场远景虽然已能生成远处阵列，但两军是否始终达到指定远距离，仍未得到充分确认。
- 固定特写补拍仍未通过：人物虽然保留在画内，但镜头仍从全身推至近景。
- 同场回切的整套布景几何方向仍待复核。
- 本轮 VLM/ASR 真机校准为 BLOCKED，不能将其作为已校准的硬门禁。
- 已有技术验收通过，不等于电影艺术效果已经通过。

本次建设必须以这些真实证据为基线，不能将“代码已有字段”或“单次样片看起来正常”当成最终验收。

### 1.3 当前 main 中确认的语义风险

以下是对当前 main 源码的复核结果，不把此前讨论中的旧判断直接当成事实。

#### A. 画外说话者可能被重新解释为画内人物

涉及位置：

- backend/shine/agents/continuity_engine.py：read_board()
- backend/shine/agents/continuity_engine.py：对子镜头 in_picture 的人物范围判断
- backend/shine/agents/scene_director.py：scene_director_prompt()、skeleton_to_board_stub()
- backend/shine/agents/scene_director.py：stage_b1_dp_blocking_prompt()
- backend/shine/agents/acting_director.py：_allowed_tokens_for_shot()

当前 read_board() 中：

- beat_cast 是剧情拍点中出现的人物及台词说话者；
- placed 是 opening blocking.placements 中的人物；
- shot_speakers 是本镜 dialogue 中的非旁白说话者；
- 当前实现将 shot_speakers 并入 framed_set 和 cast；
- 当某个 sub_shot 没有 declared 或 performers 时，sub.cast 会回退到整镜 cast；
- 后续 prose 检查又将 speakers.get(position, set()) 并入 in_picture。

这与代码注释中“画外说话者不自动进入画面”的目标不完全一致。实际效果可能是：即使一个人只负责画外说话，其人物 token 仍可能被视为合法视觉人物。

同时，当前 Stage A 提示词存在 SPEAKER FOCUS LOCK：单一说话者会被强制要求成为 focus_subject；Stage B1 提示词要求 placements[] 匹配 framed_characters “and speakers”；skeleton_to_board_stub() 还存在单一说话者的确定性焦点对齐逻辑。

这些机制叠加后，会把“谁在说话”错误地推导成“谁必须出现在画面里”。

**注意：当前 main 的 skeleton_to_board_stub() 遍历 framed_characters 生成 placements，并未发现明确的 framed_characters=[] 直接回退到 beat.characters 的代码路径。真正需要修复的是说话者注入、空值语义和后续视觉名单回退，不能凭旧结论去修改不存在的回退代码。**

#### B. “明确空画面”和“字段未提供”目前容易混淆

涉及位置：

- scene_director.py：SkeletonShot.framed_characters
- scene_director.py：SkeletonCut.characters
- schemas.py：InternalCut.characters
- schemas.py：TemporalBeat.subjects
- agents/acting_director.py：_salvage_one_shot_patch()、apply_shot_patch()
- continuity_engine.py：read_board()

当前若干字段以 default_factory=list 初始化，并在空列表时被序列化省略或在合并时仅通过 truthy 判断保存。

因此下列语义可能无法可靠区分：

- AI 没有提供字段，属于旧数据或未表达；
- 导演明确要求这个画面没有人物；
- 内切后的画面与开场人物相同；
- 时间窗只表现环境、天气、军阵或道具，没有人物执行动作。

特别是 read_board() 在没有 declared/performers 时回退到整镜 cast，会让明确空范围重新扩张为整镜人物名单。

#### C. 电影表达类规则存在硬门禁化风险

当前 continuity_engine.py 的 refusal rules 中存在：

- SPEAKER_NOT_PRIMARY_FOCUS
- MISSING_REVERSE_ANGLE_COVERAGE
- STAGING_BACK_TO_OPPONENT
- CAMERA_MOVE_WITHOUT_MOTIVE
- CAMERA_PROSE_MISMATCH
- CAMERA_MOVE_IN_CUT_SEGMENT
- AXIS_ORDER_FLIPPED
- AXIS_FACING_REVERSED

其中一部分是客观物理冲突，一部分是摄影风格或导演偏好。不能全部使用同一强度的拒绝机制。

例如：

- 每个说话者都必须有专属反打镜头，不是物理事实；
- 单一说话者必须成为焦点，不适用于画外说话、旁听、环境声和反应镜头；
- 每个场景都要交替反打，不是所有影片类型的必然要求；
- 摄影机运动缺少一句 motive，可能是提示词表达不完整，但不必因此阻断整集分镜；
- 摄影机跨轴可能是错误，也可能是明确的导演设计。

真正需要硬拒绝的是人物身份、世界位置、阵营距离、物理状态、镜头可见名单和对白事实的矛盾，而不是导演没有采用某一种常见摄影套路。

#### D. SceneSpatialLayout 与 SceneStage 存在重复字段

当前 SceneSkeleton 同时持有 scene_stage 和 spatial_layout；SceneSpatialLayout 包含 landmarks、initial_positions、establishing_anchor_shot_id，而 SceneStage 已经持有同类字段。

这会造成两个对象都可能表达同一套空间事实的风险。

本方案要求以 SceneStage 为唯一权威来源。SceneSpatialLayout 只保留兼容读取/转换职责，后续不再作为第二份可独立修改的场景空间事实。

#### E. FormationGap.note 尚未形成稳定的提示词闭环

当前 continuity_engine.english_prose_fields() 会检查 FormationGap.note 的英文内容，但 H3PromptCompiler._world_sentences() 主要使用 gap.band 和 gap.target 组织距离描述，没有消费 note。

处理原则：

- 若 note 能提供有价值且不与结构化距离重复的定性说明，可作为可选短语进入编译；
- 若 note 只是重复“远、很远、接近”等已有 band 信息，不重复输出；
- 不允许因为 note 未填写而阻断生产；
- 不允许把 note 变成第二套距离事实来源。

#### F. Subject 参考定义可能被理解为“必须每帧出现”

当前 H3PromptCompiler._subject_definitions() 和 _retention() 有“same person ... in every frame”一类表达。

其原意是保持人物身份和外观，但模型可能将其理解为该 Subject 必须在每帧持续可见。

必须明确：

**Subject 参考只定义身份、面容、发型和服装；人物是否出现，由当前镜头/子镜头的可见名单决定。人物不在画面时，不要求模型把他补入画面。**

## 2. 参考 GitHub 项目内化决策

本次采用“吸收设计模式，不复制整套产品”的原则。

| 参考项目 | 值得吸收的机制 | 在 Shine 中的落点 | 不直接采用的部分 |
|---|---|---|---|
| hollisorg/iv-studio | 逐镜导演、场景空间规划、人物朝向/视线/移动路线、摄影机位置与连续性审查 | 现有 SceneStage/ShotSpec 的派生空间视图；既有镜头详情与分镜检查视图 | 不引入第二套场景数据模型、独立 3D 引擎或另一套镜头裁决链 |
| T8mars/comfyui-minimax-h3-prompt-enhancer-T8 | Spatial Marker Canvas、Prompt Inspector、结构化提示词检查、A/B 对照思路 | 现有镜头详情中增加只读空间示意和提示词检查面板 | 不默认启用实验性 Combat Camera；不把本地 Qwen 或额外增强 LLM 放入必经生产链；不复制第二套 Quality Pipeline |
| ruashots/open-h3-ir | 结构化 H3 输入、IR 与编译器分层、确定性校验 | 内化字段边界、编译前后检查和来源追溯；继续由 Shine 自己的 ShotSpec 与 H3PromptCompiler 承担 | 不把 OpenH3-IR 宣称为 MiniMax 官方 Context-IR；不直接接入其独立编译器作为第二出口 |
| ruashots/ComfyUI-OpenH3-IR | ComfyUI 侧结构化输入和本地编译适配思路 | 仅借鉴其节点输入/输出契约与验证思路 | 不新增另一套 ComfyUI 工作流或第二个 H3 提示词提交路径 |
| BMB12d3/minimax-h3-prompt-composer | Shot/time builder、Camera Builder、Visual Camera Planner、Media Bank、参考素材路由 | 将镜头时长、摄影机意图、参考素材绑定映射到现有 ShotSpec、ReferenceManifest 和镜头详情 | 不新建独立 Media Bank、Camera Planner 数据库或第二套 Shot Builder |
| changji-ai/ChangJi | 单一结构化 Shot Table 的组织方式 | 继续以一张权威镜头表驱动 UI、编译和验收 | 不引入其独立应用架构或额外状态存储 |
| zh683/narrascape | 本次报告未形成足以支持直接迁移的独立代码级结论 | 暂不列入本轮建设范围 | 不为“参考项目数量”而增加依赖 |
| OpenMovieLabs/OpenMovie | 本次报告未形成足以支持直接迁移的独立代码级结论 | 暂不列入本轮建设范围 | 不引入未经证明的模块或工作流 |

参考仓库：

- https://github.com/hollisorg/iv-studio
- https://github.com/T8mars/comfyui-minimax-h3-prompt-enhancer-T8
- https://github.com/ruashots/open-h3-ir
- https://github.com/ruashots/ComfyUI-OpenH3-IR
- https://github.com/BMB12d3/minimax-h3-prompt-composer
- https://github.com/changji-ai/ChangJi
- https://github.com/zh683/narrascape
- https://github.com/OpenMovieLabs/OpenMovie

**许可证边界：**本方案只内化设计思路和可验证的工程模式，不复制第三方源码。若后续确需复用代码，必须先对具体仓库、固定 commit、LICENSE、依赖传染性和分发方式做独立审查。不能仅凭仓库公开可见就视为可复制、可商用或可合并。

## 3. 本次建设目标与明确不做事项

### 3.1 建设目标

1. 明确区分剧情参与者、画面可见人物、画外说话者和参考素材。
2. 明确区分“字段未提供”和“导演明确要求空画面”。
3. 确保人物在同一镜头内、镜间和内切后身份不变；画外人物仍保留其世界状态，但不被强行放进画面。
4. 确保两军距离、阵营区域、接触状态、人物世界位置等事实不被摄影机景别改变。
5. 将摄影机语言、反打覆盖、镜头变化和表演方式从默认硬约束降为按镜头目的选择性注入的软建议。
6. 在现有页面中提供空间关系和提示词来源的可读视图，减少用户只能靠看长提示词排查问题的情况。
7. 以固定参数、多 seed、盲评和哈希记录形成可重复的真实 H3 A/B 验收。

### 3.2 明确不做

- 不新增 SceneWorldEngine、ShotIRService、DirectorAgentV2 或独立 ContinuityEngine。
- 不新增数据库表或平行状态字段来同步现有数据。
- 不新增必经 LLM、第二次提示词增强调用或本地 Qwen 运行时依赖。
- 不新增独立的 H3 Prompt Composer 或第二个 ComfyUI 工作流。
- 不新增强制空间画布填写步骤，不改变七阶段/四阶段的整体入口和生产顺序。
- 不新增生产前小样、审片校准或第二套质量门禁。
- 不把所有剧情人物、所有说话者、所有参考 Subject 默认塞进每个镜头。
- 不要求每个说话角色必须有反打镜头。
- 不以数值坐标伪造精确空间，不将自然语言估计伪装成真实米数。
- 不接入官方 MiniMax Context-IR 以外的服务并声称两者等价。
- 不改变 MiniMax-H3 Ref2VA 是唯一视频生成核心的规则。

## 4. 统一事实结构：复用现有字段，不再造 IR

### 4.1 逻辑视图定义

为了便于 Agent、编译器、UI 和测试理解，本方案定义一份**派生语义视图**，但它不是新的持久化 IR，也不新增数据库表。

| 逻辑概念 | 唯一事实来源 | 语义 |
|---|---|---|
| beat_cast | SceneBeat/scene beats | 本段剧情涉及的人物，包括说话者；不代表他们都在画面中 |
| visible_subjects | opening framed_characters/placements、InternalCut.characters、TemporalBeat.subjects | 当前画面或时间窗允许出现/执行动作的人物 |
| offscreen_speakers | dialogue.speaker_id 与当前 visible_subjects 的差集 | 有对白或声音，但不属于当前画面人物 |
| reference_assets | ReferenceManifest | 可供身份、环境、道具、声音或运动参考的素材；不代表必须入画 |
| world_anchors | SceneStage.landmarks、regions、formations | 场景固定地标、区域和群体 |
| actor_positions | SceneStage.actors、ShotSpec.world、blocking.state_changes | 人物在故事世界中的位置、姿态、朝向和道具状态 |
| formation_states | SceneStage.formations、ShotSpec.formation_states | 阵营/群体的位置、距离和接触阶段 |
| camera_intent | DirectedCamera/ShotSpec.camera | 景别、角度、构图、镜头运动和摄影意图，默认是软建议 |
| hard_facts | 已冻结的身份、可见名单、世界区域、距离、物理状态、对白和素材绑定 | 只有这些客观事实参与硬裁决 |

所有逻辑视图均由现有事实实时派生。派生视图不落库、不单独编辑、不建立第二份人物名单。

### 4.2 空值语义采用三态

必须明确区分：

- None：字段未提供，通常代表历史记录、旧版本或未声明；
- []：导演明确声明为空；
- [A, B]：导演明确声明名单为 A、B。

建议在现有模型上调整，不新增第二个可见人物字段。

| 字段 | None 的含义 | [] 的含义 | 非空列表的含义 |
|---|---|---|---|
| SkeletonShot.framed_characters | 旧数据/未声明；兼容读取 | 开场画面明确无人 | 开场画面明确只显示名单人物 |
| SkeletonCut.characters / InternalCut.characters | 旧数据/未声明；兼容时继承开场画面范围 | 切镜后明确无人 | 切镜后画面只显示名单人物 |
| TemporalBeat.subjects | 旧数据/未声明；按旧记录兼容解释 | 当前时间窗无人执行人物动作 | 当前时间窗只有名单人物执行动作 |

新生成数据必须显式提供：

- Stage A 对每个 shot 提供 framed_characters；
- Stage A 对每个 internal cut 提供 characters；
- Stage B2 对每个时间窗提供 subjects。

新生成的空镜必须明确输出 []，不得省略后让服务端猜测。

实现上可使用可空列表字段、model_fields_set 或生成结果的字段存在性检查区分 None 与 []。必须确认 parse_with_salvage、Pydantic model_dump、数据库 JSON、Stage C 合并和历史任务读取全链路保留这一差异。

序列化规则调整为：只省略 None，不省略显式 []。历史 JSON 缺少字段时仍读取为 None，不批量改写历史 ShotSpec。

### 4.3 画外说话者规则

对白 speaker 只属于声音事实：

- dialogue.speaker_id 决定谁说话；
- visible_subjects 决定谁在画面中；
- 两者不再自动互相补全；
- 画外说话者不得自动进入 blocking.placements；
- 画外说话者不得自动进入内部切镜的 characters；
- 画外说话者不得自动进入时间窗 subjects；
- 画外说话者不得成为 H3 视觉 prose 的合法人物 token，除非本画面明确将其列入可见名单；
- 画外说话仍可通过现有对白、音色和声音参考链表达，沿用已有闭嘴/非口型规则。

例如：镜头拍摄将领特写，另一位将领在画外说话。画面中只能出现特写将领；另一位将领可以正常发声，但不因此进入画面。

### 4.4 参考素材不等于入画名单

ReferenceManifest 中的 Subject/Picture/Video/Audio 只表示素材的用途和语义。

- Subject：定义身份，人物出现时保持面容、发型、年龄感和服装一致；
- Picture：定义环境、道具、构图或指定帧参考；
- Video：定义运动、衔接或空间记忆；
- Audio：定义音色或非语言声音。

参考素材不得反向扩大 visible_subjects。素材可用不代表该人物必须在本镜出现。

## 5. M1：人物可见性与空画面语义修复（P0）

### 5.1 Stage A：只输出真实可见名单

修改 scene_director.py 中 Stage A 的结构契约和提示词：

- framed_characters 必须显式输出；
- [] 表示空镜或无人入画；
- 不允许通过 beat_cast 自动补齐画面人物；
- 说话者不自动成为可见人物；
- 每个 internal_cuts[].characters 必须给出切镜后完整可见名单；
- [] 表示切镜后明确空画面，不再表示“与开场人物相同”；
- 若切镜后人物与开场相同，新数据应显式写出名单；
- 旧数据缺少字段时才进入兼容路径。

保留剧情 beat 的人物范围校验，但不能把 beat_cast 当成画面可见名单。

### 5.2 Stage B1：取消说话者强制入画

修改 stage_b1_dp_blocking_prompt()：

- blocking.placements[] 只能匹配当前开场画面的 framed_characters；
- 不得因为 dialogue 中存在某个 speaker 就把他加入 placements；
- 画外说话、画外反应、环境声、旁白和不入画的听者均合法；
- 不再强制单一说话者成为 focus_subject；
- focus_subject 仅作为摄影意图建议，除非存在用户明确冻结的镜头要求；
- 不允许把“说话者优先”凌驾于镜头明确的单人特写、空镜或反应镜头。

同时删除 skeleton_to_board_stub() 中“单一说话者自动覆盖 focus_subject”的确定性改写。服务端不应把导演已表达的画面意图改成说话者特写。

### 5.3 Continuity Engine：只用画面事实裁决画面

修改 continuity_engine.py：

- beat_cast 仍然包含剧情参与者和说话者，用于验证对白和拍点归属；
- ShotView.cast 改为该镜头所有子画面可见人物的并集，不再加入 shot_speakers；
- 每个 SubShot.cast 只由其明确可见名单和时间窗 subjects 推导；
- 新数据中明确 [] 必须得到空集合，禁止回退到整镜 cast；
- None 才进入历史兼容逻辑；
- 画外说话者继续参与对白完整性、说话顺序和时长校验，但不得参与视觉 token allowlist；
- prose 的人物 token 校验只读取当前 SubShot.visible_subjects，不再额外并入 speakers；
- dialogue 的 speaker 合法性独立校验，不与画面可见性混用。

如果需要内部字段名，可在 ShotView/SubShot 的内存投影中增加 visible_subjects/offscreen_speakers，但不得将其作为新的持久化事实。

### 5.4 Acting Director：时间窗空主体必须保留

修改 acting_director.py：

- _salvage_one_shot_patch() 必须保留模型明确输出的 subjects=[]；
- apply_shot_patch() 必须区分 subjects=None 与 subjects=[]；
- subjects=[] 不得被 truthy 判断丢弃；
- _allowed_tokens_for_shot() 只能根据可见名单生成视觉 token allowlist，不能把 dialogue speakers 加入；
- build_stage_b2_payload() 按当前子画面范围提供 allowed_tokens；
- 画外说话者可以存在于 dialogue，但不能被 B2 写入人物动作或表情。

### 5.5 历史兼容

- 历史 JSON 缺少字段时读取为 None；
- None 只用于兼容旧数据，不得作为新生成数据的默认输出；
- 旧 InternalCut 缺少 characters 时，按旧语义继承开场可见范围；
- 旧 TemporalBeat 缺少 subjects 时，按旧行为解释，不伪造一个明确的空主体声明；
- 兼容路径不得再通过 dialogue speaker 自动扩张可见名单；
- 不批量迁移历史 ShotSpec，不修改已冻结提示词和历史成片；
- 不改变历史 compiler_version 的字节级回放结果。

## 6. M2：导演约束分层与 H3 提示词收束（P0/P1）

### 6.1 硬约束：只保护客观事实

以下事实继续由 continuity_engine 硬裁决：

1. 人物身份、角色参考绑定和已冻结服装事实；
2. 每个子画面的 visible_subjects；
3. 画外说话者不能自动成为画内人物；
4. 场景 location、regions、landmarks、formations 的有效引用；
5. 已明确的阵营归属、距离 band 和 contact stage；
6. 只有剧情 beat 允许的 formation_states 才能改变阵营位置或接触状态；
7. 人物 world position、posture、facing、prop_state 的物理变化；
8. 跨镜连续动作、道具状态和身份继承；
9. 对白文本、speaker、时间、顺序和时长；
10. Ref2VA 参考素材绑定和现有 H3 生产参数合同。

如果世界没有明确给出距离，必须保留 unknown；不能让 AI 自行补出精确米数。

### 6.2 软建议：让 H3 负责电影表达

以下内容默认属于软建议：

- shot_size、lens、camera angle；
- push/pull/pan/tilt/track/orbit 等摄影机运动；
- 单人特写、双人镜头、过肩镜头和反打；
- 视线组织和表演强度；
- 镜头变化、镜头节奏和镜头覆盖；
- camera_setup、focus_subject；
- 高角度、低角度、前景遮挡和运动路径；
- 导演风格、情绪、构图和视觉张力。

软建议应根据当前镜头目的选择性注入，而不是把所有导演规则重复写入每一镜。

### 6.3 对现有拒绝规则分层

| 现有规则 | 建议处理 | 原因 |
|---|---|---|
| SPEAKER_NOT_PRIMARY_FOCUS | 降为 advisory warning | 画外说话、反应镜头、旁听镜头不应被强制切成说话者特写 |
| MISSING_REVERSE_ANGLE_COVERAGE | 降为 advisory warning | 反打覆盖是常见剪辑方法，不是每场戏的硬事实 |
| STAGING_BACK_TO_OPPONENT | 默认 warning；只有与明确世界位置/朝向冲突时才硬拒绝 | 不能把所有对峙强制拍成同一深度平面 |
| CAMERA_MOVE_WITHOUT_MOTIVE | 降为 warning，允许编译器按 move 输出规范句 | 不应因摄影意图说明不够完整阻断整个分镜 |
| CAMERA_PROSE_MISMATCH | 优先由统一编译器归一化或 warning | move 枚举与自然语言不一致是表达问题，不是世界事实冲突 |
| CAMERA_MOVE_IN_CUT_SEGMENT | 降为 advisory，除非明确违反 H3 当前工作流硬限制 | 大幅运动与内切的搭配属于镜头设计选择 |
| AXIS_ORDER_FLIPPED | 仅在连续动作/同场衔接且没有明确跨轴动机时硬拒绝 | 不应把所有反向机位都判成物理错误 |
| AXIS_FACING_REVERSED | 以世界朝向和镜头方向区分；仅真实物理矛盾硬拒绝 | 屏幕左右变化不等于人物在世界中瞬移或转身 |
| STAGING_COMPRESSES_DISTANCE | 保留硬拒绝 | 已明确的远距离阵营不能为构图方便被压缩 |
| FORMATION_DISTANCE_JUMP | 保留硬拒绝 | 阵营距离变化必须有剧情动作支撑 |
| WORLD_FACT_UNRESOLVED | 保留硬拒绝 | 不允许引用不存在的区域或阵营 |
| SUBSHOT_CAST_NOT_IN_CAST | 保留硬拒绝，但名单只读 visible_subjects | 画面不能凭空出现未授权人物 |
| WINDOW_SUBJECT_NOT_VISIBLE | 保留硬拒绝，但兼容 None 与显式 [] | 时间窗表演者必须属于当前画面范围 |
| PHYSICAL_STATE_INVALID | 保留硬拒绝 | 不允许人物瞬移、无动作变装、无因果道具变化 |
| INTERNAL_CUT_COUNT / INTERNAL_CUT_WINDOW | 保留硬约束 | 受当前 H3 单段生产合同和可读时长约束 |
| DIALOGUE_* | 保留硬约束 | 对白真实性、时间与说话者属于故事事实 |

不允许把所有规则简单改成 warning。物理世界和身份约束仍必须严格；放宽的是非必要的摄影套路和创作偏好。

### 6.4 180 度轴线处理

轴线规则拆成两层：

- 世界位置/人物朝向：仍由 SceneStage、WorldActor、PhysicalStateChange 和 placements 的结构事实表达；
- 摄影机位于轴线哪一侧：属于镜头表达和剪辑连续性约定。

只有在连续动作、情绪延续或同场无动机衔接时，才把不合理的跨轴作为硬问题。明确建立新空间、建立新机位、越轴运动或有意的方向反转，允许由导演表达。

不能把 screen left/right 直接等同于世界坐标 left/right。反向机位改变画面左右，不代表演员在物理空间中交换位置。

### 6.5 H3PromptCompiler 2.21.0

本轮在现有 H3PromptCompiler 上升级到 2.21.0，不引入第二编译器。

重点修改：

1. Subject 定义改为“该参考定义此人物身份；人物出现时保持相同面容、发型、年龄感和服装”，删除容易被理解为每帧必须出现的表述。
2. Retention 语义改为“whenever visible / when shown”，明确人物未列入当前子画面可见名单时不得补入画面。
3. 画外说话者只输出声音事实，不得因为 Subject reference 或 speaker label 被编译成画面人物。
4. 世界距离只在当前镜头确实需要时注入；特写不应为了交代远处阵营而强行切成大全景。
5. 远距离阵营在特写中保留为画外世界事实，不要求同时出现在画面中。
6. FormationGap.note 仅在提供额外、非重复的定性信息时编译；band 仍是唯一距离事实。
7. 软建议按镜头目的选择性加入，禁止把整套导演规则重复写入每一镜。
8. 编译器继续输出现有官方 H3 section order 和 label family，不改变 Ref2VA 参考槽规则。
9. 新增编译版本必须保持所有历史 compiler_version 的逐字节回放。
10. Prompt Inspector 读取编译器最终产物，不自行重写或二次增强提示词。

### 6.6 提示词约束预算

每镜提示词采用以下优先级：

- 第一优先级：身份、可见名单、世界空间、物理状态、对白和参考绑定；
- 第二优先级：当前镜头必要的环境事实、时间窗动作和镜间衔接；
- 第三优先级：当前镜头目的需要的 1–2 条摄影/表演建议；
- 不相关的全局导演规则不进入本镜提示词。

原则：

- 不为一个近景重复描述整场战场的所有阵营；
- 不为一个空镜注入全体角色身份定义；
- 不为画外说话者添加视觉动作；
- 不为没有动作的窗口编造人物表演；
- 不将 camera planner 的建议转成 hard lock；
- 不允许 Context-IR 或其他增强器重新扩张人物名单、动作和全局约束。

## 7. M3：只读空间示意与 Prompt Inspector（P1/P2）

### 7.1 空间示意的定位

吸收 IV-Studio 和 T8 Spatial Marker Canvas 的交互理念，但第一版不建设 3D 场景编辑器，不让用户重新录入空间事实。

在现有七阶段镜头拆解/镜头详情区域中增加一个可折叠的只读空间示意：

- 区域和固定地标；
- 宋军、金军等阵营/群体的区域位置；
- 人物所在区域、朝向和视线目标；
- 已有 state_changes 描述的移动方向；
- 阵营之间的 DistanceBand 和 ContactStage；
- 当前镜头可见人物范围；
- 当前镜头的摄影机方向和已声明运动意图。

四阶段如有同源镜头详情，也复用同一派生视图；不得为两条生产线分别建设空间引擎。

### 7.2 空间图的精度边界

- 不使用没有来源的真实米数、经纬度或精确坐标。
- 未提供坐标时只呈现相对区域、方向、前后关系和距离等级。
- DistanceBand 只显示 adjacent/close/medium/far/very_far/unknown。
- unknown 必须如实显示 unknown，不允许 UI 自动猜测。
- 区域位置可以采用示意布局，但必须标注“非比例示意”。
- 摄影机位置和路径只从现有 camera fields 派生；信息不足时不画，不自动推算。
- 人物移动路线只读取 state_changes，不从 prose 猜测移动路径。

第一版只读，不允许拖拽后在 UI 里形成第二套事实。用户若要修正，仍通过现有镜头结构化编辑入口修改原字段。

### 7.3 Prompt Inspector

吸收 T8 Prompt Inspector 的检查思路，放在现有镜头详情/提示词预览区域，不新增左侧导航入口。

建议展示：

- 最终编译提示词和官方 section；
- 每条关键约束来自哪个 ShotSpec/SceneStage 字段；
- 当前镜头的 visible_subjects；
- 当前镜头的 offscreen_speakers；
- 参考图标签与参考用途；
- 硬事实与软建议的分组；
- 被省略的非相关世界事实及原因；
- 提示词长度/Token 估算；
- compiler_version、prompt_sha256、manifest hash。

Inspector 是只读解释视图，不允许在此处另行修改提示词，不产生第二份 Prompt，不调用 LLM 进行解释或重写。

### 7.4 A/B 与多 Take 对照

吸收 IV-Studio/T8 的多 Take 对照思路，但复用现有 Job、Attempt、Shot revision、媒体 artifact 和审计记录。

比较必须基于：

- 同一个 shot revision；
- 同一个 H3 checkpoint；
- 同一个工作流图 hash；
- 同一份 ReferenceManifest 和素材 SHA-256；
- 同一组生成参数；
- 不同 seed 或不同提示词版本时，必须显式标注差异。

不能新建一个与现有生产台账并行的 Take 数据库。若现有记录无法支撑对照，先做只读报告，不新增平行状态。

## 8. 模块实施清单与验收责任

| 阶段 | 模块 | 主要改造 | 预期结果 |
|---|---|---|---|
| M0 | 代码审计与字段映射 | 核对 Stage A/B1/B2、read_board、ShotView、compiler、历史序列化 | 形成准确调用链，不重复建设 |
| M1 | scene_director.py | 三态字段、Stage A 显式名单、取消 speaker focus lock、B1 不自动加入 speaker | 空画面和画外说话语义正确 |
| M1 | continuity_engine.py | beat_cast/visible_subjects/offscreen_speakers 分离；空名单不回退；speaker 不进入视觉 allowlist | 一个唯一裁决口得到正确可见名单 |
| M1 | acting_director.py | 保留 subjects=[]；按子画面范围传递 token allowlist | 时间窗空主体和画外说话正确 |
| M1 | schemas.py | 可空列表与序列化语义；None 与 [] 区分 | 历史数据兼容，新数据语义明确 |
| M2 | continuity_engine.py | 摄影风格规则降级；物理事实继续硬裁决 | 不再因反打/焦点偏好阻断分镜 |
| M2 | h3/compiler.py | 2.21.0、Subject when-visible、世界事实选择性注入、提示词预算 | 身份稳定但不强迫人物入画 |
| M2 | 编译器测试 | 历史版本字节级回放、新版本字段范围和提示词长度 | 版本升级可追溯 |
| M3 | 现有镜头详情 UI | 只读空间示意、Prompt Inspector | 用户能直观看懂空间和提示词来源 |
| M3 | A/B 报告 | 复用现有 Job/Attempt/Artifact | 结果可复现、可审查 |

## 9. A/B 验收矩阵

### 9.1 核心场景

至少覆盖以下 8 类镜头：

| 编号 | 场景 | 重点验证 |
|---|---|---|
| T01 | 两军远距离大全景 | 两军距离、开阔地带、阵营规模，不能因同框被压缩到近距离 |
| T02 | 将领近景，敌方阵营在画外 | 近景保持稳定，敌方阵营不得被强行塞入画面 |
| T03 | 多人对白，只有一人入画 | 画外说话者正常发声，但不自动出现在画面 |
| T04 | 纯环境空镜 | visible_subjects=[]，不出现主角或路人 |
| T05 | 内切由女性切换到男性 | 切点前后人物身份、服装和画面名单正确，不在同一连续画面中变身 |
| T06 | 连续动作跨镜 | 人物世界位置、姿态、道具和动作因果连续 |
| T07 | 有明确越轴意图的反向机位 | 摄影机跨轴不被误判为人物物理瞬移 |
| T08 | 剧情涉及多人但本镜仅拍一人 | 其他角色不因 beat_cast 或 Subject references 被补入画面 |

### 9.2 对照版本

- A：当前 main 的 H3PromptCompiler 2.20.0；
- B：只修复 M1 可见名单语义；
- C：M1 + M2 软硬约束收束 + H3PromptCompiler 2.21.0。

M3 的空间图和 Inspector 只影响观察和诊断，不得改变 H3 生产输入。若 M3 只是 UI 投影，A/B 画面应完全一致。

### 9.3 固定条件

每组对照固定：

- MiniMax-H3 模型版本与量化权重 SHA-256；
- ComfyUI workflow JSON 与节点版本 hash；
- Ref2VA 模式；
- 参考图、视频、音频素材及其 SHA-256；
- 画幅、分辨率、帧率、时长；
- 采样参数、PDD、二采、放大等开关；
- Prompt compiler version；
- prompt_sha256、manifest hash；
- seed。

每个核心场景至少 3 个 seed；关键争议样本可增加到 5 个 seed。不得用不同参考图、不同 seed 或不同模型参数的样片冒充同参 A/B。

### 9.4 评价指标

1. 人物可见名单准确率：额外人物、缺失人物和画外说话者入画情况；
2. 人物身份稳定性：面容、性别呈现、发型、服装和人物互换；
3. 空间关系准确率：阵营距离、区域、朝向、接触阶段和人物位置；
4. 动作因果连续性：移动、坐站、上下马、道具拿放是否有明确动作；
5. 镜头表达自然度：构图、景别、摄影机运动是否服务于剧情；
6. 剪辑连续性：镜间 CUT、镜内 CUT、轴线和空间方向是否合理；
7. 提示词约束负担：总长度、硬约束数量、软建议数量、重复规则数量；
8. 生产成本与延迟：LLM 调用次数、H3 生成时间和额外资源占用。

自然度和艺术表达采用盲评；评审人员不应知道样片来自 A/B/C 哪个版本。

### 9.5 验收记录

每个样本至少留存：

- 场景编号、镜头编号、seed；
- compiler_version；
- ShotSpec/SceneStage 原始 JSON；
- prompt_sha256；
- manifest hash；
- workflow hash；
- H3 checkpoint hash；
- 实际生成参数；
- 输出视频 SHA-256；
- 关键帧抽样；
- 人工评分与具体问题描述。

所有大体积视频、截图和日志仍放在既有测试根的 acceptance evidence 目录，仓库只提交 Markdown 验收报告和必要的机器可读摘要，不提交视频、权重、个人素材或密钥。

VLM/ASR 当前尚未完成真机校准，因此只能作为 advisory evidence，不得把未校准模型的结果当成硬门禁或自动验收通过。

## 10. 测试策略与执行顺序

### M0：只读核查

- 先读 AGENTS.md 和 docs/AGENTS_HISTORY.md 对应主题；
- 复核 Stage A 输出、Stage B1 合并、Stage B2 时间窗、Stage C 落镜的真实调用链；
- 核对 None/[] 从 JSON、Pydantic、salvage、数据库到 ShotSpec 的完整传递；
- 不修改代码，不运行全量回归。

### M1：专项测试

覆盖：

- framed_characters=None、[]、非空名单；
- InternalCut.characters=None、[]、非空名单；
- TemporalBeat.subjects=None、[]、非空名单；
- 空镜含对白、画外说话、纯环境声；
- 画外说话者不进入 placements、visible_subjects、B2 allowlist；
- 内切前后人物名单严格独立；
- B2 空主体不会被 truthy 判断丢弃；
- 历史旧 JSON 仍能读取；
- 新生成数据缺少显式名单时由原有连续性裁决链给出明确拒绝，不另建检查链。

### M2：专项测试

覆盖：

- SPEAKER_NOT_PRIMARY_FOCUS 不再阻断合法画外说话/反应镜头；
- MISSING_REVERSE_ANGLE_COVERAGE 只告警，不阻断；
- 物理距离冲突仍然硬拒绝；
- 未定义区域和阵营仍然硬拒绝；
- 人物状态瞬移仍然硬拒绝；
- 明确的 camera intent 不被全局规则覆盖；
- 2.21.0 编译器正确表达 when visible；
- 所有历史 compiler_version 仍逐字节回放。

### M3：前端专项测试

覆盖：

- 空间示意从既有数据确定性派生；
- unknown 不显示伪造坐标；
- 只读视图不会产生写操作；
- Prompt Inspector 与最终 H3PromptCompiler 输出完全一致；
- 七阶段和四阶段若共享镜头详情，展示的是同一事实；
- UI 不增加新导航入口、新必填项和新阻断状态。

### 合并后全量回归

按照用户既定的效率策略：

1. M1 只跑 M1 专项单测；
2. M2 只跑 M2 专项单测；
3. M3 只跑 M3 专项单测；
4. M1→M2→M3 全部合拢后，只跑一次完整后端 8 分片回归；
5. 最后跑前端全量测试、TypeScript 检查和生产构建。

不要每完成一个阶段就跑完整 8 分片回归。测试必须使用 AGENTS.md 规定的独立测试根，不得污染日常作品库、仓库根、临时目录或真实模型目录。

## 11. 通过标准

### M1 必须全部满足

- 新数据的空画面明确表示为 []，不能回退成全体剧情人物；
- 画外说话者不自动成为画内人物；
- 对白仍能正确保留 speaker、时间和文本；
- 每个子画面的可见名单独立；
- 每个时间窗的 subjects=[] 能完整保存；
- 同一人物在镜内 CUT 前后不会因名单回退而发生身份串换；
- 历史旧 JSON 可读，历史已冻结提示词不被重写。

### M2 必须全部满足

- 物理世界硬事实不弱化；
- 摄影风格建议不再被错误提升为硬门禁；
- 不再强制每个说话者都有专属反打；
- 不再强制画外说话者必须成为画面焦点；
- Subject reference 只约束身份，不强制每帧出现；
- 新提示词不通过全局重复规则扩张无关人物和动作；
- 历史编译器字节级回放全部通过。

### M3 必须全部满足

- 空间示意是现有事实的只读投影；
- Prompt Inspector 不产生第二份提示词；
- UI 不增加新的用户必经步骤和基础配置门槛；
- 两条生产线不形成不同的空间事实；
- A/B 样本能按 hash 和参数完整追溯。

### 整体验收

- 8 类核心场景全部完成；
- 关键人物身份问题不得出现变身或角色互换；
- 明确空画面和画外说话场景不得出现系统性额外人物；
- 两军距离不得被构图强行压缩；
- 摄影机表达自然度不低于 2.20.0 基线，且软约束减少后不得造成世界事实退化；
- 不新增必经 LLM、数据库表、连续性引擎、生产门禁和第二执行路径；
- 真实 H3 验收只报告实际跑过的硬件、参数、seed 和样片，不得用离线测试冒充真机验收。

## 12. 风险与禁止事项

1. 不允许为了借鉴 OpenH3-IR 再增加一次本地 LLM 调用。当前问题首先是字段语义和裁决边界，不是缺少另一个模型。
2. 不允许把 OpenH3-IR 描述为 MiniMax 官方 Context-IR 的等价实现。官方 Context-IR 与社区本地 IR 必须明确区分。
3. 不允许将 T8 的实验性 Combat Camera 或 Prompt Enhancer 默认加入生产。它们可能带来额外模型调用、Token、延迟和更强的提示词约束，必须先有独立 A/B 证据。
4. 不允许照搬 IV-Studio 的完整空间系统而形成第二套 Scene World。
5. 不允许将 BMB12d3 Camera Planner 变成独立摄影机状态数据库。
6. 不允许为了视觉示意生成假的米数、坐标或精确路径。
7. 不允许将参考图自动解释为必须出现在画面中的人物。
8. 不允许将所有对白说话者加入可见人物名单。
9. 不允许为每个场景强制生成反打、双人同框或特定镜头数量。
10. 不允许在现有 continuity_engine 之外新增第二个质量门禁。
11. 不允许通过增加新 UI 页面解决现有镜头详情表达不清的问题。
12. 不允许修改历史成片、覆盖已冻结 Prompt、重写历史 compiler_version 或批量迁移旧作品。

## 13. 交付物清单

完成建设后必须提交：

1. M1 人物可见性与空画面语义专项验收报告；
2. M2 硬软约束分层与 H3PromptCompiler 2.21.0 验收报告；
3. M3 空间示意与 Prompt Inspector 验收报告；
4. 历史 compiler_version 字节级回放报告；
5. 8 类核心场景的真实 H3 A/B 记录；
6. 最终全量 8 分片回归和前端全量测试结果；
7. 明确列出未完成、未验证和受硬件条件限制的项目。

任何报告必须区分代码测试、离线样例、真实 H3 生成和人工艺术验收，不得混为一谈。

---

## 附录 A：本次重点核查文件

- backend/shine/agents/scene_director.py
- backend/shine/agents/continuity_engine.py
- backend/shine/agents/acting_director.py
- backend/shine/agents/film_contracts.py
- backend/shine/schemas.py
- backend/shine/h3/compiler.py
- backend/shine/media/continuity.py
- backend/shine/agents/crew_prompts.py
- backend/tests/test_physical_continuity_m1_world_scale.py
- backend/tests/test_physical_continuity_m2_state_and_identity.py
- backend/tests/test_physical_continuity_m3_reference_and_compiler.py
- backend/tests/test_scene_director.py
- backend/tests/test_continuity_engine.py
- backend/tests/test_h3_compiler.py
- docs/ACCEPTANCE_20261205_PHYSICAL_CONTINUITY_IDENTITY.md
- AGENTS.md
- docs/AGENTS_HISTORY.md

## 附录 B：建设完成的最终架构

    SceneStage
      ├─ 场景区域 / 地标 / 阵营 / 距离 / 接触阶段
      └─ 人物世界初始状态
                 │
                 ▼
    SceneShotBoard / Stage A
      ├─ beat_cast：剧情参与者
      ├─ framed_characters：开场可见人物
      └─ InternalCut.characters：切镜后可见人物
                 │
                 ▼
    Stage B1 / B2 / B3
      ├─ B1：摄影机与人物站位
      ├─ B2：每个时间窗的 subjects
      └─ B3：环境声与时间窗声音
                 │
                 ▼
    continuity_engine（唯一裁决）
      ├─ visible_subjects / offscreen_speakers 派生
      ├─ 世界距离与物理状态校验
      ├─ 镜间和镜内连续性
      └─ 只拒绝客观事实冲突
                 │
                 ▼
    ShotSpec / ReferenceManifest（冻结事实）
                 │
                 ▼
    H3PromptCompiler 2.21.0（唯一提示词出口）
      ├─ 硬事实：身份 / 可见名单 / 空间 / 动作 / 对白
      └─ 软建议：景别 / 构图 / 运镜 / 表演
                 │
                 ▼
    make_render_request → ProductionSeries → Worker → ComfyUI → MiniMax-H3 Ref2VA

    UI 空间示意 / Prompt Inspector / A-B 对照
    仅从以上事实派生，不建立第二套状态和执行链。
