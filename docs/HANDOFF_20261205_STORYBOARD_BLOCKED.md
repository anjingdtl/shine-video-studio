# 交接提示词：Shine 视频工作台「尧山大战」拆镜卡死

> 交给下一个 agent。照 §1 读完现场再动手，§3 是待你解决的唯一问题。

---

## 0. 一句话现状

作品「尧山大战」拆镜第 2 场反复失败、原因被吞成兜底码 `SCHEMA_OR_POLICY_REJECTED`，
重试无法自我修复。已暂停在 `PAUSED`（cursor=1/3，第 1 场已落 3 镜）。
**本轮已修好 4 个真实缺陷（见 §2），剩下的 1 个卡点需要你定位（见 §3）。**

## 1. 现场（先读这些，别猜）

| 项 | 值 |
|---|---|
| 仓库 | `F:\ClaudeWorkSpace\projects\shine-video-studio`，分支 `main`，HEAD `39695e37` |
| 作品 | 「尧山大战」`b749e144-911b-4a71-95d7-68e2e86a3cf0` |
| 拆镜任务 | `428a64cd-2ad2-4772-9f48-afa01d8a9cf6`（`director_storyboard_run`） |
| 数据目录 | `D:\Shine\data`（`shine.db`）；测试根 `F:\ShineTest` |
| 服务 | API 8000 / Web 5173 / Supervisor 8790（`POST /restart-stack`，带 `x-shine-local-action: 1`） |
| 日志 | `D:\Shine\data\run\logs\worker.err.log`（拆镜真实异常在此） |
| 当前状态 | `PAUSED`，cursor=1/3；ep-01 已落 3 镜；ep-01 第 2 场 BLOCKED；ep-02 第 3 场 BLOCKED |

关键读入口：

```bash
# 拆镜状态与阻塞原因
curl -s "http://127.0.0.1:8000/api/v1/projects/b749e144-911b-4a71-95d7-68e2e86a3cf0/director/storyboard/state"
# 任务台账（trace 里有 schema_errors / refusal_details / rejection_reason_code）
sqlite3 "file:D:/Shine/data/shine.db?mode=ro" \
  "select id,role_id,status,error_code,created_at,trace from agent_task_records
   where project_id='b749e144-911b-4a71-95d7-68e2e86a3cf0' order by created_at desc limit 10"
```

**动工前必读**：`AGENTS.md`（尤其 §1 三条禁令：不要用新增检查/状态/入口来修问题，
先找唯一裁决口收敛为一）、`docs/AGENTS_HISTORY.md`（按主题查历史裁决）。

## 2. 本轮已完成的修复（已验证，勿重做）

改动 9 个文件、155 行新增，**未提交**（`git status` 可见）。

### 2.1 拆镜首卡：误判「分集计划未确认」（真实缺陷，已修）

- **症状**：拆镜第一场即 `ValueError: STORY_PLAN_NOT_CONFIRMED`。
- **根因**：`materialprep/story.py` 的 `confirmed_plan()` 用 `db.scalar(...where sha256==...)` 取行。
  同一份分镜书内容被生成两次，`director_episode_plans` 里 **v1 DRAFT 与 v2 CONFIRMED 两行 sha256 完全相同**，
  SQLite 按 rowid 返回了较早的 DRAFT 行 → 误判未确认。写入侧无误，是读取侧把「哈希」当成了「行」。
- **修法**：改为 `status.in_({"CONFIRMED","SUPERSEDED"})` + `order_by(version.desc())`，
  优先取 CONFIRMED 行；DRAFT 永不被当作答案。
- **回归**：`tests/test_v4_drama_layer.py::test_a_requeued_identical_book_never_hides_the_confirmed_plan`
  （**已验证回退修复后变红**，抛出与生产一致的 `STORY_PLAN_NOT_CONFIRMED`；注意 DRAFT 必须是较早那行，否则会假绿）。

### 2.2 拆镜页缺授权入口（UI 缺口，已修）

- `frontend/src/components/ConsentOnceCard.tsx` 组件存在但**没有任何页面引用它**（只有测试用），
  导致拆镜页只显示一行 `REMOTE_AGENT_CONSENT_REQUIRED` 文本、无法在原地同意。
- `director/storyboard/state` 响应补 `document_id`（读同一份 trace，未新增状态）；
  `StreamlinePanels.tsx` 在该拒绝码时渲染 `ConsentOnceCard`。
