# H3 LMS Sharpness LoRA 接入建设与验收报告（2026-12-05）

2026-12-05 至 2026-12-06 在本机主仓 `main` 原地建设与验收。基线提交 `5780d1fe1595b3a8079b97606b1a47324a0b0b52` 加未提交工作树（Codex 因额度不足中断后由后续 agent 接手收尾）。
建设方案：[SHINE_H3_LMS_SHARPNESS_INTEGRATION_PLAN_20261205.md](SHINE_H3_LMS_SHARPNESS_INTEGRATION_PLAN_20261205.md)（分支 `docs/h3-lms-sharpness-integration-20261205`，提交 `8d50033da981489d80d695d6265fe2c484a4830c`）。

> **验收总结论（如实区分技术闭环与画面效果）**
> - **建设与整备**：**通过**。LMS 作为可选实验性二次精修配方接入两条生产线，默认关闭；基础配置一键整备把 `h3_lms` 能力带到 `READY`，权重 SHA-256 与钉住的上游值一致。
> - **生产链路（RTX 5080 真机）**：**通过**。七阶段真实派发 `COMPLETED`、1/1 镜 `PASSED`、该集已装配交付；四阶 `cut → last_frame → same_scene_cut` 三镜全部 `PASSED` 并装配交付。两线的实际提交图都含 LMS 分支（强度 0.8），冻结图哈希与 Worker 重编译结果一致。
> - **界面设置贯通**：**通过**。基础配置能力卡、导演模式三选一与强度滑块、四阶选择器与「预览提交快照」在真实浏览器中逐项核对；关闭、标准二采、LMS 三种模式发出不同的请求体并得到不同的不可变快照。
> - **全量回归**：**通过**。最终代码上后端 8 分片全部干净（4531 通过 / 3 跳过 / 0 失败），前端 107 个文件 579 个用例通过，类型检查与构建通过。第一次全量回归暴露的 3 个守护失败（都是接入代码绕过了既有边界）已修复后重跑。
> - **清理与交还**：**通过**。隔离栈与其数据目录已清，测试根从 8.64 GiB 降到 2.19 GiB；日常栈经原入口启动并核对，12 部作品与数据目录同开工基线一致。安装包链本轮未做（见第 7 节）。
> - **画面效果与默认强度**：A/B 对比已按用户裁定终止，本报告不自行对画质优劣下结论。**用户裁定（2026-12-06）**：「LMS 画面效果是否可接受，默认强度按0.8配置。」据此默认强度由 1.0 改为 0.8，全链路只有一处定义（第 11 节）。用户原话没有单独的观感描述，画面效果一项按用户裁定收口，本报告不补写画质结论。
> - **许可**：LMS 权重的许可条款已于 2026-12-06 按上游原文核实并登记（第 11 节、[上游审计](upstream-audit.md)）。作者没有为这个文件单独授牌，它沿用作者声明的基座《MiniMax H3 社区许可协议》的条款；用途登记为 `research`。权重只经既有下载器按需获取，不随安装包分发。
> - **日常环境（2026-12-06 补记）**：按用户裁定「登记到实际项目环境、别重新下载整备」，经原入口启动日常栈，用产品自己的一键准备把 `h3_lms` 从 `MISSING` 带到 `READY`：两个权重按本地已有字节核验登记，**没有下载**（第 11 节）。

---

## 1. 需求与用户裁定

- **原始任务**：接手 Codex 未完成的「LMS Sharpness LoRA 接入建设及真机 AB 测试」，按方案 M1 → M2 → M3 → M4 建设；不得回退现有代码、不得覆盖其他未提交的开发成果；坚持三原则；复用 `GenerationStrategy` / `SecondPassSpec` / 动态编译器 / H3 公共执行器 / 统一调度器；锁定上游并校验 SHA-256，不猜测节点合同；LMS 默认关闭，不启用时不得新增任何整备或生产阻塞；未完成真实下载或真实推理的项目不得标记通过，不得虚构画质和性能数据；暂不 push、不建 PR。
- **用户裁定（2026-12-05，中途）**：「终止实际出片 A/B 比对。在确保项目能正常整备 LMS、生产链路可用、UI 界面可设置的全流程贯通后，即可开始跑全量回归后收工。」
  - 据此：A/B 对比立即终止，正在渲染的一组按中断如实记录；后续只验证整备、生产链路与界面贯通；全量回归在收尾时执行一次。
- **用户裁定（2026-12-06）**：「完成后 commit 和 git push 主分支」。据此在验收、清理与交还完成后提交本轮改动并普通推送 `main`。
- **用户裁定（2026-12-06，验收后）**，原话四条：
  1. 「LMS 画面效果是否可接受，默认强度按0.8配置。」
  2. 「LMS 权重的许可条款登记到我的实际项目环境，别让我再重新下载整备。」
  3. 「报告第 6 节的四项既有问题你单独给我一份提示词，我让下一个agent去收尾。」
  4. 「你自己先commit一次」

  据此有了第 11 节的落实：默认强度改为 0.8、许可按上游原文核实并登记到日常环境、四项既有问题另交下一轮（提示词入库）、只提交不推送。
- **用户裁定（2026-12-06，再次）**：「提示词全部合并到一起，别拆开。然后再commit和gitpush主分支」。据此把提交后新发现的启动器问题（第 6 节第 5 项）并入同一份提示词，再次提交并普通推送 `main`。

## 2. 实现摘要

### 2.1 策略合同与编译（Codex，M1–M2）

- `backend/shine/strategy.py`：`SecondPassConfig` 新增 `lms_strength`（`0 < x ≤ 1`；LMS 启用而未指定时取 `comfy/graph_compiler.py::LMS_DEFAULT_STRENGTH`——接入时为 `1.0`，2026-12-06 按用户裁定改为 `0.8`，见第 11 节；强制 `latent_scale = 1.0`）；`GenerationStrategy`、`strategy_options()`、`strategy_blockers()` 沿用为唯一合同与唯一裁决，`second_pass.recipe_options` 是界面读取的唯一投影。默认策略 `second_pass.enabled = False`，默认模型变体未变。
- `backend/shine/comfy/graph_compiler.py`：新增配方 `h3-lms-sharpness-v1`（标准配方保持 `h3-tail-refine-v1`），编译器标签 `shine.graph_compiler.v4-lms`。`SecondPassSpec.canonical_dict()` 把目录身份（权重名与 SHA-256、上游工作流与指南哈希、固定 caption、采样参数）纳入冻结合同。
- LMS 分支（节点 70–86）：`VRAM_Debug`（卸载首采模型并取首采帧）→ `GetImageSize` → `EmptyMiniMaxH3LatentAV` → `CLIPTextEncode`（固定 caption）→ `MiniMaxH3AddGuide(frame_idx=0, image=首采帧)` → `MiniMaxH3SigmaShift(12, 3)` → `ModelAttentionBackend("comfy kitchen attention")` → `MiniMaxLowVRAMAttention(head_chunks=4)` → Turbo LoRA（强度 1.0）→ LMS LoRA（强度 = `lms_strength`）→ `BasicScheduler(simple, 8 步, denoise 1.0)` → `CFGGuider(正=负=引导, cfg=1)` → `SamplerCustomAdvanced(共用本次冻结噪声)` → `VAEDecode` → `CreateVideo(音轨取首采音频)` → `SaveVideo`。一遍采样的全部节点与无二次精修的图逐节点一致。

