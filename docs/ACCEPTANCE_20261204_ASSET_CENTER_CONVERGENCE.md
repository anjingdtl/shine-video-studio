# 素材中心页面修复与「基础配置唯一整备」去审核化收敛验收记录（2026-12-04）

基线提交：`8cf5a174`（`main`，本地含本轮未提交修改）。

## 一、需求背景与用户裁定

1. **创作首页「本机能力」与基础配置显示不统一**：此前前端 `getSetupCapabilities` 误读 `/api/v1/setup/environment`（capabilities 为空）且素材中心另算一套状态词。
2. **创作首页「最近素材」无缩略图**：未晋升候选图因 `current_version` 为空显示占位块。
3. **图片工坊生成后缺少结果卡片**：需要直接在任务区提供「放大查看 / 继续修改 / 重新生成 / 检查并确认入库」。
4. **全局素材库**：待技术检查候选图缺少缩略图；右侧详情面板高度溢出，顶部/底部按钮被遮蔽；详情图强制横幅裁切且不支持点击放大。
5. **杜绝基础配置之外的重复审核与阻滞（核心产品裁定）**：基础配置完成一次整备绑定后，素材中心各创作方式、四阶/七阶素材生成与 Worker 执行阶段不再保留分族验证小样、2K 独立小样、节点二次合同审计、灰按钮禁用等层层审核点。用户确认采用**「彻底去审核化」**方案，视频侧涉 `quality/client_identity.py` 钉住文件的 `comfyops/preproduction.py` 留待下一轮单开处理。

## 二、三原则落点与行为变化

| 事项 | 唯一位置 / 改动 | 变化说明 |
|---|---|---|
| 唯一出图环境准入裁决 | `backend/shine/comfyops/setup_summary.py::image_production_verdict` | 从二次扫描卡片/小样/节点改为仅核对基础配置绑定态（`binding_state == "READY"`）。已绑定即对 Qwen 全模式（文生图、图生图、局部修订、多图合成、人物穿戴、透明背景、定妆照）、2K 尺寸及 MOSS 全变体直接放行；未绑定或 `PENDING_RECIPE` 时由 `refuse_unprepared_image` 指向基础配置。 |
| 素材中心能力与入队 | `backend/shine/api_asset_center.py`、[`moss_krea2.py`](../backend/shine/materialprep/engines/moss_krea2.py) | `_capabilities` 不再调用活体 `object_info` / `readiness` / 节点合同复核；移除 `QWEN_IMAGE_2K`、`MOSS_KREA2_2K` 键及 `_validated_2k_task`；`_queue_image_jobs` 与 `_moss_request_capability` 不再设小样/2K 门禁（仍保留 256–2048 合同守卫 `IMAGE_SIZE_OUT_OF_RANGE` 及多视图 LoRA 不可降级门禁）。未完成基础配置时仍落库 `BLOCKED_CAPABILITY`。 |
| 后台执行（Worker） | `backend/shine/materialprep/execution.py`、`asset_center/execution.py`、`materialprep/runtime.py` | `resolve_runtime` 仅验证绑定态与环回安全边界，MOSS 通过 `moss_model_names` 解析文件名后直接交由 ComfyUI 执行；拆除提交前文件哈希复扫、节点图 `verify_graph` / `validate_against_object_info`（`QWEN_EDIT_WORKFLOW_CONTRACT_CHANGED`）及 `other` 分类拦截，真缺件或显存不足由 ComfyUI 原样报错。 |
| 七阶/四阶素材入口 | `backend/shine/foundation/environment.py`、`foundation/materials.py`、`manual4/materials/service.py`、`materialprep/service.py` | `check_capability("image")` 改读 `image_production_verdict`（与基础配置同门槛）；四阶素材生图移除废弃的 `IMAGE_FAMILY_NOT_RENDER_VERIFIED` 提示与错误映射；七阶 MOSS 批次按 `(family, character_sheet, scene_sheet)` 形状去重校验。 |
| 图片结果与详情预览 | `backend/shine/asset_center/service.py`、`api_asset_center.py`、`frontend/src/api.ts`、`asset-center/AssetsWorkspace.tsx`、`assets.css` | 后端补充 `latest_version`、`result_version`、`request`；前端实现 `reviewAndPromoteVersion`（检查→授权→晋升共用链）、结果卡三动作、详情面板内滚动与固定操作栏、竖图 `contain` 预览及点击放大、`getSetupCapabilities` 修正为 `/api/v1/setup/summary`。 |
| 素材中心前端彻底去审核化 | `frontend/src/asset-center/AssetsWorkspace.tsx`、`frontend/src/manual4/pages/MaterialsStagePage.tsx` | 创作首页移除半屏「本机能力」分项审核表（含图片 5 项与声音 3 项状态列表），仅在基础配置未绑定时显示一条轻量引导链接「前往基础配置」；图片工坊移除底部审核框、机器码清单、右侧「MOSS + Krea 2 本机能力」卡、「运行一次本机验证样例」按钮与「出图环境尚未准备好」禁用灰按钮；任务状态 `BLOCKED_CAPABILITY` 文案改为「未完成基础配置」。 |
| 基础配置整备死循环根治与一步到位 | `backend/shine/comfyops/resource_discovery.py`、`setup_summary.py`、`setup_preparation.py`、`frontend/src/api.ts`、`errorActions.ts`、`SetupEnvironmentStatus.tsx`、`SetupCenter.tsx` | 修复全盘后台扫描（`source="drive"`）到达 `DONE` 后因 Windows 系统权限目录与 4 层深度截断把真缺件永久标为 `UNKNOWN`、导致 `DOWNLOAD` 跳过下载又在 `MOSS_VERIFY` 报错 `IMAGE_MODEL_FILE_MISSING` 的死循环；卡片 ② 行不再对 `UNKNOWN` / 缺件误报「资源尚未绑定」；默认一键整备（`run_samples=False`）完成文件核验+绑定+节点核对即达 `READY`（不再强制塞 `IMAGE_SAMPLES`/`IMAGE_EDIT_SAMPLES`/`MOSS_SAMPLES`，移除「待验证小样」角标与冗长黑话）；`UNKNOWN` 时保留补扫按钮，停步错误补标点，缺件失败任务恢复时重开核验与下载；已绑定可用安装且无 `UNKNOWN` 项时默认折叠跨盘检索框。 |
| 建设规范防叠床架屋补则 | `AGENTS.md`（§1、§3.2、§3.3） | 写入「离开基础配置不得再埋审核门」「禁止强塞耗时小样与假未完成死锁」「素材中心去审核化」等持久工程约束。 |

