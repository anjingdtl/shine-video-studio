# Shine Video Studio — 文学路线 V5（高密度对白 + 关键转场短旁白 `low` + 因果连贯）工程规格书

- **文档版本**：V5.0-draft（2026-11-29）
- **适用分支**：`main`（原地演进，不另起平行链路）
- **最高依据**：`AGENTS.md` §1 三原则（一套事实、一个裁决、一个执行者）与 §3.3 唯一位置登记表
- **默认创作口径**：以「**高密度对白为主（默认 `dialogue_ratio_percent = 60`）+ 关键转场短旁白（默认 `narration_level = "low"`）**」作为新项目及未显式冻结配置时的默认策略；已显式冻结为 `none` 或 `0` 的旧项目与显式无对白项目严格保持原行为不变。

---

## 1. 问题诊断与架构根因（基于现行源码核验）

| 现网症状 | 源码精确落点 | 根因说明 |
|---|---|---|
| 主角对白只言片语、信息量枯竭 | `backend/shine/agents/film.py:1178-1192`<br>`backend/shine/agents/crew_prompts.py:386-393, 428-431, 481-486`<br>`backend/shine/literary/drama.py:121-202` | `dialogue_ratio_percent` 仅注入旧的 `ScriptBreakdown`，未透传给 V4 `DramaSceneScript` 与 `drama_screenwriter_prompt()`；而下游 `ScriptBreakdown` 对 `DramaSceneScript` 被锁死禁止增改台词，导致对白比例配置在 V4 彻底断链。同时 `check_drama_scene()` 只校验台词上限（单句 ≤ 27 字 / 单拍 ≤ 31 字），无下限校验，且提示词明确鼓励沉默。 |
| 无旁白推动剧情 | `backend/shine/agents/film.py:1182, 1200, 1213`<br>`backend/shine/agents/crew_prompts.py:338-341, 388, 428-431` | 未配置 `narration_level` 时服务端一律硬回落为 `"none"`；`drama_screenwriter_prompt()` 未接收 `narration_level` 参数，仅声明禁用条款，缺乏 `low`/`high` 的正向写作规范与 `speaker="旁白"` 格式说明。下游 `h3/narrator.py` 已有完整画外旁白编译能力，瓶颈完全在上游文学层。 |
| 场与场之间剧情跳跃、观众一脸懵 | `backend/shine/literary/drama.py:143-145`<br>`backend/shine/agents/crew_prompts.py:398-401`<br>`backend/shine/agents/film_contracts.py:232-249` | ① `check_drama_scene()` 仅在 `transition == "continuous_time"` 时校验 `entry_bridge`，遇到 `time_jump`/`location_switch`/`same_day_later`/`flashback_in`/`episode_open` 不做定向桥接检查；② 预算不足时提示词要求“不删事件、强行压碎成短节拍”，导致多事件挤成无前因后果的碎镜头；③ 缺少“观众必知事实（知情边界）”与“因果承接”约束。 |
| 旁白说话方与可见人物列表口径冲突 | `backend/shine/literary/drama.py:180-196`<br>`backend/shine/h3/narrator.py:1-39` | `check_drama_scene()` 未豁免 `is_narrator_speaker()`，可能导致 `"旁白"` 被误报 `DRAMA_CHARACTER_UNESTABLISHED` 或被错误要求写入画面可见 `beat.characters`。 |

---

## 2. `AGENTS.md` 三原则收敛审计

本方案严格遵守 `AGENTS.md` §1 三条禁令，**不新增第二套台账、不新增平行检查链、不新增旁路入口**：

1. **一套事实（Single Source of Truth）**
   - 对白与旁白策略唯一事实仍是 `StyleBible.snapshot`（`dialogue_ratio_percent`、`narration_level`），在 `agents/film.py` 的同一派生点解析默认值（未显式设置时 `narration_level -> "low"`，`dialogue_ratio_percent -> 60`；显式设置 `"none"` / `0` 原样尊重；已冻结快照字节与 SHA-256 永不改写）。
   - 观众知情边界与因果承接唯一事实落在 `SeriesArchitecture.scene_slots` 的向后兼容可选字段中，由同一 `SeriesArchitecture` artifact 持久化。
2. **一个裁决（Single Verdict）**
   - 戏剧改编 L0 确定性裁决唯一位置仍是 `backend/shine/literary/drama.py::check_drama_scene()` / `scene_verdict()`。所有新增硬拒（对白过稀、违禁旁白、低旁白超额、非连续转场缺桥接）与软告警（开场定向偏弱）均收敛于此，统一经 `agents/execution.py` 登记、`api_film.py` 映射返修指令、`director/streamline.py` 映射中文说明。
   - 盲观众可读性语义终校（L1 advisory）复用既有 `backend/shine/literary/qa.py` 与 `LiteraryQaReport` / `SemanticReview` 合同，绝不阻塞生产、绝不自动重写已过检正文。
