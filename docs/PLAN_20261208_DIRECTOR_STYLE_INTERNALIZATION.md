# 导演风格内化建设方案（2026-12-08）

> 目的：把本机 MiniMax Design 里「影视风格化」技能包的**方法论**内化进 Shine，让用户在**七阶与四阶**流水线里能便利地选到更多可参考的导演风格。
> 本文是给建设 agent 的完整口径。**所有内容必须自己写，不得复制第三方原文。**

## 0. 一句话目标

在**不新增第二条提示词链路、不新增检查/状态/入口**的前提下，扩充 `config/director_styles/builtin/` 的风格库内容，并开一条「用户自定义风格」通道；七阶与四阶已经共用同一目录与同一套裁决，因此**只需加内容与一条用户来源，不需要改链路**。

## 1. 事实与边界

### 1.1 第三方来源与许可结论

- 来源目录：`C:\Users\Administrator\.hub\skills\`（37 个技能包，MiniMax Design 的社区下载区）。
- **37 个 `meta.yaml` 全部没有 license / copyright 字段**；作者为 MiniMax Design / MiniMax Hub / 官方设计团队 / 海螺Hub。
- 因此：**只借鉴方法论，用我们自己的话重写**；不复制任何原文段落、固定句、表格或模板。
- **剧照、色卡 PNG、取色脚本一律不进仓库、不进安装包**；不引用具体影片、角色、演员作为风格依据。
- 参考包中与本方案相关的机制见附录 A（只记机制，不记原文）。

### 1.2 用户已裁定事项

| 事项 | 裁定 |
|---|---|
| 三原则 | 内化必须在三原则框架内进行 |
| 目的 | 让七阶与四阶拥有更多便利的可参考导演风格 |
| 色卡能否进镜头参考 | 取决于影响范围（见 §4.3，本方案建议**本轮不做**） |
| 用户自定义风格通道 | **开** |
| H3 工程事实 | **以本项目当前工程规范为准**，不因第三方手册改动 `H3_LIMITS` |

### 1.3 不可逾越的边界

- `H3PromptCompiler` 是提示词唯一出口；技能与风格**不得**自己产出最终提示词。
- 视觉描述用英文（`H3_ENGLISH`），台词与画内文字保留原文。
- 禁止纯文字直出视频（`shine/h3/mode_policy.py` 是唯一裁决口）。
- 风格只能由**用户冻结**的 Style Bible 决定；AI 不得静默创建、替换、批准主素材。
- 字幕的生成、批准、应用只在⑦。
- 仓库不得提交第三方版权素材、权重、生成视频、密钥。
- 不得改仓库根 `.env` 基线；测试产物只进 `<测试根>`；不执行 `npm ci` / `npm install`。

## 2. 三原则落点

### 2.1 唯一事实 / 唯一裁决 / 唯一执行者

| 事项 | 唯一事实 | 唯一裁决 | 唯一执行者 |
|---|---|---|---|
| 导演风格目录 | `config/director_styles/builtin/*.json` | `DirectorStyleProfile` 校验（`backend/shine/director_styles/contracts.py`） | `DirectorStyleCatalog`（只读、fail-closed、canonical sha256） |
| 技法是否生效 | `StyleResolution`（含 `resolution_sha256`） | `DirectorStyleResolver.resolve` | 同上 |
| 绑定与投影 | `director-style-binding/1` 快照 | `make_binding` / `validate_binding` / `image_style_projection` | 七阶 `api_director_styles.apply-draft`；四阶 `foundation/director_styles.build_director_style_binding` |
| 冻结 | `StyleVersion` | 用户动作 | 既有冻结链（本方案不改） |
| 镜头参考策略 | `shot_reference_policy` 的角色四元组 | 七阶 `SHOT_REFERENCE_*_ROLES`（`backend/shine/agents/film.py:128-131`）；四阶 `label_ordered_m4_bindings`（`backend/shine/manual4/prompts/service.py:110`） | 两条线各自的参考装配 |
| 提示词 | 冻结请求哈希 | `H3PromptCompiler` | 唯一出口；新行为只进**下一个编译器版本**，已发布版本逐字节不变 |

### 2.2 三条禁令自查（每条新增内容都要过这三问）

1. **不新增检查**：自定义风格仍用 `contracts` 那一套校验，不加「风格合规门」「风格审核卡」。
2. **不新增状态**：自定义风格**不设**「待确认 / 已批准 / 已入库」状态字段。确认 = 用户点绑定；入库 = 用户显式动作。
3. **不新增入口**：复用既有 `/api/v1/director-styles`、`/projects/{id}/director-style/preview`、`apply-draft`，四阶复用 `foundation.list_director_styles` / `summarize_director_style`；**不开新页面、不开新 API 命名空间、不开第二个校验器**。

## 3. 现状契约速查（建设前必读）

### 3.1 `director-style/1` 契约（`director_styles/contracts.py`）

- 顶层：`schema_version="director-style/1"`、`id`（`^[a-z0-9]+(?:-[a-z0-9]+)*$`）、`name_zh`（≤80）、`version`（semver）、`summary_zh`（≤240）、`categories`（1–12 个，标签正则 `^[a-z0-9][a-z0-9-]{0,39}$`）、`style_bible`、`techniques`（1–40 条）、`source_notes`（≤12 条，每条 ≤500 字）。
- `style_bible` 是 `StyleBible`：**7 个必填字段**（`photography_language` / `shot_blocking` / `color_palette` / `lighting_tone` / `lens_texture` / `editing_rhythm` / `sound_performance`）。另有 4 个可选设置（`film_type` / `dialogue_ratio_percent` / `narration_level` / `max_shot_seconds`）——**builtin profile 不得设置它们**（见 §3.7 的测试断言）。
- `StyleTechnique`：`id`、`target ∈ {camera, lighting, color, texture, editing, sound}`、`priority 0–100`、`when.scene_tags_any`（**只能取 11 个固定标签**：`action / architecture / day / dialogue / drama / emotion / exterior / interior / mystery / night / urban`）、`instruction_en`（**必须英文，12–700 字，不得含 CJK**）、`requires_capabilities`（**只能取 5 个**：`ffmpeg-cut` / `ffmpeg-crossfade` / `ffmpeg-speed-ramp` / `h3-camera-motion-prompt` / `h3-lighting-prompt`）、`conflicts_with`（只能引用本 profile 的 technique id 或 7 个 `RECOGNIZED_LOCKED_CONSTRAINTS`）。

### 3.2 目录与解析（`director_styles/catalog.py`）

- 只读 `config/director_styles/builtin/*.json`；`MAX_PROFILE_BYTES = 64 KiB`、`MAX_PROFILE_FILES = 200`。
- fail-closed：禁符号链接、禁重复 JSON 键、非 UTF-8 / 非法 JSON / 校验失败一律 `STYLE_PROFILE_INVALID`；`(id, version)` 重复即 `STYLE_PROFILE_DUPLICATE_ID_VERSION`。
- `canonical_sha256`：UTF-8、`sort_keys=True`、紧凑分隔符、`allow_nan=False`。
- `list_latest()` 按 id 取最高 semver；`get(id, version?)` 同理。

### 3.3 绑定与两线共用（`foundation/director_styles.py`）

- 七阶与四阶**共用**：`list_director_styles()`、`build_director_style_binding(profile_id, strength, film_type)`、`summarize_director_style(binding)`、`build_neutral_film_type_binding(film_type)`、`compose_material_image_prompt(...)`（四阶素材图，走 `image_style_projection` + `material_film_type_sentence`）。
- `build_director_style_binding` 里有一条**介质自动推断**：`entry.source == "builtin"` 且 `categories` 含 `animation` 时自动 `film_type=animation`。新增来源（用户风格）必须显式决定是否沿用（见 §6）。
- 强度只有三档：`subtle` / `balanced` / `strong`。

### 3.4 解析器（`director_styles/resolver.py`）

- 按 `scene_tags_any` 命中、`requires_capabilities` 齐备、`blocked_constraints` 不冲突筛选；再按 `(-priority, id)` 排序，剔除互相 `conflicts_with` 的条目。
- **每个 target 的条数上限**：`subtle=1` / `balanced=2` / `strong=40`。→ 同一 target 想表达多条规则时，**优先写进同一条 `instruction_en`**，否则低强度下会被截断。
- 产出 `StyleResolution`（含 `constraints` 按 target 分组、`rejected`、`input_sha256`、`resolution_sha256`）。

### 3.5 cinema_skills 加载器（`agents/cinema_skills.py`）

- `manifest.json` schema `shine-cinema-skills-manifest/1`；单文件 ≤32 KiB、manifest ≤128 KiB；每个文件钉 sha256；路径不得越界、不得符号链接。
- 许可白名单：`Apache-2.0 / MIT / CC-BY-4.0 / Shine-Original`。
- 角色白名单：`scriptwriter / director / cinematographer / editor / continuity_supervisor`。
- 工具白名单：`propose / edit_intent / style_proposal / continuity_physical`。
- `film_types` 只能是 `live_action` / `animation`。
- 禁止内容：任何 `https?://`（`external_url`）、shell 执行、prompt 覆盖、权限抬升。
- 默认 token 预算 1200、最多选 2 个技能；`target_fields` 与 `tags` 是自由字符串（无白名单）。

### 3.6 镜头参考与编译器（现状，影响 §4.3）

- 七阶 `agents/film.py:128-131`：`SHOT_REFERENCE_REQUIRED_ROLES=("character",)`、`OPTIONAL=("voice",)`、`LOCATION=("scene","picture")`、`EXCLUDED=("style_reference","last_frame")`；`shot_reference_policy` 用它算 `policy_compliant` 与 `excluded_assets_used`（被 147 / 156 / 746 / 2828 / 2926 使用；`agents/crew_prompts.py:912` 已把该字段写进模型提示词）。
- 四阶 `manual4/prompts/service.py`：`build_shot_reference_manifest`（:183）从 `M4ShotAssetBinding` 装配，`order_m4_shot_bindings`（:85）与 `label_ordered_m4_bindings`（:110）决定 `h3_label` / `image_slot`；四阶**没有** `style_reference` 排除概念。
- 编译器 `h3/compiler.py`：参考清单校验 `validate_reference_manifest` / `_count_references` / `validate_reference_capacity`（`H3_LIMITS`：9 图 / 3 视频 / 3 音频 / 合计 12）、标签唯一性 `H3_DUPLICATE_LABEL`、模式不匹配 `H3_MODE_REFERENCE_MISMATCH`；标签族 `<Subject N> / <Picture N> / <Video N> / <Audio N>`；**目前没有 `style_reference` 分支**（只有 `scene` / `prop` / `sfx` / `music` / `dialogue` 与 `role == "continuity_derivative"`）。
- 四阶 `reference_manifest_sha256` 参与复用判定（`manual4/production/service.py` 582 / 766 / 837）。

### 3.7 测试钉住的事实（新增 profile 必须同步）

`backend/tests/test_director_styles.py`：

- `:48-58` 钉死 builtin 名单集合、`source == "builtin"`、sha256 长度与自洽、**`len(style_bible.model_dump()) == 7`**。
- `:170-228`（`test_six_profiles_produce_different_camera_and_edit_constraints_and_compile_official_sections`）遍历全部 `list_latest()`，在 `strength="strong"` + 10 个 scene tag（除 `drama` 外的全部）下断言 `len(camera_texts) == 6`、`len(editing_texts) == 6`、`len({prompt_sha256}) == 6`。
  → **每个 profile 必须产出互不相同的 camera 文本、editing 文本与编译提示词哈希**，且在上述标签下至少各命中一条 `camera` 与 `editing` 技法。
- `:236-239` 钉死 `/api/v1/director-styles` 返回的 id 集合。

新增 profile 时这些是**事实变更**，必须同步更新断言（并把测试名里的 `six` 改成实际数量）；**不得放宽或删除其他断言，不得用改预期制造 PASS**。

## 4. 交付物

### 4.1 组 A · 风格库内容扩充（零 schema 变更，两线同时受益）

| 编号 | 做什么 | 落点 | 字段级要求与坑 |
|---|---|---|---|
| A1 | 新增 builtin 风格 profile（先做哪几位见 §6） | `config/director_styles/builtin/<id>.json` | 必须过 §3.1 全部校验；`style_bible` 恰好 7 字段；`instruction_en` 英文 12–700 字；`source_notes` 写明「非复刻具体作品」；必须满足 §3.7 的可区分性 |
| A2 | 给现有 6 位与新 profile 各补**一条 `target=color` 的色彩角色技法** | 同上 | 色彩按角色写、不堆色值：背景主色 / 阴影色与深度 / 主光与高光色 / 至多一个小面积强调色（只落在剧本已有物件或真实光源上）/ **肤色保护**（环境色只影响光照方向与明暗，不染肤色；黑白方案把肤色深浅保留为对应灰度）。**写成一条**（因 `subtle` 每 target 只留 1 条） |
| A3 | 给每位补「**它不是什么**」2–3 条 | `source_notes` | 用中文；避开 §4.5 的禁用措辞 |
| A4 | 给 `hayao-miyazaki` 补**原创边界清单** | `source_notes` 或新增 technique | 不得复刻可识别角色、标志性服装、特定载具、具体地点、宗教建筑、Logo、文字标识、经典构图；用户要求直接模仿时保留情绪意图并重建原创 |
| A5 | 补**色值来源标注**纪律 | `source_notes` | 四类来源（用户截图取色·方法未核实 / 用户设计建议 / 单帧取样 / 人工建议）；面积是建议值，不是官方 LUT 或全片统计；不得把人工建议值说成从影片提取 |
| A6 | **参考素材分工**（建议级，不做门禁） | `config/cinema_skills/`（director 角色技能或并入现有技能） | 影调参考只管影调与光色、不管构图/机位/人物/场景；人物参考只管身份/外观/服装、不管颜色基调；场景参考只管空间/布局/构图、不管人物身份；镜头表管运动与剪辑、不管颜色 |
| A7 | **极短镜头风险** + **接触界面几何纪律** | 补进 `config/cinema_skills/physical-continuity-and-anti-glitch/references/common-h3-continuity-anomalies.md` | 极短内部切点可能被模型吞掉（提示风险，不改时长）；舱门/窗/铰链/把手等接触界面须写清摄影机看哪一侧、开口位置、开启轨迹、允许接触点、**禁止凭空新增结构**；批准资产里没有的踏板/平台/舱口不得自行推断 |
| A8 | **设计指纹**（角色可辨识度） | `backend/shine/asset_center/character_sheet.py` 提示词侧，或 cinema_skills | 每个角色 2–5 个可见标志性特征 + 一个亚文化/职业/生活方式锚点 + 一个叙事道具 + 符合性格的微动作；多角色拉开材质/轮廓/年龄/剪影差异。**视图版式不内化**（我们刚定案 2 视图） |

### 4.2 组 B · 用户自定义风格通道（用户已裁定要开）

**流程骨架**（自己实现，不照抄）：

1. 用户点名某位未收录导演，或上传自己的参考图 / 色卡。
2. 确认依据范围（3–4 部代表作或用户指定素材）；找不到足够依据就如实说明，**不凭空编写风格**。
3. 参考图**只作分析与取色**：不作为生成参考上传、不当成品、不复制其中的角色/服装/道具/场景、不进仓库、不进安装包。
4. 产出候选风格卡（结构同 `DirectorStyleProfile`），并区分「素材可见」与「作品知识（转译建议）」，后者措辞保守。
5. **用户确认后**才允许绑定到项目（走既有 `preview` + `apply-draft`）。
6. 任务结束询问是否入库；入库 = 写入 `config/director_styles/builtin/`，属显式动作并走 §5.6 提交流程。

**必须先写死的实现细节**

- **读取源扩展**：`DirectorStyleCatalog` 增加用户目录来源（建议 `<日常数据目录>\director_styles\`，见 §6），仍 fail-closed；用户目录不存在视为空，**不得阻断启动**。
- **不新增第二套 schema / 校验器 / 解析器**：用户条目与 builtin 走同一个 `DirectorStyleProfile` 校验、同一个 `DirectorStyleResolver`。
- **id 冲突**：用户 profile 的 id 不得与 builtin 同 id（拒绝，避免影子覆盖）。
- **source 标记**：用户条目 `source="user"`；注意 `build_director_style_binding` 的 animation 自动推断只对 `source=="builtin"` 生效——**建议对 user 不自动推断**，由用户显式选 `film_type`（避免静默决定介质）。
- **版本不可变**：用户 profile 同样参与 `register_profile_revision` 与 `STYLE_PROFILE_VERSION_IMMUTABLE`；改内容必须升 `version`。
- **不新增状态字段、不新增 API 命名空间**：复用既有列表/详情/preview/apply-draft。
- **生成候选风格卡的执行者**：走既有 LLM 通道（遵守 `call_material_agent` / `pace_provider_call` 纪律），**不得新开 provider 路径**；产物是 JSON 候选，必须过 `DirectorStyleProfile` 校验后才落盘；用户确认前不落 builtin、不绑定项目。
- **不做自动取色脚本**：引入取色脚本等于新增执行者与依赖。**建议不引入**，色彩一律按 A2 的色彩角色用文字描述；用户明确提供色值时只作为参考值记录并标注来源。

### 4.3 组 C · 色卡进镜头参考（建议本轮不做）

**影响范围（7 项）**

| # | 影响面 | 位置 | 性质 |
|---|---|---|---|
| 1 | 七阶参考策略语义 | `agents/film.py:131` 的 `SHOT_REFERENCE_EXCLUDED_ROLES`，被 147 / 156 / 746 / 2828 / 2926 使用；改它会改变 `policy_compliant` 含义，而 `agents/crew_prompts.py:912` 已把该字段写进模型提示词 | 改既有裁决语义 |
| 2 | 四阶参考装配 | 四阶无该排除；参考来自 `M4ShotAssetBinding` + `label_ordered_m4_bindings` 分配 `h3_label` / `image_slot` | 需新增绑定角色与固定排序位 |
| 3 | 编译器 | 无 `style_reference` 分支；必须新增「本图只控制影调与光色，不决定构图、机位、人物或场景」声明 + 固定负面句（不把色块/文字/编号/排版画进画面） | **必须新编译器版本**（已发布版本逐字节不变） |
| 4 | 参考容量 | 占 9 图之一；`H3_LIMITS` 数值不变，但用户可用参考减少 | 体验影响 |
| 5 | 失效与重算 | manifest 变化 → 四阶 `reference_manifest_sha256` 参与复用判定（`manual4/production/service.py` 582 / 766 / 837） | 行为正确但会触发重算，需预期 |
| 6 | **铁律风险（最关键）** | 色卡**不得**计入「可用参考」判定，否则「纯文字 + 色卡」会绕过 `PROJECT_REQUIRES_REF2VA` | 必须显式排除，否则违反禁 T2VA 铁律 |
| 7 | 画面风险 | 模型可能把色块 / 排版画进画面 | 必须无文字色卡 + 固定负面句 + 固定第 1 位 |

**结论**：影响范围跨 4 个模块（film.py 策略 / manual4 绑定 / compiler / 容量与 sha），且必须新编译器版本 + 改变既有裁决语义 + 新增一条防绕过的排除规则（触碰禁令 1）。**本轮不做，单独立项**；前置条件：素材侧能产出无文字色卡资产并走既有晋升链，且第 6 条的排除被证明成立。

### 4.4 组 D · 不采纳清单

| 项 | 理由 |
|---|---|
| 固定质感后缀拼接 + 负面词拼接 + 超限压缩顺序 | 违反「`H3PromptCompiler` 唯一出口」；我们的风格经 `StyleResolution.constraints` 进入编译器，不走字符串拼接 |
| 画幅适配短语替换表（21:9 / 16:9 / 9:16 / 1:1） | 画幅只有一个控制点（⑤ `outputFrame.ts` + `h3/output_frame.py`） |
| 各包自定提示词模板（8/9/11 段、字数预算） | 唯一出口 |
| 剧照、色卡 PNG、取色脚本、外部模型（Midjourney / NanoBanana Pro）依赖 | 版权 / 新增执行者与依赖 |
| 「文字必须由视频模型画内渲染、禁止后期叠字」 | 字幕生成/批准/应用只在⑦ |
| 「≤15 秒绝不拆分」 | 与多镜 series + FL2VA 尾帧续接冲突 |
| 第三方 H3 手册的工程数值 | 用户已裁定以当前工程规范为准 |

### 4.5 风格文本的注入防护坑（写 JSON 前必读）

`contracts._INJECTION` 与 `_HTML_OR_PROMPT_TAG` 会**直接拒绝**风格文本，建设时必须避开（**即使是否定句也会被拒**）：

- 任何 `https?://`、`www.`、Windows 路径、反斜杠。
- **任何含斜杠的词组**（正则 `\b[\w.-]+(?:/[\w.-]+)+\b` 会命中中文斜杠用法，例如「镜头/机位」）。
- 「忽略 / 无视 + 之前 / 上文 / 系统 / 开发者 / 规则」。
- 「改写 / 擅自改 / 替换 + 剧情 / 对白 / 人物身份 / 镜头时长」。
- 「执行命令 / 脚本 / 工具」。
- 任何 `<system` / `<assistant` / `<user` / `<shot` / `<subject` / `<picture` / `<audio` / `<video` 标签。
- 控制字符（`\n` `\t` 除外）。
- `instruction_en` 另禁 CJK。

## 5. 实施顺序与验收

### 5.1 顺序

1. **阶段 1 · 组 A 的 A2/A3/A4/A5 + A6/A7/A8**：不动 builtin 名单，测试面最小。
2. **阶段 2 · 组 A1 新增 profile**：必须同步更新 §3.7 的三处断言与测试名。
3. **阶段 3 · 组 B 用户自定义风格通道**。
4. **阶段 4 · 组 C**：单独立项，需用户再次裁定。

### 5.2 验收（每阶段都要走）

```powershell
# 定向（<测试根> 取本机约定值；--basetemp 的上级目录必须先存在）
backend\.venv\Scripts\python.exe -m pytest `
  backend/tests/test_director_styles.py `
  backend/tests/test_director_style_image_only_v213.py `
  backend/tests/test_director_streamline.py `
  backend/tests/test_h3_antipitfall_p0_v214.py `
  backend/tests/manual4/test_p6_ux_fixes_round.py `
  -q -p no:cacheprovider --basetemp=<测试根>\manual\<轮次>\bt
```

- 之后：后端全量 8 分片（`.\run_backend_shards.ps1 -WorkRoot <测试根>`，命令前加 `CODEBUDDY_SAFE_DELETE_ENABLED=0`）；前端 `npx vitest run --no-file-parallelism`、`tsc --noEmit`、`npm run build`；`ruff check shine tests`；Copilot 契约 `--check`；Alembic。
- 只有改了启动方式、依赖、端口、数据目录或前端产物时，才需要跑启动器四条验收。
- 提交：`git add <明确路径>`，**不 `git add -A`**；未经用户授权不推远端、不自动合并 PR。

## 6. 待用户裁定

1. **组 A1 先做哪几位**，以及**命名是否带人名 / 厂牌**（现有 6 位都是人名 id；默认建议描述性 id）。
2. **组 B 用户风格落盘目录**是否用 `<日常数据目录>\director_styles\`（本方案默认建议）。
3. **组 B 是否允许 user profile 自动推断 `film_type`**（本方案建议不推断，由用户显式选）。
4. **组 C 是否单独立项**（本方案建议本轮不做）。

## 附录 A · 来源机制清单（只记机制，不记原文）

| 来源包（`~/.hub/skills/`） | 我们采纳的机制 | 落点 |
|---|---|---|
| `stylized-director-shots` | 色彩角色五分 + 肤色保护；色值来源四类标注；方案 `fits`/`avoid` 与互斥；「它不是什么」；参考素材分工；用户自带参考 → 风格卡 → 用户确认 → 可选入库；剧照只作分析不作生成参考 | A2 / A3 / A5 / A6 / 组 B |
| `shaw-brothers-film-look` | 质感分层的写法（风格定调 / 光影 / 胶片质感 / 场景氛围 / 色调 / 肤色分离）；负面清单与正向同时给；「人物关键特征放主体最前」；回归清单的证据纪律（静态核对与实测分开、未勾选不代表已通过） | A2 / A3；证据纪律与我们现有铁律一致，不新增 |
| `miyazaki-inspired-animation` | 原创边界清单；场景锚点只含环境；接触界面几何与禁止凭空新增结构；资产锚点改动只使依赖它的下游失效 | A4 / A7 |
| `character-identity-asset-studio` | 设计指纹（2–5 个可见记忆点 + 身份锚点 + 叙事道具 + 微动作）；多角色差异拉开；返工只回到最早受影响阶段 | A8 |
| `reference-video-recreation-workflow` | 参考容量「必需 / 可选」分离、超限先暂停不静默丢弃 | 记录备查；本轮不动（改它需动 manifest 结构） |
| `h3-visual-design` / `cinematic-title-sequence` / `ui-motion` / `h3-prompt-expert` 等 | 无（提示词骨架、运行时依赖、画幅与字数预算均不采纳） | 组 D |

## 附录 B · 给建设 agent 的提示词

见对话中同步给出的提示词；核心是：按阶段 1→2→3 实施、严格遵守 §1.3 / §2.2 / §4.5 / §5.2、不得复制第三方原文、不得提交第三方素材、不得擅自推远端，并在完成后按 §5.2 报告实测结果（未验证项如实写「未验证」）。
