# Manual4 阶段①「提示词直导逆向解析分镜 + 自动预填阶段③草稿」技术规格书

- **文档日期**：2026-12-01
- **适用范围**：`manual4` 独立四阶流水线（`backend/shine/manual4/**`、`frontend/src/manual4/**` 及对应单测）
- **基线提交**：`main`（含 `22bf34a4` / `6156ddc6` / `d8084936`）
- **隔离声明**：严格遵循 `docs/MANUAL4_BASELINE_AND_ISOLATION_GUARD.md`，**对七阶主线代码 0 改动、0 跨界导入**。

---

## 1. 背景与目标

当前 `manual4` 的起点强制要求用户在 **① 人工分镜阶段** 导入一份“分镜书”，完成确认后再在 ② 配素材、在 ③ 再次导入或粘贴每镜 H3 提示词。
然而在大量真实创作场景中，用户手头**直接就是一整份写好的多镜 H3 提示词**，并没有单独的“分镜书”。强行要求先造一份分镜书再导一次提示词，不仅重复劳动，还容易造成两头镜数、时长与台词不一致。

本规格书在 **绝对不触碰、不改写、不润色用户输入提示词原文** 的前提下，为 ① 阶段新增 **「提示词直导（逆向解析分镜）」** 能力：

1. **一源直导**：用户在 ① 阶段直接粘贴或上传整份提示词（`.txt/.md/.json/.docx/.pdf`），系统先做保真切段，再只读逆向解析出分集、镜号、每镜时长、角色/场景/道具资产需求、台词对白与画面摘要，生成标准的 `M4StoryboardRevision(status="DRAFT")`。
2. **时间轴尾秒兜底与标黄提醒**：当单镜头部未写显式秒数、但提示词正文包含显式时间轴标记（如 `[0-4s] / [4-8s]`、`0:00-0:08`）时，自动取最大尾秒填入 `target_seconds`，并生成一条非阻断标黄提示（`M4_DURATION_INFERRED_FROM_TIMELINE`）请用户核对；若两者皆无，则严格留 `null` 并生成 `M4_MISSING_EXPLICIT_DURATION` 由用户手填，严禁 LLM 猜测秒数。
3. **确认即自动预填 ③ 阶段草稿**：用户在 ① 阶段点击「确认分镜计划」时，默认勾选 **「自动将解析出的原文提示词预填到 ③ 阶段草稿」**；后端在同一事务内逐镜委派给唯一执行者 `save_prompt_draft`，将一字不差的原文写入 `M4ManualPromptRevision(status="DRAFT")`（对重确认时 ③ 阶段已存在草稿或已冻结提示词的镜头，默认跳过不覆盖）。

---

## 2. `AGENTS.md` 三原则审计

| 原则 | 本方案落地方式 | 禁止事项 |
|---|---|---|
| **一套事实** | 分镜结构与时长仍以 `M4StoryboardRevision / M4EpisodePlan / M4Shot` 为唯一台账；提示词仍以 `M4ManualPromptRevision` 为唯一台账。草稿期的 `source_prompt_text` 仅保存在 `M4StoryboardRevision.payload` 快照中，**不新增数据库表、不改写表结构、不建影子提示词表**。 | 严禁新增平行表或绕过 `M4ManualPromptRevision` 读取草稿期原文用于拍摄。 |
| **一个裁决** | 1. 提示词文档切段、头部秒数剥离与原文保真核验由 `prompts/bulk_import.py` 的共享纯函数统一裁决，① 与 ③ 共用同一套切段口径。<br>2. 时长合法性（`4–max_shot_seconds`）仍由 `confirm_storyboard_plan` 统一裁决；① 阶段修改时长后与原提示词秒数的 ±2.0s 偏差提醒复用 `evaluate_prompt_duration_mismatch`。 | 严禁在 ① 阶段复制第二套正则切段器或第二套 ±2s 容差判断。 |
| **一个执行者** | 分镜草稿保存走 `save_storyboard_draft`；分镜锁定走 `confirm_storyboard_plan`；③ 阶段提示词草稿预填**唯一委派给 `save_prompt_draft`**（自动走 `<d>` 规范化与 `review_h3_prompt` 预检）；冻结仍走 `batch_freeze_prompts`。 | 严禁在 `confirm_storyboard_plan` 中直接手写 `db.add(M4ManualPromptRevision(...))` 绕过 `save_prompt_draft`。 |

