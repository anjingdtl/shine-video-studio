# Shine Video Studio — 文学体系 V5.1 + 落镜分块并行与防断裂架构（V1）工程规格书

- **文档版本**：V1.0-plan（2026-11-29）
- **适用分支**：`main`（原地演进，严守 `AGENTS.md` §1 三原则，不另起平行链路）
- **前置基线**：`shine-h3-compiler/2.10.0`（Unified World-Stage + Camera-First Directing）与文学路线 V5（`docs/plan_20261129_literary_v5_narrative_dialogue_narration.md`）
- **明确保留的产品不变量（本次不得改动）**：
  1. **角色定妆参考图最高霸权**：`H3PromptCompiler` 的 `keep that exact reference appearance, face, hairstyle and outfit throughout` 保持不变，服装一致性继续由前置资产定妆图保障；
  2. **原生配乐默认关闭**：`non_diegetic_music` 继续保持 `N/A`，成片后由创作者自行剪辑配乐。

---

## 1. 问题诊断与架构根因（结合《新倩女》01 集 18 镜实测 + 现行源码核验）

| 问题类别 | 实测症状 | 源码精确落点 | 架构级根因 |
| :--- | :--- | :--- | :--- |
| **开篇失守与画面乱码** | 前 3 镜出现抽象巨书 + 结局剧透独白 + “宁采情/人宁采情缘”等满屏乱码毛笔字 | `backend/shine/agents/film_contracts.py:231-236`<br>`backend/shine/literary/drama.py:77-80`<br>`backend/shine/agents/crew_prompts.py:293-298` | `opening_hook` 未禁止抽象海报意象与终局剧透；`drama.py` 的 `_INNER_STATE` 只拦心理词，未拦截诱导 H3 渲染大段汉字的画面题字/书页文字描写。 |
| **碎对话站桩拖沓** | 借宿戏连续 50 秒固定正面破庙门口，两人互念 3～8 字短句、首尾大段呆站 | `backend/shine/agents/crew_prompts.py:319-327`<br>`backend/shine/literary/drama.py:275-296` | V5 仅校验对白覆盖率与平均 ≥ 6 字，未禁止“同角色组、同位置连续多拍单句短对白无动作推进”；下游为了凑满 `6.5~8.5s/拍`，把 1.5s 台词硬撑成 8.4s 站桩。 |
| **空间隐私与反应戏崩塌** | 姥姥与小倩隔敞开大窗当面密谋；小倩亮出白骨手递给男主，男主面无表情 | `backend/shine/agents/film_contracts.py:285-299`<br>`backend/shine/agents/crew_prompts.py:433-437` | 强制把同场所有人物塞进 `beat.characters`，缺少子空间/视线遮挡隔离（`staging_isolation`）与揭示可见性（`reveal_visibility`），也未强制公开揭示后的目击者 `reaction` 拍。 |
| **通用道具跨镜瞬移** | 金元宝被扔在门外石阶地面，下一镜在窗台被捡起 | `backend/shine/agents/crew_prompts.py:411-420`<br>`backend/shine/agents/continuity_engine.py:1609` | 现有物理账本偏向战场兵器（骑马/插刀/阵型），对日常短剧的核心小道具具体落点（地面/桌面/窗台）与门窗阈值缺少结构化锚定。 |
| **落镜单次巨型 JSON 阻滞** | 文学约束越加越多，LLM 遵循度断崖下降；落镜阶段错 1 镜即整场推倒重来 | `backend/shine/agents/scene_director.py:47-205`<br>`backend/shine/agents/film.py:703, 1686-1796` | `SceneShotBoard` 单次 LLM 调用同时承担 6 个工种（空间账本、剪辑切分、台词逐字抄写与秒数手算、13 字段摄影机、2000 字视觉与时间轴、声景及全剧英文翻译），远超单次 JSON 稳定注意力阈值。 |
| **多 Agent 拆分潜在断裂** | 拆分后易出现跨场/跨块衔接脱节、同镜工种冲突、纵向情绪丢失 | `backend/shine/literary/models.py:67-120`<br>`backend/shine/agents/film_contracts.py:238-254` | 若仅做简单串联或无契约并发，上游戏味与物理边界无法稳定穿透到分块 Agent，且现有 `StoryMemorySnapshot` 尚未作为知情边界与道具状态机注入各场。 |

---

## 2. `AGENTS.md` §1 三原则收敛审计

本方案严格遵守 `AGENTS.md` §1 三条禁令，**不新增第二套台账、不新增平行检查链、不新增旁路入口**：

