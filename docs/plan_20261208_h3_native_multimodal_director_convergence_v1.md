# Shine H3 原生多模态能力释放与导演控制收束工程 V1.0

- 日期：2026-12-08（北京时间）
- 建设对象：Shine Video Studio / 七阶段导演流水线 + 四阶段人工流水线 + 共享 H3 制片底座
- 远端审计基线：main @ b3f1d103b5e6831ba8fd3fc1915625b73f261595
- 基线提交：feat(character-sheet): replace 5-view sheet with 2-view face + headless fullbody sheet
- 建设方式：在本机现有 main 原地增量建设；方案分支只读，不 merge、不 checkout 到方案分支。
- 基本原则：一套事实、一个裁决、一个执行者；不新增小门禁、不新增整备/生产阻滞、不重复建设、不扩大到无关架构。
- 本文件是方案，不是实现完成或艺术验收证明。

## 0. 总指导：本轮为什么建设

用户的真实作品反复出现滑步、无马骑兵、人物瞬时转向/身份改变、画外角色乱入、两军距离错误、镜头语言僵硬、旁白与外语乱入。此前已实施世界尺度、画内外状态、提示词收束、双权重逐镜路由、Motion LoRA、两视图定妆照；本轮不是再建一个控制系统，而是把既有结构化事实更高效地投影给 H3，让图像承担静态外观、视频承担运动和摄影参考、音频承担音色、文本承担叙事与导演意图。

唯一业务目标：提高真实成片的动作自然度、身份/空间稳定度、提示词遵循度及视听表现。生产成功率、用户操作简洁度、历史冻结请求可重放是不可退化的基础条件。工程测试通过不等于艺术效果通过。

### 0.1 证据与边界

官方公开手册：https://vrfi1sk8a0.feishu.cn/wiki/FIWjwgL33ipnkekzk30crmKUnIh （MiniMax H3 使用手册，页面显示 12 月 3/4 日修改；读取于本轮）。已读模型定位、参数表及章节目录；第四章提示词细节正文未完整读取。不可把下文工程建议冒充官方逐字规范。

已确认官方平台：4–15 秒，24 FPS，原生双声道；首尾帧 0/1/2 图入口；全能参考最多 9 图、3 视频、3 音频、混合总计 12 文件，音视频分别单段 2–15 秒、同类累计不超过 15 秒，音频不可单独输入；768p 可升级 1440p，并有 1440p 模式。官方目录包含多素材联合参考、角色/动作/镜头参考、音色克隆与迁移、三类模式提示词、踩坑指南等。平台规格不等于本地权重、ComfyUI 图及硬件能力证明。项目本地契约与实测优先；不增加云 API 依赖，不新增 T2VA/L2VA/Hybrid 权重，不改用户已配置的单镜上限。未证实官方 1440p 路径与本地兼容前只做调查/可行性对照，不将 1440p 变成默认或必选。

仓内已有官方规则 pin：backend/shine/h3/compiler.py 的 RULE_VERSION 为 h3-prompt-writing@d21241f0a4b3；结合 backend/shine/h3/rulebook.py 与 scripts/verify_h3_rulebook_pin.py 核查本地固定资料及历史重放。若本地 agent 可取得完整手册第四章，记录来源、版本、原文依据及与仓内 pin 的差异；未取得则如实标记，绝不阻断施工，禁止因无法访问官方页面添加联网门禁。

### 0.2 远端事实（2026-12-08 审计）

本次读取 main SHA、完整递归文件树（1736 项）、核心文件的函数/合同片段，以及下列已有验收报告；未逐行审查全仓，也未在云端运行模型。M0 由本机按最新 main 再核对，不将以下候选问题当作已确认缺陷。

