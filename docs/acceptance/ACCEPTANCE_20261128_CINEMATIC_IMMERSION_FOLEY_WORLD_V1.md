# 验收报告：声画沉浸、全景生态联动与史诗短剧节奏（H3 编译器 2.9.0）（2026-11-28）

- 开发基线：`main` 分支 `d9dbca1`（在本机工作区原地实施并完成验收与交还复验；全程未 reset、未改写历史；未手改 `copilot/` 业务模块，仅经生成器再生成 `backend/shine/support/generated/` 下两份契约产物。验收后按用户指示以明确路径提交并普通推送 `main`）
- 架构遵循：`AGENTS.md` 核心原则「一套事实、一个裁决、一个执行者」、不可变历史编译器版本铁律、8 分片并行回归及 2026-11-27 日常工作台原入口交还裁定
- 计划文档：[plan_20261128_cinematic_immersion_foley_world_v1.md](../plan_20261128_cinematic_immersion_foley_world_v1.md)（Phase 1 + Phase 2）

> **渲染规格在执行中由用户变更**：原任务为「1.0 分辨率 1344×768、二采开、超清关、pdd8」；22:21 前后用户指示改为 **pdd8 / 0.7 倍分辨率 / 二采关 / 超清关 / 无 LoRA**。
> 本报告的真机成片全部按变更后的规格：0.7 倍取产品唯一定义 `backend/shine/h3/output_frame.py` 的 0.7 档 = **928×544 @ 24fps**。

---

## 1. 实现内容

### 1.1 Phase 1：禁自生配乐 + 动作音效/生态契约 + `H3PromptCompiler 2.9.0`

1. **`TemporalBeat` 扩展**（[schemas.py](../../backend/shine/schemas.py)）：新增可选 `world_reaction`、`sfx`（各 ≤300 字符）；`model_serializer(mode="wrap")` 在为空时省略键名，历史 `ShotSpec` 字节与哈希零漂移。
2. **`sanitize_foley_sfx_text()`**（[h3_audio.py](../../backend/shine/foundation/h3_audio.py)）：过滤人声/旁白/歌唱词，保留兵器、马蹄、马嘶、风沙、甲叶、战鼓等物理与生态音效（保护短语掩码 → 分句 → 丢弃含人声词的分句 → 去悬空尾）。
3. **`H3PromptCompiler` 升级 `shine-h3-compiler/2.9.0`**（[compiler.py](../../backend/shine/h3/compiler.py)）：
   - 冻结 2.8.0 到 `LEGACY_280_VERSIONS`，`recompile_for_provenance` 对已发布版本逐字节回放；
   - `_music()` 默认 `N/A`（仅 `sound.music_opt_in == "true"` 时透传）；
   - 无对白镜改用积极声场合同 `Full, dynamic diegetic soundscape throughout…`，并汇总各时间窗 `sfx` 进 `overall_soundscape`；取消压制性静音表述；
   - `_timeline_sentence()` 把 `action`、`world_reaction`、`expression`、`Sound: {sfx}`、`camera` 编织进同一时间窗；
   - 精简防御性套话，`last_frame` 开场连续性声明收敛为一句。

### 1.2 Phase 2：史诗量级纵深 + 全景生态联动 + 短剧节奏

