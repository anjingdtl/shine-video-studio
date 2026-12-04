# 2026-12-04 图片工坊与素材提示词验收

## 开工基线

- 在主仓 `main` 原地开发，开工 HEAD 为 `6f9cb7a136e3567b9b20245a170ae4b9345ee1f6`。
- 日常数据和 SQLite 路径由启动脚本的配置解析器确定，开工时日常 API、Web 和 Supervisor 未监听，进程清单不存在。`.env` 原始字节留在本机本轮测试目录，SHA-256 为 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`。
- 本轮使用 `<测试根>/manual/20261204-workshop-and-prompt-reparser` 和 `<测试根>/acceptance/20261204-workshop-and-prompt-reparser`。验收日志、截图、回执及生成图保存在后者的 `evidence/`。
- 两份开工前已存在的未跟踪方案文档保留原状，排除在本轮提交路径清单之外。

## Phase 1 图片工坊

- `GET /api/v1/asset-center/image-jobs` 从既有任务表按创建时间和 ID 倒序分页，过滤隐藏任务和声音任务。默认每页四条。浏览器按服务端页数显示，当前页有运行中的任务才轮询。
- 候选删除在一个 SQLite 事务内校验任务状态与版本引用，保留版本墓碑及任务审计。独占的 Worker 派生媒体登记一并退出引用集合，提交后按移动目录共用的文件归属函数核对并清理。四阶已领用的任务按项目引用保护。
- 后端定向 47 项、前端工坊定向 21 项通过。覆盖排序同刻分胜负、过滤、翻页、末页退回、候选文件清理、共用台账投影、晋升与项目分配拒删、运行中拒删、跳过墓碑。
- 证据文件 `phase1-backend.log`。

## Phase 2 四阶和七阶提示词

- 共享纯域校验器约束英文描述、显式性别与年龄、年代与服装、单人或群像、道具完整单态与结构关系。证据包含资料摘录和来源标识。英文负向词由同一校验器补齐，模型的字段违规至多触发一次定向纠正。
- 七阶使用既有出品人角色、剧本文本授权和调用 Governor。验证通过才写入 `AssetRequirement.payload`。素材详情预览和 Worker 按证据摘要读取已写入的 brief。普通重解析保留人工冻结文本。
- 四阶从 `manual4.sqlite` 读取源文档、关联镜头完整字段和 H3 人工提示词修订。解析结果写入增量迁移后的 `compiled_prompt_json`，微调保存留在四阶库。批量和单卡生成复用当前已保存的提示词，临时输入继续走原有按需编译入口。
- 后端定向 68 项、前端定向 36 项通过。覆盖女真将领性别与宋金时代锁、无手单态道具、四阶 H3 修订证据、七阶纠偏一次及 Worker 零重复调用、人工锁定、四阶库隔离。
- 证据文件 `phase2-backend.log`、`phase2-frontend.log`、`isolation-recheck.log`。

## Phase 3 全量回归与契约

- 前端首轮四项失败，原因是两个旧测试替身仍从浏览器的任务 ID 缓存取数。补齐分页契约并保留原断言后，定向 5 项通过。
- 前端最终全量 106 个文件、575 项通过。TypeScript 和 Vite 构建通过，构建有既有的产物 chunk 体积提示。
- 后端首次执行 353 个文件，7 个分片干净，四阶静态隔离有 2 项失败。把共享画质词、主体识别及 Provider 结果分类移到公共层后，相关 46 项通过。隔离检查的准入规则和断言保持原样。
- `ruff check shine tests`、隔离 SQLite 的 `alembic upgrade head`、Copilot 契约及知识索引的两个 `--check` 均通过。生成器发现 5 个 API，40 个既有能力合同不变，5 个新 API 的 `executable` 均为 `false`。
- 首轮保留分片日志。其失败分片临时目录经既有清理脚本演练后删除 4821.1 MiB，0 个清理错误。
- 最终八分片全部退出 0，353 个文件、4349 项收集，shards_with_failure_markers=0，耗时 805 秒。本机分片日志目录为 shards-20261204-164627-464，根证据为 phase3-backend-final.log。

## Phase 4 隔离真机验收

### 4.1 隔离栈与绑定复核

- 用交接文件里的 `start_isolated.ps1` 启动同一隔离栈。DataDir 为 `F:\ShineTest\acceptance\20261204-workshop-and-prompt-reparser\data`，API 8164 / Web 5264 / Supervisor 8964，Worker 在线（`worker_online=true`），受管渲染器实例 `d99e0095-4f35-5efb-ae86-7484305e5803` 占用端口 8264。
- `GET /api/v1/setup/summary`：`image` 能力 `state=READY`、`BINDING_STATE=READY`、`RECIPE_READY=true`；整备任务 `setup-2b397a503ea3` 为 DONE，8 步全 DONE，末步 IMAGE_VERIFY 记「出图节点已核对（端口 8264），渲染器已释放显存」。
- 顶层 `verdict` 仍是 `SETUP_REQUIRED` / `REAL_RUNTIME_NOT_ACTIVATED`，原因是**主能力** H3 视频权重在本机缺失（WEIGHTS_MISSING：minimax-h3-diffusion / minimax-h3-text-encoder / minimax-h3-vae）。本轮只验收图片工坊与素材出图，走的是 `image` 能力的 READY 绑定，不依赖 H3。
- 根 `.env` 的 SHA-256 全程保持 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`，与开工基线一致；日常库 `D:\Shine\data\shine.db` 的 mtime 始终是 2026-12-04 15:53:13，本轮未写入日常库。