1. **一套事实（Single Source of Truth）**
   - 文学层唯一权威事实仍是 `SeriesArchitecture` + `DramaSceneScript` + `StoryMemorySnapshot`；所有新增字段均为向后兼容的可选字段（默认值安全兼容既有 `schema_version="1.0"` 历史产物）。
   - 落镜层唯一权威事实仍是 `SceneShotBoard`；拆分出来的骨架师、DP、表演、声景、场记 Agent 全部是**内存里的轻量 Patch 生产者**，最终由唯一合流器写入同一份 `SceneShotBoard`，**不新增任何数据库表或平行状态字段**。
2. **一个裁决（Single Verdict）**
   - 文学 L0 确定性裁决唯一位置仍是 `backend/shine/literary/drama.py::check_drama_scene()`；所有新增硬拒码均在此收敛，并按既定三处同步登记（`agents/execution.py`、`api_film.py`、`director/streamline.py`）。
   - 落镜 L0 裁决唯一位置仍是 `backend/shine/agents/continuity_engine.py::review_scene_board()`；Stage A 骨架校验与 Stage C 全量缝合校验**复用同一函数**（通过校验阶段开关跳过尚未填充的字段），绝不另起第二套检查器。
   - L1 盲观众/导演终校继续复用 `backend/shine/literary/qa.py`（advisory，永不阻塞生产）。
3. **一个执行者（Single Executor）**
   - 文学与落镜仍走 `api_film.py` → `agents/film.py` 的唯一 `drama_scene` / `scene_board` 执行入口；分块并发与局部返修封装在既有执行者内部，前端、导演包、`H3PromptCompiler` 与交付链路完全无感。

---

## 3. Phase 1：文学体系 V5.1 质量补强与「编剧 / 场记」解耦

### 3.1 契约向后兼容扩展（`backend/shine/agents/film_contracts.py`）

1. **`SceneSlot` 追加 1 个边界契约字段**（为跨场并发钉死接口）：
   ```python
   expected_exit_state: str = Field(
       default="",
       max_length=200,
       description="本场结束时人物区位、门窗/核心道具及局势状态的预期锚点，作为下一场并发生成的只读入场契约。",
   )
   ```
2. **`DramaBeat` 追加 3 个轻量可拍性标注字段**（由场记 Agent 填充，编剧无需手写）：
   ```python
   staging_isolation: Literal["shared_space", "concealed_observer", "separate_subzone"] = "shared_space"
   reveal_visibility: Literal["none", "public", "audience_only"] = "none"
   prop_anchors: dict[str, str] = Field(default_factory=dict, max_length=6)
   ```

### 3.2 文学 L0 确定性裁决升级（`backend/shine/literary/drama.py`）

在 `check_drama_scene()` 中新增 4 条高信噪比硬拒码（均为纯确定性规则，零 LLM 开销）：

1. **`DRAMA_UNFILMABLE_ON_SCREEN_TEXT`**：正则拦截 `visible_action` 中要求画面直接渲染大段汉字/题字/字幕的描写（如 `浮现.*字|毛笔字|书法大字|书页上写着|屏幕.*字幕|片名|题字`），强制改为纯视觉动作或画外旁白。
2. **`DRAMA_STATIC_PINGPONG`**：当连续 ≥ 3 拍满足「角色集合完全一致 + 每拍仅 1 句非旁白短台词（≤ 10 字）+ `visible_action` 无明确位移/进出/道具状态变化词」时硬拒，迫使编剧合并为紧凑交锋拍或插入肢体/道具调度。
3. **`DRAMA_STAGING_ISOLATION_CONFLICT`**：当某拍标注 `staging_isolation == "separate_subzone"`（私密密谋/隔离空间）或 `reveal_visibility == "audience_only"`（仅观众可见的隐藏异象），但 `visible_action` 同时把未涉事/被蒙蔽的目标角色写成了正面同框对视（或与 `characters` 冲突）时硬拒。
4. **`DRAMA_PUBLIC_REVEAL_NO_REACTION`**：当某拍 `beat_type == "reveal"` 且 `reveal_visibility == "public"` 且 `len(characters) >= 2` 时，要求**本拍内或紧邻下一拍**必须存在目击者的可拍生理/动作反应（`beat_type == "reaction"` 或明确的惊愕/退避/失手动作），否则硬拒。