---

## 3. 核心解析规则与数据结构

### 3.1 共享切段入口（`backend/shine/manual4/prompts/bulk_import.py`）

在 `prompts/bulk_import.py` 中抽离并导出统一文档切段函数，供 ① 阶段“提示词直导”与 ③ 阶段“批量导入”共同调用：

```python
def split_prompt_document(
    parsed: M4ParsedDocument,
    *,
    use_llm: bool = False,
    llm_connection: dict[str, Any] | None = None,
    mock_responder: Any = None,
) -> tuple[list[dict[str, Any]], str]:
    """Return (segments, extractor_name) without modifying prompt text.
    extractor_name in {"structured_json", "deterministic", "llm_assisted"}.
    Each segment contains:
      index, episode_no, shot_no, shot_code, parsed_seconds, prompt_text, verbatim_verified
    """
```

- 保持 ③ 阶段 `parse_bulk_prompts_for_project` 行为 100% 向后兼容。
- 维持既有外调安全约束：非环回 LLM 强制校验 `remote_consent=True`（`409 M4_REMOTE_LLM_CONSENT_REQUIRED`），环回调用传 `trust_env=False`，超长文本走 `chunk_storyboard_text` 分块，LLM 返回畸形 JSON 统一转为 `502 M4_LLM_EXTRACT_FAILED`。

### 3.2 新增逆向分镜提取器（`backend/shine/manual4/storyboard/prompt_extractor.py`）

新建独立模块，职责单一：**只读消费已切好的原文提示词片段，产出标准 `M4StoryboardRevision` 草稿载荷**，绝不修改 `prompt_text`。

#### A. 三级时长提取裁决（`extract_prompt_shot_duration`）
针对每个切段 `seg`：
1. **优先级 1（`duration_source = "header"`）**：若 `seg["parsed_seconds"]` 非空（来自镜号头如 `第1镜 (8s)`、`Shot 1 - 10秒`），直接采用。
2. **优先级 2（`duration_source = "timeline"`）**：若头部无秒数，扫描 `seg["prompt_text"]` 中的显式时间轴区间与时间点：
   - 区间格式：`[0-4s]`、`0-4s`、`0s-4s`、`0~4秒`、`0:00-0:08`、`[00:00 - 00:08]`、`4.0s-8.5s`
   - 剪辑时码：`[cut 4s]`、`[cut 4.0s]`（仅当同时存在更靠后区间或无区间时作为下界参考；优先取显式区间结束秒的最大值）
   - 取所有合法结束秒的**最大值**（四舍五入至 2 位小数）作为 `target_seconds`，并向 `ambiguities` 追加一条非阻断提示：
     ```json
     {
       "code": "M4_DURATION_INFERRED_FROM_TIMELINE",
       "severity": "warning",
       "episode_code": "ep01",
       "shot_code": "ep01-s01",
       "message": "镜头 ep01-s01 未标注头部总秒数，已按正文时间轴最大尾秒自动填入 8s，请核对确认。"
     }
     ```
3. **优先级 3（`duration_source = "none"`）**：若头部与正文均无可用秒数，`target_seconds = None`，向 `ambiguities` 追加既有 `M4_MISSING_EXPLICIT_DURATION`（确认前需用户手工填写）。