| 已有能力/证据 | 本轮处理 |
|---|---|
| b3f1d103：角色两视图（脸 + 无头全身）已提交；asset_center/character_sheet.py、ReferenceManifestItem.asset_role/layout_regions | 原样复用；不恢复五视图，不强制迁移存量角色 |
| docs/ACCEPTANCE_20261205_PHYSICAL_CONTINUITY_IDENTITY.md：SceneStage、ShotBlocking.state_changes、TemporalBeat.subjects、InternalCut.characters、same_scene_cut lineage | 保留事实、画内外状态和方向尺度，精简送入模型的表达；已有艺术验收未完全通过 |
| docs/ACCEPTANCE_20261206_H3_SHOT_ROUTING_AND_DIRECTOR_CONVERGENCE.md：双权重，逐镜 mode、strategy、manifest 冻结 | 不建新路由，不加第三权重 |
| docs/ACCEPTANCE_20261207_H3_ROUTING_REACCEPTANCE.md：移除模板重复准入、预览同源、四阶 LoRA 哈希修复；报告 4596 PASS/3 SKIP，前端 584 PASS，艺术 pending_review | 保持这些修复，不能重新引入模板阻滞；历史报告仅作参考 |
| docs/ACCEPTANCE_20261207_H3_MOTION_LORAS.md：可选 Motion LoRA、auto/none/显式、缺件回退、冻结有效 prompt/权重 SHA | 复用现有能力；禁止为动作参考再建 LoRA 机制或自动安装 |
| h3/compiler.py：当前 COMPILER_VERSION=2.23.0、MAX_IMAGES=9、MAX_VIDEOS=3、MAX_AUDIOS=3、MAX_TOTAL=12、MAX_MEDIA_DURATION_S=15.0 | 容量已经存在，核对实际各链一致性，不再建容量裁决器 |
| services.py::build_reference_manifest 已做道具作用域过滤、场景角度展开、连续性预留、确定性编号 | 复用现有 manifest 构造位置；不另造参考集过滤链 |
| services.py::validate_reference_durations、compiler.py::_validate_manifest 已检查音视频时长 | 核查重复校验是否仅为同一事实的边界保护，修复漂移，不新增校验链 |
| manual4/comfy/h3_adapter.py 已从 foundation.h3 复用 MAX_* 与编译图 | 保持隔离，通过 foundation 共享纯合同/函数 |
| foundation/h3.py 有 H3ReferenceInput、H3ExecutionRequest、compile_h3_graph、连续性片段提取；其中 DEFAULT_AUDIO_DURATION_MIN_S=1.0 / MAX_S=30.0 与参考规范字面不同 | M0 查清是否是音色资产准备的范围而非最终参考；不要不分场景强改常量 |

## 1. 建设范围与非目标

本轮范围：现有分镜/绑定 → 最小有效参考集 → H3 提示词有效表达 → 双权重路由与策略冻结 → H3 图提交 → 现有 QC/成片交付；两条流水线复用共享制片底座，但人工和自动入口保持独立。

非目标：重新设计文学四阶段、分镜 Agent 编制、故事记忆或世界状态；新建导演/一致性/参考/审片引擎；修改基础整备、ComfyUI 根目录、启动器或全局模型管理；自动下载大型素材或强制下载权重；改写四阶用户原文；重构两视图流程；强制每镜加动作参考、扩大输出时长、改默认画幅、启用新权重或云 API。默认零数据库迁移、零新增表列、零新增导航页、零新生产状态。任何确有必要的字段只扩展原有 JSON 合同、默认省略空值并兼容旧值。非本方案缺陷单独记录，不借机改造。

## 2. 目标架构与所有权

```mermaid
flowchart TD
  A[七阶：原文学/分镜与 ShotSpec] --> C[原有素材绑定与参考装配]
  B[四阶：人工分镜书/提示词与绑定] --> D[四阶原有快照装配]
  E[共享素材中心：角色两视图/场景/道具/视频/音色] --> C
  E --> D
  C --> F[唯一模式裁决与策略投影]
  D --> F
  F --> G[各自现有冻结合同]
  G --> H[共享 Foundation H3 图编译和执行底座]
  H --> I[原有后期交付与 advisory QC]
```

- 一套事实：七阶 ShotSpec / binding / manifest / DirectorPackageEpisode.manifest.shots；四阶已确认分镜 revision、人工提示词 revision、绑定及 M4ExecutionSnapshot.items_json。参考素材仍是同一个资产 ID、文件 SHA 与来源；世界事实不因摄影景别变化而改写。
- 一个裁决：分镜决定谁/何时入画及关键动作；现有绑定装配确定参考集合；resolve_shot_generation_mode 唯一决定模式，project_strategy_for_shot_mode 唯一投影权重、加速、LoRA 等。不同层职责各自唯一，不复制模式选择或同类裁决。手动显式绑定、用户意图优先；自动建议只是候选。
- 一个执行者：原 make_render_request、ProductionSeries/Runner/Worker 与四阶原 worker 沿 foundation.h3/现有图编译器提交；不存在第二执行服务或第二次实际 H3 请求。四阶不得导入七阶 director/services 的私有业务实现，必要的共同纯函数经 foundation 导出。
- 两条线均保持冻结后不可隐式漂移；预览/保存/生产读取同一有效结果。修订产生既有 revision、使依赖按原合同失效；历史请求继续使用历史版本。

