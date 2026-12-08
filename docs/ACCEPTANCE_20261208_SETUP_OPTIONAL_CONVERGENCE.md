# 基础配置可选能力整备反馈与角色二视图收敛

日期：2026-12-08。基线：`main` / `6b0eb6a5401a13f8cb72c23fe5f44b983690a11f`。本轮代码与文档已核对并在 `main` 原检出收敛提交。

## 可选能力下载安装与整备

- Motion LoRA 的资源清单已接入安装器原有的 `CATALOG_CAPABILITIES` 分类。回归实际调用 `_step_download → install_plan → approve_lifecycle_plan → queue_install_attempt`，不再只验证任务入队就声称安装通过；离线测试替换网络执行器，保留真实清单、计划、批准与持久记录。
- MOSS 4步加速、LMS、Motion 等卡片统一调用既有整备入口。提交期间在原卡片显示提示与忙碌按钮；后台接收后读取同一份 `preparation` / `machine_progress`，展示步骤、下载字节与速度；请求或后台任务失败也在原卡片展示原因。连续点击不会重复提交。
- 角标与「②运行」共用 `_capability_verdict`，删除第二套「运行合同已核对但必须真实试镜」判断。LMS 文件、实例与节点齐备即可就绪，不再显示无效整备按钮，不要求额外小样。
- 批量整备保留所选能力和下载量预览，点击现有确认按钮直接提交，删除后续重复的「开始准备」确认块。Motion 缺件体积纳入合计。用户追加整备后，在 Hugging Face 找到另外两项同 SHA-256 权重，补入原受管清单；5 组预设的 6 个权重均走同一安装器。

## 角色二视图定妆照

- 基础配置标题、选择项、能力说明、Copilot 声明与预览统一改为二视图。
- `character_sheet` 能力展示复用 `image` 的环境事实；预览、建任务与执行步骤经同一 `preparation_capabilities` 归并为 `image`，不会因选择两项重复下载或建立第二个执行链。
- 不再将旧五视图的多视角 LoRA 当作二视图的整备前提。旧目录中的多视角权重、核验回执与 LoRA 台账仍保留，历史及场景任务继续通过原对账与导入路径使用。
- 通用生图小样只证明共享生图环境，不借给二视图冒称 `VERIFIED_RENDER`。二视图卡片显示环境 `READY`；旧五视图历史产物的名称与 provenance 保持不变。
- 能力声明通过权威生成器更新，相关 contract revision 从 2 升至 3，移除已不存在的角色 LoRA 门禁声明。

## 自动验证

证据位于 `<测试根>\acceptance\20261208-setup-capabilities\evidence\`，仅本报告入库。

| 检查 | 结果与证据 |
|---|---|
| 故障反例 | 修复前实际安装链复现 `CATALOG_CAPABILITY_UNKNOWN`；H3 / LMS 的角标和运行行不一致，见 `red.log` |
| 后端专项 | 12 个模块 151 项通过；最后的二视图证据隔离修订另跑 22 项通过，见 `targeted-final.log`、`targeted-evidence-fix.log` |
| 后端全量 | 前两轮与最终冻结源码回归均为 375 文件、8/8 分片 exit 0，失败标记 0（最终归档 `<测试根>\shards-20261208-142445-553`，`backend-frozen-source-final-v2.log`）；此前一轮 `shards-20261208-140541-152` 仅 `chunk-7` 的 `test_setup_machine_reuse.py::test_adding_image_evidence_preserves_h3_and_one_instance` 因并发探测本机 `8188` 触发 `PORT_OCCUPIED`，补齐 `host_env._port_bindable` 隔离后单跑 31/31 与 8/8 全量均通过 |
| 前端全量 | 113 文件、602 项通过，含已完成能力卡反馈、三项能力慢请求、重复点击、卡片错误与后台下载失败回显，见 `frontend-frozen-final.log` |
| TypeScript / Vite | `tsc -b && vite build` 通过，见 `frontend-frozen-build.log`；保留既有 bundle 大小提示 |
| Ruff / diff | 最终冻结源码复跑 `ruff check backend`、`git diff --check` 通过 |
| Copilot | 最终冻结源码复跑两个权威生成器的 `--check` 均通过（`actions=40 knowledge=22`） |
| Alembic | 最终冻结源码隔离 `upgrade head` 和 `check` 通过 |

## 浏览器与日常交还

- 通过原启动脚本启动独立端口与独立 DataDir，关闭隔离 Worker，使用真实 Web 与 API 实点 Motion 下载按钮。任务 `setup-83cc52661d5b` 入队，卡片立即显示「整备中 / 等待后台开始」，读取同一个两步骤任务；这是 UI 与入队验证，不是实际权重下载。随后取消该隔离任务并经原停止执行者关停隔离栈。
- 日常入口从仓库外调用 `启动 Shine 工作台.cmd`。API、Web、Worker 恢复运行，原 15 个作品 ID 集合与开工快照一致，`.env` SHA-256 仍为 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`。
- 日常只读核对：LMS 为 `READY`，文件齐备且运行行就绪；角色二视图读取既有生图环境。MOSS 4步和 Motion 仍如实显示未下载的缺件。
- 启动隔离栈时，启动器因新 DataDir 缺依赖回执触发共享前端依赖重装，在 Windows 原生模块占用处中断。这次操作影响了共享依赖树；已按原锁文件从本机 cache 校验并恢复 194 个包，未升级版本；恢复后前端全量和构建通过。隔离栈复用匹配锁文件的原回执后启动成功，日常入口已恢复。
- 清理复用 `scripts/clean_test_workspace.py` 的执行器，并将范围限定为本轮两个目录。演练后实际删除约 525.19 MiB，错误 0；证据与其他轮目录保留，见 `cleanup-scoped-plan.json`、`cleanup-scoped-result.json`。