## 三、被改过预期的测试清单（如实列明）

### 后端测试

- `backend/tests/test_asset_center.py`：新增 `test_every_image_mode_queues_once_the_card_says_the_environment_is_prepared`、`test_a_refusal_carries_the_card_s_own_words_and_next_step`、`test_character_sheet_needs_the_multiview_lora_and_nothing_else`、`test_runtime_fingerprint_drift_retires_old_sample_evidence_but_not_the_card_verdict`；`test_runtime_resolver_admits_bound_runtime_without_duplicate_preflight_audits` 改为验证绑定直通及未绑定拒绝 `IMAGE_RUNTIME_NOT_BOUND`；新增 `_stub_image_card` 辅助桩。
- `backend/tests/test_moss_krea2_engine.py`：夹具新增 `fixture_card` 桩及 `scene_sheet.project_scene_sheet_lora` 桩；改写 `test_large_sizes_queue_on_the_same_card_without_a_separate_2k_sample`、`test_setup_inspection_still_catches_corrupt_weight_and_node_schema_gaps`（将节点/权重体检断言收敛到基础配置专用接口 `moss_runtime_evidence`）、`test_moss_resolve_runtime_executes_without_duplicate_preflight_graph_audit`（不再依赖 `readiness` 中的 `graph_commit` 预审）。
- `backend/tests/test_two_step_and_edit_validation.py`：更新 `test_image_production_verdict_is_single_binding_gate_without_re_auditing`（锁定仅认 `binding_state == "READY"`）与 `test_image_capability_is_ready_once_files_bound_and_nodes_verified`（文件核验+绑定+节点通过即 `READY` 且 `next_step is None`，不再强制先出小样）。
- `backend/tests/test_resource_discovery.py`：新增 `test_completed_drive_scan_with_system_acl_and_depth_limit_does_not_hide_missing_files`（固定盘符 `drive` 扫描 `DONE` 后，系统 ACL 与深度截断不再将缺件锁死为 `UNKNOWN`）。
- `backend/tests/test_moss_krea2_pipeline_and_setup.py`、`backend/tests/test_setup_preparation_chain.py`：同步默认一键整备 `run_samples=False` 不强塞 `MOSS_SAMPLES` / `IMAGE_SAMPLES`（同时验证 `run_samples=True` 仍保留）；`test_image_samples_runs_at_machine_level_without_project` 补充 `image_production_verdict` 替身；新增 `test_resuming_image_model_file_missing_failure_reopens_download_and_drops_old_samples` 锁定缺件失败任务恢复时重开下载。
- `backend/tests/test_character_sheet.py`：4 条集成用例补充 `_stub_image_card_ready` 替身以隔离 20 GiB 权重依赖，其余业务/LoRA 门禁/5 步执行/对账/撤权断言未改。