## 3. M0：开工前核对（只读，纳入 M1，不独立全量回归）

在现有本机 main 执行 git status --short、git rev-parse HEAD、git log，记录环境/用户未提交改动；不得 reset --hard、clean -fd、stash 用户内容或强行回退。以实际 HEAD 与本方案 SHA 的差异为准；已实现的功能只补测试/修缺口。记录一张“需求—现有实现—真实缺口—修改文件—现有测试”表。

1. 从 services.py::set_shot_bindings、apply_missing_character_bindings、build_reference_manifest、manifest_from_shot_bindings、make_render_request 一路追踪 director/package.py::_build_shot_generation_snapshot / build_package、prompt_revisions.py、worker/production_series 到实际 graph。查清绑定自动继承、角色 visibility、场景扩图、连续性预留、显式绑定优先级、自动参考删减与哈希。
2. 从四阶人工分镜、materials、prompts/service.py 与 build_shot_reference_manifest 到 manual4/production/service.py::_build_snapshot_payload、worker、comfy/h3_adapter.py，查清人工原文/有效文本/引用编号、参考时长、预览与冻结。
3. 查 H3PromptCompiler 各章节、规则 pin、cinema_skills、film_type/spoken_language/narrator、style resolver、Motion LoRA trigger，建立每种导演事实的唯一文字来源图；找出重复的同义约束、无关主体、无关音效、全局风格覆盖局部镜头的真实例证。
4. 查 Asset metadata/role、实际媒体探测、视频上传、存储、晋升/绑定、素材中心 UI 已具备什么；不可假设尚无视频能力。查连续性音视频裁剪与本地 FFmpeg 支持、实际 H3 graph 是否真的把视频/音频送达对应 slot。
5. 核对当前低显存、FL2VA readiness、可选 LoRA 回退以及编译器版本列表。若本地 main 已推进，不覆盖后来的修复。保留已有入口实际参数和测试调用方式，不猜测模块名或 API。
6. 冻结小规模基线样例（见 §7），保存已编译文本、manifest、图 SHA、策略、种子、素材哈希；可复用隔离测试数据，禁止读取/覆盖日常作品或上传云端。缺用户原始失败镜则明确使用替代夹具。

## 4. M1：导演表达收束 + 最小有效参考集（P0）

### 4.1 文本只表达应该发生什么

保留剧情事实、可见主体、身份、关键动作的因果顺序/终态、时空与站位、镜头目的、必要时间点/内切、对白及明确声场。精简同义重复、与当前镜无关的角色介绍、全局空泛美学词、重复摄像指令、机械关节轨迹、无依据负面清单。禁止无条件删除身份/距离/方向/对白等已验证的强事实，也不设统一字符数或句子数门禁。

示例：同镜单人缓步至军阵前观察敌军。
- 保留：韩世忠从营阵前缓步上前，停下凝视远处敌军，侧后跟拍，甲胄随步自然晃动；无对白，仅脚步、甲胄与风声。敌军在远处不因近景缩短世界距离。
- 不自动堆叠：左脚角度、右手摆幅、十几条禁止项、其他主将列表、互相矛盾的推拉摇移。
- 必要时通过已有视频标签明确“动作节奏参考此片段；人物与服装以角色定妆图为准”，而非承诺模型一定只复制运动。
- 保留镜内硬切与镜间 CUT 的区分；无内切镜不得为了表现完整主角信息引入无关角色/场景。固定镜头与明确推镜互斥，优先保留该镜导演意图。

在既有 compiler 及其上游 Agent 提示模板里修复真实重复来源；只在单镜新版本的编译分支应用。若有效 prompt 字节变化，选择当地尚未占用的新 compiler version（审计基线是 2.23.0，不能硬写一个可能已使用的版本），保持所有历史版本及 recompile_for_provenance 行为逐字节可重放。不要把旧版常量或历史快照覆盖。现有校验只保障原技术契约，不变成文字风格评分门禁。四阶保留人工原文、原 revision/冻结规则；仅在现有显式编辑、预览及已授权的有效文本处理处保持标签、语言与参考一致，禁止自动替人工改写语句。人工确有冲突时原入口展示说明，用户可选择修订。

### 4.2 最小有效参考集（不是限制为固定 N 张）

复用现有绑定事实，在既有装配点做一次确定性的“按镜作用域选用”。这是已有装配函数的收束，不是新过滤器/门禁。容量校验继续走原有链。以结构化可见主体/时间窗口为主，不以模糊字符串全文搜索重新认定角色，不因世界状态包含某人就让其入画。

