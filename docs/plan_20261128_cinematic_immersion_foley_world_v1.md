# Shine Video Studio — 声画沉浸、全景生态联动与史诗短剧节奏重构方案（V1）

> **文档编号**：`plan_20261128_cinematic_immersion_foley_world_v1`
> **建议落盘路径**：`docs/plan_20261128_cinematic_immersion_foley_world_v1.md`
> **开发基线**：本地 `main` 分支（基于 `d9dbca17` 及本机最新提交，当前编译器版本 `shine-h3-compiler/2.8.0`）
> **架构遵循**：`AGENTS.md` 核心原则「一套事实、一个裁决、一个执行者」、三条禁令、不可变历史编译器版本铁律、8 分片并行回归及 2026-11-27 日常工作台启动配置交还裁定

---

## 一、实测成片艺术短板诊断（基于 `2.8.0`《香积寺大战》实测证据）

尽管 `2.7.0`（场景四视图 + 剧情运镜）与 `2.8.0`（物理状态连续性）已实现工程全绿、角色与场景零分屏零 OOM，但实测成片在**艺术沉浸感**上与主流头部 AI 短剧仍存在 5 处明显差距：

1. **动作戏无同步音效，无对白镜惨遭 `-91 dB` 绝对静音**
   - 实测中 S01（两军对峙）、S03（陌刀贯入黄土）、S05（拔刀出地）、S08（两军轰然对撞、挥刀迎斩黑马）4 个动作重头镜的音轨竟全是 **`-91.0 dB` 死寂**。
   - 根因：`TemporalBeat` / `ActingWindowPatch` 缺少时间锚定音效字段（`sfx`），且 `compiler.py` 无对白镜的防人声清洗语过于压制，把 H3 吓成了全局静音。
2. **莫名其妙自生配乐，剪辑拼接割裂且压脏现场声**
   - `scene_director.py` 开放的 `music` 字段促使 LLM 逐镜填配乐，导致每 6–8 秒切片换一次乐器/调性，严重破坏真实感与音效层次。
3. **背景群像与自然生态“像蜡像”，不随前景张力联动**
   - 前景主角拔刀怒吼时，身后士兵与马匹静止发呆；大漠风沙、马蹄滚滚烟尘、战马仰颈嘶吼、战旗狂猎等生态动态没有绑定到动作瞬间。
4. **“千军万马”拍成“几十个兵”，宏大场面尺度塌缩**
   - 空景四视图底图加上分镜中模糊的 `soldiers / cavalry` 写法，以及过多平视中景，导致模型只在主角身后补 20 来个兵，远景地平线空荡荡。
5. **话剧站桩感重、短剧快慢节奏反差不足，且提示词防御性套话过载**
   - 60 秒拆成 8 个 6.5–9.4 秒均匀长镜，前 40 秒多在站桩念白与插拔刀，高潮对撞占比太小；同时 `2.8.0` 提示词中重复叠加的防御性声明稀释了 Qwen 文本编码器对动作力度、群像动态与物理音效的注意力。

---

## 二、`AGENTS.md` 合规审计与并发开发保护

| 架构维度 | 唯一落点 | 合规说明（严守三条禁令） |
| :--- | :--- | :--- |
| **一套事实** | `ShotSpec.timeline`（新增可选 `sfx` 与 `world_reaction`，空值不序列化）+ `ShotSpec.sound`（默认禁用 H3 自生配乐） | 不新建平行音效表或背景生态表；历史 `ShotSpec` 字节与 SHA-256 零漂移。 |
| **一个裁决** | `backend/shine/agents/continuity_engine.py` | 仅新增两条非阻塞轻量告警（`MISSING_ACTION_FOLEY`、`EPIC_SCALE_UNDERSTATED`），绝不叠新硬拦截门禁导致拍摄阻滞。 |
| **一个执行者** | `H3PromptCompiler`（升级至 `shine-h3-compiler/2.9.0`）+ `acting_director.py`（唯一演技与生态/音效增量精修口） | 冻结 `2.8.0` 至 `LEGACY_280_VERSIONS` 保持历史回放逐字节一致；`2.9.0` 统一负责声画交错、物理音效激活、禁自生配乐与提示词瘦身。 |

