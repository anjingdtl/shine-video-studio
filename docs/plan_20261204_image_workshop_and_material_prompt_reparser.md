# Shine Video Studio 架构设计规格说明书
## 图片工坊任务记录分页与候选删除 + 四阶/七阶素材生图提示词前置深度重解析

- **文档编号**：`plan_20261204_image_workshop_and_material_prompt_reparser.md`
- **日期**：2026-12-04
- **适用分支**：`main`（基线提交 `6f9cb7a1`）
- **覆盖范围**：
  1. 图片工坊右侧任务记录分页（每页 4 条）与双栏布局占比优化；
  2. 图片工坊右侧任务记录候选图片安全「删除」能力（后端墓碑 + 台账校验清理 + 前端按钮）；
  3. 四阶（`manual4`）与七阶（`director7`）素材需求解析完成后的专用「生图前提示词深度重解析与写入」环节。

---

## 1. `AGENTS.md` 三原则合规审计

本方案严格对照仓库唯一权威规范 `AGENTS.md` §1 三原则、三条禁令及 2026-12-04 防叠床架屋补则：

| 维度 | 唯一事实（一套事实） | 唯一裁决（一个裁决口） | 唯一执行者（一个执行者） | 禁止项核查 |
|---|---|---|---|---|
| **图片工坊任务分页** | SQLite `library_render_tasks` 表（废弃 `localStorage` 8 条截断作为主数据源） | `GET /api/v1/asset-center/image-jobs`（过滤已隐藏任务，按 `created_at DESC, id DESC` 分页） | `api_asset_center.py::list_library_image_tasks` | 不新增前端平行任务缓存状态；不破坏 `pendingIntent` 幂等恢复链 |
| **候选图片删除** | `library_versions.status`（墓碑态 `"DELETED"`）与 `library_render_tasks.payload["hidden_in_workshop"]` | `_ensure_candidate_deletable()`（校验未晋升、非当前版本、无项目分配、无衍生引用、任务已终态） | `DELETE /api/v1/asset-center/image-jobs/{task_id}/candidate` + `output_layout._referenced_paths` 文件归属核验 | 永不物理删除已晋升或被项目引用的版本；永不破坏 `RESTRICT` 外键；`output_layout` 同步跳过墓碑版本防迁移崩溃 |
| **素材生图前提示词深度重解析** | 七阶：`AssetRequirement.payload["compiled_brief"]`；四阶：`M4MaterialRequirement.compiled_prompt_json`（严守两库隔离） | 唯一共享纯域编译器 `shine/foundation/material_prompt_reparser.py`（证据包 + 反漂移硬规则 + 结构化校验）；唯一模板拼装层仍为 `image_prompts.compose` / `compose_material_image_prompt` | 七阶：`POST /projects/{id}/material-preparation/compile-prompts`；四阶：`POST /manual4/projects/{id}/materials/compile-prompts` | 不绕过 `manual_prompt` 手动冻结最高优先级；不触碰 `H3PromptCompiler` 与 `client_review_identity`；不在基础配置之外新增环境审核门 |

---

## 2. 需求一：图片工坊右侧任务记录分页（每页 4 条）与布局占比优化

### 2.1 现状根因
1. **数据源违背「一套事实」**：`frontend/src/asset-center/AssetsWorkspace.tsx` 的 `ImageWorkshop` 仅从 `localStorage`（`shine-assets-recent-tasks`）读取最多 8 个任务 ID 并逐条调用 `GET /api/v1/asset-center/image-jobs/{task_id}`，后端缺少分页列表接口。
2. **布局拉长失衡**：`frontend/src/asset-center/assets.css` 第 94 行 `.asset-workshop-layout` 为 `grid-template-columns: minmax(0, 1.55fr) minmax(260px, .75fr)`。右侧栏较窄且垂直堆叠全部 8 张包含 `max-height: 260px` 预览图的结果卡，导致右侧框体不断拉长到底部，与左侧创作表单严重错位。

### 2.2 后端设计（`backend/shine/api_asset_center.py`）
新增分页列表接口（复用既有 `task_data(db, row)` 序列化器）：
- **路由**：`GET /api/v1/asset-center/image-jobs`
- **查询参数**：
  - `limit: int = Query(default=4, ge=1, le=20)`
  - `offset: int = Query(default=0, ge=0)`