### 2.2 上游锁定与目录清单（Codex，M1）

| 项 | 值 |
|---|---|
| 作者仓库 | `Alissonerdx/Minimax-H3-ComfyUI@6121334513f6d8d406f2d36118a3845d602c13e2` |
| LMS 权重 | `loras/MiniMax-H3/minimax_h3_lms_v1.0_r64.safetensors`，`1,239,664,536` 字节，SHA-256 `16f3195bc6bffa431c0598dc2031e520ba058b4fcbc9f104db9e3fdfdeacf60c`（safetensors 头 65,424 字节、516 个张量、rank 64） |
| Turbo 加速权重 | `Comfy-Org/MiniMax-H3@e5eb578a89295337b8ff433a035929ce0279e0b6`，SHA-256 `5b9ab5ade15d0775676d01a907268a69a1468dc6033b3b0d3ded5502f3ebb84c` |
| 上游工作流 / 指南 | SHA-256 `071454f9…c575` / `d3f165b8…1bdb` |
| 固定 caption | `Enhance this video with sharp, crisp details while preserving a natural photorealistic appearance.` |
| 目录清单 | `config/deployment/h3-lms-sharpness-windows-x64.json`（`catalog_id: shine-h3-lms-sharpness-windows-x64`，`catalog_version: 1.0`） |
| 许可 | LMS 组件接入时登记为占位的 `UNVERIFIED_ASSET_TERMS`；2026-12-06 按上游原文核实后改为 `mixed-asset-licenses+minimax-h3-community-license-agreement`，`usage: research`（第 11 节）；Turbo 组件 `minimax-h3-community-license-agreement` |

### 2.3 整备、两线与界面（Codex，M3–M4）

- 整备：`comfyops/{capability,mode_capabilities,resource_discovery,resource_resolver,setup_preparation,setup_reconcile,setup_summary}.py` 与 `api_setup.py`、`foundation/environment.py` 增加 `h3_lms` 能力。只做文件核验、实例绑定与节点存在核对即达 `READY`，不生成验证小样；未勾选时不产生扫描、探测或网络请求。
- 七阶段：生产链路零改动。`director/package.py`、`production/runner.py`、`comfyops/production_series.py` 与 `worker.py` 均未修改，经既有合同自动获得 LMS：导演包由同一合同冻结图，派发与提交沿用同一链。
- 四阶：`manual4/{api/production_routes,production/service,delivery/service,worker}.py` 改用共享的 `SecondPassConfig`，执行快照写入 `second_pass_contract`。
- 前端：新增共享组件 `frontend/src/shared/SecondPassSelector.tsx`（关闭 / 标准二采 / LMS 细节精修三选一，LMS 时显示强度滑块），挂载于导演包页、视频生产页与四阶排片页；基础配置增加 LMS 可选能力行与能力卡。
- Copilot：`copilot/declarations.py` 的 `setup_repair` 描述补充 LMS，契约与知识索引为生成器产物。

### 2.4 接手后的修复（本轮新增，无产品逻辑改动）

| 改动 | 原因 |
|---|---|
| `backend/shine/copilot/declarations.py`：`contract_revision` 6 → 7，`setup_repair` 描述补充「H3 LMS 细节精修（实验性，可选）」 | `PrepareRequest.capabilities` 新增 `h3_lms` 改变了合同摘要，未升版时所有 Copilot 动作返回 `423 CONTRACT_STALE` |
| `backend/shine/support/generated/copilot_contracts.json`、`knowledge_manifest.json` | 用生成器在隔离数据目录下重新生成（`--allow-breaking`，仅新增枚举值），换行符归一为仓库约定的 LF |
| `frontend/src/test/manual4MaterialImport.test.tsx`、`manual4UxFixesRound.test.tsx` | 原断言针对旧的「二次精修」复选框与旧文案；迁移到新的下拉选择器，断言意图不变 |
| `backend/shine/foundation/h3.py`、`backend/shine/manual4/{api/production_routes,delivery/service,production/service,worker}.py` | 首次全量回归暴露：四个四阶模块直接导入 `shine.strategy`，违反四阶静态隔离守护（四阶只能导入自身包与平台底座门面）。改为由门面 `foundation/h3.py` 再导出 `SecondPassConfig` 与两个配方常量，四阶模块从门面导入；合同仍只有一份，隔离守护的规则未改 |
| `backend/shine/comfyops/setup_reconcile.py`、`frontend/src/auditEventCodes.json` | 首次全量回归暴露：权重落位的审计事件码被写成 f-string 拼接，静态扫描只见碎片，前端码表对不上。改回调用点上的字面量条件表达式（条件用命名常量），并把 `SETUP_H3_LMS_SERVED_ROOT_PLACED` 补进前端码表；运行时写入的两个码不变 |
| `AGENTS.md` | 登记表新增一行、红线区新增一条，登记二次精修配方的唯一合同与裁决位 |

相对基线，已跟踪文件改动见提交统计；新增 `backend/tests/test_h3_lms_strategy.py`、`config/deployment/h3-lms-sharpness-windows-x64.json`、`frontend/src/shared/SecondPassSelector.tsx`、`frontend/src/shared/SecondPassSelector.test.tsx` 与本报告。无数据库迁移。`client_review_identity` 钉住的 27 个文件与本轮改动零重叠，不需要重做审片校准。

## 3. 三原则落点与自查

| 事项 | 唯一位置 | 自查 |
|---|---|---|
| 二次精修的唯一模式来源 | `SecondPassConfig`（`enabled + recipe_id`） | 通过。没有另设独立的 LMS 开关布尔字段；历史 `enabled=true` 且缺 `recipe_id` 的请求保持标准二采；未知配方具名拒绝，不回落 |
| 每配方可用性的唯一裁决 | `strategy_options()` / `strategy_blockers()` 及其底层资源、变体裁决链 | 通过。两线、整备、提交与重试消费同一裁决；界面只呈现，不持有能力真相 |
| 权重与节点身份的唯一事实 | 受管资源目录清单与 `SecondPassSpec.canonical_dict()` | 通过。没有新建平行的资产表、状态表或检查结果库；LMS 不混入普通风格 LoRA 选择 |
| 提示词 | `H3PromptCompiler` | 通过。LMS 的固定 caption 直接取自上游文档并钉哈希，不经 LLM 润色、不改写首采提示词；编译器版本未变 |
| 执行图编译 | `comfy/graph_compiler.py::compile_ref2va_workflow` | 通过。节点 70–86 并入唯一的 Ref2VA 图定义；作者的 UI 工作流只是研发参考，没有登记为第二个生产工作流 |
| 冻结与提交 | 冻结请求（图哈希）→ Worker 重编译比对 → `submit_prepared_prompt` | 通过。真机运行中 Worker 重编译的图哈希与冻结值一致；渲染器确认回执使用同一图哈希 |
| 显卡与调度 | `ResourceScheduler.admit`、受管 ComfyUI、常驻 Worker | 通过。没有另开 ComfyUI、渲染服务或调度器；租约在运行结束时释放一次 |
| 默认关闭、不新增阻塞 | `DEFAULT_STRATEGY.second_pass.enabled = False` | 通过。未选 LMS 时整备与出图链路不变；基础配置仍只有一个整备入口，下游页面不另设载入或审核门 |
| 四阶与七阶段的隔离边界 | `backend/tests/manual4/test_isolation_static.py` 的允许导入清单与 `shine.foundation` 门面 | 通过。四阶不直接导入 `shine.strategy`，经 `foundation/h3.py` 取同一份合同；守护规则未改 |
| 审计事件码的前后端一致性 | `backend/tests/test_audit_event_codes.py` 的静态扫描与 `frontend/src/auditEventCodes.json` | 通过。事件码是调用点上的字面量，前端码表与后端写入完全一致 |
| Copilot 能力声明 | `copilot/declarations.py` | 通过。手改的只有声明源，产物由生成器产出，`--check` 通过；接手时发现的合同过期已按既有机制升版修复，没有新增第二套参数或执行者 |