**并发开发与安全红线**：
* 开工前先执行 `git status --short` 与 `git log -n 5 --oneline`，保留本机 `main` 最新进程，严禁 `git reset --hard`、`git checkout -- .` 或修改 `copilot/` 等非重叠模块。
* 真机验收读取 `C:\Users\Administrator\Desktop\AIstudio\deepseek-test.txt` 仅注入隔离栈受保护密钥库，严禁明文 Key 进入代码、Git、SQLite、日志或报告。
* 严格遵守 2026-11-27 日常工作台启动配置交还裁定（开工留存 `.env` 快照、隔离 `-DataDir` 验收、收尾停机恢复并用 `启动 Shine 工作台.cmd` 复验）。

---

## 三、Phase 1 详细设计：禁 H3 自生配乐 + 动作同步音效与生态联动契约 + `H3PromptCompiler 2.9.0`

Phase 1 先打通数据结构、声场去死寂、禁自生配乐与 `2.9.0` 瘦身编译器，可独立通过全量离线回归。

### 3.1 扩展 `TemporalBeat`（`backend/shine/schemas.py`，向后兼容）

在 `TemporalBeat` 中新增两个可选字段，并通过 `@model_serializer(mode="wrap")` 在空字符串时省略键名，保证所有历史 `ShotSpec` 哈希零漂移：

```python
class TemporalBeat(APIModel):
    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)
    action: str = Field(min_length=1, max_length=600)
    expression: str = Field(default="", max_length=400)
    camera: str = Field(default="", max_length=400)
    world_reaction: str = Field(
        default="",
        max_length=300,
        description="Synchronized background crowd, animals, weather, dust, or set reaction in this window.",
    )
    sfx: str = Field(
        default="",
        max_length=300,
        description="Time-anchored physical Foley and diegetic environmental sound effects (strictly non-vocal).",
    )
```

* **安全清洗**：在 `backend/shine/foundation/h3_audio.py` 复用/新增轻量 `sanitize_foley_sfx_text()`，过滤意外混入的人声/说话/旁白词（如 `narrator / voice-over / speaking / singing`），但**完整保留动物声与物理声**（如 `horses neighing / snorting / thunderous hooves / steel ringing / blade slamming into earth / howling desert wind / armor clanking / war drums / billowing dust rush`）。

### 3.2 升级 `H3PromptCompiler` 至 `shine-h3-compiler/2.9.0`（`backend/shine/h3/compiler.py`）

冻结 `LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION = "shine-h3-compiler/2.8.0"` 与 `LEGACY_280_VERSIONS`，新增 `immersion_foley_v29: bool = False`：

1. **彻底关掉 H3 自生配乐（默认 `non_diegetic_music: N/A`）**：
   - 在 `2.9.0` 下，`_music()` 默认一律返回 `"N/A"`，不再将 LLM 随手写的 `music` 或 `low` 展开送入 H3（仅当 `spec.sound.get("music_opt_in") == "true"` 时才显式透传，方便极少数明确需要模型出配乐的特殊场景）。
   - 同步在 `scene_director.py` 中将 `music` 的引导改为默认输出 `"none"`，把音频算力 100% 让给台词、Foley 音效与环境声场。
2. **根治无对白动作镜 `-91 dB` 死寂诅咒**：
   - 重写 `2.9.0` 无对白镜（`not spec.dialogue`）的 `_performance_sentence()` 与 `_soundscape()`：
     * 取消多处重复的压制性 `silent / no speech / entirely non-vocal` 轰炸；
     * 改为积极、具体的物理声场驱动：
       - 若存在窗口 `sfx` 或 `environment/ambience`：`"Full, dynamic diegetic soundscape throughout: vivid physical Foley, impact acoustics, environmental wind and movement sounds synced to every action; zero spoken dialogue or voice-over."`
       - 同时在 `overall_soundscape` 中汇总本镜所有时间窗的 `sfx` 关键词与环境底噪（如狂风、尘沙、马蹄、甲叶声），确保 H3 音轨在无对白镜里依然饱满震撼，而非 `-91 dB` 静音。
