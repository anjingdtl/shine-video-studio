# Shine Video Studio — H3 演技精控、分档语速与高潮特写豁免（`compiler 2.11.0`）工程规格书

* **文档版本**：V1.1-revised（2026-11-30，已通过 `AGENTS.md` 唯一性原则对抗性审查并修订）
* **基于远端仓基线**：`origin/main` @ `9e884f6`（已合入 `710804b` 文学 V5.1、`27f4a21` 落镜 Phase 2 分块并行、`3e7bdfc` 涟漪修剪）
* **最高依据**：`AGENTS.md` §1 三原则（一套事实、一个裁决、一个执行者）与 §3.3 唯一位置登记表
* **明确保留的产品不变量（本次不得改动）**：
  1. **角色定妆参考图最高霸权**（`keep that exact reference appearance, face, hairstyle and outfit throughout`）保持不变；
  2. **原生配乐默认关闭**（`non_diegetic_music = N/A`）保持不变；
  3. **历史编译器版本回放零破坏**：`<= shine-h3-compiler/2.10.0` 的所有已冻结快照与旧版本输出字节完全不变，新行为仅在 `shine-h3-compiler/2.11.0` 生效。

---

## 1. 远端现状核验与待补齐缺口

经核验远端 `9e884f6` 源码，Shine 已具备 `<d>` 前置 4D 声线控制、句尾/听者闭嘴锁与面部解剖肌肉梯队；结合《H3 提示词 8 条实战法则》对比当前代码，仍有 4 处精确缺口：

| 缺口 | 远端源码精确落点 | 现网隐患与改进收益 |
| :--- | :--- | :--- |
| **单一语速常数 `4.2`（全仓 3 处调用）** | `backend/shine/literary/drama.py:42, 137-156, 290-299`<br>`backend/shine/agents/scene_director.py:393`<br>`backend/shine/agents/continuity_engine.py:868` | 激烈吵架（实测 ~`4.6 字/秒`）与平静抒情（实测 ~`3.5 字/秒`）共用 `4.2`，导致快戏偏长、慢戏偏短引发 H3 吞字或自编加词。 |
| **缺“纯正向平起点 + 阶梯递进 + 停顿闭嘴”** | `backend/shine/agents/acting_director.py:420-480` | 演员常一开镜就情绪满格、后半句反应提前抢跑，且句间情绪停顿（`turn_pause`）未显式锁定“双唇闭着”。 |
| **否定式/元指令防污染缺唯一兜底清洗** | `backend/shine/foundation/h3_audio.py`<br>`backend/shine/h3/compiler.py:694-715, 1306-1338` | 若表演/视觉文本中混入“do not speak / without pausing / in one breath”等元指令或否定句，H3 可能将其当成台词念出或触发“粉红大象”提前激活。 |
| **高潮单人情绪戏被强制拆碎** | `backend/shine/agents/continuity_engine.py:747-795` | `27f4a21` 修复了空角度漏检，但对“单人主导情绪爆发（`erupt`）10 秒一镜到底特写”缺少精准白名单豁免，可能把哭戏/独白切碎断掉情绪。 |

---

## 2. 唯一性原则对抗性审查与修订记录（V1.0 → V1.1）

| 审查发现的缺陷 | 违反的原则 / 风险 | V1.1 修订收敛方案 |
| :--- | :--- | :--- |
| **1. 漏改 `continuity_engine.py:868` 语速验时** | 违反**一套事实**：文学层与排时层按 `4.6/3.5` 算，验时层仍按 `4.2` 算，会导致 `erupt` 合法长句在落镜被 `DIALOGUE_TOO_FAST_TO_SPEAK` 误杀。 | `drama.py`、`scene_director.py:393`、`continuity_engine.py:868` **三处全部统一透传同一节拍的 `beat_energy`** 给唯一函数 `spoken_seconds()`。 |
| **2. 清洗函数错放进 `h3/compiler.py`** | 违反**唯一落点**：全仓 H3 文本清洗器（`sanitize_h3_dialogue_text` / `sanitize_non_vocal_style_text` / `sanitize_foley_sfx_text`）唯一落点都在 `foundation/h3_audio.py`。 | 将 `sanitize_positive_performance_text()` **唯一落在 `backend/shine/foundation/h3_audio.py`**，由 `h3/compiler.py` 统一导入调用，保持 `director7` 与 `manual4` 可共享同一清洗底座。 |
| **3. 提示词自身写出否定式元指令** | **内部自相矛盾 + 粉红大象效应**：V1.0 §3.2 写了 `never simultaneously or prematurely` 与“尚未出现”，既违背第 4 条正向描写原则，又容易提前激活负面情绪潜空间。 | 彻底删除所有 `never / not yet` 否定措辞，全部改为**纯正向生理状态阶梯**（首窗写 `initially dry-eyed, smooth brow, relaxed jaw, steady breath`），靠时间窗分段自然锁死先后顺序。 |
| **4. 高潮特写白名单过宽** | **击穿唯一裁决口**：V1.0 只要场内“存在 1 个 `erupt` 特写”就跳过全场 `single_angle_stuck`，前 4 镜站桩对峙 + 第 5 镜爆发会直接逃过正反打检查。 | 收紧为：仅当全场为**单人主导情绪爆发场（`len(speaking_chars) == 1`）**，或该单个 `single_focus + erupt + >= 8.0s` 特写承载全场有效时长 **≥ 75%** 且非双人交替发言对峙场时才豁免。 |
| **5. 编译器版本链登记不完整** | 可能导致 `services.py:1758` 与 `h3/rulebook.py` 历史回放版本对齐风险。 | 明确补齐 `LEGACY_CAMERA_WORLD_V210_COMPILER_VERSION`、`LEGACY_2100_VERSIONS`、`KNOWN_COMPILER_VERSIONS` 登记与 `acting_v211 = compiler_version not in LEGACY_2100_VERSIONS` 唯一门控。 |

