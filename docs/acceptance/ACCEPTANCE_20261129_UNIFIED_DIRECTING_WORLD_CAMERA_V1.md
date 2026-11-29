# 验收报告：统一世界舞台与摄影机优先导演体系 V1（H3 编译器 2.10.0）（2026-11-29）

- 开发基线：`main` 分支 `f5664d7`（在本机工作区原地实施并完成跨题材文学验证、真实 GPU 验收与日常交还复验；全程未执行 `reset` / `checkout` 丢弃改动，未自动提交或推送远端；未手改 `copilot/` 业务模块，仅经契约生成器同步 `backend/shine/support/generated/` 两份产物）
- 架构遵循：`AGENTS.md` 核心原则「一套事实、一个裁决、一个执行者」、三条禁令、不可变历史编译器版本铁律、8 分片并行回归及 2026-11-27 日常工作台原入口交还裁定
- 计划文档：[plan_20261129_unified_directing_world_camera_v1.md](../plan_20261129_unified_directing_world_camera_v1.md)（Phase 1 + Phase 2）

---

## 1. 实现内容

### 1.1 Phase 1：世界状态字段、容错归一、四条电影公理与 `H3PromptCompiler 2.10.0`

1. **`CharacterPlacement` 扩展与空值兼容**（[schemas.py](../../backend/shine/schemas.py)）：新增可选 `gaze_target`（≤120 字）与 `prop_state`（`held | drawn | planted_or_placed | concealed`）；通过 `@model_serializer(mode="wrap")` 在字段为空时省略键名，保证既有 `ShotSpec` 与历史快照字节零漂移。
2. **结构化容错归一化**（[crew_salvage.py](../../backend/shine/agents/crew_salvage.py)）：新增 `camera_setup`、`prop_state` 字段别名与同义词折叠（未知枚举软降级为 `None`），以及 `SceneStage` / `StageActorAnchor` 字段别名归一化与边界裁剪。
3. **唯一连续性裁决口落地 4 条通用电影公理**（[continuity_engine.py](../../backend/shine/agents/continuity_engine.py)、[errorActions.ts](../../frontend/src/errorActions.ts)）：
   - `SPEAKER_NOT_PRIMARY_FOCUS`：单人说话镜禁止沉默角色占更近前景压制说话人，且有明确单一说话人时 `camera.focus_subject` 必须指向说话人；
   - `MISSING_REVERSE_ANGLE_COVERAGE`：≥4 镜的多角色对峙/交替对话场景禁止全程锁死单一 `scene_angle`（如全片 `front`），且不得让任一有台词对手 `0` 焦点镜头；
   - `STAGING_BACK_TO_OPPONENT`：正面交锋/对峙/冲锋镜头禁止将前景角色摆成 `facing_camera / three_quarter_*` 而把中后景对手留在身后（`ots_focus` 配前景 `back_to_camera` 除外）；
   - `CROSS_SHOT_PROP_STATE_CONFLICT` 统一收口：`_closing_prop_state_map()` 优先读取结构化 `prop_state` 并保留文本正则兜底，同套规则同时覆盖武器插地/拔出与桌台道具取放。`REFUSAL_LABELS` 与 `_REPAIRS` 扩至 35 条，并在 `english_prose_fields()` 纳入 `scene_stage` 英文检查。
