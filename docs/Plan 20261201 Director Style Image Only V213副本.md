# 导演风格收敛至素材生图专属（最小风险方案 & `shine-h3-compiler/2.13.0`）

- **方案日期**：2026-12-01
- **适用分支**：`main`（当前基线 `6bdd191`，`shine-h3-compiler/2.12.0`）
- **核心策略**：**最小改动、文学流零触碰**——严格遵守 `AGENTS.md` §1 三原则（一套事实、一个裁决、一个执行者），把导演风格精准接入生图唯一入口，同时仅切断视频侧的导演风格文本注入，不动文学编剧、不动连续性校验、不动 H3 `[Shot 1]` 既有结构、不动 `StyleVersion` 过期机制

---

## 1. 零触碰红线（稳住已验证基线）

以下模块本轮**一行不改**，确保 Literary V5 / V5.1、Chunked Shotboard V1、H3 `2.10.0–2.12.0` 与 `manual4` 基线 100% 稳定：

| 不动区模块 | 保持不变的原因 |
| :--- | :--- |
| `backend/shine/agents/drama.py`、`continuity_engine.py`、`materialprep/story.py` | 文学编剧、场记解耦、L0/L1 盲审、连续性校验与剧本缓存判定零触碰 |
| `backend/shine/agents/film.py` | 保留 `_effective_narrative_policy()`（`dialogue_ratio_percent` / `narration_level` / `max_shot_seconds`）、`H3_STYLE_TRANSLATION_REQUIRED` 校验与 `StyleVersion` 冻结逻辑，不改缓存/标脏语义 |
| `backend/shine/h3/compiler.py` 的 `_style_sentences()` 与 `_soundscape()` | 不改动 `[Shot 1]` 既有中性 7 维结构与声场回退逻辑，避免影响存量 H3 基线与大量已有单测 |
| `backend/shine/asset_center/character_sheet.py`、`scene_sheet.py` | 多视图编辑步保持原样，依赖已带风格的母图传递美术基调，避免二次编辑漂移 |
| `backend/shine/manual4/**`、数据库表结构、前端 UI | 四阶隔离线零改动、零 DB 迁移、零前端破坏性变更 |
| `<= shine-h3-compiler/2.12.0` 历史编译器版本 | 全部历史版本字节级回放 100% 不变 |

---

## 2. `AGENTS.md` §1 三原则收敛审计

| 原则维度 | 收敛后的唯一归口 | 禁令合规核查 |
| :--- | :--- | :--- |
| **一套事实** | 冻结的 `StyleVersion.director_style_binding` 为唯一事实，由 `materialprep/prompt_source.py::project_visual_facts()` **唯一一次读取**并附带输出 `director_style_binding` 与 `director_style_summary` | 不新增数据库表、不新增迁移、不新增平行状态字段 |
| **一个裁决** | `director_styles/service.py` 新增纯函数 `image_style_projection(binding, *, family)`，内部复用现有 `resolve_frozen_binding(binding)`（尊重 `strength` 档位），按素材族白名单裁剪静态视觉维度 | 复用现有 `DirectorStyleResolver`，不新增平行解析器或新门禁 |
| **一个执行者** | 生图预览（`api_streamline.py`）、自动物料生图（`materialprep/execution.py`）、素材中心自定义生图（`api_asset_center.py`）全部汇流至 `materialprep/prompt_source.py` 唯一合成入口 | 预览与真实 ComfyUI 提交字节一致、`prompt_sha256` 一致，不新增生图入口 |

---

## 3. 详细改造设计（仅两条隔离链路）

### 3.1 链路一：生图侧接通导演风格

#### 1) 分族白名单投影：`backend/shine/director_styles/service.py`

新增纯函数 `image_style_projection(binding: dict[str, Any] | None, *, family: str) -> dict[str, Any] | None`：

- `binding` 为空时返回 `None`；非空时调用 `resolve_frozen_binding(binding)` 获取符合当前 `strength` 档位的已解析约束。
- 严格剔除视频动态维度（`camera`、`editing`、`sound`），避免静态图出现分镜框、残影或无效文本。
- 按素材族差异化裁剪，守住定妆照中性棚拍红线：

