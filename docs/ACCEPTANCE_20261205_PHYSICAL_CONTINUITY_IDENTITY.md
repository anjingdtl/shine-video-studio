# 影视物理真实性与时空连续性验收

日期为 2026-12-05。建设在本机正式仓 `main` 原地进行，开工基线为 `5df33dd48e92e89118b8e41b6c52f53f466dba99`。方案来自文档分支 `05a2d674807bb5bdff41c706a5a66207378d9a67` 的 `docs/plan_20261205_physical_continuity_and_identity_v1.md`，方案分支未合并。

## 实现与架构核查

| 事项 | 唯一事实与裁决 | 原有执行链 |
| --- | --- | --- |
| M1 场景尺度 | `SceneStage` 记载固定地标、区域、群体、距离和接触阶段，`continuity_engine.review_scene_board` 校验。双向录入归为同一对群体的一条距离，摄影景别不改变距离。 | Stage A 固定世界，B1 取景，Stage C 与 `landing_rows` 冻结逐镜快照。 |
| M2 画外状态与身份 | `ShotBlocking.state_changes` 记变化，`TemporalBeat.subjects` 和 `InternalCut.characters` 记作用域。`continuity_engine` 归约镜首和镜末，画外人物在世界里保有状态。 | B1 负责走位，B2 负责表演主体，B3 负责环境音。分块与兼容分镜入口共用裁决和落镜。旧 JSON 缺少可选字段时按原语义解释。 |
| M3 参考与提示词 | `same_scene_cut_source_intents` 沿现有通过任务和媒体 lineage 判定参考。`H3PromptCompiler` 2.20.0 从冻结镜头和 manifest 输出新增世界与主体约束。 | `make_render_request` 和同一 ProductionSeries/Worker 链继续负责 Ref2VA 冻结与执行。旧编译器继续按钉住版本重放。 |
| M3 审片 | 已有 advisory `QCReport` 保留镜头 ID、时间、主体、观察和置信度。审片判断继续从绑定的镜头与媒体证据读取。 | 沿现有语义审片队列记录结果。缺失、失败和低置信度不会改变已通过的生产任务。 |

接手续做修正了远距构图提示覆盖特写、单人身份提示覆盖空镜窗口、双向距离矛盾、同场定场图使用镜末状态而非采样时刻、开镜角色 token 未解析，以及审片报告只留编码而丢失具体观察的问题。定场静帧落在角色移动期间时，沿原有方向空景分支处理。修复了既有 `LLM_FORMAT` 流式完成状态的 `http_status` 兼容，保留显式 `UNKNOWN` 和禁止盲目重发的规则。

原生 Multi-Shot 合并仍是独立方案。当前 `2.20.0` 已用于本轮物理连续性，后续改动须从届时未占用的编译器版本接续。现有 Film Profile、四阶人工输入以及生产图和排产合同继续复用。

## 回归与证据

| 项目 | 结果 |
| --- | --- |
| T01–T08、T10–T13 | 三个物理连续性专项模块覆盖尺度、画外状态、主体作用域、内切、场景参考、语音与旧数据往返。`test_advisory_queue.py` 覆盖缺失、失败和低置信度，保留时间证据且不会重开生产。 |
| T09 | 参考容量、实体绑定、别名和旧源校验沿用既有契约。专项覆盖采样前后的姿态、token、空景回落和旧记录。 |
| 后端最终全量 | `run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8 -KeepRuns 10`，357 个模块，4,506 通过、3 跳过，8 个分片退出码均为 0，无失败或错误标记。归档 `shards-20261205-144501-016`，分片暂存已清理。 |
| 历史编译器 | 与开工基线源码按 27 个版本 × 12 组输入比对，324/324 组 `prompt`、章节与 SHA-256 逐字节一致。另走 `recompile_for_provenance` 验证冻结请求。 |
| Web | `tsc --noEmit`、106 个测试文件的 577 项测试和 Vite 构建通过。Vite 仍提示现有单个大于 500 kB 的产物块。 |
| Ruff、Alembic、Copilot | Ruff 通过。隔离库迁移至 `f180f0010010`，按新 OpenAPI 摘要重新生成并通过两项 `--check`。 |

## 真实 H3 对照

RTX 5080 使用隔离栈 `8165/5215` 和受管 ComfyUI `8265`。基础配置沿原整备入口核验实际节点，H3 下载量为 0。对照沿用已有隔离验收夹具的素材，未取得用户反馈的原视频和冻结请求。固定 H3 Ref2VA INT8 ConvRot、PDD8、`672×384`、24 fps、5 秒目标时长，关闭二采及放大。旧组经既有手工提示词冻结入口使用 `H3PromptCompiler` 的 2.19.0 原文，新组使用正常编译入口。按实际提交图、冻结字节和参考 SHA-256 剔除因动态定场参考改变而失去对照资格的样本。

