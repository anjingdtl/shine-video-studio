# Shine Video Studio — AI 短剧「世界舞台 + 摄影机优先」统一导演调度架构重构方案（V1）

> **文档编号**：`plan_20261129_unified_directing_world_camera_v1`
> **建议落盘路径**：`docs/plan_20261129_unified_directing_world_camera_v1.md`
> **开发基线**：本地 `main` 分支（基于 `f5664d73` / 编译器 `shine-h3-compiler/2.9.0` 及本机最新提交）
> **架构最高依据**：`AGENTS.md` 核心原则「一套事实、一个裁决、一个执行者」、三条禁令、不可变历史编译器版本铁律、8 分片并行回归及 2026-11-27 日常工作台启动配置交还裁定

---

## 一、项目现状架构回顾与三原则体检

### 1.1 当前主链架构全景

经过前几轮建设，Shine 的 V4 导演主链已具备较完整的单点能力：

```text
SeriesArchitecture（整集分场与时长权重，crew_prompts.py）
   ↓
DramaSceneScript（分场节拍 B1..Bn + beat_energy，film_contracts.py / drama.py）
   ↓
SceneShotBoard（分镜切分、机位、站位、环境、对白，scene_director.py）
   ↓
Acting Pass（2–4 镜表演组：五官肌肉阶梯、四维声学、camera_beat、world_reaction、sfx，acting_director.py）
   ↓
Continuity Verdict（唯一分镜裁决口，continuity_engine.py）
   ↓
Reference Manifest & Angle Routing（人物五视图 + 场景四视图单/双角原图展开 + 道具绑定，services.py）
   ↓
H3PromptCompiler（唯一提示词编译器，当前 shine-h3-compiler/2.9.0，compiler.py）
```

在 `2.5.0 → 2.9.0` 的多轮真机实测中，**人物身份（五视图）、场景四视图无分屏路由、五官演技、四维声学、千军万马纵深、全景生态与物理 Foley 音效、禁模型自生配乐**均已逐项验证达标。

### 1.2 对照「三原则」暴露的 3 个根源性结构债务

然而，从跨题材通用 AI 短剧制作的视角复盘，当前系统反复出现“角色背对敌人格挡、双方未面对面、中景说话人被前景大脸抢走口型、已插地道具被重演、全片 8 镜僵死在单一 `front` 机位”等荒诞画面，本质上是 **3 处底层建模错位**，而非局部提示词缺失：

1. **事实层面：用“屏幕二维站位”冒充“三维物理世界”（违反「一套事实」的内聚性）**
   - `ShotSpec.blocking`（`FrameZone + Facing`）只记录人物在画面里的左/右/前/中与 `three-quarter`，**整场缺少一份统一的物理世界舞台事实**。
   - 道具状态（手持 / 拔出 / 插地 / 搁置）藏在自然语言 `posture` 文本里靠正则反推；群演与自然生态虽已写入 `world_reaction`，但缺少与世界方位的稳定挂钩。
2. **调度层面：摄影机与演员本末倒置（机位僵死，硬掰演员迁就镜头）**
   - `DirectedCamera` 虽有 `move` 与 `scene_angle`，但缺少「机位如何围绕世界拍摄当前戏剧焦点」的显式投影模型。
   - 实际运行中，摄影机常停在原地 `front` 不切机位；为了拍清某位主角的五官微表情，系统被迫在屏幕坐标里把前景主角写成 `left_fg + three-quarter` 并注入大段正脸特写词，直接导致**演员在片场扭头看镜头、把后背留给中景冲锋或喊话的对手**。
3. **裁决层面：局部词法补丁越叠越多，缺少电影工业核心公理**
   - 过去几轮每出一个穿帮就在 `continuity_engine.py` 和 `compiler.py` 里加一条局部规则，但最基础的三条影视通用公理（**演员面向剧情对手而非镜头、谁主戏/说话摄影机就切到拍清谁的机位、双人对抗必须有真实反打与同景深/环绕几何**）反而没有成为硬裁决。

---

## 二、总体重构蓝图：六部门统一调度框架（收敛为一）

本方案**不新增平行 Agent、不新建数据库表、不改 `shot.bindings` 资产链路**，而是将散落的局部规则收敛到一套跨题材通用的 **「故事焦点 → 固定物理世界 → 摄影机绕拍投影 → 声画合一」** 统一调度模型上：

