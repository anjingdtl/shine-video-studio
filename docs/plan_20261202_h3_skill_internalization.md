# Shine Video Studio — 社区 H3 Skill 增量内化与双流水线对齐（P1–P2 / `compiler 2.17.0`）建设方案

- **文档版本**：V1.0（2026-12-02，已完成 `AGENTS.md` §1 三原则对抗性审查）
- **基于远端仓基线**：`origin/main` @ `a2301792`（`2026-12-02 fix(manual4): improve material generation and prompt freezing`；当前 `COMPILER_VERSION = "shine-h3-compiler/2.16.0"`）
- **最高依据**：`AGENTS.md` §1 三原则（一套事实、一个裁决、一个执行者）与三条禁令
- **外部经验参考来源**：
  - `AI-KSK/aiksk-minimax-h3-local-prompt`（双人攻防站位与武器归属锁定、`<Subject N>`/`<Picture N>` 语义收敛、LoRA 触发词解耦）
  - `unknowlei/minimax-h3-opencode-skills`（仅摘取 `minimax-h3-prompt-reviewer` 的无损体检与格式修复思路）
  - `swan7-py/MiniMax-H3-Skills-Local`（仅摘取 `h3-camera-motion-lib` 双人关系机位边界与实测运镜坑点，补齐专用 LoRA 生产入口）
  - `kuronzzhan-droid/minimax-h3-prompt-skill`（DynamicVRAM 锁页内存报错 `HostBuffer.read_file_slice failed` 分类、R2V 格式断言补漏）
  - `benjiyaya/Minimax-H3-Prompt-AgentSkill`（仅摘取剪辑触发条件、画外音闭嘴约束与 `manual4` 极简大纲下的安全 3 维补缺边界）
  - **合规声明**：所有入库文本、规则与代码均为 Shine 原创重写（`Shine-Original` / `Apache-2.0`），不原样拷贝任何外部仓库文件，影艺技能文件保持单文件 `< 8KB`、无外部 URL、无 shell 命令、SHA-256 钉死。

---

## 0. 必须死守的产品不变量（全程零破坏）

1. **文学流程零触碰**：不改动 `backend/shine/literary/drama.py`、Literary V5.1、`StoryMemorySnapshot`、`expected_exit_state` 及 Chunked Shotboard V1 既有逻辑与合同。
2. **零新增 UI 负担**：不新增全局“文戏/武戏”开关，不向 `StyleBible` 追加字段，不给 `manual4` 增加繁杂的维度复选框。
3. **Ref2VA 唯一模式不变**：严格遵守 `backend/shine/h3/mode_policy.py`（`shine-ref2va-only/1.0`），绝不引入 T2VA/I2VA/FL2VA 旁路。
4. **既有风格与音频不变量**：保持角色参考图至上、导演风格仅作用于出图（`2.13.0` image-only）、手建镜头中性英文摄影投影（`2.16.0`）、原生非剧情配乐默认锁定 `non_diegetic_music = N/A`。
5. **历史编译器逐字节回放**：`<= shine-h3-compiler/2.16.0` 所有历史版本与黄金哈希输出 100% 不变；仅当本方案确需改动确定性编译文本输出时，才在 `shine-h3-compiler/2.17.0` 下门控生效。
6. **`manual4` 严格隔离与人工权威**：遵守 `test_isolation_static.py`（`manual4` 仅复用 `shine.foundation.*` 共享底座，不跨界导入七阶段 `shine.h3` 模块）；人工提示词永远是第一权威（Verbatim First），绝不在保存/导入/冻结链路静默改写或自动扩写。

---

## 1. 远端仓现状核验与真实缺口（基于 `origin/main` @ `a2301792`）

经核验最新远端源码，Shine 在 `2.14.0`～`2.16.0` 已原创内化了社区 6 个 Skill 中约 **70%** 的高价值能力（官方 `rulebook.py` SHA-256 钉死、批次自含、否定式两级闸门、正向运镜清洗、单体动作四步因果、`PackedLayout` 精确显存 `seq_len` 估算与 45k 水位 `MiniMaxLowVRAMAttention` 门控）。

当前代码里**真实存在的 4 处增量缺口**如下：