3. **一个执行者（Single Executor）**
   - 仍由现有 `scriptwriter` 路由执行 `series_architecture` → `drama_scene`，提示词唯一落点仍在 `backend/shine/agents/crew_prompts.py`；前端默认配置仍走既有 `StreamlinePanels.tsx` / `StylePanel.tsx` 写入同一风格草稿。

---

## 3. 详细工程设计

### 3.1 契约扩展（`backend/shine/agents/film_contracts.py`）

在 `SceneSlot` 中追加 3 个向后兼容的可选字段（不破坏既有 `schema_version = "1.0"` 历史产物反序列化）：

```python
class SceneSlot(APIModel):
    production_section_id: str = Field(min_length=1, max_length=80)
    location: str = Field(min_length=1, max_length=40)
    time_of_day: Literal["dawn", "day", "dusk", "night", "late_night", "unspecified"] = "unspecified"
    dramatic_goal: str = Field(default="", max_length=200)
    transition_from_prev: Literal[
        "episode_open", "continuous_time", "same_day_later", "time_jump",
        "location_switch", "flashback_in", "flashback_out",
    ] = "episode_open"
    weight: float = Field(default=1.0, ge=0.1, le=10, allow_inf_nan=False)
    # --- V5 叙事连贯新增字段（均带默认值，向后兼容）---
    scene_conflict_mode: Literal["dialogue", "action", "hybrid"] = "dialogue"
    causal_link_from_prev: str = Field(default="", max_length=200)
    viewer_must_know: list[str] = Field(default_factory=list, max_length=3)
```

- `scene_conflict_mode`：决定 L0 对白密度下限档位（参考社区 `short-drama-factory` 分型门禁，防止纯动作戏被对话型阈值误杀）。
- `causal_link_from_prev`：一句话说明上一场的结果如何逼出本场（`episode_open` 时写开场危机/处境切入点）。
- `viewer_must_know`：本场观众必须听懂的 1–3 条最小前置事实（谁、在哪、当前筹码或冲突是什么）。

### 3.2 默认策略与上下文透传（`backend/shine/agents/film.py`）

抽离唯一辅助函数 `_effective_narrative_policy(style_snapshot: dict | None) -> tuple[str, int]`：

- `narration_level`：若快照显式为 `"none" | "low" | "high"` 则原样返回；否则返回 **`"low"`**（替代现行硬编码 `"none"`）。
- `dialogue_ratio_percent`：若快照显式为整数（含 `0`）则原样返回；否则返回 **`60`**。
- **透传对齐**：
  - `contract is DramaSceneScript` 分支同时写入 `context["narration_level"]` 与 `context["dialogue_ratio_percent"]`；
  - `contract is ScriptBreakdown` 与 `body.tool == "scene_board"` 分支复用同一 `_effective_narrative_policy()`，确保全链口径一致（无第二套默认逻辑）。
- **下游旁白兼容核验**：确认 `ScriptBreakdown`（L519）与 `scene_director.py`（L345）在 `narration_level == "low"` 时允许承载 `DramaSceneScript` 中的 `"旁白"` 台词；且在 `DramaSceneScript` → `ScriptBreakdown` 的 `creative_source == "drama_scene_script"` 路径中，旁白作为画外说话方无需强行进入画面人物表（与 `h3/narrator.py` 及 `director/requirements.py` 保持一致）。

### 3.3 L0 确定性裁决升级（`backend/shine/literary/drama.py`）

1. **说话时长常数微调**
   - `MAX_LINE_SECONDS = 6.5`（单句 ≤ 27 字，保持不变，确保单句在一镜内自然说完并留 ≥ 0.8s 尾帧）。
   - `MAX_BEAT_SPEECH_SECONDS = 8.5`（由 `7.5` 微调至 `8.5`，约 35 字，允许单拍容纳一次完整的“逼问 + 反击”短交锋，同时仍稳妥落在 10–12s H3 镜头容限内）。