| 架构层次 | 统筹部门 | 唯一权威载体 | 核心职责 |
| :--- | :--- | :--- | :--- |
| **L1 故事与戏剧中心** | 编剧 / 导演 | `DramaSceneScript`（`beats[].beat_energy`）+ `DirectedShot`（`camera.focus_subject`） | 明确每一拍谁是视觉与叙事中心（人物 / 对手 / 道具 / 群像），一切调度只为故事服务。 |
| **L2 整场物理世界账本** | 场景 / 演员 / 配角 / 道具 / 群演 | `SceneShotBoard.scene_stage`（整场 1 份轻量世界坐标）+ `CharacterPlacement`（`gaze_target`、`prop_state`） | 独立于摄影机定义物理世界：谁在哪个方位、体态如何、**永远看向哪位对手/目标（绝不看镜头）**、道具当前物理态、群演与环境生态归属哪个方位。 |
| **L3 摄影机绕世界拍摄** | 摄影师 | `DirectedCamera`（`camera_setup`、`focus_subject`、`scene_angle`、`scene_angle_end`、`move`） | 围绕固定世界动态架机与运镜：通过**切机位（正打/反打/单人近景/侧翼全景）**与**动态运镜（推拉摇移转）**去捕捉戏剧焦点，绝不扭转演员迁就固定机位。 |
| **L4 表演与声画合一** | 表演 / 音效 / 剪辑 | `acting_director.py` + `H3PromptCompiler 2.10.0` | 按 `camera_setup` 自适应释放五官微表情、四维声学台词、时间锚定 Foley 音效与全景生态联动；历史版本零漂移回放。 |

### 三原则合规审计（严守 `AGENTS.md` 三条禁令）

1. **一套事实**：世界舞台 `scene_stage` 随 `SceneShotBoard` 落盘，单镜视线 `gaze_target`、道具态 `prop_state` 与机位 `camera_setup / focus_subject` 全部写回同一份 `ShotSpec`（可选字段、空值省略序列化，历史快照哈希零漂移），不另起状态表或第二套台账。
2. **一个裁决**：所有空间几何、机位焦点、反打覆盖与道具状态连续性收敛于 `backend/shine/agents/continuity_engine.py` 唯一裁决口；**用 4 条通用电影公理吸收并替代零碎局部判断**，绝不另起平行检查器。
3. **一个执行者**：`services.py::build_reference_manifest()` 仍是唯一参考图与场景四视图单/双角展开口；`H3PromptCompiler`（升级至 `shine-h3-compiler/2.10.0`）仍是唯一提示词编译口，冻结 `2.9.0` 至 `LEGACY_290_VERSIONS`。

---

## 三、Phase 1 详细设计：世界与摄影机契约 + 唯一裁决公理 + `H3PromptCompiler 2.10.0`

Phase 1 完成数据结构收敛、同义词宽容清洗、4 条通用裁决公理与 `2.10.0` 摄影机优先编译器，可独立通过全量离线回归。

### 3.1 数据契约收敛（`backend/shine/schemas.py` & `backend/shine/agents/scene_director.py`）

所有新增字段均可选且空值不序列化，100% 向后兼容历史项目：

1. **整场物理世界舞台 `SceneStage`**（挂在 `SceneShotBoard.scene_stage: SceneStage | None = None`，整场仅输出 1 次，约 80–120 tokens）：
   ```python
   class StageActorAnchor(APIModel):
       character: str = Field(min_length=1, max_length=80)
       world_zone: str = Field(min_length=1, max_length=40)       # 如 side_a / side_b / behind_counter / doorway
       faces_target: str = Field(default="", max_length=80)       # 默认面向的对手或世界方向
       stance: str = Field(default="", max_length=80)             # 如 on_foot / mounted / seated

   class SceneStage(APIModel):
       layout_summary: str = Field(min_length=1, max_length=240)  # 1 句英文交代整场物理格局与方位对应
       actors: list[StageActorAnchor] = Field(default_factory=list, max_length=12)
       extras_ecology: str = Field(default="", max_length=240)    # 群演/军阵/动物/气象在世界中的方位归属
   ```
2. **演员物理视线与道具态（扩展 `CharacterPlacement`，`schemas.py`）**：
   * `gaze_target: str = Field(default="", max_length=120)`：明确角色此时视线落点（如 `{{C2}}`、`off-frame right toward rival`、`planted blade`），空值不序列化；
   * `prop_state: Literal["held", "drawn", "planted_or_placed", "concealed"] | None = None`：明确绑定道具的真实物理态，空值不序列化。
