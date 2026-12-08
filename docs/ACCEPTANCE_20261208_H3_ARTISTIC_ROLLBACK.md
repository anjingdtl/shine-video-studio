# Shine H3 艺术劣化策略回退与有效能力保全工程 V1.0 验收报告

日期：2026-12-08（Asia/Shanghai）。

**最终结论：**
- **工程验收：`ENGINEERING PASS`**。在本地 `main` 主分支参考基线 `832f7bc8c9bdc8a2a5ebb30b64829e79f589948a` 上，以 `b3f1d103b5e6831ba8fd3fc1915625b73f261595` 为艺术策略回退基线，逐项完成最小范围的选择性回退、有效工程能力保全与远端验收遗留缺陷修复（未整提交 revert，未新建 worktree，保留全部用户既有未跟踪文件 `.tmp-facts/` 与 `docs/HANDOFF_20261205_STORYBOARD_BLOCKED.md`）。最终后端 8 分片全量回归（**8/8 exit 0，374 模块，4,659 项用例，0 失败标记**）、前端全量测试（**112 文件，596 PASS**）、`tsc --noEmit`、`npm run build`、`ruff`、Copilot 契约与知识 `--check`、隔离 Alembic 与历史 31 版编译器逐字节重放全部通过。
- **艺术验收：`ARTISTIC PARTIAL / pending_review`**。已在本机 RTX 5080 16GB 隔离环境使用上一轮相同测试素材、种子与参数完成 **4 组同参真实 H3 出片对照**（全部 `PASSED`、全片解码 exit 0、图 SHA 与冻结正文 4/4 命中）：`RB_A2_default_s1234` 与 `RB_A3_scoped_s77` 分别与上轮 `2.23.0` 基线 `A2_A_s1234`、`A3_B_s77` 实现**提示词与成片 MP4 SHA-256 逐字节一致**；`RB_B1_default_s77` 恢复为单一无头盔骑手与稳定场景；`RB_B1_explicit_vid_s77` 证实人工显式视频参考链路完整可用且默认 `2.23.0` 不受用途标签干预，同时再次印证 H3 视频参考为强整帧条件。**连续动态全片审片、音频听审、新版 VLM/ASR 正负校准与人类盲评均未执行，本报告如实标记为未验证，不宣称艺术问题已彻底解决。**

---

## 1. 基线、范围与证据边界

