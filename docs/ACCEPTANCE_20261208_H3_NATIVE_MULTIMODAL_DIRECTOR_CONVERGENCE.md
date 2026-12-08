# Shine H3 原生多模态能力释放与导演控制收束 V1.0 验收报告

日期：2026-12-08（Asia/Shanghai）。

**最终结论：**
- **工程验收：`ENGINEERING PASS`**（基于本地 `main` 基线 `b3f1d103b5e6831ba8fd3fc1915625b73f261595` + 本轮未提交工作区，33 文件集合摘要 `6b0ea297cd6232e44003908b917d1d0848580b1242863005178727d05ef7a741`）。已完成在途 B3 对账、LoRA 并发首次发现缺陷修复、剩余 `seed1234` 真机补充实验、最终后端 8 分片（**4654 PASS、3 SKIP、0 FAIL**）、前端全量（**112 文件、595 PASS**、`tsc`/`build` 通过）、静态/契约/迁移复验、资源释放、竣工清理与日常入口实启交还。
- **艺术验收：`ARTISTIC PARTIAL / pending_review`**。已验证 **39 个真实 H3 镜头产物 + 2 个双线装配成片**（另 1 条用户中止的 `B3_B_s77` 已按原对账链显式结清为 `FAILED`，未盲重投）。新版 VLM/ASR 真实校准 **NOT_RUN / 未校准**，当前 **无人类盲评**，听审/语种/口型/完整动态滑步与闪烁未覆盖；现有证据不足以升级编译器默认版本，**默认继续 `shine-h3-compiler/2.23.0`**，`2.24.0` 仅保留为候选。

> 说明：中止接手前的停止状态见 [中止交接](HANDOFF_20261208_H3_NATIVE_MULTIMODAL_STOPPED.md)。本轮按要求保留全部未提交修改及用户既有未跟踪文件（`.tmp-facts/`、`docs/HANDOFF_20261205_STORYBOARD_BLOCKED.md`），**未 commit、未 push、未建 PR、未建 worktree、未合并方案分支**。

---

## 1. 基线、源码身份与证据边界