3. **摄影机机位投影（扩展 `DirectedCamera`，`scene_director.py`）**：
   * `camera_setup: Literal["establishing_wide", "flank_axis_two_shot", "single_focus", "reverse_focus", "ots_focus", "dynamic_orbit", "insert_detail"] | None = None`
   * `focus_subject: str = Field(default="", max_length=80)`：本镜摄影机服务的戏剧主体（角色名 / 道具 / 群像）。
4. **`crew_salvage.py` 宽容归一化**：
   * 新增 `camera_setup`、`prop_state` 的大小写/别名/同义词折叠（如 `"close_up" / "single" → "single_focus"`、`"two_shot" / "flank" → "flank_axis_two_shot"`、`"orbit" → "dynamic_orbit"`、`"planted" / "buried" / "on_table" → "planted_or_placed"`），未知词软降级为 `None`，绝不因枚举拼写触发 `SCHEMA_VALIDATION_FAILED` 阻滞流程。

### 3.2 唯一裁决口收敛：4 条通用影视调度公理（`backend/shine/agents/continuity_engine.py`）

在 `review_scene_board()` 中落地 4 条跨题材通用硬公理（带精确修复指引写入 `REFUSAL_LABELS` 与 `_REPAIRS`），直接终结“标签达标、画面滑稽”：

| 公理编号 | 拦截码 | 通用判定规则 | 根治的典型错位 |
| :---: | :--- | :--- | :--- |
| **公理 1** | `SPEAKER_NOT_PRIMARY_FOCUS` | 单方有台词的镜头中，若同时出现另一名沉默角色且沉默角色处于更近景深（`fg` 压制 `mg/bg`），或摄影机 `focus_subject` 指向非说话人 → **硬拦截**，要求切为说话人单人机位（`single_focus / reverse_focus`）或调整摄影机使说话人不弱于听话人景深。 | 根治前景大脸吸走中/远景说话人台词口型（如 S04 李嗣业替安守忠喊话）。 |
| **公理 2** | `MISSING_REVERSE_ANGLE_COVERAGE` | 当一场戏 ≥ 4 镜且存在 ≥ 2 位角色正面对峙或交替发言时，若全场景所有镜头 100% 停留在单一 `scene_angle`（例如全 `front`、0 个 `reverse / left / right`），或有台词的主要对手角色全程 0 个以他为主焦点的机位 → **硬拦截**，要求摄影机切入反打/侧翼机位。 | 根治摄影机僵死在单一正面、场景四视图形同虚设、对手角色 0 反打镜。 |
| **公理 3** | `STAGING_BACK_TO_OPPONENT` | 在双人对峙、冲锋对撞或正面交锋镜头中（非 `ots_focus` 且前景角色非 `back_to_camera`），禁止将一方放在 `fg` 面向镜头/四分之三朝镜头、另一方放在 `mg/bg` 的伪对峙纵深 → **硬拦截**，要求改为同景深侧翼面对面（`flank_axis_two_shot`）或由摄影机围绕交锋点环绕（`dynamic_orbit`）。 | 根治双人未面对面、被对手在身后追着跑、主角面向镜头拿刀后背格挡敌人。 |
| **公理 4** | `CROSS_SHOT_PROP_STATE_CONFLICT`（收敛增强） | 优先读取结构化 `prop_state`（无结构化值时平滑回退既有文本正则），统一裁决跨镜道具物理态因果连续性（`planted_or_placed` 必须经拔出/拿起动作才能回到 `held / drawn`），不再维护两套并行的道具判断。 | 根治已插地/已搁置道具在下一镜凭空重演插地或瞬移回手。 |

### 3.3 `H3PromptCompiler` 升级至 `shine-h3-compiler/2.10.0`（`backend/shine/h3/compiler.py`）

冻结 `LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION = "shine-h3-compiler/2.9.0"` 与 `LEGACY_290_VERSIONS`（`<= 2.9.0` 历史请求保持 100% 字节等价回放），新增 `camera_world_v210: bool = False`：