4. **`H3PromptCompiler` 升级 `shine-h3-compiler/2.10.0`**（[compiler.py](../../backend/shine/h3/compiler.py)）：
   - 冻结 `2.9.0` 至 `LEGACY_290_VERSIONS`（`<= 2.9.0` 历史版本逐字节不变回放）；
   - 机位优先语序：在 `In frame:` 之前插入由 `camera_setup` + `focus_subject` 决定的机位叙事句（内部枚举键名全程屏蔽）；
   - 将 `_FACING_PHRASE_V210` 中的透镜诱拐短语 `turned three-quarter toward screen-right/left` 改为 `angled toward screen-right/left`；
   - 按 `prop_state` 精确生成 `In frame:` 道具短语：`planted_or_placed` 写为 `with hands gripping the already-planted/placed <prop> from 0.0s`（消除误导性 `holding`），`concealed` 起手不写 `holding`；
   - 安全解析 `gaze_target`（单人镜头若误指离场 token 自动折算为 `the opposing counterpart off-frame`）；
   - 多角色单人说话镜在 `<d>` 标签后追加 `while the silent performer keeps mouth firmly closed and gaze fixed on <Speaker>`（落在 `DIALOGUE_SENTENCE_RE` 边界之后，零 `H3_TIMING` 误报）。

### 1.2 Phase 2：世界舞台与摄影机优先导演调度

1. **先立 `SceneStage`、再让摄影机绕世界调度**（[scene_director.py](../../backend/shine/agents/scene_director.py)）：新增 `SceneStage`（`layout_summary`、`actors[]`、`extras_ecology`）挂在 `SceneShotBoard` 顶部；`DirectedCamera` 新增 `camera_setup` 与 `focus_subject`；`scene_director_prompt()` 收敛为三条通用导演核心法则并由 `landing_rows()` 完整透传至 `shot.camera` 与 `shot.blocking.placements`。
2. **机位感知的表演精修**（[acting_director.py](../../backend/shine/agents/acting_director.py)）：`build_acting_group_payload()` 透传 `scene_stage` 摘要、`camera_setup`、`focus_subject`、`gaze_targets` 与 `prop_states`；提示词新增 Rule 11 机位自适应表演密度，禁止在 `flank_axis_two_shot / dynamic_orbit / establishing_wide` 双人交锋镜里为拍正脸而令角色扭头看镜头，并加固 Rule 9 保护离散道具交接动词。

### 1.3 真实 LLM 验收中检出并闭环的边界修复

在隔离栈使用真实 DeepSeek（`deepseek-v4-flash`）跑《香积寺大战》时暴露出两处真实边界问题，当场定位修复并补写回归单测：

| 问题 | 根因 | 修复（收敛在唯一位置） |
|---|---|---|
| 连续 4 次 `SCHEMA_VALIDATION_FAILED`（`scene_stage.layout_summary` / `world_zone` 超长） | `StageActorAnchor.world_zone` 上限 40 字、`SceneStage.layout_summary` 上限 240 字，史诗战场多阵营方位描写易超限 | [scene_director.py](../../backend/shine/agents/scene_director.py) 放宽至 `world_zone=120 / faces_target=160 / stance=160 / layout_summary=500 / extras_ecology=500`；[crew_salvage.py](../../backend/shine/agents/crew_salvage.py) `_clamp_stage_text()` 按词边界安全裁剪 |
| 两次 `CROSS_SHOT_PROP_STATE_CONFLICT`（`s6: planted_to_held_without_pull`） | 剧本「黄土」被 DeepSeek 译为 `loess` 与分词 `tearing out of the packed loess`，原正则地貌词组缺 `loess` 及分词形态，导致前镜拔刀关闭态未被识别为 `held` | [continuity_engine.py](../../backend/shine/agents/continuity_engine.py) 提取共享 `_GROUND_WORDS`（纳入 `loess / sand / clay / turf / slope / stone / rock`）并扩展 `_PULL_VERB_RE` 分词与 `<verb> <blade> free` |

---

## 2. 离线回归证据

- **新增单测（14/14 通过）**：
  - [test_unified_world_camera_v210.py](../../backend/tests/test_unified_world_camera_v210.py)（**11 用例**）：`CharacterPlacement` 空值省略、`crew_salvage` 同义词与超长 `scene_stage` 裁剪、`loess` 拔刀跨镜状态转移、4 条通用电影公理正反例拦截与修复指令、`2.10.0` 机位优先语序/视线/道具态/闭口锁、`2.9.0` 冻结回放；
  - [test_camera_first_directing_e2e.py](../../backend/tests/test_camera_first_directing_e2e.py)（**3 用例**）：室内双人文戏 + 宏大战场双题材端到端模拟。