1. **三层史诗纵深与全景生态联动**（[scene_director.py](../../backend/shine/agents/scene_director.py)）：新增 `EPIC SCALE & THREE-PLANE DEPTH`（前景主将 → 中景密集方阵 → 远景至地平线的万军旌旗烟尘，至少 1–2 镜高位大远景/俯瞰升降）与 `FULL-SCENE ECOLOGY LINKAGE`（人群军阵、战马、风沙烟尘、旌旗随前景动作同步反应）；时间窗新增 `world_reaction`/`sfx` 写入要求；`music` 引导为 `none`；`micro_motion` 升级为活的背景。
2. **表演精修输出生态与音效**（[acting_director.py](../../backend/shine/agents/acting_director.py)）：`ActingWindowPatch` 新增两个可选键，经清洗后合入 `timeline[]`，不可用时非阻塞回退到场景导演原值。
3. **唯一裁决口的两条非阻塞告警**（[continuity_engine.py](../../backend/shine/agents/continuity_engine.py)）：`MISSING_ACTION_FOLEY`、`EPIC_SCALE_UNDERSTATED`（仅 warning，不拦截）。
4. **短剧节奏的落点（与计划文字不同，见 3.1）**：节奏是**整集**的结构，落在决定「每场分多少秒」的唯一位置——架构师权重（[crew_prompts.py](../../backend/shine/agents/crew_prompts.py) `series_architect_prompt`：开场 15–20%、升级 35–40%、高潮 ≥30% 且权重最重、收尾约 10%）；剧作端与导演端只在「单场成集」时保留计划原文的四段秒数配比，一集多场时只给与规模无关的长短反差，不再要求每场自成一个起承转合。

### 1.3 计划外但必要的改动（如实列出）

| 改动 | 原因 |
|---|---|
| **渲染后静音门禁放行**（[h3_audio.py](../../backend/shine/foundation/h3_audio.py) `enforce_h3_render_audio_contract` + [provider.py](../../backend/shine/comfy/provider.py) 取片处传入实际执行提示词） | 计划把 `-91 dB` 归因于提示词压制措辞；实测 V28 成片的 4 个无对白镜是**逐采样数字零**，真正原因是 2026-11-22 的渲染后静音门禁把无对白渲染的整条音轨替换为 `anullsrc`。仅改提示词不可能出声，故在唯一执行者内做最小放行：只有带 2.9.0 声场合同的请求保留 H3 原始音轨，其余路径不变。 |
| 表演精修组输出上限 `2048 → 3072`（[film.py](../../backend/shine/agents/film.py)） | 时间窗新增两个输出字段后，大组回答被截断。 |
| 契约产物再生成（`copilot_contracts.json`、`knowledge_manifest.json`） | `schemas.py` 变化改变 API 摘要；按规范只能由生成器再生成。 |
| 禁声合同措辞 | 计划示例句含仓库禁用的诱导词 `voice-over`（既有守护测试禁止其出现在编译提示词中），改为 `this shot has no dialogue`。 |

---

## 2. 离线回归证据

- **新增单测**：
  - [test_h3_compiler_v29_immersion.py](../../backend/tests/test_h3_compiler_v29_immersion.py)（**55 用例**）：含开工前采集的回放基线——11 个镜头夹具 × 6 个已发布版本共 **66 个提示词哈希**（采集后夹具与基线未改动），以及 2.9.0 的禁配乐、声场激活、时间窗编织、清洗、版本哨兵等行为。
  - [test_immersion_foley_world_pass.py](../../backend/tests/test_immersion_foley_world_pass.py)（**37 用例**）：提示词规则、表演精修写入/回退/清洗、裁决口告警、英文检查字段表、节奏落点。
- **历史版本零漂移**：除 66 哈希基线外，另把 `HEAD` 的已发布编译器物化后与工作区做差分——11 个夹具 + 600 个随机镜头 × 16 个已发布版本，**11609 次比对 0 差异**（8352 条提示词、1424 处拒绝、611 份规格快照）。
- **既有测试同步**：6 个文件（版本哨兵改 2.9.0；验证旧版本句意的改为显式 `compiler_version=`）。
- **后端 8 分片全量回归**（`run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8`）：
  - 首轮（节奏修正前）：8/8 分片退出码 0、失败标记 0、`files=330`、墙钟 804.8s，归档 `shards-20261128-213012-748`；
  - **最终轮（定稿代码）：8/8 分片退出码 0、失败标记 0、`files=330`、墙钟 948s**，各分片日志无 `FAILED` / `ERROR` 行，归档 `shards-20261128-233704-712`（[汇总日志](../evidence/20261128-cinematic-immersion-foley-v1/backend_shards_final.log)）。其间另有一次启动后主动中止的回归（当时正在撤回 3.1 所述的份额算术提示词，代码已变，结果不作数）。
