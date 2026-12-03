# H3 同场景切镜视觉记忆（`same_scene_cut` / `shine-h3-compiler/2.18.0`）开发与真机对照验收报告

2026-12-03 在本机主仓 `main` 原地开发与实机验收。基线提交为 `5e5945d9fcd9f8cb6c2b308b5730f900e9420539`，目标编译器版本为 `shine-h3-compiler/2.18.0`。参考设计文档：[plan_20261203_h3_same_scene_cut_visual_memory.md](plan_20261203_h3_same_scene_cut_visual_memory.md)。

> **验收总结论（如实区分技术闭环与视觉效果）**
> - **Phase 1（离线架构与全量回归 Gate 1）**：**PASS**。8 分片 352 模块全量后端回归 `4,313 passed / 3 skipped / 0 failed`、`ruff`、隔离 `alembic upgrade head`、Copilot 双契约 `--check`、前端 `tsc`/Vite/Vitest `558/558`、25 个历史编译器版本逐字节冻结回放、红线零触碰全部通过。
> - **Phase 2（RTX 5080 真机技术闭环）**：**PASS（16/16 `PASSED`）**。两组同场景 8 镜经受管 `ProductionSeries` / 常驻 Worker 全程实机跑通，`0` 次 OOM、`0` 次 `H3_REFERENCE_LIMIT`，`scene_anchor`（4.0s 无音频 H.264）与 `prev_tail`（2.5s 无音频 H.264）正确内容寻址复用，`guide_slot=None`（零 `MiniMaxH3AddGuide`），收官 `16/16` GPU 租约干净 `RELEASED`。
> - **Phase 2（RTX 5080 A/B 视觉验收）**：**PARTIAL / NOT YET SUPERIOR ON DRASTIC ANGLE CUTS**。在当前快速配方（`0.5x / 672×384 / PDD 8`）与 `4.0s` `scene_anchor` 切片下，**S7（`carry_prev_tail=True`，双视频槽位 `<Video 1>+<Video 2>` 同景别调度走位）**与 **S5 后段反打特写背景（`2.50s–4.70s`）** 表现扎实、置景与道具几乎像素级锁定；但 **S2–S6 跨景别/180° 反打切镜** 暴露出 MiniMax-H3 对 4.0s `<Video 1>` 的强构图吸附（S2/S3 全程锁死在 S1 中全景、S5 前 `0.60s+` 粘滞 S1、S4 前 `0.30s` 泄露人物灰底棚拍参考图、S6 `0.60s` 弹回 S1），成片可用性暂未优于 `cut` 基线。详见第 3 节逐镜实测与改进方向。

---

## 1. Phase 1 实现摘要与红线核验

### 1.1 核心改动范围
- **数据契约与能力映射**：
  - `backend/shine/schemas.py`：`ContinuityMode` 新增 `SAME_SCENE_CUT = "same_scene_cut"`，兼容 `"SAME_SCENE_CUT_CONTINUITY"`；`ContinuitySettings` 新增 `anchor_shot_id`、`anchor_job_id`、`carry_prev_tail`、`blocking_anchor`，缺省值序列化省略以保持既有 `ShotSpec` 哈希不变。
  - `backend/shine/comfy/capabilities.py`：`same_scene_cut` 映射到既有 `VIDEO_REFERENCE_CONTINUITY`；`foundation/h3.py::continuity_first_frame_guide_slot()` 对 `same_scene_cut` 恒返回 `None`，绝不挂载 `MiniMaxH3AddGuide(frame_idx=0)`。
- **多源视觉记忆无音频切片**：
  - `backend/shine/foundation/h3.py` 与 `backend/shine/media/continuity.py`：新增 `same_scene_cut_window()`、`extract_continuity_video_segment()`、`continuity_source_jobs()`（保留 `continuity_source_job()` 兼容包装），输出无音频 H.264 `yuv420p` MP4（`scene_anchor` 夹在 `[2.0, 5.0]s`，默认 `[0.5, 4.5]s`；`prev_tail` 夹在 `[2.0, 3.0]s`，默认尾段 `2.5s`），`lineage` 写入 `role_slot` 并内容寻址复用；同时兼容受钉住的 `worker.py` / `preproduction.py` 现有 `load_continuity_reference()` 调用口径。
- **素材 12 文件预算与反打视角板互补**：
  - `backend/shine/services.py`：`build_reference_manifest()` 在展开场景视图前预留 `same_scene_cut` 的 1–2 个 `<Video N>` 槽位，100% 保留 `<Subject N>` 角色与活跃道具；存在 `<Video 1>` 时场景静态图展开收敛为 1 张（180° 反打 / OTS 优先选 `reverse` 互补板，满载 `>=11` 槽位时同向可省略）。
- **分镜书空间字段与排程 DAG**：
  - `backend/shine/agents/film_contracts.py`、`scene_director.py`、`continuity_engine.py`、`api_film.py`、`director/{contracts,package,streamline}.py`、`comfyops/production_series.py`：场次级支持 `spatial_layout` / `establishing_anchor_shot_id`，镜级支持三档连续性 + `carry_prev_tail` + `blocking_anchor`；`review_scene_board()` 落地定场锚点防大特写校验（`ESTABLISHING_ANCHOR_UNKNOWN` / `ESTABLISHING_ANCHOR_TOO_TIGHT`）与软告警（`SAME_SCENE_ALL_CUT_WARNING` / `SAME_SCENE_BLOCKING_AXIS_FLIP`）；`ProductionSeries` 按 `{anchor_shot_id}`（`carry_prev_tail=True` 追加 `{previous_shot_id}`）调度，前置未 `PASSED` 时进入依赖等待且不降级为 `cut`，定场镜重拍自动失效下游。
- **`H3PromptCompiler` 升级至 `2.18.0`**：
  - `backend/shine/h3/compiler.py`：冻结 `LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION = "shine-h3-compiler/2.17.0"`，新增 `same_scene_cut` 专属 `<Video 1>` / `<Video 2>` `partially_preserved` 语义、场景 `<Picture N>` 降权声明、`[Shot 1]` 句首 `At 0.0s, execute a fresh hard cut...` 与 `Spatial axis lock:` 轴线锁。
- **`manual4` 独立闭环**：
  - `backend/shine/manual4/` 内部独立完成 Schema v5 增量迁移（`m4_shots.{anchor_shot_id,carry_prev_tail,blocking_anchor}`、`m4_jobs.anchor_job_id`）、`<Video N>` 槽位预留与 `manifest_digest()` 摘要、`spec_review.py` 标签识别及 `manual4/worker.py` 无音频派生。

