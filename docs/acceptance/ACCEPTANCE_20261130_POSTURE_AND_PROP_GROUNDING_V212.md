# 跨镜姿态连贯与非手持道具接地验收

2026-11-30 · `shine-h3-compiler/2.12.0`

**离线回归（全量 8 分片 + 309 例最终复跑）与 8 镜真机快速复验全部通过。**

基于 `main`（`d42352e8`，`shine-h3-compiler/2.11.0`）在本机主仓原地实施，严格遵守 `AGENTS.md` §1 三原则（一套事实、一个裁决、一个执行者），未新增数据库表或平行检查链，保持角色定妆图优先句、`non_diegetic_music = N/A` 及 `<= shine-h3-compiler/2.11.0` 全部历史版本字节回放 100% 不变。

## 修复内容

| 修复项 | 落点与机制 | 结论 |
| --- | --- | --- |
| 1. 全姿态状态机与硬切连续性裁决 | `backend/shine/agents/continuity_engine.py` 将 `_mount_state_from_text()` 泛化为 `_body_posture_state_from_text()`（覆盖 `mounted` / `seated` / `standing` / `kneeling` / `lying`），在 `_judge_cross_shot_physical_state()` 中跨 `cut` 硬切与 `last_frame` 统一拦截无过渡的 `seated -> standing -> seated` 突变并返回 `CROSS_SHOT_MOUNT_CONFLICT` 定向返修提示；异地开场（如外景庭院切入内景桌旁）按 `scene_location` 边界隔离。 | 已验证 |
| 1b. Stage A / B-1 / 合流坐姿与支撑锚定 | `backend/shine/agents/scene_director.py` 在 Stage A / B-1 提示词、`build_narrative_spine()`、`skeleton_to_board_stub()`、`merge_chunked_shotboard()` 与 `landing_rows()` 中透传并强化 `scene_stage.actors[].stance`，未起身镜头的 `blocking.placements[].posture` 显式保留 `seated` 与物理支撑物（如 `seated at the wooden table`），并汇总节拍 `prop_anchors` 至 `ShotSpec.prop_anchors`（为空时序列化省略，历史快照零漂移）。 | 已验证 |
| 2. 按镜严格裁剪未互动道具参考图 | `backend/shine/services.py` 在 `build_reference_manifest()` 唯一入口增加 `_prop_is_active_in_shot()`，仅当道具在 `blocking.placements[].props`（且 `prop_state != "concealed"`）或 `visual_description` / `story_beat` / `internal_cuts` / `timeline[].action` / `focus_subject` / `prop_anchors` 实际出现时才装入 `<Picture k>`；纯环境或未交互道具自动裁剪。 | 已验证 |
| 3. 非手持道具物理支撑面锚定（`2.12.0`） | `backend/shine/h3/compiler.py` 新增 `LEGACY_ACTING_V211_COMPILER_VERSION = "shine-h3-compiler/2.11.0"`、`LEGACY_2110_VERSIONS`、`KNOWN_COMPILER_VERSIONS`，升版至 `shine-h3-compiler/2.12.0`（开关 `grounding_v212`）。当绑定非手持 `prop` `<Picture k>` 时，`_subject_definitions()` 与 `[Shot 1]` 优先读取 `prop_anchors` / `placed` 支撑短语（如 `resting flat on the wooden table`、`mounted on the wooden wall bracket`）并显式锚定重力接触。 | 已验证 |

## 离线回归与静态校验

- 新增专项回归 [test_posture_and_prop_grounding_v212.py](../../backend/tests/test_posture_and_prop_grounding_v212.py) 26 例（含 5 姿态状态机、`seated -> standing -> seated` 硬切拦截与显式 `stands up` / `sits down` 放行、跨地点开场隔离、Stage A/B-1/合流保留 `seated at the wooden table`、未交互/隐藏油灯裁剪与手持/桌面保留、`2.12.0` 桌面/壁架非手持支撑锚定、`2.11.0` 全部 11 条基准 SHA-256 字节零变化回放）。
- 全量后端 8 分片回归（`.\run_backend_shards.ps1 -WorkRoot F:\ShineTest -Shards 8 -KeepRuns 100`）：339 个测试文件、8/8 分片退出码 0、0 个 `FAILED`/`ERROR`，墙钟 763.4s，日志归档 `shards-20261130-225431-784`。（注：首轮全量曾触发 `test_support_copilot_v21/v3` 因 `ShotSpec` 新增可选 `prop_anchors` 需重生成契约，以及 `test_literary_v51_decoupled_and_concurrent` 并发时序抖动；重生成 Copilot 契约并通过 `--check` 后重跑 8 分片全绿。）
- 最终一处 `scene_location` 边界补丁及新增用例后，定向复跑 15 个核心模块共 309 例（含 `test_posture_and_prop_grounding_v212.py` 26 例）全部通过；修改文件 `ruff check`、`git diff --check`、Copilot 契约与知识清单 `--check` 全过，Alembic 单头 `f180f0010010`。