| 参考种类 | 自动策略 | 人工优先 |
|---|---|---|
| 角色两视图 master | 当前镜可见、或镜内确实入画的角色，按稳定 entity ID 引用合成图一次；画外状态仅保留在世界事实 | 保留显式用户绑定；说明与分镜冲突，禁止无声删除 |
| 场景 | 当前场景实际机位相关视角、必要 anchor | 保持用户关键帧/场景选择 |
| 道具 | 复用既有 _prop_is_active_in_shot；实体互动或关键特写才选 | 不重写既有 frame_role/continuity_derivative |
| 动作/运镜参考 | 本镜运动确有需要且有已准备合适素材才选 | 可显式绑定；不强制每镜使用 |
| 音色/声音 | 当前实际说话者及必要声音参考；静音/无对白镜不因全局角色音色自动加人声 | 用户要求的声音不删 |
| 连续性素材 | 既有上一镜尾帧/定场 anchor/prev_tail 选择和预留；源镜有真正 lineage | 尊重显式连续性、镜间 cut、同场切机位 |

同一媒体重复绑定需区分同一实体重复与确有不同参考用途；按 asset ID/hash/语义角色检查，不能简单按文件 SHA 抹掉不同语义用途。先选择实际引用，再依原有顺序编号，最后按编号编译；Picture 编号按实际共享图槽，Subject/Audio/Video 保留现有规则。不要仅删 manifest 不改文字或实际图槽。保证引用无悬空、无错位，连续性预留纳入容量。缺可见性数据的旧镜头按历史兼容行为，不武断判定所有角色画外；不修改旧 ShotSpec/已冻结 manifest。

显式绑定超出能力或不合法，原错误契约照旧；自动候选超预算，先去掉未请求的低收益候选、冗余视角/可选动作参考（保护明确身份、关键场景、连续性及用户绑定），只在冻结之前做，不新增阻断，不静默删显式要求。不能满足合法生产的真实硬约束仍通过原错误报告。前端只在现有 ShotEditors/DirectorShootPanel 及四阶 ScheduleProduceStagePage 的现有预览位置显示实际引用用途、已排除自动候选理由，派生展示不保存第二套事实，不添加确认按钮。

### 4.3 本阶段触点与验收

候选：backend/shine/services.py、h3/compiler.py、h3/rulebook.py（仅必要 provenance 兼容）、schemas.py（必要时原 JSON 可选字段）、agents/crew_prompts.py、director/package.py、director/prompt_revisions.py、foundation/h3.py、manual4/prompts/service.py 与 production/service.py，以及上述前端组件。以 M0 缺口为准，已有逻辑不动。

专项：
- 单主体镜画外将领不自动入 manifest、双方军阵远距事实保留；男女镜内切仅在所属时窗出现；无内切单人保持主体；空镜不编入人物表演/动作拟音。
- 两视图一份 master、不拆成强制两槽；存量五视图历史请求可读可重放；场景角度与道具过滤保持。
- 图视频音标签对实际文件和图输入位置，连续性预留和 9/3/3/12 上限；显式绑定保留；缺失可见性兼容。
- 冻结前 preview/save/submit 的引用及 prompt 身份一致；冻结后新资产不能改变旧任务；人工四阶原文哈希保持，旧 compiler 全版本对照。
- 仅运行相关专项：test_reference_slots.py、test_reference_slot_pruning.py、test_film_reference_budget.py、test_h3_compiler.py、test_h3_compiler_v211_and_pacing.py、test_director_convergence_m2_constraints_and_compiler.py、test_physical_continuity_m3_reference_and_compiler.py、test_shot_prompt_revision.py、manual4/test_p4_prompt_preview.py（按当前实际文件名）；增加本轮反例测试，前端只跑对应组件测试。禁止每阶段全量 8 分片。

## 5. M2：动作/运镜参考与声音参考（P0/P1）

### 5.1 素材入口与生命周期

沿素材中心已有视频/音频上传、探测、存储、晋升、项目引用机制。优先复用 asset metadata、现有 role、ReferenceUse.VIDEO/AUDIO、ShotBindingInput.role/ordinal 和 ReferenceManifestItem.role，不增加专用视频库、素材池同步或动作 Agent。若现有 role 不足，使用现有 metadata 中向后兼容的可选用途标记（缺省为原语义；仅复用现有保存入口），禁止新增必填字段。原始资产、派生片段均走现有存储与 SHA 身份；允许同一素材在不同镜绑定不同用途，绑定级用途优先于资产默认用途。

