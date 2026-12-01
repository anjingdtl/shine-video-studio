# Shine Manual4 整份提示词批量导入与智能切段技术规格书

> 日期：2026-11-30  
> 适用分支：`main`（原地开发，不新建 worktree）  
> 适用范围：仅限四阶段独立生产线（`backend/shine/manual4/`、`frontend/src/manual4/` 及对应单测），**对七阶（`director7`）零侵入**

---

## 1. 背景与目标

当前四阶生产线（`manual4`）在 **③ 排片与生产** 阶段，用户需要逐镜复制、粘贴 H3 提示词到每个镜头的文本框，在多镜集数下重复操作耗时。

本方案在 ③ 阶段新增 **「整份提示词导入」** 能力，支持用户一次性粘贴整份提示词文本或上传文件（`.txt` / `.md` / `.docx` / `.pdf` / `.json`），通过 **确定性规则切段 + 可选 LLM 辅助切段** 自动拆分各镜提示词、识别每镜标注秒数，并与当前已冻结分镜逐镜匹配预览，确认后一键写入各镜提示词草稿。

### 核心业务裁决（用户拍板）

1. **每镜时长以用户在外部分镜（① 人工分镜阶段）的设置为唯一准绳**：③ 阶段只读锁定 `M4Shot.target_seconds`，批量导入**绝不反向修改**镜头时长、分集总时长或分镜台账。
2. **±2 秒偏差裁决规则**：
   - 当识别出的提示词标注时长 `parsed_seconds` 与镜头预订时长 `planned_seconds` 偏差 **超过 ±2.0 秒**（即 `abs(parsed_seconds - planned_seconds) > 2.0`）时，明确判定为 **`M4_PROMPT_DURATION_MISMATCH`**，提示用户「设置与提示词不符」，要求用户回 ① 阶段手动调整分镜时长，或在导入预览/草稿框中手动修改提示词后再导入/冻结。
   - 当 `abs(parsed_seconds - planned_seconds) <= 2.0` 时，视为在容差范围内，允许正常写入草稿（若存在非零偏差，展示温和轻提示，不阻断）。
   - 当提示词未标明秒数（`parsed_seconds is None`）时，禁止 LLM 猜测或补造秒数，直接沿用预订时长。

---

## 2. `AGENTS.md` 三原则与隔离守护审计

| 原则 / 红线 | 本方案落实方式 | 严禁出现的反模式 |
|---|---|---|
| **一套事实** | 镜头时长唯一事实在 `M4Shot.target_seconds`（由 ① 阶段 `confirm_storyboard_plan` 写入）；提示词唯一事实在 `M4ManualPromptRevision`。导入预览仅做无状态解析，不新增数据库表或影子状态字段。 | 在 ③ 阶段新增第二套时长字段、反向改写 `M4Shot.target_seconds` 或新增持久化“导入任务表”。 |
| **一个裁决** | 时长偏差裁决收束到单一纯函数 `evaluate_prompt_duration_mismatch(parsed_seconds, planned_seconds, tolerance_s=2.0)`；H3 提示词语法与 `[cut]` 时码告警继续复用 `review_h3_prompt`；Ref2VA 冻结门禁继续复用 `freeze_prompt`。 | 前端另写一套 `Math.abs(...) > 2` 判定、或绕过 `review_h3_prompt` 自行做语法检查。 |
| **一个执行者** | 批量填入草稿只通过单一编排函数 `apply_bulk_prompt_import`，内部逐镜委派给既有唯一草稿写入口 `save_prompt_draft`；批量冻结继续走既有 `batch_freeze_prompts`；修改时长只走 ① 阶段既有 `save_storyboard_draft` + `confirm_storyboard_plan`。 | 另写直接构造 `M4ManualPromptRevision` 行的平行写入逻辑，或在 ③ 阶段新增修改时长的快捷入口。 |
| **七阶零侵入** | 仅改动 `backend/shine/manual4/`、`frontend/src/manual4/` 及各自单测。复用 `shine.manual4.storyboard.parser.parse_m4_document`、`shine.platform_projects.resolve_platform_llm_connection`、`shine.platform_projects.chat_completions_url` 与 `shine.manual4.comfy.client.is_loopback_url`。 | 导入 `shine.agents`、`shine.director`、`shine.h3` 等 `MANUAL4_BASELINE_AND_ISOLATION_GUARD.md` 禁止模块。 |
| **原文保真与外调安全** | LLM 只输出结构化切段与显式秒数，服务端做原文子串保真核验，禁止改写用户提示词；调用远端 LLM 必须强制校验 `remote_consent=True`，环回调用禁用宿主代理。 | 允许 LLM 润色/改写/扩写提示词，或未经授权发送文本到远端模型。 |

