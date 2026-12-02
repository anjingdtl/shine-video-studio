# H3 Skill 增量内化与双流水线对齐验收

2026-12-02 在本机主仓 `main` 开发。开工时 `HEAD`、`origin/main` 与远端均为 `a23017924ce16044067c45138f9954e50dbd717f`。本轮目标版本为 `shine-h3-compiler/2.17.0`。 [建设方案](../plan_20261202_h3_skill_internalization.md)

## P1 共享审校、四阶微修与编译器

| 核验项 | 实现与证据 |
| --- | --- |
| 双线防坑 | 两条线均调用 `foundation/h3_audio.py::find_h3_antipitfall_findings`。六项均为 `warning`。当画外音邻近缺少闭嘴描述时报告 `H3_VOICEOVER_LIPS`，引号和 `<d>` 中的字样不触发。 |
| 四阶 Stage 3 | 既有草稿入口增加预览操作。A 档清理 Markdown、规范标题并转换明确的裸否定运镜，保留人物动作与 `<d>`。B 档仅建议空白段，C 档保留原意并建议空间参照、物理推进及环境与动作拟音。引用检查读取现有绑定顺序，指出 `<Subject>` 与 `<Picture>` 对应错误。 |
| 四阶版本 | 预览零写入。显式确认复用 `save_prompt_draft` 建立新 `M4ManualPromptRevision`。导入、普通保存、冻结不再改写 `<d>`。已冻版本的提示词及 SHA-256 保留。 |
| 双人影艺参考 | 双人站位、舞台武器归属与回稳、过肩机位与剪辑选择由既有 Skill 选择器按 `combat` 和 `multi_character` 共同命中。结构化旁白单独命中闭嘴指导。普通双人文戏的注入文本与 token 数逐项相同。 |
| 编译器 2.17.0 | 通过 `entity_id` 合并同一人物的语义 `<Subject N>`，保留每张 `<Picture N>`、真实传输槽位和原始 manifest。正常对白保留对应人物的发声指令，旁白段内给可见演员追加闭嘴锚句。 |

## P2 DynamicVRAM 与专用 Motion LoRA

