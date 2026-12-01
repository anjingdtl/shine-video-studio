# Shine Video Studio — 七阶段流水线 H3 实测防踩坑体系内化（P0–P2 / `compiler 2.14.0`）建设方案

- **文档版本**：V1.0（2026-12-01，已完成 `AGENTS.md` §1 三原则对抗性审查）
- **基于远端仓基线**：`origin/main` @ `f5dafb14`（`feat(h3): converge director style to image-only and bump compiler to 2.13.0`）
- **最高依据**：[AGENTS.md](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/AGENTS.md) §1 三原则（一套事实、一个裁决、一个执行者）与三条禁令
- **外部经验参考来源**：吸收社区实测项目 [swan7-py/MiniMax-H3-Skills-Local](https://github.com/swan7-py/MiniMax-H3-Skills-Local)（[h3-video-prompt-cn](https://www.google.com/search?q=https://github.com/swan7-py/MiniMax-H3-Skills-Local/blob/main/h3-video-prompt-cn/SKILL.md)、[h3-camera-motion-lib](https://www.google.com/search?q=https://github.com/swan7-py/MiniMax-H3-Skills-Local/blob/main/h3-camera-motion-lib/SKILL.md)、[`08-lora-catalog.md`](https://github.com/swan7-py/MiniMax-H3-Skills-Local/blob/main/h3-camera-motion-lib/references/08-lora-catalog.md)、[`09-reality-and-pitfalls.md`](https://github.com/swan7-py/MiniMax-H3-Skills-Local/blob/main/h3-camera-motion-lib/references/09-reality-and-pitfalls.md)）中的实跑防翻车方法论；因上游无开源协议声明，**所有入库文本与代码均为 Shine 原创重写（`Shine-Original` / `Apache-2.0`），不原样拷贝上游文件**。
- **明确保留的产品不变量（P0–P2 全程不得破坏）**：
  1. **零 UI 负担**：不新增全局“文戏 / 武戏”开关、不新增快捷预设入口、不向 `StyleBible` 追加新字段（保护 `extra="forbid"` 与历史快照 canonical hash）。
  2. **Ref2VA 唯一模式不变**：严格遵守 [backend/shine/h3/mode\_policy.py](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/backend/shine/h3/mode_policy.py)（`shine-ref2va-only/1.0`），绝不引入 T2VA/I2VA 旁路模式；强锁起手构图仅在 Ref2VA 框架内通过首帧锚与景别锁实现。
  3. **既有风格与音频不变量**：保持角色定妆参考图最高霸权、原生非剧情配乐默认关闭（`non_diegetic_music = N/A`）、以及 `f5dafb14` 刚收敛的“导演风格仅作用于出图阶段（image-only）”边界。
  4. **历史编译器回放零破坏**：`<= shine-h3-compiler/2.13.0` 所有已冻结快照输出字节 100% 不变，新编译行为仅在 `shine-h3-compiler/2.14.0` 生效。
  5. **`manual4` 严格隔离**：本方案面向 `director7` 七阶段主链及共享底座（`foundation/h3_audio.py`、`h3/compiler.py`），不得破坏 `manual4` 既有合同与测试。

## 1. 远端现状核验与 P0–P2 缺口映射

经核验远端 `origin/main` @ `f5dafb14`，Shine 已具备文学 V5.1 + 分块落镜 V1、`CinemaSkillRegistry` 可插拔影艺技能机制（6 个内置技能，单文件 ≤ 32KB、单次注入 ≤ 1200 tokens、SHA-256 钉死）、`H3PromptCompiler` 2.13.0（含 2.11 分档语速与表演正向清洗、2.12 姿态连续与道具接地、2.13 导演风格出图收敛）以及 `quality/gates.py` 多维质检门禁。对照全链路 7 个阶段，仍有以下精确缺口可分 P0–P2 闭环补齐：

| 阶段 | 远端源码精确落点 | 现网隐患 / 缺口 | 归属 Phase |
| :--- | :--- | :--- | :---: |
| **1. 创意与剧本** | [backend/shine/literary/drama.py](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/backend/shine/literary/drama.py)<br>[config/cinema\_skills/observable-action-performance/SKILL.md](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/config/cinema_skills/observable-action-performance/SKILL.md) | 仅严控对白时长，对短 beat（≤5s）纯动作堆砌无上限；编剧偶发输出比喻动词、精细手势与跨段惰性回指（“承接上一段”），打斗/奇观缺物理因果与四拍结构。 | **P0** |
| **2. 剧本统筹** | `backend/shine/literary/drama.py`（`check_drama_scene`）<br>`backend/shine/literary/blueprint.py` | `SceneSlot` 尚未显式标记场次偏文/偏武特征，下游 `derive_task_tags()` 无法无感精准分流；L0 未扫描跨段惰性回指与持续持握道具失踪。 | **P0** |
| **3. 镜头拆解** | [backend/shine/agents/cinema\_skills.py](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/backend/shine/agents/cinema_skills.py)<br>[config/cinema\_skills/motivated-camera-and-composition/SKILL.md](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/config/cinema_skills/motivated-camera-and-composition/SKILL.md)<br>[config/cinema\_skills/physical-continuity-and-anti-glitch/references/common-h3-continuity-anomalies.md](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/config/cinema_skills/physical-continuity-and-anti-glitch/references/common-h3-continuity-anomalies.md) | `derive_task_tags()` 缺少 `combat` / `vfx` 自动派生；摄影师技能缺少 H3 运镜变量纪律（摇镜不写焦距、推拉锁焦距、整圈同给圈数与起止时刻）；场记技能缺少泛称回指与动作超载巡检项。 | **P0** |
| **4. 拍摄素材准备** | `backend/shine/materialprep/image_prompts.py`<br>`backend/shine/materialprep/catalog.py` | 道具生图未明文锁定“一图单态”与部件次序（自下而上）；若素材图含双态并排缺少区域元数据（`left` / `right`）；缺少原始图源防级联污染检查。 | **P1** |
| **5. 导演包** | [backend/shine/foundation/h3\_audio.py](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/backend/shine/foundation/h3_audio.py)<br>[backend/shine/h3/compiler.py](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/backend/shine/h3/compiler.py)<br>[backend/shine/h3/spec\_review.py](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/backend/shine/h3/spec_review.py) | `sanitize_positive_performance_text()` 仅覆盖表演/说话否定，未覆盖镜头“恒定陈述”（`stays in place / no shake / does not turn`）与通用裸否定；`spec_review.py` 未检查 Markdown `**`、跨批词与 `<Subject N>` 正文回指覆盖率；非手持接地句式未补“正下方影子相接”物理证据；窄画幅横移缺单人排他防复制句。 | **P0** |
| **6. 视频生产** | [backend/shine/comfyops/loras.py](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/backend/shine/comfyops/loras.py)<br>`backend/shine/comfy/graph_compiler.py` | H3 专用运镜/搏斗 LoRA（360° 环绕、急推、荷兰角、搏斗）尚无受管意图路由台账；`motion-context` 跨段续接若未来启用，缺少 22 帧（`0.917s`）时间戳偏移纯函数底座。 | **P2** |
| **7. 后期成片** | [backend/shine/quality/gates.py](https://www.google.com/search?q=https://github.com/anjingdtl/shine-video-studio/blob/main/backend/shine/quality/gates.py)<br>`backend/shine/quality/basic_review.py` | 缺少高信噪比 H3 专属自动门禁：起手前 5 帧跳帧检测、baked-in 内容黑边检测、带分数与框面积过滤的双脸防误检；失败重抽未固化“换种（seed）优先于改词”策略。 | **P1** |

## 2. `AGENTS.md` §1 三原则对抗性审查与收敛声明

| 原则 / 禁令 | 潜在违背风险 | 本方案的唯一收敛设计 |
| :--- | :--- | :--- |
| **一套事实（Single Source of Truth）** | 在 `drama.py`、`compiler.py`、`spec_review.py` 三处各自维护一套否定词表或跨批词表，导致口径漂移。 | 所有 H3 正向清洗与两级否定/恒定陈述规则**唯一落在 `backend/shine/foundation/h3_audio.py`**，由 `compiler.py`（清洗执行）与 `spec_review.py`（只读告警）同源导入；可插拔影艺技能唯一台账仍为 `config/cinema_skills/manifest.json`；H3 运镜 LoRA 意图台账唯一落在 `config/h3_motion_lora_presets.json` 并经 `comfyops/loras.py` 读取。 |
| **一个裁决（Single Verdict）** | 为文戏/武戏或防踩坑另建平行门禁模块或新数据库状态字段。 | 文学 L0 裁决仍在 `drama.py::check_drama_scene()`；提示词审校仍在 `h3/spec_review.py::review_h3_prompt()`；成片质检仍在 `quality/gates.py::evaluate_gates()`；**不新增数据库表、不新增状态列、不改 `StyleBible` 字段**。 |
| **一个执行者（Single Executor）** | 让 LLM 技能直接拼装六段 H3 提示词，绕过 `H3PromptCompiler`；或新增手动画风/武戏开关入口。 | `H3PromptCompiler` 保持唯一提示词编译输出路径；`CinemaSkillRegistry.select_skills_for_role()` 保持唯一技能注入入口；`comfy/graph_compiler.py` 保持唯一 ComfyUI 工作流图装配入口。 |
| **三条禁令自检** | 新增“文戏/武戏”UI 入口或叠床架屋式检查。 | 零新增 UI 入口、零新增状态、所有新规则全部收敛进既有裁决函数，且 `spec_review.py` 严格维持 `severity = "warning"` 非阻断建议口径。 |

## 3. Phase P0 详细设计（文学源头防坑 + 可插拔技能分流 + `compiler 2.14.0` 与审校护栏）

### 3.1 文学源头防踩坑（`backend/shine/literary/drama.py`）

1. **编剧 System Prompt 增补 4 条极简可拍性铁律（≤ 180 字，不挤占叙事预算）**：
   - **单拍动作上限**：单个短节拍（≤5 秒）最多承载 1–2 个可见核心动作，多动作拆为相邻节拍。
   - **开场自含**：每个节拍的动作与持握状态独立成立，严禁出现“承接上一段 / 延续上一镜 / 如上 / 为下一段留白”等跨段惰性回指。
   - **正向物理描写**：用正向可见状态替代裸否定（写“空荡石阶 / 赤手垂落”而非“没有行人 / 手里没拿东西”），去比喻动词与精细手指数。
   - **实名指代**：已建档角色与持续持握道具在出场与关键动作中直接使用实名，不退化为“一道人影 / 某男子”。
2. **L0 确定性巡检扩充（收敛进 `check_drama_scene()`，仅发 `WARNING` / `LOCAL_REVIEW`，不硬卡创意）**：
   - 新增 `CROSS_BATCH_REFERENCE_DETECTED`：检测 beat 文本中的跨段回指词（`承接上一段`、`延续上一段`、`接着上一镜`、`为下一段`、`previous shot` 等）。
   - 新增 `BEAT_ACTION_OVERLOAD`：对无台词或极短台词的短 beat（`<= 5.0s`），若包含 ≥ 3 个顺序动作连接词（如“先…接着…然后…随后…”或超过 3 个独立动词分句）给出动作过密提示，建议拆分 beat。

### 3.2 文武场次无感分流与可插拔 `CinemaSkillRegistry` 增量（`backend/shine/agents/cinema_skills.py` + `config/cinema_skills/`）

1. **`derive_task_tags()` 无感派生 `combat` / `vfx` / `orbit` 标签（零 UI 改动）**：
   - 在 `backend/shine/agents/cinema_skills.py::derive_task_tags()` 中，基于现有 `brief`、上游 `ScriptBreakdown` 的 `beat_energy`（`erupt` / `pressure`）、以及动作/兵器/特效关键词（如“交锋、劈、斩、刺、挥剑、刀光、剑气、法阵、冲击波、爆炸、搏斗、sword、clash、slash、blast、spell”），自动派生 `combat` / `vfx` 标签；检测“环绕、360、orbit”自动派生 `orbit` 标签。
   - 纯对话文戏不会命中 `combat` / `vfx`，**零额外 token 消耗**。
2. **增量升级现有 2 个技能 + 新增 1 个垂直按需技能（全部 `license: "Shine-Original"`，单文件 < 8KB，无 `https?://` 与 shell 命令）**：
   - **升级 `observable-action-performance`**（`roles: ["scriptwriter"]`）：新增 reference `references/action-causality-and-choreography.md`（绑定 tags: `["combat", "vfx", "action", "prop"]`），写入“物理因果四步（起势→轨迹→可见中间态→结果）、破坏形态镜像攻击轨迹、大招/奇观四拍（起手/成形/画面尺子放大/三层命中反馈）、慢动作写‘慢下来但仍在推进’、去精细手指数改大肢体发力”。
   - **升级 `motivated-camera-and-composition`**（`roles: ["cinematographer"]`）：新增 reference `references/h3-camera-variable-discipline.md`（绑定 tags: `["camera_movement", "orbit", "two_shot"]`），写入 H3 运镜变量铁律（摇镜不写焦距、推拉必锁定焦距、变焦明确光学变焦且机位恒定、横移锁定朝向、升降保持水平、整圈环绕必须同时给出圈数与起止时刻、镜头句全部正向化禁用 `stays in place / no shake / does not turn`）。
   - **升级 `physical-continuity-and-anti-glitch/references/common-h3-continuity-anomalies.md`**（`roles: ["continuity_supervisor"]`）：增补 4 条高发巡检项——已定义角色/道具退化为泛称导致脱钩、跨批惰性回指、跨镜持续附属物（披风/双翼/长兵器）在后续镜头正文漏点名、单镜 5 秒动作超载。
   - **同步重算 `config/cinema_skills/manifest.json` 的所有 `sha256`**，确保 `CinemaSkillRegistry.load_all(strict=True)` 100% 通过。

### 3.3 唯一正向清洗底座 + `compiler 2.14.0` + `spec_review.py` 机械防线

1. **唯一清洗与检测底座（`backend/shine/foundation/h3_audio.py`）**：
   - 新增唯一纯函数 `sanitize_h3_camera_and_motion_text(text: str) -> str`：将常见英文“恒定陈述”与镜头裸否定（`the camera stays in place`、`does not turn`、`with no shake`、`without shaking`、`focal length stays the same`、`frozen still`、`does not move`）精准转写为正向可执行句（如 `camera position stays locked at a single point`、`camera heading stays locked in one direction`、`smooth steady motion`、`focal length stays locked at one setting`）；保留替换式否定（如 `instead of ...` / `replaces ...`）。
   - 新增唯一纯函数 `find_h3_antipitfall_findings(prompt: str, sections: dict[str, str], *, mode: str) -> list[dict[str, str]]`：供 `spec_review.py` 调用，检测：
     - **Markdown 装饰符号残留**（`H3_FORMATTING`：提示词正文含 `**`、`##` 等）；
     - **跨批引用词残留**（`H3_SELF_CONTAINED`：`previous shot / continuing from the previous clip / 承接上一段 / 为下一段`）；
     - **裸否定与恒定陈述残留**（`H3_NEGATION`：两级判定，命中裸否定/恒定陈述报警，命中替换式否定白名单放行）；
     - **已定义 `<Subject N>` 正文回指缺失**（`H3_SUBJECT_BACKREF`：在 `subject_definitions` 定义但 `detailed_description` 中未出现 `<Subject N>`，或同批多镜里持续道具在后镜漏点名）；
     - **内部状态词残留**（`H3_INTERNAL_TOKEN`：参考定义中混入 `final version / v2 / 定稿 / 最终版`）。
2. **`backend/shine/h3/compiler.py` 升版 `shine-h3-compiler/2.14.0`**：
   - 完整接续版本链：新增 `LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION = "shine-h3-compiler/2.13.0"`、`LEGACY_2130_VERSIONS = (*LEGACY_2120_VERSIONS, LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION)`，更新 `COMPILER_VERSION = "shine-h3-compiler/2.14.0"` 与 `KNOWN_COMPILER_VERSIONS`，新增唯一门控 `antipitfall_v214 = compiler_version not in LEGACY_2130_VERSIONS`。
   - 当 `antipitfall_v214` 开启时：
     - 在 `_camera_sentence()` 与 `_camera_narrative()` 输出前调用 `sanitize_h3_camera_and_motion_text()`；
     - 在 `_non_held_prop_support_phrase()` 中增强物理共面证据，对桌面/地面支撑道具补齐接触与正下方投影短语（`resting flush on ..., casting a contact shadow directly beneath it`）；
     - 在 `_environment_sentences()` 确保输出紧凑描述式环境句，不把非交互背景物件拼成清单式枚举；
     - 对单人窄画幅或横向跟踪运镜（`lateral_track` / `truck` 且单角色出场），追加正向单人排他锚句（`only <Subject N> appears in frame throughout`），防范窄画幅双主体复制；
     - 在最终拼装后执行 Markdown 装饰符号（`**`）剥离兜底。
   - **严格保障**：当传入 `compiler_version <= "shine-h3-compiler/2.13.0"` 时，上述逻辑全部旁路，历史快照输出字节 100% 不变。
3. **`backend/shine/h3/spec_review.py`**：
   - 在 `_RULE_BY_CODE` 注册上述新码（全部映射为 `severity = "warning"`），在 `review_h3_prompt()` 末尾调用 `find_h3_antipitfall_findings()` 追加建议，不改变任何既有阻断语义。

## 4. Phase P1 详细设计（素材准备防线 + 成片高信噪比质检门禁）

### 4.1 拍摄素材准备规范强化（`backend/shine/materialprep/image_prompts.py` + `backend/shine/materialprep/catalog.py`）

1. **道具生图“一图单态 + 部件次序”默认契约**：
   - 在 `materialprep/image_prompts.py` 的道具（`prop`）生图提示词模板中，明确默认生成单一物理形态（禁止自动拼装“收拢+展开”双态同框），对长柄武器/手持器物显式写出部件结构次序（grip → guard → blade → tip），对大型附属物（翼、长披风、巨剑）要求标注相对人体尺度参照。
2. **多态参考图方位元数据（可选兼容，零破坏）**：
   - 若用户手动上传了双态并排道具参考图，支持在资产 metadata 中记录 `layout_regions`（如 `[{"label": "closed", "region": "left"}, {"label": "open", "region": "right"}]`），由 `H3PromptCompiler`（`2.14.0+`）自动按区域拆分为独立 `<Subject>` 并在定义中锚定 `on the LEFT / RIGHT of <Picture N>`。
3. **原始图源防级联漂移提示**：
   - 在素材采纳/绑定侧检查是否将先前渲染视频抽帧作为角色定妆照或道具母图回灌，给出非阻断提醒（引导使用原始定妆照母图，保留用户最终决定权）。

### 4.2 后期成片高信噪比门禁与换种优先重试（`backend/shine/quality/gates.py` + `backend/shine/quality/basic_review.py`）

严格遵循 [`09-reality-and-pitfalls.md`](https://github.com/swan7-py/MiniMax-H3-Skills-Local/blob/main/h3-camera-motion-lib/references/09-reality-and-pitfalls.md) 的可测性边界——**只引入高信噪比开关量指标，绝不引入高误报启发式（如 Hough 测荷兰角、全局帧差测抖动或运镜好坏）**：

1. **新增 4 项高信噪比技术检测（收敛进 `TechnicalQCResult` 与 `quality/gates.py::_technical_gate()`）**：
   - **起手跳帧检测（`opening_frame_jump`）**：计算前 5 帧相邻平均绝对差，识别首帧锚导致的异常起手跳变（阈值配置化，默认仅 `WARNING`）。
   - **内容黑边检测（`baked_in_letterbox`）**：抽样检查画面上下/左右边缘纯黑条带占比，识别模型自造的 baked-in letterbox（流分辨率合格但有效画面被压扁）。
   - **360° 环绕闭环相关度（`orbit_loop_closure_corr`）**：仅对显式标注 `orbit_360` 的镜头计算首末帧灰度相关系数（`< 0.85` 标 `WARNING`），非环绕镜头跳过。
   - **防误检双脸计数（`duplicate_face_filtered`）**：仅对单角色镜头，在人脸检测结果上增加置信度门槛（`score >= 0.65`）与最小相对框面积门槛（`>= 0.25 * primary_face_area`），过滤背景石雕/装饰误检后再报疑似双主体。
2. **重试策略元数据（换种优先于改词）**：
   - 当镜头因起手构图偏差、轻度跳帧或偶发双脸触发重试建议时，在 `GateOutcome` 的建议载荷中优先输出 `recommended_action = "reseed_first"`（同提示词换新 `seed` 重跑），避免首轮就盲目改写已冻结提示词。

## 5. Phase P2 详细设计（ComfyUI 专用运镜/搏斗 LoRA 意图路由 + `motion-context` 偏移底座）

### 5.1 专用 H3 运镜/搏斗 LoRA 意图路由台账（`config/h3_motion_lora_presets.json` + `backend/shine/comfyops/loras.py` + `backend/shine/comfy/graph_compiler.py`）

- **与 `2.13.0` 导演风格收敛严格正交**：`f5dafb14` 将“画风/导演风格”收敛为出图阶段（image-only），本能力**不碰画风**，仅服务于 H3 视频生成层的**物理运镜与搏斗动作增强**。
- **路由铁律（专用 > 原生不挂 > 通用 Jojocodex）**：
  - 默认不挂任何通用运镜 LoRA（明确禁止自动挂载 `camera_motion_h3_lora_v1_3000_pruned`）；
  - 仅当镜头元数据显式声明特定运镜/搏斗意图 **且** 对应 safetensors 文件已在本地受管 LoRA 目录（`<日常数据目录>\comfyops\isolated-packages\`）发现并验证通过时，才在 `graph_compiler.py` 按台账挂载并注入对应触发词；本地未安装时**静默降级为原生 H3 渲染**，绝不阻断生产：

| 镜头意图标识 | 推荐专用 LoRA（按本机已安装匹配） | 建议权重 | 触发词处理 | 叠加顺序 |
| :--- | :--- | :---: | :--- | :--- |
| `orbit_360` | `minimax_h3_flf2v_lora_v1` | `1.0` | 从 safetensors `__metadata__.ss_tag_frequency` 读取完整 caption | 单挂 |
| `crash_zoom` | `Crash_Zoom_MinimaxH3_v1` | `1.0` | 无 | 单挂 |
| `dutch_angle` | `H3_Dutch_Angle_Slider_v1` | `2.0`（`1.0 ≈ 20°`） | 无 | 单挂 |
| `combat_melee` | `H3_Combat_V2` + `Motion_Repair_V2` | `0.9` / `0.7` | 无 | `Combat_V2 → Motion_Repair_V2` |
| `combat_weapon` | `H3_Combat_V2` + `Bunny_weapon_combatV1` + `Motion_Repair_V2` | `0.9` / `0.9` / `0.7` | 无 | `Combat_V2 → weapon → Motion_Repair_V2` |

### 5.2 `motion-context` 跨段续接时间戳偏移纯函数（`backend/shine/h3/compiler.py`）

- 为后续长镜跨段续接预留唯一纯函数 `apply_motion_context_offset(timestamp_s: float, *, segment_index: int, overlap_frames: int = 22, fps: float = 24.0) -> float`：
  - `segment_index == 0`（首段）：原样返回，不做偏移；
  - `segment_index >= 1`（续接段）：自动叠加 `overlap_frames / fps`（默认 `22 / 24 ≈ 0.917s`），并同步受 `<= 15.0s` 边界校验保护；
  - 默认关闭，仅当显式启用 `motion_context_enabled=True` 时生效，零影响当前单镜独立生成。

## 6. 改动模块清单、净代码量估算与分阶段工期

| Phase | 涉及模块 / 文件 | 预估净增/改行数 | 离线开发与回归工期 | 本地真机复验工期 |
| :---: | :--- | :---: | :---: | :---: |
| **P0** | `backend/shine/literary/drama.py`<br>`backend/shine/agents/cinema_skills.py`<br>`config/cinema_skills/`（3 处技能与 `manifest.json`）<br>`backend/shine/foundation/h3_audio.py`<br>`backend/shine/h3/compiler.py`（`2.14.0`）<br>`backend/shine/h3/spec_review.py`<br>`backend/tests/test_h3_antipitfall_p0_v214.py` | ~280 业务行<br>+ ~220 测试行 | 0.5–1 天（Antigravity 单轮） | 1 轮快速 8 镜复验（~15 分钟） |
| **P1** | `backend/shine/materialprep/image_prompts.py`<br>`backend/shine/materialprep/catalog.py`<br>`backend/shine/quality/basic_review.py`<br>`backend/shine/quality/gates.py`<br>`backend/tests/test_h3_antipitfall_p1_material_and_qc.py` | ~220 业务行<br>+ ~180 测试行 | 0.5–1 天（Antigravity 单轮） | 1 轮快速 8 镜 + 质检报告复验（~15 分钟） |
| **P2** | `config/h3_motion_lora_presets.json`<br>`backend/shine/comfyops/loras.py`<br>`backend/shine/comfy/graph_compiler.py`<br>`backend/shine/h3/compiler.py`（偏移纯函数）<br>`backend/tests/test_h3_antipitfall_p2_motion_lora_and_offset.py` | ~180 业务行<br>+ ~150 测试行 | 0.5 天（Antigravity 单轮） | 按需针对已装专用 LoRA 跑 2–4 镜对照 |
| **合计** | — | **~680 业务行 / ~1230 总行** | **1.5–2.5 天（离线）** | **~30–45 分钟（GPU）** |

## 7. 分 Phase 核验、离线回归矩阵与本地真机验收口径

### 7.1 分 Phase 离线强制门禁（每阶段完成必须全绿才可进入下一阶段）

1. **Phase P0 验收门槛**：
   - `pytest backend/tests/test_h3_antipitfall_p0_v214.py` 全绿，重点断言：
     - `shine-h3-compiler/2.13.0` 及更早版本快照输出**字节 100% 不变**；
     - `2.14.0` 正确正向化 `stays in place / no shake / does not turn`，同时不误伤替换式否定；
     - `spec_review.py` 准确报出 `**` 残留、跨批词、裸否定与未回指 `<Subject N>`，且 `severity` 全部为 `warning`；
     - `CinemaSkillRegistry().load_all(strict=True)` 校验全部 SHA-256 与安全策略零报错；
     - 文戏 brief 不触发 `combat` / `vfx` 标签，武戏 brief 精准命中且 token 不超过 `1200` 上限。
   - 既有回归套件全绿：`test_v3_p4_cinema_skills.py`、`test_literary_drama.py`、`test_literary_v51_*`、`test_h3_compiler*.py`、`test_director_style_image_only_v213.py`、`test_posture_and_prop_grounding_v212.py`、`backend/tests/manual4/`。
   - `ruff check backend` 零新增告警。
2. **Phase P1 验收门槛**：
   - `pytest backend/tests/test_h3_antipitfall_p1_material_and_qc.py` 全绿，重点断言：
     - 道具生图 prompt 默认包含单态与结构次序要求；带 `layout_regions` 的双态道具图在 `2.14.0` 正确拆分为双 `<Subject>`；
     - 合成测试帧准确触发 `opening_frame_jump`、`baked_in_letterbox`、`orbit_loop_closure_corr` 与过滤误检后的 `duplicate_face_filtered`（低分/小面积背景框不误报）；
     - 轻度异常门禁输出 `recommended_action == "reseed_first"`。
   - 既有 `test_image_prompt_v6_alignment.py` 与质检相关测试全绿。
3. **Phase P2 验收门槛**：
   - `pytest backend/tests/test_h3_antipitfall_p2_motion_lora_and_offset.py` 全绿，重点断言：
     - 常规镜头（无专用意图）默认挂载 0 个运镜 LoRA，且永不自动挂载 Jojocodex 通用运镜 LoRA；
     - 本地缺失专用 LoRA 时静默降级原生 H3 不报错；本地存在时按精确权重与叠加顺序装配；
     - `apply_motion_context_offset()` 首段偏移 `0.0s`，第 2 段精确偏移 `+0.917s`（`22/24`）。
   - 既有 `test_style_lora_assembly.py`、`test_graph_compiler.py`、`test_director_style_image_only_v213.py` 全绿。

### 7.2 本地快速真机复验口径（固定配方）

- **硬件运行配置**：**0.5 倍分辨率、无二采（关闭二次采样）、无 2X（关闭 2 倍超分）、PDD 8 步加速**，固定跑 **8 镜**（建议含 4 镜文戏对峙 + 4 镜动作/兵器交锋）。
- **真机抽查重点**：
  1. 文戏场是否保持静机位稳态、无动作 LoRA 污染、无否定词误触发；
  2. 武戏场是否不再出现“5 秒吞掉后半动作”“武器倒握/浮空”“跨镜丢道具”或“大招一闪而过”；
  3. 窄画幅横移镜头是否消除双主体复制；
  4. `gates.py` 输出的跳帧/黑边/双脸报告是否与肉眼抽帧一致，且无背景误检。
- **证据归档**：按 `AGENTS.md` §2 写入 `<测试根>\acceptance\<轮次>\evidence`（入库汇总放 `docs/evidence/20261201-h3-antipitfall-v214/`），不得污染 `.local-data` 或仓库根。