## 真机快速复验（RTX 5080 · 0.5× · PDD 8 步 · 无二采 · 无超分 · 8 镜）

隔离作品 `35ba771c-2c53-45dd-96bb-e57d5f984690` 在隔离数据目录（端口 API `18880` / Web `15280` / ComfyUI `8199`）上执行真实 `h3-ref2va-int8-convrot` 串行批次 `c3357d40-2be4-4a47-aeca-c71b04307e51`，输出固定为 `672×384 @ 24 FPS`、`pdd8`、`second_pass.enabled=false`、`upscale.enabled=false`：

| 镜头 | 参考数 / 图位 | 实测时长 | 验收焦点与视觉核查 |
| --- | --- | ---: | --- |
| S01 | 2 (`<Subject 1>`, `<Picture 2>`) | 5.166 s | **故意绑定油灯但无交互**：`services.py` 成功裁剪油灯，人物推门进院画面无任何悬浮油灯 |
| S02 | 4 (`<Subject 1..2>`, `<Picture 3..4>`) | 5.166 s | 双人**坐桌对谈**，非手持油灯 `<Picture 4>` 注入 `resting flat on the wooden table`，稳放桌面无悬浮 |
| S03 | 2 (`<Subject 1>`, `<Picture 2>`) | 5.166 s | Stage B-1 缺省 `seated` 经合流自动补全 `seated at the wooden table`，硬切后保持坐姿 |
| S04 | 2 (`<Subject 1>`, `<Picture 2>`) | 5.166 s | Stage B-1 仅写 `seated` 经合流补齐 `at the wooden table`，反打硬切保持坐姿 |
| S05 | 4 (`<Subject 1..2>`, `<Picture 3..4>`) | 5.166 s | 硬切回双人坐桌，油灯 `<Picture 4>` 稳放木桌中央 |
| S06 | 3 (`<Subject 1..2>`, `<Picture 3>`) | 5.874 s | 0.20s 两人均坐桌，1.64s–5.67s 显式起身站立，另一人继续坐桌 |
| S07 | 3 (`<Subject 1>`, `<Picture 2..3>`) | 5.166 s | 承接起身转折站立并**手持**油灯（`prop_state=held`） |
| S08 | 3 (`<Subject 1>`, `<Picture 2..3>`) | 5.166 s | 手持点燃的油灯走向门外，无悬浮穿帮 |

- **技术与视觉结果**：8/8 镜一次通过（`PASSED`），批次 `COMPLETED / RELEASED`，12 条 GPU 租约全部 `RELEASED`，所有提交图均校验 `graph_sha256`、`PDD 8 steps`、`SamplerCustomAdvanced = 1` 与 `non_diegetic_music = N/A`。
- **交付成片**：交付单 `a11f5c5b-c449-487d-b614-d689711a06df` 为 `DELIVERED`，产物 `40eead14-a5a5-45d5-83c1-92350e145166` 共 `42.062663 s`（`1,009` 帧、`5,115,119` 字节、FFmpeg 全流解码退出码 `0`），SHA-256 `2591fab9dc27c839c00ede3d2e5533ef9188b9675131ab9574c7105daf2e7173`。
- 证据归档：[接触表](../evidence/20261130-v212-posture-grounding/contact-sheet.jpg) · [逐镜与交付审计](../evidence/20261130-v212-posture-grounding/real-h3-audit.json) · [8镜编译输入与提示词](../evidence/20261130-v212-posture-grounding/eight-shot-inputs.json)。

## 清理与日常入口基线核对

- 隔离栈已通过 `POST /api/v1/setup/managed-processes/release` 与 `scripts/stop_shine.py` 停机，端口 `18880 / 15280 / 18791 / 8199` 无残留监听。
- `scripts/clean_test_workspace.py --work-root F:\ShineTest --apply --prune-links` 已清理本轮隔离数据目录与临时 basetemp 共 `661.4 MiB`（0 错误）。
- 仓库根 `.env` SHA-256 保持 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8` 未变，日常数据库 `D:\Shine\data\shine.db` 20 部原作品完好未触碰。