- **查询逻辑**：
  - 查询 `LibraryRenderTask` 中 `kind == "image"` 且 `payload` 中未标记 `hidden_in_workshop == True` 的记录（SQLite 可用 `func.coalesce(func.json_extract(LibraryRenderTask.payload, "$.hidden_in_workshop"), 0) == 0`，并加索引或 Python/SQL 兜底兼容非 JSON1 情况）；
  - 排序：`order_by(LibraryRenderTask.created_at.desc(), LibraryRenderTask.id.desc())`；
  - 返回：`{"items": [task_data(db, r) for r in rows], "total": total, "limit": limit, "offset": offset, "has_more": offset + len(rows) < total}`。

### 2.3 前端设计（`frontend/src/asset-center/api.ts`, `AssetsWorkspace.tsx`, `assets.css`）
1. **API 封装（`frontend/src/asset-center/api.ts`）**：
   - 新增 `listLibraryImageTasks(limit = 4, offset = 0)`，返回 `{ items: LibraryTask[]; total: number; limit: number; offset: number; has_more: boolean }`。
2. **分页状态与智能轮询（`AssetsWorkspace.tsx::ImageWorkshop`）**：
   - 常量 `IMAGE_TASK_PAGE_SIZE = 4`，状态 `taskPage`（从 1 开始）、`taskTotal`、`tasks`、`tasksLoading`。
   - 初始化与翻页时调用 `listLibraryImageTasks(4, (taskPage - 1) * 4)`；提交新任务成功或恢复幂等请求后，自动回到第 1 页并重新拉取第 1 页（立即看到最新 4 条）。
   - 轮询仅针对当前页中存在未终态任务（`['QUEUED', 'WAITING_GPU', 'RUNNING', 'CANCEL_REQUESTED'].includes(t.status)`）时每 2.5s 刷新当前页；当前页全部终态时停止轮询，减少无效请求。
   - 右侧「任务记录」卡片底部（当 `taskTotal > 4` 时）渲染紧凑分页条：`上一页` | `第 {taskPage} / {totalPages} 页 · 共 {taskTotal} 条` | `下一页`（`aria-label="任务记录分页"`）。
3. **布局占比与防拉长（`frontend/src/asset-center/assets.css`）**：
   - 桌面端 `.asset-workshop-layout` 调整为 `grid-template-columns: minmax(0, 1.15fr) minmax(380px, 1fr); gap: 18px; align-items: start;`（左侧约 53%，右侧约 47%，在 `<= 1120px` 断点回退单列）。
   - `.asset-workshop-side` 设为 `position: sticky; top: 92px;`。
   - 右侧任务记录容器 `.asset-workshop-task-grid` 采用紧凑 **2×2 网格**（宽屏 `grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px;`；窄屏回退单列），单张候选图预览 `.asset-result-image` 调整为 `max-height: 168px`，按钮区紧凑排布，确保 4 条记录整体高度控制在单屏舒适区间内，不再拉长到底部。

---

## 3. 需求二：图片工坊右侧任务记录候选图片「删除」按钮

### 3.1 安全删除边界与数据一致性
遵循 `AGENTS.md` §3.2「成片/版本删除是墓碑，不改写历史；文件归属只看台账（`output_layout._referenced_paths`）」：

1. **后端路由**：`DELETE /api/v1/asset-center/image-jobs/{task_id}/candidate`
2. **唯一前置裁决 `_ensure_candidate_deletable(db, task)`**：
   - 任务不存在 → `404 LIBRARY_TASK_NOT_FOUND`。
   - 任务未处于可删状态（`status in {"QUEUED", "WAITING_GPU", "RUNNING", "CANCEL_REQUESTED", "UNKNOWN", "RECONCILE_REQUIRED"}`）→ `409 LIBRARY_TASK_ACTIVE_OR_UNKNOWN`（提示先取消或完成对账）。
   - 收集任务关联的全部产出版本 ID：`[task.result_version_id]` + `character_sheet` / `scene_sheet` 多视图产物版本 ID（若存在）。
   - 对每个产出 `LibraryVersion` 执行引用与状态核验：
     - `version.status == "PROMOTED"` → 拒绝 `409 CANDIDATE_ALREADY_PROMOTED`（已正式入库，请前往全局素材库归档）。
     - 所属 `LibraryAsset.current_version_id == version.id` → 拒绝 `409 CANDIDATE_IS_CURRENT_VERSION`。
     - 存在 `LibraryProjectLink.library_version_id == version.id` → 拒绝 `409 CANDIDATE_ASSIGNED_TO_PROJECT`。
     - 存在 `LibrarySourceReference.source_version_id == version.id` 或子版本 `LibraryVersion.parent_version_id == version.id` → 拒绝 `409 CANDIDATE_HAS_DERIVATIVES`。