| 编号 | 真实缺口（代码级核验） | 对应参考来源 | 所属阶段 |
| :--- | :--- | :--- | :--- |
| **G1** | `backend/shine/manual4/h3/spec_review.py`（166 行）尚未接入共享底座 `shine.foundation.h3_audio.find_h3_antipitfall_findings()`，缺失 `2.14.0` 主线已有的 5 项防坑告警；且 `manual4` Stage 3 只有纯告警，缺少显式触发的无损格式修复 / 缺项补全能力 | `unknowlei` (`prompt-reviewer`) + `swan7-py` + `benjiyaya`（安全 3 维边界） | **Phase P1** |
| **G2** | `config/cinema_skills/observable-action-performance/references/action-causality-and-choreography.md` 已覆盖单体四步因果，但缺少**双人攻防站位（screen-left/right）、各自武器归属锁定、同角色多参考图 `<Subject N>` 语义收敛**；`h3-camera-variable-discipline.md` 缺少双人关系机位边界与“仅在引入新信息时切镜 / 画外音闭嘴”约束 | `AI-KSK` + `swan7-py` (`07-two-person`) + `benjiyaya` | **Phase P1** |
| **G3** | `backend/shine/comfy/vram_guard.py` 仅分类了 `torch.cuda.OutOfMemoryError`，未识别 ComfyUI DynamicVRAM 锁页内存分配失败（`HostBuffer.read_file_slice failed`），容易与真 OOM 混淆 | `kuronzzhan-droid` | **Phase P2** |
| **G4** | `ACCEPTANCE_20261202_H3_REACCEPTANCE.md` 明确记录：专用运镜/搏斗 LoRA（`config/h3_motion_lora_presets.json` + `graph_compiler.py` `MotionLoraSpec`）已有独立解析和图编译单测，但**常规 H3 生产入口尚未接入该解析器** | `swan7-py` + `AI-KSK`（LoRA 触发词解耦） | **Phase P2** |

---

## 2. `AGENTS.md` §1 三原则对抗性审查

| 三原则 / 三禁令 | 本方案的收敛设计 |
| :--- | :--- |
| **一套事实** | 防坑检测规则唯一事实源留在 `backend/shine/foundation/h3_audio.py`（`find_h3_antipitfall_findings()`），`director7` 与 `manual4` 共用同一份检测逻辑，禁止在 `manual4` 复制一套平行正则；双人攻防与机位规则唯一落点在既有 `config/cinema_skills/` 参考文件与 `manifest.json`。 |
| **一个裁决** | `vram_guard.py` 作为 ComfyUI 执行错误分类唯一裁决口，在同一错误解析链路中区分 `cuda_oom` 与 `dynamic_vram_pinned_memory`；`manual4` 提示词修复完整度分级由单一函数 `classify_m4_prompt_completeness()` 裁决。 |
| **一个执行者** | `manual4` 的格式修复/缺项补全结果统一走既有的草稿写入/版本流（`M4ManualPromptRevision`），绝不绕过版本台账或覆盖已冻结快照；专用 Motion LoRA 接入既有常规 Ref2VA 渲染请求构建入口，不另开平行渲染入口。 |
| **三条禁令自检** | 不新增全局检查开关、不新增数据库表/状态列、不新增前端平行入口；纯文戏下新增影艺技能规则零命中、零 token 增量。 |

---

## 3. 分阶段建设方案

### Phase P1：共享防坑对齐、`manual4` 无损体检修复与双人攻防/机位技能补强

#### 3.1 共享底座与 `manual4` 审校对齐（一套事实）
- **改动文件**：
  - `backend/shine/foundation/h3_audio.py`
  - `backend/shine/h3/spec_review.py`
  - `backend/shine/manual4/h3/spec_review.py`
- **具体内容**：
  1. 在 `shine/foundation/h3_audio.py` 的 `find_h3_antipitfall_findings()` 中补充 1 条低噪音巡检 `H3_VOICEOVER_LIPS`：当文本出现 `off-screen narrator` / `off-screen voiceover` 且同句/邻句未包含闭嘴约束（如 `lips remain` / `mouth closed`）时，给出 `warning` 提示补充 `while his/her lips remain completely closed`。
  2. 在 `backend/shine/manual4/h3/spec_review.py` 中直接调用共享底座 `shine.foundation.h3_audio.find_h3_antipitfall_findings()`，同步接入 `H3_FORMATTING`、`H3_SELF_CONTAINED`、`H3_NEGATION`、`H3_SUBJECT_BACKREF`、`H3_INTERNAL_TOKEN`、`H3_VOICEOVER_LIPS`（全为非阻断 `warning`，并符合 `test_isolation_static.py` 隔离边界）。
  3. 同步在 `backend/shine/h3/spec_review.py` 的 `_RULE_BY_CODE` 注册 `H3_VOICEOVER_LIPS`。

