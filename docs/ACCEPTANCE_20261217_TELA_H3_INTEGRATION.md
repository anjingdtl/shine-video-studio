# Shine 视频工作台 Tela 原生推理后端接入验收报告（2026-12-17）

> 本报告按建设方案（提交 `ddc8c75df7d83f147566604de6006b45d885b2af`）§12.1 验收模板编制，面向公开仓库做完整脱敏处理：不含本机绝对路径、用户目录、令牌、密钥或未脱敏日志。所有截图、样片、测试数据库与分片日志均留存本机受控 `<测试根>`。

## 1. 基线与软硬件环境

| 项目 | 实测值 |
|---|---|
| 验收日期 | `2026-12-17` |
| Shine 起始提交（`main`） | `6f34dc843af171b2cba878c96875fac8a475f56b` |
| 方案权威提交（只读参考，未切换/未合并） | `ddc8c75df7d83f147566604de6006b45d885b2af` |
| Tela 上游版本与提交 | `sfumato-ai/tela` `v0.5.23`（`abi v5`），commit `b834b2b1669332f6de59e2d8d4bc588e9e4aaf6c` |
| Tela 发布包校验（Windows x64 CUDA 13.4） | `tela-windows-x86_64-cu134.zip`（`480,180,803 B`），SHA-256 `7b345092fd3275c417b1a3fb90b2b7b94cc9ca97d015395399b573aedf60bc0a` |
| 解压程序校验（`bin/tela.exe`） | SHA-256 `de655646f8d664f0b0ccfdbffcadc7fa3e480c412a0893065a11b4cd2dc87702` |
| 上游许可证与复用边界 | `BUSL-1.1`；仅外置本地绑定，零源码/二进制捆绑入库；纯环回 `127.0.0.1` + Bearer `TELA_API_KEY` + `TELA_OFFLINE=1` |
| 真机硬件与驱动 | Windows x64，NVIDIA GeForce RTX 5080（`16303 MiB`，Blackwell `sm_120`），驱动 `621.47`，内存 32 GB |
| 权重原地只读复用 | 复用既有 ComfyUI 模型目录 6 份核心权重（H3 Ref2VA INT8 + Qwen3-VL NVFP4 + Video VAE FP16 + Audio VAE FP32 约 42.47 GB；RelayVSR X2 INT8 + Flash VAE FP32 约 5.29 GB），零重复下载 |

## 2. 能力矩阵总览（§12.1 模板）