1. **语序翻转：先写摄影机架位，再写演员在世界中的位置与视线（`_camera_narrative` & `_placement_sentence`）**：
   - 不再在 `2.10.0` 输出容易诱使人物扭头看镜头的机械词组 `turned three-quarter toward screen-right`；
   - 按 `camera_setup` 确定性生成摄影机视角锚定句：
     * `flank_axis_two_shot`：`Camera positioned on the flank of the confrontation axis, framing <Subject 1> (left) and <Subject 2> (right) on the same depth plane directly face-to-face.`
     * `single_focus / reverse_focus`：`Camera cuts to a tight angle on <Subject k>, capturing them as they look off-frame toward <gaze_target> without turning to the lens.`
     * `dynamic_orbit`：`Camera orbits dynamically around the center of the clash between <Subject 1> and <Subject 2> while both remain locked face-to-face.`
   - `_camera_narrative()` 严格屏蔽内部枚举键名（`camera_setup`、`focus_subject`、`scene_angle`、`scene_angle_end`、`camera_height`），只输出电影级自然英文。
2. **按真实 `prop_state` 编译道具（根治无脑 `holding` 误导）**：
   - 当 `prop_state == "planted_or_placed"`（或 `posture` 明确为 `planted / buried / jammed / resting on`）时，绝不输出 `holding <prop>`，改为 `with hands gripping the already-planted/placed <prop> from 0.0s`；
   - 当 `prop_state == "concealed"` 时不渲染手持。
3. **双人同框单方发言口型隔离**：
   - 当某镜有 ≥ 2 位绑定角色且某句台词仅由其中一方说出时，在 `2.10.0` 编译句旁补齐精炼锁口提示：`while the silent performer keeps mouth firmly closed and gaze fixed on <Speaker>`，彻底杜绝 H3 口型漂移。

---

## 四、Phase 2 详细设计：摄影机优先导演调度 + 机位感知表演精修

### 4.1 重构 `scene_director.py`（从“掰演员”切换为“定世界 + 摄影机绕拍”）

* 在 `scene_director_prompt()` 中将冗长的局部禁令瘦身收敛为 **3 段核心导演指令**：
  1. **先立 `scene_stage` 世界舞台**：先钉死整场物理方位、每位角色的世界朝向（只面向对手/目标，绝不面向镜头）与群演/生态方位；
  2. **摄影机为戏剧焦点服务（Camera-First）**：明确每镜的 `camera_setup` + `focus_subject` + `scene_angle`（有 `pan/track/orbit` 跨方位时填 `scene_angle_end`）——甲方发言/重头戏切甲方焦点机位，乙方发言/反击必切 `reverse_focus` + `scene_angle=reverse`，双人对峙/交锋用 `flank_axis_two_shot` 或 `dynamic_orbit`；
  3. **道具态显式化**：每镜在 `blocking.placements[].prop_state` 如实标出 `held / drawn / planted_or_placed / concealed`，并在 `gaze_target` 标清视线目标。
* `landing_rows()` 完整透传 `camera_setup`、`focus_subject`、`gaze_target`、`prop_state`，并把 `scene_stage` 存入 `SceneShotBoard` 顶部供整场溯源与 `acting_director` 只读共享。

### 4.2 机位感知的表演精修（`backend/shine/agents/acting_director.py`）

解决此前“双人打斗全景镜里硬塞正脸双目特写导致人物扭头背对敌人”的冲突：
* `build_acting_group_payload()` 向表演组透传 `camera_setup`、`focus_subject`、`gaze_target` 与整场 `scene_stage` 摘要；
* 在 `acting_director_system_prompt()` 中实行**机位自适应表演密度**：
  * **`single_focus / reverse_focus / ots_focus`（近景/特写焦点镜）**：全力释放 1 秒空拍五官肌肉阶梯（眉弓、眼睑、瞳孔、鼻翼、唇颌、吞咽）与四维声学；
  * **`flank_axis_two_shot / dynamic_orbit / establishing_wide`（双人侧翼交锋/环绕/大远景）**：严禁为了让镜头看清双眼而把演员脸扭向镜头！重点写清**面对面的身体对抗、侧脸咬肌/眼神锁死对手、环绕运镜扫过双方脸部的 `camera_beat`**，以及群演、动物、风沙烟尘的 `world_reaction` 与 `sfx`。

---

## 五、受影响模块清单与净代码量预估

