# MiniMax-H3 FL2VA（I2VA / FL2VA）融入七阶与四阶流水线验收报告（2026-12-06）

- **建设分支**：`main`（基线 `8543fa5b04289ed8cfe84a7ae30839593bcdc501`；F0–F3 实现提交 `14ae4599`，已按用户指令推送至 `origin main`）
- **批准方案**：[plan_20261206_fl2va_integration_v1.md](plan_20261206_fl2va_integration_v1.md)
- **本机证据目录**（未入库）：`<测试根>\acceptance\20261206-fl2va-ab\evidence\`（`35.8 MiB`，含 15 段真机 MP4、关键帧、4 张接触表、`f4_results.json`、`vram_telemetry_live.csv`、`setup_summary.json`、`director7_live_check.json`）

> **验收总结论（严格区分技术闭环、客观指标与未覆盖边界）**
> - **F0–F3 建设与回归**：**通过**。严格按 F0 → F3 顺序落地规则修订、零下载基础配置识别、唯一模式裁决口、编译器 `2.22.0`（29 个历史版本 `1.2.1`–`2.21.0` 逐字节回放一致）、FL2VA 图编译与跨模式 UNet 主动卸载防 OOM、七阶/四阶流水线及轻量 UI 联动、Copilot 契约同步。最终提交 `14ae4599` 上：**后端 8 分片全量回归 8/8 通过（4,576 passed / 3 skipped / 0 failed）**、前端 `tsc` + 全量 Vitest（**109 文件 / 584 用例全过**）+ `vite build` + `ruff check` 全部通过。
> - **F4 RTX 5080 隔离栈真机 A/B 验收**：**通过**。在隔离栈（API `8158` / Web `5208` / 受管 ComfyUI `8191`）上实测：`h3_fl2va` **0 字节下载、零小样自动 `READY`**；四项真机实验共 **15/15 镜一次通过（attempt 1）、零 OOM、全部 FFmpeg 完整解码退出码 0**；1Hz `nvidia-smi` 实采 996 点显示峰值显存 **15,507 MiB / 16,303 MiB**（最低剩余 **471 MiB**），跨 `Ref2VA ↔ FL2VA` 切换前显存主动回落至 **1,610–4,880 MiB**。
> - **未验证边界（如实声明）**：
>   1. **仅验证本机 RTX 5080 16GB**：未测试 RTX 4070 / RTX 5090 或其他显存档位。
>   2. **VLM / ASR 审片未校准**：本轮修改了 `backend/shine/worker.py`，未执行真机 VLM/ASR 审片回归校准，亦未声称校准。
>   3. **未跑安装包与日常栈迁移链**：仅在隔离栈验证产品全链路，未触碰日常数据目录 `D:\Shine\data`，仓库 `.env` SHA-256 与基线完全一致。
>   4. **主观艺术验收留待人工**：下文仅给出客观像素指标与基于接触表的逐帧目视核验事实，不对主观艺术偏好代作裁定。

---

## 1. F0–F3 建设摘要与三原则自查

| 阶段 | 核心交付 | 唯一落点 / 三原则核对 |
|---|---|---|
| **F0 基线与基础配置** | 修订 `AGENTS.md`（禁用无参考 `T2VA`，主链 `Ref2VA` + 受控 `I2VA/FL2VA`）；新增可选能力 `CAPABILITY_H3_FL2VA = "h3_fl2va"` 与 `fl2va_machine_readiness()`（0 下载识别本机 FL2VA UNet + `fl2v-turbo-8step` / `4step` LoRA + `MiniMaxH3ImageToVideo` 原生节点）；`strategy.py` 扩展 `GenerationStrategy.generation_mode`、`for_shot_mode()`、`fl2va_options()` 与 `strategy_blockers()`（FL2VA 默认 8 步、兼容 RelayVSR、第一期 `second_pass` 仅限 `Ref2VA`） | 零新表、零平行状态、零验证小样；未装 FL2VA 不阻塞仅用 Ref2VA 用户的 `READY` 判定；历史 `DEFAULT_STRATEGY.strategy_sha256()` 保持不变 |
| **F1 裁决口与编译器 2.22.0** | `h3/mode_policy.py` 新增七阶/四阶共用唯一裁决口 `resolve_shot_generation_mode()`；仅在本机 `fl2va_ready=True` 时自动切入纯空镜单底图 `I2VA`、安全尾帧续镜 `I2VA`（无 `<Audio>` 且无首帧外新入画人物）或显式首尾帧 `FL2VA`；`same_scene_cut` 留 `Ref2VA`；用户手选缺件具名拒绝 `STRATEGY_BLOCKED`（不静默降级）。`H3PromptCompiler` 升至 `2.22.0`，优化空镜防补人与尾帧续接表达，正文零 `<Subject>/<Audio>/<Video>` 悬空标签 | `1.2.1`–`2.21.0` 全部 29 个历史版本逐字节回放一致；`2.22.0` 的 `Ref2VA` 输出与 `2.21.0` 逐字节一致 |
| **F2 图编译与共享执行底座** | `comfy/graph_compiler.py` 新增 `compile_fl2va_workflow()`（`FL2VA_UNET` + 可选 `LoraLoaderModelOnly` + `MiniMaxH3ImageToVideo` + `BasicGuider`/`CFGGuider`）并纳入冻结哈希与低显存注意力降级；`foundation/h3.py` 统一 `compile_h3_graph()`、接通 `ComfyH3Executor.execute()` 与跨 `Ref2VA ↔ FL2VA` UNet 切换前主动调用 `client.free_models()` 的显存防护 | 两条生产线共用唯一图编译器与唯一 `foundation/h3.py` 门面，未另起第二套执行器 |
| **F3 七阶/四阶与轻量 UI** | 七阶 `services.py`/`worker.py`/`prompt_revisions.py`/`api_streamline.py`（新增 `PUT .../generation-mode` 与审计码 `SHOT_GENERATION_MODE_UPDATED`）及 `ShotEditors.tsx` 接通模式徽章、自动原因与手动覆盖；四阶 `manual4/{production,prompts,api,comfy,worker}` 经 `foundation/h3.py` 门面复用现有 `M4Shot.source_span` 持久化模式覆盖与 `first_frame`/`last_frame` 槽位并在 `ScheduleProduceStagePage.tsx` 展示；同步 Copilot 契约与知识清单 | 通过 `manual4/test_isolation_static.py` 静态隔离守护与 `test_audit_event_codes.py` 审计码守护；零数据库迁移 |

---

## 2. 自动化测试与回归结果（最终提交 `14ae4599`）

| 门禁项 | 命令 / 范围 | 结果 |
|---|---|---|
| **F0–F3 专项测试** | `test_fl2va_f0_setup_and_strategy.py`、`test_fl2va_f1_mode_policy_and_compiler.py`、`test_fl2va_f2_graph_and_executor.py`、`test_fl2va_f3_pipelines.py` | **18/18 passed**（含 F0 扩展回归 62/62、F1 扩展 127/127、F2 扩展 66/66） |
| **后端 8 分片全量回归（最终）** | `.\run_backend_shards.ps1 -WorkRoot F:\ShineTest -Shards 8`（366 个测试文件，归档 `F:\ShineTest\shards-20261206-210407-430`） | **8/8 clean（exit 0，墙钟 856.3s）**：**4,576 passed / 3 skipped / 0 failed** |
| **后端 Ruff Lint** | `ruff check --no-cache shine tests` | **All checks passed!**（0 错误） |
| **前端类型检查** | `npx tsc --noEmit` | **通过**（exit 0） |
| **前端全量 Vitest** | `npx vitest run --no-file-parallelism` | **109 文件 / 584 用例全部通过**（167.68s，exit 0） |
| **前端生产构建** | `npm run build` | **通过**（exit 0，1.74s） |
| **Copilot 契约与知识索引** | `generate_shine_copilot_contracts.py --check` & `generate_copilot_knowledge.py --check` | **通过**（`app=2.2.0 actions=40 knowledge=22 discovered=478`） |

> 注：首轮 8 分片回归（`shards-20261206-201853-715`）暴露 1 处旧编译器版本号哨兵（`test_physical_continuity_m3_reference_and_compiler.py` 断言 `KNOWN_COMPILER_VERSIONS[-3:]`），更新为 `[-4:]` 纳入 `2.21.0` 与 `2.22.0` 后，在最终代码 `14ae4599` 上重跑完整 8 分片 100% 全绿。

---

## 3. F4 RTX 5080 隔离栈真机 A/B 验收记录

### 3.1 环境与基础配置核验

- **硬件**：NVIDIA GeForce RTX 5080（16,303 MiB 显存）。
- **隔离栈**：`scripts/start_shine.ps1 -Provider comfyui -DataDir F:\ShineTest\acceptance\20261206-fl2va-ab\data -ApiPort 8158 -WebPort 5208 -SupervisorPort 8792`，受管 ComfyUI 端口 `8191`（绑定本机 `F:\AIGC2026\ComfyUI_Mie_2026_V8.0_Base\ComfyUI`）。
- **整备结果**（`setup_summary.json`）：任务 `setup-222b05893ad1` 完成，`h3` 与 `h3_fl2va` 均为 **`READY`**，`h3_fl2va` 0 字节下载、零验证小样，三个加速档位（`fl2v-turbo-8step`、`fl2v-turbo-4step`、`native-50`）全部识别为 `available: true`。
- **七阶段实时接口核验**（`director7_live_check.json`）：`/director/strategy-options` 返回 `fl2va.available = true`；空镜镜头自动解析为 `I2VA`（`AUTO_EMPTY_SCENE_I2VA`），`PUT /generation-mode` 切换 `Ref2VA`（`USER_SELECTED_REF2VA`）与恢复 `auto` 均即时生效。
- **固定对比口径**：全部分辨率 `672×384`（`resolution_scale=0.5`）、时长 `5.0s`（实出 `124` 帧 / `5.165s`）、统一参考底图（源自只读 `.local-acceptance/medieval-8shot-20261126/frames/` 的 16:9 RGB 副本）、同种子 `101 / 202 / 303`、`Ref2VA` 用 `pdd8`、`I2VA/FL2VA` 用默认 `fl2v-turbo-8step`。

### 3.2 实验 1 — T04 纯空镜对比（Ref2VA vs 单底图 I2VA，3 seeds）

| 样本 | 模式 / 加速 | Seed | 耗时 (s) | F0 vs 原底图 PSNR (dB) | F0 RMSE / MAE | FFmpeg 全解码 | 逐帧目视核验（接触表 `t04_ab_contact_sheet.png`） |
|---|---|---:|---:|---:|---:|---|---|
| `t04_i2va_s101` | `I2VA` / `fl2v-turbo-8step` | 101 | 98.72 | **28.31** | 9.80 / 6.44 | exit 0 | 0 人物；全程精准锁住原暗黑哥特回廊与黑洞拱门 |
| `t04_i2va_s202` | `I2VA` / `fl2v-turbo-8step` | 202 | 93.94 | **28.20** | 9.92 / 6.59 | exit 0 | 0 人物；F0 严格锁定原回廊，33% 起受提示词 `"empty stone staircases"` 影响在暗拱门内生出亮石阶 |
| `t04_i2va_s303` | `I2VA` / `fl2v-turbo-8step` | 303 | 94.53 | **28.25** | 9.86 / 6.51 | exit 0 | 0 人物；F0 严格锁定原回廊，33%–98% 暗拱门内渐开为亮雾石阶 |
| `t04_ref2va_s101` | `Ref2VA` / `pdd8` | 101 | 98.12 | 12.29 | 61.97 / 44.04 | exit 0 | 0 人物；**建筑彻底漂移**，重构为露天对称弧形大楼梯庭院 |
| `t04_ref2va_s202` | `Ref2VA` / `pdd8` | 202 | 81.80 | 10.25 | 78.38 / 55.44 | exit 0 | 0 人物；**建筑彻底漂移**，重构为露天直梯+哥特花窗立面 |
| `t04_ref2va_s303` | `Ref2VA` / `pdd8` | 303 | 82.71 | 27.45 | 10.82 / 7.40 | exit 0 | 0 人物；准确还原参考回廊，推镜幅度大于 I2VA |

**客观结论**：本轮 6/6 镜均未出现无关路人/群演；在**单底图空镜建筑保真度**上，`I2VA` 3/3 种子全部锁定原底图（均值 **28.25 dB**，方差 0.06 dB），而 `Ref2VA` 2/3 种子彻底重构了建筑结构（均值 **16.66 dB**）。同时实测也揭示：空镜提示词中若写入底图本身不存在的新结构（如 `"empty stone staircases"`），`I2VA` 在中后段会沿拱门深处补全该元素，后续编写空镜提示词应只描述底图既有景物。

### 3.3 实验 2 — T06 跨镜连续动作对比（Ref2VA `last_frame` vs I2VA 尾帧续镜，3 seeds）

以混编序列第 1 镜（`mix_shot1_ref2va_s101.mp4`）实际抽出的尾帧为严格统一首帧锚点，对比 Shot 2 在两种模式下的第 0 帧像素衔接与后续动作（接触表 `t06_ab_contact_sheet.png`）：

| 样本 | 模式 / 加速 | Seed | 耗时 (s) | F0 vs 上一镜尾帧 PSNR (dB) | F0 RMSE / MAE | FFmpeg 全解码 | 逐帧目视核验 |
|---|---|---:|---:|---:|---:|---|---|
| `t06_i2va_s101` | `I2VA` / `fl2v-turbo-8step` | 101 | 混编批次内 | **31.75** | 6.59 / 4.58 | exit 0 | 0% 与上一镜尾帧肉眼无缝衔接；人物轮廓/服饰/雾气全程稳定，运镜偏温和 |
| `t06_i2va_s202` | `I2VA` / `fl2v-turbo-8step` | 202 | 96.72 | **31.80** | 6.56 / 4.57 | exit 0 | 同上，无缝锁帧，稳步向暗拱门迈进，无形变 |
| `t06_i2va_s303` | `I2VA` / `fl2v-turbo-8step` | 303 | 74.07 | **31.83** | 6.54 / 4.53 | exit 0 | 同上，3 个种子第 0 帧稳定性极高 |
| `t06_ref2va_s101` | `Ref2VA` / `pdd8` | 101 | 101.24 | 31.22 | 7.01 / 4.98 | exit 0 | 0% 衔接紧密（微弱对比度软化），动作与 I2VA 接近 |
| `t06_ref2va_s202` | `Ref2VA` / `pdd8` | 202 | 98.46 | 30.62 | 7.50 / 5.44 | exit 0 | 0% 衔接紧密，中后段前推镜头与人物走入拱门的运动幅度大于 I2VA |
| `t06_ref2va_s303` | `Ref2VA` / `pdd8` | 303 | 75.33 | 30.79 | 7.37 / 5.31 | exit 0 | 0% 衔接紧密，推镜纵深感强于 I2VA，无明显崩坏 |

**客观结论**：`I2VA` 在 3/3 种子上第 0 帧像素衔接全部优于 `Ref2VA`（均值 **31.79 dB / MAE 4.56** vs **30.88 dB / MAE 5.24**，稳定领先 `+0.91 dB` 且跨种子近零波动）；`Ref2VA`（配合 `MiniMaxH3AddGuide`）首帧衔接同样可用且在 2/3 种子上推镜幅度更大。两者定位互补，用户可在 UI 逐镜按需覆盖。

### 3.4 实验 3 — FL2VA 首尾帧双图过渡（`FrameRole.FIRST` + `FrameRole.LAST`）

- **配置与解析**：绑定 `courtyard_empty_16x9.png`（`first_frame`）+ `temple_altar_16x9.png`（`last_frame`），系统自动解析为 **`FL2VA`**（`AUTO_EXPLICIT_FIRST_LAST_FL2VA`），冻结变体 `h3-fl2va-int8-convrot` + `fl2v-turbo-8step`，`seed=101`。
- **指标**：墙钟耗时 **74.14s**、`672×384` / `124` 帧 / `5.165s`、FFmpeg 完整解码 **exit 0**、SHA-256 `e64cd6c852103d2569db9f88956b393f76dffe422323cc7b86e9d09bf9df1993`。
- **双端锁定与目视核验**（接触表 `fl2va_dual_frame_contact_sheet.png`）：
  - **0%（首帧）**：PSNR **28.33 dB**（RMSE 9.78 / MAE 6.52），与参考古堡暗回廊高度吻合；
  - **98%（尾帧）**：PSNR **20.96 dB**（RMSE 22.84 / MAE 13.10），精准落幅目标神殿祭坛构图（保留裂纹石祭坛、蜡烛、铜提灯、壁灯火光与倒塌石柱）；
  - **中段过渡**：0% 暗回廊 → 33% 穿过石柱并在拱门深处露出远方亮雾祭坛室 → 66% 迈入祭坛室 → 98% 落幅目标祭坛；全程 0 多余人物。

### 3.5 实验 4 — 3 镜混编序列（`Ref2VA → I2VA → Ref2VA`）与 16GB 显存稳定性

- **批次信息**：单次全片排片批次 `0c6515f1-7b27-4754-8b87-672ca05bd0ee`（`seed=101`），总墙钟 **222.06s**：
  - Shot 1（`ep01-s01`）：`Ref2VA` / `pdd8` → `PASSED`（attempt 1）
  - Shot 2（`ep01-s02`）：`last_frame` 自动解析 `I2VA`（`AUTO_CONTINUITY_I2VA`）/ `fl2v-turbo-8step` → `PASSED`（attempt 1）
  - Shot 3（`ep01-s03`）：`Ref2VA` / `pdd8` → `PASSED`（attempt 1）
- **显存与零 OOM 证据**（`vram_telemetry_live.csv`，1Hz 共 996 个采样点）：
  - 全程整机峰值显存 **15,507 MiB / 16,303 MiB**，最低剩余显存 **471 MiB**，最高 GPU 温度 **70.5°C**；
  - 混编批次期间（`20:50–20:53`）与全轮所有跨模式切换前，均实测到显存从 >13,000 MiB 主动回落至 **1,610–4,880 MiB**（如 `20:51:25 -> 2,383 MiB`、`20:52:19 -> 1,941 MiB`），证实 `prepare_renderer_unet_family()` 主动卸载前一 UNet 防 OOM 机制在 16GB RTX 5080 上稳定生效；
  - 全程 15 镜 **0 次 OOM 重试、0 坏帧、0 解码错误**。

---

## 4. 清理与工作区核对

- **停栈与释放**：经 `POST /api/v1/setup/managed-processes/release`（`outcome: RELEASED`）与 `scripts/stop_shine.ps1 -DataDir F:\ShineTest\acceptance\20261206-fl2va-ab\data` 安全停机，隔离端口 `8158/5208/8792/8191` 全部关闭，RTX 5080 显存回落至空闲 `1,878 MiB`。
- **测试根清理**：删除隔离 `data/` 与临时驱动脚本，执行 `scripts/clean_test_workspace.py --work-root F:\ShineTest --apply --prune-links`（回收 `85.4 MiB`，0 错误），完整保留 `F:\ShineTest\acceptance\20261206-fl2va-ab\evidence\`（`35.8 MiB`）及 `AGENTS.local.md` 声明的受保护历史目录。
- **日常数据与 `.env` 保护**：未读写 `D:\Shine\data`；仓库 `.env` SHA-256 核对为 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`，与开工基线逐字节一致。