- **既有测试同步**：7 个测试文件同步适配 `2.10.0` 版本哨兵与 35 条拒绝码。开工前采集的 11 条 `shine-h3-compiler/2.9.0` 提示词基准哈希回放验证 **11/11 逐字节一致（0 差异）**。
- **最终 code 后端 8 分片全量回归**：`CODEBUDDY_SAFE_DELETE_ENABLED=0 .\run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8`
  - 结果：**8/8 分片全部退出码 0，`files=332`，`shards_with_failure_markers=0`，墙钟 `744.4s`**（`chunk-0` 744.1s / `chunk-1` 678.0s / `chunk-2` 712.6s / `chunk-3` 714.0s / `chunk-4` 731.9s / `chunk-5` 727.1s / `chunk-6` 650.5s / `chunk-7` 733.8s）；各日志无 `FAILED` / `ERROR` 行，归档 `shards-20261129-023249-657`（[backend_shards_final.log](../evidence/20261129-unified-directing-world-camera-v1/backend_shards_final.log)）。
- **前端全量**：`npx tsc --noEmit` **0 错误**；`npx vitest run --no-file-parallelism` **100 文件 / 524 用例全绿**（145.30s）；`npm run build` 成功（1.59s）。
- **静态检查 / 契约 / Alembic / 卫生 / 密钥防泄漏**：
  - 本轮所有修改与新增后端文件 `ruff check` **All checks passed!**；
  - `generate_shine_copilot_contracts.py --check` 与 `generate_copilot_knowledge.py --check` **ok**（`app=2.2.0 actions=40 knowledge=22 discovered=462`）；
  - `alembic heads` 单头 `f180f0010010`；
  - 密钥防泄漏扫描：`git diff`、入库证据及测试根文本证据中明文 Key 命中数 **0**。

---

## 3. 跨题材文学验证与《香积寺大战》真实 GPU H3 出片验收

### 3.1 隔离环境与配置

- **隔离栈**：`start_shine.ps1 -DataDir <测试根>\acceptance\20261129-world-camera-v1\data`（独立 `SHINE_RUNTIME_ENV_PATH`），端口 API `18840` / Web `15200` / Supervisor `18810`，渲染器沿用本机规范安装 `<规范渲染器目录>`（端口 `8188`）；全程未触碰日常端口或 `<日常数据目录>`。
- **LLM**：从用户测试密钥文件内存读取 DeepSeek 配置（`deepseek-v4-flash`）注入隔离栈受保护密钥库（Key 全程不打印、不落仓）。结构化生成探针通过（`generation_ok=true`, `structured_output_ok=true`, `model_matches_config=true`, `1086ms`），绑定全部 15 个文本角色路由。
- **基础配置与出图资源**（经 `POST /api/v1/setup/prepare/execute` 单一任务 `setup-5bf6b8263e15` 全自动完成）：11 步全部 `DONE`（`TOOL_REPAIR` SKIPPED），核验既有 H3（43.98 GB）与 Qwen-Image 权重零复制零下载、拉取并校验多视角 LoRA `qwen-image-2.1-lora-multiple-angles`（SHA-256 `548c57977c3f1c09…`）、Ref2VA 服务合同核验激活、`IMAGE_SAMPLES`（人物/场景/道具各 1）与 `IMAGE_EDIT_SAMPLES`（I2I/INPAINT/MULTIREF/WARDROBE/RGBA 5 种模式）全部真实验证通过；`character_sheet` 与 `scene_sheet` LoRA 均 `READY`。

### 3.2 跨题材真实 LLM 文学与编译链验证（不手改分镜）

详细逐镜明细见 [literary_and_compile_summary.md](../evidence/20261129-unified-directing-world-camera-v1/literary_and_compile_summary.md)。