- `HostBuffer.read_file_slice failed` 的具体签名优先于伴随的 CUDA OOM 文案。两线沿现有失败路径保留 `COMFY_DYNAMIC_VRAM_PINNED_MEMORY` 和启动参数建议。本轮没有人为制造真机显存故障。 [ComfyUI 启动参数](https://github.com/Comfy-Org/ComfyUI/blob/master/comfy/cli_args.py)
- 常规 Ref2VA 动态策略从镜头已有运镜意图调用 `resolve_h3_motion_loras`。请求冻结专用 LoRA 文件名、SHA-256、权重和执行图。Worker 按冻结值核验实际可见性与文件字节，LowVRAM 两种图形态共用既有判定。触发 caption 进入参数化提交图的画面段，编译器的提示词原文、对白、音频段及其哈希保持原值。
- 缺少专用权重时使用原生 H3。常规文戏、显式静态 profile 和已冻结的人工原文不参与自动 Motion LoRA 选择。测试也覆盖通用 Jojocodex 禁用、专用 LoRA 文件替换拒绝，以及权重后来到位时先前已冻结的原生图照常提交。

## 离线回归

| 检查 | 结果 |
| --- | --- |
| 历史编译回放 | PASS。使用 `git show a2301792:backend/shine/h3/compiler.py` 加载发布版编译器，对照 24 个版本 × 11 组，共 264 组所有 `CompiledPrompt` 字段，提示词和分段逐字节一致。 |
| P1/P2 定向 | PASS。最终专项 47 例覆盖镜头编译、两线审校、四阶微修存储、DynamicVRAM 与 CUDA OOM 分流、原生/专用 LoRA 冻结图。文学、Chunked Shotboard、导演风格与手建镜头专项另有 45 例通过。 |
| 四阶隔离与仓库卫生 | PASS。`test_isolation_static.py` 3 项、`test_workspace_hygiene.py` 10 项。 |
| Cinema Skill 严格装载 | PASS。清单 `1.0.0`，6 套，0 个错误。变更的 Markdown 文件为 1,928、1,765 字节，均为 `Shine-Original`。 |
| Ruff 与 Git | PASS。`ruff check --no-cache backend`、`git diff --check`。 |
| Copilot 双份契约 | PASS。用各自生成器更新 API schema 摘要，两个 `--check` 均通过。`app=2.2.0`，`actions=40`，`knowledge=22`，`discovered=469`。 |
| 前端 | PASS。`tsc --noEmit`、Vite 构建、Vitest 103 文件 / 548 例。 |
| 数据库 | PASS。隔离空库 `alembic upgrade head` 到 `f180f0010010`，`alembic check` 无待迁移项。 |
| 全量后端 8 分片 | PASS。最终归档 `shards-20261202-153123-164`（348 个测试模块、收集 4,273 项：4,270 项通过、3 项按原条件跳过），8/8 分片退出码 0，零 `FAILED`/`ERROR`，`bt-*` 临时目录已清理。首轮 `shards-20261202-151643-312` 唯一失败来自新增 LoRA 测试夹具参数，修正后全量复跑通过并已清理其 `bt-*`。 |

相对基线，业务代码增加 510 行、删除 123 行，净增 **387 行**。影艺清单与参考净增 19 行，测试净增 354 行，两份生成契约净增 0 行。按 Git 行差及新增测试实际行数统计，未计本文和验收证据。

## RTX 5080 真机复验

快速配方为 `0.5x / 672×384 / 24 fps / PDD 8`，关闭二采与 2X，七阶六镜、四阶两镜，单镜目标 5 秒。隔离整备复用本机安装，计划下载 0 字节，受管运行合同通过核验。本轮 `worker.py` 有改动，隔离 VLM/ASR 仍缺件。只读整备计划估算 VLM 约 10.61 GB、ASR 约 1.88 GB，真实正负校准 `NOT RUN`，未发布新审片校准版本。

**技术结果 8/8 `PASSED`**。两条线都由常驻 Worker 执行，每镜一次 ACK，成片各含 124 帧，约 5.17 秒，全部完成音视频解码。七阶 `COMPLETED / RELEASED` 并装配出 31.021 秒、744 帧的 `DELIVERED` 成片。四阶 Run `COMPLETED`。收官 11 条租约均为 `RELEASED`，活跃、等待与待对账均为 0。

| 镜头 | 实际提交图 SHA-256 前缀 | 成片 SHA-256 前缀 | 画面与链路复核 |
| --- | --- | --- | --- |
| D01 对峙 | `32b30bd8566a` | `992e1fe9a513` | 五张抽帧中左右身份和手中道具归属分明。 |
| D02 接触与回稳 | `b51c93d96127` | `28ffb8868ef9` | 可见段中未见串脸或换手，后段部分道具离开画幅，完整归属为 `PARTIAL`。 |
| D03 收势 | `afe22082cf72` | `4daea3c1fad8` | 两人位置稳定，能看到左侧收势。后段两件兵器均有出框，完整归属为 `PARTIAL`。 |
| D04 画外音 | `739de999fe8f` | `096df688af47` | 真实提交包含闭嘴锚句。`0.90–4.10s` 间隔 0.2 秒抽 17 帧，未见两位演员明显开口。AAC 平均 `-28.2 dB`、峰值 `-4.4 dB`。逐字听写未校准。 |
| D05 同一人物多参考 | `2af5606414b4` | `3611542c308b` | 提交保留 3 个图槽，前两图共用 `<Subject 1>`。五张抽帧均可辨认两个独立角色。 |
| D06 专用 LoRA 缺件 | `c4637ff4e3df` | `f20570948831` | `dutch_angle` 请求实际按原生 Ref2VA 出片，冻结请求无专用 LoRA，提交图无 Motion LoRA 节点。D02、D03 的 `combat_weapon` 同样走原生图。 |
| M4 A 档微修 | `6d9b4b142dc4` | `e0c7a0a43155` | 预览、显式确认、新草稿版本、冻结、排产、出片通过。实际提交文本与冻结原文逐字节一致，画面呈现单人转头与定住视线。 |
| M4 C 档极简补缺 | `b487243dcdc3` | `3dbf3b2273f7` | 三维补缺确认、冻结和技术出片通过。画面复现了多视图人物母图的分栏，单场景画面未达到预期。 |

七阶六图取自受管 ComfyUI 历史原始图。四阶两图从冻结快照和已绑定参考槽重建，并逐字节匹配真实 `submit_intent` 的图 SHA-256。C 档提交端随原有音频合同补了一段非人声约束，冻结原文完整留在提交文本中。两条线的冻结版本均保留原始字节。

指标文件 SHA-256 为 `aef64f5e14da07a3c5cf0762a71887d68b0e4d756ae75a1144f49539fcfa1899`。七阶完整成片 SHA-256 为 `5f8ddd0a6028df0f5227514fce691fd5f9abc9beff374c63d0db3f696affda4d`。 [八镜完整指标](../evidence/20261202-h3-skill-v217/production-metrics.json) [七阶成片指标](../evidence/20261202-h3-skill-v217/director-delivery-metrics.json) [八镜抽帧](../evidence/20261202-h3-skill-v217/v217-contact-sheet.jpg) [画外音密集抽帧](../evidence/20261202-h3-skill-v217/v217-narration-frames.jpg)

视觉验收为 **PARTIAL**。七阶的成片验收字段为 `pending_review`。四阶 C 档的分栏复现、两镜部分道具出框和未校准审片均留在本轮验收记录中。

## 清理与交还

隔离 GPU 经工作台释放入口返回 `RELEASED`，拒绝清单为空。`scripts/stop_shine.py` 按进程身份停栈，隔离 API、Web、Supervisor 与 ComfyUI 端口停止监听。端口冲突实测中，预占监听仍归原进程，启动器改用隔离 API `8148` 与 Web `5197`，两端 HTTP 200，实际 SQLite 仍在隔离目录。停栈后 GPU 回落到 `1678 MiB`、利用率 `0%`。

隔离轮次 `acceptance/20261202-h3-skill-v217/data` 已删除。`scripts/clean_test_workspace.py` 对本轮目录的演练与执行一致，均删除 `699.3 MiB`（隔离数据 `670.1 MiB` / 945 文件 + `manual/20261202-h3-skill-v217` 临时数据 `29.2 MiB` / 72 文件）、零错误；另清除首轮分片 `shards-20261202-151643-312` 的 `bt-*` 临时数据 `4,698.0 MiB`（10,252 文件，目录链接仅拆链接不进入目标）、零错误。复测全测试根演练待删 `0.0 MiB`、零错误。本轮保留本机证据 `acceptance/20261202-h3-skill-v217/evidence`（`1.5 MiB`，私有 `.env` 快照已核对校验和后清理），其他历史轮次原样保留。测试根最终真实占盘 `2.50 GiB`（`2,563.4 MiB`），超出 `2 GiB` 预算主要源于保留的历史轮次：`acceptance/20261129-chunked-shotboard-v1`（`1,484.2 MiB`，其中受保护的 `isolated-packages` 占 `1,480.8 MiB`）、`relayvsr-core-20261122`（`164.9 MiB`）、`acceptance/20261128-immersion-foley`（`117.0 MiB`）、`mig-c-bt`（`107.4 MiB`）与 `acceptance/20261129-world-camera-v1`（`103.2 MiB`）。

日常栈已通过仓库根原入口 `启动 Shine 工作台.cmd` 恢复（检测到 41 个已跟踪文件有未提交改动，按规跳过自动更新、保留当前 Git 状态）。实测 API `8000`（`/health` 与 `/api/v1/system/status` HTTP 200，`schema_revision = schema_head = f180f0010010`）、Web `5173`（HTTP 200）与 Supervisor `8790` 均在监听，监听 PID 与 `run/processes.json`、`run/supervisor.json` 一致；实际数据目录为日常数据目录，主 Worker（`shine-worker/3.0`）与四阶 Worker（`manual4-runtime/2.0`）均在线存活并持续更新心跳；日常库 GPU 租约全为 `RELEASED`（0 活跃/待对账）。`/api/v1/platform/projects` 返回 HTTP 200，可见 4 个不同项目 ID，与开工快照（`shine.db` 4 项与 `manual4.sqlite` 1 项并集）完全一致。仓库根 `.env` SHA-256 核验仍为 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`。

## 红线核验

| 红线 | 实施结果 |
| --- | --- |
| 一套事实、一个裁决、一个执行者 | 共用防坑函数，四阶预览沿现有草稿写入与绑定，运动 LoRA 沿 `make_render_request`、图编译器和 Worker。 |
| 文学 V5.1、`StoryMemorySnapshot`、`expected_exit_state`、Chunked Shotboard V1 | 源码、材料结构和工作流零改动。相关测试中仅同步当前编译器版本哨兵。 |
| UI、Style Bible、数据库 | 四阶只在现有提示词工具栏增加微修预览。没有全局文武开关、`StyleBible` 字段、表或状态列。 |
| Ref2VA、风格、音频 | `shine-ref2va-only/1.0`、导演图像风格与手建镜头中性英文投影沿用现有入口。自动编译 `non_diegetic_music = N/A`，四阶微修仅在配乐段空白时补 `N/A`。 |
| 回放与人工权威 | 新编译行为由 `LEGACY_2160_VERSIONS` 区隔。四阶确认后才落稿，已有冻结快照保留。 |
| Skill 原创、外链、命令、SHA-256 | 两个参考文件通过严格装载及 SHA-256 校验，无外部 URL 或 shell 命令。 |

## 剩余验收项与边界

1. **四阶 C 档单场景画面与双人后段出框**：`M4-ep01-s02` 虽完成三维补缺确认、冻结与技术出片，但画面复现了多视图人物参考图的分栏，单场景画面未达预期；`D02`、`D03` 后段存在部分武器出框，完整归属为 `PARTIAL`。视觉验收总结论为 **PARTIAL**，七阶成片验收状态维持 `pending_review`。
2. **真实 VLM / ASR 审片正负校准 `NOT RUN`**：本轮修改了受 `client_review_identity` 钉住的 `worker.py`，但隔离整备检查显示 VLM（13 文件，约 `10.61 GB` / `9.9 GiB`）与 ASR（10 文件，约 `1.88 GB` / `1.8 GiB`）仍缺件且运行时依赖未齐。本轮未执行真实正负校准，未发布新审片校准版本，未重新冻结制片计划；是否下载审片模型并补做真机校准留待用户决定。
3. **后续修订与复拍口径**：当前源码与真机证据一致，本轮历史记录与证据目录保持不变。如用户要求针对 C 档画面问题或审片校准进一步修改与复拍，应使用新的独立修订和独立验收目录，不覆写本轮产物与历史版本。

## 收尾复验记录（2026-12-02，基线 `fcf9812a` / `f8c24381`）

本轮收尾修复不改动 `drama.py`、`compiler.py` 版本号、`StyleBible` 与前端布局，仅针对上文遗留的 `manual4` Stage 3 C 档分栏复现与 `<测试根>` 超预算占盘收口，所有二进制证据保留在本机 `<测试根>\acceptance\20261202-v217-m4-tierc-recheck\evidence\`，不向 `docs/evidence/` 提交非 Markdown 文件。

1. **Tier C 单画面构图修复与离线校验**：在 `backend/shine/manual4/prompts/service.py` 的 `preview_prompt_draft` C 档分支中，于 `detailed_description` 开头注入纯正向单画面中景构图锚句（`A single continuous full-frame cinematic medium shot set in one unified scene, framing the action in a single natural environment.`），并按已绑定 `manifest` 补齐官方 Ref2VA 头部三段（`subject_definitions` 仅列正文已引用的 `<Subject N>`、`summary` 含 `[reference generation]`、`retention_analysis` 锚定单画面主体提取）；Tier A 与 Tier B 一字未改。`backend/tests/manual4/test_p4_prompt_preview.py` 已补充正向锚句、`review_h3_prompt()` 零新增告警（C 档预览告警归零）及 A/B 档零扩写断言。离线定向 `backend/tests/manual4/`（含 `test_isolation_static.py`）、`test_h3_skill_internalization_v217.py` 与 `test_workspace_hygiene.py` 共 **92/92** 通过，`ruff check --no-cache backend` 与 `git diff --check` 均通过。
2. **隔离 RTX 5080 单镜复验（`M4-ep01-s02`）**：在独立隔离目录 `<测试根>\acceptance\20261202-v217-m4-tierc-recheck` 以既定快速配方（`0.5x / 672×384 / 24 fps / PDD 8 / 无二采 / 无 2X`，`seed=78`，五视图人物参考 `char_lisiye_5view.jpg` SHA-256 `484b8c9c687c359b`）经 `worker-m4` 真跑验证：
   - 首轮仅加构图锚句而 Ref2VA 头部三段仍空时，成片（`a81a78778e28`，`642,100 B`）仍复现五视图分栏；
   - 补齐 C 档官方 Ref2VA 头部三段后复跑（`run_id` `51ded987-45af-41e1-9e34-128247070e22`、`job_id` `53022f7c-117b-44cf-b631-11f1d28df37c`、`prompt_sha256` `ac2efbec030c`、`prompt_graph_sha256` `f2f5db629aac`、`output_sha256` `fa53730802d1`，`1,205,132 B`），技术结果 `PASSED`（`672×384 / 24 fps / 124 帧 / 5.165s`，完整音视频解码通过）。五帧抽帧（`0.18s / 1.15s / 2.50s / 3.60s / 4.76s`）肉眼复核确认为**单一连续全画幅户外中景**，多视图分栏彻底消除，角色身份与向左转身抬眼动作准确。GPU 释放返回 `RELEASED`，隔离库租约 `RELEASED: 2`、活跃与待对账均为 `0`，隔离栈（`8149` / `5198` / `8799` / `8248`）已按身份停机且端口无监听。
3. **`<测试根>` 清理与日常栈交还**：仅在 `<测试根>` 清理经 SHA-256 逐字节核验与规范位一致的历史重复数据 `acceptance/20261129-chunked-shotboard-v1/data`（`1,481.8 MiB`，保留 `evidence/` `2.4 MiB`）、遗留 pytest 临时目录 `mig-c-bt`（`107.4 MiB`），以及本轮隔离 `data`（`226.3 MiB`）与 `manual` 临时目录（`125.4 MiB`，经 `scripts/clean_test_workspace.py --apply --prune-links` 执行，零错误），未触碰 `<日常数据目录>` 及保留目录。`<测试根>` 总占盘由 **`2,563.4 MiB`（`2.50 GiB`）** 降至 **`974.4 MiB`（`0.95 GiB`）**（满足 `< 2 GiB` 预算）。仓库根 `.env` SHA-256 维持 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`；经原入口 `启动 Shine 工作台.cmd` 恢复日常栈后，实测 API `8000`（`/health`、`/api/v1/system/status`、`/api/v1/platform/projects` 4 个原项目 ID 一致）、Web `5173`、Supervisor `8790` 均返回 HTTP 200，日常库 GPU 租约 `RELEASED: 12953`（0 活跃）。