### 前端测试

- `frontend/src/test/assetsWorkspace.test.tsx`：更新 `defaultCapabilities` / `defaultSetupCapabilities` 夹具口径；将原「运行一次本机验证样例 / `validation_only: true`」替换为正常提交「生成图片候选 / `validation_only: false`」；移除 2K 独立门禁与首页分项能力表旧断言，改写为验证「MOSS 与 2K 直接可创作，无侧栏能力卡」「工坊无机器阻塞码清单与灰按钮」「首页无分项能力表，仅未整备时给轻量引导」。
- `frontend/src/test/characterSheet.test.tsx`：同步「定妆照暂不可用」按钮文案，且明确未开启定妆照开关时不提前打扰普通图生图。
- `frontend/src/test/imageWorkshopBlockers.test.tsx`：改写为验证工坊不渲染重复机器阻塞码清单、`QwenImageEditLoader` 节点差异清单或禁用灰按钮。
- `frontend/src/test/mossPipelineAndSetup.test.tsx`、`mainlineV3Setup.test.tsx`、`setupCenter.test.tsx`、`setupPreparingProjection.test.tsx`：同步「已就绪」无小样徽章、简化按钮文案「一键整备并启用」与「待确认本机是否已有文件」。
- `frontend/src/test/setupMissingVerdict.test.tsx`：新增用例验证 `UNKNOWN` 卡片展示「重新检索并整备」按钮及 `IMAGE_MODEL_FILE_MISSING` 停步提示标点规范。
- `frontend/src/test/assetPromotionChain.test.ts`（新增）：钉死 `getSetupCapabilities` 端点 `/api/v1/setup/summary` 与 `reviewAndPromoteVersion` 检查→授权→晋升链路。

## 四、视频流水线梳理结论与遗留说明

1. **视频流水线（H3）梳理结果**：
   - 七阶 `director/package.py::package_readiness` 与四阶 `foundation/environment.py::h3_strategy_blockers` 已以 `variant_readiness` / `strategy_blockers` / `profile_gate` 为准，不存在「H3 验证小样」前提门槛。
   - 视频侧唯一残留的重复环境审核为 `comfyops/preproduction.py::readiness` 与 `enforce`（读取 `ModelPackage`/`NodePackage` 旧台账，与基础配置 H3 卡片各自算账并在建单与 Worker 提交时拦截）。因 `comfyops/preproduction.py` 及 `worker.py` 在 `quality/client_identity.py::_FILES` 钉住清单内（经脚本核验本轮 27 个钉住文件修改重叠数为 0），按用户裁定**本轮不予修改**，留待下一轮专门收敛。
2. **声音能力产品缺口**：基础配置页目前仍无声音能力卡片，声音工坊保留读取 `voice_capabilities.*.can_queue`，待后续产品确认是否一并纳入基础配置整备。

## 五、全量验证与实测结果

