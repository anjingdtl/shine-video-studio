# 验收报告：H3 实测防踩坑体系内化（Phase P0–P2 / `shine-h3-compiler/2.14.0`）

- **日期**：2026-12-01
- **基线提交**：`origin/main` @ `f5dafb14`（`shine-h3-compiler/2.13.0`）
- **规格依据**：`docs/plan_20261201_h3_antipitfall_p0_p2.md`、`AGENTS.md` §1 三原则（一套事实、一个裁决、一个执行者 + 三条禁令）
- **交付范围**：Phase P0 → Phase P1 → Phase P2 全部离线实现、单测、全量 8 分片回归、Copilot 契约复核、Ruff 静态检查，以及本机 RTX 5080 真实 GPU 3 风格 9 镜（`0.7x` `928×544`、`8s`、`pdd8`、无二采、无 2X，含 9 份真实 Qwen-Image 素材生成）对照组实测与人工视觉抽帧核验。

---

## 1. 全局红线与产品不变量核验

| 红线 / 不变量 | 核验结论 | 证据来源 |
| :--- | :---: | :--- |
| 零 UI 改动、零新表/平行状态、零 `StyleBible` 字段改动 | **通过** | `git status --short` 无任何 `frontend/`、Alembic 迁移或 `StyleBible` 字段改动 |
| Ref2VA 唯一模式不变（`shine-ref2va-only/1.0`） | **通过** | 未触碰 `backend/shine/h3/mode_policy.py`；全量图编译器与单测通过 |
| 2.13.0 导演风格仅作用于出图（image-only）与 `non_diegetic_music = N/A` | **通过** | `test_director_style_image_only_v213.py`、`test_h3_antipitfall_p0_v214.py` 全绿 |
| 历史编译器 `<= shine-h3-compiler/2.13.0` 逐字节 100% 不变 | **通过** | `REPLAY_VERSIONS`（`<= 2.9.0`）、`2.10.0`、`2.11.0`、`2.12.0`、`2.13.0` 黄金哈希与 `recompile_for_provenance` 回放全绿 |
| `manual4` 四阶独立流水线零破坏 | **通过** | `backend/tests/manual4/` 全部测试模块全绿 |
| 影艺技能版权与安全合规（原创、单文件 `< 8KB`、无 `https?://`、无 shell 命令、SHA-256 钉死） | **通过** | `CinemaSkillRegistry().load_all(strict=True)` 零错误 |
| Copilot 契约与知识索引一致性 | **通过** | `generate_shine_copilot_contracts.py --check` 与 `generate_copilot_knowledge.py --check` 双通过（`app=2.2.0 actions=40 knowledge=22 discovered=466`） |
| 仓库卫生与日常配置基线（`.env` 未改动） | **通过** | `test_workspace_hygiene.py` 全绿；`.env` SHA-256 与开工基线一致 |

---

## 2. 分 Phase 改动清单与净代码行数

### Phase P0：文学源头防坑 + 可插拔技能无感分流 + `compiler 2.14.0` 与审校护栏