**三条禁令核对**：本轮修复没有增加任何新的检查、状态字段或操作入口。七阶段首次派发被拒后，修的是夹具（测试数据不合规），并在开拍前用**既有的**派发执行者在库副本上做了一次离线预检，没有在产品链路上叠加新门禁。首次全量回归暴露的两个守护失败，修的是接入代码对既有边界的绕过（四阶直接导入 `shine.strategy`、事件码不用字面量），两个守护测试本身一行未改。

## 4. 真机验收记录（RTX 5080 16 GB / 32 GB 内存）

隔离栈经 `scripts/start_shine.ps1 -DataDir <测试根>\acceptance\20261205-h3-lms\data` 启动（API `8148`、Web `5198`、监督 `8791`），`SHINE_RUNTIME_ENV_PATH` 指向隔离目录自己的 `.env`。受管 ComfyUI 为工作台已登记的本机安装，受管端口 `8189`（七阶段）与 `8198`（四阶）。

### 4.1 LMS 整备

- 入口：`POST /api/v1/setup/prepare/execute`（`capabilities: ["h3_lms"]`，不带小样）。任务 `setup-8f2633d49ab8`：`DONE`，步骤 `RECONCILE / DOWNLOAD / TARGET / VALIDATE` 完成，`TOOL_REPAIR` 按设计跳过。
- 结果：`h3_lms` 状态 `READY`，「固定清单的文件都已在本机，无需下载」，`missing_bytes = 0`。
- 实物核对：权重位于受管安装目录的 `models\loras\MiniMax-H3\minimax_h3_lms_v1.0_r64.safetensors`，`1,239,664,536` 字节，SHA-256 与第 2.2 节钉住的值一致。

### 4.2 七阶段真实链路

| 项 | 记录 |
|---|---|
| 作品 / 镜头 / 导演包 | `0b824376-c572-4ebb-b710-9de0d33762bd` / `2202d62c-2834-4f68-a529-ff79580b26df` / `ddfdb6a8-0853-4158-be81-3942ae6fdaca`（第 1 版，`CONFIRMED`） |
| 策略 | `h3-ref2va-int8-convrot` + `pdd8` + LMS 强度 `0.8`；输出 `448×256`、24 fps、4 秒 |
| 运行 | `5626ddbe-bfa5-4647-8424-5fab0765be2e`，`COMPLETED`，`15:56:42Z → 16:00:42Z`（4 分 00 秒） |
| 系列 / 任务 / 尝试 | `1973f2f3-03a8-4696-b664-967400364ada`（`COMPLETED`）/ `9b06496e-a249-4711-bd83-9c82f1e809a3`（`PASSED`）/ `732c2575-d949-4b71-bae3-f6eac2c0876c`（1 次尝试即完成，渲染器回执 `a8ecf8cd-cfcb-453e-9426-103027437423`） |
| 冻结图哈希 | `3897410ce8ff1fd7af91e096220c600030309247012e543ae5659bbfaec4ac31`；审计 `STRATEGY_GRAPH_COMPILED` 与 `COMFY_ACKNOWLEDGED` 记录的是同一值 |
| 执行身份 | `definition shine.ref2va.v1`、`compiler shine.graph_compiler.v4-lms`、`second_pass` 配方哈希 `292277506263…`，合同含 LMS 强度 0.8 与第 2.2 节的上游哈希 |
| 原始产物 | SHA-256 `bb4939ed843666b2bc826ab24c02a026a1bfb2a01f78d9ac64a66b3d657cdb25`，`358,811` 字节；容器内嵌的执行图共 36 个节点，LMS 分支 7 项检查全部通过 |
| 交付 | 成片 `bbb3fdee-7c0f-4aa0-a777-3b32e102459f`，SHA-256 `d86e7c37531e15c278ac6dc1f879eb05a70a78ec290c332328779d77884f7a29`，`448×256`、107 帧、4.479 秒；下载字节与回执哈希一致，完整解码通过 |
| 质量门 | 技术 `passed`；语义 `not_run`、风格 `not_run`（隔离栈未配置审片路由，建议项不阻塞）；音频 `not_applicable`（无对白）；终门 `needs_review`，等待人工验收 |
| 租约 | `1ab0ee5f-7925-46da-bd44-d5f973cb3b75`（独占，16,384 MiB）在 `16:00:41` 释放一次；停栈后占用租约为 0 |

**首次派发被拒的说明（与 LMS 无关）**：Codex 搭的中文夹具（作品 `9737760f-…`）在真实派发时被官方规则包拒绝——`H3_ENGLISH`：画面描述含中文（`雨巷暖灯下` 等）。编译预览接口在该作品尚未锁定规则包时不会校验，所以预览通过、派发被拒。该运行（`b940add8-90d0-47b2-b251-ecadfb66dbf1`，`NEEDS_REVIEW`）与作品原样保留，未重提、未删除。重做时另建全英文夹具，并在开拍前于隔离库的一致性副本上调用同一派发执行者做离线预检（建出批次、系列与首镜任务，验证冻结图哈希等于带 LMS 的编译结果，且只把二次精修去掉或换成标准配方时哈希都会改变）；预检不联系渲染器、不回写线上库。

### 4.3 四阶真实链路（续帧 + 同场 CUT）

| 项 | 记录 |
|---|---|
| 作品 / 运行 | `28cf33bf-7c2d-4b27-b039-0c9c55cc2c99` / `a0523237-5fff-4a3b-9a7a-776f0cc40bfe`，`COMPLETED` |
| 配置 | `h3-ref2va-int8-convrot` + `pdd8`，分辨率系数 `0.4`，随机种子 `151`，LMS 强度 `0.8`；执行快照含 `second_pass_contract` |
| 三镜 | `cut`：`c7e79348-…`；`last_frame`：`f09858b9-…`（接上一镜）；`same_scene_cut`：`fcb1882a-…`（接上一镜、锚定第 1 镜、携带尾段）。全部 `PASSED`，各 1 次尝试；`544×320`、107 帧、约 4.46 秒；每镜技术质检 10 项通过 |
| 提交图 | 三次尝试的图均自渲染器队列实抓：LMS 分支与七阶段相同。第 2 镜首采的 `AddGuide` 吃上一镜尾帧派生图，LMS 的 `AddGuide` 吃本次首采帧；第 3 镜的人物图、场景锚点图与上一镜尾段视频（经已登记的 `VHS_LoadVideo`）全部进入首采参考，没有静默丢弃 |
| 派生媒体 | 续接帧 PNG、尾段 MP4、场景锚点 PNG 各一份（Worker 拥有，按 lineage 校验） |
| 交付 | 成片 `c1f89a3e-7577-47ef-8e61-f21b80ea2a76`，SHA-256 `8ea7af0b020e9933d83a1af20b5c887dfd7f9e29ec3728377a0cbdcd11d158e8`，13.396 秒；下载字节与回执哈希一致，完整解码通过（退出码 0） |