3. **时间窗三元交错编织（前景动作 + 全景生态联动 + 时间锚定物理音效）**：
   - 在 `2.9.0` 的 `_timeline_sentence()` 中，按自然英文顺次编织：
     > `From 2.0s to 4.5s, <Subject 1> drives the iron blade deep into the packed loess; behind him thousands of shield-bearers crouch and lock ranks while warhorses stamp and yellow dust gusts across the horizon; brows furrow sharply and jaw locks. Sound: heavy iron blade slamming into hard earth with a deep thud, clanking armor, howling desert wind, and horses snorting. The camera pushes in slowly.`
   - 让 H3 在**同一秒窗口内**同时接收到「主角动作 + 背景人/兽/风沙联动 + 精确物理音效 + 运镜节奏」。
4. **提示词瘦身（反注意力稀释）**：
   - 精简 `2.9.0` 中重复堆叠的防御性套话：
     * 将原先在 `style`、`_performance_sentence()`、`_soundscape()` 中重复出现 3–4 次的“无对白/不许乱说话”收敛为 1 处精炼声明；
     * 将 `last_frame` 开场连续性声明从 80+ 词精炼为 1 句高密度锚定句（保留色调/曝光/姿位/禁倒放核心，去冗余同义重复），把更多文本编码器注意力释放给画面规模、生态动态与动作音效。

---

## 四、Phase 2 详细设计：史诗量级纵深 + 全景生态联动 + 短剧快慢节奏重构

### 4.1 宏大场面“三层史诗纵深”与生态联动规范（`crew_prompts.py` & `scene_director.py`）

1. **三层史诗纵深红线（治“几十个兵太小气”）**：
   - 在 `scene_director_prompt()` 新增 **EPIC SCALE & THREE-PLANE DEPTH** 规则：
     * 凡剧本涉及战争、千军万马、大规模人群、浩瀚大漠或宏大室外奇观时，**严禁在 `environment.depth` / `visual_description` 中仅写模糊的 `"soldiers"` / `"cavalry"` / `"crowd"`**；
     * 必须明确三层纵深量级：
       - **Foreground（前景）**：主角、贴身兵器/战旗边缘、迎面掠过的狂风尘沙；
       - **Midground（中景）**：密不透风的盾墙、长矛林、黑甲铁骑方阵；
       - **Far Background to Horizon（远景直至地平线）**：`dense sea of thousands of armored infantry and cavalry ranks stretching all the way to the distant horizon, forest of hundreds of fluttering war banners disappearing into towering yellow dust clouds`。
     * 要求大场面场次在开场或高潮至少安排 **1–2 镜高位大远景 / 俯瞰升降镜（`high_angle / overhead` + `crane / wide`）**，专门确立千军万马的空间压迫感。
2. **全景生态联动（治“士兵发呆、大漠无风沙、万马无烟尘”）**：
   - 放开原 `environment.micro_motion` 的狭隘限制，在 `scene_director` 与 `acting_director` 中将每个镜头/时间窗的环境动态明确覆盖四大生态要素：**人群/军阵呼应 + 动物/战马反应（刨蹄、甩头、嘶鸣、冲锋）+ 气象与尘烟（漫天风沙、滚滚马蹄烟尘、狂风卷动旌旗披风）+ 光影火光动态**。
3. **短剧化快慢节奏重构（治“8 个 7–8 秒均匀话剧站桩镜”）**：
   - 在 `crew_prompts.py`（`DramaSceneScript`）与 `scene_director.py` 中引入 **60 秒爆款短剧节奏配比**：
     * **开场建置钩子（约 8–12s）**：高位大远景立千军万马 + 双方主将锋芒初露；
     * **冲突升级与快切压迫（约 20–24s）**：精简冗长念白（台词短促有力、以动作和音效接棒），鼓励在 6–8s 镜头中合理运用 **`internal_cuts` 制造 2–3 秒高能插入拍**（如铁蹄踏碎黄土、盾阵齐压、刀锋破土、战马喷鼻特写），打出长短镜反差；
     * **高潮全面爆发（约 18–22s，占全片 ≥30%）**：全军压上、万马奔腾尘烟滚滚、主将白刃硬碰硬与密集 Foley 音效爆发；
     * **收尾悬念/余韵（约 6–8s）**：强情绪定格或拉远苍凉收束。

### 4.2 `acting_director.py` 同步输出 `world_reaction` 与 `sfx`（继续非阻塞）