| 维度 | 题材 A：《雨夜钟表铺》（室内双人悬疑文戏） | 题材 B：《香积寺大战》（宏大战争动作戏） |
|---|---|---|
| 作品 ID / 时长 / 镜数 | `39177cb2-8149-421e-aae0-f4bee1d4bf56` / **64.0s** / 8 镜 | `a4376a39-31ae-45ac-b124-0521baacab31` / **62.0s** / 8 镜 |
| `scene_stage` | 自动建柜台内外双方位 + 雨夜门窗生态（2 锚点） | 自动建左坡唐军盾阵/右坡叛军铁骑 + 对冲旷野（2 锚点） |
| `scene_angle` 覆盖 | `front, front, reverse, front, reverse, reverse, left, front` | **`front, reverse, front, reverse, front, left, right, front`**（全四视角） |
| `camera_setup` | `establishing_wide` / `flank_axis_two_shot`×3 / `single_focus`×3 / `insert_detail` | `establishing_wide`×2 / `single_focus`×4 / `dynamic_orbit` / `flank_axis_two_shot` |
| `continuity_engine` | `accepted=True`，refusals `[]`，warnings `[]` | `accepted=True`，refusals `[]`，2 条非阻塞 `FOREGROUND_PARALLAX_CONTAMINATION` |
| `prop_state` 与 `2.10.0` 编译 | 柜台怀表/钥匙 `planted_or_placed` 在 `<Subject 1>` 句零误导 `holding`；8/8 镜 `2.10.0` 0 告警，`non_diegetic_music=N/A` | 拔刀镜 S5 `planted_or_placed` 起手；8/8 镜绑定真图后 `2.10.0` 编译 0 告警，`non_diegetic_music=N/A` |
| 说明 | **仅文学与官方编译/绑定验证**（上传纯色占位图完成官方编译链路，**未跑 GPU 视频渲染**） | **完整进入真机 GPU 材质生成 + H3 Ref2VA 渲染交付** |

### 3.3 《香积寺大战》真实主素材与 H3 Ref2VA 渲染产出

1. **六项真实 GPU 主素材**（Qwen-Image 2.1 + `<mva>`，逐张查看原图无穿帮后经官方授权入口晋升锁定）：
   - [李嗣业五视图](../evidence/20261129-unified-directing-world-camera-v1/master_lisiye_5view.jpg)（`c1dffdfe`，3584×2016，无披风红袍唐甲）
   - [安守忠五视图](../evidence/20261129-unified-directing-world-camera-v1/master_anshouzhong_5view.jpg)（`404eb404`，3584×2016，毛领黑甲红缨盔暗红披风）
   - [香积寺外旷野四视图](../evidence/20261129-unified-directing-world-camera-v1/master_xiangji_4view.jpg)（`ff935584`，2752×1600，`front_wide / left_quarter / right_quarter / reverse_wide` 全空景零人物零文字）
   - [陌刀](../evidence/20261129-unified-directing-world-camera-v1/master_modao_prop.jpg)（`be87847f`）· [横刀](../evidence/20261129-unified-directing-world-camera-v1/master_hengdao_prop.jpg)（`202493d8`）· [黑马](../evidence/20261129-unified-directing-world-camera-v1/master_blackhorse_prop.jpg)（`9ca1bf0c`）