| 能力 | 实现范围 | 模拟或专项 | Windows 真机 | 人工复核 | 对外可用范围与遗留问题 |
|---|---|---|---|---|---|
| M0 复用、启动、鉴权与释放 | `tela/binding.py`、`client.py`、`managed_server.py`、`api_setup.py`、`SetupTelaCard.tsx` | 通过（18/18 后端 + 前端单测） | 通过（CLI + HTTP Ref2VA/RelayVSR、Bearer 鉴权、`DELETE` 取消、`POST /free`、退出显存归零） | 未复核（自动校验 `ffprobe` + 完整 `ffmpeg -xerror` 解码） | **已开放（可选绑定）**：零入侵默认 ComfyUI，支持随时绑定与解除绑定。 |
| M1 七阶、四阶、MV 超分 | `api_post_enhancement.py`、`media/post_media.py`、`comfyops/relay_stage.py`、`PostEnhancementPanel.tsx` | 通过（15/15 `test_post_enhancement` + 18/18 `test_tela_integration` + 前端单测） | 通过（三流水线真机全通：七阶 `qhd_fit` 2520×1440 / 四阶 `x2` 1344×768 / MV `x2` 1344×768 `pcm_verified=True`；浏览器点击四阶真机交付） | 未复核（自动校验原件 SHA 未改、FLAC/母带 PCM 完整） | **已开放**：三条流水线验收后 RelayVSR X2 均支持显式选择 Tela（默认仍为 ComfyUI）。 |
| M2 四阶独立镜 | `schemas.py`、`strategy.py`、`foundation/h3.py`、`manual4/production/service.py`、`manual4/worker.py`、`ScheduleProduceStagePage.tsx` | 通过（156/156 四阶全套含静态隔离） | 通过（真机 2 镜连续同服出片：`Image+Voice WAV` 与 `2×Image+静音化视频参考`，无损 MKV 交付；PDD8 与接续链均具名 `409 STRATEGY_BLOCKED`） | 未复核（自动校验 672×384 124f 含音轨 + 完整解码） | **已开放**：四阶独立 `native20` Ref2VA 镜头（图、声、无声化视频参考）；PDD8、接续链、二采、产中超分、LoRA、FL2VA 具名阻断并保持 ComfyUI。 |
| M3 七阶独立镜 | `director/package.py`、`streamline.py`、`api_streamline.py`、`api_segments.py`、`operator_review.py`、`production_mode.py`、`production/runner.py`、`production_series.py`、`worker.py`、`DirectorShootPanel.tsx`、`DirectorProductionRunPanel.tsx` | 通过（46/46 生产系列 + 离线 E2E + 导演包路由） | 通过（`ProductionSeries(provider="tela")` 驱动 RTX 5080 出片 5s 124f，`job.status=PASSED`、`accepted_job=True`、`series.status=COMPLETED`） | 未复核（自动校验五道质量门禁与完整解码） | **已开放**：七阶独立 `native20` Ref2VA 镜头；与四阶共用唯一能力裁决与受管执行器。 |
| M3 原始尾段接续 | `strategy.py::render_backend_blockers` + 上游源码协议审计 | 通过（21/21 `latent_hold`/`tail_latent` 回归 + 具名阻断单测） | 真机阻断验证通过（含接续链剧集 `409 STRATEGY_BLOCKED` `TELA_CONTINUITY_UNSUPPORTED`，不拆集不降级） | 不适用 | **受上游限制暂不开放（保持 ComfyUI）**：Tela `v0.5.23` `routes.cpp` L1134-1157 仅导出 `video/mp4`，无原始尾段潜变量导出/无损首部锁定接口；`--extend` 需像素回编 VAE，`--canvas` 需全时长潜变量而非 12 行尾桥。 |
| M4 MV 出镜与锁音 | `strategy.py`（`mv.available=False`，`TELA_MV_UNSUPPORTED`）；MV 后期超分复用 M1 共享面板 | 通过（49/49 MV 母带/时钟/接续回归） | 单镜 `--audio <wav> --audio forced` 真机探针通过（105.13s，124f，44.1kHz AAC，母带未改）；MV 后期超分 M1 真机通过 | 不适用 | **MV 拍摄暂不开放（保持 ComfyUI），MV 后期超分已开放**：Tela `v0.5.23` 缺原始尾段潜变量接续（MV 3.5s preroll `latent_hold`）且封装输出有损 AAC 需 `mux_mv_with_master`。 |
| M5 低显存与提速组合 | 真实 RTX 5080 A/B/C/D 四组基准对照与稳定性验证 | 不适用（真机实测） | 通过（`native20`、`--spark on`、`--step-cache tea`、`--vram-budget 12gb`、PDD8 LoRA 负探针、取消恢复、端口冲突、显存归零） | 未复核（客观指标 + 解码校验通过，主观画质待人工盲评） | **基准结论已落盘**：默认开放纯 `native20`（零蒸馏、零额外风险）；`--step-cache tea` 可提速 ~21% 待人工画质盲评后再决定是否开放为显式加速选项。 |

> **本机证据索引（均保留在 `<测试根>`，未入库）**：
> - M0：`manual/20261217-tela-h3/m0-work/m0_report_*.json`
> - M1：`manual/20261217-tela-h3/m1_real_gpu_report.json`
> - M2：`manual/20261217-tela-h3/m2_real_gpu_report.json`
> - M3：`manual/20261217-tela-h3/m3_real_gpu_report.json`
> - M4：`manual/20261217-tela-h3/m4_driving_audio_report.json`
> - M5：`manual/20261217-tela-h3/m5-bench/m5_benchmark_report.json`
> - 真实浏览器穿测截图：`acceptance/20261217-tela-h3/evidence/01..04_*.png`
> - 全量 14 分片日志：`shards-20261217-214029-530/chunk-0..13.log`