同步更新错误码登记三处：
- `backend/shine/agents/execution.py`（L55–59 可重试契约拒收码集合）
- `backend/shine/api_film.py`（L1774–1810 精确英文 `repair_contract_note`）
- `backend/shine/director/streamline.py`（L1481–1489 中文解释文案）

### 3.3 创作与质控解耦：编剧减负 + 场记局部 Patch

将原单一 `drama_scene` 调用拆为两步轻量流水（仍在同一 `drama_scene` 执行器内完成）：

1. **Step 1A — 戏剧编剧（`Drama Writer`，主力模型，做减法）**
   - `series_architect_prompt()` 新增两条铁律：① 为每个 `SceneSlot` 输出 `expected_exit_state`；② `opening_hook` 必须落在**具体物理空间里的当下危机/异常事件（In Medias Res）**，严禁抽象封面意象（巨书翻页/白墙对峙/黑烟出字）与终局剧透式独白。
   - `drama_screenwriter_prompt()` 聚焦写好戏（`beat_type / visible_action / characters / spoken_lines / subtext / beat_energy`），增加“短问答合并成单拍交锋 + 动作载体”引导，**不要求编剧在初稿中填写 `staging_isolation / reveal_visibility / prop_anchors`**。
2. **Step 1B — 场记与可拍性审校（`Script Supervisor`，轻量高速模型，输出 `BeatAnnotationPatch`）**
   - 仅接收初稿 `DramaSceneScript` + 只读叙事主干包，输出极简 Patch：为涉及隐私/揭示/核心道具的拍补充 `staging_isolation`、`reveal_visibility`、`prop_anchors`。
   - 随后跑 `check_drama_scene()`：若命中任意硬拒，**只把命中的具体拍（带前后各 1 拍只读上下文）交给定点局部返修**，严禁推倒重写真场已合格的台词。
3. **跨场边界契约并发 + `StoryMemorySnapshot` 注入**
   - 同一集内，凡 `transition_from_prev != "continuous_time"` 的场次，以前一场的 `SceneSlot.expected_exit_state` 作为只读入场契约并发生成；仅 `continuous_time` 场次串行衔接（或并发初稿后仅对首拍 `entry_bridge` 做一次轻缝合）。
   - 每场生成前，从现有 `StoryMemorySnapshot` 按出场角色与地点抽取 5–10 条活跃事实（角色知情边界、道具归属落点、关系水位）注入上下文，场次定稿后写回增量事实。

### 3.4 L1 盲观众 + 导演双检升级（`backend/shine/literary/qa.py`）

在 `BLIND_VIEWER_SYSTEM_PROMPT` 既有 3 个 finding code 基础上，追加 3 个短剧质量预警 code（保持 advisory，不阻塞生产）：
- `HOOK_SPOILER_OR_ABSTRACT`（开场前 5 秒抽象意象或结局剧透，未切入具体危机）
- `STAGING_PRIVACY_VIOLATION`（密谋或隐藏异象被目标直视却无合理反应）
- `DIALOGUE_STATIC_PINGPONG`（连续多拍原地站桩对白、缺乏动作与局势推进）

---

## 4. Phase 2：落镜阶段（`scene_board`）分块并行与防信息断裂架构

### 4.1 确定性代码接管 3 类机械字段（先为 LLM 减负 ~40%）

在 `backend/shine/agents/scene_director.py` 中，将以下字段从 LLM 生成契约中剥离，改由服务端在合流阶段确定性填充：
1. **`dialogue[]` 逐字台词与初始时间戳**：LLM 仅输出 `beat_ids`（必要时可附 `line_indices`），服务端直接从 `DramaSceneScript` 拷贝逐字中文台词并按 `spoken_seconds()` 生成初始 `start_s / end_s`（彻底消灭台词漏字/标点错导致整场拒收）。
2. **`prompt_style` 与 `prompt_story_facts`**：移出落镜调用，改为风格冻结时一次性翻译缓存，落镜直接复用 `production_context.translation`。
3. **固定常量与默认继承**：`music = "none"`、未显式跨空间时的 `location` 自动继承自 `DramaSceneScript.location`。

### 4.2 防信息断裂底座：只读叙事主干包（`Narrative Spine`）与 `Halo Context`