- 本轮参考基线：`main` @ `832f7bc8c9bdc8a2a5ebb30b64829e79f589948a`（上一轮多模态收敛提交）。
- 艺术策略回退参考基线：`b3f1d103b5e6831ba8fd3fc1915625b73f261595`（两视图定妆照基线）。
- 隔离数据目录、临时工作区与实拍证据位于 `<测试根>/acceptance/20261208-h3-artistic-rollback/`（实际本机路径遵循 `AGENTS.local.md`），不向源码仓提交二进制视频、截图或日志。
- 仓库 `.env` 全程零修改，开工/激活/实拍/交还复核 SHA-256 恒为 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`。
- 上一轮验收对照报告：[ACCEPTANCE_20261208_H3_NATIVE_MULTIMODAL_DIRECTOR_CONVERGENCE.md](ACCEPTANCE_20261208_H3_NATIVE_MULTIMODAL_DIRECTOR_CONVERGENCE.md)。

---

## 2. M1：艺术劣化策略选择性回退清单

本轮严格遵循「选择性回退至 `b3f1d103` 生产行为、禁止整提交 revert、禁止以新增负面词/硬编码/新门禁补救劣化策略」原则，逐项完成以下回退：

| 回退项 | 涉及位置 | 回退前（`832f7bc8`）行为 | 回退后行为 |
|---|---|---|---|
| 默认编译器与 `2.24.0` 边界 | `backend/shine/h3/compiler.py` | 默认 `2.23.0`，`2.24.0` 标注为候选版本 | 保持 `COMPILER_VERSION = "shine-h3-compiler/2.23.0"` 为唯一正式默认编译器；明确标注 `NATIVE_MULTIMODAL_COMPILER_VERSION = "shine-h3-compiler/2.24.0"` 仅作历史兼容与精确重放（`recompile_for_provenance`），绝不进入正式自动生产链路（生产代码调用点为 0） |
| 导演组自动视频引用引导 | `backend/shine/agents/crew_prompts.py` | 导演提示词新增 `Motion or camera reference videos are optional...` 引导自动引入动作/运镜参考视频及 2.24 风格句 | 移除视频参考自动引入引导句与多余 2.24 句式，使动作/运镜/群体运动参考不再因自动规划扩大视频引用范围；保留画外角色不入图与可选音色约束 |
| 清单装配自动注入视频用途 | `backend/shine/services.py::build_reference_manifest` | 当视频绑定未填 `role` 时，自动从资产 `provenance["reference_purpose"]` / `tags` 注入 `ReferenceManifestItem.role` | 回退为 `role=binding.role`（与 `b3f1d103` 一致）；资产库标签不再静默渗入渲染清单或冻结合同摘要，人工显式 `binding.role` 与 `continuity_derivative` 照常保留 |
| 人工提示词参考签名去耦 | `backend/shine/director/prompt_revisions.py::reference_signature` | 将视频 `reference_purpose` 纳入 `reference_signature`，导致用途标注变化误判人工冻结提示词失效 | 回退为 `[{"label": item.label, "asset_id": item.asset_id}]`（与 `b3f1d103` 一致），彻底解除视频标注元数据与人工提示词冻结合同的残余耦合 |
| 用途辅助函数定位澄清 | `backend/shine/foundation/h3_references.py::video_reference_purpose` | 注释未区分标注元数据与执行增强 | 明确仅作素材库分类标注与 `2.24.0` 历史重放解析，不触发自动扩参、不隔离视频内容 |
| 高清化 / 二采 / LoRA / 双权重路由 | `backend/shine/strategy.py`、`comfy/graph_compiler.py`、`h3/mode_policy.py` | 保持原有默认稳定策略（`second_pass.enabled=False`、`upscale.enabled=False`、`motion_lora=none`） | 全程未采用未经艺术验证的新默认配置 |

---

## 3. M2：有效工程能力保全清单

以下 8 项已建成有效工程能力完整保留，并经专项与全量回归核验无退化：

1. **最小有效参考集与结构化画内角色作用域**：完整保留 `asset_identity.py::shot_visible_characters` 三态结构化可见性投影、`api_film.py::_land_shot`、`materialprep/service.py::adopt_masters_to_shots`、`services.py::apply_missing_character_bindings`、`director/prompt_revisions.py::derive_shot_inspection` 及 `services.py::extract_shot_mode_inputs`，并进一步修复了存量镜头与连续性前镜可见性一致性（见 §4.2）。
2. **人工显式素材绑定及其优先权**：保留 `ShotSpec.explicit_reference_asset_ids`（空值省略、零迁移）、`set_shot_bindings` 显式意图记录与 `revise_shot_record` 旧客户端兼容保护，并收紧自动批量传播入口（`adopt_masters_to_shots` / `apply_missing_character_bindings` 传 `mark_explicit=False`）以防误将存量自动绑定抬升为人工显式绑定。
3. **两视图角色定妆照**：保留 `b3f1d103` 既有两视图（脸部 + 无头全身合成单 master、`layout_regions`）实现与单资产单槽合同，零改动。
4. **音视频参考时长共享合同**：保留 `foundation/h3_references.py::validate_reference_media_durations`（单段 2–15s、同类累计 ≤15s、未知/非有限时长具名拒绝）及其在 `h3/compiler.py`、`services.py`、`foundation/h3.py` 与 `manual4/worker.py` 的统一调用，及历史四阶快照缺 `duration_s` 时按已校验字节取证的只读兼容逻辑。
5. **素材中心视频导入、预览、用途标记及共享能力**：保留 `api_asset_center.py`（`kind="video"` / `purpose="video_import"`）、`asset_center/service.py`、`foundation/materials.py`、`manual4/materials/service.py`（共享库注册/采纳/回填）、`AssetsWorkspace.tsx` 导入与 `<video>` 预览及四阶排产页 `<video>` / `<audio>` 预览。
6. **LoRA 并发登记幂等修复**：完整保留 `backend/shine/comfyops/loras.py::_insert_discovered_lora_idempotent`（SQLite `INSERT ... ON CONFLICT DO NOTHING`）及并发回归测试 `test_simultaneous_first_discovery_reuses_one_content_identity`。
7. **Ref2VA / I2VA / FL2VA 原有逐镜路由及策略投影**：完整保留 `h3/mode_policy.py`、`strategy.py::project_strategy_for_shot_mode` 与双线冻结执行链路。
8. **历史编译器、冻结请求、生产快照及资产身份重放能力**：完整保留全部 31 个历史版本（`1.2.1..2.23.0`）逐字节重放（集合摘要 `a3ce83723a98c66ed4d2543c69a1bc7f68a701601e79ddc366370517e88668df`）及 `2.24.0` 精确重放能力，不改写任何历史冻结任务或已产成片。

---

## 4. 远端验收遗留缺陷修复清单

### 4.1 四阶排产页绑定写回提交虚拟连续性 ID 致 404 缺陷（三.1）
- **根因**：`manual4/prompts/service.py::build_shot_reference_manifest` 对 `same_scene_cut` 镜头会在 `reference_manifest` 末尾附加虚拟连续性槽位（`asset_version_id="continuity:<role_slot>:<src_shot_id>"`、`family="continuity"`、`is_continuity_slot=True`）。原 `ScheduleProduceStagePage.tsx` 中不仅 `handleVideoPurpose`，同页全部 5 个调用 `putM4ShotBindings` 的绑定写回入口（`handleBindPromotedAssetToShot`、`handleRemoveRefFromShot`、`handleVideoPurpose`、`handleReplaceRefOnShot`、`handleUploadAndBindForShot`）均直接遍历 `shot.reference_manifest` 提交，遇到 `same_scene_cut` 镜头时将虚拟 ID 传给 `PUT /manual4/projects/{id}/shots/{shot_id}/bindings`，触发 404 `M4_ASSET_NOT_FOUND`。此外虚拟连续性卡片上也误渲染了替换/上传替换/移除/关键帧角色控件。
- **修复**：在 `ScheduleProduceStagePage.tsx` 现有入口内收束出单一过滤投影 `isVirtualContinuityRef` + `realBoundRefs(shot)`（并在 `client.ts` 补齐 `is_continuity_slot?: boolean` 类型），5 个写回入口统一只提交真实绑定并忽略虚拟槽位目标；同时在卡片渲染处对虚拟连续性槽位隐藏写回控件。未新增任何检查链路或接口。
- **验证**：在 `frontend/src/test/manual4MaterialImport.test.tsx` 新增回归用例，实测带 `continuity:scene_anchor` 与 `continuity:prev_tail` 的 `same_scene_cut` 镜头依次执行用途切换、绑定、替换、移除 4 类写回动作，提交 payload 均零 `continuity:*` 泄漏，且虚拟槽位无写回按钮。

### 4.2 七阶未冻结存量镜头冗余角色绑定与连续性作用域收束（三.2）
- **根因**：
  1. `services.py::build_reference_manifest` 此前仅过滤非活跃道具，未按 `shot_visible_characters` 过滤存量未冻结七阶镜头上遗留的画外 `subject` 角色绑定；
  2. 当存量未冻结镜头 `shot.spec.characters` 仍含画外角色名且清单裁掉画外 `subject` 时，不可变的 `2.23.0` 编译器会因 `spec.characters` 未匹配而报 `H3_CHARACTER_REFERENCE_MISSING`；
  3. `services.py::extract_shot_mode_inputs` 读取上一镜 `prev_visible_chars` 时仍读原始 `prev_shot_obj.spec.get("characters")` 而非 `shot_visible_characters`，存在连续性模式误判回归风险；
  4. `director/journey.py::_shot_material_problems` 仍遍历 `spec.characters`，与 `adopt_masters_to_shots` / `apply_missing_character_bindings` 口径分裂；
  5. `adopt_masters_to_shots` 与 `apply_missing_character_bindings` 以 `actor="user"/"local-user"` 调用 `set_shot_bindings`，会将存量自动绑定误标进 `explicit_reference_asset_ids`。
- **修复**：
  1. 在唯一清单装配口 `services.py::build_reference_manifest` 内按 `shot_visible_characters` 过滤冗余画外 `subject` 角色绑定（有结构化可见性声明，或无结构化声明但全部可见角色已匹配时触发，保护无结构化旧夹具）；始终无条件保护 `explicit_reference_asset_ids`、`role == "continuity_derivative"` 与 `frame_role is not None`；
  2. 新增编译期只读投影 `scope_spec_characters_for_manifest(spec, manifest)` 供 `make_render_request` 与 `director/package.py::package_readiness` 复用：不迁移、不改写数据库 `shot.spec` 与历史冻结任务，仅对齐新请求的编译输入且确保新请求 `recompile_for_provenance` 逐字节可重放；
  3. `extract_shot_mode_inputs` 的 `prev_visible_chars`、`director/journey.py::_shot_material_problems` 与 `director/package.py` 排序统一改读 `shot_visible_characters`；
  4. `set_shot_bindings` / `revise_shot_record` 支持 `mark_explicit=False`，由 `adopt_masters_to_shots` 与 `apply_missing_character_bindings` 传入，防止自动同步把存量自动绑定误升格为人工显式绑定。
- **验证**：在 `backend/tests/test_h3_native_multimodal_m1.py` 新增端到端回归用例覆盖未冻结存量裁剪、DB 零迁移、`2.23.0` 精确重放、journey 缺口一致、连续性 `prev_visible_chars`、连续性/关键帧保护与人工显式绑定保护。

### 4.3 视频用途 UI 展示与实际执行行为一致性核查（三.3）
- **根因**：`director/prompt_revisions.py::_reference_purpose` 原文案为 `动作与步态参考（外观与场景仍按本镜素材）`，前端三处选择器（`AssetsWorkspace.tsx`、`ShotPanel.tsx`、`ScheduleProduceStagePage.tsx`）仅写 `动作与步态 / 运镜与节奏 / 群体运动`，易误导用户以为 H3 支持硬隔离动作、运镜与原视频内容。
- **修复**：统一修正 4 处展示与提示文案：
  - `prompt_revisions.py::_reference_purpose` 改为 `整帧视频参考（用途标注：…；H3 会整体参考原视频画面与运动，不硬隔离动作/运镜）`；
  - `AssetsWorkspace.tsx`、`ShotPanel.tsx`、`ScheduleProduceStagePage.tsx` 下拉选项、占位符、tooltip 与保存提示统一标明为「整理/用途标注（整帧参考，H3 无法硬隔离动作、运镜或主体外观）」。

### 4.4 字段、提示词修订、参考装配与冻结合同残余耦合核查（三.4）
- 已逐文件复核 `b3f1d103..832f7bc8` 全部 33 个源码/测试文件：
  - `reference_signature` 已去除 `reference_purpose` 耦合；
  - `build_reference_manifest` 已去除从 `asset.provenance`/`tags` 隐式注入 `ReferenceManifestItem.role` 的耦合；
  - 四阶 `manual4/prompts/service.py::manifest_digest` 经核实仅对 `asset_version_id / sha256 / use_as / role_label / h3_label / ordinal` 求哈希，不耦合 `reference_purpose` 字段；
  - `explicit_reference_asset_ids` 空值自动省略，历史 JSON 零迁移；
  - Copilot 契约与知识清单 `--check` 零漂移通过（`app=2.2.0 actions=40 knowledge=22 discovered=478`）。

---

## 5. 修改文件清单（16 个源码/测试文件 + 本验收报告）

| 范围 | 文件 | 变更摘要 |
|---|---|---|
| M1 编译器与导演提示词 | `backend/shine/h3/compiler.py` | 明确 `2.23.0` 正式默认、`2.24.0` 仅历史兼容/重放边界 |
| | `backend/shine/agents/crew_prompts.py` | 移除导演自动引入动作/运镜参考视频的提示引导 |
| | `backend/shine/foundation/h3_references.py` | 澄清 `video_reference_purpose` 仅作标注元数据与 `2.24.0` 重放 |
| M1/M2 七阶装配与作用域 | `backend/shine/services.py` | 回退视频用途自动注入 `item.role`；新增存量未冻结画外角色过滤与编译期只读作用域对齐；修复 `prev_visible_chars` 与 `mark_explicit=False` |
| | `backend/shine/materialprep/service.py` | `adopt_masters_to_shots` 传 `mark_explicit=False` |
| | `backend/shine/director/journey.py` | `_shot_material_problems` 统一读 `shot_visible_characters` |
| | `backend/shine/director/package.py` | 排序与 `package_readiness` 统一对齐 `shot_visible_characters` / `scope_spec_characters_for_manifest` |
| | `backend/shine/director/prompt_revisions.py` | 回退 `reference_signature` 去耦；修正 `_reference_purpose` 视频整帧参考诚实文案 |
| M2 前端写回与 UI 一致性 | `frontend/src/manual4/api/client.ts` | `reference_manifest` 补充 `is_continuity_slot?: boolean` |
| | `frontend/src/manual4/pages/ScheduleProduceStagePage.tsx` | 全部 5 个绑定写回入口统一过滤虚拟连续性槽位、隐藏虚拟槽位写回控件、更新诚实视频标注提示 |
| | `frontend/src/asset-center/AssetsWorkspace.tsx` | 更新导入视频用途标注选项与 tooltip 诚实说明 |
| | `frontend/src/components/ShotPanel.tsx` | 更新视频绑定角色占位符、tooltip 与 datalist 诚实说明 |
| 专项与回归测试 | `backend/tests/test_crew_prompt_contract.py` | 断言导演提示词不含自动引入动作/运镜视频引导 |
| | `backend/tests/test_h3_native_multimodal_m1.py` | 新增存量未冻结画外角色裁剪、连续性、显式保护与视频文案诚实性测试 |
| | `backend/tests/test_h3_native_multimodal_m2.py` | 核验默认 `2.23.0` 不受用途标签影响、`2.24.0` 仍可重放、不注入 `item.role`、不污染 `reference_signature` |
| | `frontend/src/test/manual4MaterialImport.test.tsx` | 新增四阶 `same_scene_cut` 虚拟连续性槽位写回过滤全覆盖测试 |
| 验收交付 | `docs/ACCEPTANCE_20261208_H3_ARTISTIC_ROLLBACK.md` | 本收尾与验收报告 |

无依赖变更、无锁文件变更、无 Alembic migration 新增、无新数据库表/引擎/Agent/开关/门禁。

---

## 6. 三原则架构纪律核验

- **一套事实**：七阶画内可见性由 `asset_identity.py::shot_visible_characters` 唯一投影，`_land_shot`、`adopt_masters_to_shots`、`apply_missing_character_bindings`、`build_reference_manifest`、`extract_shot_mode_inputs`（含前镜）、`director/journey.py::_shot_material_problems`、`director/package.py` 与 `derive_shot_inspection` 全部共读这同一事实；四阶真实绑定过滤收束于 `ScheduleProduceStagePage.tsx` 单一 `isVirtualContinuityRef` / `realBoundRefs`。
- **一个裁决**：`H3PromptCompiler`（默认 `2.23.0`）保持唯一提示词裁决口，`h3/mode_policy.py` 保持唯一模式裁决口，`foundation/h3_references.py::validate_reference_media_durations` 保持唯一音视频时长合同裁决口；未新增任何负面词规则、策略开关、预审门禁或检查链路。
- **一个执行者**：七阶与四阶流水线保持独立，共享素材中心、H3 图编译与全局 GPU 租约执行底座；不迁库、不重写历史冻结任务与成片。

---

## 7. 专项测试与最终全量回归结果

| 阶段 / 检查项 | 实际结果 | 证据 / 备注 |
|---|---|---|
| M1 专项后端测试 | **7 模块、113 PASS、0 FAIL** | `test_h3_native_multimodal_m1/m2`、`test_crew_prompt_contract`、`test_director_convergence_m2`、`test_fl2va_f1`、`test_physical_continuity_m3`、`test_style_lora_assembly` |
| M2 专项后端 + 前端 + TSC | 后端 **9 模块、92 PASS**；前端 **2 模块、36 PASS**；`tsc --noEmit` exit 0 | 覆盖 `manual4MaterialImport`、`assetsWorkspace`、`test_offline_e2e`、可见性与道具/同场景切镜 |
| M3 集成 + 静态 + 契约 + 迁移 | `ruff check backend/shine backend/tests` **0 错误**；Copilot contracts & knowledge `--check` **PASS**（`app=2.2.0 actions=40 knowledge=22 discovered=478`）；`git diff --check` **PASS**；隔离 Alembic `upgrade head` / `current` = `f180f0010010 (head)`；`test_workspace_hygiene` / `test_v13_migrations` / `test_film_crew` / `test_p4_production` 全部 PASS；31 版历史编译器逐字节重放摘要 `a3ce8372...` PASS | `basetemp` 已随竣工清理移除 |
| **最终后端 8 分片全量回归** | **8/8 分片 exit 0；374 模块、4,659 项用例、0 失败标记**（墙钟 **847.8s**） | `<测试根>/acceptance/20261208-h3-artistic-rollback/evidence/backend-shards.log`（`chunk-0`~`chunk-7` 全部 `clean`；注：`run_backend_shards.ps1` 清理旧目录时因 `shards-relayvsr-20261207-090129` 字典序大于 `shards-20261208-104031-367` 保留了前者，本轮完整汇总输出已留存在 `backend-shards.log`） |
| **最终前端全量回归与构建** | **112 文件、596 PASS、0 FAIL**（171.02s）；`tsc --noEmit` exit 0；`npm run build` exit 0（1.67s） | `frontend-vitest.log`、`frontend-tsc.log`、`frontend-build.log` |

---

## 8. RTX 5080 隔离环境同参真实 A/B 实拍对照

### 8.1 实验协议与参数一致性
- **硬件与权重**：本机 RTX 5080 16GB，复用规范安装的既有 INT8 Ref2VA 权重（零下载、零 mock），经隔离栈原产品 API（`127.0.0.1:8158`）→ 原四阶 Worker → 受管 H3（全局 GPU 租约串行互斥）执行。
- **固定参数**：与上一轮完全一致 —— `variant_id="h3-ref2va-int8-convrot"`、`accelerator_id="pdd8"`、672×384（`resolution_scale=0.5`）、24 FPS、`motion_lora_preset="none"`、`second_pass=False`、`upscale=False`、单镜 Run（`ordinal=0`，实测 `RandomNoise.noise_seed` 精确命中 77 / 1234）。
- **固定素材**：直接复用上一轮完全同字节 SHA-256 的隔离夹具（`hero` `ab67d8b0af45...`、`female` `7f80a219387f...`、`plain` `268c6ee35193...`、`study` `ce9fb0808c17...`、`motion` `ef2dd87f06c6...`），全部走素材中心上传 → QC → 晋升 → 授权 → 四阶采纳正式链路。

### 8.2 4 组实拍工程回执（`rollback-ab-summary.json`）

| 样本 Key | 默认编译器 | Seed（实测） | VHS 视频槽 | 提示词 SHA（前 12 位） | 相对上轮对照 | 墙钟(s) | 峰值显存(MiB) | 图/正文/产物/解码 | 输出 MP4 SHA-256（前 12 位） |
|---|---|---|---|---|---|---|---|---|---|
| `RB_B1_default_s77` | `2.23.0` | 77（`[77]`） | `False` | `3029b49f3cf0` | 回退为 `2.23.0` 无视频默认路径（对照劣化 `B1_B_s77`） | 136.22 | 15442 | True / True / True / 0 | `475a8d8922c7` |
| `RB_B1_explicit_vid_s77` | `2.23.0` | 77（`[77]`） | `True` | `4b564fc6362a` | 显式绑定带 `motion_reference` 标注视频，与无标注 `2.23.0` 提示词 **100% 相同** | 209.77 | 15464 | True / True / True / 0 | `89ce7b8fef80` |
| `RB_A2_default_s1234` | `2.23.0` | 1234（`[1234]`） | `False` | `e8944c2a54c2` | **提示词与输出 MP4 均与上轮 `2.23.0` 基线 `A2_A_s1234` 逐字节一致**（对照劣化 `B2_B/B3_B_s1234`） | 179.14 | 15496 | True / True / True / 0 | **`88dcf480d3d2`**（同 `A2_A_s1234`） |
| `RB_A3_scoped_s77` | `2.23.0` | 77（`[77]`） | `False` | `f02369bef764` | **提示词与输出 MP4 均与上轮 `2.23.0` 最小参考基线 `A3_B_s77` 逐字节一致** | 127.47 | 15399 | True / True / True / 0 | **`5ca5ed4b00b6`**（同 `A3_B_s77`） |

所有 4 组产物均为 672×384 @ 24fps，实测时长 4.458s（4s 目标）与 6.583s（6s 目标），`active_or_pending_leases = 0`。

### 8.3 5 帧静态联系表抽样观察（非连续动态审片，非人类盲评）
证据路径：`<测试根>/acceptance/20261208-h3-artistic-rollback/evidence/contact-sheets/<key>.jpg`。

- **`RB_B1_default_s77`**：5 帧均为单名未戴头盔、束发髻、着铁灰甲与暗红披风的男性骑手骑深棕马向右行进，背景为一致的荒漠土墙、城建与暗色竖旗，马蹄与人物完整入画；**完全无** `B1_B_s77` 中的头盔骑手与前景额外持刀士兵污染，恢复至原稳定基线形态。
- **`RB_B1_explicit_vid_s77`**：人工显式绑定不匹配骑兵视频时，通过 `VHS_LoadVideo` 正常执行出片；画面仍呈现与上轮 `B1_B_s77` 高度一致的戴盔骑手与第 1–3 帧前景额外持刀士兵。该对照一方面证明**H3 原有显式视频参考能力未被破坏**且默认 `2.23.0` 不再受用途标签改写，另一方面直接再次印证 **H3 视频参考为强整帧条件、不能硬隔离动作/运镜与源内容**，支持本轮回退自动视频扩展并修正 UI 诚实提示的决策。
- **`RB_A2_default_s1234`**：与上轮 `A2_A_s1234` 逐字节一致，5 帧全程为单一自洽的室内木质书房与单名青灰长袍女性行走转身，**无**上轮 `B2_B_s1234` / `B3_B_s1234` 出现的「书房 → 雨夜街景 → 古建庭院」空间跳变退化。
- **`RB_A3_scoped_s77`**：与上轮 `A3_B_s77` 逐字节一致，5 帧均为单一无头盔束发近景男性主体，场景与细节稳定，无画外角色乱入。

### 8.4 未验证项与诚实边界（严禁填 0 冒充无发生）

| 项目 | 状态 | 说明 |
|---|---|---|
| 连续动态全片审片（滑步、闪烁、瞬间变形、纹理蠕动） | **未验证** | 仅完成 5 帧静态联系表抽样，未覆盖逐帧动态播放审片 |
| 听审（中文对白准确性、口型同步、环境声/杂音） | **未验证** | 未做人工听审或 ASR 核对 |
| 新版 VLM / ASR 真实正负校准 | **NOT_RUN / 未校准** | 本机审片运行时未就绪，且旧校准不可复用 |
| 人类盲评 | **NOT_RUN / pending_review** | 未组织人类盲评，不得宣称艺术问题已彻底解决 |
| 扩展路径（二采、LMS、RelayVSR、Motion LoRA、I2VA/FL2VA、1440p、4070/5090 硬件） | **NOT_RUN / 未在本轮复测** | 本轮严格限定为艺术劣化样本少量同参对照，不扩大实验范围 |

---

## 9. 资源释放、竣工清理与日常交还回执

1. **隔离栈释放**：调用 `scripts/stop_shine.py --data-dir <测试根>/acceptance/20261208-h3-artistic-rollback/data`（exit 0），全部隔离进程（API/Web/Supervisor/双线 Worker）停止；端口 `8158 / 5188 / 8798 / 8198 / 8298` 无监听；隔离库 `resource_leases` 活动/待对账租约数为 **0**；GPU 显存释放至空闲 14,201 MiB（`stop-isolated-stack.log`）。
2. **竣工清理（`scripts/clean_test_workspace.py --work-root <测试根>`）**：
   - 先演练（`cleanup-dry-run.log`）后执行 `--apply --prune-links`（`cleanup-apply.log`），逐条一致：**共删除 613.0 MiB，错误 0 个**（清除本轮隔离 `data/` 与 `manual/20261208-h3-artistic-rollback/`）；
   - 清理后复核（`cleanup-post-check.log`）：可删 **0.0 MiB**；本轮保留 `evidence/` 真实占盘 **8.6 MiB**；测试根总真实分配占盘 **2,177.8 MiB（2.13 GiB）**。超出 2.0 GiB 预算的 0.13 GiB 均来自历史 40+ 轮按规保留的 `evidence/` 目录及既有保护目录（`backup-v2-p0-20261120`、`真机整备 20261118` 等），未经用户裁定未予删除。
3. **日常入口与配置交还复验（`daily-handback-verify.json`）**：
   - 仓库 `.env` SHA-256 核验一致：`931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`。
   - 调用默认日常入口 `scripts/start_shine.ps1`（未传 `-DataDir`，解析到 `<日常数据目录>`）：启动 exit 0，API `127.0.0.1:8000/health` 返回 200（`Code identity: git:832f7bc8+改动`，`schema_revision: f180f0010010`），Web `127.0.0.1:5173/` 返回 200，Supervisor 端口 8790 监听；只读核对日常库完整保留 **15 个七阶作品**（示例：`dbaff344...`、`ce3f7364...`、`e2e2139c...`）与 **8 个四阶作品**，活动 GPU 租约为 **0**。
   - 复验完成后通过 `scripts/stop_shine.py --data-dir <日常数据目录>` 安全停机（exit 0），全部日常与隔离端口均无监听（`ports_listening_after_stop = 0`）。
4. **Git 交付边界**：仅显式 `git add` 本轮 16 个修改文件与本验收报告并在本地 `main` 完成提交，保留用户既有未跟踪文件（`.tmp-facts/`、`docs/HANDOFF_20261205_STORYBOARD_BLOCKED.md`），**未推送远端 `main`**。