## 3. 已完成建设内容（按架构红线对齐）

1. **一套事实**：
   - `AppSetting` 唯一持久化键 `setup-tela-binding`（`backend/shine/tela/binding.py`），记录外置 `tela.exe` 路径、版本、SHA-256、GPU 诊断结果及只读权重复用状态；零新增数据库表或平行台账，Alembic 保持单头 `f180f0010018` 零漂移。
   - 统一 `RenderProvider.TELA` 与 `REAL_RENDER_PROVIDERS`（`backend/shine/schemas.py`），历史 ComfyUI 工单、目录哈希与 `PostEnhancementOrder` 100% 向前兼容。
2. **一个裁决**：
   - `backend/shine/strategy.py` 新增唯一后端能力裁决口 `render_backends_options()` 与 `render_backend_blockers()`，经 `backend/shine/foundation/h3.py` 供四阶静态隔离层复用，七阶与四阶共用同一规则，遇 PDD8、跨镜接续、二采、产中超分、LoRA、FL2VA 首尾帧或 MV 拍摄一律具名拒绝 `409 STRATEGY_BLOCKED`，永不静默降级。
3. **一个执行者**：
   - `backend/shine/tela/managed_server.py` 复刻并挂载统一 `ResourceScheduler` 独占租约与 `owned_process` Windows Job Object / PID+birth 双证生命周期治理，并接入 `renderer_release.py` 统一停机口。
   - `backend/shine/tela/executor.py` 封装 `TELA_SUBMIT_INTENT` / `TELA_SUBMITTED` 先意图后外部提交对账协议、环回 `trust_env=False` + Bearer 鉴权，并修正实测发现的 Tela `v0.5.23` HTTP multipart `"audio"` 拦截陷阱（通过 `options=audio=generate` 提交）。
   - 三条流水线后期高清化共享 `api_post_enhancement.py` + `relay_stage.py` + `PostEnhancementPanel.tsx`；四阶/七阶独立 Ref2VA 分别接入现有 `manual4/worker.py` 与 `worker.py` + `production_series.py`，不另起第二套任务调度器。
4. **前端界面与审计闭环**：
   - 基础配置新增可选卡片 `SetupTelaCard.tsx`（绑定、核验、能力矩阵、解除绑定）；四阶 `ScheduleProduceStagePage.tsx`、七阶 `DirectorShootPanel.tsx` / `DirectorProductionRunPanel.tsx` 与共享 `PostEnhancementPanel.tsx` 均仅在已绑定 Tela 时提供可选切换，默认保持 ComfyUI。
   - `frontend/src/auditEventCodes.json` 与 `frontend/src/constants.ts` 同步补齐 `TELA_RUNTIME_BOUND`、`TELA_RUNTIME_UNBOUND`、`TELA_SUBMIT_INTENT`、`TELA_SUBMITTED` 及其人类可读中文标签；Copilot 契约清单同步更新（+3 条 `/setup/tela*` 路由）。

## 4. 真机性能、显存与画质对照（RTX 5080 16GB / 32GB RAM）

### 4.1 组 A：同配方对照（`native20`：672×384，24fps，Euler 20 步，CFG 1，shift 12/3，INT8 DiT + FP16 Video VAE）

| 场景 | 时长/帧数 | 种子 | 冷/热 | Tela 耗时 | Tela 峰值显存 | ComfyUI 耗时 | ComfyUI 峰值显存 | 加速比 | 客观质量/解码 |
|---|---:|---:|---|---:|---:|---:|---:|---:|---|
| 独立 Ref2VA 首镜 | 5s / 124f | 77 | 冷（首镜） | **59.66s** | 15,343 MiB | 114.61s | 15,579 MiB | **1.92×** | 均通过完整解码，含音轨 |
| 独立 Ref2VA 续跑 | 5s / 124f | 1327 | 热 | **40.59s** | 15,350 MiB | 53.81s | 15,435 MiB | **1.33×** | 均通过完整解码，含音轨 |
| 独立 Ref2VA 续跑 | 5s / 124f | 2841 | 热 | **39.68s** | 15,348 MiB | — | — | **1.36×**（对标热镜） | 完整解码通过 |
| 长镜 Ref2VA | 7s / 175f | 77 | 热 | **57.96s** | 15,168 MiB | 114.82s | 15,566 MiB | **1.98×** | 均通过完整解码，含音轨 |
| 长镜 Ref2VA | 7s / 175f | 1327 | 热 | **58.13s** | 15,264 MiB | — | — | **1.98×** | 完整解码通过 |