---

## 3. `AGENTS.md` §1 三原则收敛声明

1. **一套事实（Single Source of Truth）**：语速计算唯一权威函数为 `literary/drama.py::spoken_seconds(text, *, beat_energy=None)`（全仓 3 处调用同源透传）；H3 表演正向清洗唯一权威函数为 `foundation/h3_audio.py::sanitize_positive_performance_text()`；编译器版本唯一事实为 `h3/compiler.py::COMPILER_VERSION = "shine-h3-compiler/2.11.0"`。
2. **一个裁决（Single Verdict）**：文学字数/时长裁决仍在 `drama.py::check_drama_scene()`；落镜语速与正反打覆盖裁决仍在 `continuity_engine.py::review_scene_board()`，高潮特写豁免收敛为该函数内的收紧条件。
3. **一个执行者（Single Executor）**：表演微调仍由 `acting_director.py` 唯一产出，提示词编译与清洗落地仍由 `h3/compiler.py` 唯一执行，**不新增数据库表、状态字段或旁路入口**。

---

## 4. 详细改造方案

### 4.1 分档语速唯一事实源（`drama.py` + `scene_director.py` + `continuity_engine.py`）

* 在 `backend/shine/literary/drama.py` 保留 `SPEECH_CHARS_PER_SECOND = 4.2` 为默认基准，新增唯一映射函数 `speech_rate_for_energy(beat_energy: str | None) -> float`：
  * `erupt` / `pressure`（激烈、质问、争吵）→ **`4.6`** 字/秒；
  * `calm` / `aftermath` / `turn_pause`（平静、抒情、压抑停顿）→ **`3.5`** 字/秒；
  * `probe` / `None` / 其他 → **`4.2`** 字/秒。
* 扩展 `spoken_seconds(text: str, *, beat_energy: str | None = None) -> float` 与 `beat_speech_seconds(beat)`（透传 `beat.get("beat_energy")`）。
* **三处调用点同步对齐（零分裂）**：
  1. `backend/shine/literary/drama.py`（L290–299）：`check_drama_scene()` 按当前节拍 `rate = speech_rate_for_energy(beat.get("beat_energy"))` 校验单句时长与 `max_characters = int(MAX_LINE_SECONDS * rate)`；
  2. `backend/shine/agents/scene_director.py`（L393）：机械填充台词初始 `start_s / end_s` 时，传入对应节拍的 `beat_energy`；
  3. `backend/shine/agents/continuity_engine.py`（L868）：验时 `pace = spoken_seconds(want["text"], beat_energy=want.get("beat_energy"))`（由拍级台词表透传 `beat_energy`），确保 `DIALOGUE_TOO_FAST_TO_SPEAK` 与文学/排时完全同口径。

### 4.2 表演导演纯正向精控（`backend/shine/agents/acting_director.py`）

在 `acting_director_system_prompt()` 中升级以下 4 条规则（沿用现有 `ActingGroupPatch` 契约，不破坏 Stage B-2 Schema）：
1. **平起点 + 纯正向三段物理阶梯**：含情绪转折的镜头，首窗（`window_slots[0]`）先钉死平静态可见体征（如 `initially dry-eyed, smooth brow, relaxed jaw, steady breath`），后续窗口按时间顺序逐窗推进到微动与爆发，**全程只写当下可见的物理状态，严禁使用 `never / not yet` 等否定预言词**。
2. **表情锚定具体台词**：涉及台词的窗口必须把脸部局部解剖动作（眉、眼睑、鼻翼、下巴、喉结）直接锚定在该句台词发声窗口内。
3. **句间停顿显式闭嘴**：凡 `turn_pause` 或两句台词之间的沉默窗口，必须显式写出 `pauses with lips pressed closed`。
4. **严格正向可拍描写（Positive-Only Phrasing）**：禁止输出任何否定式或元指令短句（如 `do not speak`, `don't move`, `without pausing`, `in one breath`），全部改写为正向可拍动作（如 `lips stay firmly closed`, `holds gaze steady`）。

### 4.3 唯一清洗器落点 + 编译器升版 `2.11.0`（`foundation/h3_audio.py` + `h3/compiler.py`）