| 验证项 | 命令 / 范围 | 结果 |
|---|---|---|
| 后端定向核心模块 | `pytest` 12 个基础配置/资源发现/素材中心模块 | **203 / 203 通过**（退出码 0，`pytest-setup-fix-3.log`） |
| 后端全量 8 分片回归（终轮） | `pwsh -NoProfile -File run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8` | **8 / 8 分片全绿**（353 个测试文件，0 FAILED/ERROR，归档 `<测试根>\shards-20261204-151312-659`） |
| Ruff、卫生守卫与 Copilot 契约校验 | `ruff check shine tests`、`test_workspace_hygiene.py`、隔离 `SHINE_DATA_DIR` 下两项 `generate_* --check` | **全通过**（`10 / 10`，`actions=40 knowledge=22 discovered=472`） |
| 钉住文件保护核对 | 比对 `git diff --name-only` 与 `client_identity.py::_FILES`（27 个文件） | **零重叠**（`PINNED_OVERLAP: set()`） |
| 前端类型检查、全量单测与构建（终轮） | `npx tsc --noEmit`、`npx vitest run --no-file-parallelism`、`npm run build` | **106 文件 / 572 用例全部通过**，构建成功 |
| 隔离栈浏览器实测（Mock 模式） | 隔离端口 8801/5181/8791，核对 `receipts.json` 后启动，覆盖首页预览/放大/最近素材/详情框/结果卡三动作，以及去审核化后的创作首页与图片工坊 MOSS 变体切换 | **实测通过**，截图留存于本机 `<测试根>\acceptance\20261204-asset-center-convergence\evidence\`（`home-clean.png`、`workshop-clean.png` 等） |
| 日常工作台重启交还复验 | 停日常旧栈后从仓库外通过 `启动 Shine 工作台.cmd` 重启（8000/5173/8790），只读核对 `<日常数据目录>`、`.env` SHA-256 基线、10 个七阶作品、`/api/v1/asset-center/capabilities` 以及 `/api/v1/setup/summary` + `/setup/prepare-plan` | **全 200 通过**：素材中心 9 个能力键与 2 个 MOSS 多视图键全返回 `can_generate: true`；基础配置实机 `moss_fast_lora` / `moss_base` 从 `UNKNOWN` 收敛为真实 `MISSING`（各缺 1 个文件 `1.1 GiB` / `5.0 GiB`，`scan_incomplete=false`，`needs_download=true`） |

## 六、过程中的事故记录与未验证项

- **npm 共享依赖事故（已恢复）**：早先在未建 `receipts.json` 的隔离数据目录执行 `start_shine.ps1` 时触发了对共享 `frontend/node_modules` 的 `npm install` 并洗掉依赖；经用户授权后按 `package-lock.json` 执行 `npm ci` 全数恢复，且已在 `AGENTS.md` / 交接规范中重申先核对 `receipts.json`。
- **未验证项（如实声明）**：
  - 未在日常 `<日常数据目录>` 上跑真实 ComfyUI 出图任务或真实 GPU 端到端生图（日常栈只做了只读接口复验，未读写作品与素材台账）；
  - 未构建发布安装包（`build_test_package.ps1`）及启动器四条异常场景压测；
  - 声音模型服务与真实 VLM/ASR 审片未在本机运行。

## 七、竣工清理与占盘核对

- 隔离栈已通过 `stop_shine.py --data-dir <测试根>\acceptance\20261204-asset-center-convergence\data` 按身份停止（退出码 0）。
- 本轮隔离数据目录（`<测试根>\acceptance\20261204-asset-center-convergence\data`）已核验无权重文件与重解析点后删除。
- 执行 `scripts/clean_test_workspace.py --work-root <测试根> --apply --prune-links`：首轮清理删除 1168.5 MiB（2655 个临时文件、2 个 basetemp 及对应链接），终轮复清错误 0 个。
- 清理后 `<测试根>` 实测总占盘 **1334.15 MiB（1.303 GiB）**，满足 `AGENTS.md` §6.4 轮次关闭后 `≤ 2 GiB` 预算要求；其中本轮留存证据目录 `<测试根>\acceptance\20261204-asset-center-convergence\evidence`、日志目录 `<测试根>\manual\20261204-asset-center-convergence` 及最新 8 分片日志 `<测试根>\shards-20261204-151312-659`。