19 个镜头各有一次真实提交 ACK，成片和台账 SHA-256、实际提交图 SHA-256、输出尺寸及完整解码均一致。8 次 ProductionSeries 交付加上 1 次含源镜的补拍装配，共有 9 段交付样片完整解码。完整系列均 `COMPLETED / RELEASED`，镜头验收为 `pending_review`。规划的远景回切因动态定场图改变，旧组的手工提示词失效并使用了当时的默认编译器。该镜只计入技术验证，另用相同已绑定空景板单独完成回景对照。共有 8 组同参配对与 1 次补拍。只验证了 seed `77`，抽样记录的主机总显存最高为 15,584 MiB。

原大全景版本实际把两位主要人物拍得较近。新版首镜拉宽并呈现远处阵列，抽样仍无法确认两阵按指定远距离分开。初次新版特写在最后约一秒拉远，主体离开了画面。已收紧特写编译，只保留画内人物的站位与画外距离约束。补拍使用同一素材及参数，抽样中的主角留在画内，但镜头仍由全身推至近景，**固定特写未通过**。最终隔离栈的正式编译入口与补拍提示词 SHA-256 完全一致。单镜补拍的单独系列装配报 `DELIVERY_CONTINUITY_SOURCE_NOT_CURRENT`，包含其真实源镜的既有 EDL 装配成功，交付片 `10.021333s`。

单女无内切样本在两版的抽样帧中均保留同一可辨识女性，尾部性别突变未复现。男女内切样本两组都形成硬切，FFmpeg 场景变化检测给出旧版 `2.292s`、新版 `2.500s`，新版对齐计划切点。逐帧图可辨切前女性、切后男性。本轮未完成真实 ASR 校准，无法据此确认中文对白及发声质量。

书房三镜两组都让女性在男主特写中留在画外。回大全景时，旧版仍把她放在书架旁，新版将她放到窗边，男性仍在桌边。新版回景的窗户在画面左侧，起镜的窗户在画面右侧，整套布景的跨镜几何一致性仍待复核。

## 审片校准与交还

VLM/ASR 真机正负校准为 **BLOCKED／未校准**。针对此检出的客户端身份为 `02a2b6c16c9e9a692dc27c22e2d08b7dc0af5ae1c416cd3b8f49cd2ad62baee4`，本轮修改的钉住文件只有 `schemas.py`。隔离栈的现有安装缺少固定 VLM 13 个文件和 ASR 10 个文件，整备预检共需 `12,486,192,230` 字节。旧校准回执未沿用，新审片 revision 和绑定该 revision 的重新冻结制片计划未生成。实拍台账为 VLM `UNAVAILABLE / VLM_ROUTE_NOT_CONFIGURED` 19 条、ASR `UNAVAILABLE / ASR_ROUTE_NOT_CONFIGURED` 19 条。产品审片继续为 advisory，艺术验收仍由用户决定。

最终代码重启隔离栈后 API、Web 和隔离作品 ID 均核对通过。关闭走工作台受管释放入口和 `scripts/stop_shine.py`，端口 `8165`、`5215`、`8265`、`8791` 均已清空，32 条资源租约全部 `RELEASED`。终态账本 `isolation-final-ledger.sqlite` 通过 SQLite `quick_check`。`.env` SHA-256 保持 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`，锁文件哈希一致。日常 API/Web 开工与交还均未启动，日常作品实启未验证。

清理器先演练，再按本轮白名单执行，共清除定向测试和失败分片暂存 `6,776.6 MiB`、隔离数据 `629.3 MiB`，零错误。运行库已移除，证据和清理器命中的少量受保护日志及配置已保留。证据统一位于 `<测试根>\acceptance\20261205-physical-continuity\evidence`，入口为 `ab-final-audit.json`、`ab-refined-audit.json`、`isolation-ledger-audit.json` 和 `wide_close_refined-comparison.jpg`。报告之外的台账、截图、视频和日志均留在本机测试根。

本轮验收收尾时测试根实占 `7,344.6 MiB`，其中本轮验收 `68.2 MiB`。用户授权关停与清理后，通过正式停止器关闭日常栈残留的 supervisor，确认相关端口均空闲。日常库通过 SQLite `quick_check`，11 个作品和 3 条待核对任务保持原样，13,035 条资源租约均已释放。清理器复核并移除两轮旧失败分片的 pytest 暂存，释放 `5,869.6 MiB`，16 份分片日志的 SHA-256 一致。测试根复测实占 `1,475.0 MiB`，明细见本地 `delivery-cleanup-final.json` 和 `delivery-shutdown-host.json`。
