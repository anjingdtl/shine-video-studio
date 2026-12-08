# 验收报告：四阶流水线 H3 原生视频参考能力贯通与用户操作收束工程

- **验收日期**：2026-12-08
- **依据方案**：`docs/plan_20261208_manual4_h3_video_reference.md`（远端分支 `docs/manual4-h3-video-reference-20261208` @ `17c6eb19adc6efd4a77aadec7555e06eca1a48f2`）
- **开发基线**：`main` @ `8b22c8af3baf23c2d86dadef155210a8605952a9`
- **本机硬件与运行环境**：
  - GPU：NVIDIA GeForce RTX 5080（`16303 MiB` VRAM，Driver `621.40`，PyTorch `2.10.0+cu130`）
  - ComfyUI 受管核心：MiniMax-H3 原生节点 `MiniMaxH3ReferenceToVideo` / `MiniMaxH3ImageToVideo` + `ComfyUI-VideoHelperSuite` (`VHS_LoadVideo` / `VHS_LoadAudioUpload`) + `ComfyUI-MiniMax-H3-PDD-Acc` (`pdd8`) + `ComfyUI-SolAttn_triton`
  - H3 模型变体：`h3-ref2va-int8-convrot`（MiniMax-H3 INT8 + Qwen3-VL-32B + MiniMaxH3AudioVAE + MiniMaxH3VideoVAE）
  - 媒体工具：`FFmpeg / FFprobe 8.1-full_build`
- **验收总结论**：**PASS（M1/M2/M3 全部合拢、后端 8/8 分片全绿、前端 114/114 全绿、生产构建与契约校验通过、E01–E12 实机 RTX 5080 Web UI 全矩阵穿测 10/10 真机出片全部 PASSED）**

---

## 1. 实际修改范围、复用核查与架构守卫

### 1.1 修改文件清单（复用 vs 最小增量）