## 验证边界

- `NOT RUN`：MOSS / LMS / Motion GPU 渲染、二视图 GPU 重生成与人工审片、安装包构建。真实模型下载和整备应以本报告后续日常执行记录为准，不以入队或离线测试冒称完成。
- 已有权重、作品、冻结产物与历史 provenance 未重写；未修改 `client_review_identity` 钉住的客户端、Worker 或审片文件，未复用旧校准宣称本轮真机通过。
- 开工已有的 `.tmp-facts/`、`docs/HANDOFF_20261205_STORYBOARD_BLOCKED.md`、`docs/PLAN_20261208_DIRECTOR_STYLE_INTERNALIZATION.md`、`docs/PLAN_20261208_LOCAL_H3_DIALOGUE_SFX_SEPARATION.md` 保持原样，未纳入本次提交。


## 日常五项整备（用户追加授权，进行中）

- 用户要求将日常工作台的 MOSS 4步、MOSS Base、画面审片、语音核对、H3 Motion 全部下载并整备。通过原日常 Web 多选这五项，一次点击现有确认按钮创建任务 `setup-333f4659190f`，未要求二次确认。初始预览 18.4 GiB；补齐两项 Motion pin 后总资源约 19.0 GiB。
- 全盘文件名搜索覆盖所有可读固定盘：C、D、E、F、G、H、I。仅命中旧测试假文件及旧来源元数据，未将其当成真实模型；系统保留目录权限拒绝如实保留在 `motion-disk-search-errors.log`。
- Hugging Face `Alex995647/loras-minimax-h3` 固定 revision `07b79f96579028828a829f6d52923385a93bff72` 的 LFS 信息与先前取得的原作者元数据一致：Crash 310170000 字节 / `e02937650c695e803f0952a03ecb9d86605074e9e7c7139b2611295b89ac991c`；Dutch 310168728 字节 / `ea8024575c0912df39b139eb9dba5fe52f1a4d5aa4a77f0beb1221eb2d881c3a`。证据 `hf-motion-source.json`、两个 `info.txt`、两个 `metadata.json`；权重不进入仓库或测试目录。
- 修复实跑暴露的 VLM `CATALOG_COMPONENT_CHANGED`：VLM 不再依赖整套旧渲染器 wheels，与 ASR 共用已有 `review_runtime` overlay。注册器只允许同一审片模型在文件与其他身份不变时移除这项过时依赖，记录原审计；真实内容变更仍拒绝，历史安装计划快照保持不变。既有安装 Worker 完成审片权重时调用原 wheels 获取与 overlay 整备器。
- 修复实跑下载反馈：`_active_install_attempt` 使用安装器原有阶段集合，优先读取真正执行的尝试，包含 `DOWNLOADING`，不会拿排队项的 0 字节遮住活下载；详情显示当前文件。`ProgressRecorder` 统计本次新增字节，断点续传不再将旧字节算成即时网络速度。
- 追加专项：6 模块 79 项通过，`targeted-review-motion.log`；进度与安装恢复 3 模块 45 项通过，`targeted-live-progress.log`。
- 实际安装回执、每次进度及最终状态：`daily-all-downloads-latest.json`、`daily-download-monitor.jsonl`。完成结果待本机安装结束后填写，当前不声明五项全部 READY。

### 已完成的日常执行记录

- 语音核对安装尝试 `1b01aff1-bd8b-4d7d-8905-9fffd7b2162d` 达到 `FILES_VERIFIED_PENDING_RUNTIME`，原摘要投影为 `READY`；审片共用的 overlay 已由原安装 Worker 从固定 wheels 整备。日常实例 CPython 3.13.11 实际导入 `qwen_asr`、`transformers`（4.57.6）、`tokenizers`、`lmformatenforcer`、`interegular` 全部成功（exit 0），见 `daily-review-imports.log`。这证明整备与 import，不冒充真实 ASR 推理或模型审片校准。
- 中间一轮后端回归在源码变动期间运行，旧 `ProgressRecorder` 与随后加载的新 installation Worker 的参数不匹配，5 项失败；该轮不作为最终验收。定位后按原清理执行者仅删除其 basetemp 5237523092 字节，保留 8 个分片日志，错误 0；随后冻结源码跑 `shards-20261208-140541-152` 仅 `chunk-7` 暴露 `test_setup_machine_reuse.py` 缺少 `host_env._port_bindable` 隔离，补齐并按原清理执行者删除该轮 basetemp 5239431336 字节（保留日志，错误 0）后，最终 8 分片全绿通过。证据 `cleanup-failed-run-plan.json`、`cleanup-failed-run-result.json`、`cleanup-failed-run-v2-plan.json`、`cleanup-failed-run-v2-result.json`、`backend-frozen-source-final-v2.log`。