用途建议（名称需适配原合同，非强制枚举）：动作/步态、运镜/机位、群体运动、连续性（已有 lineage）、音色、声音/节奏。选用条件：明确当前镜需要对应运动/声音；已存在合法匹配素材；视角、人数、动作相容；预算有余；不与现有关键帧及连续性冲突。候选排序依确定性稳定 ID/既有优先级，不新建检索服务；没有合适素材继续原生 H3，不强迫用户下载、标注或进行视频生成。LLM 可在原分镜能力中提供自然语言建议，不追加请求链，也不得虚构不存在的 asset ID 或自动使用网络视频。

真实可用的动作参考优先来自用户导入、已有合法自制素材或有许可的测试夹具；不得抓取私人/版权不明作品、擅自克隆他人声音。已有素材中心若无相应可视入口，只嵌入已有上传/绑定组件，不加导航。用户能看到片段预览及用途，能在原入口解除绑定。

### 5.2 多模态导演样式

将用途写进现有 compiler 的参考描述位置，与已冻结 label 关联，不在各层重复追加。
- 步行：参考真实双脚交替落地、自然重心移动；角色脸/甲胄来自两视图，不引用其他主角。
- 骑兵：完整骑手与马匹共同入画，参考马的步态和骑手随之起伏；保持同一骑手和坐骑关系。优先有马的运动参考，不用无关骑手单人动作。
- 军阵：视频只参考队列移动/方向，实际人数、阵营、地形距离仍由原世界/分镜事实决定；全景不是缩短两军真实距离。
- 运镜：参考摄影机的轨迹/节奏，与该镜现有 camera 意图一致；不用视频背景人物替代目标演员。
- 武打：参考动作顺序与重心、兵器互动，保留剧情要求，避免同时塞入不相容的运动指令。
- 声音：明确有对白的说话者、原文、语言、音色槽；无对白用原有 narrator/spoken_language 语义表达，仅需要的环境声/音乐。动作参考视频的附带声音是否会影响本地模型应实测，必要时使用已有 FFmpeg 派生静音版本作为可选素材，不直接修改原文件、不将静音设为全局必选。

不发明 H3 未证实支持的 token/语法（尤其不把“动作参考”假设成硬注意力 mask）。用途文字是模型软条件，需 A/B 证明。音频参考不能独立输入，先核查本地 graph/既有契约是否已处理；用现有共享合同归一化即可。视频与音频每段 2–15 秒、同类合计 ≤15 秒，参考输入尺寸/比例按本地已验证节点能力处理；必要裁剪由原有媒体处理机制完成并记录来源/偏移/时长，不自动截断用户显式指定内容。连续性 tail 片段不得被动作参考覆盖。容量在实际送图前由现有规则完成，不能新增一处 gate。

### 5.3 路由/策略与冻结

不另写路由：h3/mode_policy.py::resolve_shot_generation_mode 保持既有规则（同场切机位 Ref2VA，含音频/视频或新入画角色的尾帧续镜保留 Ref2VA，受控 I2VA/FL2VA 使用帧绑定）；只有 M0 找到当前候选与有效模式不一致的真实反例，才在唯一入口修复。自动可选参考不能把用户显式 I2VA/FL2VA 擅自改为 Ref2VA，也不能让不支持的参考被静默吞掉。模式建议的优先级遵循现有裁决，冲突展示原说明。FL2VA 未就绪的自动路由保持既有 Ref2VA 回退，显式指定缺依赖沿原错误，不增加整批门禁。

strategy.py::project_strategy_for_shot_mode 继续作为唯一权重/加速/LoRA/二采等投影；保持 Ref2VA 与 I2VA/FL2VA 能力差异与 excluded_features。Motion LoRA 复用已有 auto/none/显式机制；先比较原生与参考视频，不默认叠加 LoRA，缺 optional LoRA 不阻断。禁止因参考用途扩大依赖集合。

逐镜有效 reference manifest、用途、对应有效 prompt/sha、route、有效策略/sha、源媒体/sha、slot 顺序和连续性源须在既有导演包/四阶 snapshot 冻结；若新增字段需纳入既有新版本身份计算且不改变旧记录字节。真实 submit、retry、恢复、补拍读取同一冻结结果，运行中不重新筛选素材或动态查询新资产。提交图验证实际 slot、文件哈希与有效 prompt。连续性未来槽位仍走原延迟绑定合同，不引入第二裁决。UI 显示冻结后实际效果而非独立推测。

