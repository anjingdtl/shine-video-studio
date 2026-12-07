# H3 专用 Motion LoRA 闭环建设与离线验收（2026-12-07）

基线：`main` / `091249deeb82b170801e4a7465b59cfde8dd9490`。原有未跟踪的 `.tmp-facts/` 与 `docs/HANDOFF_20261205_STORYBOARD_BLOCKED.md` 保留。开发验收阶段未 commit / push；后续按用户明确授权提交并普通推送 `main`。本轮不下载真实权重，不调用真实 LLM/VLM，不运行真实 H3。

## 上游文件核实（编写下载清单前完成）

通过 Hugging Face 模型 API 的 `sha`、`siblings[].lfs.sha256` / `size` 及该 revision 的模型卡核实。仅将同时具备文件 pin 和许可证声明的 4 项纳入 deployment 清单，合计 **620,442,248 字节**。另用固定 URL 的 HEAD 核对了 4 项的 `x-linked-size` / `x-linked-etag`，均与目录 pin 一致，重定向域名为已登记的 `us.aws.cdn.hf.co`，没有下载权重字节。清单 URL 全部使用固定 40 位 revision，未使用 `resolve/main`，没有将 V1 / V3 改名充作 V2。

| 权重 | 上游与固定文件树 | revision | SHA256 | 字节 | 许可证声明 | 受管下载 |
|---|---|---|---|---:|---|---|
| `minimax_h3_flf2v_lora_v1` | [pablodawson/MiniMax-H3-360-Orbit-LoRA](https://huggingface.co/pablodawson/MiniMax-H3-360-Orbit-LoRA/tree/5ddbc2dbbe95edbbdaf5017c3e934b1d01791697) | `5ddbc2dbbe95edbbdaf5017c3e934b1d01791697` | `14f13e3effaf3e729fdc0c97680344aa63f473be0c55963f963d718b3db2a4d4` | 155,111,424 | `minimax-h3-community-license-agreement`，见固定 revision 的模型卡 | 是 |
| `H3_Combat_V2` | [JOKER141/MiniMax-H3-Combat-Base-V2](https://huggingface.co/JOKER141/MiniMax-H3-Combat-Base-V2/tree/5ebb6e5bbb870a46961898eea9cebe346cd9df10) | `5ebb6e5bbb870a46961898eea9cebe346cd9df10` | `5b3edb09e9d6029439badf9bc9db4ba4a355ae679b0810888de82c4793c0bac8` | 155,110,280 | `minimax-h3-community-license`，见固定 revision 的模型卡 | 是 |
| `Bunny_weapon_combatV1` | [JOKER141/MiniMax-H3-Weapon-Combat-LoRA](https://huggingface.co/JOKER141/MiniMax-H3-Weapon-Combat-LoRA/tree/5979d9fac7937fd2f5204e1613fa508253d856e5) | `5979d9fac7937fd2f5204e1613fa508253d856e5` | `d49de2902f3ea5e6889d9489c031ed64694de93d6a77c111d164f83c0dc359df` | 155,110,272 | `minimax-h3-community-license`，见固定 revision 的模型卡 | 是 |
| `Motion_Repair_V2` | [JOKER141/MiniMax-H3-General-Motion-Continuity-Repair](https://huggingface.co/JOKER141/MiniMax-H3-General-Motion-Continuity-Repair/tree/1676b352bb9f62407f76aee2ad55db2f36d04471) | `1676b352bb9f62407f76aee2ad55db2f36d04471` | `edfa0e2858caeba7be9108883f61da8525d3c58af998c94ac7a449d9603d7574` | 155,110,272 | `minimax-h3-community-license`，见固定 revision 的模型卡 | 是 |
| `Crash_Zoom_MinimaxH3_v1` | [作者发布页](https://tensor.art/models/1040465443082504916) | 未核实 | 未核实 | 未核实 | 未核实该文件的完整分发许可证 | 否 |
| `H3_Dutch_Angle_Slider_v1` | 上游待核实（[文件名参考](https://github.com/winchao110/auto-drama-video)） | 未核实 | 仅第三方索引有值，未采作受管 pin | 未核实 | 未核实 | 否 |

后三个 JOKER141 模型卡和环绕模型卡均指向 MiniMax H3 Community License。使用范围沿仓库受管包清单记为 `research`。没有将 `other` 冒称 Apache/MIT。急推的 RunningHub 镜像 API 仅有 `.gitattributes`，缺少权重和许可，不能据此构造下载 URL。后两项在预设事实中标记 `download_managed: false`，支持受管目录与原 `/api/v1/loras/import` 导入。

注意：环绕上游描述的是 FL2VA 训练。本项目本轮依照既定范围仅在 Ref2VA + INT8 挂载；离线图验证不证明该权重在此路线的画面效果。I2VA / FL2VA 与非 INT8 本轮均回退原生 H3，不擅自变更最终路由。

## 实现范围

- 一套事实：沿用 `h3_motion_lora_presets.json` 的 5 组配方 / 6 个权重，deployment 只收录完整 pin；七阶保存 `ShotSpec.motion_lora_preset`，四阶保存现有 `source_span` 覆写。默认 `auto` 不改变旧 ShotSpec 的序列化字节。
- 一处解析与回退：`loras.py` 处理 `auto / none / 5 个显式 ID`、本地发现、只读投影和冻结文件核验；`strategy.py` 保持最终模式与变体投影。缺件、I2VA、FL2VA、W6A8 等非 INT8 情形只给原生回退说明，不添加开拍门禁。
- 一个整备执行者：`h3_motion_loras` 是 OPTIONAL / files_only，复用 `RECONCILE → DOWNLOAD`、既有安装台账与 Worker。不要求安装选择、端口、验证小样或实例重启；不进入 H3 核心依赖。安装结束更新既有 extra_model_paths 配置，包路径与解析、冻结核验同源。只读投影复用已有 stat-keyed SHA 缓存的已验证结果，避免四阶轮询反复全量读权重；Worker 仍复用原冻结文件核验。
- 七阶导演包冻结每镜 Motion LoRA 解析结果；请求冻结具体 LoRA / SHA，旧冻结导演包不因后来安装权重新增挂载。执行沿原图编译和 Worker 校验链。
- 四阶快照保存具体 Motion LoRA、触发后的有效 prompt 与 SHA；原人工 prompt 保留。Worker 从快照复算有效 prompt SHA，使用共享冻结文件核验，再通过 Foundation / `compile_h3_graph` 执行。
- 共享 UI 卡片显示 5 组状态与权重标签，七阶和四阶各嵌入原风格装配区；单镜下拉立即保存；运行态徽标读取冻结快照。Setup 可选卡默认不选。无新增全局生产开关或授权弹窗。
- Setup 请求 schema 扩展同步到既有 Copilot `setup_repair` contract revision 8，并通过原生成器更新合同与知识产物。生成器把 enum 扩展标为 nested schema change；审阅确认此次为添加能力及放宽列表长度后再生成，未增加权限或执行者。

## 验证

### 后端专项 pytest

PASS：新增闭环模块 9 项；最终 Motion LoRA 三模块专项 14 项；既有 LoRA / 模式投影 / 四阶 Worker / Setup / offline E2E 回归通过。导演包冻结后禁止重解析的故障注入验证通过；四阶快照有效 prompt SHA、提交前冻结文件核验及篡改拒绝验证通过。`test_support_copilot_v2.py` 与闭环模块独立复验共 34 项通过。各组有重叠，不累计冒称唯一用例数。

### 后端 8 分片全量

**PASS**：372 文件，收集 4,627 项，4,624 通过、3 项按原条件跳过；8/8 分片退出码 0，无 `FAILED / ERROR` 标记。命令：`run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8 -KeepRuns 100`。最终归档为 `<测试根>/shards-20261207-182414-854/`，耗时 840.2 秒。首轮在运行期间更新了 Copilot 合同产物，3 个 Copilot 模块共 25 项读到旧进程声明与新产物而判 `STALE / CONTRACT_STALE`；固定最终源码后，三个模块独立复验收集 111 项、110 通过、1 项按原条件跳过，退出码 0。最终从新进程完整重跑通过，首轮不冒称全绿。分片 0–7 的退出码均为 `0`，各分片文件数为 `46 / 45 / 47 / 47 / 46 / 47 / 47 / 47`。

### Ruff

`backend/.venv/Scripts/ruff.exe check backend`：PASS。`git diff --check`：PASS。

### npm test

`npm test -- --no-file-parallelism`：PASS，112 文件、593 项。包含新增共享组件、七阶单镜立即保存且保留未保存人工文本、四阶保存入口及运行态冻结徽标的 3 项 UI 测试。页面保持挂载时，从基础配置返回或窗口重新获得焦点会刷新只读卡片；同时挂载的镜单共享一个在途读取。

### npm run build

`npm run build`：PASS（TypeScript + Vite）。保留既有 bundle 体积 warning，不将 warning 冒称构建失败。

### 合同与迁移

两项 Copilot 生成器 `--check`：PASS。隔离 `alembic upgrade head` 与 `alembic check`：PASS，head `f180f0010010`，无新增迁移。所有导入应用的独立检查先设置隔离 `SHINE_DATA_DIR`。

专项测试是离线证据；真实安装、真实 GPU/H3 与艺术效果为 **NOT RUN**。`schemas.py` 位于 `client_review_identity` 源文件集合，本轮未做真实 VLM 正负校准：**未校准**，不复用旧校准宣称当前已校准。

## 工作区交还

仓库根 `.env` 与开工快照 SHA256 均为 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`；不改日常数据目录或运行配方，不启动或重启日常栈。临时数据与日志全部位于本机测试根本轮目录。最终全量的 `bt-*` 由分片脚本自动删除。首轮遗留由 `scripts/clean_test_workspace.py` 的同一执行者按精确本轮目录范围清理，演练与实删一致：首轮删除 5,207,308,873 字节 / 11,099 文件，本轮定向测试和隔离检查删除 419,745,391 字节 / 690 文件，均零错误。原有链接只拆链接、未进入目标；共享 `frontend/node_modules` 仍存在。

本轮清理后仅保留约 0.3 MiB 的本轮日志、上游元数据与配置快照，原有测试根其他历史目录均保留，不以本轮清理冒称全根存量已清空。原有两个未跟踪路径保留；开发验收结束时 HEAD 为开工 SHA，分支为 `main`。后续按用户授权提交本轮改动，提交与推送结果以 Git 记录和交付回执为准。未启动验收栈，没有本轮待停的真实 API / Worker / ComfyUI 栈；日常 UI 实操复验 **NOT RUN**。安装包按要求仅可从已提交树构建，本轮未构建安装包。


## 改动文件摘要

本轮共 39 个文件，下列文件纳入后续用户授权的提交范围（不包含原有未跟踪文件）：

| 分组 | 文件 |
|---|---|
| 后端整备、统一解析与七阶接续 | `backend/shine/api_loras.py`<br>`backend/shine/api_setup.py`<br>`backend/shine/api_streamline.py`<br>`backend/shine/comfy/provider.py`<br>`backend/shine/comfyops/deployment.py`<br>`backend/shine/comfyops/installation_worker.py`<br>`backend/shine/comfyops/loras.py`<br>`backend/shine/comfyops/resource_discovery.py`<br>`backend/shine/comfyops/setup_preparation.py`<br>`backend/shine/comfyops/setup_reconcile.py`<br>`backend/shine/comfyops/setup_summary.py`<br>`backend/shine/director/package.py`<br>`backend/shine/director/prompt_revisions.py`<br>`backend/shine/foundation/h3.py`<br>`backend/shine/schemas.py`<br>`backend/shine/services.py`<br>`backend/shine/strategy.py` |
| 既有 Copilot 合同同步 | `backend/shine/copilot/declarations.py`<br>`backend/shine/support/generated/copilot_contracts.json`<br>`backend/shine/support/knowledge_manifest.json` |
| 四阶持久化、快照与 Worker | `backend/shine/manual4/api/production_routes.py`<br>`backend/shine/manual4/comfy/h3_adapter.py`<br>`backend/shine/manual4/production/service.py`<br>`backend/shine/manual4/prompts/service.py`<br>`backend/shine/manual4/worker.py` |
| 新增离线与 UI 测试 | `backend/tests/test_h3_motion_lora_closed_loop.py`<br>`frontend/src/test/motionLoraPresets.test.tsx` |
| 预设事实与已核实下载清单 | `config/deployment/h3-motion-loras-windows-x64.json`<br>`config/h3_motion_lora_presets.json` |
| 验收报告 | `docs/ACCEPTANCE_20261207_H3_MOTION_LORAS.md` |
| 共享 UI 与七阶 / 四阶入口 | `frontend/src/api.ts`<br>`frontend/src/components/DirectorShootPanel.tsx`<br>`frontend/src/components/SetupCenter.tsx`<br>`frontend/src/components/SetupEnvironmentStatus.tsx`<br>`frontend/src/components/ShotEditors.tsx`<br>`frontend/src/manual4/api/client.ts`<br>`frontend/src/manual4/pages/ScheduleProduceStagePage.tsx`<br>`frontend/src/shared/MotionLoraPresetPanel.tsx`<br>`frontend/src/styles.css` |