- **业务 / 配置改动（净 +513 行）**：
  - `backend/shine/literary/drama.py`（+56 / -0）：新增 `filmability_iron_rules_guidance()`（4 条可拍性铁律单一事实源）；`check_drama_scene()` 新增非阻断 L0 巡检 `CROSS_BATCH_REFERENCE_DETECTED` 与 `BEAT_ACTION_OVERLOAD`。
  - `backend/shine/agents/crew_prompts.py`（+7 / -1）：`drama_screenwriter_prompt()` 接入 `filmability_iron_rules_guidance()`。
  - `backend/shine/agents/cinema_skills.py`（+65 / -5）：`derive_task_tags()` 自动派生 `combat`、`vfx`、`orbit`；`select_skills_for_role()` 门控并加权专精参考，纯文戏零命中、零 token 增量。
  - `config/cinema_skills/observable-action-performance/references/action-causality-and-choreography.md`（新建 +18，原创 `Shine-Original`）：固化物理因果四步、破坏镜像、放大招四拍、慢动作“慢下来但仍在推进”、去精细手指数。
  - `config/cinema_skills/motivated-camera-and-composition/references/h3-camera-variable-discipline.md`（新建 +16，原创 `Shine-Original`）：固化 H3 运镜变量纪律与正向镜头表达。
  - `config/cinema_skills/physical-continuity-and-anti-glitch/references/common-h3-continuity-anomalies.md`（+4 / -0）：补充泛称漏回指、跨批引用、持续附属物后镜漏点名、5s 动作超载 4 项检查。
  - `config/cinema_skills/manifest.json`（+23 / -1）：更新 tags、references 与受影响文件的规范化 SHA-256。
  - `backend/shine/foundation/h3_audio.py`（+230 / -0）：新增全仓唯一正向清洗函数 `sanitize_h3_camera_and_motion_text()`、`strip_h3_markdown_formatting()` 与检测函数 `find_h3_antipitfall_findings()`。
  - `backend/shine/h3/compiler.py`（P0 部分 +114 / -12）：升版 `shine-h3-compiler/2.14.0`，接续 `LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION` / `LEGACY_2130_VERSIONS` 与 `antipitfall_v214` 门控；接入镜头句正向清洗、非手持道具“底面贴合 + 正下方接触影”、描述式环境规范化、单人横向跟踪单主体排他锚句、最终 `**` 剥离。
  - `backend/shine/h3/spec_review.py`（+10 / -1）：注册 `H3_FORMATTING` / `H3_SELF_CONTAINED` / `H3_NEGATION` / `H3_SUBJECT_BACKREF` / `H3_INTERNAL_TOKEN`（全为 `warning`）并在 `review_h3_prompt()` 调用 `find_h3_antipitfall_findings()`。
- **测试改动（净 +441 行）**：
  - `backend/tests/test_h3_antipitfall_p0_v214.py`（新建 +425）
  - 12 个既有测试文件中的 `COMPILER_VERSION` 哨兵更新及 `test_posture_and_prop_grounding_v212.py` 2.12.0/2.14.0 双版本对照（+33 / -17）

### Phase P1：拍摄素材防线 + 成片高信噪比质检门禁

- **业务 / 契约改动（净 +610 行）**：
  - `backend/shine/materialprep/image_prompts.py`（+37 / -2）：道具生图默认“一图单态”约束、长柄/手持器物 `grip -> guard -> blade -> tip` 结构次序、大型附属物相对人体尺度参照。
  - `backend/shine/materialprep/catalog.py`（+99 / -0）：同步 `catalog_prompt()` 道具单态/结构/尺度约束；新增 `normalize_layout_regions()` 与 `assess_reference_source_drift()`（视频抽帧回灌非阻断提示）。
  - `backend/shine/schemas.py`（+7 / -3）：`ReferenceManifestItem` 新增可选 `layout_regions`（`None` 时序列化省略，零历史哈希漂移）；`TechnicalCheck.status` 允许 `"warning"`。
  - `backend/shine/services.py`（+4 / -0）：`build_reference_manifest()` 透传规范化 `layout_regions`。
  - `backend/shine/h3/compiler.py`（P1 部分 +45 / -0）：`2.14.0+` 自动将多分区双态道具图拆分为带 `LEFT` / `RIGHT` 方位锚定的独立 `<Subject K>`。
  - `backend/shine/quality/basic_review.py`（+377 / -2）：接入且仅接入 4 项高信噪比开关量检测（`opening_frame_jump`、`baked_in_letterbox`、`orbit_loop_closure_corr`、`duplicate_face_filtered`），不含任何 Hough 倾角或全局帧差抖动启发式。
  - `backend/shine/quality/gates.py`（+60 / -12）：`_technical_gate()` 与 `_final_gate()` 聚合高信噪比告警，并在起手跳帧、轻度构图偏差或偶发双脸异常时附带 `recommended_action = "reseed_first"`。
  - `backend/shine/support/generated/copilot_contracts.json`（+1 / -1）与 `backend/shine/support/knowledge_manifest.json`（+1 / -1）：通过官方生成器重新生成以同步 `api_schema` 摘要。
- **测试改动（净 +327 行）**：
  - `backend/tests/test_h3_antipitfall_p1_material_and_qc.py`（新建 +327）

### Phase P2：专用 H3 运镜/搏斗 LoRA 意图路由 + `motion-context` 偏移底座