- **注意**：`POST /material-preparation/text-consent` 拒绝 Agent 身份（403
  `Local operator credential required; Agent identities are not accepted`）——
  这是产品不变量，**必须由用户在 UI 上亲自点「同意并继续」**，不要用脚本代点。

### 2.3 推理模型输出被截断（真实缺陷，已修）

- **症状**：切到 Deepseek 后 `LLM_FORMAT`，`provider_finish_reason=length` 而正文仅 3480 字符。
- **根因两层**：
  1. `gateway.agent_output_config()` 把所有 openai_compatible 压到 `DEFAULT_AGENT_OUTPUT_TOKENS=32768`，
     而 `reasoning_effort=low` 是为 MiniMax 测的，Deepseek 的推理开销压不住；
  2. 更关键：`llm/output_budget.py` 的 `apply_output_budget()` 用 `budget["completion_cap"]`
     **直接覆盖** profile 上操作者配的 `max_completion_tokens`——分镜各子阶段硬编码 4096~8192
     （`film.py` 1775/1786/1892/2556/2591/2864/3065/3097/3131/3335 行），把操作者配置完全绕过了。
- **修法**：`apply_output_budget()` 把 profile 已配置的 `max_completion_tokens` 当作**下限**
  （只能抬高阶段预算，永不压低）——操作者显式选择优先，语义与 `agent_output_config` 一致。
- **回归**：`tests/test_creative_output_budget.py::test_a_configured_budget_is_a_floor_a_stage_cap_may_not_undercut`
  （**已验证回退后变红**：`assert 6144 == 131072`）。
- **配套配置**：Deepseek profile `488fe69a-e9fc-4fe8-915b-bcc75acea700` 的
  `generation_options.max_completion_tokens` 已设为 **131072**。
  ⚠️ 改这个值会改变 provider fingerprint，导致文本发送授权失效，需重新在 UI 授权。

### 2.4 `focus_subject` 字段长度不一致（真实缺陷，已修）

- **症状**：`schema_errors: shots.0.camera.focus_subject → string_too_long`，连续 3 次同一字段失败，
  重试无法修复（提示词从未告知长度上限）。
- **根因**：`DirectedCamera.focus_subject` 是 `max_length=80`、
  `SkeletonShot.focus_subject` 是 `max_length=120`，**同一事实两处口径**；且合并处不做长度收敛。
- **修法**：`scene_director.py` 新增唯一常量 `FOCUS_SUBJECT_MAX = 80` 与唯一收敛函数
  `_focus_subject()`，两处 Field 共用常量，两处组装点（815、884 行）都走该函数。
- **回归**：`tests/test_scene_director.py::test_a_long_focus_subject_is_converged_instead_of_failing_validation`。
- **效果**：该 schema 错误已消失（19:06 后不再出现）。

### 2.5 验证记录

- `test_v4_drama_layer.py` + `test_director_streamline.py`（52 条）全绿
- `test_film_crew.py` + `test_literary_drama.py`（52 条）全绿
- `test_creative_output_budget.py` + `test_llm_gateway.py` + `test_film_crew.py`（76 条）全绿
- `test_scene_director.py` + `test_chunked_shotboard_contracts_and_l0.py`
  + `test_chunked_shotboard_pipeline_and_ripple.py`（23 条）全绿
- `ruff check shine tests` 全过；`npx tsc --noEmit`（前端）无错
- **未跑**：后端 8 分片全量回归（按 `AGENTS.md` 固定规则应 8 分片并行 + 每片独立 `--basetemp`，
  串行 1.5 小时量级不允许）。交接后建议补跑。

## 3. 待你解决的问题（唯一卡点）

### 3.1 现象

第 2 场（section_order=2）在 `STAGE_C_MERGE` 反复 `CONTRACT_OR_POLICY_REJECTED`，
`rejection_reason_code = "SCHEMA_OR_POLICY_REJECTED"`（**兜底码**），
`diagnostic_category = "contract_or_policy"`，**且 `schema_errors` / `refusal_details` 全为空**。

失败序列（证据）：