| 素材族（`family`） | 允许注入维度 | 禁止注入维度 | 工程理由 |
| :--- | :--- | :--- | :--- |
| **`scene`（场景设定图）** | `lighting` + `color` + `texture` | `camera`, `editing`, `sound` | 场景空镜承载整部剧的光影方向、色板与材质基调 |
| **`character`（角色定妆主图）** | `color` + `texture` | `lighting`, `camera`, `editing`, `sound` | 保留 `#E8EAED` 干净中性柔光棚拍，避免实景霓虹/强侧光污染人脸与后续多视图 |
| **`prop`（道具参考图）** | `color` + `texture` | `lighting`, `camera`, `editing`, `sound` | 保持静物纯净底图与清晰材质，仅统一色调和表面质感 |

- 每个允许的 `target` 仅取优先级最高 1 条 `instruction_en`（去除末尾多余标点），返回结构：
  `{"profile_id", "strength", "resolution_sha256", "lighting", "color", "texture", "applied_targets"}`。

#### 2) 唯一视觉事实与提示词融合：`backend/shine/materialprep/prompt_source.py`

1. **`project_visual_facts()`**：利用已查询的冻结 `StyleVersion`（零额外 SQL），补充返回：
   - `"director_style_binding": style.director_style_binding if style else None`
   - `"director_style_summary": binding_summary(style.director_style_binding) if style else None`
2. **新增 `_merge_director_visual_direction(direction, projection, *, family) -> MaterialVisualDirection`**：
   - `scene`：将 `projection["lighting"]`、`projection["color"]`、`projection["texture"]` 融合进 `direction` 的 `lighting`、`palette`、`texture`（已有内容时简洁去重拼接，空字段直接填入；`era` 与 `notes` 原样不动）。
   - `character` / `prop`：仅融合 `palette` 与 `texture`，绝不改动 `lighting`。
3. **接入两个唯一合成函数**：
   - `compose_requirement_prompt()`：新增可选参数 `director_style_binding: dict[str, Any] | None = None`。当存在手工冻结 `manual` 提示词时保持 verbatim 优先不覆盖；否则融合 `image_style_projection()` 后再调用 `image_prompts.compose()`。
   - `compose_user_image_prompt()`：直接读取 `facts.get("director_style_binding")` 融合后调用 `image_prompts.compose()`。
   - 当请求显式选择 `style_preset` / `style_loras`（`styled=True`）时，沿用 `qwen_image_standard.lighting_sentence(..., styled=True)` 自动退让机制，防止与 LoRA 光影冲突；`PROMPT_TEMPLATE_VERSION` 保持 `"material-image-v6-qwen21"` 不变以兼容现有证据断言。

#### 3) 三处调用端透传（零新入口）

- `backend/shine/api_streamline.py`（`_composed_requirement_prompt`）：向 `compose_requirement_prompt()` 透传 `director_style_binding=facts.get("director_style_binding")`。
- `backend/shine/materialprep/execution.py`：提交真实生图任务时向 `compose_requirement_prompt()` 透传 `director_style_binding=facts.get("director_style_binding")`，确保预览与 ComfyUI 实际提交字节和 `sha256` 完全一致。
- `backend/shine/api_asset_center.py`：在 `payload["project_visual_facts"]` 增记 `"director_style": facts.get("director_style_summary")`，便于溯源。

---

### 3.2 链路二：分镜与 H3 视频侧停塞导演风格

仅做 3 处外科手术式切断，不触碰任何文学校验或 `[Shot 1]` 既有框架：

| 文件与函数 | 改动内容 | 稳定性保障 |
| :--- | :--- | :--- |
| `backend/shine/agents/scene_director.py::resolve_cached_translations`（约 502–504 行） | 移除 `english_style_bible(director_style_binding)`，直接走 `default_english_style_bible(style_snapshot)` | 继续输出全英文中性 `prompt_style`，**零额外 LLM 调用**，100% 稳过 `H3_STYLE_TRANSLATION_REQUIRED` 硬校验 |
| `backend/shine/api_film.py::_land_shot`（约 631–654 行） | 停止向 `camera_out["director_style"]` 写入 `camera_style_text`，停止向 `sound_out["ambience"]` 拼接 `sound_style_text`；`director_style_resolution_sha256` 与 `director_style_technique_ids` 置为 `None` / `[]` | 新落地镜头不再携带导演运镜/声效尾句；旧镜头数据仍可正常反序列化 |
| `backend/shine/h3/compiler.py` | 升级至 `COMPILER_VERSION = "shine-h3-compiler/2.13.0"`（保留 `LEGACY_GROUNDING_V212_COMPILER_VERSION = "shine-h3-compiler/2.12.0"` 与 `LEGACY_2120_VERSIONS`），新增 `director_style_image_only_v213` 开关；仅在 `_camera_narrative()` 中跳过输出 `camera["director_style"]`（不再拼出 `Director style: ...`） | `<= 2.12.0` 字节回放 100% 不变；`2.13.0` 下即便读取旧 `ShotSpec` 也不会输出 `Director style:` 污染句；`[Shot 1]` 其余句式零变化 |