### 4.2 LLM 口径更正（交接文件的 LM Studio 方案已被用户否决）

- 交接文件写的是「本机 LM Studio」，用户明确纠正后，本轮改用日常安装**已经内置**的 Minimax 远端服务（`https://api.minimax.cn/v1`，模型 `MiniMax-M3.1-flash`）。隔离栈通过产品自身的 `PUT /provider-profiles/{id}/key` 写入凭据，并为 scriptwriter / producer / director / cinematographer / continuity_supervisor / editor 六个角色建立路由；连接检查 `reachable / auth_ok / catalog_ok / model_listed` 全为 true。
- 因此交接步骤「排 GPU 出图前先卸载本轮 LLM」**不适用**：远端 LLM 不占本机显存，本轮没有任何本机 LLM 需要卸载。开工时 LM Studio 服务本就未运行，本轮结束时机器状态与开工一致（nvidia-smi 占用回到 1426 MiB / 总量 16303 MiB）。本报告不虚构一次卸载动作。
- 明文密钥不落盘：`llm_bridge.py` 在运行时从日常 DPAPI 库解密后直接 POST 给隔离栈 API；evidence 目录全轮扫描 `sk-[A-Za-z0-9]{10,}` 无命中，日常 secrets 库两个文件的哈希与 mtime 未变。

### 4.3 图片工坊真机（RTX 5080）

- 真实提交 5 个候选，分两批（`candidate_count` 上限 4）：批次 a 4 张 seed 20261204、批次 b 1 张 seed 20261209，幂等键 `shine-accept-20261204-workshop-a` / `-b`。5 个任务全部 `CANDIDATE_READY`，真实 ComfyUI 回执 `external_prompt_id` 齐全：`19935dbe…` / `604f5634…` / `629f2873…` / `80b62084…` / `faafb2fb…`。
- **分页**：服务端每页 4 条。5 条候选时**实测** total=5（`workshop-delete-before.json` 的 `page_total_before=5`）；删掉一张后**实测** total=4、第 1 页实际返回的 4 条是 `017084de / cd318d84 / 0232dd80 / 7934de11`、`has_more=false`（`workshop-delete-after.json`），末位 `7934de11` 自动补位进第 1 页；按每页 4 条，5 条时第 1 页 4 条、第 2 页 1 条。该 4+1 结论亦按 `library_render_tasks` 持久台账重建为 `workshop-pagination-4plus1.json`。**本轮浏览器截图为 7 条状态**：取证时库内已另有四阶出图 2 条与新增工坊候选 1 条，页面显示「第 1 / 2 页 · 共 7 条」与「第 2 / 2 页 · 共 7 条」，每页 4 条的 2×2 紧凑网格不变（`workshop-page1-4of7.png`、`workshop-page2-3of7.png`）；4+1 那一屏本身没有留下截图。
- **删除未晋升候选** `959d5f7b`：总数 5→4，尾项 `7934de11` 自动补位到第 1 页；`GET /asset-center/versions/{id}/media` 返回 404；磁盘文件已删除。证据 `workshop-delete-before.json` / `workshop-delete-after.json`。
- **晋升另一张** `017084de`：经 `qc` → `grant` → `promote` 三步真实链路，版本状态 `PROMOTED`，`library_assets.current_version_id` 指向该版本；再删除返回 **409 `LIBRARY_CANDIDATE_PROMOTED`**（「已正式入库的版本不能删除。」）。证据 `workshop-promoted-delete.json`。
- 浏览器复核：已晋升那张只有「继续修改 / 重新生成」，**无「删除」按钮**，其余三张有（页面删除按钮矩形 1665×544、1935×544、1665×930）。浮动「AI 管家」按钮 `.copilot-fab` 位于 (2437, 1181, 99×44)，分页条位于 (1677, 991, 124×20)；桌面视口下两者不重叠（逐条结论见下一条）。
- **新发现（本轮未修复）**：浮动「AI 管家」按钮 `.copilot-fab` 是 `position: fixed; right:24px; bottom:24px`。桌面 2560px 视口下扫描全部滚动位置（0–2400，步长 25）**零重叠**；但 **900px 窄视口**下滚动到 `scrollY≈100` 时，浮钮 (762,1332,99×44) 会**压住第二张候选卡的「删除」按钮** (760,1349,58×32)，分页条不受影响。证据 `copilot-fab-overlap-finding.json`、`workshop-narrow-overlap-900px.png`。本轮按范围只上报不修复，修复要改前端样式并重跑前端门禁。