| 文件（相对仓根） | 改动内容 | 复用 / 增量性质 |
|---|---|---|
| `backend/shine/comfy/graph_compiler.py` | 共享 `compile_ref2va_workflow` 新增 `video_soundtracks: Sequence[int] = ()` 仅在用户显式保留原声时连接 `ref_video_audios.ref_video_audio_N = [node_id, 2]` 并纳入 `recipe_sha256`；依据 RTX 5080 E07 真机证据将图片硬门槛调整为 `image_count < 1 and video_count < 1`，0 图时不挂载 `LoadImage` 与 `image` transfer | 复用唯一图编译器，最小增量 |
| `backend/shine/foundation/h3.py` | `H3ReferenceInput` 新增 `soundtrack: bool = False`；`compile_h3_ref2va_graph` / `compile_h3_graph` / `ComfyH3Executor` 透传 `video_soundtracks`、将保留原声计入音频时长上限与 LowVRAM 估算；同步视频-only 错误说明 | 复用唯一 H3 执行底座，最小增量 |
| `backend/shine/foundation/materials.py` | `register_uploaded_media_to_library` 支持 `derived_from_version_id` / `derivation`，派生视频继承源素材权利（不扩权）并保留溯源 | 复用公共素材中心，最小增量 |
| `backend/shine/manual4/contracts/video_reference.py` | **新增（28 行）**：单一只读事实函数 `video_reference_soundtrack_enabled` / `video_reference_has_audio` | 最小单一事实工具 |
| `backend/shine/manual4/materials/video_clip.py` | **新增（258 行）**：参数数组 FFmpeg 不可变裁片/静音/保留原声派生与输出时长/音轨实测核验（不拼 shell） | 复用本机 FFmpeg，无动态裁切引擎 |
| `backend/shine/manual4/materials/service.py` | 上传视频前探测并拒绝无画面轨（`M4_VIDEO_STREAM_MISSING`），记录 `has_audio`；新增 `derive_m4_video_clip`（无音轨整段零拷贝复用、相同参数幂等复用）与 `adopt_m4_job_output_as_reference`（严禁 mock/未通过/SHA 不一致）；`put_shot_bindings` 支持乐观并发 `expected_manifest_sha256` 并计入 `same_scene_cut` 连续性虚拟槽位；跨项目采用库视频自动探测保留 `has_audio` | 复用 `M4AssetVersion` / `M4ShotAssetBinding` / 公共库，无新表 |
| `backend/shine/manual4/api/materials_routes.py` | 增设 `POST /api/v1/manual4/projects/{project_id}/assets/{asset_id}/derive-video`；`put_shot_bindings` 接收 `expected_manifest_sha256` | 最小路由增量 |
| `backend/shine/manual4/api/production_routes.py` | 增设 `POST /api/v1/manual4/projects/{project_id}/jobs/{job_id}/adopt-as-video-reference` | 最小路由增量 |
| `backend/shine/manual4/prompts/service.py` | `order_m4_shot_bindings` 保护视频参考按绑定 `ordinal` 稳定排序；`label_ordered_m4_bindings` 与原生 `MiniMaxH3ReferenceToVideo` 对齐（保留原声视频获 `<Audio j>` 并顺延独立音频）；新增 `shot_continuity_virtual_slot_counts`；`freeze_prompt` 收敛至唯一裁决口 `evaluate_shot_ref2va_bindings` | 复用唯一 manifest 与冻结链 |
| `backend/shine/manual4/status/readiness.py` | 唯一裁决口 `evaluate_shot_ref2va_bindings` 接入 `validate_reference_media_durations`（含保留原声时长）、连续性虚拟槽位 `virtual_slots` 上限检查、并在 E07 真机证据支持下放行 0 图 + 1..3 视频（仍严禁纯音频/无参考） | 唯一裁决口收敛 |
| `backend/shine/manual4/production/service.py` | 暴露 `reference_manifest_sha256` 与 `slot_limits`；`_build_snapshot_payload` 传递 `video_soundtracks` 至共享编译器 | 复用既有快照与模式解析 |
| `backend/shine/manual4/storyboard/service.py` | 只读扫描已确认分镜中已写的 `<Video N>` 返回 `video_reference_hints`，不改写原文、不自动造素材 | 复用 `LABEL_PATTERN` |
| `backend/shine/manual4/comfy/h3_adapter.py`、`backend/shine/manual4/h3/spec_review.py`、`backend/shine/manual4/worker.py` | 透传 `video_soundtracks` 与 `soundtrack`；对齐评审识别保留原声 `<Audio j>` | 复用既有 Worker 与适配器 |
| `backend/shine/support/generated/copilot_contracts.json`、`backend/shine/support/knowledge_manifest.json` | 由官方生成器重新生成（纳入 2 个新增四阶路由，`discovered=480`） | 生成器产物（`--check` 通过） |
| `frontend/src/manual4/api/client.ts` | 同步类型（`M4VideoReferenceHint`、`slot_limits`、`soundtrack`/`audio_label`/`video_clip`）与 `deriveM4VideoClip`、`adoptM4JobOutputAsReference`、`expectedManifestSha256` | 最小客户端同步 |
| `frontend/src/manual4/pages/VideoClipDialog.tsx` | **新增（188 行）**：裁剪片段弹窗（含 `mm:ss.sss` 展示、起止秒、恢复整段、默认静音与显式保留原声勾选、阶段③自定义按钮文案） | 置于 `manual4/pages/` 严守隔离 |
| `frontend/src/manual4/pages/StoryboardStagePage.tsx` | 展示只读 `<Video N>` 待绑定提示条 | 只读感知 |
| `frontend/src/manual4/pages/MaterialsStagePage.tsx` | 常驻「视频 (n)」筛选与「视频参考」面板（0 素材亦可见）、文件名/分辨率/时长/原声/来源展示、上传/素材中心选用/裁剪/采用/绑定，消除未晋升视频重复展示 | 复用公共 `AssetCenterPicker` |
| `frontend/src/manual4/pages/ScheduleProduceStagePage.tsx` | 显式「视频参考 n/3（含连续性尾段）」分组、上传/选库/复用已生成镜头（过滤 mock）、阶段③裁剪一步晋升并替换绑定、上移/下移重排、视频替换文案改为「替换视频」、连续性虚拟槽位只读 | 复用唯一 `putM4ShotBindings` |
| `frontend/src/shared/AssetCenterPicker.tsx` | `AssetPickDisplay` 增加可选 `mediaKind?: 'image' \| 'video' \| 'audio'`，视频项渲染 `<video>` 预览 | 共享中性组件，零影响七阶 |
| `backend/tests/manual4/test_p7_video_reference.py`、`backend/tests/test_v3_p2_optional_multimodal.py`、`frontend/src/test/manual4VideoReference.test.tsx` | 新增 31 项后端专项与 3 组前端组件测试，更新多模态边界用例匹配已核验纯视频能力 | 专项回归覆盖 |
| `README.md` | 补充四阶视频参考、裁片静音及纯视频能力说明 | 文档同步 |