---

## 3. 详细技术设计

### 3.1 后端新增模块：`backend/shine/manual4/prompts/bulk_import.py`

#### 3.1.1 常量与唯一裁决函数

```python
M4_PROMPT_DURATION_TOLERANCE_S = 2.0
```

- `evaluate_prompt_duration_mismatch(parsed_seconds: float | None, planned_seconds: float, *, tolerance_s: float = M4_PROMPT_DURATION_TOLERANCE_S) -> dict[str, Any]`
  - 返回字段：
    - `status`: `"unlabeled"` | `"exact"` | `"within_tolerance"` | `"mismatch"`
    - `delta_seconds`: `float | None`（`round(parsed_seconds - planned_seconds, 2)`）
    - `blocking`: `bool`（仅当 `status == "mismatch"` 时为 `True`）
    - `code`: `str | None`（`status == "mismatch"` 时为 `"M4_PROMPT_DURATION_MISMATCH"`）
    - `message`: `str`（可读中文说明，如 `"提示词标注 10s 与预订时长 6s 不符（偏差 +4.0s，超过 ±2s），请回 ① 人工分镜调整该镜时长，或手动修改本镜提示词。"`）
  - 边界定义：
    - `parsed_seconds is None` → `status="unlabeled"`, `blocking=False`
    - `abs(parsed_seconds - planned_seconds) <= 1e-6` → `status="exact"`, `blocking=False`
    - `abs(parsed_seconds - planned_seconds) <= tolerance_s + 1e-6` → `status="within_tolerance"`, `blocking=False`
    - `abs(parsed_seconds - planned_seconds) > tolerance_s + 1e-6` → `status="mismatch"`, `blocking=True`

#### 3.1.2 文本解析与切段管线

入口函数：`parse_bulk_prompts_for_project(...)`

1. **文档解码**：直接复用 `parse_m4_document(filename, content)`（来自 `shine.manual4.storyboard.parser`），统一支持纯文本粘贴、`.txt`、`.md`、`.json`、`.docx`、含文本 `.pdf`（扫描件继续返回 `M4_SCANNED_PDF_OCR_UNSUPPORTED`）。
2. **目标镜头范围加载**：
   - 仅从最新 `CONFIRMED` 分镜版本加载 `M4EpisodePlan` 与 `M4Shot`（按 `episode_no, shot_no` 排序）。
   - 支持可选 `episode_id` 过滤（当用户只导入某一集的整份提示词时，仅在该集镜头内匹配）。
   - 若无已确认分镜，抛出 `409 M4_STORYBOARD_NOT_CONFIRMED`。
3. **规则优先切段（Deterministic Splitter）**：
   - 识别常见镜号标题行：
     - `ep01-s01` / `EP1-S01`
     - `第1镜` / `第 01 镜` / `镜头1` / `镜头 1` / `镜1`
     - `Shot 1` / `SHOT 01` / `S01` / `S1`
     - Markdown 标题前缀（`#` / `##` / `###` / `**...**` / `- `）
   - 识别显式秒数（仅提取显式标注，不猜测）：
     - 标题行或段首括号/字段：`(8s)`、`（8秒）`、`[8s]`、`时长：8s`、`时长: 8秒`、`duration: 8s`、`8s` / `8秒`（限定在头部元数据区，不误抓正文动作描述中的局部时间词）。
   - 清理每镜提示词正文：剥离最外层镜号标题头（保留正文完整 H3 提示词，包括 `<Subject 1>`、`<d>...</d>`、`[cut]` 等所有原文标签）。