* **`backend/shine/foundation/h3_audio.py`**：新增唯一清洗函数 `sanitize_positive_performance_text(text: str) -> str`，精准剥离表演/时间轴文本中偶发残留的否定式说话约束与元要求短句（如 `without pausing`, `do not speak again`, `never speak`, `say it in one breath`, `don't say anything`），并规整残留标点空格；不得误伤正常物理动作（如 `lips stay closed`）。
* **`backend/shine/h3/compiler.py`**：
  * 完整接续版本链：新增 `LEGACY_CAMERA_WORLD_V210_COMPILER_VERSION = "shine-h3-compiler/2.10.0"`、`LEGACY_2100_VERSIONS = (*LEGACY_290_VERSIONS, LEGACY_CAMERA_WORLD_V210_COMPILER_VERSION)`，更新 `COMPILER_VERSION = "shine-h3-compiler/2.11.0"` 与 `KNOWN_COMPILER_VERSIONS`，新增门控 `acting_v211 = compiler_version not in LEGACY_2100_VERSIONS`；
  * 当 `acting_v211` 开启时：在 `_timeline_sentence()` 渲染 `action` / `expression` 前调用 `sanitize_positive_performance_text()`；在 `_dialogue_sentence()` 保持 4D 声线全位于 `<d>[Language] ...</d>` 之前，`<d>` 之后只接纯净闭嘴收尾或听者闭嘴隔离，不追加冗余指令。

### 4.4 高潮单人情绪特写精准豁免（`backend/shine/agents/continuity_engine.py`）

在 `review_scene_board()` 的 `MISSING_REVERSE_ANGLE_COVERAGE` 判定（L747–795）中，仅在以下**收紧条件全部满足**时豁免 `single_angle_stuck`：
* 场内存在明确的单人高潮情绪特写镜头（`camera.camera_setup == "single_focus"`、`duration_s >= 8.0`、关联节拍含 `beat_energy == "erupt"` 且该镜仅 1 位说话人）；且
* **非双人交替发言对峙场**（即 `len(speaking_chars) <= 1`，或该单个高潮特写镜承载了全场有效总时长的 **≥ 75%** 且不存在多名说话人交替多镜发言）。
* 常规双人及以上交替对话对峙场**永不豁免**，继续严格执行正反打检查。

---

## 5. 改动模块清单与净代码量估算

| 模块文件 | 改动摘要 | 预估净增/改行数 |
| :--- | :--- | :---: |
| `backend/shine/literary/drama.py` | `speech_rate_for_energy()`、`spoken_seconds()` 分档及 `check_drama_scene()` 联动 | +28 |
| `backend/shine/agents/scene_director.py` | L393 机械填充台词时间戳透传 `beat_energy` | +12 |
| `backend/shine/agents/continuity_engine.py` | L868 `spoken_seconds` 透传 `beat_energy`；L747–795 收紧版高潮特写白名单 | +35 |
| `backend/shine/agents/acting_director.py` | 提示词升级为纯正向平起点/阶梯递进/句间闭嘴/正向描写铁律（无否定元指令） | +35 |
| `backend/shine/foundation/h3_audio.py` | 新增全仓唯一清洗函数 `sanitize_positive_performance_text()` | +40 |
| `backend/shine/h3/compiler.py` | 完整接续 `2.11.0` 版本链与 `LEGACY_2100_VERSIONS`、接入唯一清洗器与 `<d>` 后纯净收尾 | +45 |
| `backend/tests/test_h3_compiler_v211_and_pacing.py` | 离线回归：2.10.0 字节零变化、三处语速同口径、正向清洗防误伤、高潮豁免边界（含防站桩逃逸反例） | +160 |
| **合计（不含测试 / 含测试）** | — | **~195 业务行 / ~355 总行** |

---

## 6. 分阶段验收计划

1. **离线回归验收（纯 CPU，Antigravity 必跑）**
   * 跑通 `test_h3_compiler_v211_and_pacing.py` 及既有 `test_literary_*`、`test_acting_director_pass.py`、`test_camera_first_directing_e2e.py`、`test_chunked_shotboard_*` 全量测试分片；
   * 重点断言：① `shine-h3-compiler/2.10.0` 既有快照输出字节 100% 不变；② `erupt` 长句（29 字）在 `drama.py`、`scene_director.py`、`continuity_engine.py` 三处一致通过，不发生跨层误杀；③ “4 镜站桩对峙 + 1 镜 `erupt`” 反例仍被 `MISSING_REVERSE_ANGLE_COVERAGE` 准确拦截。
2. **本地快速真机出片复验（固定口径）**
   * 配置：**0.5 倍分辨率、无二采（关闭二次采样）、无 2X（关闭 2 倍超分）、PDD 8 步加速**，仅跑 **8 镜**；
   * 重点核查：① 快/慢台词是否不再吞字或自编加词；② 停顿处及句尾是否稳稳闭嘴；③ 是否有否定要求被误念成台词；④ 高潮情绪特写镜头的情绪递进弧光是否自然。