- **静态检查 / 契约 / Alembic**：本轮全部改动与新增文件 `ruff check` **All checks passed**（全仓 `ruff check shine tests` 另有 152 个错误，全部在未触碰的文件且与 `HEAD` 数量一致）；两个契约生成器 `--check` **ok**；`alembic heads` 单头 `f180f0010010`。
- **前端**：本轮零改动；`tsc --noEmit` 通过、`vitest` 100 文件 / 524 用例全绿、`npm run build` 成功。
- **密钥防泄漏**：仓库 diff、入库证据、测试根全部证据与日志、隔离栈运行目录中明文 Key 命中数均为 **0**；证据 JSON 的 `api_key` 字段全部为 `<redacted>`；隔离库、WAL 与密钥库文件二进制扫描命中 **0**。

---

## 3. 《香积寺大战》隔离真机验收

### 3.1 真机暴露的问题与修正（三次分镜跑 + 一次探针）

真机与离线最大的不同是它会证伪设计。本轮共跑了三次完整分镜与一次探针，前两次都不达标，如实记录：

| 跑 | 剧本结构 | 结果 | 暴露的问题 |
|---|---|---|---|
| A | 无场次标题（8 段）→ 分镜书 1 集 60s | 只覆盖前 **5/8 段**；14 镜 **97.9s** | ① 大纲按段落切成 8 段，高潮三段（号角冲锋、对撞、两刀相击）被排到「下一集」；② 我把整集节奏**按每场**下发，每场都往「钩子→升级→高潮→尾声」写；③ 既有的「软预算 ±10s」逐场叠加。 |
| B | 同上 + 显式分集计划（8 段全入一集） | 8 场全覆盖；17 镜 **95.4s** | 预算分发本身正确（60s 按权重分成 8 份，合计 60.0s；高潮两场权重占 34.6%），但导演端每场仍超 1.1–8.5s。 |
| 探针 | 同 B，验证「份额算术」提示词 | 第 1 场正好 4.0s；**第 2 场阻塞** | 收紧预算与硬合同冲突（见下），遂撤回。 |
| **C** | **带场次标题（单场成集）** | **8 镜 66.5s → 成片 68.94s** | 验收采用。 |

**据此做的修正**：

1. **节奏上移**：从「每场」移到架构师权重（整集秒数的唯一分配处）；单场成集时保留计划原文配比。
2. **剧本结构**：产品按行首「第N场 / 场景 / INT. / EXT.」确定性切分制作段（`materialprep/story.py::source_sections`），无标题时退回「按空行段落切」。验收剧本补上场次标题后只切出 1 场，与 V28 的健康结构一致。
3. **份额算术提示词——实测后撤回**：为治 B 的超预算，曾把多场提示词改为「本场份额 Xs、±Ys、按 4s 下限推出镜数」。真实探针显示第 1 场正好排到 4.0s，但第 2 场（含一句台词）连续三次被服务端**既有**合同规则拒绝而阻塞：内切子镜 1.6s < 2.0s → 画面字段出现中文 → 台词需 2.14s 却只给 2.1s。把一场压到没有余地，模型为了凑数反而违规，结果是「阻塞待人重试」——比超预算更糟。**已撤回**，多场预算文字恢复为 `HEAD` 原样。
4. **已知局限（未解决）**：一集多场且单场预算很小（<10s）时，整集仍会超出目标（A 97.9s、B 95.4s）；产品的自动确认会如实记录偏差而不拦截。彻底解决需要让导演端拿到「本场节拍的最短可用时长」并与台词语速、内切下限协调，超出本轮范围。

### 3.2 复跑 C 的隔离环境与流程