四阶成片在第 1、2 镜接缝处有一帧的解码时间戳未递增（ffmpeg 空复用器告警，不影响解码）。已离线复现：用**无 LMS** 的首采原片按同样的归一与流复制拼接，在特定帧数（104 帧）下出现同一条告警，其他帧数不出现——触发条件是输入片的音视频时长比例，属于既有成片装配器的固有现象，不是本次接入引入的（见第 6 节）。

### 4.4 界面设置贯通（真实浏览器，只读核对）

| 位置 | 核对结果 |
|---|---|
| 基础配置 | 能力卡「H3 LMS 细节精修（实验性）」显示已就绪：文件已就绪并核验、运行合同已核对；可选能力行默认未勾选，注明约 1.24 GB、复用同版本 Turbo 权重 |
| 导演包页（⑤） | 「二次精修」下拉三选一齐全，默认「关闭」；已确认的导演包一行回显冻结策略「LMS 细节精修（0.8）」；切到 LMS 出现强度滑块（0–1，步长 0.05，验收时默认 1.00；2026-12-06 起默认 0.80，见第 11 节）与「保持首采分辨率和音轨」提示，无「未准备」提示；切回关闭后滑块消失。页头写明模型检测、下载、登记与校验统一在基础配置完成，本页不另设载入入口 |
| 视频生产页（⑥） | 如实显示运行 `COMPLETED`、1 镜通过、1/1 集已交付，并提示技术完成不等于艺术认可 |
| 四阶排片页（③） | 选择器回显 LMS、强度 0.80；运行历史标注「镜头数 3 · LMS 细节精修（0.8）」。「预览提交快照」三种模式的请求体与快照哈希各不相同且各自稳定：关闭 → `second_pass: null`（快照 `1f6b8849…`）；标准二采 → `h3-tail-refine-v1`（`516c603a…`）；LMS → `h3-lms-sharpness-v1`、强度 0.8（`78a398f7…`），响应含完整合同；页面显示「快照校验通过（共 3 镜）」 |

核对过程没有点击任何开拍或确认按钮；结束后两个库的任务数、运行数不变，占用租约为 0。截图两张留在本机证据目录（`ui-director-package-lms.png`、`ui-m4-production-lms.png`）。

### 4.5 同源对照片（已终止，未做人工画质验收）

- **Codex 已产出五组**（`672×384`，24 fps，共用同一首采节点）：人物近景（含普通话对白）、铠甲特写、8 秒战争群像、骑兵动作、低照度夜景。各组已比对片段的解码音频与首采一致；近景组另含作者采样核心对照，其成片与 LMS 1.0 的 MP4 SHA-256 相同（低显存注意力的分块不改变结果）。采样阶段耗时与整机显存、内存峰值见证据目录的 `metrics.csv`（显存峰值 15,719 MiB，内存峰值 26,600 MiB）。
- **真分辨率探针（接手后，终止前完成的一组）**：取日常库中一部已有作品的近景镜头（`928×544`、158 帧、6.58 秒），在图内重建首采并接 LMS 1.0。总耗时约 352 秒，峰值显存 15,587 MiB、内存 25,755 MiB；LMS 结果保持分辨率、帧数、时长与 32 kHz 音轨，解码音频与图内首采一致。重建的首采与用户原有成片的 PSNR 为 30.74 dB（生成不可逐位复现，故严格同源对比以图内首采为准）。
- **终止项**：对白近景组（Codex）与真分辨率第 7 镜（接手后）均被用户叫停，ComfyUI 历史为 `execution_interrupted`，零成片。两次的意图与回执原样保留，未重提；遗留的占用租约由既有对账逻辑释放。
- **未运行**：作者完整 UI 工作流（受管环境缺作者的 `AIToolkitMiniMaxH3RefVideo` 节点，原始素材未随仓发布）；LMS 与 RelayVSR 2X 叠加（隔离栈的 RelayVSR 未就绪）；更多镜头的真分辨率对照。
- **画面效果**：`artistic_acceptance = pending_review`。本报告不评价 LMS 是否让画面更好，留待用户看片判断。（2026-12-06 用户对第 10 节这一项作了裁定，落实情况见第 11 节。）

## 5. 回归门禁结果