> 注：服务进程首次冷启动耗时：Tela `99.14s`（含权重加载与首次编译/常驻规划），ComfyUI `22.40s`（不含首镜进图后权重加载，ComfyUI 首镜加载计入首镜 `114.61s` 内）。多镜连续生产摊薄启动成本后 Tela 优势更显著。

### 4.2 组 B：实际生产效率对照（Tela `native20` 20 步 vs ComfyUI `PDD8` 8 步，及单变量提速/低显存探针）

| 场景与配方 | 帧数 | 种子 | 耗时 | 峰值显存 | 对比结论 |
|---|---:|---:|---:|---:|---|
| ComfyUI `PDD8`（8 步蒸馏）基准 | 124f | 77 | 72.44s | 15,463 MiB | 当前 ComfyUI 常用高速生产配方 |
| ComfyUI `PDD8` 中文对白热镜 | 124f | 77 | 59.71s | 15,462 MiB | 热镜稳态基准 |
| ComfyUI `PDD8` 7s 长镜 | 175f | 77 | 80.61s | 15,505 MiB | 7s 稳态基准 |
| **Tela `native20`（完整 20 步，零蒸馏）** | 124f | 1327 | **40.59s** | 15,350 MiB | 比 ComfyUI 8 步 PDD8 快 **1.47×–1.78×**，且无 8 步蒸馏画质损失 |
| **Tela `native20` 中文对白** | 124f | 77 | **43.70s** | 15,336 MiB | 比 ComfyUI PDD8 中文对白快 **1.37×** |
| **Tela `native20` 7s 长镜** | 175f | 77 | **57.96s** | 15,168 MiB | 比 ComfyUI PDD8 7s 快 **1.39×** |
| **Tela `native20` 双人互动（2 图参考）** | 124f | 77 | **47.56s** | 15,363 MiB | 多参考稳定出片，无 OOM |
| Tela 单变量：`--spark on` | 124f | 77 | 39.64s | 15,335 MiB | 输出 `952,131 B` 与基线逐字节一致（672×384 124f 未触及阈值） |
| Tela 单变量：`--step-cache tea` | 124f | 77 | **31.17s** | 15,336 MiB | DiT 耗时 `31,878 ms → 24,076 ms`（**-21.4%**），主观画质待人工盲评 |
| Tela 单变量：`--vram-budget 12gb`（CLI 冷） | 124f | 77 | 168.96s | **12,796 MiB** | 成功封顶峰值显存（-2,554 MiB），适合 12GB 显存回退 |
| Tela 负探针：加载 PDD8 LoRA | 124f | 77 | 6.98s（失败 `rc=1`） | 1,441 MiB | 实证报错 `proj_out.weight has shape [32, 96, 5376], expected [96, 5376]`：ComfyUI 时间步索引 PDD8 适配器不兼容 Tela `v0.5.23` LoRA 加载器 |

### 4.3 组 C：验收后 RelayVSR X2 超分对照（48f/24f 实测）

| 样例 | 分辨率变化 | Tela 耗时 | Tela 峰值显存 | ComfyUI 耗时 | ComfyUI 峰值显存 | 加速比 |
|---|---|---:|---:|---:|---:|---:|
| 横屏 48f | 672×384 → 1344×768 | **7.25s** | 14,317 MiB | 25.24s | 7,166 MiB | **3.48×** |
| 竖屏 48f | 384×672 → 768×1344 | **1.09s** | 6,783 MiB | 4.33s | 7,174 MiB | **3.97×** |
| 短尾段 24f | 672×384 → 1344×768 | **0.77s** | 6,799 MiB | 2.24s | 7,250 MiB | **2.91×** |