### 1.2 硬性红线核查
| 红线项 | 核查结果 |
| --- | --- |
| 零触碰 `backend/shine/literary/drama.py` | **PASS**（`git diff --name-only` 确认未改动） |
| 零触碰 `client_review_identity` 钉住文件（`worker.py` / `preproduction.py` / `comfy/client.py` / `quality/client_identity.py` / handoff） | **PASS**（未触发审片重校准） |
| `director7` 与 `manual4` 严格隔离 | **PASS**（`backend/tests/manual4/test_isolation_static.py` 3/3 通过） |
| Ref2VA only、无全局 UI 开关、`<Subject N>` 不裁剪、BGM 禁用（`N/A`） | **PASS** |
| `H3PromptCompiler <= 2.17.0` 逐字节冻结 | **PASS**（对照 `git show 5e5945d9:backend/shine/h3/compiler.py` 全 25 个历史版本 × 3 类镜头 = 75 组，`prompt`、`sections`、`prompt_sha256` 逐字节一致） |
| `<日常数据目录>` 零读写、仓库 `.env` 零修改、仅 `.md` 入库 `docs/` | **PASS**（`.env` SHA-256 始终为 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`） |

---

## 2. Gate 1 离线回归结果

| 门禁检查 | 结果与一手记录 |
| --- | --- |
| 新增专项测试 | **PASS**（`backend/tests/test_same_scene_cut_v218.py` 6/6，覆盖 1.1–1.6 全部契约、2.17.0 冻结、12 槽位预算、多源切片/失效、定场锚点校验、`manual4` 独立闭环） |
| 定向关联回归 | **PASS**（`test_same_scene_cut_v218.py`、`manual4/test_isolation_static.py`、`test_continuity_engine.py`、`test_h3_compiler.py`、`test_h3_skill_internalization_v217.py`、`test_scene_sheet_and_angle_routing.py`、`test_camera_first_directing_e2e.py` 全部通过） |
| 全量后端 8 分片回归 | **PASS**。归档 `F:\ShineTest\shards-20261203-095033-817`（352 测试模块、4,316 收集项：**4,313 passed / 3 skipped / 0 failed / 0 errors**，8/8 分片退出码 `0`，耗时 `796.7s`，`bt-*` 已自动清理）。首轮 `shards-20261203-093511-286` 唯一失败项为 `test_camera_first_directing_e2e.py::test_genre_b_epic_battle_camera_first_end_to_end`（旧 5 镜全 `cut` 夹具触发新软告警 `SAME_SCENE_ALL_CUT_WARNING`），对齐断言后复跑全绿并清理旧 `bt-*`。 |
| 代码风格与格式 | **PASS**（`ruff check --no-cache backend/shine backend/tests` 0 错误；`git diff --check` 通过） |
| 数据库迁移 | **PASS**（隔离临时库 `alembic upgrade head` 正常升至 `f180f0010010`） |
| Copilot 双份契约校验 | **PASS**（生成器刷新后两个 `--check` 通过，`app=2.2.0 actions=40 knowledge=22 discovered=471`） |
| 前端契约与构建 | **PASS**（未执行 `npm ci`/`npm install`；`npx tsc --noEmit`、`npm run build`、Vitest `104/104` 文件 / `558/558` 用例全绿） |

相对基线 `5e5945d9`，`git diff --stat` 共修改 38 个已跟踪文件（`+1,863 / -216` 行）并新增 `backend/tests/test_same_scene_cut_v218.py`。

---

## 3. Phase 2 本地 RTX 5080 / ComfyUI 快速对照实机验收

### 3.1 硬件、配方与隔离环境
- **GPU**：NVIDIA GeForce RTX 5080（`16,303 MiB` VRAM），开跑前显存基线 `1,559 MiB`（空闲 `14,419 MiB`）。
- **快速真机配置**：`0.5x`（`672×384`）、`24 fps`、`clip_seconds=5.0`、`generation_mode="Ref2VA"`、`model_variant_id="h3-ref2va-int8-convrot"`、`accelerator_id="pdd8"`、`second_pass.enabled=False`、`upscale.enabled=False`、`self_review_scope="basic"`（`672×384`）、固定统一 `RandomNoise.noise_seed=77`。
- **隔离运行链路**：通过 `scripts/start_shine.ps1` 启动独立隔离栈（数据目录 `<测试根>\acceptance\20261203_h3_same_scene_cut\data`，端口 API `8149` / Web `5198` / Supervisor `8799` / 受管 ComfyUI `8248`，`SHINE_RUNTIME_ENV_PATH` 指向隔离 `runtime.env`）。经 `POST /api/v1/setup/prepare/execute` 复用本机 `F:\AIGC2026\ComfyUI_Mie_2026_V8.0_Base\ComfyUI`，**0 字节模型下载**，受管合同核验 `services_verified=true`。全程经 `POST /api/v1/projects/{id}/production-series` 由常驻 Worker 调度。
- **统一主素材（两组逐字节一致）**：
  - `master_liwei.jpg`（SHA-256 前缀 `c9be36186920`，海军蓝粗花呢西装 + 米白高领毛衣）
  - `master_shenqing.jpg`（SHA-256 前缀 `0650d7af3288`，酒红羊毛大衣 + 象牙白丝绸衬衫）
  - `master_study_front.jpg`（SHA-256 前缀 `ce9fb0808c17`，左胡桃木书架 + 中橡木书桌/翡翠绿银行家台灯/皮面笔记本 + 右雨夜拱窗）
  - `master_study_reverse.jpg`（SHA-256 前缀 `bcf5b229309f`，反打墙面：深橡木门 + 衣帽架 + 复古黄铜圆形挂钟 + 暖光边柜台灯）

### 3.2 技术执行与资源指标（Group A vs Group B）
- **Group A（基线 `cut`，`series=61160c01-3160-471c-96ae-a2e516a431c1`）**：**8/8 `PASSED`**，`COMPLETED / RELEASED`，总墙钟耗时 **`820.0s`**（S1 含 ComfyUI 冷启动 `158.3s`，S2–S8 暖机单镜 `76.5s–113.3s`）。
- **Group B（新方案 `same_scene_cut`，`series=cee5d854-f85e-4e86-a67f-6ed6b818a3c8`）**：**8/8 `PASSED`**，`COMPLETED / RELEASED`，总墙钟耗时 **`1,014.1s`**（S1 暖机 `93.8s`，S2–S6 单视频槽位单镜 `117.0s–149.6s`，S7 双视频槽位 `190.2s`，S8 `last_frame` `80.6s`）。
- **连续性无音频派生实证（`ffprobe` 逐流核验）**：
  - `scene_anchor`（`9ae7e45f`，`239,161 B`）：仅含 1 条视频流 `h264 / yuv420p / 4.000000s`（**0 条音频流**，`[0.5, 4.5]s`），被 Group B S2–S7 共 6 镜内容寻址复用。
  - `prev_tail`（`9a4f01b2`，`160,476 B`）：仅含 1 条视频流 `h264 / yuv420p / 2.500000s`（**0 条音频流**，`[2.666, 5.166]s`），作为 `<Video 2>` 挂载到 Group B S7。
- **16 镜逐镜证明表**（所有成片经 `ffprobe` 核验均为 `672×384 / 24 fps / 124 frames / 5.165s / h264+aac`）：

| 镜号 | 设定机位/动作 | Group A (`cut`) 槽位 / 字节 / SHA-256 前缀 | Group B (`same_scene_cut`) 槽位 / `VHS_LoadVideo` / `AddGuide` / 字节 / SHA-256 前缀 | `noise_seed` |
| --- | --- | --- | --- | --- |
| **S1** | MWS 双人定场镜 | `cut` · 3 refs (2S/1P/0V) · `749,746 B` · `f0003f075c63` | `cut` · 3 refs (2S/1P/0V) · `0` · `False` · `749,746 B` · `ea1631e5173b` | `77` |
| **S2** | MCU 李伟（左朝右，对白） | `cut` · 2 refs (1S/1P/0V) · `586,987 B` · `91b76087096a` | `same_scene_cut` · 3 refs (1S/1P/1V) · `1` · `False` · `491,347 B` · `5dc1008defbe` | `77` |
| **S3** | 180° OTS 反打沈晴（右朝左，对白） | `cut` · 3 refs (2S/1P/0V) · `490,443 B` · `ea4235374ef5` | `same_scene_cut` · 4 refs (2S/1P/1V) · `1` · `False` · `507,722 B` · `c1e468e092bf` | `77` |
| **S4** | MS 跨桌双人较近中景 | `cut` · 3 refs (2S/1P/0V) · `1,311,551 B` · `67d7a79b384f` | `same_scene_cut` · 4 refs (2S/1P/1V) · `1` · `False` · `1,020,825 B` · `29309150caae` | `77` |
| **S5** | CU 沈晴反打反应特写 | `cut` · 2 refs (1S/1P/0V) · `617,308 B` · `b9060ca7bdb3` | `same_scene_cut` · 3 refs (1S/1P/1V) · `1` · `False` · `500,057 B` · `fcffd1870f50` | `77` |
| **S6** | 低角度 MS 李伟合笔记本 | `cut` · 2 refs (1S/1P/0V) · `973,539 B` · `1a418802d90a` | `same_scene_cut` · 3 refs (1S/1P/1V) · `1` · `False` · `762,346 B` · `bcb8471caafe` | `77` |
| **S7** | MWS 李伟起身走向拱窗 | `cut` · 3 refs (2S/1P/0V) · `1,373,047 B` · `2df0d9821d80` | `same_scene_cut (carry_prev_tail=True)` · 5 refs (2S/1P/2V) · `2` · `False` · `1,003,715 B` · `277ac1a7db99` | `77` |
| **S8** | MS 拱窗动作续拍对照 | `last_frame` · 4 refs (2S/2P/0V) · `866,601 B` · `0848714c0c17` | `last_frame` · 4 refs (2S/2P/0V) · `0` · `False` · `885,464 B` · `027e2bc5e8da` | `77` |

- **显存、错误与租约核查（核查 4）**：
  - 全程 16 镜抽样观测最高显存 `15,491 MiB / 16,303 MiB`（安全运行在 16GB 显存内），`worker.err.log` 与 `renderer-*.log` 中 **0 次 CUDA OOM / HostBuffer 故障**，**0 次 `H3_REFERENCE_LIMIT` 报错**。
  - 隔离 SQLite `resource_leases` 收官统计：**`RELEASED: 16`**，活跃 / 等待 / 待对账均为 **`0`**；停栈后显存回落至 `1,683 MiB`（空闲 `14,295 MiB`），隔离端口 `8149/5198/8799/8248` 全部停止监听。

### 3.3 关键帧 A/B 视觉核查（如实记录）
基于抽帧拼图（均保存于本机 `<测试根>\acceptance\20261203_h3_same_scene_cut\evidence\`，不入库）：
- `ab_overview_8shots_midframe.jpg`（SHA-256 前缀 `00376786c28c`）
- `ab_comparison_sheet_1_S1_S4.jpg`（SHA-256 前缀 `f3bd63fccbe9`）
- `ab_comparison_sheet_2_S5_S8.jpg`（SHA-256 前缀 `12f0e26053c2`）
- `groupB_opening_hardcut_check_S2_S7.jpg`（SHA-256 前缀 `84efe97bce22`）
- `acceptance_metrics.json`（SHA-256 前缀 `1e539b0274ba`）

逐项核查结果如下：
1. **核查 1（左右站位与 180° 轴线）**：
   - S1–S7 两组均未发生左右反转；S8 窗边汇合时两组均因人物调度变为沈晴在左、李伟靠右侧拱窗。
   - 但 **Group B 在 S2–S6 的左右稳定主要源于被拉回 S1 全景机位**，未能真正交付跨景别正反打（反观 Group A 在 S2 MCU、S3 180° OTS、S5 CU、S6 MS 均实际完成了景别/机位切换，仅 S4 出现两人突变为站姿的连贯性瑕疵）。
2. **核查 2（固定地标、光影色温、道具摆放）**：
   - **Group B 正面亮点**：同景别画面（S1、S7、S8 `2.50s`）与 S4 末段（`4.70s`）对胡桃木书架、橡木书桌、翡翠绿台灯、皮面笔记本、雨夜拱窗与冷暖色温的锁定达到接近像素级，S4 保持了坐姿（优于 Group A 站起穿帮），S5 后段（`2.50s–4.70s`）沈晴反打特写背景（深木护墙板 + 复古黄铜挂钟 + 暖灯）比 Group A 更干净自然。
   - **Group B 缺陷**：S4 `0.00s–0.30s` 脱离书房环境直接输出李伟灰底棚拍参考图；S3 `4.70s` 暗墙中段突增小圆挂钟；S6 `0.00s–0.30s` 冷暗近景与 `0.60s` 暖调 S1 全景产生光色断层。
3. **核查 3（反打背景与 `0.0s` 硬切洁净度）**：
   - **S7 (`carry_prev_tail=True`, `<Video 1>+<Video 2>`)：PASS**。`0.00s` 起干净承接 S6 尾段站立持书状态并平滑走向拱窗，无灰底闪帧、无跳切或拖影。
   - **S2–S6 (`carry_prev_tail=False`, 4.0s `<Video 1>`)：FAIL（5/5 存在严重粘滞或开场穿帮）**：
     - **S2、S3**：`0.00s–4.70s` 全程被 4.0s `<Video 1>` 吸附在 S1 中全景双人画面，未产生 MCU / 180° OTS 切镜。
     - **S4**：`0.00s–0.30s` 直接泄露 `<Subject 1>` 灰底棚拍参考照，`0.60s` 跳回 S1 全景，`4.70s` 才切入较近双人镜头。
     - **S5**：`0.00s–0.60s` 粘滞 S1 全景，中段才硬切至沈晴特写（后段背景质量优于 Group A，但前段废帧导致无法直接剪辑）。
     - **S6**：`0.00s–0.30s` 闪现李伟近景，`0.60s` 弹回 S1 全景并锁死至结尾。

### 3.4 根因分析与后续调优建议（供下一轮决策）
本次实机 A/B 实验清晰定位了一个 **MiniMax-H3 模型侧的物理边界**：即使不挂 `MiniMaxH3AddGuide(frame_idx=0)`，向 `MiniMaxH3Ref2VA` 传入长达 **4.0s 的全画幅定场 `<Video 1>`** 在 PDD 8 步加速下仍会触发极强的视频构图延续先验（shot-type collapse），压制提示词中的景别切换与 180° 反打指令；而当镜头本身维持相近景别并做连续调度（如 S7 `carry_prev_tail=True`）时，该机制则极其稳定。

建议下一轮在单独修订中对照验证以下三项模型侧收敛方案（本轮未擅自改写已冻结实证）：
1. **单帧静图锚点 vs 短视频锚点对比**：对景别/机位剧烈变化（MWS → MCU/CU/180° OTS 且 `carry_prev_tail=False`）的切镜，评估改传 S1 抽出的 **1 张干净场景关键帧 `<Picture>`**（或 2.0s 最小长度 `<Video 1>`），保留 `<Video 1>`/`<Video 2>` 给同景别延续或 `carry_prev_tail=True` 调度镜。
2. **排查参考图首帧泄露**：检查 S4 为什么在 `0.00s–0.30s` 出现 `<Subject 1>` 灰底原图（可能与 `same_scene_cut` 同时携带 `<Subject 1>` + `<Picture 3>` + 4.0s `<Video 1>` 且 PDD 8 步早期去噪冲突有关），对比原生非 PDD 步数或 `1.0x` 分辨率。
3. **本轮未运行项如实声明**：本地 VLM / ASR 审片模型未在本轮隔离环境下载或执行真实正负校准（本轮未触碰任何 `client_review_identity` 钉住文件，不触发重校准要求）；本轮未执行 `manual4` 的真机 GPU 出片（`manual4` 闭环已在离线单测 `test_manual4_same_scene_cut_end_to_end` 中完整覆盖）。

---

## 4. 清理与交还核验

- **隔离清理**：`python scripts/clean_test_workspace.py --work-root F:\ShineTest --apply --prune-links` 演练与正式执行一致，清除本轮 `acceptance/20261203_h3_same_scene_cut/data` 共 **`619.2 MiB`（1,261 文件，0 错误）**，保留本机证据 `acceptance/20261203_h3_same_scene_cut/evidence`（`21.2 MiB`，含 16 支原片 MP4、4 张对照拼图、运行日志与完整 `acceptance_metrics.json`）。复验待删 `0.0 MiB`、0 错误。
- **测试根占盘**：清理后 `F:\ShineTest` 总占盘 **`1,183.0 MiB`（`1.16 GiB`）**，满足 `< 2 GiB` 预算。
- **本机环境与 `.env`**：仓库根 `.env` SHA-256 维持 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`；所有隔离端口（`8149/5198/8799/8248`）无监听，RTX 5080 显存回落至 `1,683 MiB`（空闲 `14,295 MiB`）；开工前日常栈端口 `8000/5173/8790` 即处于未启动状态，未触碰 `<日常数据目录>`。