#### 3.2 `manual4` Stage 3 无损格式化修复器与三档取舍（Verbatim First）
- **改动文件**：
  - `backend/shine/manual4/prompts/service.py`（新增纯规则无损修复函数与完整度分类）
  - `backend/shine/manual4/api/production_routes.py`（或现有 Stage 3 路由，复用已有审校/修订接口，不另开平行入口）
- **三档取舍契约（严格不自动扩写、不覆盖冻结版）**：
  1. **Tier A — 三维已写清（完整手稿 / 外部精写导入）**：
     - 判定：已含 `detailed_description` 且具备空间/动作描述与 `overall_soundscape`（或正文超过阈值且结构完整）。
     - 行为：**零扩写**。用户显式点击「格式微修」时，仅执行确定性无损清洗：调用 `strip_h3_markdown_formatting()` 去除 `**`、调用 `sanitize_h3_camera_and_motion_text()` 将裸否定运镜转为正向表达、规范缺失的六段标题、核对 `<Subject N>` / `<Picture N>` 与 `order_m4_shot_bindings()` 的槽位映射、保持 `non_diegetic_music: N/A`（若原本为空），**逐字保留所有对白 `<d>` 与画面描述**。
  2. **Tier B — 局部缺项（如 `overall_soundscape` 为空）**：
     - 行为：**仅针对空白段给出补缺建议**，已写段落作为只读约束锁死，不做整段重写。
  3. **Tier C — 极简大纲（仅 1–2 句短意图）**：
     - 行为：仅在用户显式触发时提供**安全 3 维补全**（空间动线向量 + 镜内物理状态推进 + 环境与动作拟音），硬约束禁止改写画风/胶片质感、禁止扩写角色外貌服装、禁止生成 BGM。
  4. **落盘安全**：任何修复/补缺结果仅作为未冻结预览草稿返回，由用户确认后保存为新 `M4ManualPromptRevision`，绝不静默覆盖当前手稿或已冻结记录。

#### 3.3 双人攻防与关系机位影艺技能补强 + `compiler 2.17.0` 语义收敛
- **改动文件**：
  - `config/cinema_skills/observable-action-performance/references/action-causality-and-choreography.md`
  - `config/cinema_skills/motivated-camera-and-composition/references/h3-camera-variable-discipline.md`
  - `config/cinema_skills/manifest.json`（更新规范化 SHA-256）
  - `backend/shine/h3/compiler.py`（升版 `shine-h3-compiler/2.17.0`）
- **具体内容**：
  1. **双人攻防专精（`Shine-Original`，受 `combat` + `multi_character` 门控，纯文戏零命中）**：
     - 明确 Fighter A / Fighter B 初始屏幕左右站位（screen-left / screen-right），避免打斗中左右瞬移互换；
     - 显式绑定每人各自的武器归属与持握状态，防止交锋中武器复制或换手；
     - 强调攻防接触后的重心偏移与回位稳态。
  2. **双人关系机位与剪辑纪律（`Shine-Original`）**：
     - 双人过肩/正反打保持轴线与单变量运镜稳定，禁止同时叠加快推与大角度横移；
     - 明确剪辑触发条件：仅在引入新主体/新空间/新状态/新视角时切换镜头，单纯景别微调用运镜而非硬切；
     - 旁白/画外音场景要求画面中人物保持闭嘴。
  3. **`compiler.py` 升版 `2.17.0`（带完整历史回放门控）**：
     - 新增 `LEGACY_GROUNDED_SHAFT_V216_COMPILER_VERSION = "shine-h3-compiler/2.16.0"` 与 `LEGACY_2160_VERSIONS`；
     - 在 `2.17.0` 中加固 `_subject_definitions()` 的 **`<Subject N>` 同角色多参考图语义收敛**：同一角色即使关联多张参考图，也只声明唯一 `<Subject N>` 语义身份证，杜绝拆成多个主体导致串脸；
     - 若镜头存在旁白/画外音且画面内有人物，`2.17.0` 自动追加 `while keeping lips closed` 锚句，避免 H3 误张嘴。

---

### Phase P2：本地执行层防崩补强与专用 Motion LoRA 常规入口闭环

#### 3.4 DynamicVRAM 锁页内存报错分类（`vram_guard.py`）
- **改动文件**：`backend/shine/comfy/vram_guard.py`（及调用其分类结果的 Worker/诊断展示层）
- **具体内容**：
  - 新增 `is_dynamic_vram_pinned_memory_error(error_info, error_text)`，精准匹配 `HostBuffer.read_file_slice failed` 等 DynamicVRAM 锁页内存分配失败特征；
  - 严格与 `is_cuda_oom_error()` 区分（避免误走无效的 CUDA OOM 重试循环），并返回清晰诊断建议（提示切换 ComfyUI 启动参数 `--disable-dynamic-vram --disable-pinned-memory` 或降低单镜帧数/分辨率）。