2. **真实 H3 渲染参数与运行账本**：
   - 渲染策略：`Ref2VA` / `h3-ref2va-int8-convrot` / **`pdd8`** / `second_pass.enabled=false` / `upscale.enabled=false` / `style_loras=[]` / **`928×544 @ 24fps`**（0.7 倍标准横屏）；
   - Production Run `94ef451c-5dac-4f1c-8deb-ee3e14db3808`（序列 `aa58fbeb` 6 镜 + `c7eeb096` 2 镜）：**COMPLETED**，总墙钟 **1623.6s（27.1 分钟）**，**8/8 镜一次尝试即 `PASSED`**（0 重试、0 OOM），28 条 GPU 租约全部 `RELEASED`（活跃 **0**）；
   - 规则包：`shine-h3-rules/1.1.0` 对 8 个真实执行 `RenderRequest` 校验 **8/8 `passed=true`（0 违规、0 告警）**；
   - **成片交付**：`c441b630-fa4d-4569-8c53-eca5ba35abf7`（SHA-256 `9d95ec3e417a5df54d0987f0fb4cf1f8cea351be311c316a7e49f9b8f937d24f`），**63.854s**（60±10s 窗内），`928×544 @ 24fps`，`27,486,189` 字节（26.21 MiB），`ffmpeg -v error -f null -` 解码 **0 错**，音轨均值 **-22.9 dB** / 峰值 **-3.9 dB** / ≥0.5s 纯零段 **0s**。
   - 质量门如实状态：技术门 `technical = passed`（8/8），`semantic / audio / style` 为 `unavailable / not_run`，`final = needs_review`（8/8）——本机未配置原生 VLM/ASR 审片路由，未伪报 `accepted`。

| 镜 | 时长 | 衔接 | 机位模板 / 高度 / 视角 | 实际送入参考槽位（`reference_manifest`） | 对白 | 音轨均值 / 峰值 / 尾0.6s | `non_diegetic_music` | 抽帧图 |
|---|---:|---|---|---|---:|---|---|---|
| S1 | 9.416s | `cut` | `establishing_wide` / `high_angle` / `front→left` | `<Subject 1>:李嗣业`, `<Subject 2>:安守忠`, `<Picture 3>:横刀`, `<Picture 4>:黑马`, `<Picture 5>:opening:front`, `<Picture 6>:ending:left`, `<Picture 7>:陌刀` (7/9) | 0 | **-27.6 / -11.0 / -34.2 dB** | N/A | [s1_dense.jpg](../evidence/20261129-unified-directing-world-camera-v1/s1_dense.jpg) |
| S2 | 6.583s | `cut` | `single_focus` / `low_angle` / `reverse` | `<Subject 1>:安守忠`, `<Picture 2>:横刀`, `<Picture 3>:黑马`, `<Picture 4>:angle:reverse` (4/9) | 1 | -20.5 / -3.9 / -15.9 dB | N/A | [s2_dense.jpg](../evidence/20261129-unified-directing-world-camera-v1/s2_dense.jpg) |
| S3 | 7.999s | `cut` | `single_focus` / `eye_level` / `front` | `<Subject 1>:李嗣业`, `<Picture 2>:angle:front`, `<Picture 3>:陌刀` (3/9) | 1 | -23.9 / -5.2 / -19.8 dB | N/A | [s3_dense.jpg](../evidence/20261129-unified-directing-world-camera-v1/s3_dense.jpg) |
| S4 | 7.999s | `cut` | `single_focus` / `eye_level` / `reverse` | `<Subject 1>:安守忠`, `<Picture 2>:angle:reverse` (2/9) | 1 | -25.8 / -7.5 / -21.6 dB | N/A | [s4_dense.jpg](../evidence/20261129-unified-directing-world-camera-v1/s4_dense.jpg) |
| S5 | 7.999s | `cut` | `single_focus` / `low_angle` / `front→right` | `<Subject 1>:李嗣业`, `<Picture 2>:opening:front`, `<Picture 3>:ending:right`, `<Picture 4>:陌刀` (4/9) | 2 | -22.3 / -4.2 / -17.6 dB | N/A | [s5_dense.jpg](../evidence/20261129-unified-directing-world-camera-v1/s5_dense.jpg) |
| S6 | 7.999s | `cut` | `establishing_wide` / `high_angle` / `left→right` | `<Subject 1>:李嗣业`, `<Subject 2>:安守忠`, `<Picture 3>:opening:left`, `<Picture 4>:ending:right` (4/9) | 0 | **-20.6 / -5.9 / -19.7 dB** | N/A | [s6_dense.jpg](../evidence/20261129-unified-directing-world-camera-v1/s6_dense.jpg) |
| S7 | 6.583s | `cut` | `dynamic_orbit` / `low_angle` / `right→front` | `<Subject 1>:李嗣业`, `<Subject 2>:安守忠`, `<Picture 3>:黑马`, `<Picture 4>:opening:right`, `<Picture 5>:ending:front`, `<Picture 6>:陌刀` (6/9) | 0 | **-21.1 / -4.6 / -19.2 dB** | N/A | [s7_dense.jpg](../evidence/20261129-unified-directing-world-camera-v1/s7_dense.jpg) |
| S8 | 9.416s | `last_frame` | `flank_axis_two_shot` / `eye_level` / `front` | `<Subject 1>:李嗣业`, `<Subject 2>:安守忠`, `<Picture 3>:黑马`, `<Picture 4>:angle:front`, `<Picture 5>:continuity_derivative` (5/9) | 0 | **-24.2 / -9.8 / -24.6 dB** | N/A | [s8_dense.jpg](../evidence/20261129-unified-directing-world-camera-v1/s8_dense.jpg) |