- 本地 `main` 基线：`b3f1d103b5e6831ba8fd3fc1915625b73f261595`（与 `origin/main` 一致）。
- 原方案只读自 `origin/docs/h3-native-multimodal-director-convergence-20261208:docs/plan_20261208_h3_native_multimodal_director_convergence_v1.md`，未 checkout / merge 该分支。
- 隔离验收数据目录、SQLite、配方与进程均位于 `<测试根>/acceptance/20261208-h3-native-multimodal/`（实际路径遵循 `AGENTS.local.md`），未向日常作品写入测试数据，未复制模型权重与依赖。
- 仓库 `.env` 原字节全程未改，开工/中止/收尾多次复核 SHA-256 均为 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`；私有备份 `daily-env-original.private` 不打印、不入库。
- 下文证据文件名均相对于 `<测试根>/acceptance/20261208-h3-native-multimodal/evidence/`（不提交二进制/视频/日志到源码仓）。
- 源码身份演进（逐文件 SHA 可追溯）：
  - 主矩阵与双线集成渲染时（31 文件）：`source-inventory.json`，集合摘要 `8638e49346d73ba948a0bc98c1480345110e19a612601f64c6ba0b73b1c971db`。
  - 中止交接时（+LoRA 并发红测，32 文件）：`handoff-source-inventory.json`，集合摘要 `a66b2de0758925d846c5b97d92ce097045a369d43177d02468564b7b6e325dd5`。
  - 最终收束态（+`loras.py` 并发修复与行长整理，33 文件）：`final-source-inventory.json`，集合摘要 `6b0ea297cd6232e44003908b917d1d0848580b1242863005178727d05ef7a741`。

---

## 2. M0 差异表

| 目标 | 开工已有能力 | 查实缺口与本轮处理 |
|---|---|---|
| 两视图身份 | 脸与无头全身独立生成、合成单 master、`layout_regions` | 保留原实现、单资产单槽；不要求重做旧定妆照 |
| 最小有效参考集 | `shot.bindings`、`build_reference_manifest`、道具/场景角度装配 | 自动补角色及模式输入仍读全量 `characters`；改为共享结构化可见性纯投影，保留人工显式绑定 |
| 导演表达 | `H3PromptCompiler`、`2.23.0` 默认、31 个历史版本 | 新增候选 `2.24.0` 去重复合同、局部机位优先、局部 cast、近景保留世界尺度；31 个历史版本逐字节不变 |
| 视频参考 | 素材中心上传/QC/晋升/分配、`VIDEO` 与 VHS 图槽 | 原 UI 开放视频预览及用途；四阶共享库导入补齐默认用途，绑定用途优先 |
| 声音参考 | 音色准备、`AUDIO`、按 speaker 绑定 | 最终视频/音频时长三处实现收束为 `foundation/h3_references.py` 共享纯合同；不改变音色源准备范围 |
| 模式与权重 | 唯一 `mode_policy`、逐镜策略投影、双线冻结 | 原裁决与执行链复用，无新增路由/执行者 |
| Motion LoRA / 高清 | 原预设、标准二采 / LMS / RelayVSR | 原能力不重建；基准关闭可选后处理，标准二采单项对照另跑；修复既有 `sync_discovered_loras` 并发首次发现 `UNIQUE(sha256)` 竞态 |
| 实际执行 | Foundation、graph compiler、提交/ACK、租约、双线 Worker、后期装配 | 真实实验全走原产品 API → 原 Worker → 受管 H3；本机脚本仅准备、观察与取证 |

---

## 3. 三原则核验与接手修复

### 3.1 一套事实
- `asset_identity.py::shot_visible_characters` 是既有 `ShotSpec` 的纯读投影，仅读取 blocking、internal cuts、timeline subjects 与 character tokens，不从 prose、世界层角色或 tags 猜入画；缺可见性数据时回退已声明 cast，显式空画面不召回角色。
- 人工显式参考意图存原 `ShotSpec` JSON 可选字段 `explicit_reference_asset_ids`（空值省略、零表列迁移）；初始绑定保持 revision 1，旧客户端缺新字段时保留原意图。
- 视频用途复用绑定 `role / role_label`、资产默认复用 `provenance`（绑定优先）；四阶旧快照缺 `duration` 时仅对已核验 SHA 的媒体取证，不回写历史快照，保留既有 3 秒 fallback。

### 3.2 一个裁决
- 模式仍由 `h3/mode_policy.py` 唯一裁决，双权重与策略投影仍由 `strategy.py::project_strategy_for_shot_mode` 完成，最终视频/音频时长合同统一调用 `foundation/h3_references.py`（每段 2–15 秒、同类累计 ≤15 秒，未知/非有限时长如实拒绝、不自动截断）。
- 候选 `2.24.0` 仅在新版本内精简重复全局合同与泛表演句，不设字符/句子数门禁、不发明 H3 语法；视频用途文案为软条件，不冒称硬注意力 mask。

### 3.3 一个执行者
- 图编译、意图落盘、ACK、对账、全局 GPU 租约与双线 Worker 全部复用原执行者；四阶导入/保存/冻结不自动改写人工正文。
- **接手第一优先级 — 在途 B3 seed77 对账（无盲重投）**：
  - 身份：`run_id=19ec69a7-25dc-491b-96fd-040689a6cd2c`、`job_id=5bf61676-11ba-4d2a-9850-eb604db3a7ae`、`attempt_id=215833d2-b603-4f10-ad6b-d605674080a0`、`provider prompt_id=78aa984f-81d8-4a86-ae1f-e4ca873b6833`、`prompt_graph_sha256=bf466ad954b5376bbb08019468bf33504dc6ed59a40d1a8409597a80aa0fd652`。
  - 只读取证：`graphs/live-queue/78aa984f-81d8-4a86-ae1f-e4ca873b6833.json` 证实已送达且 `noise_seed=77`；`comfy-m4.log` 证实 PDD 8 步采样在 `7/8 [01:14<00:09]` 因用户中止而中断，`SaveVideo` 未执行；`comfy-runtime/output/shine/` 停在 `ref2va-dynamic_00027_.mp4`（已核验 SHA 属 `B2_B_s77`），磁盘无 B3 产物。
  - 经原 `manual4/worker.py::reconcile_stalled_m4_runs` 将其转为 `NEEDS_REVIEW`（`M4_WORKER_CRASHED_IN_FLIGHT`），随后经隔离 API 原对账入口 `POST /api/v1/manual4/projects/bdaac503-59ae-4375-a71a-9ba36292b1b5/jobs/5bf61676-11ba-4d2a-9850-eb604db3a7ae/reconcile` 以 `decision="mark_failed"` 显式结清：保留原 `attempt #1`（`NEEDS_REVIEW`、`prompt_id=78aa984f...`、`submit_ack_at`），未删除提交身份、未写 `NOT_SENT_PROVEN`、未盲重投。完整回执见 `b3-reconcile-audit.json`。