### 1.2 三原则与七阶零侵入核查

- **一套事实**：全程复用 `M4AssetVersion`、`M4ShotAssetBinding`、`M4ManualPromptRevision` 与公共素材中心 `LibraryVersion`；派生片段为不可变素材版本，未新增平行表或前端 localStorage 真相。
- **一个裁决**：`evaluate_shot_ref2va_bindings` 为唯一镜头参考裁决口，`MaterialsStagePage`、`readiness.py`、`prompts/service.py::freeze_prompt`、`validate_frozen_prompt_for_shot` 全部复用同一函数（并移除了 `freeze_prompt` 原有重复 `use_as == "image"` 检查）；模式路由仍唯一归属 `shine/h3/mode_policy.py`。
- **一个执行者**：共享 `compile_ref2va_workflow` + `ComfyH3Executor` + `worker-m4` 单一执行链，复用既有 ComfyUI 实例、全局 `ResourceScheduler` 显卡租约与 `VHS_LoadVideo` / `MiniMaxH3ReferenceToVideo` 原生节点；无新增基础配置门禁或额外权重下载。
- **七阶隔离核查**：未修改任何七阶页面、路由、模型或业务绑定；`backend/tests/manual4/test_isolation_static.py` 3/3 静态隔离检查全部通过（`VideoClipDialog.tsx` 置于 `frontend/src/manual4/pages/`，不触发 `../components` 隔离红线）。

---

## 2. 自动化测试、全量 8 分片回归与构建结果

| 检验项 | 执行命令 | 实测结果 |
|---|---|---|
| M1/M2 后端专项（9 模块） | `pytest backend/tests/manual4/test_p7_video_reference.py test_p3_materials.py test_p2_public_asset_center.py test_p6_ux_fixes_round.py test_p1_prompt_to_storyboard.py test_p4_bulk_prompt_import.py test_p4_prompt_preview.py test_p4_defects_and_readiness.py test_p6_prompt_material_alignment.py` | **85/85 PASS**（含 `test_p7_video_reference.py` 31/31 PASS） |
| M3 后端专项（10 模块） | `pytest test_p3_unified_h3.py test_p4_production.py test_p5_delivery.py test_h3_m3_manual4_and_ui_alignment.py test_reference_slots.py test_reference_slot_pruning.py test_isolation_static.py test_graph_compiler.py test_fl2va_f1_mode_policy_and_compiler.py test_v3_p2_optional_multimodal.py` | **141/141 PASS** |
| **后端全量 8 分片回归** | `CODEBUDDY_SAFE_DELETE_ENABLED=0 pwsh -NoProfile -File .\run_backend_shards.ps1 -WorkRoot F:\ShineTest -Shards 8 -KeepRuns 3` | **8/8 分片全绿（exit 0，376 测试文件，0 失败 / 0 错误，墙钟 966.5s）**<br>归档日志：`F:\ShineTest\shards-20261208-203430-441\chunk-{0..7}.log` |
| **前端全量单元测试** | `cd frontend; npx vitest run --no-file-parallelism` | **114/114 测试文件，605/605 用例全绿（170.00s）** |
| **前端类型检查与生产构建** | `cd frontend; npx tsc --noEmit && npm run build` | **0 错误，`vite build` 1.81s 成功** |
| **全仓 Ruff 静态检查** | `backend\.venv\Scripts\python.exe -m ruff check backend/shine backend/tests` | **All checks passed** |
| **Copilot 契约与知识清单校验** | `generate_shine_copilot_contracts.py --check` & `generate_copilot_knowledge.py --check`（隔离 `SHINE_DATA_DIR`） | **双项 exit 0（`app=2.2.0 actions=40 knowledge=22 discovered=480`）** |