#### B. 确定性规则抽取（零 LLM 亦可工作）
在调用可选 LLM 之前，先对每镜 `prompt_text` 跑确定性提取：
- **对白抽取（`extract_dialogue_from_prompt`）**：
  - 精准提取 `<d>...</d>` 块（支持 `角色名：台词` / `Speaker: line` / 纯台词）。
  - 若无 `<d>` 标签，回退匹配带说话人前缀的中文/英文引号台词（如 `林凡说：“……”`、`“……”`）。
- **基础摘要兜底**：去除纯技术标记后截取前 80 字作为无 LLM 时的兜底 `summary`。

#### C. 可选 LLM 逆向结构抽取（推荐开启，抽取实体与摘要）
当 `use_llm=True` 且存在有效 `llm_connection` 或 `mock_responder` 时，按批次（每批最多 6 镜或 4000 字符，严禁静默截断）向模型发送**只读抽取提示词**：
- **硬性约束**：模型只输出 JSON：
  ```json
  {
    "shots": [
      {
        "segment_index": 0,
        "summary": "一句中文画面动作摘要（<=60字）",
        "requested_assets": [
          {"family": "character|scene|prop", "name": "实体名", "variant": "可选服装或状态"}
        ],
        "dialogue": [
          {"speaker": "说话人（未知可留空）", "text": "逐字台词"}
        ]
      }
    ]
  }
  ```
- **严格隔离**：
  - LLM 输出**不包含、也不允许覆盖** `prompt_text` 与 `target_seconds`（秒数与原文完全由确定性链路锁定）。
  - 对白合并策略：确定性提取自 `<d>` 的台词优先保留原文，仅用 LLM 补齐缺失的 `speaker`；若原文无 `<d>`，则采纳 LLM 逐字抽取的 `dialogue`。
  - 资产需求统一经既有 `normalize_requested_asset` + `unify_storyboard_entity_variants` 归一化去重。

#### D. 草稿载荷扩展字段（完全向后兼容）
在 `_normalize_draft_payload` 中透传以下可选只读元数据（不影响旧分镜草稿）：
- 顶层：`import_mode: "storyboard" | "prompts"`（默认 `"storyboard"`）
- 每镜可选字段：
  - `source_prompt_text: str`（逐字原文，仅当存在非空文本时保留）
  - `source_prompt_parsed_seconds: float | None`（来自头部或时间轴的原始秒数，供核对）
  - `source_prompt_duration_source: "header" | "timeline" | "none"`
  - `source_prompt_verbatim_verified: bool`

> 注：`_shot_content_sha(...)` 的计算口径**保持不变**（仅包含 `target_seconds / summary / dialogue / requested_assets / aspect_ratio / continuity_mode`），不破坏既有版本比对逻辑。

---

## 4. API 与服务层变更

### 4.1 阶段① 导入接口扩展（`POST /manual4/projects/{project_id}/storyboard/import`）
在现有 multipart form 字段上新增 1 个可选字段：
- `import_mode: Literal["storyboard", "prompts"] = Form("storyboard")`

行为：
- `import_mode == "storyboard"`：完全保持现有逻辑零变化。
- `import_mode == "prompts"`：
  1. 复用 `parse_m4_document` 解码上传文件或粘贴文本并落库 `M4SourceDocument`。
  2. 调用 `extract_storyboard_from_prompts(...)` 完成保真切段 + 逆向分镜提取。
  3. 委派 `save_storyboard_draft(...)` 写入草稿；审计事件 `M4_STORYBOARD_IMPORTED` 的 `payload` 增加 `"import_mode": "prompts"`。

### 4.2 阶段① 确认接口扩展（`POST /manual4/projects/{project_id}/storyboard/confirm`）
在 `M4ConfirmStoryboardBody` 新增 1 个可选字段：
- `prefill_prompt_drafts: bool = True`