为了防止分块并行后丢失戏味或接缝错位，所有落镜子 Agent 统一挂载两份轻量只读上下文（合计 ≤ 900 tokens）：
- **只读叙事主干包（`Narrative Spine`）**：本集 `opening_hook / climax_beat / cliffhanger` + 本场 `dramatic_goal / viewer_must_know / expected_exit_state` + 本场活跃 `StoryMemorySnapshot` 事实 + Stage A 钉死的全局 `scene_stage`（物理布局、演员朝向、道具锚点）与各拍 `beat_energy`。
- **1 镜只读光环（`Halo Context`）**：Stage B 按每组 **2–3 镜**分块并行时，每组仅对本组镜头拥有写权限，但输入必带**前 1 镜与后 1 镜的只读骨架**（含 `camera_setup / scene_angle / transition_motivation / beat_ids`），保证跨块运镜与轴线顺滑衔接。

### 4.3 三段式落镜执行流（1 轻骨架 + 3 路字段互斥并行 + 局部涟漪返修）

```text
DramaSceneScript + Narrative Spine
        │
        ▼  [Stage A：串行，主力强推理模型，1 次极轻 JSON（体积 -75%）]
  Stage & Cut Architect
  输出：scene_stage + shots[] 轻骨架（id, beat_ids, duration_s, camera_setup,
       focus_subject, scene_angle, scene_angle_end, transition_motivation）
        │
        ▼  [即时 L0 骨架裁决：复用 continuity_engine.review_scene_board(stage="skeleton")]
           校验：beat 覆盖、时长预算、SPEAKER_NOT_PRIMARY_FOCUS、
                MISSING_REVERSE_ANGLE_COVERAGE（同时堵住 explicit_angles 为空的漏洞）、
                STAGING_BACK_TO_OPPONENT
                └─ 若拒收：仅重修轻骨架（毫秒/秒级收敛，零浪费）
        │
        ▼  [Stage B：按 2–3 镜分块 + 字段所有权严格互斥，Fan-out 并行]
  ┌─────────────────────────┬─────────────────────────┬─────────────────────────┐
  │ B-1: DP & Blocking      │ B-2: Performance &      │ B-3: Foley & Ambience   │
  │ (中/强模型，2-3镜/组)    │      Timeline           │ (高速轻量模型，可整场)   │
  │ 只写：camera细节字段、   │ (复用升级 acting_director│ 只写：ambience + sfx     │
  │ lighting、blocking、    │  2-3镜/组)              │                         │
  │ environment、           │ 只写：visual_description │ 严禁改动画面与动作       │
  │ entry_state/exit_state  │ + timeline[]微动作反应  │                         │
  │ 严禁改人物/道具/轴线     │ 严禁改机位/天气/加新道具 │                         │
  └─────────────────────────┴─────────────────────────┴─────────────────────────┘
        │
        ▼  [Stage C：确定性合流 + 全量缝合裁决 + 单镜/涟漪局部返修]
  Merge(Stage A + B1 + B2 + B3 + 代码填充 dialogue/style) → 唯一权威 SceneShotBoard
        │
        ▼  continuity_engine.review_scene_board(stage="full")
           ├─ 通过 → 落库并进入既有 H3PromptCompiler（零破坏）
           └─ 局部拒收 → 仅对命中的单镜 S[i] 派发对应工种 Patch 返修；
                         若 S[i] 修改了 exit_state / prop_anchors，
                         仅将 S[i+1] 标脏补一次轻量缝合 Patch（Ripple Repair），
                         绝不整场推倒重来。
```

### 4.4 顺带堵住 `continuity_engine.py` 的空角度漏洞

在 `backend/shine/agents/continuity_engine.py`（L731）中：
- 现行逻辑：`single_angle_stuck = bool(explicit_angles) and len(explicit_angles) == 1`（若 `scene_angle` 全未填写，`explicit_angles` 为空集合，检查被静默跳过）。
- 修正为：当场次进入双人及以上互动（`multi_interaction == True`）且镜头数 ≥ 3 时，若 `len(explicit_angles) <= 1`（包含空集合），一律触发 `MISSING_REVERSE_ANGLE_COVERAGE`，确保 Stage A 骨架阶段就把正反打角度钉死。

---

## 5. 改动模块清单与净代码量估算