3. **原子执行动作**：
   - 将上述未晋升候选 `LibraryVersion.status` 置为 `"DELETED"`（保留行记录与 `sha256`/provenance 审计轨迹，不违反 `RESTRICT` 外键）。
   - 将 `LibraryRenderTask.payload` 更新为 `{**(task.payload or {}), "hidden_in_workshop": True, "candidate_deleted_at": utcnow().isoformat()}`，`state_version += 1`。
   - 若关联的 `LibraryAsset` 下已无任何 `status != "DELETED"` 的版本，将该孤立 `LibraryAsset.status` 置为 `"ARCHIVED"`，避免全局素材库残留空壳条目。
   - 写入审计事件：`add_audit(db, "local-user", "LIBRARY_CANDIDATE_DELETED", "library_render_task", task.id, {"version_ids": [...]})`。
   - 事务提交后，在 `output_layout._referenced_paths(db)`（已排除 `LibraryVersion.status == "DELETED"`）核对原候选 `storage_path` 不再被任何其他表引用时，安全 `unlink` 磁盘文件释放本机空间（失败只记日志不回滚墓碑）。
4. **配套台账修正（`backend/shine/media/output_layout.py` & `backend/shine/asset_center/service.py`）**：
   - `output_layout.py::_collect_targets` 与 `_referenced_paths` 过滤 `LibraryVersion.status != "DELETED"`，杜绝输出目录迁移时因读取已删候选文件报错。
   - `asset_center/service.py::asset_data` 列表/详情默认过滤 `status != "DELETED"` 的版本，保持全局素材库视图干净。
5. **前端交互（`AssetsWorkspace.tsx::TaskRow` & `api.ts`）**：
   - 新增 `deleteLibraryTaskCandidate(taskId: string)`。
   - 在 `TaskRow` 的 `.asset-result-actions` 中，对**未晋升**候选图（`result.status !== 'PROMOTED'`）增加「删除」按钮（`Trash2` 图标 + `删除` 文案，危险态样式 `.btn-danger-subtle`）。
   - 点击后经确认（`window.confirm('确认删除该候选图片并清理未引用的候选文件？已正式入库的素材不受影响。')`）调用接口；成功后刷新当前页，若当前页记录数归零且 `taskPage > 1` 则自动退回 `taskPage - 1`。

---

## 4. 需求三：四阶与七阶「素材生成前提示词深度重解析与写入」专用环节

### 4.1 现状根因分析（为什么会出现男生成女、年代错误、道具不精准）
1. **七阶流水线（`director7`）**：
   - `materialprep/brief.py::_entity_dossier()` 仅读取 `catalog`、`story_bible`、`story_outline` 以及极简的 `related_scenes`（仅含 `scene_key`/`summary`/`locked_facts`），**完全没有读取 `FourStageSceneScript`（正文场次剧本中的服饰、外貌、动作、道具交互描写）与 `Shot`/`ShotSpec`（分镜书中的逐镜画面描写）**。
   - `ensure_brief()` 是在点击「开始生成」后**在后台 Worker 渲染前隐式执行**的，用户在生图前既看不到、也无法审查或修正英文提示词。
   - `crew_prompts.py::material_image_brief_prompt()` 缺少显式性别断言、历史朝代服装防现代化以及道具几何/材质/结构精确约束。
2. **四阶流水线（`manual4`）**：
   - `manual4/materials/prompt_compiler.py::_extract_doc_context()` 仅靠 5 个固定中文标题关键字截取 1200 字，加上最多 8 行实体匹配与 4 条截断的 `M4Shot.summary[:240]`，**完全忽略了已导入或编写的 `M4ManualPromptRevision`（分镜 H3 提示词）以及源文档中的完整时代/角色上下文段落**。
   - 编译过程隐式绑定在点击「生成」的瞬间，没有独立的「解析后 → 生图前」写入与人工审核步骤，且结果未持久化在 `M4MaterialRequirement` 上，卡片上的提示词输入框默认为空。