- **业务 / 配置改动（净 +498 行）**：
  - `config/h3_motion_lora_presets.json`（新建 +92）：受管专用 H3 运镜/搏斗 LoRA 意图台账（`orbit_360`、`crash_zoom`、`dutch_angle`、`combat_melee`、`combat_weapon`），显式拉黑通用 Jojocodex（`camera_motion_h3_lora_v1_3000_pruned`）。
  - `backend/shine/comfyops/loras.py`（+200 / -0）：新增 `h3_motion_lora_presets()`、`extract_safetensors_trigger_caption()`（读取 `__metadata__.ss_tag_frequency`）与 `resolve_h3_motion_loras()`（未安装静默降级原生 H3，严格正交于 2.13.0 导演图像风格）。
  - `backend/shine/comfy/graph_compiler.py`（+172 / -2）：新增 `MotionLoraSpec`、`validate_motion_lora_specs()`（禁止通用 Jojocodex，支持 `dutch_angle` 权重 `2.0` 与三阶精确叠加顺序）并在 `compile_ref2va_workflow()` 串联 `LoraLoaderModelOnly`；`motion_loras=()` 时图哈希与 `execution_identity()` 字节零变化。
  - `backend/shine/h3/compiler.py`（P2 部分 +36 / -0）：新增纯函数 `apply_motion_context_offset(timestamp_s, *, segment_index, overlap_frames=22, fps=24.0, motion_context_enabled=True)`（首段 `0.0s`，第 2 段起 `+0.917s`，受 `<= 15.0s` 边界保护，默认不干扰单镜编译）。
- **测试改动（净 +163 行）**：
  - `backend/tests/test_h3_antipitfall_p2_motion_lora_and_offset.py`（新建 +163）

---

## 3. 离线验证与全量回归结果