2. **`check_drama_scene()` 签名扩展与新增裁决**
   扩展可选关键字参数（默认值保持向后兼容）：
   ```python
   def check_drama_scene(
       payload: dict[str, Any],
       *,
       cast: tuple[str, ...] | list[str] = (),
       locations: tuple[str, ...] | list[str] = (),
       transition: str | None = None,
       narration_level: str = "low",
       dialogue_ratio_percent: int | None = 60,
       scene_budget_seconds: float | None = None,
       scene_conflict_mode: str = "dialogue",
   ) -> DramaVerdict:
   ```
   - **旁白身份豁免**：通过 `shine.h3.narrator.is_narrator_speaker(speaker)` 识别旁白；跳过 `DRAMA_CHARACTER_UNESTABLISHED` 与 `DRAMA_VISIBLE_CHARACTER_OMITTED` 误报，禁止把 `"旁白"` 误判为未登记演员。
   - **硬拒 1 — `DRAMA_NARRATION_FORBIDDEN`**：当 `narration_level == "none"` 且任意 `spoken_line` 为旁白说话方时硬拒。
   - **硬拒 2 — `DRAMA_NARRATION_RATIO_EXCEEDED`**：当 `narration_level == "low"` 时，旁白总字数不得超过全场总说话字数的 **35%**（参考社区 E14 规则），且单场旁白条数不超过 **2 条**（若全场 ≤ 2 拍则不超过 1 条），防止低旁白退化成全程念白。
   - **硬拒 3 — `DRAMA_DIALOGUE_TOO_SPARSE`**：当 `dialogue_ratio_percent` 非 `0` 且 `len(beats) >= 3` 时生效：
     - `dialogue` / `hybrid` 场：含台词节拍占比不得低于 `min(dialogue_ratio_percent, 65)%`（向上取整下限至少 2 拍），且非旁白台词平均字数 ≥ **6 字**（拦截整场全是“嗯。”“走。”“好。”的碎片敷衍）；
     - `action` 场：放宽至含说话节拍占比 ≥ **25%**（至少 1 拍含台词或桥接旁白），防止纯动作戏被误杀。
   - **硬拒 4 — `DRAMA_ENTRY_BRIDGE_MISSING` 扩展**：除 `continuous_time` 外，当 `transition` 为 `time_jump`、`location_switch`、`same_day_later`、`flashback_in`、`flashback_out` 时，`entry_bridge` 亦不得为空（需交代时空落点或视觉定向锚点）。
   - **软告警 — `DRAMA_ORIENTATION_WEAK`（不硬拒）**：当 `transition in {"episode_open", "time_jump", "location_switch", "flashback_in"}` 且第 1 拍（`beats[0]`）完全没有 `spoken_lines`（既无定调旁白也无定向开场台词）时，记录 `warnings` 供前端/L1 提示，遵循软门禁原则避免过度阻断。

3. **错误码三处同步注册**
   - `backend/shine/agents/execution.py`：将 `DRAMA_NARRATION_FORBIDDEN`、`DRAMA_NARRATION_RATIO_EXCEEDED`、`DRAMA_DIALOGUE_TOO_SPARSE` 加入可重试契约拒收码集合。
   - `backend/shine/api_film.py`（L1692 附近）：为上述 3 个拒收码补齐精准英文 `repair_contract_note`（告知模型具体超标字数/缺失拍数及改法，触发单次定向返修）。
   - `backend/shine/director/streamline.py`（L1470 附近）：补齐中文错误说明。

### 3.4 提示词重构（`backend/shine/agents/crew_prompts.py`）

1. **`series_architect_prompt()` 增强**
   - 要求为每个 `scene_slots` 条目输出：
     - `scene_conflict_mode`（`dialogue` / `action` / `hybrid`）；
     - `causal_link_from_prev`（上一场的结果如何触发本场）；
     - `viewer_must_know`（1–3 条观众必须听懂的核心前提，用直观大白话表达，禁止抽象主题词）。