### 4.2 统一架构设计：共享纯域重解析内核 + 双线前置写入闭环

```text
[素材需求解析完成]
       │
       ▼
┌──────────────────────────────────────────────────────────────────────┐
│ 新增专用环节：生图前提示词深度重解析与写入（Compile & Write-Back）     │
│                                                                      │
│  1. 全上下文证据收集（按业务线各自读库，互不越界）                      │
│     • 七阶：StoryBible + Outline + Catalog + FourStageSceneScript     │
│             + 关联 Shot/ShotSpec 画面/服饰/道具/对白摘录              │
│     • 四阶：M4SourceDocument 全局/上下文段落 + M4Shot 完整分镜字段    │
│             + M4ManualPromptRevision（已录入/导入的 H3 分镜提示词）    │
│                                                                      │
│  2. 唯一共享核心：shine/foundation/material_prompt_reparser.py        │
│     • 严格 JSON 契约（appearance_en / subject_mode / gender_age_lock  │
│       / era_costume_lock / prop_structure_lock / must_keep_en         │
│       / avoid_en / evidence_citations / audit_warnings）              │
│     • 确定性反漂移校验（零 CJK、显式男女断言、防“女真”误判、朝代服饰  │
│       防现代化、单人/群像校验、道具无手/单态/结构轴向校验）           │
│                                                                      │
│  3. 经既有唯一模板层合成最终英文工作流提示词并持久化落盘               │
│     • 七阶 → AssetRequirement.payload["compiled_brief"] + brief_basis │
│     • 四阶 → M4MaterialRequirement.compiled_prompt_json               │
│                                                                      │
│  4. 前端逐卡展示解析锚点（性别/年代/单群像/道具）+ 完整提示词预览编辑  │
└──────────────────────────────────────────────────────────────────────┘
       │  （用户审阅通过 / 微调锁定）
       ▼
[素材制作：ComfyUI Qwen 2.1 / MOSS+Krea2 直接读取已写入提示词生图]
```

### 4.3 共享纯域模块设计：`backend/shine/foundation/material_prompt_reparser.py`
严格遵循 `foundation/` 纯域边界（**不导入** `director7` 或 `manual4` 的 ORM 模型）：

1. **输入数据结构 `MaterialPromptEvidenceBundle`（Pydantic `BaseModel`）**：
   - `family: Literal["character", "scene", "prop"]`
   - `entity_name: str`、`variant_name: str = ""`、`carrier: str = "object"`
   - `requirement_description: str`、`user_note: str = ""`
   - `project_title: str`、`project_language: str`、`film_type: str = ""`
   - `global_world_and_era: str`（世界观、朝代/年代、地域、美术基调）
   - `director_style_summary: str`
   - `script_excerpts: list[str]`（关联场次剧本正文摘录，预算受控，按字符上限裁剪保留首尾高密度信息）
   - `storyboard_shot_excerpts: list[str]`（关联分镜画面描述、动作、服饰/道具细节）
   - `h3_prompt_excerpts: list[str]`（四阶 `M4ManualPromptRevision` 或七阶已编译分镜视觉词摘录）
   - `suggested_subject_mode: Literal["single", "group"] | None`

2. **输出契约 `ReparsedMaterialPrompt`（Pydantic `BaseModel`）**：
   - `appearance_en: str`（100% 英文视觉散文，禁止 CJK 与画质口号）
   - `subject_mode: Literal["single", "group"]`（人物类显式判定，场景/道具固定 `single`）
   - `gender_and_age_lock: str`（如 `"male, ~42 years old, Jurchen prince-general"` 或 `"N/A (scene)"`）
   - `era_and_costume_lock: str`（如 `"12th-century Song-Jin historical period, lamellar iron armor over dark wool tunic"`）
   - `prop_structure_lock: str`（道具专属：几何形态、材质、尺寸比例、单一物理态；非道具为 `"N/A"`）
   - `must_keep_en: list[str]`（不可变更的视觉硬锚点列表，纯英文）
   - `avoid_en: list[str]`（针对性负面词列表，如历史剧自动注入 `modern clothing, suit, jeans, wristwatch`；男性角色自动注入 `female, woman, feminine makeup`）
   - `evidence_citations: list[str]`（简短中文摘要，说明从哪场/哪镜提取了性别、年代、服饰或道具依据，供前端审阅展示）