- **接手第二优先级 — LoRA 并发首次发现缺陷修复**：
  - 原唯一登记入口 `backend/shine/comfyops/loras.py::sync_discovered_loras`（及 `_sync_image_package_loras`）存在先查后 `INSERT` 的 TOCTOU 竞态，导致并发 `GET /api/v1/loras?base_model=h3` 触发 `UNIQUE constraint failed: style_lora_assets.sha256`。
  - 改为在原写入口通过 SQLite `INSERT ... ON CONFLICT DO NOTHING` 实现幂等登记，再按 `sha256` / `id` 读回同一权威行，保持调用方事务、不覆盖已有元数据、不新增锁服务/第二台账/门禁。
  - 验证：新增并发反例 `test_simultaneous_first_discovery_reuses_one_content_identity` 转绿（`lora-discovery-race-green.log`）；全部 5 个 LoRA 专项模块 31 项通过；隔离 API 4 路并发 `GET /api/v1/loras?base_model=h3` 全部返回 `200`（记录于 `b3-reconcile-audit.json`）。

---

## 4. 改动文件清单（33 源码/测试文件）

| 范围 | 文件 |
|---|---|
| 可见性与装配 | `backend/shine/asset_identity.py`、`services.py`、`api_film.py`、`materialprep/service.py`、`schemas.py` |
| 提示词与导演投影 | `backend/shine/h3/compiler.py`、`agents/crew_prompts.py`、`director/prompt_revisions.py` |
| 共享底座 | `backend/shine/foundation/h3_references.py`（新增）、`foundation/h3.py`、`foundation/materials.py` |
| LoRA 幂等登记 | `backend/shine/comfyops/loras.py` |
| 素材与四阶 | `backend/shine/api_asset_center.py`、`asset_center/service.py`、`manual4/materials/service.py`、`manual4/prompts/service.py`、`manual4/worker.py` |
| 原前端页面 | `frontend/src/asset-center/AssetsWorkspace.tsx`、`api.ts`、`assets.css`、`components/ShotPanel.tsx`、`manual4/api/client.ts`、`manual4/pages/ScheduleProduceStagePage.tsx` |
| 生成产物 | `backend/shine/support/generated/copilot_contracts.json`、`knowledge_manifest.json`（仅刷新 API schema digest；40 actions / 22 knowledge / 478 discovered 不变） |
| 测试 | 新增 `backend/tests/test_h3_native_multimodal_m1.py`、`test_h3_native_multimodal_m2.py`；扩展 `test_crew_prompt_contract.py`、`test_director_convergence_m2_constraints_and_compiler.py`、`test_fl2va_f1_mode_policy_and_compiler.py`、`test_physical_continuity_m3_reference_and_compiler.py`、`test_style_lora_assembly.py`、`frontend/src/test/assetsWorkspace.test.tsx` |

无依赖变更、无锁文件变更、无 Alembic migration 新增。

---

## 5. 阶段专项与最终全量回归