在 `confirm_storyboard_plan` 内部（位于新建 `M4Shot` 与旧提示词 carry-forward 完成之后、同一数据库事务内）：
1. 仅当 `prefill_prompt_drafts=True` 且该镜存在非空 `sh.get("source_prompt_text")` 时触发预填。
2. **防覆盖保护**：查询该 `sh_row.id` 是否已存在任何 `status in ("DRAFT", "FROZEN")` 的 `M4ManualPromptRevision`（例如重确认分镜时从上一版本延续下来的草稿或冻结版）。
   - 若已存在 → **跳过不覆盖**，记入 `prefill_skipped`（`{"shot_code": sh_row.shot_code, "reason": "existing_prompt_preserved"}`）。
   - 若不存在 → 调用 `save_prompt_draft(db, project, sh_row.id, actor=actor, raw_prompt_text=sh["source_prompt_text"])`，记入 `prefilled_prompts`（`shot_code` 列表）。
3. 审计事件 `M4_STORYBOARD_CONFIRMED` 与返回值新增：
   - `prefilled_prompts: list[str]`
   - `prefill_skipped: list[dict[str, str]]`
   - 若存在任意预填成功记录，额外写入一条 `M4_PROMPT_PREFILLED_FROM_STORYBOARD` 审计事件（`stage="prompts"`）。

---

## 5. 前端交互变更（`frontend/src/manual4/`）

1. **`api/client.ts`**：
   - `importM4Storyboard` 增加可选参数 `importMode?: 'storyboard' | 'prompts'`，写入 `FormData` 的 `import_mode`。
   - `confirmM4Storyboard` 增加可选参数 `prefillPromptDrafts?: boolean`，并在返回类型中增加 `prefilled_prompts?: string[]` 与 `prefill_skipped?: Array<{ shot_code: string; reason: string }>`。
   - `M4StoryboardPayload` 的镜头类型补充可选只读字段 `source_prompt_text`、`source_prompt_duration_source`、`source_prompt_parsed_seconds`、`source_prompt_verbatim_verified`。
2. **`pages/StoryboardStagePage.tsx`**：
   - **导入模式切换**：在导入表单顶部提供分段切换按钮：**「分镜书导入」** / **「提示词直导（逆向建分镜）」**。切换至「提示词直导」时：
     - 文本框占位符与说明提示切换为提示词直导指引，说明“系统不会改写你的提示词原文，仅提取分镜与素材并在确认后自动预填至 ③ 阶段”。
     - 若检测到可用 LLM Profile，默认勾选「启用辅助模型抽取角色/场景/道具」（仍严格遵守远端模型 `remote_consent` 勾选门禁）。
   - **时间轴推导时长标黄提醒**：当某镜 `source_prompt_duration_source === 'timeline'` 时，在该镜时长输入框旁显示醒目的黄色标签（如 `时间轴尾秒推导，请核对`），同时保留原有 `ambiguities` 顶部汇总提示。
   - **原文提示词只读折叠预览**：在每镜行内增加可折叠的「查看原文提示词（只读）」预览条，并展示保真状态标记（如 `原文逐字保真`）；若用户手改了该镜 `target_seconds` 且与 `source_prompt_parsed_seconds` 偏差超过 2.0s，行内给出温和标黄提醒（提示与原提示词标注秒数相差超过 ±2s）。
   - **确认区勾选开关**：当当前草稿包含至少 1 条 `source_prompt_text` 时，在「确认并冻结分镜计划」按钮旁展示默认勾选的复选框 **「确认后自动将原文提示词预填至 ③ 阶段草稿（不覆盖已有内容）」**；确认成功后在提示条中明确反馈“已自动预填 X 镜提示词草稿（跳过 Y 镜已有内容）”。

---

## 6. 改动范围与预估工作量