| 时间 | 任务 | 阶段 | 原因 |
|---|---|---|---|
| 19:00 | `2b974b65` | STAGE_C_MERGE | `SCHEMA_OR_POLICY_REJECTED`（无详情） |
| 19:06 | `c735cce3` | STAGE_C_MERGE | `SCHEMA_VALIDATION_FAILED` + `focus_subject` 超长（**已修**） |
| 19:13 | `a0c7b9ef` | STAGE_C_MERGE | `SCHEMA_OR_POLICY_REJECTED`（无详情） |
| 19:17 | `0ecbb181` | STAGE_C_MERGE | `SCHEMA_OR_POLICY_REJECTED`（无详情） |
| 19:21 | `ee6f167d` | STAGE_C_MERGE | 运行中 → 19:33 被我暂停 |

### 3.2 已定位的机制（这是你的切入点）

`backend/shine/agents/execution.py` 的 `rejection_reason()`：

```python
return str(exc) if str(exc) in SAFE_REJECTIONS else "SCHEMA_OR_POLICY_REJECTED"
```

即：**抛出的是 `ValueError`，但消息不在 `SAFE_REJECTIONS` 白名单里 → 被吞成兜底码，
`refusal_details` 也不会写**。`film.py::_record_task_failure` 只对
`ValueError | ValidationError | LLMError` 记录详情，其他异常类型直接静默。

这直接违反 `AGENTS.md` 与 `execution.py` 自己的注释（「每个具名合同拒绝必须露出自己，
不要塌缩成不透明的 `SCHEMA_OR_POLICY_REJECTED` 兜底」）。

### 3.3 建议做法（按「收敛为一」，不要新增检查层）

1. **先抓真实异常**：我已验证在 `film.py` 的 `_record_task_failure` 里临时记录
   `type(exc).__name__` + `str(exc)[:800]` 到 trace 是有效的（诊断代码已移除，仓库是干净的，
   你需要重新加一次）。重启后在 UI 点「重试这一场」，失败后读 trace。
2. **判断它该不该进白名单**：若这是真实的具名合同拒绝 → 补进 `SAFE_REJECTIONS`，
   让它露出自己（不要新开一层校验）。若不是合同问题（例如是模型输出结构错），
   则修真正的产生点。
3. **不要**为它再叠一层新校验或新状态字段。

### 3.4 复现方式

```bash
# 1) 确认已暂停、模型路由为 Deepseek
curl -s "http://127.0.0.1:8000/api/v1/agent-routes"
# 2) UI 上「继续处理」→「镜头拆解」→ 点「重试这一场」
# 3) 或直接调重试入口（需 expected_state_version，用 state 接口的 state_version）
curl -s -X POST "http://127.0.0.1:8000/api/v1/projects/b749e144-911b-4a71-95d7-68e2e86a3cf0/director/storyboard/episodes/ep-01/retry" \
  -H "content-type: application/json" -d '{"expected_state_version": <state_version>}'
# 4) 盯日志
tail -f "D:/Shine/data/run/logs/worker.err.log"
```

## 4. 环境状态（重要，别踩坑）

- **模型路由**：15 个工种**全部**已从 `Minimax-M4` 切到 `Deepseek`
  （用户 2026-12-05 决定）。原因：MiniMax-M4 通用模型 5 小时窗口配额打满（0%），
  要 20:00 才重置。**若要改回，需重新授权**（fingerprint 变化）。
- **文本发送授权**：当前项目 8/8 角色已授权 Deepseek
  （`GET /projects/{pid}/material-preparation/text-consent/{doc}` 查 `allowed`）。
  改 `generation_options` 或换模型都会让授权失效，需用户在 UI 重新点「同意并继续」。
- **剩余阻塞（次要）**：ep-02 第 3 场 `LLM_RATE_LIMIT`（`drama_scene` / `WAITING_PROVIDER`）
  是切换模型前留下的旧记录，修好第 2 场后重试即可。
- **Deepseek 可用性已实测**：`deepseek-v4-flash` 等 5 个模型均返回正确 JSON，密钥有效。
  但 `llm/overview` 有警告「configured model was not listed by the provider」。
- **UI 上还有一处待你判断**：第 1 集已落 3 镜共 27 秒，目标 60 秒（容差 ±10），
  确认整集时可能触发时长偏差提示（「改时长」或显式接受偏差）。

## 5. 用户明确要求

- 「最后到素材环节我来操作就行了，你解决好拆镜的问题即可」——
  **范围限定在拆镜阶段**，素材准备及之后由用户自己操作，不要越界推进。
- 「先中止任务」——已暂停（`PAUSED`），未再重试。