---

## 4. 影响范围、净代码量与分阶段排期预估

### 4.1 改动模块与净代码量

| 模块文件 | 变更摘要 | 预估净变更行数 |
| :--- | :--- | :--- |
| `backend/shine/director_styles/service.py` | 新增 `image_style_projection()` 三族白名单投影 | +40 行 |
| `backend/shine/materialprep/prompt_source.py` | `project_visual_facts()` 读取绑定 + `_merge_director_visual_direction()` 融合 | +55 行 |
| `backend/shine/api_streamline.py`、`materialprep/execution.py`、`api_asset_center.py` | 透传 `director_style_binding` 与溯源摘要 | +15 行 |
| `backend/shine/agents/scene_director.py`、`api_film.py` | 停止用导演模板覆盖 `prompt_style`、停止写入 `camera["director_style"]` 与导演 `ambience` | +5 / -35 行 |
| `backend/shine/h3/compiler.py` | 升级 `2.13.0`，`_camera_narrative()` 跳过 `Director style:` 尾句 | +15 行 |
| `backend/tests/test_director_style_image_only_v213.py` + 存量测试适配 | 覆盖三族白名单、预览/执行一致性、多视图零注入、`2.13.0` 去污与 `<= 2.12.0` 字节回放 | +175 行 |
| **合计** | **7 个生产文件 + 测试文件，0 DB 迁移，0 文学流改动** | **生产约 +95 净行 / 总计约 +270 净行** |

### 4.2 分阶段排期

- **Phase 1：Antigravity 实施与离线全量回归（约 30–45 分钟，纯 CPU）**
  - 完成上述 7 个文件改造与新增回归测试 `test_director_style_image_only_v213.py`。
  - 适配受预期行为变更影响的存量断言（重点：`test_director_styles.py`、`test_h3_compiler.py`、`test_literary_to_h3_consistency.py`、`test_image_prompt_v6_alignment.py`），跑通全量后端离线回归。
- **Phase 2：本机 ComfyUI / GPU 快速实机验收（约 20 分钟）**
  - **生图对比**：同一剧本分别绑定 `wong-kar-wai` 与 `hayao-miyazaki`，验证场景图光影/色板差异明显、角色定妆照背景保持 `#E8EAED` 干净无偏色、5 视图不漂移，且预览与实际生图 `prompt_sha256` 一致。
  - **H3 出片抽检**（标准快速实机配方：**0.5x 分辨率、无二采、无 2X、PDD 8 步加速、8 镜**）：确认编译出的 `2.13.0` 提示词无 `Director style:` 尾句且文学/分镜节奏与改造前完全一致。

---

## 5. 验收清单（Definition of Done）

1. **文学流零触碰**：`drama.py`、`continuity_engine.py`、`story.py`、`film.py` 零改动；`scene_director.py` 零额外 LLM 调用且稳过 `H3_STYLE_TRANSLATION_REQUIRED`。
2. **三原则收敛**：零新增表/字段/解析器/生图入口；预览与真实生图执行共用 `prompt_source.py` 且 `prompt_sha256` 字节一致。
3. **生图三族白名单与多视图守恒**：`scene` 含 `lighting/color/texture`；`character`/`prop` 仅含 `color/texture` 且不含 `lighting/camera/editing/sound`；`character_sheet.py` 与 `scene_sheet.py` 零二次注入；手工冻结提示词不被覆盖。
4. **H3 去污与历史回放**：`shine-h3-compiler/2.13.0` 不输出 `Director style:`，新落地镜头 `camera` 无 `director_style`、`sound.ambience` 无导演声效拼接；`<= shine-h3-compiler/2.12.0` 全部历史版本字节级回放 100% 不变；`manual4` 零改动。
