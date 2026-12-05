# Shine Video Studio 架构规格书：将 `pacing` 原位重构为影片类型开关并实现全链路贯通

- **文档编号**：`plan_20261204_film_profile_end_to_end`
- **适用基线**：`anjingdtl/shine-video-studio` (`main`, `H3PromptCompiler 2.19.0`, Literary V5.1, 7 阶段主线)
- **核心目标**：将现有仅在大纲合并阶段生效的 `pacing` 三档控制器原位演进为**四档影片类型（Film Profile）开关**，在不新增平行流水线、不新增数据库表/状态字段、不改动 `H3PromptCompiler` 物理编译内核的前提下，沿 **Stage 1 大纲 → Stage 2 文学与门禁 → Stage 3 分镜与表演调度 → Stage 6 H3 编译** 实现单一事实的全链路贯通。

## 1. 背景与当前断链诊断

当前仓库中 `backend/shine/materialprep/pacing.py` 已定义三档节奏开关（`compact` 紧凑剧情 / `balanced` 均衡剧情 / `relaxed` 舒缓剧情），并在前端 `OutlineConfirmationPanel.tsx` 与 `StoryPreparationPanel.tsx` 中暴露为单选组。但源码审计显示存在两个结构性问题：

1. **语义局限于剧情片内部**：三档仅调节剧情片的节奏疏密，无法覆盖**纪录片**（高旁白 + 访谈/空镜结构）与**广告片**（无场次桥接 + 快切 + 纯道具主锚定），而武侠/奇幻/科幻本质上仍属于戏剧冲突型剧情片，仅需世界观与资产层差异。
2. **下游链路完全断链**：`pacing` 目前仅在 `backend/shine/materialprep/story.py` 的 `_merge()` 中拼接进大纲合并提示词，并写入 `StoryOutline.payload_json["pacing"]`；后续 `backend/shine/literary/drama.py`（硬编码 `effective_ratio=60`、`MAX_LOW_NARRATION_RATIO=0.35`、`SPEECH_CHARS_PER_SECOND=4.2`、强制 `entry_bridge` 与 `DRAMA_STATIC_PINGPONG`）、`backend/shine/literary/qa.py`（`SECRET_MARKERS`）以及 `backend/shine/agents/scene_director.py`（硬编码 `SHORT-DRAMA RHYTHM`）均未读取该事实，导致“上游选舒缓、下游按短剧快切硬审”的自相矛盾。

## 2. `AGENTS.md` 三原则合规审计

| 三原则 | 合规设计 | 明确禁止事项（防叠床架屋） |
| :--- | :--- | :--- |
| **一套事实（One Truth）** | 唯一配置登记表落点：`backend/shine/materialprep/pacing.py`（原位升级为 `FilmProfileSpec` 不可变字典 + `resolve_film_profile()`）。唯一项目台账落点：复用现有 `StoryOutline.payload_json["pacing"]`（零 Alembic 迁移、零新增同步状态字段）。 | 禁止新建平行 `genre` 字段与 `pacing` 并存；禁止前端维护独立硬编码副本（前端文案与选项必须与后端枚举一一对应）。 |
| **一个裁决（One Verdict）** | 文学 L0 门禁继续由唯一的 `check_drama_scene()` / `architecture_refusals()` 裁决，仅将写死常量替换为读取 `profile: FilmProfileSpec` 的阈值与开关；Ref2VA 准入继续由 `mode_policy.py` 单口裁决。 | 禁止为纪录片/广告片另写 `check_documentary_scene()` 或新增平行审核门；禁止在下游新增额外预检门禁。 |
| **一个执行者（One Executor）** | 大纲合并（`story.py`）、场次剧本（`drama.py`）、分镜拆解（`scene_director.py`）、表演微调（`acting_director.py`）、提示词编译（`H3PromptCompiler`）保持原有唯一执行入口。 | 禁止按题材拆出 `wuxia_pipeline.py` 等平行流水线；禁止改动 `manual4` 隔离边界；禁止在 `H3PromptCompiler` 内按题材拼接抽象画风标签。 |

### 守住既有产品不变量
- **Ref2VA-only 不变**：每一镜仍须具备至少一项参考素材（人物/场景/道具）；`commercial` / `documentary` 仅放行“无人物、纯道具或场景作为主参考”的合法 Ref2VA 镜头。
- **人物参考图至上不变**：凡有出场人物的镜头，依旧强制锁定参考图面容、发型与服装。
- **BGM 禁用（`N/A`）不变**：继续禁止非剧情配乐，由用户导出后手工配乐。
- **Director Style Image-Only 不变**：导演风格强度（`subtle / balanced / strong`）继续仅作用于素材生图，不干扰文学与 H3 视频编译。