| 检查 | 实际结果 | 证据 |
|---|---|---|
| M0+M1 专项 | 后端 13 模块 183 PASS；前端 2 模块 3 PASS | 阶段专项日志（basetemp 已清理） |
| M2 专项 | 后端 19 模块 154 PASS；前端 4 模块 34 PASS；`tsc` PASS | 同上 |
| M3 合拢专项 | 初 88 PASS；显式参考 70 PASS；收束 189 PASS；媒体/审片 44 PASS；四阶用途 42 PASS；初始 revision 修复 122 PASS | 同上 |
| LoRA 并发修复专项 | 并发反例 1 PASS；5 个 LoRA 模块 31 PASS；Ruff 0 错误 | `lora-discovery-race-green.log` |
| **最终后端 8 分片** | **8/8 exit 0；4654 PASS、3 SKIP、0 FAIL、0 ERROR**（4657 项 / 374 模块，墙钟 806.9 秒） | `backend-final-v2.log`、`backend-final-summary-v2.json`；`<测试根>/shards-20261208-085621-156/chunk-*.log` |
| **最终前端全量** | **112 文件、595 PASS**（169.25 秒）；`tsc --noEmit` exit 0；`npm run build` exit 0 | `frontend-final-vitest-v2.log`、`frontend-final-tsc-v2.log`、`frontend-final-build-v2.log`、`frontend-exits-v2.json` |
| **静态 / 契约 / 迁移** | `ruff check backend/shine backend/tests` 通过；两个 Copilot `--check` 通过（`app=2.2.0 actions=40 knowledge=22 discovered=478`）；隔离 Alembic `upgrade head` / `current` 为 `f180f0010010 (head)`；`git diff --check` 通过；规则 pin 三 SHA 通过；341 份历史 `CompiledPrompt`（31 版本 × 11 样例）逐字节重放通过 | `ruff-final-v2.log`、`copilot-contracts-final-v2.log`、`copilot-knowledge-final-v2.log`、`alembic-current-final-v2.log`、`rulebook-pin.json`、`historical-compiled-baseline.json` |

3 项 SKIP 复核原因（`skip-reasons.log`，不将 SKIP 改称 PASS）：未设 `SHINE_REAL_COMFY_PROBE=1`；既有分集顺序 fixture 不足 3 场；Windows symlink 缺权限 `WinError 1314`。

---

## 6. 官方资料与历史兼容