3. **确定性反漂移校验器 `validate_reparsed_prompt(bundle, parsed)`**：
   - **纯英文强校验**：`appearance_en`、`must_keep_en`、`avoid_en` 含任意 CJK 字符即触发 1 次定向纠偏重试，仍失败则返回明确错误码，绝不静默塞入中文生图。
   - **性别一致性校验（仅 `character`）**：扫描证据包中的强性别信号（如 `男/男子/将军/皇帝/皇子/书生/汉子/骑兵/女真将领` vs `女/女子/皇后/公主/少女/妇人`，显式排除 `女真` 中的 `女` 字误触发），核对 `appearance_en` 是否包含对应英文性别词（`male`/`man`/`men` vs `female`/`woman`/`women`）；若缺失或冲突，触发定向纠偏并在 `avoid_en` 自动补齐反向性别词。
   - **年代防穿帮校验**：若 `global_world_and_era` 或剧本摘录命中历史/古装/民国/中世纪等时代特征，校验 `era_and_costume_lock` 非空且自动向 `avoid_en` 补齐 `modern clothing, contemporary fashion, modern wristwatch`。
   - **道具边界校验（仅 `prop`）**：确保 `appearance_en` 不含持握动作（`holding`, `in hand`, `worn by`），非 `paper`/`screen` 载体确保无多余文字描写。
   - **单人 vs 群像校验**：结合 `detect_character_subject_mode` 与证据包复核，避免军队/骑兵被压成单人肖像。

### 4.4 七阶流水线（`director7`）接入设计
1. **丰富上下文采集（`backend/shine/materialprep/brief.py`）**：
   - 新增 `_collect_script_and_shot_evidence(db, project_id, requirement_payload, document_id, scenes)`：
     - 从 `AgentArtifact(kind="FourStageSceneScript", stale=False)` 读取关联 `section_id`/`scene_key` 的剧本正文（人物外貌/服饰、场景描写、道具动作、对白上下文）；
     - 从 `Shot` 表读取绑定或提及该实体的分镜（`description`、`spec_json` 中的 `visual_description`/`action`/`costume`/`props`），按预算截取最多 6 条高相关分镜。
   - 将上述证据与既有 `story_bible` / `story_outline` / `catalog` 组装为 `MaterialPromptEvidenceBundle`，调用 `material_prompt_reparser` 生成 `ReparsedMaterialPrompt` 并映射回 `MaterialImageBrief`（附带 `reparser_meta`: `gender_and_age_lock`, `era_and_costume_lock`, `prop_structure_lock`, `subject_mode`, `evidence_citations`, `compiled_at`, `compiler_model`）。
2. **专用前置接口（`backend/shine/api_material.py`）**：
   - `POST /api/v1/projects/{project_id}/material-preparation/compile-prompts`
   - 请求体：`{"requirement_ids": list[str] | None, "force_overwrite_manual": bool = False}`
   - 行为：
     - 复用既有 `producer` 角色路由与远端文本授权校验（`text_consent.allowed`），逐条串行调用 `pace_provider_call()`；
     - 跳过已有 `manual_prompt` 的需求（除非 `force_overwrite_manual=True`）；
     - 将编译结果写入 `AssetRequirement.payload["compiled_brief"]`、`payload["compiled_brief_basis"]` 与 `payload["reparser_meta"]`，并同步刷新 `PreProductionPlan.payload` 中对应需求的摘要状态；
     - 返回每条需求的解析结果、状态与合成后的英文工作流提示词预览。
3. **单一提示词读口与零重复调用**：
   - `backend/shine/api_streamline.py::_composed_requirement_prompt()`：优先读取 `requirement.payload["compiled_brief"]`（其次回退最新 `MaterialItem.payload["brief"]`），让「查看出图提示词」在**点击生图前**即可完整预览与编辑。
   - `backend/shine/materialprep/brief.py::ensure_brief()`：Worker 执行时若 `requirement.payload["compiled_brief"]` 存在且 `compiled_brief_basis == current_brief_basis`，直接复用该 brief 进入 ComfyUI，**不重复调用 LLM**。
   - `image_prompts.compose()`：透传 `reparser_meta["subject_mode"]`，让七阶同样支持群像与单人构图自动切换。