> 8 分片明细（`F:\ShineTest\shards-20261208-203430-441`）：
> `chunk-0` exit 0 (551.8s, 47 files) · `chunk-1` exit 0 (874.5s, 47 files) · `chunk-2` exit 0 (892.0s, 47 files) · `chunk-3` exit 0 (966.0s, 47 files) · `chunk-4` exit 0 (680.7s, 47 files) · `chunk-5` exit 0 (886.2s, 47 files) · `chunk-6` exit 0 (881.4s, 48 files) · `chunk-7` exit 0 (621.1s, 47 files)。注：合拢后修改 `prompts/service.py::freeze_prompt` 收敛重复检查后，已额外复跑受影响的 4 个四阶模块（`test_p7_video_reference`、`test_p4_defects_and_readiness`、`test_p4_production`、`test_p6_prompt_material_alignment`）与 Ruff 全绿。

---

## 3. 真实 H3 视频条件节点与装配证据

### 3.1 本地 ComfyUI 原生节点核验（一手源码 + 实机 `object_info`）

已核查受管 ComfyUI 核心 `comfy_extras/nodes_minimax_h3.py` 及实机采集的 `F:\ShineTest\acceptance\20261208-m4-video-ref\evidence\live_object_info.json`：

- `MiniMaxH3ReferenceToVideo`（节点 `31`）原生声明 4 组 `optional=True` 的 `COMFY_AUTOGROW_V3` 输入：
  - `ref_images.ref_image_0..8`（`min=0, max=9`）
  - `ref_videos.ref_video_0..2`（`min=0, max=3`）
  - `ref_video_audios.ref_video_audio_0..2`（`min=0, max=3`，按同编号与 `ref_video_N` 配对；接入时在 `minimax_ref_items` 中自动在 `<Video k>` 前插入 `<Audio j>` 并经 `audio_vae` 编码）
  - `ref_audios.ref_audio_0..2`（`min=0, max=3`）
- `VHS_LoadVideo`（节点 `26`/`27`/`28`，`force_rate=24.0`）输出索引 `0` 为 `IMAGE` 帧序列、索引 `2` 为 `AUDIO`。
- **静音隔离**：默认上传/库采用/静音裁剪/复用成片视频不连接 `ref_video_audios.*`；仅用户显式勾选「保留原声」派生的视频才连接 `ref_video_audios.ref_video_audio_N = [node_id, 2]`。
- **0 图 + 1 视频原生能力（E07）**：先通过独立探针 `prompt_id=2ce037a8-bb08-43d2-807b-d0b721993670`（图 `evidence/e07_submitted_graph.json` 中完全移除节点 `40` `LoadImage` 与 `ref_images.*`，仅连节点 `26` `VHS_LoadVideo` → `31.inputs.ref_videos.ref_video_0`）在 RTX 5080 实拍通过（`128.4 s` 执行，`1,414,265 B`，`672×384 @ 24fps`，全帧解码退出码 `0`，亮度 `YAVG≈100`）；放行后又经四阶正常链路（Project B `ep01-s07`）端到端实拍通过（`127 s`，`1,149,951 B`）。

---

## 4. 端到端真机穿测矩阵（E01–E12，RTX 5080 16GB + 隔离栈 Web UI）