### 4.4 七阶真实提示词重解析

- 项目《关印验收－七阶》以合成宋金剧本入库，远端文本同意按「文档 + 角色 + 供应商指纹」作用域授权（6 个角色 `allowed=true`）。
- 角色项「乌丹」：`gender_and_age_lock = "Male, 42 years old; Jurchen ancestry; short black mustache."`；`era_and_costume_lock = "Song–Jin period military dress: dark brown fur collar and iron lamellar armor, with rectangular plates linked by brown leather cords."`；`subject_mode = single`；证据引用含 requirement 与 `source:S1`。「女真」未被误判为女性。
- 道具项「乌木柄青铜关印」：`prop_structure_lock` 完整保留方形青铜印座、垂直立于印座正中心的短圆柱乌木柄、铜铆钉穿木入座的铆接关系，并含青绿铜锈；负面词含 hands / fingers / people / duplicate object / multiple states。

### 4.5 四阶真实提示词重解析

- 项目《关印验收－四阶》以合成宋金分镜导入并确认；**H3 人工提示词草稿已保存**（revision 1、DRAFT、`generation_mode=Ref2VA`、`prompt_sha256=5c0c2f9e…`），它就是四阶重解析证据链的一环。
- 角色项：`gender_and_age_lock = "One adult male, exactly 42 years old, with Jurchen ancestry and a short black mustache."`；`era_and_costume_lock = "Song-Jin period commander costume: deep brown fur collar and iron lamellar armor, with the armor plates assembled and laced together by brown leather cords."`；证据引用含 requirement、world、`source:entity`、`shot:ep01-s01` 与 `h3:ep01-s01`。
- 道具项：`prop_structure_lock` 含方形印座、垂直居中圆柱乌木柄、铜铆钉固定铆接关系。

### 4.6 修复：共享内核长度上限（160 → 320 → 512）