* 在 `ActingWindowPatch` 新增两个可选字段（默认 `""`，缺失绝不触发校验失败）：
  - `world_reaction: str = Field(default="", max_length=300)`
  - `sfx: str = Field(default="", max_length=300)`
* 在 `acting_director_system_prompt()` 中要求 2–4 镜表演组在拆解主角五官肌肉与四维声学的同时：
  - 为每个有明显动作/气象/群像的窗口补齐 1 句 `world_reaction`（前景发力时，背景士兵、战马、风沙烟尘如何同步呼应）；
  - 为每个物理动作瞬间（拔刀、插地、挥鞭、马蹄、碰撞、风沙呼啸）补齐 1 句精确的 `sfx`（纯英文、零人声词）。
* `apply_shot_patch()` 经 `sanitize_foley_sfx_text()` 清洗后写回 `timeline[].world_reaction` 与 `timeline[].sfx`；若单镜缺失或异常，照常平滑保留原稿，绝不阻滞流程。

### 4.3 `continuity_engine.py` 唯一裁决口补充轻量告警

新增两条非阻塞 `warning`（绝不硬拦截）：
* `MISSING_ACTION_FOLEY`：无对白且包含明显物理动作（`draw / slam / strike / charge / gallop / clash / thrust / whip` 等）的镜头，若所有 `timeline` 窗口均无 `sfx` 则告警提示；
* `EPIC_SCALE_UNDERSTATED`：当 `environment.depth` 提及 `soldiers / cavalry / army / troops` 却完全缺乏规模量级词（`thousands / ranks / sea of / horizon / massed / stretching / endless / dense`）时发出提示。

---

## 五、受影响模块清单与净代码量预估

| 阶段 | 文件路径 | 变更类型 | 预估净增/改行数 | 说明 |
| :--- | :--- | :--- | :---: | :--- |
| **Phase 1** | `backend/shine/schemas.py` | 修改 | ~30 | `TemporalBeat` 新增可选 `world_reaction` / `sfx`（空值省略序列化） |
| **Phase 1** | `backend/shine/foundation/h3_audio.py` | 修改 | ~45 | 新增 `sanitize_foley_sfx_text()`（去人声词、保留物理音效与动物/风沙声） |
| **Phase 1** | `backend/shine/h3/compiler.py` | 修改 | ~140 | 升级 `shine-h3-compiler/2.9.0`（冻结 `2.8.0`）、默认禁自生配乐（`N/A`）、解除无对白镜死寂诅咒、交错编织 `world_reaction` + `sfx`、防御性套话瘦身 |
| **Phase 1** | `backend/tests/test_h3_compiler_v29_immersion.py` | **新增** | ~220 | `2.8.0` 字节回放、`2.9.0` 禁自生配乐、Foley/生态编织、无对白声场激活与清洗测试 |
| **Phase 2** | `backend/shine/agents/crew_prompts.py` & `scene_director.py` | 修改 | ~130 | 三层史诗纵深、全景生态联动、60s 短剧快慢节奏配比、`music` 默认 `"none"` |
| **Phase 2** | `backend/shine/agents/acting_director.py` | 修改 | ~95 | `ActingWindowPatch` 新增 `world_reaction` / `sfx` 生成引导、清洗与非阻塞合入 |
| **Phase 2** | `backend/shine/agents/continuity_engine.py` | 修改 | ~65 | 新增 `MISSING_ACTION_FOLEY` 与 `EPIC_SCALE_UNDERSTATED` 两条轻量 `warning` |
| **Phase 2** | `backend/tests/test_immersion_foley_world_pass.py` | **新增** | ~200 | 生态联动、动作音效合入、人声词清洗、史诗量级与 Foley 轻量告警单测 |

* **业务代码净增量预估**：约 **505 行**（极度克制，以精炼提质和做减法为主）。
* **测试代码净增量预估**：约 **420 行**，总计约 **925 行**。

---

## 六、验证与《香积寺大战》真机艺术效果验收标准

### 6.1 离线全量回归
* 新增单测 `test_h3_compiler_v29_immersion.py`、`test_immersion_foley_world_pass.py` 全绿；
* 历史 `<= 2.8.0` 编译器字节回放、前端 `tsc` + `vitest` + `build`、后端 8 分片全量回归（`.\run_backend_shards.ps1`）全部 8/8 通过。