所有真机穿测均在独立隔离栈（`http://127.0.0.1:5181` / API `8011`，数据目录 `F:\ShineTest\acceptance\20261208-m4-video-ref\data`，0 下载绑定本机 ComfyUI 达 `READY`）执行，固定基础规格：`h3-ref2va-int8-convrot`、`pdd8`、`0.5× (672×384)`、`5.0 s`。证据统一留存于本机 `F:\ShineTest\acceptance\20261208-m4-video-ref\evidence\`（不提交大视频进仓库）。

| ID | 验收项 | 结论 | 一手真机证据（Prompt ID / Graph SHA / 输出产物 / 耗时） |
|---|---|---|---|
| **E01** | 新建四阶，①直导含 `<Video 1>`、②零视频继续、③直接上传绑定并真实出片 | **PASS** | 浏览器实操建 `E01-视频参考实拍`（`a9815221`）；①只读提示 `ep01-s01 → <Video 1>`；②可见 `视频参考（0 条）` 且不传视频继续；③上传 `ref_camera_pan.mp4` 绑定 `<Video 1>`、冻结并真机生成：`run=c5435f3b`，`prompt=9236aab8-8767-4bfb-929e-eb3611e0ce56`，`graph_sha=d31dc061...`，**`141 s`**，峰值显存 **`15357 MiB`**，输出 `e01_output.mp4`（`489,847 B`，`672×384 @ 24fps`，`5.165 s`，SHA `7c8e3c30...`） |
| **E02** | ②上传带原声视频、裁片（1–4s）默认静音、③图+音+静音视频混合真实出片 | **PASS** | 浏览器实操上传 `ref_motion_with_audio.mp4`（`6.00s`，`原声：有`），裁取 `1–4s` 静音版（`09b7ba42`，SHA `1ece0173...`），`ffprobe` 实证 **`muted_has_audio_stream=false`**、源视频仍为 `6.00s 原声：有`；Project B `ep01-s03` 绑定 `<Subject 1> + <Video 1> + <Audio 1>` 真机出片：`prompt=a015e03d...`，`graph_sha=13a31009...`，**`111 s`**，`696,416 B`（`project_b_ep01-s03.mp4`） |
| **E03** | 同镜 2 段视频参考 & 3 段视频参考真实出片 | **PASS** | 2 段（`ep01-s04`）：`prompt=f75679b3...`，`graph_sha=28ea7103...`，**`143 s`**，`301,745 B`（`project_b_ep01-s04.mp4`）；<br>3 段（`ep01-s05`，4s+3s+3s=10s）：`prompt=dedc318c...`，`graph_sha=94958ce6...`，**`204 s`**，峰值显存 **`15451 MiB`**，`712,228 B`（`project_b_ep01-s05.mp4`） |
| **E04** | ③重排/替换/移除、跨镜隔离与冻结失效重冻 | **PASS** | 浏览器实操冻结 `ep01-s01` 与 `ep01-s04`，点击 `上移 ep01-s04 <Video 2>` 后 `<Video 1>/<Video 2>` 互换、`ep01-s04` 变为 `待冻结（M4_REFERENCE_MANIFEST_CHANGED）`，`ep01-s01` 保持 `H3 已冻结`；截图 `e04_ui_stage3_after_reorder.png`；重冻后 `ep01-s04` 真机生成通过 |
| **E05** | 用户视频 + `same_scene_cut`（锚点静帧 + 上镜尾段）容量核对与真实出片 | **PASS** | `ep01-s06` 启用 `same_scene_cut (anchor=s01, carry_prev_tail=True)`：尝试绑 3 段用户视频被拒 **`422 M4_REF2VA_SLOT_LIMIT_EXCEEDED`（含同场景连续性虚拟槽位 4/3）**；绑 2 段用户视频映射 `<Video 1>/<Video 2>` + 虚拟 `<Picture 2>` + 虚拟 `<Video 3>(prev_tail)` 无碰撞；真机出片 `run=e7dda66c`，`prompt=b4f1be6d...`，`graph_sha=c0beba72...`，**`224 s`**，`494,162 B`（`project_b_ep01-s06.mp4`） |
| **E06** | `Auto` + 视频 vs 显式 `FL2VA` 冲突处理 | **PASS** | `ep01-s02`（含视频）在 `Auto` 下稳定路由 `Ref2VA`；显式切换 `FL2VA` 后服务端明确告警 `将忽略已绑定的人物主体参考、视频参考` 并在缺首尾帧时拦截 `422 FL2VA_FRAME_SLOT_MISSING`，绝不静默丢弃视频（证据 `project_b_setup_and_checks.json`） |
| **E07** | 0 图 + 1 视频原生能力真机核验与四阶端到端出片 | **PASS** | 探针 `prompt=2ce037a8...`（无 `LoadImage`/`ref_images`，`128.4 s`，`1,414,265 B`）+ 四阶端到端 `ep01-s07`（仅绑 `<Video 1>`，`ref2va_ready=true`，`prompt=defa4fdd...`，`graph_sha=f8904841...`，**`127 s`**，`1,149,951 B`，`YAVG=72.64`，`project_b_ep01-s07.mp4`）；纯音频/无参考仍被 `PROJECT_REQUIRES_REF2VA` 拦截 |
| **E08** | 复用已通过历史单镜作为视频参考 + 跨项目素材中心采用并真实出片 | **PASS** | 浏览器实操在 Project A 阶段③「复用已生成镜头」采用 `ep01-s01` 真实成片为 `<Video 2>` 并真机出片（`run=bb3e4a43`，`prompt=1e3ae05b...`，**`178 s`**，`549,071 B`，原 E01 成片 SHA `7c8e3c30...` 逐字节完好）；在 Project B 阶段②打开「从素材中心选用视频」见 `<video>` 预览（`videoCount=5, imgCount=0`）跨项目采用 Project A 的 `ref_camera_pan` 并用于 `ep01-s04/s05/s06/s07` 真机出片 |
| **E09** | 无视频四阶项目与七阶回归兼容、无新增整备阻滞 | **PASS** | 隔离栈 0 下载绑定即达 `READY`；Project B `ep01-s01`（纯图 0 视频）真机出片 `157 s` PASSED；全量 8 分片覆盖七阶全套离线 E2E/导演包/路由测试全部 0 失败 |
| **E10** | 坏文件/越界裁片/超限槽位/Mock 复用拦截与零 GPU 租约泄漏 | **PASS** | 实测实时接口：纯音轨 `.mp4` → `422 M4_VIDEO_STREAM_MISSING`；越界裁片 `0–25s` → `422 M4_VIDEO_CLIP_RANGE_INVALID`；4 段视频 → `422 M4_REF2VA_SLOT_LIMIT_EXCEEDED`；Mock/未通过/SHA 篡改复用单测全覆盖；全部结束后 `resource_leases` 活跃租约为 `0`、`managed-processes` 为空 |
| **E11** | 固定参数 A（纯图）/ B（同图 + 静音裁剪视频）实拍对照 | **PASS** | `ep01-s01`（A）与 `ep01-s02`（B）固定相同 `seed=77`、`672×384`、`5.0s`、`pdd8` 与同张 `<Subject 1>` 参考图，唯一新增变量为 `<Video 1>`（1–4s 静音裁剪视频）：<br>• **图差异**：A `graph_sha=8e9de72a...`（无节点 26），B `graph_sha=7a7d7d5b...`（接入节点 `26 VHS_LoadVideo → 31.ref_videos.ref_video_0`）<br>• **耗时/体积**：A `157 s / 715,396 B`，B `158 s / 387,416 B`<br>• **实测运动与音频指标**：A `mean_ydif=2.343, max_ydif=3.426, audio=-91.0 dB`；B `mean_ydif=2.323, max_ydif=11.546`（峰值帧间运动位移为 A 的 **3.37×**），`audio=-91.0 dB`（静音视频零音频污染）<br>• **并排视觉抽帧对照图**：`evidence/e11_ab_contact_sheet.png`（上排 A / 下排 B，分别取第 12/60/108 帧供人工目检） |
| **E12** | 显式「保留原声」视频参考 + 独立音频参考原生节点核验与真实出片 | **PASS** | `ep01-s08` 绑定保留原声派生版（`5e82250a`，`ffprobe` 实证 `h264 + aac`）与独立音频 `ref_voice.wav`；服务端确定性分配 `<Video 1>` + `<Audio 1>`（视频原声）与 `<Audio 2>`（独立音频），编译图连接 `ref_video_audios.ref_video_audio_0 = ["26", 2]` 且 `ref_audios.ref_audio_0 = ["23", 0]`；真机出片 `prompt=965cf526...`，`graph_sha=0eddef0a...`，**`110 s`**，`131,305 B`（`project_b_ep01-s08.mp4`）；默认静音视频（`ep01-s02/s03`）绝不自动添加 `<Audio>` 标签 |

- **阶段④最终成片交付验证**：对 Project B（8/8 镜 PASSED）执行 `POST /episodes/{id}/deliveries/assemble`，产出 `delivery_id=65422423-d782-4fa3-92db-a422ceed13f4`（`DELIVERED`，`41.354 s` = 8 镜 × 5.165 s，`4,103,696 B`，`672×384 @ 24fps`，SHA-256 `028873cd...`），确认参考视频未被混入最终成片。

---

## 5. 遗留问题与已知限制（如实标注）

1. **视觉艺术表现由人工判断**：H3 对视频参考为整帧多模态条件消费，无法硬隔离“仅动作”或“仅运镜”；A/B 对照已留存 `project_b_ep01-s01.mp4`、`project_b_ep01-s02.mp4` 及 `e11_ab_contact_sheet.png` 供人工主观评审，不承诺确定性艺术指标。
2. **显存与三视频耗时**：在 RTX 5080 16GB 上，0.5× (`672×384`, 5s, `pdd8`) 下 3 段视频参考峰值显存约 `15.45 GiB`、耗时约 `204 s`；高分辨率（1.0×）或多段长视频参考会显著增加显存压力并自动触发共享 LowVRAM 策略，如遇 OOM 将经既有通道报错且释放租约。
3. **跨项目采用已有视频的权限边界**：派生视频严格继承源素材权利且不扩权；撤销公共库授权后对应镜头会被既有门禁拦截。

---

## 6. 竣工清理与日常工作台交还核验

- **隔离栈收尾**：`scripts/stop_shine.py --data-dir F:\ShineTest\acceptance\20261208-m4-video-ref\data` 退出码 `0`，端口 `8011/5181/8791` 全部释放，`resource_leases` 活跃租约为 `0`。
- **测试根清理**：移除本轮可丢弃隔离数据目录与临时探针后，执行 `scripts/clean_test_workspace.py --work-root F:\ShineTest --apply --prune-links`，安全清理历史 basetemp `419.5 MiB`（错误 0 个）；本轮留存证据仅 **`12.39 MiB`**（`F:\ShineTest\acceptance\20261208-m4-video-ref\evidence\`）+ **`0.03 MiB`**（`F:\ShineTest\shards-20261208-203430-441\`）。（注：`F:\ShineTest` 总占用为 `12,313.69 MiB`，超出 2 GiB 部分均为本轮开工前已存在的历史归档/保留备份目录，依规未改动删除。）
- **日常入口与配置交还**：
  - 仓库根 `.env` SHA-256 核对：`931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`（与开工快照逐字节一致，未改动）。
  - 日常库 `D:\Shine\data\shine.db` 只读核对完好（`15` 个日常作品原样保留，未写入任何测试数据）。

---

## 7. 四阶视频参考用户简明操作说明

1. **① 人工分镜书**：可在提示词中直接书写 `<Video 1>` / `<Video 2>` / `<Video 3>`；确认后顶部只读提示哪些镜头引用了视频标签，原文不被改写，不强制立刻上传视频。
2. **② 素材准备**：页面内置常驻「**视频参考**」面板（零素材时也可见）。支持「**上传视频参考**」或「**从素材中心选用视频**」；点击「**裁剪片段**」可设置起止秒（同步显示 `mm:ss.sss`、支持「恢复整段」），默认静音（物理去除音轨），仅勾选「**保留原声**」时才把原声作为 `<Audio j>` 送入 H3。点「**确认采用**」后即可绑定到镜头。
3. **③ 排片生产（主入口）**：每镜参考区常驻「**视频参考 n/3**」分组，可直接「**上传视频参考**」、「**从素材中心选视频**」或「**复用已生成镜头**」（仅允许已通过质检的真实成片）。已绑视频支持预览、用途标注、**「裁剪/静音」一键生成并应用到本镜**、**「替换视频」**、**「上移/下移」重排**与移除；变更标签后按提示重新冻结即可开拍。
4. **纯视频参考支持状态**：本机 `MiniMaxH3ReferenceToVideo` 原生路径已真机验证支持 **0 图 + 1–3 段视频** 直接生产（无需占位图）；仅绑定音频或无任何参考仍被拦截。