- 首次七阶道具重解析失败：`SCHEMA_VALIDATION_FAILED`，`era_and_costume_lock` 实际 203 字符、`prop_structure_lock` 实际 264 字符，超过 schema 上限 160，唯一一次纠偏用完。
- 定位：schema 传给远端时已剥掉 `maxLength`（`backend/shine/agent_call.py:240`），校验发生在客户端，所以模型并不知道上限；`foundation/material_prompt_reparser.py` 与 `materialprep/contracts.py` 是四阶与七阶**共用**的唯一裁决口，一处生效两线覆盖。
- 按用户选定的口径「只调高上限、不做本机截短、不加提示词字数说明」，把 `LOCK_MAX_LENGTH` 与 `_KEEP_ITEM_MAX_LENGTH` 依次上调：160 → **320（用户选定的值）** 后模型仍写到 **366** 字符（纠偏一次后仍超，schema 错误 `actual_length=366, max_length=320`）→ **512** 后一次通过，`correction_used=false`。
- **最终上限 512 超出了用户选定的 320**：320 已被实测证明不足，本轮沿用同一口径（只调高、不截短）继续上调到覆盖模型自然长度的量级，留约 40% 余量。**用户于 2026-12-04 认可上调到 512**。影响面：`KEEP_ITEM_MAX_LENGTH` 同时放宽了人工 brief 的 `must_keep/avoid` 单项上限（此前 160），其他断言该上限的回归用例已改为引用常量。
- 真实失败链路完整留在 `agent_task_records`：同一条 requirement 依次留下 SCHEMA_VALIDATION_FAILED（160 字符上限）、SCHEMA_VALIDATION_FAILED（366 字符 / 320 上限）、SUCCEEDED（512 上限）。证据 `final-ledger-facts.json`。
- 定向复验：ruff 两文件全绿；`pytest test_material_brief.py manual4/test_p3_materials.py test_asset_center.py` 共 59 项通过（48 + 32 + 11 phases）。

### 4.7 真机出图与目视结果

四阶、七阶共 4 张，真实 ComfyUI 回执、磁盘哈希与解码结果一一对应（`render-receipts.json`）：

| 线 | 素材 | ComfyUI 回执 | 磁盘 SHA-256 | 字节 | ffprobe |
|---|---|---|---|---|---|
| 七阶 | 乌丹 | `65c98d2c…` | `0e7f04cf…` | 1 679 525 | PNG 1024×1024 RGBA，ok |
| 七阶 | 乌木柄青铜关印 | `ffc6be4c…` | `9c87ff01…` | 1 268 928 | PNG 1024×1024 RGBA，ok |
| 四阶 | 乌丹 | `0ba41aa7…` | `320a3ba1…` | 1 694 782 | PNG 1024×1024 RGBA，ok |
| 四阶 | 乌木柄青铜关印 | `f31c635c…` | `72147ab6…` | 1 285 411 | PNG 1024×1024 RGBA，ok |

- 七阶的 `prompt_id` 取自渲染器 `POST /prompt` 的真实回包（`backend/shine/materialprep/execution.py:852`），四阶的 `external_prompt_id` 取自 `library_render_tasks`；两者都是真实 ComfyUI 回执，不是本地自造 id。
- **目视结果**（`evidence/renders/` 四张 PNG）：七阶角色为中年男性、短黑髭、深棕毛领、铁札甲以棕色皮绳编缀，单人居中、无文字水印；七阶道具为方形青铜印座 + 青绿铜锈 + 垂直乌木圆柱柄 + 铜铆钉，无手、无第二件。四阶两张同设定（`four-乌丹.png`、`four-乌木柄青铜关印.png`）。
- **技术判定与艺术判定分开**：技术 QC 为 pass、解码 pass；语义 QC 由产品如实记为 `PENDING_HUMAN_REVIEW`、`watermark=UNVERIFIED`。本报告只写目视所见，不写成已通过艺术验收。
- 艺术偏差：两线角色均为单人半身像（符合 `subject_mode=single`），未出现群像或现代服饰；两线道具都是「方形印座 + 居中直立柄」结构，四阶那枚印座更薄、柄更短，与剧本「短圆柱柄」一致，不构成偏差。画面中未逐一核对铆钉数量与铜锈分布的精确度。

### 4.8 上限常量收敛与本轮全量门禁

- **一个数字一个地方**：`materialprep/contracts.py` 的 `KEEP_ITEM_MAX_LENGTH` 直接取 `foundation/material_prompt_reparser.py` 的 `LOCK_MAX_LENGTH`，两条线读同一个上限；`backend/tests/test_material_preparation.py` 里写死的 `161` 改为引用常量 `KEEP_ITEM_MAX_LENGTH + 1`，**断言意图（超长必须被拒）不变**，也不会再随上限漂移。
- 首轮后端全量：14 个分片，13 片 clean，chunk-13 因该用例失败，`shards_with_failure_markers=1`。
- 修复后重跑：**shards=14 files=353，14 片全部 clean，shards_with_failure_markers=0，墙钟 465.6 秒**。
- 前端全量：**106 个文件、575 项通过**（163.56 秒）；`npx tsc --noEmit` 退出 0；`npm run build` 退出 0（只有既有的 chunk 体积提示）。
- `ruff check backend/shine backend/tests` 全绿；`git diff --check` 干净（只有既有生成物的 CRLF 提示）。
- 两个 Copilot 生成器 `--check`：`contracts ok: app=2.2.0 actions=40 knowledge=22 discovered=477`。
- 隔离库 alembic：全新库 `upgrade head` 到 `f180f0010010`，`check` 为 "No new upgrade operations detected."。
- 证据：`gate-backend-shards-final.log`、`gate-frontend-vitest.log`、`gate-frontend-tsc.log`、`gate-frontend-build.log`。