4. **前端界面（`frontend/src/components/MaterialPreparationPanel.tsx` & `api.ts`）**：
   - 在需求清单操作栏（确认清单后、开始批量生成前）新增显著主/次按钮：**「深度解析并写入生图提示词」**（支持全量或仅勾选需求），显示进度与已解析计数（如 `已深度解析 8/10 项`）。
   - 每张需求卡增加轻量标签展示解析态（`待解析` / `已深度解析` / `已手动锁定`）与一行锁定摘要（例如：`男性·约42岁 · 宋金铁甲 · 单人`），点击「查看/编辑出图提示词」即可直接在 `MaterialPromptModal` 审阅完整英文工作流提示词与证据来源，必要时手动微调锁定。

### 4.5 四阶流水线（`manual4`）接入设计（严守独立库隔离）
1. **持久化模型与增量迁移（`manual4/storage/models.py`, `manual4/storage/migrations.py`）**：
   - `M4MaterialRequirement` 新增列：`compiled_prompt_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)`（通过 `_INCREMENTAL_COLUMNS` 增量迁移自动 `ALTER TABLE`，不触碰 `shine.db`）。
   - 存储结构：`{"appearance_en", "avoid_en", "subject_mode", "gender_and_age_lock", "era_and_costume_lock", "prop_structure_lock", "evidence_citations", "composed_prompt", "composed_negative_prompt", "compiler_mode", "compiler_model", "user_edited", "compiled_at", "source_fingerprint"}`。
2. **全上下文证据升级（`backend/shine/manual4/materials/prompt_compiler.py`）**：
   - `_extract_doc_context` 升级为 `build_m4_evidence_bundle(m4_db, project, req)`：
     - 读取 `M4SourceDocument`：提取全局设定块（兼容任意 Markdown 标题/前言）+ 围绕实体名出现的上下文窗口段落（前后各 2 行，最多 2400 字）；
     - 读取关联 `M4Shot`：提取完整 `summary`、`raw_text` 与 `storyboard_payload` 中的场景/人物/服饰/道具字段（最多 8 镜）；
     - 读取关联 `M4ManualPromptRevision`（最新草稿或冻结版本）：提取已编写/导入的 H3 分镜提示词正文（最多 6 镜），直接获取分镜级的精准外貌、时代与道具描述。
   - 委托 `foundation/material_prompt_reparser.py` 执行 LLM 深度重解析与反漂移校验，再经 `compose_material_image_prompt` 生成最终写入生图工作流的 `composed_prompt` / `composed_negative_prompt`。
3. **专用前置接口（`backend/shine/manual4/api/materials_routes.py` & `materials/service.py`）**：
   - `POST /api/v1/manual4/projects/{project_id}/materials/compile-prompts`
     - 请求体：`{"requirement_ids": list[str] | None, "llm_profile_id": str | None, "remote_consent": bool = False, "overwrite_edited": bool = False}`
     - 行为：逐条深度解析并写入 `M4MaterialRequirement.compiled_prompt_json`，返回最新 `state` 与逐条解析报告（含警告信息）。
   - `PUT /api/v1/manual4/projects/{project_id}/materials/{req_id}/compiled-prompt`
     - 请求体：`{"appearance_en": str, "avoid_en": list[str] | None, "subject_mode": Literal["single", "group"] | None}`
     - 行为：允许用户在生图前审阅修改英文外观描述，服务端实时经 `compose_material_image_prompt` 重算完整工作流提示词并落盘（标记 `user_edited=True`）。
   - **生图读取唯一事实**：`select_or_generate_material()` 与 `batch_operate_m4_requirements()` 生成图片时：
     - 若用户本次未临时输入新的自定义提示词，且 `req.compiled_prompt_json` 已存在有效 `appearance_en`，**直接使用已写入的 `compiled_prompt_json`** 进入 `compose_material_image_prompt` → ComfyUI（不再重复盲调 LLM）；
     - 若尚未前置解析或用户显式输入了新的临时指令，则回退走同一 `compile_m4_material_visual_prompt` 并写回 `compiled_prompt_json`。
4. **前端界面（`frontend/src/manual4/pages/MaterialsStagePage.tsx` & `manual4/api/client.ts`）**：
   - 在阶段 ② 顶部「步骤 1 · LLM 视觉提示词编译」区域新增显式操作按钮：**「一键深度解析并写入生图提示词」**（支持全量解析未解析项或重解析全部），展示已解析进度。
   - 每张图片类需求卡展示解析状态徽标（`待解析` / `已深度解析` / `已手动微调`）+ 关键锁信息条（性别/年代服饰/道具结构/单群像）+ 展开后可直接查看与编辑实际写入生图工作流的提示词，并支持单卡「重新深度解析」与「保存提示词」。