> 注：Tela 首次拉起常驻超分服务 `30.40s`（ComfyUI `35.05s`），且三条流水线端到端实测（含分段切分、音频无损保留与重封装）：七阶 `qhd_fit`（2520×1440）`91.78s`、四阶 `x2`（1344×768）`110.19s`、MV `x2`（1344×768 + `mux_mv_with_master` 校验 `pcm_verified=True`）`114.12s`。

### 4.4 组 D：显存释放、取消、异常恢复与端口冲突

- **运行中取消与恢复**：真机推理中途发送 `DELETE /v1/videos/{id}` 返回 `200 {"deleted": true}`，同服立即提交下一镜（124f）在 `38.11s` 内正常交付。
- **端口冲突规避**：预先占用默认端口 `127.0.0.1:8228` 时，`managed_tela_server` 自动退避并正常监听 `8229`。
- **显存释放与租约清理**：服务退出后 RTX 5080 显存回落至 `1,150–1,259 MiB`（与桌面基线一致），SQLite `resource_leases` 零悬空 `ACTIVE` 租约。

## 5. 真实浏览器全流程穿测

在独立隔离验收栈（非默认端口 `Web 15177 / API 18017 / Supervisor 18797`，独立 `<测试根>` 数据目录，完全隔离日常数据）执行真实浏览器拟人化全流程操作：

1. **基础配置绑定 Tela**：初始显示 `未绑定（可选，不影响默认 ComfyUI）` → 输入解压目录点击 `核验并绑定` → 展示 `已绑定 v0.5.23 (CUDA 13.4)`、`RTX 5080 (sm_120)`、`RelayVSR 2/2，H3 4/4` 及三项能力矩阵状态（截图 `01_setup_tela_bound.png`）。
2. **四阶 ③ 排片生产**：验证执行引擎可选 `ComfyUI（默认）` / `Tela 本地原生推理（独立 Ref2VA） v0.5.23`；切换 `PDD8` 时明确提示并弹出 `应用 Tela 基础配方（native20）` 按钮，点击后无静默降级切换回 `native20`（截图 `02_manual4_stage3_tela_recipe_verified.png`）。
3. **四阶 ④ 产出成片真实 GPU 高清化**：在已验收无损 MKV 成片下展开 `后期高清化 · 保留原版`，选择 `原比例 2 倍` + `Tela 本地推理 v0.5.23` 点击 `开始高清化`（工单 `40029418-ea39-4b84-8c16-a75160b0fe81`），真实 RTX 5080 约 `35s` 完成交付（`1344×768`，48f，FLAC 无损音频摘要保留，原件 SHA 不变，双段租约全部 `RELEASED`），页面展示下载、目录与对比播放入口（截图 `03_manual4_stage4_tela_post_enhance_delivered.png`）。
4. **基础配置解除绑定**：点击 `解除绑定` 后平滑恢复未绑定状态，默认 ComfyUI 配置不受影响（截图 `04_setup_tela_unbound.png`）。
5. **停栈收尾**：通过 `scripts/stop_shine.py --data-dir` 停止全部 4 组服务，三端口监听归零，显存回落至空闲态。

## 6. 实际推荐的执行后端与参数组合

| 业务场景 | 推荐执行后端 | 推荐配方/参数 | 说明 |
|---|---|---|---|
| **验收后高清化（七阶 / 四阶 / MV）** | **Tela**（已绑定时首选）；未绑定用 ComfyUI | `x2` 或 `qhd_fit`，原生无损 FLAC/母带重封装 | 比 ComfyUI 快 **2.9×–4.0×**，音频与原件完整性 100% 等价 |
| **四阶 / 七阶独立 Ref2VA 镜头** | **Tela**（已绑定时首选） | `native20`（Euler 20 步，CFG 1，shift 12/3，INT8 DiT + FP16 VAE，关闭默认 preset） | 完整 20 步速度已显著快于 ComfyUI 8 步 PDD8（`40s vs 60–72s`），无蒸馏损失 |
| **跨镜连续（`last_frame` / `latent_hold`）** | **ComfyUI**（必选） | ComfyUI 现有 `tail_latent` 接续链 | Tela `v0.5.23` 缺原始尾段潜变量导出/输入，界面与接口已具名拦截 |
| **MV 拍摄、FL2VA 首尾帧、二采、产中超分、LoRA、PDD8** | **ComfyUI**（必选） | ComfyUI 原有已验收工作流 | 完整能力覆盖，Tela 绝不静默降级 |
| **12GB 显存受限环境（仅独立 Ref2VA）** | ComfyUI 或 Tela `--vram-budget 12gb`（待评估） | 16GB 显卡无需开启限额 | 12GB 限额可将峰值显存压至 `12.8 GiB` 以下，但吞吐下降 |