### 6.2 隔离真机 1 集 60 秒《香积寺大战》实测验收
* **LLM 配置**：读取 `C:\Users\Administrator\Desktop\AIstudio\deepseek-test.txt`（仅内存注入隔离实例，零明文泄漏）。
* **真机渲染参数**：**1.0 分辨率（`1344 × 768 @ 24fps` 768P 标准横屏）、开启二采（`second_pass.enabled=true`）、关闭 2X 超清（`upscale.enabled=false`）、8 步 PDD（`pdd8`）**，`shine-h3-compiler/2.9.0`，同时开启**角色五视图 + 场景四视图**，共 **1 集、目标 60 秒（±10s 弹性）**。
* **核心艺术效果验收指标（直击 5 大痛点）**：
  1. **零死寂动作镜**：所有无对白动作镜（插刀、拔刀、冲锋、两军对撞）的音频均值声压必须显著高于 `-55 dB`（彻底消灭 `-91 dB` 死寂），且能听到清晰物理音效/风沙/马蹄/金属声；
  2. **零乱加配乐**：全部镜头编译后的 `non_diegetic_music` 为 `N/A`，成片音轨纯净聚焦台词 + Foley + 环境声场；
  3. **千军万马史诗尺度**：至少 2 镜呈现延绵至地平线的密集大军、如林旌旗与漫天黄尘，不再是“二十来个兵”；
  4. **全景生态联动**：前景主将发力/对峙时，抽帧可见背景士兵举盾/压阵、战马躁动/奔腾、尘沙与战旗剧烈翻涌；
  5. **短剧节奏**：高潮冲锋与交锋戏占比显著提升（≥ 30%），有长短镜或 `internal_cuts` 快切反差；
  6. **日常工作台交还**：停机隔离栈、清理临时文件、核对 `.env` SHA-256 还原并通过 `启动 Shine 工作台.cmd` 复验日常作品。

---

## 七、可直接发给本机 Agent（Antigravity）的执行提示词