4. **可选 LLM 辅助切段（LLM-Assisted Fallback / Opt-in）**：
   - 触发条件：`use_llm=True` 且（规则未切出有效段落，或用户勾选 `force_llm=True`）。
   - 连接与安全复用：完全复用 `storyboard_routes.py` 同款逻辑（`resolve_platform_llm_connection` + `is_loopback_url` + 非环回强制 `remote_consent=True`，否则返回 `409 M4_REMOTE_LLM_CONSENT_REQUIRED`；环回请求 `httpx` 使用 `trust_env=False`）。
   - **长文本分段**：若原文超过 `MAX_CHUNK_CHARS`（4000 字符），复用 `chunk_storyboard_text` 逐块提取并按序合并，绝不静默截断。
   - **Prompt 约束与原文保真**：
     - System Prompt 明确要求返回严格 JSON：
       ```json
       {
         "segments": [
           {
             "shot_code_hint": "ep01-s01 或 null",
             "episode_no": 1,
             "shot_no": 1,
             "parsed_seconds": 6.0,
             "prompt_text": "逐字保留的该镜完整提示词正文，禁止改写、翻译、删减或润色"
           }
         ]
       }
       ```
     - 明确指示：若某镜未显式写秒数，`"parsed_seconds"` 必须为 `null`，**严禁估算或编造秒数**。
     - **服务端保真核验**：对每段返回 `verbatim_verified: bool`（检查归一化空白后是否能在原文中定位或高度对齐）；若出现改写风险，标出 warning 提示用户核对。
   - 支持测试注入 `mock_responder`（与 `storyboard/service.py` 的 `request.app.state.m4_llm_responder` 一致），保障 100% 离线可测。
5. **镜头匹配与预览结果装配**：
   - 匹配优先级：
     1. 精确 `shot_code`（不区分大小写，如 `ep01-s01`）
     2. `(episode_no, shot_no)` 匹配（当仅选单集时按该集 `shot_no` 匹配）
     3. 若切段无明确编号但段数有效，按顺序位置匹配，并在该行标记 `match_mode="positional"` 提醒用户核对。
   - 每一条匹配项返回完整结构：
     - `segment_index`: `int`
     - `matched_shot_id`: `str | None`
     - `matched_shot_code`: `str | None`
     - `match_mode`: `"shot_code"` | `"shot_no"` | `"positional"` | `"unmatched"`
     - `planned_seconds`: `float | None`（来自 `M4Shot.target_seconds`）
     - `parsed_seconds`: `float | None`
     - `duration_check`: `evaluate_prompt_duration_mismatch(...)` 结果
     - `prompt_text`: `str`（已剥离外层镜号头、保留原文）
     - `existing_prompt_status`: `str | None`（`"DRAFT"` | `"FROZEN"` | `"INVALIDATED"` | `None`）
     - `will_overwrite_existing`: `bool`
     - `verbatim_verified`: `bool`
     - `h3_warnings`: 预检 `review_h3_prompt(...)` 结果（基于 `planned_seconds` 与该镜 `reference_manifest`）
   - 顶层汇总 `summary`：
     - `extractor`: `"deterministic"` | `"llm_assisted"`
     - `total_segments`: `int`
     - `matched_count`: `int`
     - `unmatched_count`: `int`
     - `mismatch_count`: `int`（超 ±2s 偏差的镜数）
     - `missing_shot_codes`: `list[str]`（目标范围内未被覆盖的镜头）

### 3.2 后端服务层扩展：`backend/shine/manual4/prompts/service.py`

新增单一批量落库执行者 `apply_bulk_prompt_import(...)`：

- **输入**：`items: list[dict[str, Any]]`，每项含 `shot_id`、`prompt_text`、可选 `parsed_seconds: float | None`（用于服务端二次复核 ±2s 裁决，绝不轻信前端）。
- **严格服务端守门（一个裁决）**：
  1. 对每项重新查询 `M4Shot` 并调用 `evaluate_prompt_duration_mismatch(parsed_seconds, shot.target_seconds)`。
  2. 若 `duration_check["blocking"]` 为 `True`（即超 ±2s），**拒绝写入该镜**，记录到 `blocked` 列表（`code="M4_PROMPT_DURATION_MISMATCH"`，附带提示文案与 `parsed_seconds` / `planned_seconds` / `delta_seconds`），**不静默忽略，也不改写 `shot.target_seconds`**。
  3. 若 `prompt_text.strip()` 为空，记入 `skipped`（`code="M4_PROMPT_EMPTY"`）。
  4. 合法项在嵌套事务（`with m4_db.begin_nested():`）内直接调用既有唯一写入口 `save_prompt_draft(m4_db, project, shot_id, actor=actor, prompt_text=prompt_text)`。
- **审计事件**：写入一条 `M4AuditEvent`（`stage="production"`, `event_type="M4_PROMPT_BULK_IMPORTED"`），记录 `requested` / `applied` / `blocked` / `skipped` 数量与 `extractor` 来源。
- **返回值**：`{"applied_shot_ids": [...], "blocked": [...], "skipped": [...], "errors": [...]}`，路由层统一附带最新 `state = get_production_state(...)`。