- 已通过真实 Chrome 取得[官方手册第四章 1.1–1.5](https://vrfi1sk8a0.feishu.cn/wiki/FIWjwgL33ipnkekzk30crmKUnIh)（`official-manual-chapter4-1.2-ax.txt`、`official-manual-chapter4-1.3-ax.txt`、`official-manual-chapter4.png`）。开源规则 `h3-prompt-writing@d21241f0a4b3` pin 保持；网页平台素材标记不替代开源 `<Picture>`/`<Subject>` 语法。
- **本地 1440p 执行支持未验证**，未修改默认分辨率或下载新权重。
- 31 个历史编译器版本逐字节重放通过（集合摘要 `a3ce83723a98c66ed4d2543c69a1bc7f68a701601e79ddc366370517e88668df`），**默认保持 `shine-h3-compiler/2.23.0`**，旧 JSON、旧五视图、现行两视图、旧快照与零 LoRA 链路均兼容。

---

## 7. 真机实验协议与全量工程回执

- 硬件与权重：RTX 5080 16GB（非 4070 / 5090 验收），规范安装既有 INT8 Ref2VA / FL2VA、Qwen3VL32B AWQ 与原 video/audio VAE；主 Ref2VA 权重 SHA `9255f52b6677845ad238f20dfaafa94727053694127ab7f255c048f0f9365779`；零下载、无 mock 视频。
- 执行路径：全部经原产品 API → 原 Worker → 受管 H3（四阶 8198、七阶 8298），全局资源租约串行互斥。A/B 参数统一为 PDD8、672×384、24 FPS、Motion LoRA=none、二采/超分关闭（C2 单项开启标准二采），单镜 Run `ordinal=0` 保证真实 `seed` 为 77 / 1234。
- 输入局限：未读取用户日常失败冻结请求，采用合法自制替代 fixture（**不等于复现用户历史失败镜**）；`B1R1/B2/B3` 的补充参考视频来自本轮 `seed77` 自制基线输出，存在来源依赖，非真人运动素材验证。

### 7.1 真机产物总览（39 个已验证镜头产物 + 2 个双线装配成片；+ 1 条对账结清的中止任务）

| 批次 | 计划 / 完成 | 图 SHA 匹配 | 冻结正文命中 | 输出 SHA & 解码 exit 0 | 备注 |
|---|---|---|---|---|---|
| 主 A/B 矩阵（A1/A2/A3/B1/B4D/B4N） | 24 / 24 PASSED | 24 / 24 | 24 / 24 | 24 / 24 | 每组 2 seed（77/1234）× A/B；峰值总显存 15327–15514 MiB |
| C2 标准二采单项对照（A3_B） | 2 / 2 PASSED | 2 / 2 | 2 / 2 | 2 / 2 | 实际图含 `RefineHandoff`，输出仍 672×384；墙钟 97.2–97.3s |
| 匹配参考补充（B1R1/B2/B3） | 6 / **5 PASSED + 1 FAILED（对账中止）** | 5 / 5（均来自 live-queue） | 5 / 5 | 5 / 5 | `B1R1` 2/2、`B2` 2/2、`B3` 1/2（`B3_B_s77` 用户中止已对账 `mark_failed`，未重投）；墙钟 100.8–154.0s |
| 四阶混合路由交付（Ref2VA/I2VA/FL2VA） | 3 / 3 PASSED + 1 成片 | 3 / 3 | 3 / 3 | 3 / 3 + 成片 decode 0 | project `2ef4d06c`、run `75575ab5`、delivery `8a29773e`（13.396s，SHA `d26a36942df2b1926522128ae5b25d3560d50982a10936370b916a4f6b14579b`） |
| 七阶混合路由交付（Ref2VA×3/I2VA×1/FL2VA×1） | 5 / 5 PASSED + 1 成片 | 5 / 5 | 5 / 5 | 5 / 5 + 成片 decode 0 | project `2dba816e`、package `51a485e3`、run `2cf19d36`、series `c49b92ad`、delivery `58bcdbf1`（28.688s，SHA `39a07bd809cfb8f4a3dade48a977f635f275a83ee95c4fa389449b1deff0eda8`）；真实 LLM 自动拆镜未跑 |

### 7.2 补充实验 `B1R1 / B2 / B3` 逐条回执（`followup-results.json` & `ab-numeric-summary.json`）

| Key | Seed | 状态 | provider `prompt_id` | 实测时长 | 墙钟(s) | 峰值显存(MiB) | 图/正文/输出/解码 | 输出 SHA（前 12 位） |
|---|---|---|---|---|---|---|---|---|
| `B1R1_B_s77` | 77 | PASSED | `a332d0bb-a004-4211-b711-06ca80c6a5b7` | 4.46s | 112.27 | 15548 | True / True / True / 0 | `ffd1f628974e` |
| `B1R1_B_s1234` | 1234 | PASSED | `714f241f-e94b-46a4-9d23-9db4f305a802` | 4.46s | 100.75 | 15485 | True / True / True / 0 | `2d7eef93c35e` |
| `B2_B_s77` | 77 | PASSED | `dba8ca63-eed4-4764-b3d0-c34f37fa08f2` | 6.58s | 153.91 | 15448 | True / True / True / 0 | `17cb62cbea17` |
| `B2_B_s1234` | 1234 | PASSED | `65f75d23-b9c5-4d0d-ad3b-dd89e102ce0b` | 6.58s | 154.00 | 15453 | True / True / True / 0 | `8d6615c39e3c` |
| `B3_B_s77` | 77 | FAILED（对账结清） | `78aa984f-81d8-4a86-ae1f-e4ca873b6833` | — | — | — | 7/8 步中止无产物；未重投 | — |
| `B3_B_s1234` | 1234 | PASSED | `a3d27704-8afa-43d5-a358-cb37ec2453b4` | 6.58s | 139.03 | 15460 | True / True / True / 0 | `5874200c5e6b` |

- 浏览器实测：已核对四阶视频用途与 3 秒参考片播放、两线成片播放器可用（`ui-m4-delivery*`、`ui-seven-delivery*`、`ui-seven-library-ax.txt`），七阶成片库保持“待审”未点击艺术验收通过；Chrome 扩展因缺 `file://` URL 权限未完成真实文件选择器上传步骤，原 API 上传/QC/晋升/分配已实测通过。

---

## 8. 艺术验收与诚实边界（`PARTIAL / pending_review`）

### 8.1 已观察到的艺术结论与明确退化（开发抽样观察，非人类盲评）

- **B1 原骑兵视频参考（非匹配动作片）**：两 seed（77 / 1234）加视频版均复制源片中的头盔骑手与第二前景持剑人物，无视频版保持单一骑手与坐骑——**2/2 明确退化**，完整保留。
- **B4N 空镜强制 Ref2VA**：`seed77` 的 2.23 与 2.24 两版均在原本无人的石厅中生成额外人群，`seed1234` 两版保持空场——确认 **2/4 空镜人群乱入**（原参考图复核无人）。混合路由中的 I2VA / FL2VA 空镜抽样保持无人并完成首帧/首尾过渡，但 seed（78/79）、模型与描述不同，仅记为技术验证，不作严格 A/B 改善。
- **B1R1 匹配骑兵视频（复用 `B1_A_s77` 自制输出）**：两 seed（77 / 1234）均保持无头盔目标骑手与深棕马，未出现原头盔/前景人物泄漏；`B1R1_s77` 与 `B1_A_s77` 基本持平；`B1R1_B_s1234` 切换为纯侧跟拍并消除了 `B1_A_s1234` 在 `2.23–4.36s` 的底边裁蹄问题，但 `3.34–4.36s` 马前腿折叠偏紧，且源视频依赖自制 baseline、静态抽样无法判断步态自然度，不能泛化。
- **B2（动作参考）与 B3（运镜参考）匹配视频（复用 `A2_A_s77` 自制输出）**：
  - `B2_s77` 与 `A2_B_s77` 整体持平，共享源片的“书房→雨夜现代街景→双开门古建庭院”空间跳变。
  - `B2_B_s1234` 与 `B3_B_s1234` 虽为**两次独立 H3 推理**（不同 `prompt_id`、`graph_sha256`、`output_sha256`），但在全部 5 个抽样时间点上高度复刻了 `A2_A_s77` 源视频的布局、转身相位以及“书房→雨夜街景→古建庭院”空间跳变；相对 `A2_B_s1234` 单一自洽的封闭书房构成**明显空间一致性退化**，且仅在提示词中切换“动作参考”与“运镜参考”软文案未呈现可辨解耦。这直接印证：**本地 H3 的视频参考是强整帧布局条件，不是独立动作/运镜注意力 mask。**
- **A1 / A2 / A3 / C2**：A1/A2/A3 抽样主体身份基本稳定；A2 多帧不见完整脚部，全身构图未稳定满足；A1 无可辨识的两公里远岸尺度关系；A3 两侧均未见画外角色成为额外前景主体，最小参考集的稳定艺术增益尚不足证实；C2 标准二采两 seed 抽样无足以开启默认的视觉收益。

### 8.2 未验证项清单（严禁填 0 冒充无发生）

| 项目 | 当前状态 | 说明 |
|---|---|---|
| 脚底/马蹄滑步、无马骑乘、瞬间身份突变、短暂闪烁/纹理蠕动 | **未完整验证** | 仅做了 5 帧静态联系表抽样，未覆盖连续动态全片审片 |
| 空间尺度（如两公里远距） | **未证实** | A1 抽样未呈现可验证的远岸关系 |
| 中文对白准确性、旁白/外语乱入、声音身份、口型同步 | **未验证** | B4D/B4N 均未做人工听审或 ASR 核对，发生次数保持“未验证” |
| 新版 VLM / ASR 真实正负校准 | **NOT_RUN / 未校准** | 本轮修改了 `quality/client_identity.py` 钉住集合中的 `schemas.py`，且本机审片运行时未就绪；旧校准不可复用 |
| 人类盲评 | **NOT_RUN / pending_review** | `blind-review.html` 已重建（19 组对照、随机左右、六维 0–4 分表留空），当前无人类评分 |
| 高清与扩展路径（LMS、RelayVSR、本地 1440p、音色克隆、双人对白、七阶真实 LLM 自动拆镜） | **NOT_RUN / 未验证** | 未在本次实验运行；硬件覆盖仅 RTX 5080 16GB，不代表 4070 / 5090 验收 |

### 8.3 默认采用与回滚策略
- **默认继续 `shine-h3-compiler/2.23.0`**；`2.24.0` 仅作候选保留，不凭单测或抽样升级默认。
- 最小有效参考集投影、视频参考用途装配、时长共享纯合同、四阶用途透传与 LoRA 并发幂等修复为独立工程收敛，保持生效且向后兼容。
- 回滚仅用普通 `git revert`，不 `reset`/`clean`/`force push`，不删除历史媒体与用户资产。

---

## 9. 资源释放、竣工清理与日常交还回执

1. **隔离栈释放**：已调用 `scripts/stop_shine.py --data-dir <ROUND>/data`（exit 0），停止全部隔离 API/Web/Supervisor 与双线 Worker；端口 `8158 / 5188 / 8798 / 8198 / 8298` 均无监听；隔离库 `resource_leases` 活动/待对账租约为 **0**；RTX 5080 空闲 14541 MiB、利用率 0%（`final-stop-stack.log`）。
2. **竣工清理（`scripts/clean_test_workspace.py --work-root <测试根>`）**：
   - 先演练（`cleanup-dry-run.log`）后执行 `--apply --prune-links`（`cleanup-apply.log`），逐条一致：**共删除 2363.8 MiB，错误 0 个**（含本轮隔离 `data/` 1246.1 MiB 与 `manual/20261208-h3-native-*` 四个 basetemp 目录 1117.7 MiB）。
   - 完整保留本轮 `evidence/`（102.3 MiB）、所有历史轮次 `evidence/`、`backup-v2-p0-20261120`（30.9 MiB）及 `真机整备 20261118`（1.6 MiB）。
   - 清理后复测（`cleanup-post-check.log`）：可删 0.0 MiB，测试根总真实占盘 **2169.2 MiB（2.12 GiB）**。超出 2.0 GiB 预算的 0.12 GiB 来自 **40+ 轮历史累计保留的 `evidence/` 目录及既有保护目录**（前几大项：`acceptance/20261203_moss_krea2/evidence` 178.7 MiB、`relayvsr-core-20261122` 164.9 MiB、`acceptance/20261205-h3-lms/evidence` 150.7 MiB、`acceptance/20261128-immersion-foley/evidence` 117.0 MiB、`acceptance/20261129-world-camera-v1/evidence` 103.2 MiB、本轮 `evidence` 102.3 MiB、`acceptance/20261128-cinematic-camera-scene-sheet/evidence` 90.2 MiB、`acceptance/20261206-director-convergence/evidence` 84.9 MiB、`backup-v2-p0-20261120` 30.9 MiB），未经用户裁定不得删除。
3. **日常配置与入口复验（`daily-handback-verify.json`）**：
   - 仓库 `.env` SHA-256 前后一致：`931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`。
   - 通过原入口 `scripts/start_shine.ps1`（默认日常配置，未传 `-DataDir`）实启日常栈：解析到 `<日常数据目录>` / `<日常数据目录>/shine.db`，API `127.0.0.1:8000/health` 返回 200、Web `127.0.0.1:5173/` 返回 200、Supervisor `8790` 监听、`Code identity: git:b3f1d103+改动`；只读核对日常库保留 **15 个七阶作品 + 8 个四阶作品**（示例 ID：`9e9ec049...`、`7419a3c9...`、`85aa6133...`），无活动 GPU 租约。
   - 复验后按 `scripts/stop_shine.py --data-dir <日常数据目录>` 安全停机（exit 0），全部日常与隔离端口均无监听。
4. **Git 边界**：当前仍在 `main`（`b3f1d103b5e6831ba8fd3fc1915625b73f261595`），保留全部未提交修改与用户原有未跟踪文件，**未 commit、未 push、未建 PR**。