### 4.9 本轮未验证

- **H3 视频链路未跑**：本机缺 H3 三项权重，顶层 verdict 仍为 `SETUP_REQUIRED`。Ref2VA 真实出图、审片模型（Qwen3-VL）与 ASR 本轮未验证。
- 提示词重解析只覆盖 character 与 prop 两个素材族，scene 族未纳入本轮重解析。

## 竣工清理和日常交还

### 停隔离栈与端口、租约核对

- 先经既有 `POST /api/v1/setup/managed-processes/release` 释放受管渲染器：实例 `d99e0095-4f35-5efb-ae86-7484305e5803`（pid 26152），`stop_checks` 的进程退出 / 组内清空 / 端口空闲三证齐全，`outcome=RELEASED`；再按 `scripts/stop_shine.py --data-dir` 收尾，退出 0。
- 端口核对：8164 / 5264 / 8964 / 8264 四个端口监听数均为 **0**；隔离 `data\run\processes.json` 已删除。
- GPU 租约：隔离库 `resource_leases` 共 10 条，**全部 RELEASED，非终态 0 条**；nvidia-smi 回到 1426 MiB / 16303 MiB，与开工基线一致。

### 清理与占盘核算

- **先演练**：`python scripts/clean_test_workspace.py --work-root F:\ShineTest`（默认即演练模式，未删除任何东西），清单存 `cleanup-dry-run-final.txt`，计划删除 5657.7 MiB、**0 个错误**。
- **再执行**：`--apply --prune-links`，实际删除 5657.7 MiB、**0 个错误**。
- **受保护项均在**：`真机整备 20261118`（1.6 MiB，kept-light）与 `backup-v2-p0-20261120`（30.9 MiB）整目录保留、未删除；本轮 `evidence/`（85 个文件 / 10.2 MB，含四张真机出图 PNG 与两页浏览器截图）原样保留；`manual/` 轮次目录里的松散辅助脚本按「顶层散文件是证据」保留。
- **占盘核算**：按清理脚本同源的 `on_disk_size` 口径（实际分配块，不是逻辑大小），测试根从 **2074.67 MiB / 8024 个文件** 降到 **1378.54 MiB / 7887 个文件 ≈ 1.35 GiB**，≤ 2 GiB 达标。目录浏览器看到的 32.5 GiB 逻辑大小里，约 30 GiB 是 pytest 稀疏权重占位（真实权重不在测试根），不是真实占盘。

### 日常交还复验

- 用仓库根「**启动 Shine 工作台.cmd**」实启：它走 `scripts/start_dev.ps1 -Update` → `update_checkout.ps1`；后者检测到工作区有 45 个已跟踪文件的未提交改动，**跳过自动更新**，没有覆盖任何改动。
- 启动结果：DataDir = `D:\Shine\data`，API 8000 / Web 5173 / Supervisor 8790，`api_online=true`、`worker_online=true`、`render_mode=comfyui`，代码身份 `git:6f9cb7a1+改动`，硬件面板读到 RTX 5080、显存 1.2/15.9 GB、Worker 1 在线。
- **原作品完好**：`GET /api/v1/projects` 返回 **10 部作品**，与历史对照文件 `acceptance/20261204-asset-center-convergence/evidence/after-restart-projects.txt` 的 10 个 ID 与标题逐条一致（女巫1120、新倩女、阿德说历史、江南、江南2、江南3、忍者打斗、测试2、尧山之战V1、尧山之战V2）；项目管理页 10 部作品的素材数、分镜数、风格状态、成片状态全部正常显示（`daily-projects-page.png`）。台账计数：shots 52、library_assets 73、assets 33。
- 收尾停回开工时的离线状态：`scripts/stop_shine.py --data-dir D:\Shine\data` 后，8000 / 5173 / 8790 监听数 0、`processes.json` 已清除、无遗留 ComfyUI 进程、显存 1284 MiB；日常 GPU 租约 13012 条全部 RELEASED。
- **日常数据完整性**：隔离轮次全程日常库 `D:\Shine\data\shine.db` 的 mtime 保持 15:53:13、size 65646592 未变，`secrets` 两个文件的哈希与 mtime 未变；只有交还复验时日常栈自身启动写入过一次（mtime 变为 18:43:01，size 不变）。