1. **Phase P0 门禁回归**：20 模块 / 233 用例全绿 + `ruff check backend` 0 错误。
2. **Phase P1 门禁回归**：6 模块（含 P1、P0、`test_image_prompt_v6_alignment.py`、`test_material_prompt_carryover.py`、`test_basic_review.py`、`test_quality_gates.py`）全绿 + `ruff check backend` 0 错误。
3. **Phase P2 扩展定向回归**：21 模块 / 382 用例全绿（覆盖 P0/P1/P2、LoRA 装配、图编译器、2.13.0 图像风格收敛、全部历史编译器回放、`test_workspace_hygiene.py`、`test_film_crew.py`、`test_offline_e2e.py`）+ `ruff check backend` 0 错误。
4. **全量后端 8 分片并行回归**（`run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8`，345 测试文件，归档 `<测试根>\shards-20261201-205122-194\`，总耗时 765.5s）：
   - `chunk-0` ~ `chunk-5`（6/8 分片）首次即全部 clean（exit 0）。
   - `chunk-6`（1 例）与 `chunk-7`（2 例）检出 3 例均源于 `schemas.py` 扩展后 Copilot `api_schema` 契约摘要待刷新（`test_support_copilot_v3.py::test_p1_knowledge_manifest_is_bound_by_the_build_script`、`test_support_copilot_v21.py::test_contract_check_passes_on_the_committed_build`、`test_support_copilot_v21.py::test_build_endpoint_reports_real_identity`）。
   - 在隔离 `SHINE_DATA_DIR` 下重新运行官方生成器后，`--check` 双通过，复跑 `test_support_copilot_v21.py`（41 用例）+ `test_support_copilot_v3.py`（27 用例）+ P0/P1/P2 核心回归共 10 模块 / **214 用例 100% 全绿**，`ruff check backend` 0 错误。
5. **竣工清理核对**：
   - 本轮临时 `manual\20261201-h3-antipitfall-*` 与失败分片 `bt-*` 已全部清理。
   - `scripts/clean_test_workspace.py --work-root <测试根>` 演练输出：`删除 0.0 MiB，错误 0 个`。

---

## 4. 真机 GPU 3 风格 9 镜对照组实测结果

- **运行环境与隔离口径**：
  - GPU：NVIDIA GeForce RTX 5080（16,303 MiB VRAM）；隔离数据目录 `<测试根>\acceptance\20261201-h3-antipitfall-9shot\data`，隔离运行配置 `<测试根>\acceptance\20261201-h3-antipitfall-9shot\data\runtime.env`（日常数据目录与仓库 `.env` 全程零触碰，`.env` SHA-256 核验不变）。
  - 统一渲染规格：`0.7x` 分辨率（`928×544`、`24fps`）、单镜 `8.0s`（192 帧）、`generation_mode = Ref2VA`、`model_variant_id = h3-ref2va-int8-convrot`、`accelerator_id = pdd8`、`second_pass.enabled = False`（无二采）、`upscale.enabled = False`（无 2X）、`style_loras = []`、`compiler_version = shine-h3-compiler/2.14.0`。
  - 9 份母图素材全部由受管 Qwen-Image 真实生成并晋升锁定（角色/道具 `1024×1024`，场景 `1024×576`；B/C 组道具使用 P1 `image_prompts.compose("prop", ...)` 模板）。
- **已入库抽帧拼图与脱敏指标**：
  - [materials_3styles_grid.jpg](../evidence/20261201-h3-antipitfall-v214/materials_3styles_grid.jpg)
  - [videos_9shots_open_mid_end.jpg](../evidence/20261201-h3-antipitfall-v214/videos_9shots_open_mid_end.jpg)
  - [videos_group_A_wong-kar-wai.jpg](../evidence/20261201-h3-antipitfall-v214/videos_group_A_wong-kar-wai.jpg) / [videos_group_B_john-woo.jpg](../evidence/20261201-h3-antipitfall-v214/videos_group_B_john-woo.jpg) / [videos_group_C_hayao-miyazaki.jpg](../evidence/20261201-h3-antipitfall-v214/videos_group_C_hayao-miyazaki.jpg)
  - [comparison_9shot_report.json](../evidence/20261201-h3-antipitfall-v214/comparison_9shot_report.json)

### 4.1 9 镜真机技术指标与 P0/P1/P2 契约实测表

| 镜头 | 导演风格 | 验证场景 | 尺寸 / 时长 / 帧数 | 全帧解码 | 音频（mean / max dB） | 耗时 | `spec_review` 告警 | 2.14.0 关键注入 | `opening_frame_jump` MAD | `baked_in_letterbox` | 门禁告警 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- | :---: | :---: | :---: |
| `A1` | `wong-kar-wai` | 静机位文戏（正向镜头清洗） | `928×544` / `7.999s` / 192 | 通过 | `-42.3 / -20.5` | `220.5s` | 0 | 裸否定正向化 | `1.650` (pass) | `0.0` (pass) | 无 |
| `A2` | `wong-kar-wai` | 单人横移跟拍 | `928×544` / `7.999s` / 192 | 通过 | `-43.4 / -17.6` | `191.1s` | 0 | `solo_anchor=True` | `6.961` (pass) | `0.0` (pass) | 无 |
| `A3` | `wong-kar-wai` | 道具接地接触影 | `928×544` / `7.999s` / 192 | 通过 | `-47.2 / -30.4` | `221.7s` | 0 | `contact_shadow=True` | `0.907` (pass) | `0.0` (pass) | 无 |
| `B1` | `john-woo` | 低机位拔剑起势 | `928×544` / `7.999s` / 192 | 通过 | `-27.5 / -9.0` | `205.9s` | 0 | P1 长柄道具结构母图 | `1.334` (pass) | `0.0` (pass) | 无 |
| `B2` | `john-woo` | 四步因果劈斩 | `928×544` / `7.999s` / 192 | 通过 | `-21.7 / -1.4` | `206.8s` | 0 | 四步因果 + 破坏镜像 | `1.156` (pass) | `0.0` (pass) | 无 |
| `B3` | `john-woo` | 持剑单人横移 | `928×544` / `7.999s` / 192 | 通过 | `-35.6 / -12.3` | `181.1s` | 0 | `solo_anchor=True` | `4.823` (pass) | `0.0` (pass) | 无 |
| `C1` | `hayao-miyazaki` | 晴空静机位文戏 | `928×544` / `7.999s` / 192 | 通过 | `-49.2 / -33.7` | `200.7s` | 0 | 正向镜头清洗 | `3.848` (pass) | `0.0` (pass) | 无 |
| `C2` | `hayao-miyazaki` | 奇观光效四拍 | `928×544` / `7.999s` / 192 | 通过 | `-33.5 / -15.7` | `383.5s`* | 0 | 四拍奇观 + 人体尺度锚 | `5.395` (pass) | `0.0` (pass) | 无 |
| `C3` | `hayao-miyazaki` | 接地与单人横移 | `928×544` / `7.999s` / 192 | 通过 | `-46.2 / -13.7` | `197.5s` | 0 | `solo_anchor=True` + `contact_shadow=True` | `6.430` (pass) | `0.0` (pass) | 无 |

> 注：9 镜均满足 `compiler_version == "shine-h3-compiler/2.14.0"`、`non_diegetic_music == "N/A"`、视频提示词不含 `"Director style:"`（2.13.0 出图收敛守恒）。`C2` 耗时包含 `C1` 结束后对空闲渲染器租约做官方 `managed-processes/release` 对账等待。`orbit_loop_closure_corr`（非 `orbit_360` 镜头）与 `duplicate_face_filtered`（本轮离线质检脚本未挂载外部人脸检测器）按 P1 契约诚实记为 `skipped`；VLM/ASR 审片本轮**未运行**，故技术通过不代表人工艺术终审通过。

### 4.2 抽帧视觉复核结论（实事求是记录）

- **正向验证成立的要点**：
  1. **9 镜 100% 无黑边、无开场崩帧**：`baked_in_letterbox` 实测全 `0.0`，`opening_frame_jump` MAD 实测 `0.907–6.961`（远低于 35.0 阈值）。
  2. **P0 单人横移排他句生效**：`A2`、`B3`、`C3` 三个单人横向跟拍镜头全程保持单主体，未出现多余人物或双脸重影。
  3. **P0 道具接地与接触影生效**：`A3`（怀表平放湿石台面）与 `C3` 首帧（铜灯平放石凳）均呈现自然接触影与贴合，无悬空。
  4. **P1 道具结构与单态母图生效**：3 组道具母图均为干净单一状态白底图，B 组玄铁长剑的缠柄—护手—暗铁直刃结构清晰；B1/B2 持械与挥劈—木屑飞溅—木柱断裂—落水溅花因果链路完整；3 组场景母图均严格无人。
- **实测暴露的问题与如实记录**：
  1. **组 C（`hayao-miyazaki`）全组呈写实/写实 CG 质感而非 2D 赛璐璐动画**：核查隔离库冻结的 `StyleBible` 快照确认 `film_type = None`（测试脚本仅调用了 `director-style/apply-draft`，未显式将 `StyleBible.film_type` 设为 `"animation"`），因此未触发 `h3/film_type.py` 动画合同与 2D 赛璐璐介质描述，Qwen-Image 生成了日光写实参考图，H3 按 Ref2VA 参考图最高霸权忠实复现了写实质感。
  2. **单镜局部物理/结构瑕疵**：`B2` 末帧木柱断口上段短暂悬停画面顶部且剑身略变细；`C1` 长杆铜灯变形为弯钩挂灯；`C2` 首帧灯头局部遮挡人脸且长杆缩短；`C3` 第 1→2 帧区间出现硬切跳景（但后续横移单人连贯）。
  3. **运行时生命周期现象**：在组 B 结束释放与 `handoff_idle` 之间、以及 `C1` 完成后，隔离栈先后出现 2 次已停/空闲渲染器租约转入 `RECONCILE_REQUIRED` 阻滞后续排队，通过官方 `POST /api/v1/setup/managed-processes/release` 对账释放后恢复（非本轮 P0–P2 改动引起，属既有 `handoff_idle` 并发竞态，已如实记档）。

### 4.3 停服与留档状态

- 隔离测试栈（API / Worker / Web / Supervisor）与受管 ComfyUI 已通过官方 `managed-processes/release` 与 `scripts/stop_shine.py --data-dir ...` 优雅停止，GPU 显存回落至 `1,769 / 16,303 MiB`，仓库 `.env` SHA-256 核验与开工基线完全一致。
- 按用户要求，本轮 `<测试根>\acceptance\20261201-h3-antipitfall-9shot\` 下全部 9 份实测素材 PNG、9 条实测 MP4 视频及对比拼图均**原样保留，未作清理**，待用户审看后再行处理。