| 门禁 | 结果与一手记录 |
|---|---|
| 专项测试（建设期，逐阶段） | M1 后端 9/9；M2 后端 90/90；M3 后端 56/56、接口 2/2、前端 21/21；M4 前端专项通过。日志见证据目录 `m1-*.log` 至 `m4-*.log`。新增专项 `backend/tests/test_h3_lms_strategy.py`（6 个用例，含「历史二次精修策略的摘要不变」「未启用时不读取 LMS 整备事实」）与 `frontend/src/shared/SecondPassSelector.test.tsx` |
| 定向回归（接手后） | 扩展定向集首次 `404 passed / 23 failed / 1 skipped`，23 个失败全部是 Copilot 合同过期；按第 2.4 节修复后相关三个模块 `126 passed / 1 skipped` |
| 前端专项（接手后） | 首次 `106 passed / 2 failed`，两个失败是旧断言；迁移后两个文件 `22 passed` |
| 全量后端 8 分片回归 | **通过（第二次）**。命令 `.\run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8 -KeepRuns 12`，358 个测试文件按文件均分。**第一次**（00:28 启动，墙钟 945 秒）：7 个分片干净，第 7 分片 3 个失败——`manual4/test_isolation_static.py::test_manual4_backend_only_imports_allowed_platform_foundations`，以及 `test_audit_event_codes.py` 的 `test_the_frontend_list_covers_every_event_code_the_backend_writes`、`test_the_frontend_list_holds_no_code_the_backend_stopped_writing`；按 `-q` 进度字符统计 4528 通过 / 3 跳过 / 3 失败。按第 2.4 节修复后，相关 12 个模块定向复测 181 项通过。**第二次**（01:07 启动，最终代码，墙钟 849 秒）：**8 个分片全部退出码 0，日志无 `FAILED` / `ERROR` 行**，4531 通过 / 3 跳过 / 0 失败。两次的分片日志归档在 `<测试根>\shards-20261206-002800-425\` 与 `shards-20261206-010717-946\`，入口日志为证据目录的 `full-backend-shards-zcode.log`、`full-backend-shards-final-zcode.log` |
| 前端全量 | 通过。`npx vitest run --no-file-parallelism`：107 个文件、579 个用例全部通过（178 秒）；`npx tsc --noEmit` 退出码 0；`npm run build`（`tsc -b && vite build`）退出码 0，1671 个模块。日志为证据目录的 `full-frontend-{vitest,tsc,build}-zcode.log` |
| Ruff | 通过。`ruff check --no-cache shine tests scripts`：`All checks passed!`；`git diff --check` 无输出。最终代码上复跑于 01:14，日志 `ruff-final-zcode.log`、`git-diff-check-zcode.log` |
| 数据库迁移 | 通过。全新隔离库 `alembic upgrade head` 升至 `f180f0010010 (head)`；`alembic check`：`No new upgrade operations detected.` |
| Copilot 双契约 | 通过。两个生成器的 `--check` 退出码 0：`app=2.2.0 actions=40 knowledge=22 discovered=477`。门面改动后于 01:14 复跑，日志 `copilot-contracts-check-zcode.log`、`copilot-knowledge-check-zcode.log` |
| 启动器验收（§5.6 A） | 第 1、2、4 条通过；第 5 条的两个分支在实际启动中走到，快进分支未验。记录见第 9 节 |
| 验收后落实（2026-12-06，第 11 节） | **通过**。专项：后端 8 个模块 132 项、前端 20 个文件 112 项、`tsc --noEmit`。全量：后端 8 分片 8/8 退出码 0、无 `FAILED` / `ERROR`，4533 通过 / 3 跳过 / 0 失败（墙钟 806 秒，`shards-20261206-110002-215`）；前端 107 个文件 580 个用例、`tsc --noEmit`、`npm run build` 通过。Ruff、Copilot 双契约 `--check`、`git diff --check` 通过。全量回归起跑之后又补了一条测试断言和文档改动，所以在最终树上复跑了改动的测试文件与读文档的 5 个测试文件，197 项通过。日志为证据目录的 `*-followup-zcode.log` |

## 6. 发现的既有问题（本轮未修，如实上报）

1. **派发被拒时原因对用户不可见。** 官方规则包在建任务时返回 `422`，其详情没有 `code` 字段；`production/runner.py::_create_series_for_batch` 只取 `detail["code"]`，于是运行停在 `BATCH_DISPATCH_REFUSED` 且原因为空，`production_series.py` 侧记录的 `SERIES_ITEM_JOB_BLOCKED` 消息为 `null`。用户只看到停拍，看不到 `H3_ENGLISH` 及违规字段。建议让这两处透传规则包报告（属于让既有裁决口的原因可见，不是新增检查）。
   已于 `931026d5`（及 `a592bbf5`）收尾，见 [ACCEPTANCE_20261206_PREEXISTING_FINDINGS.md](ACCEPTANCE_20261206_PREEXISTING_FINDINGS.md)。
2. **镜头编译预览不校验规则包。** `POST /api/v1/shots/{id}/compile` 在作品尚未锁定规则包时（锁在 `director/production/start` 时才建立）不做规则校验，中文画面描述可以通过预览、到派发才被拒。产品的剧组提示词要求英文，正常流程不会触发；手工在镜头规格里填写中文时会遇到。
   已于 `e8a5489f` 收尾，见 [ACCEPTANCE_20261206_PREEXISTING_FINDINGS.md](ACCEPTANCE_20261206_PREEXISTING_FINDINGS.md)。
3. **多镜成片装配的接缝时间戳。** `media/assembly.py` 先把每段归一再流复制拼接；对某些音视频时长比例的输入，接缝处会出现非递增的解码时间戳（成片平均帧率不是整 24，如 `986112/41087`）。解码完整通过，但时间轴不完全规整。离线复现脚本与日志：证据目录 `concat_repro.py`、`concat_frames.py` 及对应 `.log`。
   已于 `8d79acce` 收尾，见 [ACCEPTANCE_20261206_PREEXISTING_FINDINGS.md](ACCEPTANCE_20261206_PREEXISTING_FINDINGS.md)。
4. **生成器在 Windows 上写出 CRLF。** 两个 Copilot 生成器用文本模式写文件，与仓库 `.gitattributes` 的 `eol=lf` 约定不一致（提交时 Git 会归一，`--check` 不受影响）。本轮已把产物手工归一为 LF，生成器本身未改。
   已于 `e38b7f3b` 收尾，见 [ACCEPTANCE_20261206_PREEXISTING_FINDINGS.md](ACCEPTANCE_20261206_PREEXISTING_FINDINGS.md)。
5. **监督进程重启 Worker 后，启动器把活着的 Worker 判成死的。**（2026-12-06 提交后新发现）经原入口启动时提示「上一次运行没有留下完整的栈（缺 Worker）」并整套收尾重启，而一分钟前 `GET /api/v1/system/status` 显示 Worker 在线。读代码对得上的原因：`scripts/shine_supervisor.py::_start_worker` 在服务核验结束或 Worker 意外退出后重启 Worker 时，只更新进程记录里的 `pid`、`birth`、`owners`，留下上一个进程的 `start_time`；`scripts/start_shine.ps1` 判断 Worker 是否存活走 `scripts/shine_startup_guard.ps1::Test-ShineRecordedProcessAlive`，只拿 `start_time` 比对新进程的启动时间。后果是一键准备触发过运行合同核验之后，下一次双击入口会把活着的整套栈收尾重启。有任务在跑时会不会被打断，没有验证；根因由读代码得出，没有单独复现。
   已于 `84eeddc8` 收尾，见 [ACCEPTANCE_20261206_PREEXISTING_FINDINGS.md](ACCEPTANCE_20261206_PREEXISTING_FINDINGS.md)。

**后续（2026-12-06）**：用户裁定这些另开一轮、由下一个 agent 收尾，提示词见 [NEXT_AGENT_PROMPT_20261206_PREEXISTING_FINDINGS.md](NEXT_AGENT_PROMPT_20261206_PREEXISTING_FINDINGS.md)（第 5 项按用户再次裁定并入，五项在同一份里）。截至本报告本次修订，五项一项都没有修。

## 7. 偏差与如实声明

- **读取了日常数据目录（只读）。** 为做真分辨率对照，从 `<日常数据目录>` 只读复制了一部已有作品的 8 个成片与 13 张参考图到测试根，用于重建首采图。日常目录没有被写入（开工与收尾核对的 `.env` 字节一致，作品数不变）。这偏离了「测试、验收一律不得读写日常数据目录」的规定；副本只留在本机证据目录，未入库。A/B 终止后未再访问。
- **一次误启动的全量回归。** 首次启动分片脚本时，带反斜杠的路径在 shell 里未加引号，`-WorkRoot` 被解析成盘符相对路径，临时根落到仓库目录内。发现后立即中止，按命令行核对并确认无残留进程，删除了该目录（452 个测试临时文件，约 205 MB，无重解析点、无真实权重），复核仓库内没有其他新写入。该次运行的结果未采用；随后的全量回归以正确的测试根重跑。
- **界面核对触发了监督进程的页面在场标记。** 关页 5 分钟后监督进程会自动停栈；本轮在核对结束后立即用唯一停栈入口主动收尾，未依赖自动停栈。
- **能力卡「运行」一栏的文案**为「运行合同已核对，待真实试镜」，在真机出片后仍是这句。它反映的是能力卡自身的措辞，不影响就绪判定，这里只作记录。
- **安装包链未执行。** 用户指示是提交并推送主分支，§5.6 B 的安装包构建与 `-Verify` 校验本轮没有做，属**未验证**，本轮不构成一次发布。LMS 是实验性、许可尚未核实的可选能力，是否随安装包对外分发留待用户决定（第 10 节）。
- **清理范围只到本轮条目。** 测试根里其他轮次按规则可回收的约 612 MiB 没有动，清单见第 9 节。
- **交还过程动了日常数据目录四次。** §5.3 的交还复验要求用原入口启动并核对，加上 §5.6 A 的第 2、4 条，本轮对日常栈做了启动 → 停止 → 占端口启动 → 停止 → 启动 → 提交推送后再启动，共四次启动。日常库没有排队或运行中的任务，没有触发任何渲染；写入的只有启动器自己的进程记录、日志与既有的启动对账。
- **一次未查明原因的探测失败。** 最后一次启动时，入口把上一套活着的栈判成「缺 API」并收尾重启，原因没能确定，经过与排查见第 9.2 节。
- **（2026-12-06）按用户明确指示，在日常环境里执行了产品的整备入口。** 项目规则是测试、验收、清理不得读写日常数据目录；这一次是用户裁定「LMS 权重的许可条款登记到我的实际项目环境，别让我再重新下载整备」。做法是经原入口启动日常栈，再调用与「一键准备」按钮相同的入口（只勾 `h3_lms`，不带小样）。写进日常数据目录的只有产品自己的东西：两个包的登记与校验回执、整备任务记录、一次服务核验与激活的记录、审计事件。仓库根 `.env` 被激活步骤原样重写，字节没有变。我没有打开日常数据库做任何直接读写，登记结果都是经产品的只读投影核对的（第 11 节）。
- **（2026-12-06）登记期间日常栈做了一次真实服务核验。** VALIDATE 一步委托监督进程短暂停止 Worker、启动受管 ComfyUI 核对节点、激活后恢复 Worker，约 1 分钟；没有提交任何渲染，核验后渲染器已停。
- **（2026-12-06）登记是在提交前的工作树上执行的。** 启动器检出已跟踪文件有改动，按设计跳过自动更新并启动本地代码，代码身份是 `git:e23b7450+改动`。提交时工作树与被验证、被登记的内容一致。
- **（2026-12-06）两处过程瑕疵。** 一次编辑误删了前端一行既有代码，紧接着的下一次编辑已恢复，最终差异里没有它。第一次后端专项运行有 1 项失败（对照用例还按旧默认写），日志被同名的第二次运行覆盖，失败内容只留在会话记录里。

## 8. 产物与证据

- 证据根（仅本机，不入库）：`<测试根>\acceptance\20261205-h3-lms\evidence\`，截至 2026-12-06 提交前 438 个文件、约 150.6 MiB（LMS 接入验收时是 398 个文件、150.4 MiB）。入口文件：前任的 `manifest.json` 与本轮的补充清单 `manifest-addendum-zcode.json`（由 `build_addendum_manifest.py` 生成，逐文件记 SHA-256）；另有 `metrics.csv`、`upstream-node-map.md`。本轮新增的运行脚本与回执以 `seven-en-*`、`continuity-m4-*`、`lms-prepare-final-*` 命名；回归、门禁、清理与交还的日志一律以 `-zcode.log` 结尾；2026-12-06 落实的日志以 `-followup-zcode.log` 结尾，日常环境登记的回执以 `lms-register-daily-` 开头，取回的上游许可原文与哈希在 `upstream-license\`；隔离栈停止前剩下的 29 个服务日志与配置副本在 `isolation-data-tail\`；内嵌图核验用 `verify_embedded_graph.py`。
- 可直接看片的文件：七阶段成片 `seven-en-delivery-ep-01.mp4`；四阶成片 `continuity-m4-delivery.mp4` 及三镜 `continuity-m4-{1,2,3}-*.mp4`；同源对照 `yaoshan-real\clip-08\A-vs-D-lms-100.mp4`（左首采、右 LMS 1.0）及各对照组目录下的对照视频。
- 留在本机的实体：LMS 权重一份（约 1.24 GB），位于工作台登记的 ComfyUI 安装目录的 `models\loras\MiniMax-H3\`。
- 代码：功能提交 `0ba63f7ae8351274cc316d21d7603e4c6e5b9059`（40 个文件，+1196 / −203）已按用户 2026-12-06 的指示普通推送 `main`。提交范围为本报告第 2 节所列文件、本报告与 `AGENTS.md` 登记表的两处补充；同在工作树里的其他未提交成果不属于本轮，未被纳入。第 9.2 节的提交后复验是随后的文档提交补记的。2026-12-06 的验收后落实（第 11 节）是再次之后的一个提交，按用户裁定只提交、没有推送。

## 9. 交还与清理

**隔离栈收尾**：`scripts/stop_shine.py --data-dir <测试根>\acceptance\20261205-h3-lms\data` 退出码 0；端口 8148 / 5198 / 8791 / 8189 / 8198 不再监听，无残留进程，占用租约为 0（`isolation-stop-zcode.log`）。

### 9.1 清理

唯一执行者是 `scripts/clean_test_workspace.py`，只清理本轮的 5 个条目；测试根里其他轮次的条目用 `--keep` 按名保护（121 个名字），一个未动。演练 → 复核 → 执行三步都有日志：`cleanup-dryrun-all-zcode.log`（全根演练，顺带逐条目测量占盘）、`cleanup-dryrun-zcode.log`（与执行同参数的演练）、`cleanup-apply-zcode.log`（执行）。**执行与演练逐条一致**：131 个条目的删除量、文件数、动作无差异，92 行保留与链接记录完全相同。

| 条目 | 执行结果 |
|---|---|
| `acceptance/20261205-h3-lms` | 删 710.3 MiB（隔离 `data\` 的内容，1119 个文件）；`evidence` 保留 |
| `manual/20261205-h3-lms`（Codex 做 M1–M3 时的临时目录） | 删 114.1 MiB（4 个 pytest 临时目录），条目消失 |
| `manual/20261205-lms-sharpness` | 删 893.1 MiB（本轮 pytest 临时目录与数据目录）；散文件与 `baseline\` 保留 |
| `shards-20261206-002800-425`（第一次回归，失败后保留） | 删 4878.1 MiB 的 `bt-*`（10,844 个文件），留 8 份分片日志；拆 1 个链接，只拆链接本身 |
| `shards-20261206-010717-946`（第二次回归） | 分片脚本已自清，无需处理 |
| **合计** | **6595.6 MiB、13,260 个文件、0 错误** |

- **演练拦住的一次失误。** 保护名单文件初次生成时行尾带回车，第一次同参数演练里 121 个名字一个都没命中，输出与全根演练一模一样——若直接执行，规则会被套到整个测试根。因为是演练，什么都没删。把名单改成 LF 后重做演练，确认 119 个条目按名保护（另 2 个是布局容器名，脚本从不把它们当条目）之后才执行。
- **规则按名保护而留下的残余**，由本轮的收尾脚本 `cleanup_tail.py` 处理（`cleanup-manual-tail-zcode.log`）：隔离 `data\` 里剩下的 29 个服务日志与配置文件先复制进 `evidence\isolation-data-tail\`（逐个 SHA-256 校验），再按 §6.1 整棵删除 `data\`（两次清点：规则脚本执行前 1148 个文件、710.7 MiB，执行后剩 29 个；0 个重解析点，没有权重文件，`.env` 只有路径与开关四个键）。本轮 pytest 临时目录 `bt-specialized` 的骨架一并删除：其中两个「5 GB」的 `qwen3-vl-8b-fp8` 分片经核实是 `test_setup_missing_verdict.py` 用 `make_sparse_file` 造的稀疏假权重（各只占 65,536 字节、无张量、中段与尾段全零，见 `cleanup-sparse-fakes-check-zcode.log`），整个骨架逻辑 10.6 GB、实际 0.43 MiB。另删本轮自建的迁移检查库、生成器检查库与预检用的沙箱库副本。收尾脚本两次运行合计删除 151 个文件、约 4.3 MiB（其中 29 个文件、0.41 MiB 是 `data\` 的内容）。它第一次运行在删完 `data\` 的内容后，被自己的断言（顶层目录还没删）中止；补上这一步后重跑通过，两次都记在同一份日志里。

**量化核对**：`<测试根>` 的真实占盘从 8843.1 MiB（8.64 GiB）降到 **2243.7 MiB（2.19 GiB）**，净释放 6599.4 MiB（`cleanup-after-measurement-zcode.log`）。本轮自身只剩约 150.7 MiB：证据 150.3 MiB、散文件 0.4 MiB、两份分片日志归档。比 2 GiB 预算高出的约 196 MiB 全部来自其他轮次，本轮没有动，保留清单如下：

| 其他轮次的内容 | 占盘 | 说明 |
|---|---|---|
| 其他轮次的验收证据目录 `acceptance\*\evidence\` | 1051.9 MiB | 规则保留的证据 |
| `shards-20261205-210712-345` 的 `bt-*` | 334.4 MiB | 别的轮次失败回归留下的临时目录，按规则可回收 |
| 顶层旧条目（`tmp-reg1..4`、`tmp-fix*`、`tmp-revert*`、`relayvsr-core-20261122`、`v2-*`、`mig-a-probe`、`backup-v2-p0-20261120` 等） | 603.4 MiB | 其中 246.8 MiB 按规则可回收；`backup-*` 永不删除 |
| `manual\` 下其他轮次 | 103.3 MiB | 含 `storyboard-recovery-20261205` 的 30.4 MiB 临时目录 |

### 9.2 交还复验

- **原入口**：`pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/start_dev.ps1 -Update`，与 `启动 Shine 工作台.cmd` 走的是同一条命令。更新步骤检出 35 个已跟踪文件有未提交改动，按设计跳过且不覆盖改动，照常启动本地代码（`handback-start-final-zcode.log`）。
- **启动器验收（§5.6 A）**：
  - 第 1 条干净重启：**通过**。API `/health` 200、Web 200，落在 `http://127.0.0.1:5173`。
  - 第 2 条默认端口被占：**通过**。另起一个监听进程占住 8000 后走原入口，入口明示「请求的端口被占用，改用 API 8001 / Web 5173」，没有报「工作台已在运行」，进程记录与实际监听一致，外部进程没有被误杀（`launcher-2-port-taken-zcode.log`）。
  - 第 4 条停止：**通过**。`stop_shine.py --data-dir` 退出码 0，`run\processes.json` 消失，端口不再监听（`launcher-4-stop-zcode.log`）。
  - 第 3 条（半启动残栈）没有单独构造。交还开始时日常栈恰好只剩监督进程，原入口启动时自动识别并收尾了它（`WARNING: The previous run did not leave a complete stack (missing: API, Web, Worker); reconciling it first.`）。这是被动遇到的情况，不算做过这条验收。
  - 第 5 条（代码更新）没有构造回退提交的场景，快进分支未验；它的另外两个分支在实际启动中走到了：工作树有改动时跳过更新并照常启动本地代码（三次），提交推送后「已是 origin/main 最新」（一次）。