### 3.3 后端 HTTP 接口：`backend/shine/manual4/api/production_routes.py`

在现有 `/api/v1/manual4` 路由下新增两个端点（均受现有 `M4Operator` CSRF 守卫与 `_project` 选线守卫保护）：

1. **`POST /api/v1/manual4/projects/{project_id}/prompts/bulk-parse`**（只解析，不写库）
   - 表单入参（与 `/storyboard/import` 保持风格一致）：
     - `file: UploadFile | None = File(default=None)`
     - `text: str | None = Form(default=None)`
     - `filename: str | None = Form(default=None)`
     - `episode_id: str | None = Form(default=None)`
     - `use_llm: bool = Form(default=False)`
     - `force_llm: bool = Form(default=False)`
     - `llm_profile_id: str | None = Form(default=None)`
     - `remote_consent: bool = Form(default=False)`
   - 返回：解析预览载荷（`segments`、`summary`、`source_filename`）。

2. **`POST /api/v1/manual4/projects/{project_id}/prompts/bulk-apply`**（事务落库草稿）
   - JSON 入参（`ConfigDict(extra="forbid")`）：
     ```json
     {
       "items": [
         {
           "shot_id": "...",
           "prompt_text": "...",
           "parsed_seconds": 6.0
         }
       ]
     }
     ```
   - 返回：`applied_shot_ids`、`blocked`、`skipped`、`errors`、`state`。

### 3.4 前端交互设计：`frontend/src/manual4/`

1. **`frontend/src/manual4/api/client.ts`**：
   - 新增类型：`M4BulkPromptDurationCheck`、`M4BulkPromptSegment`、`M4BulkPromptParseResult`、`M4BulkPromptApplyItem`、`M4BulkPromptApplyResult`。
   - 新增 API 封装：`parseM4BulkPrompts(...)` 与 `applyM4BulkPrompts(...)`。
   - 复用既有 `fetchM4LlmOptions(projectId)` 加载可选 LLM Profile。

2. **`frontend/src/manual4/pages/ScheduleProduceStagePage.tsx`**：
   - **入口按钮**：在顶部工具栏 `批量冻结已输入提示词` 左侧新增按钮 **「整份提示词导入」**。
   - **导入面板 / 弹窗（两步流）**：
     - **步骤 1（输入与解析）**：
       - 目标范围下拉框：默认「整部全部镜头」，也可指定某一分集。
       - 粘贴大文本框 + 上传文件按钮（`.txt/.md/.docx/.pdf/.json`）。
       - 「启用 LLM 辅助切段」勾选框 + LLM Profile 下拉框；当所选 Profile 非本地环回时显示「我同意将提示词文本发送至该远端模型进行切段识别」授权勾选框（与 ① 阶段一致）。
       - 点击 **「开始解析并预览」** 调用 `parseM4BulkPrompts`。
     - **步骤 2（逐镜核对与导入）**：
       - 顶部汇总条：显示解析方式（规则切段 / LLM 辅助）、成功匹配镜数、**时长超 ±2s 冲突镜数**、未匹配段数与未覆盖镜号。
       - 逐行预览卡片/表格：
         - 勾选框（仅匹配成功且未触发 ±2s 阻断的行默认勾选；**超 ±2s 冲突行默认禁选并标红**）。
         - 目标镜头下拉框（支持手动改绑到本范围内的任意镜头，尤其用于处理 `unmatched` 或 `positional` 段）。
         - 时长对比徽标：
           - 匹配 / 未标注：绿/灰标（如 `预订 6s · 提示词 6s` 或 `沿用预订 6s`）
           - ±2s 内轻偏差：黄标（如 `提示词 7s / 预订 6s（±2s内）`）
           - **超 ±2s 冲突**：红标 + 显式操作指引（`设置与提示词不符（+4.0s）：请回 ① 阶段调整该镜时长，或在右侧手动修改提示词`），并提供快捷按钮「标记已手动修改提示词」（清除原 `parsed_seconds` 标注并允许勾选填入）或跳转 ① 阶段入口。
         - 可编辑提示词文本框（用户可在预览里直接微调某镜提示词再一并填入）。
       - 底部按钮：**「确认填入已选镜头草稿（N 镜）」** → 调用 `applyM4BulkPrompts` → 更新页面 `draftTexts` 与 `state` → 展示简洁状态条（已填入 N 镜 / 阻断 M 镜），用户随后直接点原有的 **「批量冻结已输入提示词」** 即可。