---

## 5. 第 2 轮复验记录（方案 A + 方案 B：静帧 PNG `scene_anchor` + 正向新机位前置提示词）

针对第 1 轮暴露的「4.0s `<Video 1>` 强构图吸附」问题，对照本机 ComfyUI 源码（`nodes_minimax_h3.py` 与 `model_base.py`）定位 `ref_videos` 占 6 个时空隐帧（`latent_t=6`）而 `ref_images` 仅占 `latent_t=1`，遂实施**方案 A + 方案 B**并在独立隔离目录 `F:\ShineTest\acceptance\20261203_h3_same_scene_cut_r2\` 复跑第 2 轮 8 镜（与第 1 轮完全相同 4 张主素材、8 镜脚本与 `noise_seed=77`）。

### 5.1 本轮增量改动与离线核验
- `backend/shine/foundation/h3.py`、`media/continuity.py`、`services.py`、`comfy/capabilities.py`、`manual4/*`：
  - `same_scene_cut` 主锚点 `scene_anchor` 改为抽取 S1 中段实拍高清静帧 PNG（`<Picture N>`，`latent_t=1`，零 `MiniMaxH3AddGuide`）；
  - 可选次源 `prev_tail`（仅 `carry_prev_tail=True`）收紧为 2.0s 无音频 H.264 MP4（`<Video 1>`）；
  - `continuity_capability("same_scene_cut")` 对齐为 `SOFT`（双源 `<Video 1>` 仍由 `resolve_reference_slots` 强校验 `reference_video_1`）。
- `backend/shine/h3/compiler.py`（仍在未发布工作区 `2.18.0`）：`same_scene_cut` 不再抢占 `[Shot 1]` 句首（新机位/景别前置到 `0.0s`），删除 `without continuing` / `do NOT continue` 否定句，并在 `<Subject N>` 明确人物直接融入实景光影。
- **离线验证**：`test_same_scene_cut_v218.py`、`test_offline_e2e.py`、`backend/tests/manual4/`、`test_h3_skill_internalization_v217.py` 全部通过；`ruff` 0 错误；25 个历史编译器版本逐字节冻结回放通过。

### 5.2 第 2 轮 RTX 5080 实机技术指标（Group B2：`series=ebe96481-7b8b-4740-b7e0-d49e081fecaa`）
- **技术执行**：**8/8 `PASSED`**，`COMPLETED / RELEASED`，总耗时 **`1,082.8s`**（S2 `104.8s`、S4 `104.7s` 较第 1 轮提速 20–45s/镜），峰值显存 **`15,597 MiB / 16,303 MiB`**，**0 次 OOM / 0 次 `H3_REFERENCE_LIMIT`**，收官 **`11/11` GPU 租约 `RELEASED`**。
- **槽位实证**：S2/S5/S6 为 `3 refs (1S/2P/0V)`（含 `<Picture 3>` S1 静帧）；S3/S4 为 `4 refs (2S/2P/0V)`（含 `<Picture 4>` S1 静帧）；S7 为 `5 refs (2S/2P/1V)`（含 `<Picture 4>` S1 静帧 + `<Video 1>` S6 2.0s 尾段）；S8 为 `last_frame`。

### 5.3 三方关键帧视觉对照结果（`BASE cut` vs `R1 4s<Video>` vs `R2 静帧<Picture>+正向提示词`）
本机三方证据目录：`F:\ShineTest\acceptance\20261203_h3_same_scene_cut_r2\evidence\`
- `three_way_overview_8shots_midframe.jpg`（SHA-256 前缀 `556a593bb2d4`）
- `r2_ab_sheet_1_S1_S4.jpg`（SHA-256 前缀 `4b4c1b496150`）
- `r2_ab_sheet_2_S5_S8.jpg`（SHA-256 前缀 `26010147954a`）
- `r2_groupB2_opening_hardcut_check_S2_S7.jpg`（SHA-256 前缀 `9c6c0b5b946a`）
- `r2_acceptance_metrics.json`（SHA-256 前缀 `590bcb999bc2`）

**客观视觉结论（R2 明显优于 R1，但跨景别/反打切镜仍未打败 BASE `cut`）**：
1. **R2 成功修复的问题**：
   - **S2 MCU（PASS）**：`0.00s–4.70s` 一步到位进入李伟左侧中近景，无 S1 残留，布光影调与地标比 BASE 更贴合 S1；
   - **S4 灰底棚拍泄露彻底消除**，且 `2.50s` 双人中景保持了坐姿（优于 BASE 两人站起穿帮）；
   - **S7（`carry_prev_tail=True`，静帧 + 2.0s `<Video 1>`）**：`0.00s` 无缝承接起身走向拱窗，桌面/绿灯/书架锁定最稳（仅 `0.25s–0.60s` 头顶轻微顶框）。
2. **R2 仍未解除的模型侧本质瓶颈**：
   - **S3（180° OTS）、S6（微仰角中景）**：依然 `0.00s–4.70s` 全程锁死在 S1 双人全景（S3 甚至在中间木柱硬贴出模糊圆钟与壁灯穿帮）；
   - **S4、S5**：`0.00s–0.60s` 依然粘滞在 S1 双人全景，直到 `0.60s` 之后才片内硬跳切到新景别（尽管 S5 后段反打特写背景优于 BASE，但开镜 `0.60s+` 废帧仍不可直接入剪）；
   - **S8（`last_frame`）**：本轮 `t=2.50s` 出现男主暂时消失、`4.70s` 再出现的回归瑕疵。
3. **两轮实机证实的核心规律**：
   - MiniMax-H3 Ref2VA 对 **「已包含同批人物的完整实拍定场帧」（无论 `<Video>` 还是 `<Picture>`）** 存在极强的构图拷贝先验——只要画面里已经有人物站位，大幅换机位/180° 反打时模型就会把它当成首帧构图模板；而 BASE `cut` 之所以能干净切出 S2/S3/S6，正是因为传入的是**无人空场景板**（`<Picture>`）。
   - 因此，**带人物的 S1 实拍锚点适合同机位/同轴推进（S2）或连续调度走位（S7 `carry_prev_tail=True`）**；而 **180° 反打与大幅跨景别切镜** 更适合走「空场景视角板（可由定场帧去人/视角编辑派生）+ `blocking_anchor` 文本轴线锁」。

### 5.4 第 2 轮清理状态
- 已执行 `scripts/clean_test_workspace.py --work-root F:\ShineTest --apply --prune-links`，清理 `acceptance/20261203_h3_same_scene_cut_r2/data` 共 **`551.0 MiB`（0 错误）**，保留两轮 `evidence/`；`F:\ShineTest` 总占盘 **`1,196.5 MiB`（`1.17 GiB < 2 GiB`）**；仓库 `.env` SHA-256 维持 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`，GPU 显存回落至 `1,650 MiB`（0%）。


---

## 6. R3 路线 1 收敛与 RTX 5080 复验

2026-12-03 在主仓 `main` 原地完成。基线为 `5e5945d9fcd9f8cb6c2b308b5730f900e9420539`。本轮视频、拼图、日志及回执位于 `<测试根>\acceptance\20261203_h3_same_scene_cut_r3\evidence\`。复核了 R1/R2 开镜拼图、R2 中帧总览及两轮指标文件，SHA-256 与前文的五个校验前缀一致。

### 6.1 代码收敛

- `media/continuity.py::same_scene_cut_source_intents` 从现有 `ShotSpec` 读取机位、景别、目标演员和走位意图。七阶参考清单、导演包预检、`ProductionSeries` 排程及 Job 依赖都使用这项裁决。用空景板的镜头在维持 `same_scene_cut` 语义的同时脱离无关的成片依赖。
- 反打、过肩、大幅机位变化以及会带入额外演员的单人中近景，送入该镜已绑定的空景板。上一镜发生走位且尾段机位与本镜不兼容时，使用空景板和本镜的起始站位，避免较早的定场画面把动作拉回旧姿势。同机位、景别和演员兼容时仍支持静帧，匹配机位的上一镜尾段仍可作为无音频视频参考。
- `2.18.0` 的空景切镜从 `[Shot 1]` 开头给出目标构图、站位与现有 `blocking_anchor`。风格仍来自冻结的 Style Bible。兼容旧调用方传入字典形态的 `continuity`，沿用已有的 `_continuity_mode`。四阶仍使用它的人工素材绑定与冻结原文。
- R3 源码修改集中在 `media/continuity.py`、`services.py`、`comfyops/production_series.py`、`director/{contracts,package}.py`、`h3/compiler.py` 与定向测试。对 `client_review_identity._FILES` 逐项复查，`schemas.py` 在接手前已有 22 行增量，属于审片身份钉住文件。相对 HEAD 的工作区 Git 对象在接手与收口时均为 `0344af73c5c3f2402ba177309176000ed4409032`。本轮对钉住文件和 `literary/drama.py` 的接手前后差异为 0。这一客户端身份的 VLM/ASR 实机校准状态记为未校准。

### 6.2 分组、真机参数和技术证据

四张主素材复用 R1 归档中的原始字节。最终八镜批次从 R2 视频内嵌提示词恢复了原 Style Bible 的风格措辞和两句原对白，镜头结构化输入根据归档镜头还原。S7/S8 的复拍明确收紧了起始站位、持物、家具和走位。对比固定素材、配方及种子，参考合同与部分镜头措辞都参与了调整。

全程由隔离 `ProductionSeries` 和常驻 Worker 经受管 ComfyUI 执行。整备计划下载量为 0 字节。所有提交使用 `Ref2VA`、`h3-ref2va-int8-convrot`、`pdd8`、`0.5x / 672×384 / 24 fps / 5.0s` 输入合同，无二采和 2X。实际输出为 124 帧、约 5.165 秒的 H.264 + AAC。

| 批次 | Series ID | 技术结果 | 现场结论 |
| --- | --- | --- | --- |
| 诊断八镜 | `21ef4195-4a8f-451e-b8b7-da1d56d284e5` | 8/8 `PASSED`，919 秒 | S3 已能直接反打。S2 的定场静帧仍带入额外演员。S5 只有空景板时仍先全景再切特写，促成单人构图裁决与开镜文字前置。 |
| 对照八镜 | `481783c5-39af-43c6-8b3c-ecb28b892eb3` | 8/8 `PASSED`，871 秒 | 用作最终样片 S1–S6。S7 机位合格，但接在 S6 站立尾帧后回到坐姿，因此继续修边界。 |
| S7/S8 衔接复拍 | `66a3cf07-602a-4d33-9760-588a434be485` | 2/2 `PASSED`，233 秒 | S7 首帧已站立持书。椅背变为木栅，S8 前景遮挡时间较长，保留作对照。 |
| S7/S8 细节复拍 | `2381e421-a624-4d43-b5a9-9be98a2959e0` | 2/2 `PASSED`，263 秒 | 用作最终样片 S7–S8。恢复皮椅，女主通过左侧通道，男主保持在窗边。 |

20 次真机拍摄均技术通过，四个 Series 均 `COMPLETED / RELEASED`。已归档 Worker 与渲染器日志中没有 CUDA OOM、HostBuffer 错误或 `H3_REFERENCE_LIMIT` 记录。四批采样最高为 `15,546 / 16,303 MiB`，最终样片所用批次采样最高为 `15,535 MiB`。

最终八镜均通过 FFmpeg 全片解码。成片 SHA-256 与 attempt 一致。MP4 内嵌实际图经剔除 ComfyUI 在 `LoadImage` 写入的 `is_changed` 缓存字段后，8/8 与提交回执的 canonical graph SHA-256 一致。每镜实际 `noise_seed=77`，角色图 SHA-256 与各自原主素材一致，`non_diegetic_music=N/A`。S2–S7 无视频入口和首帧 Guide，S8 的现有 `last_frame` 对照使用 S7 的真实尾帧，Ref2VA 图内保留 `MiniMaxH3AddGuide(frame_idx=0)`。最终源码重放这八份冻结请求，提示词与摘要逐字节一致。

| 镜号 | 参考 | 提交图 SHA-256 前缀 | 成片 SHA-256 前缀 |
| --- | --- | --- | --- |
| S1 | 双角色 + 正面空景 | `bc6c52baf6ca` | `6f437dc873ed` |
| S2 | 李伟 + 正面空景 | `d6728b342f83` | `47cf6061ba53` |
| S3 | 双角色 + 反打空景 | `f722b2d8e782` | `8d7c857a8256` |
| S4 | 双角色 + 正面空景 | `7c39c54a2b7d` | `cb8a88603a18` |
| S5 | 沈晴 + 反打空景 | `1d8620c16d29` | `080699c9c16a` |
| S6 | 李伟 + 正面空景 | `d992a698181c` | `5cbb262eb620` |
| S7 | 双角色 + 正面空景 | `3ca152927f05` | `6963946cdd96` |
| S8 | 双角色 + 正面空景 + S7 尾帧 | `61d14bd3fa3e` | `4d3deffad585` |

### 6.3 首帧、轴线和动作

- **S2** 在 0.00 秒进入李伟单人中近景。视线朝右，书架、绿灯和雨窗保留。
- **S3** 在 0.00 秒进入过肩反打。李伟肩部在左前景，沈晴在右侧朝左，反打墙面的挂钟与暖灯可见。
- **S4** 从较近的双人坐姿起镜，保留桌面与人物左右关系。未观察到 R1 灰底闪帧或 R2 的全景延迟。
- **S5** 首帧即为沈晴特写，光色、挂钟和反打方向连贯。原先的片内全景跳切未复现。
- **S6** 从略低的单人中景起镜，片尾李伟已站立持书，没有弹回 S1 全景。
- **S7** 首帧从眼平宽景承接站立持书，随后走向拱窗，沈晴维持坐姿。皮面椅、书架、绿灯和书桌保持可辨，重置为坐姿的现象未复现。
- **S8** 由所选 S7 真实尾帧接续。0.375–1.333 秒逐帧复看可辨窗边男主的轮廓，女主经过前景时有局部遮挡。R2 的 2.50 秒丢人未复现。
- 与 BASE 对照，轴线和主要布景关系达到本样片验收口径。S4 坐姿、S5 开镜及 S6→S7 持物连续性更符合分镜。本结论限于本场景与本机配方，最终八镜的产品验收字段均为 `pending_review`。四阶在本轮以离线隔离与闭环回归为准。

本机拼图包括 `r3-closeout-opening-S2-S7.jpg`、`r3-closeout-continuity-edges.jpg`、`r3-closeout-four-round-overview.jpg`、`r3-closeout-S8-visibility.jpg` 和 `r3-closeout-S8-crossing-frames.jpg`。最终技术回执为 `r3-closeout-technical-audit.json`。


### 6.4 Gate 1 最终源码终验

| 检查 | 结果 |
| --- | --- |
| 后端 8 分片 | **PASS**。352 个模块，共 4,316 项，**4,313 passed / 3 skipped / 0 failed / 0 errors**。8/8 退出码均为 0，日志无 `FAILED` 或 `ERROR` 行。耗时 829.8 秒。归档为 `<测试根>\shards-20261203-124055-933\`。保留 R1 分片日志及本轮各次尝试的日志。 |
| 历史编译器 | **PASS**。直接读取 `git show 5e5945d9:backend/shine/h3/compiler.py`。25 个版本 × 5 组输入共 125 组，`prompt`、`sections` 和 `prompt_sha256` 逐字节一致。包括空参考的历史基础样例、Ref2VA 切镜、对白、尾帧衔接和旧字典输入。 |
| 隔离与卫生 | **PASS**。`manual4/test_isolation_static.py` 3/3，`test_workspace_hygiene.py` 10/10。 |
| Ruff 与 Git | **PASS**。`ruff check --no-cache backend/shine backend/tests` 与 `git diff --check` 通过。 |
| Copilot 双契约 | **PASS**。两份生成器 `--check` 均通过，`app=2.2.0 actions=40 knowledge=22 discovered=471`。 |
| 前端 | **PASS**。`tsc --noEmit`、Vite 构建、Vitest 104 文件 / 558 项通过。 |
| Alembic | **PASS**。隔离库迁移至 `f180f0010010`。 |

第一次分片继承了本轮栈的 `SHINE_RUNTIME_ENV_PATH`，使部分测试触发 `RUNTIME_SETTINGS_PATH_OUTSIDE_DATA_DIR`。清除分片进程的覆盖值后，第二次分片发现旧字典形态的连续性在开镜分支中被当成对象访问。修复复用了 `_continuity_mode`。随后全量通过，S7 动作回跳的修复完成后又对最终源码执行了表中的全量终验。

隔离栈第一次启动时，缺少该数据目录的依赖回执，启动脚本自动执行了一次 `npm ci`。后续用同一隔离目录的依赖回执启动。两个锁文件的哈希保持原值。诊断批次入队回执曾与后续回执发生文件名冲突，诊断身份以已保留的终态回执和入队日志核对，后续批次入队回执单独归档。

### 6.5 停栈、清理与本地交付

- 以 `POST /api/v1/setup/managed-processes/release` 核验受管后台，随后用 `scripts/stop_shine.py --data-dir <本轮 data>` 停隔离栈，退出码为 0。`processes.json` 和 `supervisor.json` 已撤销。8151、5201、8801、8249 均无监听。36 条租约全部 `RELEASED`。RTX 5080 由验收峰值回落至 1,651 MiB。
- `scripts/clean_test_workspace.py --work-root <测试根> --apply --prune-links` 按演练清单执行，保留本机约定中的旧备份及 R1/R2 轮次。移除 R3 隔离数据 625.5 MiB、R3 定向 basetemp 22.4 MiB、两次失败分片留下的 basetemp 9,534.6 MiB。合计 **10,182.5 MiB**，错误 0，复查待清 0.0 MiB。清理后占盘约 **1,228.5 MiB（1.20 GiB）**，满足 2 GiB 预算。三个轮次各自的 16、8、20 支原片均可读取。
- 仓库 `.env` SHA-256 为 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`。运行与复验范围限定在隔离目录，日常启动复验按本轮零访问日常数据的要求留空。最终工作区 diff 为本轮证据目录的 `same-scene-cut-r3.diff`，`main` 的 HEAD 为开始时的基线，暂存区为空。

---

## 7. R4 复核、反例修订与有区分度实机对照

2026-12-03 在主仓 `main` 原地完成。接手基线为 `c1d571dd0de300fd470d7ee9544019a64efad046`（父提交 `5e5945d9fcd9f8cb6c2b308b5730f900e9420539`），当前编译器为 `shine-h3-compiler/2.18.0`（本轮未变更提示词输出规则，`compiler.py` 与 `c1d571dd` 逐字节一致）。本轮所有证据位于 `<测试根>\acceptance\20261203_h3_same_scene_cut_r4\evidence\`。接手前已核对 R3 开镜拼图、边界拼图、S8 交叉帧及 `r3-closeout-technical-audit.json`，R1/R2/R3 原样保留。

### 7.1 审片身份与 VLM/ASR 校准核查

- **钉住文件核查**：逐项比对 `5e5945d9..c1d571dd` 中 `backend/shine/quality/client_identity.py::_FILES` 全部 27 个文件的 Git 对象，仅 `backend/shine/schemas.py` 存在接手前已合入的 22 行增量（blob `fb648d9d3e5f` → `1454906af0dd`）。`review_client_identity()` 由父提交的 `15e89a1188cc28bceaab9cbd95951ebd048766763ed4cd20c1096cfa64fa2926` 变为 `7e103d3532a23eadc5d851e5c4879e048f75775af69a3a1e14198d95e7cb7a9d`。本轮对全部 27 个钉住文件及 `backend/shine/literary/drama.py` 保持相对 `c1d571dd` 零改动。
- **旧回执与制片计划适用性**：经核对 `backend/shine/comfyops/native.py` 与 `backend/shine/preproduction.py`，凡钉住旧 `client_review_sha256` 的历史 `VLM_REVIEW` `WorkflowRevision` 在 `native_errors()` 中触发 `NATIVE_REVIEW_CLIENT_CHANGED`；旧 `AgentTaskRecord` 审片回执无法通过 `valid_call()`，不可复用；凡引用旧 `VLM_REVIEW` revision 的冻结 `PreProductionPlan` 在真实生产（`offline=False`）下明确阻塞，不静默替换，必须完成新身份真实正负校准、发布新 revision 并重新分析冻结制片计划后方可放行。
- **本机实机校准缺失前置项（只读核查，零访问日常数据目录）**：
  1. 受管隔离环境未安装且本机受管 `ComfyUI\models\` 中未发现受管目录包 `qwen3-vl-8b-fp8` 与 `qwen3-asr-0.6b`（`deployment.py::advisory_review_readiness` 要求位于 `<data_dir>\comfyops\isolated-packages\` 及 `setup\review-runtime`），隔离栈下报 `VLM_ROUTE_NOT_CONFIGURED` / `ASR_ROUTE_NOT_CONFIGURED`。
  2. 本机嵌入式 ComfyUI Python 为 `3.13.11`（含 `torch`/`transformers`/`accelerate`/`fastapi`/`uvicorn`），但缺少 `qwen_asr`、`nagisa`、`vllm`（`nagisa` 上游 wheel 存在 Python 3.13 ABI 缺口）。
  3. 因此，当前客户端身份 `7e103d3532a2...` 的真实 VLM/ASR 正负校准、新 revision 发布及制片计划重冻结在本轮如实记为**未校准 / 缺前置条件阻塞**，未做任何绕过。

### 7.2 七阶路由反例核查与最小收敛修订

沿 `media/continuity.py::same_scene_cut_source_intents` → `director/package.py::package_readiness` → `comfyops/production_series.py` → `services.py::build_reference_manifest` / `make_render_request` → 实际提交图 → `mark_stale_descendants` 逐段反例核查，仅修可复现偏差（7 个文件，0 个新增开关/状态/入口）：

1. **`backend/shine/media/continuity.py`**：
   - 归一化机位文本读取（大小写、空白、连字符/下划线、`None` 安全）；扩展 `is_reverse_scene_view` 覆盖 `reverse_angle` / `reverse_shot` / `reverse_ots` / `180-degree reverse` / `180°` / `counter-shot`；扩展 `_shot_scale`（去除括号缩写如 `Medium Close-Up (MCU)`、支持 `closeup` / `medium two-shot` / `wide establishing` 及 `shot_size` 缺失时从 `composition` 回推）与 `_camera_height`（归一化 `eye-level` / `low-angle` 并扫描 `angle` + `composition`）。
   - 新增 `_blocking_changed_from_anchor` 比较共有演员的 `zone` 与粗姿态桶（`seated` / `standing` / `kneeling` / `lying`）：同机位同演员但走位/姿态已变且未显式 `carry_prev_tail=True` 时走空景板，避免被早期定场静帧拉回旧姿态。
   - 收紧 `same_scene_cut_needs_scene_plate`：任意景别下的演员子集（`anchor_has_extra_performers`）均走空景板；机位角度与景别同时缺失而锚点存在结构化机位字段时保守走空景板；结合 R4 Phase B `B6` 实机证伪结果（`wide → medium close` 携带定场静帧仍在 `0.00s–2.50s` 锁死全景并于 `4.70s` 硬切），收紧所有跨景别切镜（含 `wide → medium close`）均走空景板，仅同轴同景别同演员保留定场静帧，兼容尾段保留无音频 2.0s 视频参考。
2. **`backend/shine/services.py`**：新增 `SceneAnglePlateError`（`SCENE_ANGLE_VIEW_MISSING` / `SCENE_ANGLE_VIEW_UNREADABLE`）。对带 4-view `scene_sheet` 的场景，在 `same_scene_cut` 或反打机位（`is_reverse_scene_view(camera)`）下，目标视角（如 `reverse`）缺失或磁盘文件不可读时具名阻断（`409`），**绝不回落至 `front`/`left`/`right` 或四宫格合图主素材**；保留传统非反打 `cut` 的既有回落语义及单图传统场景行为。
3. **`backend/shine/director/package.py`、`backend/shine/api_director.py`、`backend/shine/production/runner.py`**：为 `package_readiness` / `confirm_package` 增加可选 `asset_root` 透传，并在 `_compiled_shot_blockers` 中捕获 `SceneAnglePlateError` 转为具名阻塞项，使导演包预检与实际建单裁决严格一致。
4. **`backend/shine/comfyops/production_series.py`**：修复 `peek_series_resume_plan` 中解包 `_source_items()` 少一列（3 元组误解 4 元组）导致的 `ValueError` 崩溃。
5. **`backend/tests/test_same_scene_cut_v218.py`**：补全同轴静帧/兼容尾段正例、演员子集、同机位走位变化、180°/OTS/非常规拼写、机位缺失、跨景别 `wide → medium close`、`peek_series_resume_plan` 恢复路径，以及反打空景板缺失/不可读时 `package_readiness` 与 `make_render_request` 一致性测试。

### 7.3 R4 三阶段 RTX 5080 实机对照与技术审计

通过 `scripts/start_eval_instance.ps1 -Provider comfyui`（不传 `-Install`，复用既有 `.venv` 与 `node_modules`，0 次 `npm ci` / `uv sync`，绑定本轮 `<data>\runtime.env`）启动隔离栈（API `8153`、Web `5203`、受管 ComfyUI `8251`）。整备计划 `prepare-plan` 下载量 0 字节，执行后 `verdict=READY`、`services_verified=True`。全部 16 次实机提交均走 `Ref2VA`、`h3-ref2va-int8-convrot`、`pdd8`、`0.5x / 672×384 / 24 fps / 5.0s`、无二采/无 2X、`self_review_scope="basic"`、角色原图不裁剪、`non_diegetic_music=N/A`（director7）。

| 阶段 / 批次 | 场景与种子 | Series / Run ID | 耗时 / 峰值显存 | 技术结果 |
| --- | --- | --- | --- | --- |
| Phase A（单变量对照） | 雨夜书房，`seed=77` | Series `f3af9670-64c9-4ada-9468-ea80653de8e2` | 991.8s / `15,471 MiB` | **7/7 `PASSED`**，`COMPLETED / RELEASED` |
| Phase B（第二场景 4-view） | 香积寺外平原（真 4-view `scene_sheet`），`seed=77` | Series `84765570-0fe0-4b92-b327-2e1573312024` | 618.9s / `15,475 MiB` | **6/6 `PASSED`**，`COMPLETED / RELEASED` |
| Phase C（独立四阶闭环） | 雨夜书房（`manual4` 人工绑定 + 冻结原文），`seed=131..133` | Run `d57fe803-b1ee-4cae-a1c7-39949517d21d` | 297.3s / `15,705 MiB` | **3/3 `PASSED`**，`COMPLETED` |

16/16 支成片均通过 FFmpeg 全片解码（`672×384`、124 帧、约 5.166 秒、H.264 + AAC），磁盘成片 SHA-256 与台账 16/16 一致；剔除 ComfyUI `is_changed` 缓存字段后的 MP4 内嵌图与回执 canonical graph SHA-256 16/16 一致；13/13 个 director7 冻结 `2.18.0` 请求重放逐字节一致且 `acceptance_status="pending_review"`（艺术验收保留给用户）；3/3 个 `manual4` 冻结原文 SHA-256 一致；日志无 OOM / HostBuffer / `H3_REFERENCE_LIMIT`；全库 23/23 条 `resource_leases` 全部 `RELEASED`。详细回执见 `r4-technical-audit.json`。

#### Phase A：雨夜书房单变量控制对照（固定 ShotSpec、主素材哈希、`seed=77`、配方）

| 镜号 | 模式 / 参考槽 | 提交图 SHA-256 前缀 | 成片 SHA-256 前缀 | 对照要点 |
| --- | --- | --- | --- | --- |
| `A0_est_anchor` | `cut` / 双角色 + 正面空景 | `82edfc2c48b6` | `473e7e3a0b08` | 同轴定场源（提取 `scene_anchor` PNG `db2fdbe3f1b2`） |
| `A1_still_anchor` | `same_scene_cut` / + `<Picture 4>` 静帧 `db2fdbe3f1b2`（0 Video, 0 Guide） | `d819a62d179c` | `84c57399ec97` | 与 `A1_plate_control` 仅参考槽不同，其余完全固定 |
| `A1_plate_control` | `cut` / 仅双角色 + 正面空景 | `e58dc6d3dac2` | `59235235ceb3` | `A1_still_anchor` 的纯空景单变量对照 |
| `A2_rise_prev_tail_source` | `same_scene_cut` / + `<Picture 4>` `db2fdbe3f1b2` | `48e0d65ebf33` | `22a81d05ebf4` | 桌边起身持笔记本源镜（提取 2.0s 无音频尾段 `a7129c688846`） |
| `A3_compatible_tail` | `same_scene_cut` + `carry_prev_tail=True` / + `<Picture 4>` `db2fdbe3f1b2` + `<Video 1>` `a7129c688846`（0 Guide） | `2acecadd06ad` | `356eed6ba7f0` | 与 `A3_plate_control` 仅参考槽不同，其余完全固定 |
| `A3_plate_control` | `cut` / 仅双角色 + 正面空景 | `de730d3e33fa` | `076b2565c082` | `A3_compatible_tail` 的纯空景单变量对照 |
| `A4_S8_window_handoff` | `last_frame` / + `<Picture 4>` A3 尾帧 `b83183481f3d`（`MiniMaxH3AddGuide=1`） | `fb5df6d7ab50` | `418e19179508` | S7→S8 窗边交接风险镜验证 |

#### Phase B：第二场景（香积寺 4-view `scene_sheet`，`front=268c6ee35193`、`reverse=3b5625670775`，`seed=77`）

| 镜号 | 模式 / 实际挂载视角板与依赖 | 提交图 SHA-256 前缀 | 成片 SHA-256 前缀 | 路由验证 |
| --- | --- | --- | --- | --- |
| `B1_est_standoff` | `cut` / 双将 + `scene_angle:front` | `9492928aa88e` | `66bc6438a315` | 宽景定场源（衍生静帧 `7981403eae4f`） |
| `B2_S2_solo_mcu_dialogue` | `same_scene_cut` / 单将 + `scene_angle:front`（0 依赖） | `1b103976a111` | `850b138c5867` | 演员子集自动脱离静帧走空景板 |
| `B3_S3_ots_reverse_dialogue` | `same_scene_cut` / 双将 + `scene_angle:reverse`（0 依赖） | `07322cf9ebe5` | `a3cea46540d4` | 180° OTS 精确命中 `reverse` 视角板 |
| `B4_S5_reverse_cu` | `same_scene_cut` / 单将 + `scene_angle:reverse`（0 依赖） | `d737548acd4b` | `bba28fba46f1` | 反打特写精确命中 `reverse` 视角板 |
| `B5_S6_low_angle_ms` | `same_scene_cut` / 单将 + `scene_angle:front`（0 依赖） | `dc3e2fd58393` | `629c85174291` | 低机位中景走正面空景板 |
| `B6_coaxial_two_mcu_still` | `same_scene_cut` / 双将 + `front` + `<Picture 4>` `7981403eae4f`（收紧跨景别前拍摄） | `540026c6bd9e` | `71eebd340fcd` | 实机证伪 `wide → medium close` 带静帧仍全景吸附，据此收紧规则 |

#### Phase C：独立 `manual4` 实机闭环（雨夜书房，`seed=131..133`）

| 镜号 | 模式 / 实际加载槽（`LoadImage` / `VHS_LoadVideo` / `AddGuide`） | 提交图 SHA-256 前缀 | 成片 SHA-256 前缀 | 人工绑定与原文核对 |
| --- | --- | --- | --- | --- |
| `ep01-s01` | `cut` / 3 `LoadImage`, 0 Video, 0 Guide（`seed=131`） | `3b0a8ae83a44` | `c4428deb8312` | 冻结原文 SHA-256 精确一致 |
| `ep01-s02` | `same_scene_cut` / 4 `LoadImage`（含 `scene_anchor.png`）, 0 Video, 0 Guide（`seed=132`） | `015aa57ab401` | `2a8946f54125` | 冻结原文与锚点源精确一致 |
| `ep01-s03` | `same_scene_cut` + `carry_prev_tail` / 4 `LoadImage` + 1 `VHS_LoadVideo`（`prev_tail.mp4`）, 0 Guide（`seed=133`） | `96111dee6ec6` | `872d84362ff4` | 冻结原文、锚点与尾段源精确一致 |

### 7.4 逐帧视觉核验结论（按实机拼图如实记录）

拼图文件：`r4-phaseA-single-variable-control.jpg`、`r4-phaseA-continuity-edges.jpg`、`r4-phaseB-xiangji-4view.jpg`、`r4-phaseC-manual4-seed131.jpg`。

- **单变量正例证明（Phase A）**：
  - `A1_still_anchor` 较 `A1_plate_control` 明显更严格地锁定了 `A0` 的开镜机位、人物坐姿与书桌/绿灯/书架相对位置（`A1_plate_control` 在 `0.00s` 存在轻微姿态漂移）。
  - **`A3_compatible_tail` vs `A3_plate_control` 给出决定性单变量证据**：在完全相同的 `ShotSpec`、主素材与 `seed=77` 下，`A3_compatible_tail`（静帧 + 2.0s 无音频尾段）从 `0.00s` 无缝承接 `A2` 的站立持笔记本状态并走近雨窗；而纯空景对照 `A3_plate_control` 在 `0.00s` 直接退回双人坐姿，动作连续性断裂。
  - `A4_S8_window_handoff`：`0.00s` 接缝平滑，`2.50s` 左右人物可辨（女主暗剪影在左、男主受光在右），但 **`4.70s` 女主退入左侧木柱暗影中几乎难以辨认**（如实记为尾段光照/遮挡瑕疵，不宣称艺术通过）。
- **第二场景 4-view 与跨景别边界（Phase B）**：
  - `B1` 定场清晰；`B3`（180° OTS）从 `0.00s` 直接进入正确过肩反打机位；`B4`（反打特写）使用 `reverse` 板，`0.00s–0.62s` 偏紧（背侧后脑），`2.50s` 转头朝左可辨。
  - **`B6_coaxial_two_mcu_still` 证伪跨景别静帧保留**：该镜在收紧跨景别规则前拍摄，因携带 `B1` 宽景定场静帧，`0.00s–2.50s` 锁死在宽景构图，直到 `4.70s` 才突然跳切到中近景——据此已将 `same_scene_cut_needs_scene_plate` 收紧为所有跨景别变化均走空景板。
  - `B2` 与 `B5` 出现双人同框/背景古塔，复查原因在于测试脚本的 `XIANGJI_STYLE["shot_blocking"]` 文本中写入了双将对峙与古塔描述（复核归档原空景板实为平缓旷野与小亭，无古塔），属测试夹具 Style Bible 措辞引入的污染，不归因于路由；路由与视角板挂载经图审计确认无误。
- **独立四阶实机闭环（Phase C）**：`ep01-s01 → ep01-s02 → ep01-s03` 画面、布景与对白衔接顺畅无伪影；`ep01-s03` 在 `0.00s` 准确承接 `ep01-s02` 双手按笔记本前倾的尾态并自然起身持本。

### 7.5 Gate 1 终验、停栈与清理量化结果

| 检查项 | 最终源码结果 |
| --- | --- |
| 后端 8 分片全量 | **PASS**。清除 `SHINE_RUNTIME_ENV_PATH` 后运行 `run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8 -KeepRuns 2`：352 模块，**4,315 passed / 3 skipped / 0 failed / 0 errors**（共 4,318 项），8/8 退出码 0，0 条失败标记，耗时 792.9 秒；归档 `<测试根>\shards-20261203-145936-814\`，`bt-*` 已自动清理。 |
| 定向回归 | **PASS**。`test_same_scene_cut_v218.py`、`test_scene_sheet_and_angle_routing.py`、`manual4/test_isolation_static.py`、`test_workspace_hygiene.py` 合计 **30/30 passed**。 |
| 历史编译器回放 | **PASS**。对比 `5e5945d9` 25 个历史版本 × 5 组输入 = **125/125 逐字节一致**；`compiler.py` 与 `c1d571dd` 逐字节一致，13/13 份 R4 冻结 `2.18.0` 请求重放一致。 |
| Ruff 与 Git 格式 | **PASS**。`ruff check --no-cache backend/shine backend/tests` 与 `git diff --check` 均为 0 错误。 |
| Copilot 双契约 | **PASS**。隔离 `SHINE_DATA_DIR` 下两份生成器 `--check` 通过，`app=2.2.0 actions=40 knowledge=22 discovered=471`。 |
| Alembic 迁移 | **PASS**。隔离 SQLite 升至 `f180f0010010 (head)`。 |
| 前端检查 | **PASS**。`tsc --noEmit` 通过；`npm run build` 通过（1.78s）；`vitest run --no-file-parallelism` **104/104 文件 / 558/558 项通过**。 |
| 红线核查 | **PASS**。相对 `c1d571dd`：`client_review_identity._FILES` 27 个文件 0 改动，`literary/drama.py` 0 改动；仓库 `.env` SHA-256 保持 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`，`backend/uv.lock`（`395DB8197E9B...`）与 `frontend/package-lock.json`（`FF4DBD809D73...`）哈希未变。 |

- **停栈与释放**：通过 `POST /api/v1/setup/managed-processes/release` 释放受管后台，并执行 `scripts/stop_shine.py --data-dir <本轮 data>`（退出码 0）。端口 `8153 / 5203 / 8251 / 8790` 均无监听，23/23 条租约全部 `RELEASED`，RTX 5080 显存由 `15,705 MiB` 回落至 `2,257 MiB`。
- **清理量化**：先演练（`cleanup-dry-run.log`）后正式执行 `scripts/clean_test_workspace.py --work-root <测试根> --apply --prune-links`（`cleanup-apply.log`），清理 **`928.7 MiB`（错误 0 个）**，含本轮隔离 `data\`（`780.6 MiB`）与审计 basetemp（`148.1 MiB`）；复查待清 `0.0 MiB`（`cleanup-after.log`）。清理后 `<测试根>` 实占 **`1,248.4 MiB`（`1.219 GiB < 2 GiB`）**；R1（16 片 / 21.2 MiB）、R2（8 片 / 12.8 MiB）、R3（20 片 / 22.0 MiB）、R4（16 片 / 16.8 MiB）证据目录全部完好可读。
- **本地交付状态**：本轮完整 diff 归档为 `<测试根>\acceptance\20261203_h3_same_scene_cut_r4\evidence\same-scene-cut-r4.diff`；`main` HEAD 维持 `c1d571dd0de300fd470d7ee9544019a64efad046`，未做新 commit 或 push。Qwen 派生空景板继续保留为待确认备选。

### 7.6 R4b 香积寺洁净补拍（收紧 `wide → medium close` 路由 + 剔除 Style Bible 污染）

经用户确认，在 R4 最终源码（零新增代码改动）上独立起栈（API `8155`、Web `5205`、受管 ComfyUI `8253`，复用 `.venv` 与 `node_modules`，`prepare-plan` 下载量 0 字节，`verdict=READY`、`services_verified=True`），使用同一批归档香积寺主素材与 4-view `scene_sheet`（`front=268c6ee35193`、`reverse=3b5625670775`）、相同配方与 `seed=77`，完成 4 镜洁净复拍（Series `da58df12-9528-4a73-a29b-7c6e549423e0`，**4/4 `PASSED`**，`COMPLETED / RELEASED`，耗时 `660.0s`，峰值显存 `15,578 MiB`）。证据位于 `<测试根>\acceptance\20261203_h3_same_scene_cut_r4b\evidence\`。

- **夹具净化**：从 `XIANGJI_STYLE_CLEAN` 与 `x_env_clean` 剔除了 R4 夹具中写死的双人对峙全局走位和归档空景板中并不存在的“多层唐塔”描述，仅保留与原图一致的“干枯秋原 + 远景小亭 + 阴天天空”。
- **技术审计**：4/4 通过 FFmpeg 全片解码、磁盘/台账 SHA-256 核对、剔除 `is_changed` 后的 MP4 内嵌 canonical graph SHA-256 核对及 `2.18.0` 冻结请求逐字节重放；4/4 `acceptance_status="pending_review"`、`non_diegetic_music=N/A`；日志零 OOM/HostBuffer/`H3_REFERENCE_LIMIT`；7/7 条 `resource_leases` 全部 `RELEASED`。详见 `r4b-technical-audit.json`。

| 镜号 | 模式 / 实际挂载槽与依赖 | 提交图 SHA-256 前缀 | 成片 SHA-256 前缀 | 复拍结果（`0.00s–4.70s` 7 帧密采） |
| --- | --- | --- | --- | --- |
| `B1_est_standoff` | `cut` / 3 `LoadImage`（双将 + `front`），0 dep | `f69b2bb54777` | `2d0cf9839b60` | 干净双人对峙中全景，秋原 + 远景小亭，无唐塔、无跳切 |
| `B2_S2_solo_mcu_dialogue` | `same_scene_cut` / 2 `LoadImage`（李嗣业 + `front`），0 dep | `35f28288a630` | `b21c81a3cd8c` | **克隆第二将军与唐塔彻底消除**；`0.00s–4.70s` 严格单人 MCU，无锁死/跳切 |
| `B5_S6_low_angle_ms` | `same_scene_cut` / 2 `LoadImage`（李嗣业 + `front`），0 dep | `7d02f6342a0d` | `7d2bf0108e86` | **克隆第二将军与唐塔彻底消除**；`0.00s–4.70s` 严格单人低机位，无锁死/跳切 |
| `B6_coaxial_two_mcu_empty_plate` | `same_scene_cut`（`wide→MCU`） / 3 `LoadImage`（双将 + `front`，**0 `<Picture 4>` 静帧**），**0 dep** | `7b0bddf095d1` | `27a627b0da14` | **R4 的 `0.00s–2.50s` 全景锁死与 `4.70s` 突兀硬切彻底消除**；`0.00s–4.70s` 全程稳定双人 MCU |

- **逐帧视觉核验与尚存轻度瑕疵**（拼图 `r4b-xiangji-dense-7frames.jpg`、`r4-vs-r4b-B2-B5-B6-compare.jpg`）：
  - 四镜全程未见越轴、景别锁死、构图冻结或中途/末尾跳切。
  - 如实记录剩余轻度画面瑕疵（艺术验收保留给用户）：右侧铁盔将军在 `B1` 与 `B6` 间存在轻度头盔几何漂移；`B6` 右侧盔顶上缘留白偏紧；`B5` 景别略松（接近膝上中全景）；`B1/B2/B6` 正面视角透视较接近且主体肢体动作克制。
- **R4b 停栈与清理**：经 `/api/v1/setup/managed-processes/release` 与 `scripts/stop_shine.py` 停栈后，端口 `8155/5205/8253/8790` 无监听，显存回落至 `1,368 MiB`（0%）。清理演练后正式执行，移除 R4b 隔离 `data\` 共 **`473.9 MiB`（0 错误）**，复查待清 `0.0 MiB`；`<测试根>` 总实占 **`1,253.1 MiB`（`1.224 GiB < 2 GiB`）**，R1/R2/R3/R4/R4b 五轮证据目录均完整保留。仓库 `.env` 与双锁文件 SHA-256 保持不变。