### 5.4 本阶段触点与验收

候选：asset_center/service.py、api_asset_center.py、现有素材媒体探测/metadata、services.py、h3/compiler.py、h3/mode_policy.py（仅缺陷）、strategy.py（仅投影缺陷）、foundation/h3.py、manual4/materials/service.py、manual4/production/service.py、manual4/comfy/h3_adapter.py、相关原 UI 组件。不得改变原两视图生成、音色生成权属、基础整备。

专项：
- 一段动作参考与一张角色图实际送入正确图/视频 slot；音色与角色关联、多人说话顺序、无对白不自动加入语音；无合适视频/音频继续出片。
- 2、15 秒边界、单类合计、混合 12、未知时长、视频附带音轨、裁剪 lineage；自动候选与显式绑定区别，已冻结请求不被后续自动补齐污染。
- 两线 preview/冻结/实际 graph 对齐；混合批次含 Ref2VA/I2VA/FL2VA，显式模式与 auto 差异；same_scene_cut、尾帧续镜、普通 cut、内切语义不退化；非连续选镜仍按真正前镜。
- 缺 optional LoRA/动作参考/FL2VA 自动回退不额外阻滞；真实必要文件丢失仍由原机制裁决。
- 仅相关专项：test_reference_transfer.py、test_h3_antipitfall_p1_material_and_qc.py、test_h3_antipitfall_p2_motion_lora_and_offset.py、test_h3_motion_lora_closed_loop.py、test_h3_motion_lora_production.py、test_h3_m1_strategy_projection.py、test_h3_m2_director_package_routing.py、test_h3_m3_manual4_and_ui_alignment.py、test_h3_routing_closeout.py、test_fl2va_f1_mode_policy_and_compiler.py、test_fl2va_f3_pipelines.py、manual4/test_p3_unified_h3.py、manual4/test_isolation_static.py、manual4/test_p4_production.py 及对应前端定向测试。

## 6. M3：画质对照、收尾及一次全量回归（P2）

### 6.1 高清实验（不新建生产路径）

先使用现有用户可选策略（Ref2VA INT8/W6A8 等已支持变体、已验证加速、二采、RelayVSR X2、高清 LoRA/LMS）。保持当前默认与现有逐镜投影规则。比较同一基准输出与“仅开启一个已有高清能力”的差异，再根据结果研究组合。必要时分别比较 768p → 现有高清 与本地确有支持的高分辨率直接生成；官方 1440p 仅作为研究目标，不能仅凭手册把分辨率强制写入生产，不引入新权重、API 或私自修改 graph。未找到支持、显存不足、依赖不可用，标记 NOT_RUN/BLOCKED 和实际原因，沿用现有正常输出；不为了实验在普通用户机器下载额外模型。

重点评估脸部身份、甲胄纹理、细节闪烁、拖影、时序一致性、生成耗时、峰值显存、声音保持、文件可解码性，不能把锐化程度当作画质唯一指标。没有真实优势的选项不成为默认。若本地已有同等实验且可复核证据，可复用并标注条件。

### 6.2 全链收束核验

七阶自动拆镜→素材→导演包→混合路由→真实 H3→后期交付；四阶人工分镜→共享素材→人工提示词冻结→排产→真实 H3→交付。用现有独立测试项目/路径，保持两条线业务隔离和共享基础设置；不要触碰真实日常作品。预览与提交读取同一事实/裁决，检查 route、reference、LoRA、prompt、graph、媒体证据贯通。现有 Copilot 合同/知识生成、OpenAPI、Alembic、schema pin 仅在实际影响时按仓内生成器更新；无必要零改动。

M3 先跑变更专项、修复反例，再合拢代码。只在全部阶段合拢后执行一次完整后端八分片回归，使用现有 run_backend_shards.ps1 -WorkRoot <隔离根> -Shards 8 -KeepRuns 2（依据当前脚本参数校准）。记录 8/8 exit、fail/error、skip 原因、测试模块数及日志。若最终全量发现实际缺陷，修复后相关专项，必要时再运行受影响的完整最终回归以保证报告对应最终代码；不要为了凑一次而声称旧结果代表新代码。前端 tsc --noEmit、Vitest 全量、npm run build；Ruff、隔离 Alembic upgrade head / current（若已有环境依赖），Copilot --check、rulebook pin、历史重放；命令按仓内当前实际约定。任何缺环境/依赖项如实报告，不能报假绿。

## 7. 真实成片 A/B 测试与验收协议（开发阶段执行，不是运行态门禁）