---

## 4. 改动范围与工作量预估

| 模块 | 改动性质 | 预估净增行数 |
|---|---|---|
| `backend/shine/manual4/prompts/bulk_import.py` | 新增：规则切段、LLM 辅助切段、原文保真核验、`evaluate_prompt_duration_mismatch` 唯一裁决 | ~260 行 |
| `backend/shine/manual4/prompts/service.py` | 修改：新增 `apply_bulk_prompt_import`（服务端复核 ±2s 并委派 `save_prompt_draft`） | ~85 行 |
| `backend/shine/manual4/api/production_routes.py` | 修改：新增 `bulk-parse` 与 `bulk-apply` 两个路由与 Pydantic Schema | ~95 行 |
| `frontend/src/manual4/api/client.ts` | 修改：新增类型与两个 API 调用函数 | ~70 行 |
| `frontend/src/manual4/pages/ScheduleProduceStagePage.tsx` | 修改：新增「整份提示词导入」弹窗/抽屉、预览核对表与回填联动 | ~240 行 |
| `backend/tests/manual4/test_p4_bulk_prompt_import.py` | 新增：后端全场景单测（规则切段、mock LLM、±2s 边界、绝不改写 `target_seconds`、远端授权门禁） | ~220 行 |
| `frontend/src/test/manual4BulkPromptImport.test.tsx` | 新增：前端交互单测（粘贴解析、超 ±2s 标红阻断、批量填入草稿更新） | ~120 行 |

- **合计预估**：净增约 **1,000–1,100 行**（相比允许 ③ 阶段反写时长少了 ~150 行双向同步代码，状态更干净）。
- **七阶代码改动**：**0 行**。

---

## 5. 测试与验收计划

### 阶段 1：离线开发与自动回归（无需本地 GPU / ComfyUI）

1. **后端静态隔离与风格检查**：
   - `ruff check backend/shine/manual4 backend/tests/manual4`
   - `pytest backend/tests/manual4/test_isolation_static.py`（确认零违规导入七阶模块）
2. **后端核心单测**（`pytest backend/tests/manual4/test_p4_bulk_prompt_import.py backend/tests/manual4/test_p4_production.py`）：
   - 规则切段：覆盖 `ep01-s01` / `第1镜 (6s)` / `Shot 1 [8秒]` 等常见格式。
   - LLM 辅助切段（通过 `m4_llm_responder` mock）：覆盖非标自然段切分、长文本分块合并、未标秒数返回 `null`、`remote_consent=False` 拦截返回 `409 M4_REMOTE_LLM_CONSENT_REQUIRED`。
   - ±2s 唯一裁决边界：
     - `abs(delta) == 2.0` → `within_tolerance`，允许写入草稿。
     - `abs(delta) == 2.1` → `mismatch`，`blocking=True`，`bulk-apply` 拒绝写入并返回 `M4_PROMPT_DURATION_MISMATCH`。
   - 一套事实不变量断言：执行完 `bulk-parse` 和 `bulk-apply` 后，`M4Shot.target_seconds`、`M4Shot.revision`、`M4EpisodePlan.planned_total_seconds` 与 `M4StoryboardRevision.payload` **逐字节不变**。
   - 唯一执行者断言：`bulk-apply` 产出的 `M4ManualPromptRevision` 正确执行 `<d>` 规范化与 `review_h3_prompt` 警告，且随后可直接走既有 `batch-freeze` 冻结。
3. **前端构建与单测**：
   - `npx vitest run src/test/manual4BulkPromptImport.test.tsx src/test/manual4Routing.test.tsx`
   - `npm run build`（`tsc -b && vite build` 零错误）

### 阶段 2：本机联调验收（无需消耗 ComfyUI GPU 算力）

1. 在本地启动工作台，进入任意已确认 ① 分镜的 `manual4` 作品的 ③ 阶段。
2. 点击 **「整份提示词导入」**，分别用「规整标题格式（不勾 LLM）」和「非标纯文本格式（勾选常用 LLM Profile）」粘贴多镜提示词实测一次：
   - 确认切段准确、原文未被改写；
   - 故意将其中一镜秒数改差 3 秒以上，确认预览标红阻断且提示回 ① 阶段改时长或手改提示词；
   - 点击填入已选镜头草稿后，确认各镜框体自动回填，且直接点击 **「批量冻结已输入提示词」** 全部冻结通过。