## 3. 四档影片类型（`FilmProfileSpec`）定义与向后兼容矩阵

保留既有 wire key `pacing`（避免 API 与历史 `StoryOutline` 破坏性变更），将其枚举值扩展并规范化为以下 4 档，同时内置零破坏历史兼容映射：

| Profile ID | UI 标签 | 适用片种 | 历史值兼容映射 |
| :--- | :--- | :--- | :--- |
| `narrative_drama`（默认） | 剧情 / 类型片 | 剧情短剧、武侠、奇幻、科幻、悬疑 | `balanced`、`compact`、`None`、未知值 |
| `art_house` | 文艺 / 抒情片 | 文艺片、散文诗式影像、情绪慢片 | `relaxed` |
| `documentary` | 纪录 / 纪实片 | 纪录片、人物访谈、科普纪实 | — |
| `commercial` | 广告 / 宣传片 | 品牌广告、TVC、产品宣传、预告片 | — |

> 说明：如项目历史记录中存有 `"compact"`，兼容层将其解析为 `narrative_drama` 并在大纲提示词中保留紧致提示（或统一收口为 `narrative_drama` 默认节奏），确保旧项目可无报错重开、复算与导出。

### 全链路参数矩阵（单一真源 `FilmProfileSpec`）

| 参数维度 | `narrative_drama` | `art_house` | `documentary` | `commercial` |
| :--- | :--- | :--- | :--- | :--- |
| **大纲合并提示词** | 冲突与因果推进，均衡/紧凑节拍 | 氛围、人物内心停留与细微动作 | 事实主线、访谈观点与纪实素材结构 | 3–5 秒钩子、核心卖点与品牌落版 |
| **默认旁白级别 (`default_narration_level`)** | `low` | `low` | `high` | `high` |
| **旁白占比上限 (`max_low_narration_ratio`)** | `0.35` | `0.45` | `0.90` | `0.85` |
| **默认对白占比 (`default_dialogue_ratio`)** | `60` | `30` | `20` | `20` |
| **最低平均对白字数 (`min_avg_dialogue_chars`)** | `6.0` | `3.0` | `0.0`（允许纯旁白/空镜） | `0.0`（允许短口播/Slogan） |
| **基准语速 (`speech_chars_per_second`)** | `4.2` | `3.4` | `4.0` | `5.0` |
| **单句最大时长 (`max_line_seconds`)** | `6.5` | `8.0` | `9.0` | `5.0` |
| **单节拍动作基础时长 (`beat_action_seconds`)** | `2.0` | `3.2` | `2.5` | `1.2` |
| **强制场次桥接 (`require_entry_bridge`)** | `True` | `True` | `False` | `False` |
| **拦截静态乒乓 (`check_static_pingpong`)** | `True` | `False` | `False` | `False` |
| **悬疑秘密词检查 (`check_secret_markers`)** | `True` | `False` | `False` | `False` |
| **分镜节奏指令 (`scene_director`)** | 戏剧张力对比（Hook → 升级 → 高潮 → 尾声） | 长镜头、慢推拉、空镜呼吸与静默停留 | 访谈机位 + 纪实 B-roll 空镜 + 轻度手持自然光 | 快节奏钩子 + 微距质感 + 产品英雄光（Hero Shot） |
| **表演留白倍率 (`acting_pause_multiplier`)** | `1.0` | `1.5`（拉长 `pre_speech` 与 `aftermath`） | `0.9` | `0.6`（紧贴口播与画面切换） |
| **H3 编译器内核 (`compiler.py`)** | **不变**（物理与 Ref2VA 统一编译） | **不变** | **不变**（正常支持高 VO + 干净底噪） | **不变**（正常支持纯道具/场景主参考） |

## 4. 逐模块改造清单

1. **`backend/shine/materialprep/pacing.py`（核心单一真源）**
   - 定义不可变 `@dataclass(frozen=True) class FilmProfileSpec` 与 `FILM_PROFILES: dict[str, FilmProfileSpec]`。
   - 实现 `resolve_film_profile(value: str | None) -> FilmProfileSpec`（含 `compact`/`balanced` → `narrative_drama`、`relaxed` → `art_house` 的向后兼容映射）。
   - 保留 `normalize_pacing`、`pacing_label`、`pacing_instruction`、`PACING_PROFILES` 作为兼容导出，确保所有既有调用与测试零破坏。