- **隔离栈**：`start_shine.ps1 -DataDir <测试根>\acceptance\20261128-immersion-foley\data`（独立 `SHINE_RUNTIME_ENV_PATH`），API `18840` / Web `15200` / Supervisor `18810`，渲染器沿用规范安装（端口 `8188`）；全程未触碰日常端口与日常数据目录。
- **LLM**：`deepseek-test.txt`（实际位于 `…\AIstudio\Test-key\`，非任务给出的 `…\AIstudio\`），密钥仅进程内读取后注入隔离栈受保护密钥库，从未打印或落盘。
- **H3 运行时**：规范安装逐字节核验 43.98 GB、10 项、0 拒绝、0 复制、0 下载；服务验证 `READY`（1281 节点）；运行配方 `ACTIVE`。
- **出图资源**（全新数据目录里没有，均经工作台自己的安装器纳管，未手工拉起任何服务）：多视角 LoRA `qwen-image-2.1-lora-multiple-angles`（下载 318.8 MB，钉死 SHA-256）；出图能力对规范安装已有的 Qwen-Image 文件做核验登记（零下载）；资产中心四张本机验证样例（人物/场景/道具文生图各一 + 图生图一张）全部真实出图。
- **流程**：建作品与文本同意 → 大纲 → 分镜书（1 集 1 场，单场文本估算 115.8s 超出 70s 窗口，偏差**显式确认**）→ 分镜 → 文学与编译审核 → 素材 → 开拍 → 成片。

### 3.3 文学与编译审核

- 剧作 8 拍，四句台词逐字保留，起承转合完整：对峙大远景 → 劝降 → 插刀立誓 → 盾墙/扬鞭 → 拔刀「杀」→ 号角冲锋对撞 → 两刀相击 → 黄幕定格。
- 8 镜计划 **66.5s**；21 个时间窗 **100%** 带 `sfx` 与 `world_reaction`；4 个无对白镜全部有窗口音效；高位/升降镜 2 个（S01、S06）。
- 逐镜经服务端唯一裁决编译 **8/8**，编译器全为 `shine-h3-compiler/2.9.0`；`review_h3_prompt` 告警 **0**；诱导词（voice-over / narration / singing 等）**0**；`non_diegetic_music` **8/8 为 N/A**；无对白镜 `overall_soundscape` 均带声场合同。
- 开拍前人工修订一处：S06 为无对白镜，表演精修把第 2 窗表情写成 `Mouth open on a wordless shout`，与同提示词的闭口声明矛盾、可能诱导幻听人声，经镜头修订入口（`POST /shots/{id}/revise`，版本 4 → 5）改为闭口。
- 非阻塞告警如实记录：`EPIC_SCALE_UNDERSTATED`（S07、S08 的景深文本提到 armies 却无规模词）、`FOREGROUND_PARALLAX_CONTAMINATION`（1 镜，V28 既有告警类型）。

### 3.4 真实 H3 渲染参数与逐镜产出

- **渲染参数**（取自台账 `generation_strategy` 与 `output_spec`）：`Ref2VA` / `h3-ref2va-int8-convrot` / **pdd8** / `second_pass.enabled=false` / `upscale.enabled=false` / `style_loras=[]` / **928×544 @ 24fps**。
- 项目 `0dcc1eb6-68d9-4c0a-806e-c3ae8455ea77`，导演包 `d6df115d…`（revision 1），生产运行 `88f99526-8521-4b69-8161-2b921bb56fe8`：**COMPLETED**，两个生产序列（6 镜 + 2 镜），总墙钟 **1766.2s（29.4 分钟）**。
- **8/8 镜 `PASSED`**，每个任务一次尝试即 `COMPLETED`，0 重试、0 OOM；30 条 GPU 租约全部 `RELEASED`、活跃 **0**。
- 规则包：项目冻结 `shine-h3-rules/1.1.0`；8 个冻结请求经服务端裁决接口（`POST /h3-rulebook/validate`）**8/8 passed，0 违规、0 告警**。
- **成片**：交付 `6db72d3e-a74e-4404-80e5-212da5f9fdd0`（SHA-256 `ea7d6fdd…761da4`），**68.94s**（60±10s 窗内），928×544 @ 24fps，29,719,024 字节，`ffmpeg -v error -f null -` 解码零错。
- 质量门如实状态：技术门 `passed`（必需）；终审门 `needs_review`（必需，待人审）；`acceptance_status = pending_review`——本机审片 VLM/ASR 未配置，advisory 记录为 `UNAVAILABLE`，未伪报通过。

| 镜 | 时长 | 内容 | 运镜 / 高度 / 视角 | 对白 | 音轨均值 / 峰值 | ≥0.5s 纯零段 | `non_diegetic_music` |
|---|---:|---|---|---:|---|---:|---|
| S01 | 7.999s | 两军对峙，李嗣业拄刀、安守忠立马 | crane / high_angle / front | 0 | **−34.4 / −19.4 dB** | 0 | N/A |
| S02 | 7.999s | 安守忠阵前劝降 | handheld / eye_level / front | 1 | −25.5 / −6.3 dB | 0 | N/A |
| S03 | 7.999s | 陌刀插地立誓 | push_in / low_angle / front | 1 | −27.4 / −4.0 dB | 0 | N/A |
| S04 | 9.416s | 盾墙锁成，安守忠扬鞭下令 | pan / eye_level / front | 1 | −23.2 / −3.1 dB | 0 | N/A |
| S05 | 7.999s | 拔刀怒吼「杀」 | push_in / low_angle / front | 1 | −23.4 / −4.9 dB | 0 | N/A |
| S06 | 9.416s | 号角冲锋，两军对撞 | track / high_angle / front | 0 | **−15.7 / −0.4 dB** | 0 | N/A |
| S07 | 10.124s | 乱军厮杀，两刀相击 | handheld / low_angle / front | 0 | **−20.7 / −1.8 dB** | 0 | N/A |
| S08 | 7.999s | 黄幕定格 | pull_back / eye_level / front | 0 | **−24.0 / −8.8 dB** | 0 | N/A |

### 3.5 核心艺术效果验收指标（逐条）

| # | 指标 | 结果 | 依据 |
|---|---|---|---|
| 1 | **零死寂动作镜**：无对白动作镜声压显著高于 −55 dB，消灭 −91 dB | **达成（声压）**；「能听到清晰物理音效」**未验证**（见 3.6） | 4 个无对白镜均值 −34.4 / −15.7 / −20.7 / −24.0 dB（V28 同类镜为 −91.0 dB）；最静的开场镜逐秒 −32.7 ~ −36.0 dB，是连续风声底而非空档；成片纯数字零时长 0s。 |
| 2 | **零乱加配乐**：全部镜头 `non_diegetic_music == N/A` | **达成** | 8/8 为 N/A（编译审核与台账双重核对）。 |
| 3 | **千军万马史诗尺度**：至少 2 镜呈现延绵至地平线的密集大军、旌旗与黄尘 | **达成（抽帧）** | S06 开场帧：数以千计的骑兵与旌旗从前景排到地平线尽头；S01 末帧黑甲骑兵一线没入尘霾；S08 定格帧军阵横贯画幅。对比图见下。 |
| 4 | **全景生态联动**：前景发力时背景士兵/战马/尘沙/旌旗可见 | **抽帧达成；动态同步未验证** | S03 盾墙压阵、S04 骑兵成列与军阵线、S06 铁骑奔涌黄尘、S07 盾矛旌旗烟尘挤满画幅。抽帧只能证明背景不是空板，不能证明随前景同步运动。 |
| 5 | **短剧节奏**：高潮冲锋与交锋占比 ≥30%，有长短镜或内切快切反差 | **占比达成，反差未达成** | 高潮三镜（S05–S07）27.54s，占 **39.96%**；但内切 **0** 处，单镜 7.5–10.1s 基本均匀，长短反差没有做出来。 |
| 6 | **日常工作台交还** | **达成** | 隔离栈已停、测试根 771.2 MiB、`.env` 与开工快照逐字节一致、原入口启动复验 18 个作品完整可见。见第 4 节。 |

对比图（上：V28 2.8.0；下：本轮 2.9.0）——V28 以近景为主、背景稀疏；本轮广角纵深、军阵铺到地平线：
[xiangji_v28_top_vs_v29_bottom.jpg](../evidence/20261128-cinematic-immersion-foley-v1/xiangji_v28_top_vs_v29_bottom.jpg)

其他证据：[8 镜开/中/末帧](../evidence/20261128-cinematic-immersion-foley-v1/xiangji_v29_8shot_open_mid_end.jpg) · [每镜 4 帧](../evidence/20261128-cinematic-immersion-foley-v1/xiangji_v29_8shot_4frames_each.jpg) · [S06 骑兵长列至地平线](../evidence/20261128-cinematic-immersion-foley-v1/s06_open_cavalry_to_the_horizon.jpg) · [S01 两军](../evidence/20261128-cinematic-immersion-foley-v1/s01_end_two_armies.jpg) · [S04 扬鞭](../evidence/20261128-cinematic-immersion-foley-v1/s04_end_whip_cavalry.jpg) · [S08 相抵](../evidence/20261128-cinematic-immersion-foley-v1/s08_end_blades_locked.jpg)

四项主素材（本机真实生成，经查看原图后晋升）：[李嗣业五视图](../evidence/20261128-cinematic-immersion-foley-v1/master_lisiye_5view.jpg) · [安守忠五视图](../evidence/20261128-cinematic-immersion-foley-v1/master_anshouzhong_5view.jpg) · [场景四视图](../evidence/20261128-cinematic-immersion-foley-v1/master_xiangji_4view.jpg) · [陌刀](../evidence/20261128-cinematic-immersion-foley-v1/master_modao_prop.jpg)

### 3.6 诚实边界与观察记录

1. **人声核查未验证**：本机无可用 ASR（VLM/ASR 路由未配置，审片 advisory 为 `UNAVAILABLE`），无对白镜是否混入幻听人声无法自动核验。已导出 8 镜与成片音轨（WAV，留存于测试根证据目录）供人耳试听；开拍前仅人工修订了 1 处可能的诱导（S06）。
2. **画面瑕疵——两位主将服装互串**：李嗣业的定妆照没有披风，但成片在 S01/S03/S06/S07/S08 里披上了安守忠式深红披风；S02 腰间多出佩刀；S08 里他的兵器变成短剑（应为长柄陌刀）。面容与头盔基本对得上各自的定妆照。两位主将同为唐代甲胄、整体相近，是互串的诱因。
3. **音色是否悦耳、音效是否「清晰」属听感判断**，本轮只有声压数字。
4. **节奏反差未达成**（见 3.5 第 5 条）。无对白镜的 `ambience` 字段导演端留空，声音全部由各时间窗 `sfx` 承载——不影响声场，但与计划「汇总环境底噪」的设想略有出入。
5. **渲染规格变更的影响未做 A/B**：0.7 倍 / 8 步 / 无二采比原任务规格轻，对参考一致性的影响没有对照数据，不能断言服装互串由其引起。
6. **LLM 目录未列出模型**：密钥文件指定的 `deepseek-v4-flash` 可正常生成（结构化探针通过、`model_matches_config: true`），但不在服务商 `/models` 目录里，就绪面板因此显示 `BLOCKED / LLM_MODEL_NOT_LISTED`；导演链路不受该面板拦截。按用户给定的配置原样使用。
7. **`schemas.py` 改动使审片身份（`client_review_identity`）变化**，本轮未重做真实 VLM 正负校准：**未校准**。
8. **Manual4 业务线不经 `H3PromptCompiler`**，不受本轮编译器改动影响。
9. **一集多场的超预算问题未解决**（见 3.1 第 4 条）。
10. **过程失误如实披露**：
   - 本轮首次运行契约 `--check` 时未隔离数据目录，进程导入 `shine.main` 打开了日常库，退出时 SQLite 把既有 WAL 检查点并回 `shine.db`（修改时间变为 21:22:30）。当即核对：`integrity_check ok`、18 个作品 ID 与基线一致、133 个时间列在 20:10 之后写入 0 行、两库大小不变、Alembic 单头；此后所有会导入 `shine.main` 的调用均隔离 `SHINE_DATA_DIR`。
   - 首次启动 8 分片回归时 Git Bash 把脚本路径转坏，进程以 64 退出且被追加的 echo 掩盖成 0，实际未运行；改绝对路径重启，以日志里的真实退出码为准。

---

## 4. 竣工清理与日常工作台交还

- **隔离栈停机**：先经工作台唯一的关闭动作 `POST /api/v1/setup/managed-processes/release`（渲染器 `already_stopped`、租约 `already_released`），再 `scripts/stop_shine.py --data-dir <本轮 data>`（退出码 0）。`18840 / 15200 / 18810 / 8188` 监听数 **0**，`processes.json` 消失，GPU 租约 30 条全部 `RELEASED`、活跃 **0**，显存回到桌面基线。
- **测试根清理**：`scripts/clean_test_workspace.py --work-root <测试根>` 先演练留清单，再 `--apply --prune-links`。执行结果与演练**逐条一致**：删除 **1497.7 MiB**、错误 0 条（隔离 `data\` 的运行时缓存与库、本轮及一次中止回归的 basetemp 等）。
  - 清理执行者按保护规则保留了隔离 `data\comfyops\isolated-packages`（608 MB：本轮经工作台安装器下载的多视角 LoRA，缓存与落位各一份）。按 §6.1「隔离栈竣工时连同 `data\` 整个删掉」另行移除，删前核对三件事：目录内与测试根内联接 **0**；日常数据目录受管包缓存里存在同 SHA-256 的原件（`…\isolated-packages\.cache\548c5797…`），隔离副本是纯重复；日常栈不引用该目录。
  - 隔离栈的渲染器日志、栈日志、运行配方与交接历史已留存在测试根证据目录。
- **量化占盘**：清理后 `<测试根>` 合计 **771.2 MiB**（预算 ≤ 2 GiB），最大条目为往轮证据与 RelayVSR 核心包；本轮证据约 **120 MiB**（成片 28.4 MB、逐镜 31 MB、导出音轨 22 MB、候选原图 19 MB、抽帧与对比图、台账与日志）。
- **日常配置恢复**：仓库根 `.env` 与开工快照**逐字节一致**，SHA-256 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`（全程未变）。
- **用原入口复验**：`启动 Shine 工作台.cmd`（23:57）。更新步骤检测到 17 个已跟踪文件有未提交改动后**跳过自动更新**（未合并、未覆盖）；API `:8000/health` 200（`comfyui`，`worker_online=True`），`data_dir=D:\Shine\data`，库 `sqlite:///D:/Shine/data/shine.db`；实际监听 PID 与 `processes.json` 记录一致（API 30008 / Web 34880），Web `:5173/` HTTP 200，Supervisor 8790；「项目管理」中原 **18** 个作品完整可见，最近一条作品记录更新于 11 月 21 日——本轮未写入任何作品行。工作台现保持运行，代码为本机工作区（`git:d9dbca1+改动`）。
- **Git**：验收与交还复验完成时全部改动仍在工作区（`HEAD` 为 `d9dbca1`）；随后按用户指示以明确路径提交并普通推送 `main`。既有的 11 月 17 日 stash 记录原样未动。
- **只留本机、不入库的证据**：日常作品清单核对结果（含作品标题与 ID）、渲染器日志（含本机安装路径）、分片明细日志与清理清单，均保留在 `<测试根>\acceptance\20261128-immersion-foley\evidence\`。