```text
请直接在当前本地 `main` 分支上，严格按照仓库根目录 `AGENTS.md`（核心原则「一套事实、一个裁决、一个执行者」、不可变历史编译器版本铁律、8 分片并行回归、以及 2026-11-27 日常工作台启动配置交还裁定）完整实施 `docs/plan_20261128_cinematic_immersion_foley_world_v1.md`（Phase 1 + Phase 2），并完成离线回归与《香积寺大战》隔离真机验收。

【开工前保护与安全红线】
1. 开工前先运行 `git status --short` 和 `git log -n 5 --oneline` 盘点当前 `main` 最新进程，严禁 `git reset --hard`、`git checkout -- .` 或修改/回退 `copilot/` 等非重叠模块。
2. 开工前留存仓库根 `.env` 原始字节与 SHA-256 快照及日常数据目录基线；验收全程使用隔离 `-DataDir` 与非日常端口，结束前必须停机隔离栈、清理测试根临时数据、恢复 `.env` 并用 `启动 Shine 工作台.cmd` 复验原日常作品。
3. 从 `C:\Users\Administrator\Desktop\AIstudio\deepseek-test.txt` 读取 DeepSeek 测试 LLM 配置并仅注入隔离实例受保护密钥库，严禁将任何明文 Key 写入代码、Git、SQLite、日志或验收报告。

【Phase 1：禁自生配乐 + 动作音效/生态契约 + H3PromptCompiler 2.9.0】
1. `backend/shine/schemas.py`：在 `TemporalBeat` 新增可选字段 `world_reaction: str = ""`（全景生态与群像同步反应）与 `sfx: str = ""`（时间锚定物理音效），为空时在序列化中省略，确保历史 `ShotSpec` 哈希零漂移。
2. `backend/shine/foundation/h3_audio.py`：新增 `sanitize_foley_sfx_text()`，过滤意外混入的人声/旁白/歌唱词，完整保留兵器撞击、拔刀、马蹄、马嘶、风沙、甲叶、战鼓等物理与生态音效。
3. `backend/shine/h3/compiler.py`：冻结 `2.8.0` 至 `LEGACY_280_VERSIONS` 保持历史字节零漂移，升级 `COMPILER_VERSION = "shine-h3-compiler/2.9.0"`：
   - `_music()` 在 `2.9.0` 下默认一律输出 `"N/A"`（彻底禁用 H3 逐镜自生配乐，仅当 `spec.sound.get("music_opt_in") == "true"` 时透传）；
   - 根治无对白镜 `-91 dB` 死寂问题：重写 `2.9.0` 无对白镜的 `_performance_sentence()` 与 `_soundscape()`，取消压制性静音表述，改为积极驱动饱满的物理 Foley 音效、动物/风沙与现场环境声场（同时保持零 spoken dialogue/voice-over），并汇总窗口 `sfx` 进入 `overall_soundscape`；
   - `_timeline_sentence()` 将 `action`、`world_reaction`、`expression`、`Sound: {sfx}`、`camera` 在同一时间窗内紧凑编织；
   - 精简 `2.9.0` 中重复堆叠的防御性套话（合并重复的防人声声明、精炼 `last_frame` 开场句），把文本编码器注意力还给宏大画面、生态联动与物理音效。

【Phase 2：史诗量级纵深 + 全景生态联动 + 短剧节奏重构】
1. `backend/shine/agents/crew_prompts.py` & `scene_director.py`：
   - 新增「三层史诗纵深规则」：涉及战争、大军、大漠、大规模群像时禁用模糊的 `soldiers / crowd`，强制写清前景主将 → 中景密集方阵 → 远景铺满至地平线的万军旌旗与滚滚烟尘，并要求至少 1–2 镜高位大远景/俯瞰升降镜确立规模；
   - 将 `environment.micro_motion` 与动作窗升级为「全景生态联动」（群像军阵呼应 + 战马刨蹄嘶鸣 + 漫天风沙/滚滚烟尘/战旗狂猎）；
   - 引入 60s 短剧黄金节奏配比（开场 8–12s 钩子建置 → 中段 20–24s 冲突升级与 `internal_cuts` 2–3s 高能快切 → 高潮 18–22s 全面厮杀爆发 → 尾声 6–8s 余韵），并将 `music` 默认引导设为 `"none"`。
2. `backend/shine/agents/acting_director.py`：在 `ActingWindowPatch` 新增可选 `world_reaction` 与 `sfx` 字段，让 2–4 镜表演组同步补齐背景群像/风沙/马匹联动与精准物理动作音效（经 `sanitize_foley_sfx_text` 清洗，缺省时非阻塞安全回退）。
3. `backend/shine/agents/continuity_engine.py`：在唯一裁决口新增 `MISSING_ACTION_FOLEY` 与 `EPIC_SCALE_UNDERSTATED` 两条非阻塞轻量 `warning`。

【验证与《香积寺大战》真机 60 秒验收】
1. 新增 `backend/tests/test_h3_compiler_v29_immersion.py` 与 `backend/tests/test_immersion_foley_world_pass.py`，跑通前端 `tsc` + `vitest` + `build` 及后端 8 分片全量回归（`.\run_backend_shards.ps1`）。
2. 在隔离 `-DataDir` 启动真机栈，使用 `deepseek-test.txt` 里的 LLM，以《香积寺大战》（千军万马在香积寺外旷野列阵对峙、冲锋厮杀的宏大战争场景）实测 **1 集 / 60 秒（±10s 弹性）**，开启角色五视图 + 场景四视图，H3 渲染参数严格设为：**1.0 分辨率（`1344×768` 768P 标准横屏）、开启二采（`second_pass.enabled=true`）、关闭 2X 超清（`upscale.enabled=false`）、8 步 PDD（`pdd8`）**，`shine-h3-compiler/2.9.0`。
3. 重点核验并输出验收报告 `docs/acceptance/ACCEPTANCE_20261128_CINEMATIC_IMMERSION_FOLEY_WORLD_V1.md`：
   - 逐镜统计无对白动作镜音频声压（验证消灭 `-91 dB` 死寂，均有饱满物理音效/环境声）与 `non_diegetic_music == N/A`；
   - 抽帧对比图核验千军万马地平线尺度、群像/战马/风沙烟尘联动与高潮篇幅占比；
   - 完成隔离栈停机、临时数据清理、`.env` SHA-256 恢复与 `启动 Shine 工作台.cmd` 原入口复验。
```