| 阶段 | 文件路径 | 变更类型 | 预估净增/改行数 | 说明 |
| :--- | :--- | :--- | :---: | :--- |
| **Phase 1** | `backend/shine/schemas.py` | 修改 | ~55 | `CharacterPlacement` 新增可选 `gaze_target`、`prop_state`（空值省略序列化） |
| **Phase 1** | `backend/shine/agents/crew_salvage.py` | 修改 | ~65 | 新增 `camera_setup`、`prop_state` 别名与同义词归一化（软降级不阻塞） |
| **Phase 1** | `backend/shine/agents/continuity_engine.py` | 修改 | ~160 | 落地 4 条通用电影公理（`SPEAKER_NOT_PRIMARY_FOCUS`、`MISSING_REVERSE_ANGLE_COVERAGE`、`STAGING_BACK_TO_OPPONENT`、统一 `prop_state` 连续性），收敛冗余规则 |
| **Phase 1** | `backend/shine/h3/compiler.py` | 修改 | ~140 | 升级 `shine-h3-compiler/2.10.0`（冻结 `2.9.0`）、摄影机优先语序、视线锚定对手、按 `prop_state` 消除误导性 `holding`、双人单说锁口 |
| **Phase 1** | `backend/tests/test_unified_world_camera_v210.py` | **新增** | ~280 | `2.9.0` 零漂移回放、`2.10.0` 语序/道具态/锁口、4 条公理正反例拦截与修复指令单测 |
| **Phase 2** | `backend/shine/agents/scene_director.py` | 修改 | ~150 | 新增 `SceneStage`、`DirectedCamera.camera_setup / focus_subject`、摄影机优先调度提示词瘦身收敛 |
| **Phase 2** | `backend/shine/agents/acting_director.py` | 修改 | ~85 | 透传 `camera_setup / focus_subject / scene_stage`，实施机位自适应表演密度（防双人打斗镜扭头看镜头） |
| **Phase 2** | `backend/tests/test_camera_first_directing_e2e.py` | **新增** | ~220 | 覆盖室内双人文戏 + 宏大战场双题材的离线分镜/裁决/表演/编译端到端模拟 |

* **业务代码净增量预估**：约 **655 行**（同时清理/收敛既有零碎提示词与重复判断，控制整体复杂度）。
* **测试代码净增量预估**：约 **500 行**，总计约 **1,155 行**。

---

## 六、分阶段验收与跨题材通用性验证标准

### 6.1 离线全量回归（Phase 1 & Phase 2）
1. 新增单测 `test_unified_world_camera_v210.py` 与 `test_camera_first_directing_e2e.py` 全部通过；
2. 历史 `<= 2.9.0` 编译器全版本逐字节回放零差异；
3. 前端 `tsc` + `vitest` + `build` 全绿；
4. 后端 8 分片全量回归（`.\run_backend_shards.ps1 -WorkRoot <固定非系统盘目录> -Shards 8`）8/8 全绿，契约生成器 `--check` 与 `ruff check` 全绿，密钥扫描明文命中 0。

### 6.2 跨题材真机与文学双验证（验证框架通用性，拒绝单剧本特调）
1. **双题材文学与编译全链路验证（使用付费 LLM，不手改分镜）**：
   - **题材 A（室内双人悬疑文戏，如《雨夜钟表铺》）**：核验 `scene_stage` 自动建立室内方位、双人对话自动交替 `front / reverse`、桌上道具 `planted_or_placed` 零误导 `holding`、0 处 `SPEAKER_NOT_PRIMARY_FOCUS` 与 `STAGING_BACK_TO_OPPONENT`；
   - **题材 B（宏大古装战争动作戏，《香积寺大战》1 集 60s）**：核验 `scene_stage` 锁定两军阵营朝向、双方主将发言均自动切入各自焦点机位（含真实 `reverse` 反打）、对峙与冲锋对撞采用侧翼同景深或低机位环绕、插地拔刀零重演。
2. **隔离真机 H3 出片验收（《香积寺大战》1 集 60s）**：
   - 核对全部镜头抽帧与音轨：
     * 双方对峙真正**面对面**，绝无对着自己军阵或侧看镜头发呆；
     * 双方喊话时**口型 100% 落在对应说话人嘴上**，绝无前景沉默角色替中景对手喊话；
     * 拔刀镜从 0.0s 直接起拔，**绝不重插一遍地板**；
     * 两军对撞与白刃格挡镜头**正面迎撞、面对面格挡**，绝无被追着跑或后背格挡；
     * 延续 `2.9.0` 已达标的饱满物理 Foley 音效（无 `-91 dB` 死寂）、`non_diegetic_music: N/A`、千军万马地平线纵深与全景生态联动。
   - 验收完成后执行隔离栈停机、测试根临时文件清理、仓库根 `.env` SHA-256 核对恢复，并通过 `启动 Shine 工作台.cmd` 原入口复验日常作品完整可见。