---

## 5. 影响模块与代码量估算

| 模块 / 文件 | 变更类型 | 预估净增减行数 |
|---|---|---|
| `backend/shine/api_asset_center.py` | 新增分页列表接口、安全删除候选接口与引用裁决 | +165 |
| `backend/shine/asset_center/service.py` | 过滤 `DELETED` 墓碑版本 | +15 |
| `backend/shine/media/output_layout.py` | `_collect_targets` / `_referenced_paths` 跳过 `DELETED` 墓碑版本 | +12 |
| `backend/shine/foundation/material_prompt_reparser.py` | **新建**：四阶/七阶共享纯域提示词深度重解析内核与反漂移校验器 | +310 |
| `backend/shine/materialprep/brief.py` + `image_prompts.py` + `api_material.py` + `api_streamline.py` | 七阶剧本/分镜证据采集、前置批量重解析接口、预编译 brief 复用与预览 | +220 |
| `backend/shine/manual4/storage/models.py` + `migrations.py` | 四阶 `M4MaterialRequirement.compiled_prompt_json` 列与增量迁移 | +25 |
| `backend/shine/manual4/materials/prompt_compiler.py` + `service.py` + `api/materials_routes.py` | 四阶全上下文证据采集、前置重解析/微调接口、生图直读已写入提示词 | +240 |
| `frontend/src/asset-center/api.ts` + `AssetsWorkspace.tsx` + `assets.css` | 图片工坊分页（4 条/页）、2×2 紧凑布局与占比优化、候选图删除按钮 | +175 |
| `frontend/src/api.ts` + `components/MaterialPreparationPanel.tsx` + `ShotEditors.tsx` | 七阶生图前深度解析入口、解析态徽标与锚点摘要 | +115 |
| `frontend/src/manual4/api/client.ts` + `pages/MaterialsStagePage.tsx` + `styles/manual4.css` | 四阶生图前深度解析入口、单卡锚点摘要与工作流提示词编辑保存 | +150 |
| 后端定向单测 + 前端 Vitest 单测 | 新增覆盖分页、安全删除、反漂移校验与双线前置重解析闭环测试 | +420 |
| **合计** | — | **约 +1,847 净行（业务代码 ~1,427 行 + 测试 ~420 行）** |

---

## 6. 分阶段执行与验证计划（离线回归 vs 本地 GPU 真机验收）

| 阶段 | 内容 | 门禁 / 验收标准 | 预估耗时（Antigravity） |
|---|---|---|---|
| **Phase 1：图片工坊分页与候选删除** | 后端分页与删除 API、`output_layout` 兼容、前端 4 条分页 + 2×2 占比布局 + 删除按钮 + 单测 | 后端资产中心定向测试全绿、`assetsWorkspace.test.tsx` 全绿 | 15–20 分钟 |
| **Phase 2：共享重解析内核 + 七阶/四阶接入** | 新建 `foundation/material_prompt_reparser.py`、双线全上下文证据采集、前置写入 API 与前端审阅流 + 单测 | 覆盖「女真男性将领」「古装年代防现代化」「复杂道具结构」「已手动冻结不被覆盖」定向测试全绿 | 30–40 分钟 |
| **Phase 3：全量离线回归与代码卫生** | 后端 8 分片全量回归（`run_backend_shards.ps1`）、`ruff check`、Copilot 契约 `--check`、Alembic 校验、前端 `tsc`/`vitest`/`build` | 8 分片 0 FAILED/ERROR、前端全绿构建成功 | 15–20 分钟 |
| **Phase 4：本地隔离栈 + RTX 5080 真机验收** | 起隔离栈验证：① 图片工坊生成 5+ 图翻页与删除后磁盘清理；② 四阶/七阶用含历史男性角色与道具的真实剧本跑「深度重解析 → 审阅英文词 → ComfyUI 生图」，核验无性别/年代/道具漂移；竣工清理并交还日常入口 | 验收报告 `.md` 入 `docs/`，测试根清理至 ≤ 2 GiB，原日常入口复验通过 | 20–30 分钟（视本机 LLM + ComfyUI 出图速度） |