全片总览抽帧图：[8 镜起/中/末帧](../evidence/20261129-unified-directing-world-camera-v1/xiangji_v210_8shot_open_mid_end.jpg) · [8 镜每镜 4 帧](../evidence/20261129-unified-directing-world-camera-v1/xiangji_v210_8shot_4frames_each.jpg) · [成片与分镜指标 JSON](../evidence/20261129-unified-directing-world-camera-v1/production_audit_summary.json)。

### 3.4 五项核心艺术与导演效果验收指标

| # | 指标 | 结论 | 抽帧与音轨实证 |
|---|---|---|---|
| 1 | **双方对峙真正面对面**（无对着自己军阵或侧看镜头） | **达成** | `s1` 高位升降俯瞰：左岸唐军盾阵、右岸叛军铁骑，李嗣业站左向右、安守忠骑黑马在右向左隔空正面相对；`s7` 环绕与 `s8` `last_frame` 双人交锋全程李左安右面对面交击，无扭头看镜头。 |
| 2 | **双方喊话口型精准落于各自说话人嘴上**（无前景沉默角色替中景对手喊话） | **达成** | 4 句对白分别落在纯单人焦点正反打：`s2`（`reverse` 安守忠单人横刀前指开口劝降）、`s3`（`front` 李嗣业单人插刀怒吼立誓）、`s4`（`reverse` 安守忠单人扬鞭下令）、`s5`（`front→right` 李嗣业单人拔刀喊杀），每镜只出现对应说话人。 |
| 3 | **拔刀镜从 `0.0s` 直接起拔，绝不重插一遍地板** | **达成** | 见 [s5_dense.jpg](../evidence/20261129-unified-directing-world-camera-v1/s5_dense.jpg)：`0.15s` 李嗣业双手已紧握插在黄土堆中的刀柄（无重新抬刀下劈插地），`1.60s` 蹬地拔起土屑飞溅，`3.20s–7.80s` 顺势举刀向前喝杀。 |
| 4 | **两军对撞与白刃格挡正面迎撞、面对面格挡** | **达成** | `s6`（`left→right`）左方唐军与右方叛军铁骑在沙尘中迎面冲撞对冲；`s7`（`right→front`）安守忠正面策马直冲、李嗣业横持长柄迎击迸出火星；`s8` `last_frame` 紧接 `s7` 火星锁刀画面拉远收尾。 |
| 5 | **物理 Foley 音效（无 `-91 dB` 死寂）+ `non_diegetic_music: N/A` + 纵深与生态联动** | **达成（声压与视觉抽帧）；听感清晰度与防幻听人声未自动校准（见 3.5）** | 4 个无对白镜均值声压 **-27.6 / -20.6 / -21.1 / -24.2 dB**（全片 0s 纯零段），8/8 `non_diegetic_music=N/A`；`s1` 至 `s8` 盾墙、长矛、黑甲铁骑与红旗漫布地平线，烟尘土屑随动作实时起落。 |