2. **`backend/shine/materialprep/story.py`**
   - 在 `queue_outline()` 与 `_merge()` 中改用 `resolve_film_profile()` 注入对应类型的 `outline_instruction`，并在 `StoryOutline.payload_json` 中写入规范化后的 `pacing` 与 `pacing_label`（同时保留原有字段名不变）。
3. **`backend/shine/literary/drama.py` 与 `backend/shine/literary/qa.py`**
   - `check_drama_scene()`、`scene_verdict()`、`spoken_seconds()`、`beat_seconds()`、`speech_pacing_guidance()` 接收可选参数 `film_profile: str | FilmProfileSpec | None = None`（默认回退至 `narrative_drama`，保持现有全部单测行为 100% 一致）。
   - 将硬编码阈值与开关（`MAX_LOW_NARRATION_RATIO`、`MIN_AVG_DIALOGUE_CHARS`、`SPEECH_CHARS_PER_SECOND`、`MAX_LINE_SECONDS`、`BEAT_ACTION_SECONDS`、`_BRIDGE_REQUIRED_TRANSITIONS`、`DRAMA_STATIC_PINGPONG`）改为从 `profile` 读取。
   - `qa.py` 中 `SECRET_MARKERS` 检查受 `profile.check_secret_markers` 控制。
4. **`backend/shine/director/pipeline.py`（全链路透传唯一连线）**
   - 在读取已确认 `StoryOutline` 构造文学上下文（Stage 2）与分镜上下文（Stage 3）处，提取 `outline.payload_json.get("pacing")` 并透传至 `drama`、`scene_director` 与 `acting_director`。
5. **`backend/shine/agents/scene_director.py`**
   - 将 `_short_drama_rhythm()` 升级为 `_scene_rhythm_guidance(scene_budget_seconds, scene_count, film_profile)`：默认 `narrative_drama` 原文不变，其余 3 档输出对应的分镜节奏与运镜指导，并将 `film_profile` 透传给 `speech_pacing_guidance(film_profile)`。
6. **`backend/shine/agents/acting_director.py`**
   - `compute_pre_speech_budget()` 接受可选 `film_profile`，按 `profile.acting_pause_multiplier` 缩放 `target_pause_s`（受安全下限 `_MIN_PRE_SPEECH_WINDOW_S` 与镜头总时长硬边界保护，不破坏既有时序不变量）。
7. **前端 UI 与常量（零新增控件，原位升级）**
   - `frontend/src/constants.ts`：更新 `pacingOptions` 为 4 档影片类型（`narrative_drama` / `art_house` / `documentary` / `commercial`），默认选中 `narrative_drama`。
   - `frontend/src/components/OutlineConfirmationPanel.tsx` 与 `frontend/src/components/StoryPreparationPanel.tsx`：原位更新默认 state 与单选组标题（如“影片类型”），不增加任何新表单项。

## 5. 工程量估算与分阶段验收计划

- **净代码行数估算**：约 **+260 ~ +340 净增行**（后端约 +210 行，前端约 +30 行，测试约 +80 行；零数据库迁移）。
- **Phase 1：离线代码改造与全量回归（预估 25–40 分钟，纯 CPU）**
  - 完成上述后端、前端改造与单元测试（覆盖 4 档解析、历史值 `compact`/`balanced`/`relaxed` 兼容、4 档 L0 门禁边界差异、`scene_director` 节奏指令切换、`acting_director` 留白缩放、前端单选渲染）。
  - 门禁：`pytest` 后端相关回归全绿 + `vitest` / `tsc` 前端构建与单测全绿。
- **Phase 2：本机 ComfyUI / RTX 5080 快速实机验收（预估 15–25 分钟）**
  - 按默认快速验证配置运行：**0.5x 分辨率、无二采、无 2X、PDD 8-step 加速器、8 镜**。
  - 选取 1 个非默认档（推荐 `art_house` 或 `documentary`）跑通 Stage 1 → Stage 6，核验：
    1. 大纲、文学门禁、分镜拆解与表演润色均读到同一 `StoryOutline.payload_json["pacing"]`；
    2. `H3PromptCompiler` 输出无 keyword soup、Ref2VA 锚定与 `same_scene_cut` 正常、BGM 保持 `N/A`；
    3. 8 镜实机出片节奏与留白/旁白符合所选影片类型预期。