### 7.1 实验设计

使用 RTX 5080 16GB 开发机、现有本地模型与隔离测试根/端口（不得硬编码用户生产目录）。优先拿用户真实失败镜的已有冻结请求和素材；不可取得则用合法自制替代夹具，注明不复现原问题。测试由现有项目正常生产入口发起，禁止直接绕过实际流程证明集成成功。低耗时预试使用用户允许的已有低分辨率/短时策略，正式选样用同一设置，关闭未测试的可选后处理。

每类先用至少 2 个固定种子（例如 77、1234，明确只是测试默认建议），成对测试；算力不足先跑重点样本一组并明确不足，不能以单 seed 宣称稳定改善。每对只改变一个因素；维持权重/量化/加速、seed、时长、画幅、分辨率、FPS、参考哈希与顺序、策略相同（唯一被测因素除外）。同场多镜的连续性来源须固定或记录动态变化，若实际变化使 A/B 不可比则另列技术验证、不计艺术对照。逐一保存有效 prompt、实际 graph SHA、所有参考 slot、媒体 sha、route、seed、耗时、VRAM、输出时长/尺寸/音轨、错误/回退原因；运行前记录基线 SHA 和真实模型身份。不要用不同版本素材误作严格 A/B。

| 组 | 样例 | A（现有基线）/B（唯一变化） | 观察点 |
|---|---|---|---|
| A1 | 单人着甲走向军阵 | 同参考，旧编译 vs 新编译 | 步态、脚接触、重心、滑步、镜头目的 |
| A2 | 单女无内切，尾部转身 | 旧编译 vs 新编译 | 身份、性别/服装突变、转身自然度 |
| A3 | 男主特写、其他将领画外 | 旧自动参考集 vs 最小有效集（保持文本语义，必要标签同步重编号） | 乱入、主体身份、景别 |
| A4 | 宋金两军远距全景→特写→回全景 | 基线 vs 最小集/收束表达（分别对照） | 阵营/尺度/轴线/方向、回景一致 |
| B1 | 骑兵冲锋 | 同 prompt 语义，无动作视频 vs 有匹配骑马视频及必要引用句 | 马存在、人马联动、漂浮/穿插 |
| B2 | 步行/奔跑或武打 | 无视频 vs 有匹配视频 | 动作自然、身份/背景泄漏 |
| B3 | 固定跟拍/横移 | 无运镜视频 vs 有匹配运镜视频 | 镜头轨迹、稳定构图、无无故切换 |
| B4 | 中文对白单镜/双人、无对白环境镜 | 基线音频装配 vs 按需音色及声场表达 | 声音身份、语种、旁白、口型 |
| C1 | 明确首帧空镜/首尾帧、含视频续镜、同场 cut | 沿现有 route 验证模式及依赖回退 | 无错路由、无首镜污染、续镜与切机位 |
| C2 | 角色近景、战场远景 | 基础 vs 单项现有高清选项 | 细节、闪烁、耗时/显存 |

优先 A1/A2/A3/B1/B4，预算允许扩展其余。必须明确各组实际跑了几个配对、失败/未执行原因；不能以少量成功的最佳样片掩盖失败样片。四阶至少有一条真实人工多参考镜及一条混合路由/交付验证，七阶至少有一条真实多镜交付验证；实际依赖未就绪则记录，不新增安装阻断。

### 7.2 艺术评价表

建议人类盲评随机 A/B 顺序（用户可复核）；现有 VLM/ASR 若已配置且校准可作为 advisory 证据，缺失/低置信度不改变生产成功状态、不强制下载、不强制复拍。每组记录 0–4 分：身份稳定、动作自然、空间/连续性、导演意图与摄影、声场/语言、画面质量（不适用记 N/A）。0=严重失真，1=明显问题，2=可用但缺陷明显，3=自然基本符合，4=优秀；记录具体帧/秒、缺陷类别和观察，不强行量化未观察到的事实。

单独统计滑步、无马骑乘、瞬时身份改变、画外角色乱入、严重距离错误、非预期旁白/语种等发生次数、总样本、生成成功率及耗时。展示逐对 A/B 改善、持平、退化，列出失败样本。样本有限不做泛化保证。候选新默认仅在真实比较呈现改善且关键事实、语音、连续性、运行稳定性无已观察严重退化时采用；若无改善，收束候选可继续留作测试策略或保留旧默认，由证据决定，不引入用户端额外开关。建议的评分与选择是本轮开发验收标准，不写入生产 gate 或自动拒绝机制。没有人工/真实审片时艺术状态保持 pending_review/PARTIAL；不冒称 PASS。