2. **`drama_screenwriter_prompt()` 签名与正文重构**
   - 签名新增 `narration_level: str | None = None`、`dialogue_ratio_percent: int | None = None`，由 `crew_prompt()`（L428）正式传入。
   - **移除两处有害指令**：
     - 删除“心理、概括与旁白均不可拍摄”的一刀切表述；
     - 删除“沉默是常态，无台词节拍很正常”的压制性引导，以及“超出预算时把所有事件压成更碎的短节拍”的暴力压缩指令。
   - **写入四条核心创作纪律**：
     1. **高密度、载信息的口语对白**：除 `dialogue_ratio_percent == 0` 外，按 `dialogue_ratio_percent`（默认 60%）保证对白覆盖率；每句台词必须推进局势、表达立场、抛出筹码或揭示信息（建议单句 8–24 字，优先写成“追问/试探 → 反击/亮底牌”的交锋拍），严禁空洞单字敷衍；动作戏可通过对手/旁观者简短“嘴替”台词让观众看懂局势。
     2. **三档旁白用法手册（`low` / `high` / `none`）**：
        - `low`（默认）：使用 `SpokenLine(speaker="旁白", emotion="...", text="...")`，**不把 `"旁白"` 写入可见 `characters`**；单场最多 1–2 句短旁白（字数 ≤ 全场说话总字数的 35%），仅用于三件事：**① 集首前 3 秒定锚主角处境与危机；② `time_jump` / `location_switch` / `flashback_in` 的一句话时空/前情桥接；③ 用一句大白话点破无法拍出来的关键设定或因果转折**。严禁复述画面已经演出的动作。
        - `high`：旁白可跨拍持续推动叙事，核心冲突处切回人物对白。
        - `none`：严格禁止任何旁白或画外音。
     3. **保主干、砍枝节的预算收敛**：原文信息量大于 `scene_budget_seconds` 时，围绕 `scene_slot.dramatic_goal` 完整演透 1 个核心因果回合（起因 → 交锋 → 结果），把次要过渡用 1 句桥接旁白或 1 句对白带过，绝不把 4–5 个事件压成无头无尾的碎镜头。
     4. **知情边界落地**：`scene_slot.viewer_must_know` 中的每一条事实，必须在台词、旁白或清晰可见的道具/动作中被观众感知，不能只留在原著背景里。

### 3.5 L1 盲观众可读性终校（`backend/shine/literary/qa.py`）

复用既有 `SemanticReview` / `LiteraryQaReport` 合同，新增两个纯函数（不改数据库表结构、不新增状态机）：

- `BLIND_VIEWER_SYSTEM_PROMPT`：以“没看过原著的普通观众”视角审阅单集拼接后的 `drama_scene_text` 序列，仅输出最多 6 条 `WARNING` / `LOCAL_REVIEW` 级 `SemanticFinding`：
  - `VIEWER_PREMISE_UNCLEAR`（开场未交代清主角处境/目标）；
  - `VIEWER_CAUSAL_JUMP`（场间或拍间出现未桥接的因果/时空断层）；
  - `VIEWER_DIALOGUE_FRAGMENTED`（主角台词过碎导致关键冲突听不懂）。
- `blind_viewer_request(episode_scenes: list[dict[str, Any]], *, max_chars: int = 8_000)`：仅拼装各场 `drama_scene_text` 与 `transition_from_prev`（刻意隐藏原著文本），交由现有 L1 reviewer 路径按需触发，结果并入现有 `LiteraryQaReport`（advisory，永不阻塞生产）。

### 3.6 前端默认值对齐（`frontend/src/components/`）

- `StreamlinePanels.tsx`：新项目未持久化 `narration_level` 时，前端初始态默认设为 `'low'`，文案清晰标注三档含义（`low`：关键转场短旁白（默认） / `none`：纯画面对白无旁白 / `high`：强旁白解说）。
- `StylePanel.tsx`：未设置 `dialogue_ratio_percent` 时的展示与占位提示从「仅原文台词」对齐为「默认 60%（高密度对白）」，显式填 `0` 时仍表示无对白。已保存或已冻结的历史项目完全沿用服务端原值。

---

## 4. 受影响模块与净增代码量估算

| 模块路径 | 改动内容摘要 | 预估净增代码行（业务 / 测试） |
|---|---|---|
| `backend/shine/agents/film_contracts.py` | `SceneSlot` 追加 3 个向后兼容叙事字段 | +12 / — |
| `backend/shine/agents/film.py` | `_effective_narrative_policy()` 统一默认 `low` + `60%`，补齐 `DramaSceneScript` 透传 | +28 / — |
| `backend/shine/literary/drama.py` | `check_drama_scene()` 双向密度/旁白比例/转场桥接裁决、旁白身份豁免、`scene_verdict()` 传参 | +95 / — |
| `backend/shine/agents/crew_prompts.py` | 重构 `series_architect_prompt()` 与 `drama_screenwriter_prompt()`，透传 `narration_level` 与 `dialogue_ratio_percent` | +75 / — |
| `backend/shine/agents/execution.py` + `api_film.py` + `director/streamline.py` | 登记 3 个新拒收码、定向返修提示词与中文标签 | +45 / — |
| `backend/shine/literary/qa.py` | 新增 `BLIND_VIEWER_SYSTEM_PROMPT` 与 `blind_viewer_request()` | +55 / — |
| `frontend/src/components/StreamlinePanels.tsx` + `StylePanel.tsx` | 新项目默认态对齐 `low` + `60%` 及三档中文说明 | +20 / — |
| 后端单测与回归测试（`test_literary_drama.py`, `test_v4_drama_layer.py`, `test_crew_prompt_contract.py`, `test_h3_narration.py`, `test_literary_qa.py`） | 覆盖新默认值、双向对白门禁、旁白占比/豁免、返修指令、盲观众 QA、旧冻结配置兼容 | — / +210 |
| 前端单测（`storyboardTone.test.tsx`, `styleFreeze.test.tsx`） | 覆盖新默认态与已冻结旧值兼容 | — / +35 |
| **合计** | **9 个业务文件 + 7 个测试文件** | **约 +330 行业务代码 / +245 行测试代码** |