- **核对结果**（`handback-daily.json`）：进程记录 `D:\Shine\data\run\processes.json`，API `8000`、Web `5173`、监督 `8790`，API 与 Worker 在线；数据目录 `D:\Shine\data` 与开工基线一致；作品 12 部，ID 与标题逐一吻合，无缺失无新增；待办 0、运行中 0；库结构 `f180f0010010` 已是最新，本轮没有迁移。仓库根 `.env` 的 SHA-256 从开工到交还始终是 `931b8bba…`。检查脚本前两次因为把进程记录的路径找错而失败（记录在 `run\` 下），改正后第三次通过，三次都在 `handback-check-zcode.log` 里。
- **提交推送后的复验**：功能提交 `0ba63f7ae8351274cc316d21d7603e4c6e5b9059` 推送后工作树干净，再用原入口启动一次，新栈的代码身份是干净的 `git:0ba63f7a`（`handback-start-post-commit-zcode.log`）；交还核对再次通过（01:47，结果同上）。
- **一次未查明原因的探测失败**：上面这次启动时，入口提示「上一次运行没有留下完整的栈（缺 API）」并收尾重启。此前不到一分钟（01:42:02）API 还正常响应，按入口自己的判定 Web 与 Worker 也都还在运行。启动器判定 API 存活只靠一次 3 秒超时的环回 `/health` 请求。事后已排除两条常见原因：代理（环境里没有代理变量，系统代理的旁路名单含 `127.*`）和监督进程自动收栈（停止入口先停 Web，当时 Web 仍在运行）。对运行中的 API 用启动器同款调用重复探测 12 次全部成功（43–288 毫秒）。监督进程的停栈记录只在内存里、日志每次启动都会重写，那一瞬已无从回溯，**原因未查明**。入口按设计收尾后重启成功，当时没有任务在跑，没有数据影响。
- **实启状态**（2026-12-06 01:47 核对）：日常栈在默认端口运行中，代码身份 `git:0ba63f7a`，工作台页面在场。监督进程在页面离开 5 分钟后会自动收起工作栈，这是设计行为，下次双击入口即恢复。（当天上午的后续启动、自动收起与日常环境登记见第 11.3 节。）

## 10. 待用户决定

2026-12-06 的四条裁定落实之后（第 11 节），还剩下这些：

1. **LMS 是否按商业用途登记。** 《MiniMax H3 社区许可协议》本身带商业条款（地域限制、年收入门槛、界面标注等），作者又称其 LoRA 为研究模型。目录清单目前沿用本仓库对全部 MiniMax H3 系权重的口径登记为 `research`，没有替用户做商业用途的决定。
2. **是否移除「实验性」标注，以及是否构建安装包、创建发布。** 安装包链（§5.6 B）至今没有做过，仍是**未验证**；LMS 权重不随安装包分发。

已裁定并落实、不再待决的：LMS 画面效果与默认强度（默认 0.8）、LMS 权重的许可核实与登记，见第 11 节；第 6 节的五项既有问题已裁定由下一个 agent 收尾，提示词已入库。

## 11. 验收后裁定的落实（2026-12-06）

用户看完第 10 节后给出四条裁定（原话见第 1 节）。本节记录落实过程。落实时按裁定只提交了一次（`df8fe222`，13 个文件，没有推送）；随后用户又裁定合并提示词并推送 `main`，记在 11.5。

### 11.1 默认强度 0.8

- **唯一定义**：`backend/shine/comfy/graph_compiler.py::LMS_DEFAULT_STRENGTH = 0.8`。`SecondPassConfig` 的归一、`strategy_options()` 里界面读的 `lms_strength.default`、`SecondPassSpec.canonical_dict()` 与编译器都读它，没有第二处数字。`AGENTS.md` 登记表同步登记了这个唯一位置。
- **冻结的合同不动**：`SecondPassConfig` 校验时就把缺省强度写成显式数值，已冻结的 LMS 合同都带着自己的强度，默认值只填补缺失；标准二采、默认策略与历史策略的摘要由专项测试锁住，没有变化。
- **与上游建议的差别**：作者指南的起点是强度 1.0；默认 0.8 是用户裁定，也是第 4 节两条生产线真机验证时实际用的强度。
- **界面**：`SecondPassSelector` 用 `lmsDefaultStrength(options)` 读服务端选项矩阵；它的预加载回退常量由后端专项测试钉住等于合同默认值。导演包页与四阶排片页只在人选过强度时才记住它（存储键改为 `lmsStrengthChoice`）。此前只要打开过⑤页就会把当时的默认 1.0 写进本地存储；换键之后旧值不再被当成选择，老项目第一次选 LMS 看到的也是 0.80。
- **测试**：`test_h3_lms_strategy.py` 的对照从 0.8 改为显式 1.0，新增「默认值处处一致」与「许可登记」两个用例。`test_graph_compiler.py` 有一处用「不带强度」的编译作对照，改为显式 1.0，意图不变：换一个强度就是另一个配方，不算冻结图的低显存形态。

### 11.2 许可核实与登记

- **结论**（原文、哈希与逐条读法见[上游审计](upstream-audit.md)的 2026-12-06 小节）：作者仓库的许可声明是 `other / mixed-asset-licenses`；`LICENSES.md` 把 LMS 在内的其他 LoRA 排除在自定义许可之外，「沿用各自适用的许可与上游条款」；作者声明基座为 `MiniMaxAI/MiniMax-H3`，按《MiniMax H3 社区许可协议》对 Model Derivatives 的定义，适用条款就是这份协议。作者称其 LoRA 为研究模型，用途保持 `research`。这是对原文的事实读法，不是法律意见；取回的指南与清单钉住的哈希逐字节一致。
- **登记**：目录清单里只改了 LMS 组件的 `license_id`（占位的 `UNVERIFIED_ASSET_TERMS` 改为 `mixed-asset-licenses+minimax-h3-community-license-agreement`）。`license_url` 仍指向钉住修订版的 `LICENSES.md`；`usage`、权重钉点与 `catalog_version` 都没有动。冻结执行身份（`lms_recipe_identity()`）与校验回执（`component_identity()`）都不含许可字段。
- **一条需要知道的规则**：产品把许可字段算作包的内容身份。如果某个库已经用旧占位登记过 LMS 包，下次整备会得到 `CATALOG_COMPONENT_CHANGED`。本机只有已删除的隔离库曾这样登记过，日常库从未登记，不受影响。
- **登记链路有测试**：整备入口登记包时，台账里的 `license_id` 与 `license_url` 必须等于目录清单里的值（`test_lms_uses_its_own_verified_resources_on_the_selected_instance`）。日常库里的登记由同一条代码路径在当前清单上写出；按规则我没有打开日常库直接查看，核对的是产品的只读投影（11.3）。

### 11.3 日常环境登记：没有重新下载

- **登记前的事实**（只读）：日常基础配置里 `h3_lms` 是 `MISSING`，能力卡写着「需要下载约 1.8 GiB」。而两个权重文件实际已经在受管安装的 `models\loras\MiniMax-H3\` 下，只读哈希与清单钉住的 SHA-256 一致（`lms-register-daily-prehash-zcode.log`）。之前整备到 `READY` 的是隔离栈，它的库已按竣工清理删除。
- **做法**：经原入口启动日常栈（`pwsh … start_dev.ps1 -Update`，与 `启动 Shine 工作台.cmd` 是同一条命令），随后调用与「一键准备」按钮相同的入口 `POST /api/v1/setup/prepare/execute`，只勾 `h3_lms`，不带小样，不深搜。
- **结果**：任务 `setup-5b176123aee7`，`DONE`，11:17 入队，约 1 分钟完成。

| 步骤 | 结果 |
|---|---|
| TOOL_REPAIR | 跳过：基础工具已达标 |
| RECONCILE | 已有字节核验登记：`h3_lms:RECONCILED` |
| DOWNLOAD | 「固定清单的文件都已在本机，无需下载。」 |
| TARGET | 使用受管安装（端口 8188） |
| VALIDATE | 「Ref2VA 运行合同已核验并激活，Worker 已自动恢复。」 |

- **登记后核对**（`lms-register-daily-postcheck-zcode.log`）：`h3_lms` 为 `READY`，文件已核验、资源已登记、实例已绑定、运行合同已核对；`missing_bytes = 0`，下载记录为空。两个权重文件的大小与修改时间都没有变，日常缓存目录仍是 48 项、没有临时下载文件。仓库根 `.env` 被激活步骤原样重写，SHA-256 仍是 `931b8bba…`。运行配置身份（`configuration_sha256`）与候选配方哈希前后相同；服务核验时间从 12-03 更新为 12-06 11:18:31，节点清单哈希前后不同而节点数同为 1355，原因没有单独验证（两个 LoRA 文件是 12-03 之后才放进模型目录的，加载节点的可选项随之变化是合理推测）。日常栈的策略选项里 LMS `supported: true`、无阻塞、默认强度 0.8。交还核对通过：API `8000`、Web `5173`、Worker 在线，12 部作品与开工基线一致，待办与运行中的任务都是 0。
- **没有做的**：`RENDER_VERIFIED` 仍是 `false`，日常环境里还没有用 LMS 出过片（能力卡写「运行合同已核对，待真实试镜」）。这是如实状态，不是缺失。
- **提交之后**：`df8fe222` 提交后经原入口再启动一次，日常栈以 `git:df8fe222` 运行，交还核对通过（11:26）。那一次启动里，启动器把活着的 Worker 判成「缺 Worker」并整套重启，这就是第 6 节第 5 项的来源；记录在证据清单的 `closing.final_start` 里。

### 11.4 门禁

见第 5 节末行。

### 11.5 五项既有问题

按裁定另开一轮、由下一个 agent 收尾。提交后新发现的启动器问题（第 6 节第 5 项）按用户再次裁定并入同一份提示词，五项合在一起：[NEXT_AGENT_PROMPT_20261206_PREEXISTING_FINDINGS.md](NEXT_AGENT_PROMPT_20261206_PREEXISTING_FINDINGS.md)。本轮一项都没有修。随后按用户裁定再次提交，并普通推送 `main`，这次推送连同 `df8fe222` 一起。

### 11.6 三原则自查（本次落实）

| 事项 | 唯一位置 | 自查 |
|---|---|---|
| LMS 默认强度 | `comfy/graph_compiler.py::LMS_DEFAULT_STRENGTH` | 通过。此前 1.0 写在后端三处与前端多处，现在收敛为一个常量；界面读选项矩阵，不另写默认值 |
| 许可的唯一事实 | `config/deployment/` 目录清单；日常环境由整备入口登记进包台账 | 通过。没有新增许可表、许可状态或登记入口；用的是既有的「一键准备」 |
| 日常环境的整备执行者 | `POST /api/v1/setup/prepare/execute` | 通过。没有绕过产品直接改库或拷文件；没有下载 |
| 界面记住的强度 | 项目级本地存储里人选的值 | 通过。只记住人的选择，默认值不冒充选择 |

**三条禁令核对**：没有新增检查、状态字段或操作入口。