## 8. 非回归清单（必须核对）

- 历史冻结 compiler 版本、原请求 SHA、manifest labels、策略 hash、旧快照重放；升级后已有项目、存量角色资产、无新字段旧 JSON 可用。
- 两视图左右独立生成再装配的现有入口、角色体态与服装、旧素材可继续用；不回退五视图，不要求再做定妆照。
- 用户设定时长、尺寸、画幅、配音/语言、镜内切点和镜间 CUT、尾帧/同场切机位、空间画外状态不被重写。
- 七阶和四阶原入口、人工原文不可自动重写、共享素材与 H3 制片、基础配置一次贯通；无第二套 Agent、模式策略、执行链、工作流/独立 renderer。
- 现有自动整备、下载登记、可选依赖回退、低显存 attention/OOM 回退保持；无新增基础配置门禁、额外网络请求、强制素材下载。
- 明确模式/参考/策略真正不合法仍沿原错误；禁止把 aesthetic advisory、缺可选动作参考或缺可选 Motion LoRA 变成失败。预览可读/编辑不受不相关执行依赖影响。
- 实际 graph、提交 ACK、音视频输出、重试/恢复/补拍、成片 EDL、连续性 lineage、资源释放走旧执行者。真实依赖缺失按旧路径处理，不重复投递、不假造结果。

## 9. 交付物、回滚与提交边界

1. 在当前本地 main 提交范围内交付实现、针对性测试与文档。保留用户未提交内容，不创建第二开发 worktree，不 merge 方案分支。是否 commit/push 按用户本轮授权执行；未另获明确授权不得 push main、创建 PR 或强制推送。方案分支仅存方案文档。
2. 新建仓内验收报告 docs/ACCEPTANCE_20261208_H3_NATIVE_MULTIMODAL_DIRECTOR_CONVERGENCE.md（如已有同名，用版本后缀），包含 M0 差异表、最终 SHA、改动文件、三原则核验、阶段测试、全量结果、真实 A/B 逐对数据、艺术状态、未验证硬件/路径与剩余问题。
3. 二进制/视频/大体积模型/用户资料只保存在隔离证据目录；记录可追溯路径与 SHA，不入 Git。保留日常配置和作品，测试结束走原受管释放，核验资源/端口及环境未被污染。
4. 回滚以兼容历史 compiler/快照、恢复旧默认和现有策略为主；必要时对本轮独立变更做普通 revert，不用 reset/clean/force push，不删除用户素材。若某个优化无艺术收益，保留未启用或移除本轮候选代码，不牵连此前已稳定能力。
5. 结果分为 ENGINEERING PASS/PARTIAL/FAIL 与 ARTISTIC PASS/PARTIAL/PENDING_REVIEW/NOT_RUN 分别报告；标明真实测试范围（RTX 5080 并非 4070/5090 真机验收），列出本轮未能证实的官方手册正文及本地 1440p 支持，禁止虚报。

## 10. 开工命令与顺序

从本机正式仓执行（仅示意，适配 PowerShell/git 环境）：

```powershell
git status --short
git switch main
git fetch origin docs/h3-native-multimodal-director-convergence-20261208
git show origin/docs/h3-native-multimodal-director-convergence-20261208:docs/plan_20261208_h3_native_multimodal_director_convergence_v1.md
git rev-parse HEAD
```

若 fetch 未更新远端跟踪引用，可执行：
```powershell
git fetch origin refs/heads/docs/h3-native-multimodal-director-convergence-20261208:refs/remotes/origin/docs/h3-native-multimodal-director-convergence-20261208
```

不 checkout/merge 文档分支。若工作区有修改且切分支可能覆盖，先保留原状态并按实际情况处理，禁止破坏用户工作。M0+M1 → M2 → M3，阶段各跑专项，M3 合拢后全量 8 分片与前端全量。真实 A/B 尽量在对应阶段开展，避免等到全部工程完成才发现艺术反例。只交付必要变更；所有未验证项如实标注。

## 11. 最终完成定义

本轮不是“让 H3 更听话”的规则堆叠，而是同一导演意图经最少必要的文字与适当的多模态条件传入同一个 H3 执行链；把画外事实保留在世界层，把画内动作交给视频参考与模型，把语言/音色交给明确的声音语义，把模式和策略交还原唯一裁决。能够证明改善才升级默认，不能证明的保持现状。三原则、零新增阻滞、两线独立与已有用户操作方式不变。