| 文件 | 变更类型 | 预估净增行数 |
|---|---|---|
| `backend/shine/manual4/prompts/bulk_import.py` | 抽离共享 `split_prompt_document` | ~45 行 |
| `backend/shine/manual4/storyboard/prompt_extractor.py` | 新增：三级时长提取 + `<d>`/引号对白规则抽取 + 可选 LLM 只读实体/摘要抽取 | ~260 行 |
| `backend/shine/manual4/storyboard/service.py` | 支持 `import_mode="prompts"`、草稿元数据透传、`confirm_storyboard_plan` 委派 `save_prompt_draft` 自动预填 | ~120 行 |
| `backend/shine/manual4/api/storyboard_routes.py` | 路由入参 `import_mode` 与 `prefill_prompt_drafts` | ~25 行 |
| `frontend/src/manual4/api/client.ts` | 类型与 API 参数扩展 | ~35 行 |
| `frontend/src/manual4/pages/StoryboardStagePage.tsx` | 导入模式切换、时间轴推导标黄、原文只读折叠、确认预填勾选 | ~190 行 |
| `backend/tests/manual4/test_p1_prompt_to_storyboard.py` | 新增后端全量单测 | ~220 行 |
| `frontend/src/test/manual4PromptToStoryboard.test.tsx` | 新增前端交互单测 | ~130 行 |

- **总计预估**：净增约 **1,000 行**（含完整前后端单测）。

---

## 7. 测试与验收计划

### 阶段 1：离线开发与全量回归（无需本地 GPU/ComfyUI）
后端单测 `test_p1_prompt_to_storyboard.py` 必须覆盖：
1. **提示词直导 + 头部显式秒数**：规则切段 + mock LLM 抽取角色/场景/道具/摘要，验证 `source_prompt_text` 逐字保真、`target_seconds` 准确、`<d>` 台词准确提取。
2. **无头部秒数 + 正文时间轴兜底**：提示词仅含 `[0-4s] ... [4-8.5s] ...` 时，自动填入 `target_seconds = 8.5`、`source_prompt_duration_source = "timeline"`，且 `ambiguities` 包含 `M4_DURATION_INFERRED_FROM_TIMELINE`。
3. **完全无秒数不瞎猜**：头部与正文均无秒数时，`target_seconds = None` 且生成 `M4_MISSING_EXPLICIT_DURATION`，确认被阻断直到用户手填。
4. **确认自动预填 ③ 阶段草稿**：调用 `confirm_storyboard_plan(prefill_prompt_drafts=True)` 后，对应 `M4Shot` 自动生成 `M4ManualPromptRevision(status="DRAFT")`，其 `raw_prompt_text` 与导入原文逐字一致（经既有 `<d>` 规范化），并可直接衔接 `batch_freeze_prompts`。
5. **重确认防覆盖保护**：若某镜已在 ③ 阶段修改草稿或冻结提示词，再次确认 ① 分镜时该镜进入 `prefill_skipped`，原有提示词逐字节保留。
6. **远端 LLM 授权拦截与隔离守卫**：非环回模型未传 `remote_consent=True` 返回 `409 M4_REMOTE_LLM_CONSENT_REQUIRED`；`test_isolation_static.py` 全绿。

前端单测 `manual4PromptToStoryboard.test.tsx` 必须覆盖：
1. 切换「提示词直导」并导入时，表单正确携带 `import_mode=prompts`。
2. `source_prompt_duration_source === 'timeline'` 的镜头显示黄色核对提醒，且可展开只读查看原文提示词。
3. 确认分镜时默认提交 `prefill_prompt_drafts: true`，并在完成后展示预填数量反馈。

### 阶段 2：本机实测验收（无需消耗 ComfyUI/GPU 算力）
- 在本机连接日常使用的 LLM Profile，于 ① 阶段切换「提示词直导」，贴入一份 8–12 镜的真实 H3 提示词实测一次：
  - 检查角色/场景/道具抽取、时间轴尾秒标黄、原文逐字保真；
  - 点击「确认分镜计划」后切至 ③ 阶段，确认所有镜头提示词草稿已自动就位且原文一字未改。