### 3.5 诚实边界声明

1. **轻微道具与服饰细节瑕疵**：`s1` 与 `s8` 远中景中李嗣业身上出现暗红披风（其五视图定妆照无披风）；`s7` / `s8` 中李嗣业所持陌刀在动态交击帧更偏长矛/长枪形制；上述均不影响主叙事连贯与面对面空间关系，如实记录。
2. **原生 VLM / ASR 审片未校准**：本轮修改了 `client_review_identity` 钉住的 `backend/shine/schemas.py`，未重做本地原生 VLM 正负样本校准，如实标记为**未校准**（不复用旧校准证据）；成片是否含极微弱幻听人声未做自动 ASR 核验（已保留各镜 WAV 音轨于本机测试根证据目录）。
3. **LLM 模型目录差异**：`deepseek-v4-flash` 在服务商 `/models` 接口中未列出（连接探测返回 `LLM_MODEL_NOT_LISTED`），但真实结构化生成探针与全部 15 个剧本/导演角色调用均实测通过。
4. **Manual4 生产线**：不经 `H3PromptCompiler` 与导演七阶段，不受本轮改造影响。

---

## 4. 竣工清理与日常工作台交还

- **隔离栈停机**：先经 `POST /api/v1/setup/managed-processes/release` 释放管理进程（3 条历史记录 `already_stopped / already_released`，0 拒绝），再经 `scripts/stop_shine.py --data-dir <测试根>\acceptance\20261129-world-camera-v1\data` 停止整栈；`18840 / 15200 / 18810 / 8188` 监听数 **0**，`processes.json` 消失，GPU 租约 28 条全部 `RELEASED`（活跃 **0**），显存回到桌面基线（`494 MiB / 16303 MiB`）。
- **测试根清理与占盘核对**：
  - `scripts/clean_test_workspace.py --work-root <测试根>` 先演练后加 `--apply --prune-links` 执行，结果与演练逐条一致：**删除 855.5 MiB、错误 0 条**（含隔离库、分片 `bt-*` 等）；
  - 对隔离 `data\` 内按保护规则留下的 `comfyops\isolated-packages`（608.1 MiB，本轮下载的多视角 LoRA 副本）核对三件事：目录内联接 **0**、`<日常数据目录>\comfyops\isolated-packages\.cache\548c5797…` 存在同 SHA-256 原件、日常库 `shine.db` 对本轮隔离目录引用 **0** 后，留存 `comfyops` 轻量日志入证据目录并将隔离 `data\` 与本轮 `manual\` 目录整棵移除；
  - 最终 `<测试根>` 总占盘 **`874.4 MiB`**（远低于 `≤ 2 GiB` 预算），其中本轮证据目录 `103.2 MiB`（含 63.85s 成片 MP4、8 镜分片 MP4 与导出 WAV、6 项原图与各镜高清抽帧）。
- **日常配置与原入口复验**：
  - 仓库根 `.env` 与开工快照逐字节一致，SHA-256：**`931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`**；
  - 通过原日常入口 `启动 Shine 工作台.cmd` 复验启动：更新脚本检测到 16 个已跟踪文件有未提交改动后跳过自动更新，API `:8000/health` 返回 200（`comfyui`、`schema_up_to_date=true`），`worker_online=True`，`data_dir=<日常数据目录>`，`processes.json` 记录 PID（API `36468`、Web `6328`）与实测监听一致，Web `:5173/` HTTP 200，Supervisor `:8790` 正常监听，原 **18** 个日常作品（`4ed4bae7…` 至 `2ef51fa9…`，最近更新停在 11 月 21 日）完整可见、零污染。
- **Git 状态**：所有改动保留在当前本地 `main` 工作区（未 `commit`，未 `push`），保留既有的 `.trae/` 与 `.vite/` 未跟踪目录。