| 模块文件 | 阶段 | 改动摘要 | 预估净增/改行数 |
| :--- | :---: | :--- | :---: |
| `backend/shine/agents/film_contracts.py` | Phase 1 | `SceneSlot.expected_exit_state`；`DramaBeat` 3 个可选字段；`BeatAnnotationPatch` | +45 |
| `backend/shine/literary/drama.py` | Phase 1 | 新增 4 条 L0 确定性硬拒规则及辅助检测函数 | +130 |
| `backend/shine/agents/crew_prompts.py` | Phase 1 | 架构师边界契约与开篇铁律；编剧减负与反站桩；新增场记轻量 Patch 提示词 | +110 |
| `backend/shine/literary/qa.py` | Phase 1 | L1 审校新增 3 个短剧质量 finding code | +25 |
| `backend/shine/agents/execution.py` / `api_film.py` / `director/streamline.py` | Phase 1 | 4 个新错误码三处同步登记；编剧→场记局部 Patch 编排；跨场非连续并发与记忆注入 | +145 |
| `backend/shine/agents/scene_director.py` | Phase 2 | 定义 `SceneSkeleton` + B1/B2/B3 窄 Patch 模型；机械字段代码自动填充器；确定性合流器 | +240 |
| `backend/shine/agents/acting_director.py` | Phase 2 | 扩展支持 Stage B-2 `visual_description + timeline[]` 窄字段输出与只读主干包挂载 | +85 |
| `backend/shine/agents/continuity_engine.py` | Phase 2 | `review_scene_board(stage="skeleton"|"full")` 分层校验；修复 `explicit_angles` 为空漏检 | +75 |
| `backend/shine/agents/film.py` | Phase 2 | `scene_board` 执行入口接入 Stage A → B 并发 Fan-out → C 合流与单镜/涟漪局部返修（保留一键回退开关） | +160 |
| `backend/tests/test_literary_v51_*.py` & `test_chunked_shotboard_*.py` | Phase 1 & 2 | 离线契约、L0 拒收码、防断裂合流、单镜/涟漪返修及向后兼容回归测试 | +320 |
| **合计（不含测试 / 含测试）** | — | — | **~1,015 业务行 / ~1,335 总行** |

---

## 6. 分阶段实施节奏与双层验收计划

### 阶段划分（建议分 2 轮交给本地 Antigravity）

1. **Round 1（Phase 1：文学体系 V5.1 + 编剧/场记解耦，预计 Antigravity 执行 1.5–2 小时，纯离线零 GPU）**
   - 离线单测验收：
     - 4 条新 L0 拒收码（画面大字、连续 3 拍站桩、隔离冲突、公开揭示缺反应）正反用例全绿；
     - 既有 `test_literary_*` / `test_drama_*` 全量无回归，历史 `schema_version="1.0"` 快照反序列化 100% 兼容；
     - 跨场并发 + `StoryMemorySnapshot` 注入单测通过。
   - **《新倩女》第 1 集原著干跑对比验收（零 H3 算力成本）**：
     - 确认开篇直接切入荒寺借宿/入夜危机，无巨书/毛笔字/终局剧透；
     - 确认借宿戏压缩为 2–3 拍紧凑交易（每拍带物理动作调度）；
     - 确认姥姥指使小倩标注 `separate_subzone`（宁采臣不在本拍 `characters`）；
     - 确认金元宝 `prop_anchors` 跨拍一致、白骨手揭示触发明确 `reaction` 或 `audience_only` 隔离。

2. **Round 2（Phase 2：落镜分块并行 + 防断裂合流，预计 Antigravity 执行 2–3 小时，离线回归 + 本地实机验证）**
   - 离线单测验收：
     - 机械字段代码填充（`dialogue` / `music` / `location`）零偏差；
     - Stage A 骨架 L0 拦截（含空 `scene_angle` 必拦）；
     - Stage B 三路并行字段互斥（越权修改只读字段被合流器拒绝/忽略）；
     - Stage C 单镜返修 + 涟漪修补（改 S5 `exit_state` 仅触发 S6 缝合，不重跑 S1–S4）。
   - **本地实机对比验证（需本地 LLM + 可选 1 场短 H3 抽测，约 20–30 分钟）**：
     - 对比同一场《新倩女》落镜改造前后的 **JSON 一次通过率、总耗时、重试次数**，以及产出 `SceneShotBoard` 经 `H3PromptCompiler 2.10.0` 编译后的最终提示词质量（验证正反打机位齐全、无跨块穿帮）。

---

## 7. 后续排期（本次规格书外，待文学+落镜稳定后独立落地）

- **交付层收口**：`director/subtitles.py` + `media/assembly.py` 接入 VAD/ASR 真声对齐字幕 + 首尾静音废戏裁剪（保持无自动 BGM 干净音轨）。
- **视觉质检硬门禁**：`quality/gates.py` 对严重视觉穿帮（人数克隆、大面积乱码文字）开放单镜重拍拦截。