### 本轮遗留与未验证

- **新发现未修**：窄视口下浮动「AI 管家」按钮遮挡候选卡的「删除」按钮（详见 4.3）。**用户于 2026-12-04 决定本轮先不处理**，留待后续修复（需改前端样式并重跑前端门禁）。
- H3 视频链路未跑（本机缺 H3 三项权重）；Ref2VA 真实出图、审片模型与 ASR 未验证。
- 提示词重解析只覆盖 character 与 prop 两个素材族。
- 日常库存在 1 个 failed、3 个 blocked 的历史任务，属日常库既有状态，非本轮产生。

## 提交范围

用户于 2026-12-04 确认提交并推送到 `main`（仓库规则集 `main-owner-only-push` 为 active，推送按该规则执行；被拒即为正确结果，不删规则集、不 `--force`）。提交按下列**显式路径**暂存，不使用 `git add -A`，两份开工前已有的未跟踪方案文档排除在外。


- `backend/shine/api_asset_center.py`
- `backend/shine/api_material.py`
- `backend/shine/api_streamline.py`
- `backend/shine/asset_center/service.py`
- `backend/shine/foundation/director_styles.py`
- `backend/shine/foundation/material_prompt_reparser.py`
- `backend/shine/literary/governor.py`
- `backend/shine/llm/base.py`
- `backend/shine/llm/openai_compatible.py`
- `backend/shine/manual4/api/materials_routes.py`
- `backend/shine/manual4/materials/prompt_compiler.py`
- `backend/shine/manual4/materials/service.py`
- `backend/shine/manual4/storage/migrations.py`
- `backend/shine/manual4/storage/models.py`
- `backend/shine/materialprep/brief.py`
- `backend/shine/materialprep/contracts.py`
- `backend/shine/materialprep/image_prompts.py`
- `backend/shine/materialprep/prompt_source.py`
- `backend/shine/materialprep/qwen_image_standard.py`
- `backend/shine/materialprep/service.py`
- `backend/shine/media/output_layout.py`
- `backend/shine/platform_projects.py`
- `backend/shine/support/generated/copilot_contracts.json`
- `backend/shine/support/knowledge_manifest.json`
- `backend/tests/manual4/test_p3_materials.py`
- `backend/tests/test_asset_center.py`
- `backend/tests/test_material_brief.py`
- `backend/tests/test_material_preparation.py`
- `docs/ACCEPTANCE_20261204_WORKSHOP_AND_PROMPT_REPARSER.md`
- `frontend/src/api.ts`
- `frontend/src/asset-center/api.ts`
- `frontend/src/asset-center/assets.css`
- `frontend/src/asset-center/AssetsWorkspace.tsx`
- `frontend/src/auditEventCodes.json`
- `frontend/src/components/MaterialPreparationPanel.tsx`
- `frontend/src/components/ShotEditors.tsx`
- `frontend/src/constants.ts`
- `frontend/src/manual4/api/client.ts`
- `frontend/src/manual4/pages/MaterialsStagePage.tsx`
- `frontend/src/manual4/styles/manual4.css`
- `frontend/src/shared/MaterialPromptLocks.tsx`
- `frontend/src/styles.css`
- `frontend/src/test/assetsWorkspace.test.tsx`
- `frontend/src/test/characterSheet.test.tsx`
- `frontend/src/test/imageWorkshopBlockers.test.tsx`
- `frontend/src/test/manual4UxFixesRound.test.tsx`
- `frontend/src/test/materialPreparation.test.tsx`
- `frontend/src/test/materialPromptRevision.test.tsx`