## 7. 全量回归与静态检查结果

| 检查项 | 结果 | 实测详情 |
|---|---|---|
| 后端全量多核分片回归（`run_backend_shards.ps1`） | **通过（14/14 分片全绿）** | `files=402`，收集 `5,072` 项测试，`shards_with_failure_markers=0`，总耗时 `603.6s` |
| 前端全量单元测试（`vitest --no-file-parallelism`） | **通过（119/119 文件全绿）** | `659/659` tests passed（含新增 `telaIntegration.test.tsx` 与 `auditEventLabels.test.ts` 回归） |
| TypeScript 类型检查（`npx tsc -b --noEmit`） | **通过（0 错误）** | — |
| 前端生产构建（`npm run build`） | **通过** | `built in 2.11s` |
| Python 代码规范（`ruff check`） | **通过（0 错误）** | 覆盖 `backend/shine`、`backend/alembic`、`backend/tests` |
| Copilot 契约与知识库检查 | **通过** | `contracts ok: app=2.2.0 actions=40 knowledge=22 discovered=508` |
| Alembic 迁移与模型一致性检查 | **通过** | 单头 `f180f0010018 (head)`，隔离库全量升级通过，`alembic check` 无漂移 |
| Git Diff 格式检查（`git diff --check`） | **通过** | 零空白/冲突标记错误 |

## 8. 尚未验证或受上游限制的能力清单

1. **跨镜原始尾段潜变量接续（H5 / M3 §8.2）**：受限于 Tela `v0.5.23` HTTP 仅返回 `video/mp4` 且无 12 行尾桥注入协议；已在 `docs/upstream-audit.md` 记录源码级证据，保持 ComfyUI 执行。
2. **MV 拍摄（含 3.5s preroll `latent_hold` 与无损母带对齐）**：单镜强制驱动音频探针已通过，但受上游缺尾段潜变量接续与 AAC 封装限制，暂不开放 MV 拍摄，仅开放 MV 后期 RelayVSR X2 超分。
3. **PDD8 加速包加载**：实机负探针证实 ComfyUI `MiniMax-H3-Ref2VA-Acc-8Step.safetensors` 的 `[32, 96, 5376]` 时间步维度与 Tela `v0.5.23` LoRA 加载器不兼容；且 Tela `native20` 完整 20 步实测已快于 ComfyUI PDD8，当前无加载 PDD8 的必要。
4. **主观视觉/听觉人工盲评**：本轮全部真机样本均通过 `ffprobe` 参数校验与 `ffmpeg -xerror` 完整解码，未开展人工主观画质盲评（特别是 `--step-cache tea` 的细节保持度，故本轮未默认开放 `--step-cache tea`）。

## 9. 工作区改动与环境交还

- 所有开发与验收均在本地 `main` 分支原地完成，未新建分支/worktree，未推送主分支、未创建 PR、未发布安装包。
- 保留用户既有未提交改动 `backend/shine/asset_center/character_sheet.py` 原样未动。
- 仓库根 `.env` 与用户日常数据目录全程未修改、未读写（交还前核验根 `.env` SHA-256 与基线逐字节一致）。
- 测试根可丢弃临时文件经 `scripts/clean_test_workspace.py` 演练并清理，仅保留受保护历史目录与本轮本机验收证据索引；隔离验收栈已彻底关闭，零残留监听端口与 GPU 租约。