---

## 5. 分阶段实施与验收计划（Antigravity 执行节奏）

### Phase 1：离线契约、裁决、提示词与前端默认态（纯 CPU / 离线回归，预计 Antigravity 1 轮完成，约 25–40 分钟）
1. 落地 `film_contracts.py`、`film.py`、`literary/drama.py`、`crew_prompts.py`、`execution.py`、`api_film.py`、`director/streamline.py`、`literary/qa.py` 及前端 2 个组件。
2. 更新既有断言中“未设 `narration_level` 默认回落 `none`”的旧用例，并保留显式 `narration_level="none"` 与 `dialogue_ratio_percent=0` 的强约束用例。
3. **离线必跑回归**：
   - 定向测试：`test_literary_drama.py`、`test_v4_drama_layer.py`、`test_crew_prompt_contract.py`、`test_h3_narration.py`、`test_literary_qa.py`、`test_film_crew.py`、`test_offline_e2e.py`；
   - 全量后端 8 分片：`CODEBUDDY_SAFE_DELETE_ENABLED=0 .\run_backend_shards.ps1 -WorkRoot <测试根>`；
   - 静态与契约校验：`ruff check shine tests`、Copilot 契约 `--check`；
   - 前端：`npx vitest run --no-file-parallelism`、`tsc --noEmit`、`npm run build`。

### Phase 2：真实 LLM 剧本盲评 + 本机 ComfyUI/H3 真机端到端验收（独立于 Phase 1，需本机 GPU）
1. **真实 LLM 文学层验收（无需 GPU，约 5–10 分钟）**：
   - 选取 1 份此前暴露“剧情跳跃、无旁白、对白稀碎”的真实小说章节（60–90 秒单集预算），跑通 `series_architecture → drama_scene → blind_viewer_request`；
   - 量化核对：含台词节拍占比 ≥ 60%、非旁白单句均长 ≥ 8 字、旁白占比 10%–35% 且精准落在集首或转场处、`DRAMA_DIALOGUE_TOO_SPARSE` 触发返修后一次收敛、盲观众 L1 无 `VIEWER_CAUSAL_JUMP` 高危发现。
2. **本机 H3 真机成片验收（需本机 GPU + 隔离栈，遵循 `AGENTS.md` §5.3 / §6.4）**：
   - 启动隔离栈跑 1 集含「对白 + 1–2 句 `speaker="旁白"`」的真实 Ref2VA H3 出片；
   - 人工审片核对：① 旁白镜无画内人物错位对口型（`h3/narrator.py` 生效）；② 对白完整说完无截断（尾帧 ≥ 0.8s）；③ 找未看过原著的人盲看成片，能一次听懂人物关系、冲突起因与反转。
   - 完成后按 §6.4 执行竣工清理并恢复日常配置复验。

---

## 6. 参考社区工程实践

- [shortdramaskills.com — AI 短剧和网文 Skill 三轮匿名盲测](https://shortdramaskills.com/evals/)
- [lixiaoxiao9888-create/short-drama-factory](https://github.com/lixiaoxiao9888-create/short-drama-factory)（冲突分型双向字数密度带、三通道分流与大白话同轮直给）
- [zhu5859243-free/hongguo-shortdrama-screenwriting](https://github.com/zhu5859243-free/hongguo-shortdrama-screenwriting)（E14 旁白/OS 占比不超过对白 1/3 的确定性机检）
- [adoria111/emma-screenwriting-skills](https://github.com/adoria111/emma-screenwriting-skills)（观众知情边界表）
- [zenstory-ai/drama-skills](https://github.com/zenstory-ai/drama-skills)（因果节点驱动改编与软门禁原则）
- [Shanyin-ai/shanyin-screenwriting-master](https://github.com/Shanyin-ai/shanyin-screenwriting-master)（场景微戏剧动作闭环与口语化对白标准）