#### 3.5 专用 Motion LoRA 接入常规 H3 生产入口
- **改动文件**：
  - 常规 H3 Ref2VA 渲染请求构建入口（接入已有 `config/h3_motion_lora_presets.json` 解析器）
  - `backend/shine/comfy/graph_compiler.py`（核验 `MotionLoraSpec` 触发词与语法解耦策略）
- **具体内容**：
  - 依据镜头已有的任务标签/运镜意图（`orbit_360`、`crash_zoom`、`dutch_angle`、`combat_melee`、`combat_weapon`）自动解析 `config/h3_motion_lora_presets.json`；
  - 严格保持 `policy = "specialized_only_fallback_native"`：本地 ComfyUI 未安装对应专用 LoRA 时**静默降级为原生 H3**，不阻断排产；`FORBIDDEN_AUTO_MOTION_LORAS` 禁令与触发词 ASCII/无标签校验维持不变。

---

## 4. 净代码量估算与分阶段实施排期

### 4.1 预估改动规模

| 阶段 | 主要涉及模块 | 预估业务净行数 | 预估单测净行数 |
| :--- | :--- | :---: | :---: |
| **Phase P1** | `foundation/h3_audio.py`、`h3/spec_review.py`、`manual4/h3/spec_review.py`、`manual4/prompts/service.py`、`config/cinema_skills/*`、`h3/compiler.py`（2.17.0） | +260 / -25 | +320 |
| **Phase P2** | `comfy/vram_guard.py`、常规 H3 生产入口接入 `h3_motion_lora_presets.json` | +120 / -15 | +150 |
| **合计** | 严格收口在 Shotboard 之后与执行层，不动 `drama.py` 与前端样式 | **~+380 / -40** | **~+470** |

### 4.2 Antigravity 分阶段推进节奏（离线回归与真机实测分离）

1. **阶段 A — Phase P1 离线实现与回归（约 1.5–2 小时）**：
   - 完成 P1 全部代码、影艺技能 `manifest.json` SHA-256 更新与 `compiler 2.17.0` 历史回放黄金测试；
   - 跑通定向单测（`test_h3_antipitfall_*`、`test_h3_compiler*`、`backend/tests/manual4/`、`test_isolation_static.py`、`CinemaSkillRegistry().load_all(strict=True)`）、Ruff 与 Copilot 契约校验（`--check`）。
2. **阶段 B — Phase P2 离线实现与全量回归（约 1–1.5 小时）**：
   - 完成 `vram_guard.py` 错误分类与专用 Motion LoRA 常规入口接线；
   - 跑通全量后端分片回归、前端 TypeScript/测试复核与仓库卫生检查。
3. **阶段 C — 本机 GPU 快速真机复验（约 30–45 分钟，独立于离线提交）**：
   - 采用既定快速真机验证配方：**0.5x 分辨率、无二采、无 2X、PDD 8 步加速、8 镜**（覆盖双人攻防/对峙镜、画外音镜、`manual4` 导入微修镜），核验双人不串脸/不换武器、画外音不误张嘴、LoRA 无权重时静默降级原生 H3，并保留证据与租约归零校验。

---

## 5. 验收清单（Definition of Done）

- [ ] `backend/shine/literary/drama.py` 零改动，文学 V5.1 与 Chunked Shotboard V1 回归全绿。
- [ ] `<= shine-h3-compiler/2.16.0` 所有历史编译器版本逐字节回放 100% 一致；`2.17.0` 新行为仅在 `2.17.0` 生效。
- [ ] `manual4/h3/spec_review.py` 已复用 `shine.foundation.h3_audio.find_h3_antipitfall_findings()`，且 `backend/tests/manual4/test_isolation_static.py` 通过。
- [ ] `manual4` Stage 3 完整三维手稿经微修后对白与画面描述逐字保留，不发生自动扩写，且绝不覆盖已冻结提示词。
- [ ] `CinemaSkillRegistry().load_all(strict=True)` 零错误；纯文戏下新增双人攻防规则零命中、零 token 增量。
- [ ] `vram_guard.py` 正确区分 `HostBuffer.read_file_slice failed` 与 `torch.cuda.OutOfMemoryError`。
- [ ] 常规 H3 Ref2VA 生产入口已接入 `config/h3_motion_lora_presets.json`，无本地 LoRA 时静默回退原生 H3。
- [ ] Copilot 契约检查、Ruff、全量后端分片回归及快速真机 8 镜抽帧核验全部通过，日常栈与 `.env` 基线原样交还。
