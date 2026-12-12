# Shine MV Studio 歌词时间对齐与演唱者绑定建设方案 V1.0

> 日期：2026-12-12  
> 结论：**可以改造，建议按“本地分析给建议、创作者确定演唱归属、既有 MV 链路执行”的范围建设。**  
> 文档性质：建设方案与技术可行性评估；不代表已经实现、已经安装新模型或完成真机验收。  
> 代码基线：`main`，`e07b5c91b5bb700ee97732d1fc5172ae366a349d`，并核对了当前工作区可见源码。  
> 规范依据：仓库 `AGENTS.md`；本方案不得成为第二套产品门禁。

## 1. 评估结论与建设边界

### 1.1 可实施范围

现有项目具备母带不可变版本、以解码样本为时钟的 MV 时间轴、后台 Worker、全局资源租约、H3 编译器和原母带封装能力，无需另建产品、数据库或渲染链。

推荐采用以下组合：

1. 继续保留现有 `ffmpeg_energy_v1`，提供快速波形和节奏参考。
2. 将 `python-audio-separator` 作为本地分析用的人声分离 adapter。
3. 复用已有 Qwen ASR 及 ForcedAligner SDK 框架，补齐模型整备、分块与 MV 调用。
4. 使用 3D-Speaker 的 CAM++ 提取声纹候选，首期重点支持独唱和交替演唱。
5. 在原 MV 时间轴内保存用户采用的歌词时间、声部和画面角色方案。
6. 由现有 `H3PromptCompiler.compile_mv` 输出具体人物的演唱指令；原母带继续负责音频驱动和最终交付。

**工程可行性较高，歌唱音频的自动判断质量需要专项验证。** 两者必须分别验收。

### 1.2 不能直接承诺的能力

| 能力 | 本期裁定 |
| --- | --- |
| 中文歌词逐字、逐句起止时间建议 | 建设并量化实测；用户可修正 |
| 独唱、轮唱中“同一个歌手”的聚类 | 建设候选与试听映射；不当作绝对身份 |
| 女低音、男高音识别 | 不建立“音高推性别”规则；以声纹候选和人工听辨处理 |
| 同一句内换人 | 数据与界面必须支持；算法采用短窗口候选，不能整句强行归一 |
| 男女同时唱、主唱叠和声、多人齐唱 | 首期支持多声部人工标注与不确定提示；不承诺全自动拆出每个人 |
| 从角色照片判断歌手 | 不支持；照片只能用于用户选择画面角色 |
| 角色配音与歌手自动对应 | 仅当参考音确属同一真实演唱者时才可能有参考价值；否则由用户映射 |
| 毫秒级时间戳等于逐帧口型正确 | 不成立；时间坐标、演唱归属与 H3 口型表现分开验收 |
| 70 秒 ASR 曾耗时约 12 秒，整条管线也只需 12 秒 | 不成立；分离、对齐、声纹都需独立测量 |
| 不增加人工审核也能准确处理所有合唱 | 无现有证据支持，不纳入首期完成定义 |

本方案的目标是减少归属判断错误和重复手工对时，使不确定处可以快速听辨、修正、一次采用。系统不应将不确定的建议写成确定的创作事实。

### 1.3 本次调研的实际范围

本次完成附件阅读、源码与既有报告核对、上游公开源码和模型元数据查询。没有读取日常作品数据库或媒体，没有执行 ASR、分离、声纹、H3，没有安装依赖或下载模型。

开工时已有以下改动，均为本次之前的工作，本方案不覆盖、不提交：

- 已修改：`backend/shine/asset_center/character_sheet.py`。
- 已修改：`backend/shine/h3/compiler.py`。
- 已修改：`backend/shine/mv/service.py`。
- 未跟踪：`docs/ACCEPTANCE_20261212_MV_VOICE_ATTRIBUTION.md`。
- 未跟踪：`docs/handoff-mv-voice-attribution.md`。

未来实施前重新检查工作区，以上清单只说明本次调研时的状态。

收尾时还观察到同期工作使 `backend/shine/mv/__init__.py` 出现未提交变化，MV compiler 标识由 `1.2.0` 调整为 `1.3.0`。本次没有修改该文件；后续功能必须以实施时已确定的版本为基础，选择下一个未使用的 revision，不占用或改写其他工作的版本。

## 2. 当前代码事实与缺口

以下定位以函数和类型为准；后续行号变化不影响定位。

| 环节 | 当前事实与源码入口 | 本次需要补齐的内容 |
| --- | --- | --- |
| MV 业务存储 | [mv/models.py](../backend/shine/mv/models.py)：全部位于同一 `shine.db` | 扩展已有实体，不再建音频分析数据库 |
| 母带导入 | [mv/service.py](../backend/shine/mv/service.py)：`import_music_master` 保存母带并同步运行轻分析 | 重模型任务落库后由 Worker 领取，不放在上传 HTTP 请求内 |
| 轻分析 | [mv/analysis.py](../backend/shine/mv/analysis.py)：`analyze_music_master` 输出能量、候选静音、节拍、段落 | 保留；不能把能量低谷解释成已证实的无人演唱 |
| LRC | 同文件 `parse_lrc_lyrics` 主要输出起点、文本与 advisory 来源 | 补结束时间、词位置、有效性和偏移语义；不能把下一句起点直接当句尾 |
| 纯文本歌词 | `MVProject.lyrics_text` 可保存；当前没有自动逐句对齐 | 加入文本原文、规范化映射、ASR 草稿及对齐候选 |
| 歌词更新 | `update_mv_settings` 仅保存歌词，并不重新生成分析 | 同一排队执行者处理新输入；旧结果不得被误当当前分析 |
| 分析读取 | `propose_mv_arrangement` 与 overview 目前按母带及创建时间选分析 | 同读当前输入身份匹配的结果，拒绝跨歌词版本误用 |
| 自动排片 | `propose_mv_arrangement` 默认取第一张视觉参考，并默认生成 singing | 让已采用的声部时间线参与建议；取消用第一张参考代表所有歌手的推断 |
| 角色引用 | `MVSegment.reference_bindings_json` 记录 asset / library version | 明确歌手簇到具体资产的用户映射；不持久化 `<Picture N>` 当角色 ID |
| ASR 审片 | [local_review_server.py](../scripts/local_review_server.py) 有 CPU ASR 路径，speaker 为 `UNKNOWN` | 不是现成的 MV 对齐服务，不应直接改成多用途常驻服务 |
| ForcedAligner | [voiceops/local_sdk.py](../backend/shine/voiceops/local_sdk.py)、[sdk_child.py](../backend/shine/voiceops/sdk_child.py) 已有 `align` adapter | 是可复用基础；尚无 MV 生产集成和本轮实测 |
| SDK 合同 | [voiceops/runtime_config.py](../backend/shine/voiceops/runtime_config.py)、[sdk_runtime.py](../backend/shine/voiceops/sdk_runtime.py) 管角色解释器和子进程 | 现有执行偏 GPU，子进程限中文、120 秒音频、8000 字符等；需兼容扩展 |
| 后台任务 | [models.py](../backend/shine/models.py)：`AgentTaskRecord` 已有 request identity、state_version、lease owner | 用现有台账承载音频分析工作，不新建竞争队列 |
| Worker | [worker.py](../backend/shine/worker.py)：`run_configured_once` / `_run_configured_once` 推进各任务 | 追加一种任务 handler，复用领取、心跳、停止和公平调度 |
| 演唱 prompt | [h3/compiler.py](../backend/shine/h3/compiler.py)：`compile_mv` 主要使用泛指 “The performer” | 新编译器版本接收明确角色及声部区间，避免所有人被要求一起唱 |
| 候选有效性 | `_CandidateScope.verdict` 被 overview、采纳、接续和交付共同使用 | 新制片事实纳入这一处比较，不建立“声部验收门” |
| 驱动和交付 | [mv/timeline.py](../backend/shine/mv/timeline.py)：`slice_driving_audio`；[mv/delivery.py](../backend/shine/mv/delivery.py)：`mux_mv_with_master` | 继续使用母带；分析人声不得替换驱动轨或成片轨 |

[既有声部归属报告](ACCEPTANCE_20261212_MV_VOICE_ATTRIBUTION.md) §11 记录了低音被误归给另一角色、和声未让对应画面角色演唱等问题。该报告对“低音就是男声”的纠正可作为回归依据；其中本机 READY、耗时和具体成片现状均是该轮记录，本次没有实时复核。

## 3. 对附件技术建议的核实与修订

### 3.1 可以采用的部分

- “先降低伴奏干扰，再对齐歌词和提取声纹”的方向合理。
- Qwen ASR 与 Qwen ForcedAligner 属于同一 SDK 体系，可以复用部分已整备运行时。
- 用户给出歌词时可直接对齐；没有歌词时可先转写。
- 歌手 A / B 到画面角色的顶部映射，有助于减少逐镜重复操作。
- 干声仅作分析派生，原母带保留为唯一时钟和交付音轨，符合现有 MV 架构。

### 3.2 必须修改的表述

| 附件表述 | 核实后的建设口径 |
| --- | --- |
| ForcedAligner 是 ASR 已有能力，装了 ASR 就能直接用 | SDK 可共用，模型独立；需登记并整备 ForcedAligner 权重和实际执行配置 |
| 权重约 1.2 GB | 本次官方模型元数据的主权重为 1,835,544,544 字节，约 1.84 GB / 1.71 GiB；另有配置和运行时 |
| 最长 5 分钟意味着歌曲均可一次精准完成 | 上游描述的是最多 5 分钟语音对齐；歌唱长拖音、合唱和长歌需要实测与分块 |
| ASR 支持的语种都能对齐 | 两者语种范围不同；对齐前按 ForcedAligner 的支持范围选择，不静默翻译歌词 |
| 人声分离得到“干净单人干声” | 常见 Vocals 是多个声部之和，也可能含混响和乐器泄漏 |
| 一句歌词必然属于一个人 | 一句可换人、交叠或齐唱；需独立的声部区间表示 |
| 余弦聚类会自动得到 Chorus | 聚类只能提供相似性；同时多人发声不是“第三位歌手” |
| 声纹可以精确决定男主女主 | 声纹用于同一声音的候选比较，画面角色对应仍是创作选择 |
| 3D-Speaker 不需要任何鉴权，完全替代 pyannote | 仅取 embedding 可以避免整套 diarization；其可选 overlap 分支仍调用 pyannote 并要求 token |
| 引用 `run_video.sh` 直接处理母带 | 本业务是纯音频；应审计 embedding / `run_audio.sh`，不能照搬音视频人脸路线 |
| Python 包和模型都是 MIT / Apache，所以全部可直接分发 | 源码、依赖、具体 checkpoint、配置和可选组件分别登记许可；不把包的许可当作所有权重的许可 |
| 直接加进 backend 的 uv 依赖，没有环境冲突 | 上游依赖涉及 torch、NumPy、ONNX 和原生包；需锁版本并复用工作台受管 overlay |
| “几秒完成”“绝不占用 H3 显存” | 必须实测；GPU 分离也需租约。正确目标是串行占用并有释放证明 |

依据：[Qwen 官方说明](https://github.com/QwenLM/Qwen3-ASR)、[ForcedAligner 实现](https://github.com/QwenLM/Qwen3-ASR/blob/7c6daf77a2421100f5fb066495372c00129d39ff/qwen_asr/inference/qwen3_forced_aligner.py)、[官方权重文件信息](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/blob/c7cbfc2048c462b0d63a45797104fc9db3ad62b7/model.safetensors)、[separator 依赖定义](https://github.com/nomadkaraoke/python-audio-separator/blob/3f93d6c8751347da3e1d8a2e63897cc18fb8a636/pyproject.toml)、[3D-Speaker 纯音频脚本](https://github.com/modelscope/3D-Speaker/blob/065629c313eaf1a01c65c640c46d77e61e9607b4/egs/3dspeaker/speaker-diarization/run_audio.sh)。

## 4. 产品范围与不可变原则

### 4.1 首期必做

- 自动给出歌词逐字或逐词对齐结果，并聚合为用户可编辑的逐句时间。
- 提供声纹簇试听、簇级角色映射、句内区间拆分、多声部标注与单句覆盖。
- 支持“歌手在画外，画中人物不唱”的合法导演方案。
- 将采用的时间与演唱方案纳入原时间轴 revision 和冻结任务。
- 在同一 overview 返回错配建议，让排片、编译、候选和交付的依据一致。
- 无模型、失败、低置信度、未采用时仍可手动排片和拍摄。
- 缓存、取消、崩溃恢复、并发编辑、项目锁释放和删除均纳入既有管理链。

### 4.2 首期不纳入

- 从同一条混合人声中可靠地自动分离任意数量歌手。
- 歌手真人身份识别、性别推断、照片音色匹配。
- 改写歌词、克隆歌手、变声、替换母带或自动生成音色主资产。
- 新增播放器、第五制作阶段、另一套调度系统或另一套运行时服务。
- 逐音素面部驱动、独立 lip-sync 模型、H3 生成音轨修补母带。
- 将本功能顺带扩展为字幕烧录系统；若未来导出歌词字幕，应消费同一采用时间线，不能另算时码。

### 4.3 对现有规范的遵守

1. 基础配置是唯一环境整备口；音频增强是可选能力，不影响 Ref2VA 的 READY。
2. 主动分析默认执行已选择的本地流程，不增加文本发送许可、分析确认和额外小样门票。
3. 用户“采用此声部方案”是实质创作决定，可以一次完成全歌映射与保存；不得再附加多层审批。
4. 用户锁定的镜头、当前候选和历史成片不得因后台分析完成被自动修改。
5. 所有分析音频、embedding 和参考声音留本机；本期没有云端音频分析路径。
6. 不以文件名、上传顺序、性别标签或 `<Picture N>` 作为人物权威身份。
7. 本次交付仅为方案；不触发对既有作品的重拍、修复或重新采纳。

## 5. 目标链路及唯一职责

```mermaid
flowchart TD
    A[不可变原母带与可选歌词] --> B[现有轻分析与同一后台任务台账]
    B --> C[受管子进程分离分析用 Vocals]
    C --> D[已有歌词或 ASR 草稿]
    D --> E[ForcedAligner 与母带样本坐标映射]
    C --> F[短窗口声纹与歌手簇候选]
    E --> G[同一份分析建议]
    F --> G
    G --> H[原排片页试听 修正 映射并采用]
    H --> I[新 MVTimelineRevision]
    I --> J[现有 compile_mv 与冻结任务]
    J --> K[现有 Worker 与本地 H3]
    K --> L[视频候选与原母带交付]
    A --> L
```

| 事项 | 唯一事实或执行位置 |
| --- | --- |
| 音频时间 | `MVMusicMaster` 的解码样本坐标 |
| 后台任务状态与领取 | `AgentTaskRecord`，由现有 resident Worker 驱动 |
| 模型候选结果 | `MVMusicAnalysis`，按完整输入身份关联 |
| 用户采用的歌词与声部 | 当前 `MVTimelineRevision.music_performance_json`，新业务字段 |
| 用户的画面表演决定 | `MVSegment.performance_plan_json`，与音频客观归属区分 |
| 分析写入及采用 | `mv/service.py` 的同一组服务函数 |
| 角色身份解析 | 原素材资产 UUID / library version；涉及项目角色时复用 `entity_id` 解析 |
| 声画冲突建议 | `mv/service.py` 内一个纯函数投影，所有调用方复用 |
| H3 标签与演唱合同 | `H3PromptCompiler.compile_mv` |
| 候选是否当前有效 | `_CandidateScope.verdict` |
| 本机模型资源 | `ResourceScheduler` 与已有受管子进程生命周期 |
| 最终音轨 | 既有 `mux_mv_with_master`，只读所选原母带 |

允许新增算法模块以分离职责；不允许算法模块自己建队列、开 HTTP 服务、批准角色绑定或写主素材。

## 6. 数据与版本设计

以下是拟实施合同，字段尚未加入代码。生产状态继续使用既有状态集合，不新增“已对齐才可生产”等门禁态。

### 6.1 后台任务：复用 AgentTaskRecord

使用一个明确角色，例如 `role_id="mv_audio_analysis"`，每次请求一条持久任务。

输入身份至少包括：

- `project_id`、`master_id`、母带权威 SHA-256、解码样本数与采样率。
- 歌词原文 SHA-256、歌词来源和语言。
- 当前选择的分离、ASR、对齐、embedding 模型 revision。
- adapter 版本、参数、分块策略、运行时锁摘要。
- 本次启用的分析步骤集合。

`request_identity` 使用既有唯一索引实现幂等。相同身份返回已有任务；重做一次失败尝试通过既有尝试/任务机制表达，不删除旧身份伪装成第一次。

进度、阶段 checkpoint、子进程身份、结果摘要放入现有 `trace`；领取、心跳与回写使用 `state_version + lease_owner`。不另加一张同步状态表。

### 6.2 机器建议：扩展 MVMusicAnalysis

保留现有波形、能量和 LRC 字段，建议追加：

| 字段 | 用途 |
| --- | --- |
| `source_task_id` | 指向已有任务；同一成功输出不重复入库 |
| `input_sha256` | 完整输入身份摘要，避免仅凭母带选错分析 |
| `schema_version` | 新结果合同版本；老行按旧结构读取 |
| `report_json` | 原始对齐、歌词映射、声部候选、簇摘要、各步骤实际结果 |
| `derived_artifacts_json` | 派生路径、哈希、样本映射和缓存引用 |

一个任务完成后形成一个不可变结果版本。中间结果通过任务 checkpoint 保存；不反复覆盖已完成分析。

如果分离失败，但轻分析或母带 ASR 成功，可以保存部分结果；逐步骤如实记录 `not_run / failed / completed` 及原因。这些是分析证据，不是新的生产状态。界面不能把分析行的 `READY` 解释成“演唱归属已确认”或“H3 已验收”。

### 6.3 采用事实：扩展 MVTimelineRevision

增加可空 `music_performance_json`，让用户采用的全歌声部方案与镜头安排一起版本化。该字段包含：

- `schema_version`、母带 SHA-256、来源分析 ID、歌词原文及规范化映射。
- `lyric_lines`：稳定 line ID、文本原文位置、词列表及样本起止。
- `vocal_spans`：稳定 span ID、样本区间、零个或多个 singer ID、主唱/和声/齐唱等音乐角色。
- `singer_cast_map`：歌手簇到用户所选画面角色/资产引用的映射。
- 每项人工覆盖的来源、采用人、采用时间及审计关联。

`lyric_lines` 和 `vocal_spans` 是两个维度：一句歌词可横跨多个演唱区间，一个演唱区间也可包含无词哼唱。不能把 singer ID 只挂在歌词行上。

后台模型输出始终留在 analysis。用户采用时才复制必要事实进入新的 timeline revision。它是生产所用唯一采用版本，不再另建“冻结声部表”和“角色绑定总表”。

项目级 `lyrics_text` 继续是输入草稿；采用后的生产歌词读取 timeline 快照。修改草稿不改写已冻结任务。

### 6.4 镜头表演：扩展 MVSegment

增加可空 `performance_plan_json`，只保存创作意图：

- 哪些已绑定视觉角色在画面中。
- 哪些角色在本段哪个区间表演演唱。
- 哪些是听众、舞者或叙事人物。
- 哪些声音设为画外演唱。
- 明确的用户区间覆盖及其来源。

音频中谁在唱，与画面里谁要动嘴，不是同一事实。例如歌手 A 持续演唱，导演可以安排无人空镜或另一角色的叙事表演。

角色绑定引用真实 UUID。请求级 `<Picture N>` 只由 compiler 根据 manifest 生成。已有 `entity_id` 可用时沿用；只有精确资产 UUID 时也可由用户明确选择，不从 tags 猜人。

### 6.5 最低结果示例

以下数值和 ID 均为合成示意；区间使用半开样本坐标，示例采样率为 48000 Hz。

```json
{
  "schema_version": "mv.music-performance/1",
  "sample_rate": 48000,
  "lyric_lines": [
    {
      "line_id": "line-001",
      "text": "示例歌词",
      "start_sample": 480000,
      "end_sample": 672000,
      "origin": "forced_alignment"
    }
  ],
  "vocal_spans": [
    {
      "span_id": "vocal-001",
      "start_sample": 480000,
      "end_sample": 600000,
      "singer_ids": ["singer-a"],
      "vocal_role": "lead",
      "origin": "user_adopted"
    },
    {
      "span_id": "vocal-002",
      "start_sample": 600000,
      "end_sample": 672000,
      "singer_ids": ["singer-a", "singer-b"],
      "vocal_role": "overlap",
      "origin": "user_corrected"
    }
  ]
}
```

机器无法确认时必须允许 singer 列表为空，并记录“不确定”原因。空列表不能自动解释为器乐间奏；只有有依据的无人声判断或用户标注才表示非演唱。

### 6.6 冻结与失效

- `_freeze_run_jobs` 将本镜相关的采用区间、画面表演计划、角色引用及其摘要写入既有 `production_facts_json`。
- 新字段加入 `_segment_production_facts`、事实标签与 `_CandidateScope.changed_facts`；所有消费方复用原 verdict。
- 全歌分析 hash 只作 provenance；候选比较使用“本镜实际相关事实”，不能因修正另一句而让全歌候选过期。
- 原先没有新字段的历史任务保持 legacy 语义；一旦用户给该镜明确采用了新方案，不能因为旧快照缺字段就比较成完全相同。
- 本镜方案变化时，旧候选由既有 verdict 归为 `superseded`；用户可按原入口明确重新采纳。
- 只有音乐区间、帧映射或真实接续依赖破坏时，按既有规则处理技术无效。
- 后台分析完成不改采用事实、不自动切候选、不自动重拍。

## 7. 时间坐标与歌词对齐

### 7.1 原母带仍是唯一时钟

定义：

- 原母带采样率 `R`，解码样本数 `N`。
- 每个区间为 `[start_sample, end_sample)`，满足 `0 <= start < end <= N`。
- 内部样本边界到视频帧的映射继续使用 `sample_to_frame`。
- 总帧数继续使用 `total_video_frames` 的向上取整。

**歌词时码不吸附到 H3 的 `17k+5` 帧格。** 该帧格约束物理生成长度；歌词时码先落母带样本，再由原映射投影到显示帧。逐词独立吸附会移动唱词和累积误差。

### 7.2 分析派生的坐标映射

每条分析派生需记录：

- 来源母带 SHA、分析采样率、声道、输出样本数。
- 母带区间、重采样有理数比例、实际前导 padding 和分离延迟。
- 分块编号、该块全局起点、输入裁片范围、保留区间。
- 分离器与 FFmpeg 参数、版本及派生 SHA。

对齐器返回的秒数先按明确取整规则转换为分析样本，再沿记录的映射回到母带样本。不得依赖多次浮点加减来拼接整曲。

分离器若引入延迟，应在真实测试中测量并记录，不能自动把输出拉伸到母带时长假装同步。无法可靠估计偏移时，标为需要人工对时；旧手动功能仍可用。

### 7.3 歌词输入规则

优先级：

1. 已被用户采用的精确歌词和人工时间修正。
2. 本次用户提供的纯文本或 LRC。
3. ASR 生成的待采用歌词草稿。

保存原文与字符位置；去标点、拆字和语种 tokenization 必须保留反向映射，不静默改字、翻译或重排副歌。

LRC 处理需覆盖 offset、多时间标签、重复歌词、元数据行、越界和异常时间。只有起点的 LRC 是定位锚点，不足以证明句尾；重复句每次实际演唱均需独立 occurrence ID。

用户歌词与音频不符时，允许部分匹配并指出缺词、多词和跳段。ForcedAligner 即使输出了时间，也不能证明文字在该处真实出现。

### 7.4 词到句的聚合

- 使用原始行及字符 offset 聚合词，不用 ASR 标点任意重新定义用户歌词行。
- 句首取本句首个有效 token 起点，句尾取最后有效 token 终点；保留字词级原始输出供复核。
- 长拖音末尾可能超出 token 边界，需结合声音区间给出延长建议，不自动延长到下一句。
- 保留换气、短应和、无词哼唱和背景人声；不能把它们作为“没有歌词所以没有演唱”。
- 零时长、逆序、越界和异常堆叠是结果质量问题，标注对应句，不能随意修改数值制造合格输出。

### 7.5 长歌与分块

上游语音模型的单次限制不是产品歌曲长度限制。建议初始分块目标 60–90 秒，实际值由配置与实测确定，必须满足当前 SDK 的 120 秒及文本大小合同；不为 MV 直接放大所有旧调用限制。

采用有重叠的音频窗口，并给每块分配对应歌词范围：

- 有 LRC 时，以可靠锚点分配；先检查 offset 和行序。
- 无 LRC 时，可先按音频窗口 ASR，建立全局文本位置候选，再匹配用户歌词。
- 每块保存全局 offset，重叠部分按全局字符位置和时间去重。
- 重复副歌必须结合局部锚点和序号，不能仅按相同文字去重。
- 对不上时保留不确定区间；禁止把整首歌词反复喂入每个窗口后强行拼接。

## 8. 人声、声纹与“谁在唱”

### 8.1 人声分离

`python-audio-separator` 仅输出分析用 Vocals。首期只选一个经过 Windows 验证的配方，不同时默认下载多种分离模型。

P0 首选候选明确为 `KimberleyJSN/melbandroformer` 的 `MelBandRoformer.ckpt`，固定模型 revision 见 §17。separator 注册表使用文件别名 `vocals_mel_band_roformer.ckpt`，配套 `vocals_mel_band_roformer.yaml`；本次查得两处权重声明的 SHA 相同。候选主权重约 913 MB，模型元数据声明 MIT，但配套配置、加载方式和 Windows 实际表现仍需 P0 验证。

这是已明确文件的研究候选，不是本机可用或最终安装配方的声明。若需要换模型，必须重新记录来源、许可、参数及效果，不能只改一个泛称。来源：[模型页](https://huggingface.co/KimberleyJSN/melbandroformer)、[separator 固定注册表](https://github.com/nomadkaraoke/python-audio-separator/blob/3f93d6c8751347da3e1d8a2e63897cc18fb8a636/audio_separator/models.json)。

分离产生的混响、乐器泄漏或和声混合须保存为质量说明。允许试听母带与人声，默认播放仍是原母带。

### 8.2 声纹提取

首选 CAM++ common 作为较小的 embedding 候选；ERes2NetV2 作为评估备选。首期不同时集成两个生产后端。

处理顺序：

1. 从 Vocals 建立短时间窗候选，并结合歌词起止与声音活动迹象。
2. 采用约 1.5–3 秒的有效声纹窗口作为初始实验值，长句可分多个窗；步长、最短有效声音长度在 P0 校准。
3. 16 kHz 音频经与 checkpoint 匹配的 FBank、归一化等前处理提取 embedding。
4. 过滤无效、能量不足、严重泄漏窗口；保留拒判原因。
5. 在单人主导区间建立簇原型，再计算其余窗口的相似度、第一第二候选差距及稳定性。
6. 输出“歌手 A / B / 不确定”候选；A / B 不附带男女含义。

CAM++ 的输入前处理、维数和权重必须配套，不能用同名模型替换而仍复用旧阈值。ONNX 可作为部署形式，但需验证导出动态轴与 PyTorch 结果一致；不能只因上游有 ONNX 示例就声称 Windows ONNX 已验收。

依据：[3D-Speaker embedding 实现](https://github.com/modelscope/3D-Speaker/blob/065629c313eaf1a01c65c640c46d77e61e9607b4/speakerlab/bin/infer_sv.py)、[ONNX 示例](https://github.com/modelscope/3D-Speaker/blob/065629c313eaf1a01c65c640c46d77e61e9607b4/runtime/onnxruntime/README.md)、[CAM++ 模型说明](https://huggingface.co/funasr/campplus/blob/e4b6ede7ce16997aff4ae69fbca1f0175e2afede/README.md)。

### 8.3 聚类与角色映射

- 不默认固定为两位歌手；独唱不能因音区变化被强拆成两个角色。
- 允许用户拆分、合并簇并试听代表片段；重跑后的簇 ID 是新的分析身份。
- 旧映射可通过代表区间交集提出迁移建议，不可仅凭新旧都叫 Singer_A 自动沿用。
- 一个画面角色可映射多个簇，例如同一歌手因音色变化被机器拆簇。
- 一个簇也允许按区间映射到不同画面角色，或设为画外演唱。
- 用户只需一次采用整份可见映射；不逐句增加重复确认。

### 8.4 参考声音锚定

参考声音只是候选来源，须先确认其确实能代表歌曲里的声音：

- 用户主动选择已批准的声音素材，或在本曲中选一段“这是 A”的清晰区间。
- 同曲清晰演唱片段通常更符合当前音频条件，可作为推荐交互。
- 项目角色的 TTS/克隆音色与实际歌曲歌手可能完全不同，不应自动拿来绑定。
- 保存引用资产版本、SHA 和具体区间，不能因为映射操作批准新声音主素材。
- 相似度不是概率，不显示未经校准的“99% 是某人”。

### 8.5 重叠与句内换人

Vocals 的单个 embedding 可能是多人的混合，不能将它硬塞给最相似的一个簇。

首期策略：

- 数据和编辑器支持同一时间多个 singer ID、主唱、和声和齐唱。
- 对窗口内快速变动、多候选接近或与簇原型均不匹配的区间，提示需要试听。
- 短窗口只能帮助发现句内变化；短于有效声纹窗口的应和不能凭一次 embedding 确认。
- 检测到可疑重叠不等于已经识别重叠中的所有人。
- 没有经过歌唱校准的 overlap detector 时，不能将“未检测到重叠”显示成“确定单人”。
- 首期重叠归属由用户听辨采用；任意多人自动分离留到后续专项研究。

### 8.6 人声活动与器乐间奏

歌词间隙、低能量和 ASR 空输出均不能单独证明无人唱。

首期复用分离输出和轻量音频特征给出“可能有人声”的候选；长拖音、哼唱和器乐泄漏进入专项样本集。若 P0 证明现有特征不足，优先保留不确定并让用户标注，不强塞未经验证的第四个默认模型。

只有用户确认或已校准证据支持的无人声区间，才用于“此处可能更适合 narrative / dance / plate”的建议。它始终是导演建议，不阻止 singing。

## 9. 运行时、整备与资源控制

### 9.1 采用受管 Python adapter 路线

本期建议：**复用已有受管 SDK 子进程和 overlay，不向 FastAPI 主进程塞入整套 ML 依赖。**

理由：

- backend 当前是 Python 3.12 的轻服务环境，torch / separator 不在其普通依赖中。
- 已有 `SDKProcessLoader` 和一次性子进程，可复用解释器身份、输入合同和退出证据。
- ComfyUI 节点虽可能本机存在，但工作台没有对应配方与来源钉住；桥接它们会扩大本次范围。
- 社区 REST 包装服务不是必要依赖，不再启动另一个端口和常驻调度器。

现有 Qwen SDK 的调用和输出解析尽量保留；只将本次确需的设备、分块输入和阶段 adapter 扩展到同一执行框架。若需抽出共用的 stdlib 角色合同，所有角色表改为同读一处，不复制新的 roles / methods / versions 映射。

### 9.2 现有 adapter 的真实限制

`sdk_child.py` 当前有 GPU 可用性和预算检查，并固定 CUDA；中文、120 秒音频、8000 字符和请求大小限制也需要考虑。

因此：

- 不能直接把当前 `QwenLocalVoiceProvider.align` 描述成“现成 CPU 对齐”。
- 为 MV 明确配置 CPU ASR / align 执行方式，旧 design / clone 的默认和合同保持兼容。
- 设备、dtype 和线程参数来自基础配置登记的运行时；CPU dtype 需实测，不继承 GPU BF16 假设。
- 不为了 MV 放宽所有 voice 调用的语言、音频和文本上限；由调用方分块满足合同。
- separator 和 embedding 作为同一受管阶段框架的 adapter，不能各自再起一套通用 shell 执行器。
- 不在任务执行时 `pip install`、自动拉最新模型或通过 Hub 下载缺件。

### 9.3 可选能力的整备

在现有基础配置的可选音频能力中登记一个用户可理解的增强包：**歌词对时与演唱者建议**。

包含分离、ForcedAligner 和 embedding；已存在并且身份匹配的 ASR 权重和 runtime 就地复用。文件清单、URL、大小、SHA、许可和 adapter revision 通过现有安装 Worker 执行。

- 未启用时零额外模型下载，不影响 H3 和原有 MV 制作。
- 安装缺件只在基础配置呈现；MV 仍能手工编辑，不增加能力审核表或灰掉生产按钮。
- 已整备可用时导入母带自动排队；缺件时保留轻分析，并给一个前往基础配置的说明。
- 不默认生成测试小样作为环境 READY 前提。
- 模型与 overlay 落点遵循 `AGENTS.md` §2；不复制到测试目录、backend venv 或项目缓存。
- 新包的固定下载量和磁盘量在 P0 清单确定后填写，不能沿用附件的估计值。

### 9.4 串行与释放

即使选择 CPU，所有本机 ML 阶段仍服从现有本机模型串行规则，不靠“CPU 不用显卡”绕过全局调度。

每个阶段：

1. Worker 在认领前只读查看同一资源台账，忙时保留排队。
2. 通过 `ResourceScheduler` 获取同一租约；不得靠多次申请制造大量 RELEASED 行。
3. 在有身份记录的受管子进程执行一个有界阶段或分块。
4. 输出先写临时文件，校验后原子提交 checkpoint。
5. 证明该子进程及其受管后代已退出、资源确已释放，再归还租约。
6. 返回 Worker tick，给 H3 和其他任务公平推进机会。

CPU 路线目标是减少 CUDA 使用，不承诺零 RAM 或零等待。GPU 分离可以采用，但仍必须排队、限额并先释放后拍摄。

现有 `SDKProcessLoader` 具备 PID/birth 和原始进程句柄处理，但不能据此声称它已经覆盖所有 Job Object 停止语义。实施时应接入既有 `owned_process` / 统一停止链，核对后代进程归属；无网络端口的子进程不虚构端口证明。释放不明时保留身份供对账，不能仅凭 `empty_cache()` 或固定等待释放租约。

### 9.5 Worker 入口和生命周期

音频分析是预处理，不依赖 H3 运行时 READY。其 handler 应进入现有 Worker 的 pre-runtime 有界工作推进位置；不能只放在 `_run_configured_once` 的 H3 配置裁决之后，导致缺视频运行时连歌词也不能分析。

同时需要：

- 有界阶段、分块和 CPU 线程预算，避免整首长歌饿死其他队列。
- 关闭页面后任务继续，停止 Worker 后不得继续偷偷启动下一块。
- 显式停止、项目释放锁、删除项目均识别此类子进程和任务。
- 崩溃后先核对现有子进程与 checkpoint，确认退出后才重算未完成本地步骤。
- 有完整且身份匹配的已存结果时直接续用，不再运行模型。
- 本地确定性重算不等于允许重发外部请求；LLM / H3 的 UNKNOWN 规则保持原样。

### 9.6 文件与缓存归属

生产派生放在既有 MV 项目域中，例如 `<当前数据目录>/mv/<project_id>/analysis/<input_sha256>/`，由既有路径解析器管理；模型始终在规范模型/受管包位置。

派生清单必须纳入 `output_layout._referenced_paths` 等现有归属枚举，覆盖迁移、项目删除、保留和缓存清理。不得只在 trace 里记绝对路径而让清理器看不见。

默认保留采用方案、来源参数和摘要；大型 Vocals、embedding 矩阵按现有清理策略管理。当前运行、被采用分析和未知归属文件不得被后台清理。测试输入、cache、临时结果和日志仅落 `<测试根>`；若复用代码仍使用默认 TEMP，需要本次调用显式指定目录，不照搬旧缺口。

## 10. API 与内部接口

### 10.1 最小 API 扩展

所有路由继续位于 `/api/v1/mv`，复用环回、本机动作保护、Session 和 `mv/service.py`。

| 路由 | 行为 |
| --- | --- |
| 现有 `POST /projects/{id}/master` | 保存母带与轻分析；增强能力已启用可用时，在同一事务登记分析任务，不等待重模型 |
| 现有 `PATCH /projects/{id}/settings` | 保存歌词草稿；保存后调用同一排队服务，不能每个输入字符触发模型 |
| 新增 `POST /projects/{id}/analysis` | 唯一的分析请求入口；手动重新分析和自动排队均调用同一服务 |
| 现有 `GET /projects/{id}/overview` | 返回同一任务进度、当前输入匹配的建议、采用版本及逐镜声画建议 |
| 现有 `PUT /projects/{id}/timeline` | 一次保存镜头、采用歌词、簇映射及单句修正，产生新 revision |
| 现有 `POST .../timeline/propose` | 读取同一采用事实提出排片；未采用的模型推断必须显式标为建议 |
| 现有 `POST .../timeline/apply-proposal` | 复用原采用入口，保护用户锁定片段 |
| 现有 `POST .../runs` | 使用当前采用事实冻结请求，不等待音频模型、不检查“对齐已通过” |
| 现有 project release-locks / Worker stop | 复用原控制链取消分析、停止有归属的子进程 |

新增分析入口是原来不存在的分析任务操作，不是绕过生产阻滞的第二条开拍链。取消当前分析可由该操作的明确 command 和现有任务控制服务承接；不要为分离、ASR、对齐、声纹各开一组按钮和队列。

### 10.2 分析请求合同

请求至少携带 `master_id`、`expected_master_sha256`、歌词输入摘要及幂等标识。模型、解释器和目录来自基础配置，不接受浏览器提交任意模型路径、URL、shell 或 Python 参数。

服务端生成完整输入身份；客户端摘要只用于检测页面是否过期，不能替代服务端计算。

- 接受后返回 `202`、task ID 和 overview。
- 相同输入返回同一任务，不重复计算。
- 页面已切母带时具名拒绝旧页面请求。
- 输入更新后，旧任务即使完成也只成为旧输入的历史分析；不能覆盖新母带的当前建议。
- 多人或双标签页并发请求由既有唯一索引和短事务处理，不能只靠前端禁用按钮。

### 10.3 时间轴保存合同

在原 save body 中兼容增加：

- `expected_master_sha256`，与原 `expected_revision_no` 一起防止串版。
- `music_performance`，省略表示沿用；显式清除需由用户表达，不能被老客户端空默认值误删。
- 每段的 `performance_plan`。

必须在原时间轴写事务中统一处理并发和 revision；不能先保存歌手映射、再保存镜头，留下半份采用结果。

新 Pydantic 字段需显式声明，不能让现有 `extra="ignore"` 静默丢掉表演计划。旧客户端省略新字段时继续可用。缺省、空对象与显式清除的含义需要分别测试。

### 10.4 建议的内部职责

名称可按实施代码规范微调，但责任只保留一份：

- `queue_mv_audio_analysis`：快照输入、幂等排队。
- `advance_mv_audio_analysis`：由 resident Worker 推进有界阶段。
- `current_mv_analysis`：按完整输入身份选择当前建议，overview 和 propose 同用。
- `resolve_mv_performance`：从已采用时间线与本镜导演决定生成表演投影。
- `mv_performance_advice`：对同一投影产生 advisory 提示。
- `save_timeline_segments`：继续作为采用和写入的唯一入口。
- `_segment_production_facts` / `_CandidateScope.verdict`：继续裁决候选变化。

算法模块仅返回结构化结果，例如 `mv/lyrics_alignment.py`、`mv/singer_analysis.py`；持久化与审批不得散落在这些模块中。

## 11. 四阶段界面与用户流程

保留现有四阶段，不新增专门“音频审核”阶段。

### 11.1 ① 音乐与创意

用户上传歌曲后立即看到母带信息、波形和试听。轻分析结束即可进入排片。

增强分析的进度使用一条简短说明，例如：

> 已生成波形；正在对齐歌词。你可以继续排片。

歌词输入保持一个文本区。已有精确歌词时直接对齐；未填写时展示 ASR 草稿，并保留“这是识别建议”的来源。不自动覆盖用户已输入的文本。

分析失败时展示可读原因和“仍可手动排片”。不出现多层环境审核卡，也不把“模型未装”显示成作品不可拍摄。

### 11.2 ② 音乐导演与排片

复用原母带播放器和时间轴，在同一处展示：

- 每行歌词的起止时间、试听按钮、歌手标签和来源。
- 主唱与和声的重叠区间；不确定区间有文字说明，不能只靠颜色。
- 时间修正、行内拆分、声部多选及“画外演唱”。
- 上方少量歌手簇卡片：代表片段试听、角色缩略图和映射选择。
- 一个主操作：“采用并保存到排片”。

歌词列表可按播放位置滚动；定位始终由原母带时钟驱动，不另维护一个会漂移的 audio 元素。

“全局生效”仅指当前采用方案中没有单句覆盖的相关区间；不得覆盖已经锁定的镜头或用户明确写出的单句映射。采用前在原保存反馈中列出影响范围，而非再增加一个批准弹窗。

缩略图复用现有素材选择与放大预览，提供清晰选中态、键盘和读屏标签；在明暗主题和窄屏中保持可操作。

### 11.3 ③ MV 独立制片

每段显示“画面表演：角色甲唱，角色乙听；另有画外和声”等简短投影，数据来自服务端。

分析尚未完成、未安装或未采用，不阻止开拍。选择了 singing 但没有精确声部方案时，沿用用户导演 prompt 和现有行为，同时明确精度未确认，不编造角色归属。

重拍仍经原入口。用户采用新声部事实后，旧候选的变化由原 verdict 展示；不新增“歌手匹配通过”徽章或另一套可拍判定。

### 11.4 ④ 成片与交付

继续播放原母带与静音视频，复核起唱、换人、和声和间奏。

保留声音归属与口型人工问题记录；成片技术完成不等于人工满意。原母带哈希、解码样本、视频帧数和交付证据沿用既有链路。

## 12. 排片建议与 H3 编译

### 12.1 同一处产生声画建议

将检查实现为 `mv_performance_advice` 的 advisory 投影，overview、排片建议和冻结请求说明复用；Worker 不再重复审计一遍。

| 情况 | 建议行为 |
| --- | --- |
| 已确认 A 演唱，画面只有绑定 B 且计划 B 对口型 | 提示区间及角色不符，建议修正或设为画外演唱 |
| 已确认器乐间奏，镜头选择 singing | 建议改为 narrative / dance / plate；保留导演选择 |
| 同时 A+B 演唱，计划只让 A 可见 | 允许；明确 B 是画外或未分配，不能自动强迫 B 入镜 |
| 单段内 A 切换到 B | 给出按时间分配演唱或在换人处切镜的建议 |
| 没有采用的归属或判断不确定 | 提示未确认，不拒绝保存或开拍 |
| 用户导演正文与结构化角色分工矛盾 | 指明冲突区间与正文，用户编辑；不得静默重写锁定文字 |

原有错误码用于实际数据损坏、无引用、非法区间或并发过期；音乐建议本身不新增 HTTP 409 生产门禁。

### 12.2 编译器唯一出口

扩展 `H3PromptCompiler.compile_mv` 的可选结构化表演输入。新行为发布为下一个未使用的 MV compiler revision，不能原地改变已经发布版本。

编译时：

- 先按本次 reference manifest 将稳定角色引用解析成请求内 `<Picture N>` 等标签。
- 有采用分工时使用明确人物，替代含糊的 “The performer” 全局要求。
- 主唱、听众、画外演唱、同唱和短应和按粗粒度乐句区间表述。
- 不把完整歌词转成短剧 `<d>` 台词，也不生成密集逐帧口部指令。
- 用户正文保留原文，结构化合同和正文冲突时只反馈，不自动润色锁定内容。
- 没有新表演输入时兼容原 MV 合同，七阶与四阶短剧编译行为不受影响。

本模块的 MV 引用形态以现有 compiler 实际输出为准，不能直接把附件中的“女主 <Subject 1>”写死进数据库或 prompt。

### 12.3 预热、钉住续写与时间局部化

歌词/声部使用母带坐标；H3 表演指令需要投影到本镜实际物理生成窗口。

必须复用已经冻结的 `trim_start_frame`、音频切片起点、前导 padding 和帧率映射，不能只用“全局歌词秒数减镜头开始秒数”。`latent_hold` 和 `internal_cut` 都可能包含预热区，前一镜的帧格补齐也影响钉住区域。

对于钉住保留的画面，prompt 不能让已经保留的潜变量重新换一个人物唱。若用户希望在该位置换人、换构图，应在原排片中选择合适的 CUT / 接续方式；系统只提出建议，不能自动替换其选定策略。

保持以下现行行为：

- 默认 `latent_hold` 及末尾 39 帧潜变量保留语义。
- `video_context`、`internal_cut` 和 `independent` 的用户选择。
- 已退役的 `tail_context` / `last_frame` 不因本功能恢复。
- `plan_mv_render_window`、context windows、母带裁片和 trim 只有现有一套裁决。

### 12.4 驱动音频不切换

首期仍用完整母带的对应片段作为 H3 audio lock / guide。分离出的 Vocals 只作分析和试听。

如果未来证明人声单独驱动有收益，必须另做配方、同步与质量试验；本方案不自动把驱动音频改为人声，更不让分离结果进入最终音轨。

## 13. 异常、并发与迁移

### 13.1 失败处置

| 情况 | 数据与用户行为 |
| --- | --- |
| 分离未安装 | 保存轻分析；可手工制作，基础配置可补齐 |
| 分离失败或残留伴奏明显 | 记录失败；可使用已声明的母带 ASR / 对齐路线作为候选，并展示实际输入来源 |
| 用户给错歌词 | 标明不匹配区间；不强行生成全歌“准确对齐” |
| 对齐器未提供置信度 | 不伪造概率；用可解释的异常、覆盖率和人工来源说明 |
| 声纹聚类不稳定 | 保留不确定，可试听、合并或手工标注 |
| overlap 未知 | 不误标成确定单唱，不丢弃可能的第二声部 |
| 歌曲更换或歌词编辑 | 新输入形成新分析；采用与冻结任务不原地变更 |
| 页签切换或关闭 | Worker 继续；页面重开读取同一 task 与 overview |
| 用户停止 Worker | 停受管子进程，保留 checkpoint 与身份，不再启动后续阶段 |
| Worker 崩溃且子进程还活着 | 先按原归属/租约机制核对；不能抢占重算 |
| 文件已完成、数据库未完成 | 核对任务、输入与产物摘要后恢复提交，不再次推理 |
| 文件丢失或哈希不符 | 不使用该缓存；允许明确重建本地分析，保留旧记录 |
| 两次同时采用 | 原 timeline revision 冲突处理，后提交者刷新后决定 |
| 项目删除或输出迁移 | 复用既有锁释放及文件归属执行者，不整棵粗删目录 |

“允许母带候选路线”属于事先明确的分析计划和来源记录，不是生产变体静默降级。若所选模型或设备不可用，不自动下载替代 checkpoint 或切换到云端。

### 13.2 Alembic 与旧项目

建议本次使用一个增量 migration：

- 只增加上述可空字段、必要索引和外键。
- 旧项目不回填伪造歌词或歌手。
- 不修改历史 `production_facts_json`、编译器版本、旧 job prompt 或成片。
- 没有新字段的作品保持原操作体验；用户主动采用增强方案后才进入新合同。
- overview 与 TypeScript 类型给出可读缺省，面板不能因字段缺失崩溃。
- downgrade 或程序回退前需防止删除仍被任务/采用快照引用的新数据；正常恢复优先版本回退和保留数据，不重写历史。

### 13.3 锁与提交边界

模型运行不持有 SQLite 写事务。短事务只用于领取、心跳、checkpoint 和采用。

任务恢复必须区分：

1. 纯本地、已证明子进程退出的未完成计算。
2. 已存在可核验结果的收尾。
3. 存在未知进程或未知外部提交的情况。

只有第一类可以按既有恢复策略重算；第二类消费已有结果；第三类保留对账，不借本功能取消 UNKNOWN 的保护。

## 14. 文件级建设清单

| 文件或模块 | 拟改动 |
| --- | --- |
| `backend/shine/mv/models.py` | 分析 provenance、timeline 采用方案、segment 表演计划的兼容字段 |
| `backend/alembic/versions/` | 可空字段和必要约束的增量 migration |
| `backend/shine/mv/analysis.py` | 保留轻分析，扩展 LRC 原文映射及增强结果合同 |
| 拟新增 `mv/lyrics_alignment.py` | 分块、文本 occurrence、词句聚合、样本映射；不负责排队 |
| 拟新增 `mv/singer_analysis.py` | embedding 窗口、聚类、拒判和多声部候选；不批准身份 |
| 拟新增 `mv/audio_analysis.py` | 现有任务台账上的阶段推进 handler，不另建调度器 |
| `backend/shine/mv/service.py` | 排队、当前结果选择、一次采用、表演投影、建议、冻结事实与 candidate verdict 集成 |
| `backend/shine/mv/api.py` | 一个分析任务入口与现有 body 扩展 |
| `backend/shine/voiceops/runtime_config.py` / `sdk_runtime.py` / `sdk_child.py` | 复用受管执行，增加本次所需 adapter 与明确 CPU 配置，保持旧角色兼容 |
| `backend/shine/comfyops/review_runtime.py` 及现有部署/安装模块 | 可复用 overlay 与可选能力整备；依赖冲突在此解决 |
| `config/deployment/` | 源码、模型和 wheel 的钉住清单、许可来源、下载/磁盘信息 |
| `backend/shine/worker.py` | pre-runtime 阶段推进与公平调度；不改 H3 状态机语义 |
| 既有停止/项目锁释放模块 | 接纳同一任务的受管子进程身份与取消意图 |
| `backend/shine/media/output_layout.py` | 派生文件归属、迁移与删除引用枚举 |
| `backend/shine/h3/compiler.py`、`mv/__init__.py` | 新 MV compiler revision 的结构化演唱合同 |
| `frontend/src/mv/api.ts` | 兼容结果、采用方案与表演投影类型 |
| `frontend/src/mv/MVStudioApp.tsx` / `mv.css` | 歌词试听、簇映射、逐区间修正及同一保存操作 |
| `AGENTS.md` 对应登记项 | 实施稳定后登记唯一结果、采用和执行位置，不追加日期事故章节 |
| `docs/` | 上游审计补充、实施报告、分层验收与未验证项 |

`AGENTS_HISTORY.md` 保持只读。不借此任务重构四阶、七阶、素材中心或整个审片系统。

## 15. 分阶段实施与退出条件

以下是实施顺序，不表示本次已获实施授权。工程投入初步按 **15–25 个有效工作日**评估；取决于 Windows 依赖组合、歌唱样本质量和真实 H3 验收速度，P0 后重估，不作为交付日期承诺。

| 阶段 | 建设内容 | 必须交付与退出条件 |
| --- | --- | --- |
| P0 选型与真机可行性小实验 | 审计固定模型/依赖；合法隔离样本；比较母带与 Vocals；CPU 对齐和 embedding；分离设备测量 | 实际命令、输入摘要、模型版本、耗时/内存/偏移、失败记录；确定一个可部署分离配方；明确自动化适用范围 |
| P1 版本与时间合同 | migration、输入身份、词句 occurrence、样本映射、采用结构 | 旧数据可读；长歌分块和重复副歌不串位；不产生平行事实表 |
| P2 后台与整备 | 同一任务台账、handler、SDK adapter、可选包、资源与停止 | 关页继续；重启不重复完成步骤；H3 忙时排队；明确停止后无新子进程 |
| P3 歌词与声部算法 | 对齐、声纹窗口、聚类、不确定和人工多声部 | 非重叠轮唱的候选达到校准目标；无法确认时不硬分配 |
| P4 UI 与一次采用 | 原四阶段中的试听、映射、修正与保存 | 一次簇映射影响相关句；单句覆盖和锁定不被覆盖；明暗/窄屏/键盘可用 |
| P5 编译与候选联动 | 明确人物、局部时间、预热映射、新 revision、原 verdict | 局部修正只影响相关制片事实；无新增生产 gate；旧版本重放保持稳定 |
| P6 全链路与交付 | 真模型样本、浏览器实操、H3、母带交付、回归与清理 | 分层验收有证据，列出所有未验证项；若发布，另按原打包流程完成 |

P0 若发现 CAM++ 在目标歌唱样本上明显不稳定，仍可先交付歌词对齐和人工声部映射；自动声纹只能保留实验性建议。必须明确缩小范围，不能在名称上仍声称完成“准确自动分离所有歌手”。

P0 的模型许可、Windows 可安装性或进程释放无法解决时，暂停对应自动化部分的上线；原手动 MV 和已有 READY 不因此停用。

## 16. 测试与验收

### 16.1 分层报告口径

| 层次 | 能证明什么 | 不能替代什么 |
| --- | --- | --- |
| 纯算法 / 合同测试 | 坐标、文本位置、版本和序列化正确 | 模型会不会对齐歌曲 |
| 隔离 API / Worker / mock 测试 | 幂等、恢复、采用、停止及 UI 数据流 | 真实声纹效果和 H3 口型 |
| 真实音频模型测试 | 指定样本上的时间与声部候选质量 | 未见歌曲或任意多人重叠效果 |
| 浏览器真实操作 | 上传、试听、修正、采用和刷新可用 | H3 是否遵守人物演唱分工 |
| 真实 H3 测试 | 当前配置和指定短 MV 的可执行性及表现 | 全类型歌曲的完整接受 |
| 人工带声审片 | 谁在唱、谁动嘴、拖音与和声的感受 | 无人工复核的自动通过 |

报告分别填写 `PASS / FAIL / PARTIAL / NOT RUN / BLOCKED / NEEDS_REVIEW`，不得用单一总 PASS 掩盖未运行层次。

### 16.2 必要自动化用例

| 主题 | 关键用例 |
| --- | --- |
| LRC | offset、多标签、元数据、重复句、超界、不合法时间、只有起点无句尾 |
| 规范化 | 中文标点、空白、中英混合；原文不变且 token 可回溯 |
| 对齐异常 | 漏词、多词、逆序、零时长、拖音、长静音、纯器乐、哼唱 |
| 分块 | 超 5 分钟、重复副歌、块间重叠、恰好在块边界起唱与换人 |
| 时间 | 44.1 / 48 / 96 kHz、有理帧率、尾差、重采样 offset、分离延迟 |
| 歌手 | 独唱跨音区、轮唱、句内换人、短应和、两人重叠、多人齐唱、不确定 |
| 参考音 | 同曲锚点、无关 TTS、错误角色引用、模型/前处理版本改变 |
| 幂等并发 | 双点击、双页签、同身份请求、旧母带页面、晚完成任务不覆盖新结果 |
| 采用 | 全局映射、单句覆盖、锁定保护、一次事务、旧客户端省略新字段 |
| 候选 | 相关事实变更 superseded；无关句修改仍 current；旧快照缺字段不假装已采用新合同 |
| 接续 | latent_hold / internal_cut 局部时间、实际 trim、上游 pad 与已保留区域 |
| 生命周期 | 关页、停止、崩溃后子进程存活、退出证明缺失、checkpoint 已存在 |
| 文件归属 | 缓存命中/损坏、删除与迁移、junction 边界、共享模型不被复制或删除 |
| 隐私 | 不上传音频、embedding 或参考音；无任意路径/URL/命令注入 |

禁止用调高容差或改变错误样本的预期来制造通过。真实重叠音频即使被拒判，也不能在测试中当成正确单人归属。

### 16.3 模型效果样本与指标

建议准备至少 12 首有权使用的音频：

- 4 首独唱，覆盖低音女声、高音男声、长拖音和强伴奏。
- 4 首交替对唱，包含句内换人和很短的应和。
- 2 首主唱叠和声或齐唱。
- 2 首包含 rap、无词哼唱、长器乐或不同录音条件的边界样本。
- 其中至少一首超过 5 分钟，用于分析分块；不要求整首渲染视频。

另将历史报告中“低音误换人”和“副歌和声漏表演”转成经过用户确认的回归标注。使用历史媒体前仍需按未来实施授权选取样本，本次不读取该作品。

由人工听辨制作真值，主唱/和声/未知分别记录。阈值开发集与最终保留测试集分开，同曲声音片段不能在锚点与评估中形成未披露的数据泄漏。

初始工程目标如下，P0 后允许根据真实数据提出调整，但必须公开理由和原指标，不在测试后悄悄更换口径：

| 指标 | 初始目标与计算口径 |
| --- | --- |
| 逐句时间误差 | 非重叠且歌词匹配句，首尾分别统计绝对误差；中位数不高于 150 ms、P90 不高于 300 ms；排除项单独计数 |
| 自动对齐覆盖率 | 同时报告有效对齐句数 / 全部句数、异常句和人工修正比例，不能只报成功句误差 |
| 声纹候选准确率 | 非重叠人工真值窗口中，自动接受候选的准确率目标不低于 95%，同时报告自动覆盖率 |
| 声纹自动覆盖 | 目标至少覆盖 70% 的可评估非重叠演唱时长；其余允许未知，防止全拒判获得虚高准确率 |
| 不确定与重叠 | 分别报告识别、漏检与错误单人归属；本期不设置“自动分离所有人”的达标声明 |
| 性能 | 记录冷/热启动、阶段耗时、整曲耗时、RTF、峰值 RAM / VRAM 和缓存磁盘；P0 前不承诺固定秒数 |
| 资源释放 | 阶段结束后无所属存活子进程，无未解释的活动租约；真实停止和异常恢复均测试 |

余弦阈值、聚类阈值和 top-1 / top-2 差距必须由目标歌唱样本校准。上表是开发验收目标，不是运行时用户门票，也不是目前已实现的精度。

### 16.4 真实浏览器与 H3 验收

至少完成两条短 MV 的真实流程：

1. 独唱：含器乐前奏、明显起唱、长拖音和结束间奏。
2. 轮唱：至少两次换人、一个短应和，并有一处人工标注的重叠/和声。

均通过可见 Web UI 完成导入、分析、试听、映射、修正、一次采用、开拍和交付；不能只靠直接改库或脚本手工喂任务。

复核：

- 错误簇可修正，修改后刷新/重开仍在。
- 只有相关片段被判为版本变化；真实接续下游按已有依赖处理。
- 人物分工在实际编译文本、reference manifest 和冻结事实中一致。
- 起唱、换人、停唱、和声逐区间带声检查；不能仅靠 contact sheet。
- 提示词正确但模型仍错误动嘴时，记为 H3 表现问题，不冒充工程已保证口型。
- 分离轨没有进入 H3 驱动和交付；母带权威哈希、音频解码样本及整片帧数核验通过。
- 旧成片未覆盖、未重写；新成片仍保留人工审片结论。

### 16.5 关联回归与校准义务

实施改代码后，先跑定向用例，再按仓库流程完成全量，不以定向结果代替全仓结果。

已存在且应纳入的相关文件：

- `test_mv_m1_driver.py`、`test_mv_m2_pipeline.py`、`test_mv_master_authority.py`。
- `test_mv_concurrency_idempotency.py`。
- `test_mv_closeout_p101_av_sync.py` 至相应 p205 lifecycle 系列。
- `test_mv_latent_hold_continuity.py`、`test_mv_continuity_retirement.py`、`test_mv_exposure_untouched.py`。
- `test_sdk_role_process.py`、`test_setup_voice_readiness.py`、`test_review_runtime_preparation.py`。
- `test_offline_e2e.py`，修改 Worker 后必须运行。
- 前端 `frontend/src/test/mvStudio.test.tsx`；新增用例应覆盖实际行为，不只镜像组件实现。

后端全量只走 `run_backend_shards.ps1 -WorkRoot <测试根>` 的 8 分片；前端沿用 `npx vitest run --no-file-parallelism`、TypeScript 检查和 build。Ruff、Alembic 和相关契约生成器 `--check` 按 `AGENTS.md` 执行，生成器导入应用前先隔离 DataDir。

**本方案预期会改到 `shine/worker.py`，它属于 `client_review_identity` 的钉住文件。** 因此实施交付需要真实 VLM 正负校准、新 review revision 和重新冻结制片计划；未完成时必须记录“未校准”，不能复用旧证据。不得为躲避这一义务改成新的常驻 Worker。

本次只是文档，不执行上述代码回归或校准，也不声称它们已通过。

## 17. 上游钉住与许可审计清单

### 17.1 本次查询到的 revision

以下为 2026-12-12 查询时的公开仓库/模型元数据；是研究基线，不等于已准入安装包。

| 对象 | revision / 文件事实 | 用途 |
| --- | --- | --- |
| Qwen3-ASR 源码 | `7c6daf77a2421100f5fb066495372c00129d39ff`；pyproject 标识 `qwen-asr 0.0.6` | ASR / ForcedAligner API 与依赖核对 |
| python-audio-separator | `3f93d6c8751347da3e1d8a2e63897cc18fb8a636`；pyproject 标识 `0.49.1` | 分离 adapter 候选，不代表建议直接追最新依赖 |
| 3D-Speaker | `065629c313eaf1a01c65c640c46d77e61e9607b4` | 声纹、前处理与 ONNX 实现参考 |
| Qwen3-ForcedAligner-0.6B | `c7cbfc2048c462b0d63a45797104fc9db3ad62b7` | 官方模型候选 |
| funasr/campplus | `e4b6ede7ce16997aff4ae69fbca1f0175e2afede` | 有许可声明的 CAM++ 权重候选，需核对架构兼容 |
| KimberleyJSN/melbandroformer | `ac9b0614ab3cd7f77219e18ba494dfd93956c348` | 分离主权重候选，模型元数据声明 MIT，尚未完成 Windows 配方准入 |

模型主文件元数据：

| 文件 | 字节数 | 上游声明 SHA-256 |
| --- | ---: | --- |
| ForcedAligner `model.safetensors` | 1,835,544,544 | `47831d0e82f96b20e9034dba01a075ee06436654719f6a68289e49f1b65ce0e7` |
| CAM++ `campplus_cn_common.bin` | 28,036,335 | `3388cf5fd3493c9ac9c69851d8e7a8badcfb4f3dc631020c4961371646d5ada8` |
| MelBand `MelBandRoformer.ckpt` | 913,106,900 | `87201f4d31afb5bc79993230fc49446918425574db48c01c405e44f365c7559e` |

这里的 SHA 来自上游 LFS/文件元数据，本次没有下载权重逐字节核验。完整模型包还包括配置、tokenizer / processor 或特征处理参数；不得按上表三个主文件就声称完整可运行。

separator 同一 revision 的校验清单还声明配套 `vocals_mel_band_roformer.yaml` 的 SHA 为 `b958b29c8f7195f0d86bee6759a33980db675c4ecaf2fcaa80fa125828e6cd38`，并声明上述权重别名具有同一权重 SHA。配置的实际字节、许可与 adapter 兼容性需在 P0 安装审计中核对。[固定校验清单](https://github.com/nomadkaraoke/python-audio-separator/blob/3f93d6c8751347da3e1d8a2e63897cc18fb8a636/audio_separator/model-checksums.json)。

在现有 ASR 可就地复用的前提下，这三个候选主权重合计约 2.78 GB；这是新增主权重的研究预算，不含配置、wheel、overlay、下载缓存和分析音频，不是完整安装占盘承诺。

元数据来源：[ForcedAligner API](https://huggingface.co/api/models/Qwen/Qwen3-ForcedAligner-0.6B?blobs=true)、[CAM++ API](https://huggingface.co/api/models/funasr/campplus?blobs=true)、[MelBand API](https://huggingface.co/api/models/KimberleyJSN/melbandroformer?blobs=true)。代码 revision 分别来自对应仓库的公开 commits API。

### 17.2 许可与依赖

- Qwen3-ASR 仓库、3D-Speaker 仓库声明 Apache-2.0；python-audio-separator 仓库声明 MIT。保留对应版权、NOTICE 和使用说明。[Qwen 仓库](https://github.com/QwenLM/Qwen3-ASR)、[3D-Speaker 仓库](https://github.com/modelscope/3D-Speaker)、[separator 仓库](https://github.com/nomadkaraoke/python-audio-separator)。
- 官方 ForcedAligner 和上述 CAM++ 候选模型卡声明 Apache-2.0；这不自动覆盖其他发布者的 checkpoint。[ForcedAligner 模型卡](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B)、[CAM++ 固定模型卡](https://huggingface.co/funasr/campplus/blob/e4b6ede7ce16997aff4ae69fbca1f0175e2afede/README.md)。
- 分离 checkpoint 必须单独登记许可、原作者、原始发布页、配置与 SHA；目前尚未完成具体 checkpoint 的准入。
- 不复制 GPL 节点进主项目；不因为 wrapper 是 MIT 就忽略其可选组件许可。
- 不默认引入 gated overlap 模型、token、REST wrapper 或第三方运行服务。
- 安装包不捆绑权重；通过既有受控安装器在用户启用后下载。

本次所见 Qwen 依赖固定 `transformers==4.57.6`、`accelerate==1.12.0`；separator 依赖包含 NumPy、torch、ONNX 及平台相关包。P0 必须结合当前受管解释器 ABI 和 overlay 锁做完整解析，不能把两个上游 pyproject 直接拼进 backend 依赖。[Qwen 依赖](https://github.com/QwenLM/Qwen3-ASR/blob/7c6daf77a2421100f5fb066495372c00129d39ff/pyproject.toml)、[separator 依赖](https://github.com/nomadkaraoke/python-audio-separator/blob/3f93d6c8751347da3e1d8a2e63897cc18fb8a636/pyproject.toml)。

## 18. 主要风险与处置

| 风险 | 处置与交付边界 |
| --- | --- |
| 音区/唱法变化使同一歌手分裂成多簇 | 多窗口原型、同曲锚点、合并操作；拒绝以 F0 推性别 |
| 混合 Vocals 中两人被聚成“第三人” | 不从聚类结果自动宣称 Chorus；允许重叠、不确定与人工多人映射 |
| 长拖音、重复副歌造成时间串位 | 保留 occurrence / 字符位置、局部锚点与分块 offset，专项听辨 |
| 分离损伤辅音或引入时延 | 母带对照、记录派生输入与偏移；异常结果不冒充精确 |
| 模型候选正确，H3 仍不按角色动嘴 | 带声人工审片，保留模型表现限制；不归为时间轴算法通过 |
| 对口型以外的道具/手部错误 | 仍属现有艺术审片范围，本功能不能保证话筒数量或手部结构 |
| 安装依赖或 ABI 冲突 | 受管 overlay、固定 wheel 与 Windows 实测；不修改共享依赖制造“安装成功” |
| CPU 方案耗时过长 | 分块与缓存，实测后配置；GPU 方案必须串行租约 |
| 后台完成覆盖用户改动 | 完整输入身份、新 revision、短事务；建议与采用分离 |
| 全歌 hash 导致不必要重拍 | 使用本镜相关事实比较；原 verdict 决定候选，不新增 stale 同步字段 |
| 进程未退出却归还租约 | 复用受管生命周期，保留身份和对账，不固定睡眠假释放 |
| 新字段未纳入文件归属 | 修改同一引用枚举，测试迁移与删除，不整棵删除作品目录 |
| 改 Worker 影响审片身份 | 真实重校准并更新 revision；缺证据明确写未校准 |

## 19. 完成定义与本次交付状态

### 19.1 后续建设完成清单

- [ ] P0 已固定一个可分发的分离配方和一套实际可安装的 Windows 运行时。
- [ ] 母带、歌词、模型、adapter、参数和派生文件可完整追溯。
- [ ] 歌词原文不变，逐句/逐词时间映射到原母带样本。
- [ ] 独唱、轮唱、句内换人、多声部与未知均能表达和人工修正。
- [ ] 簇映射一次采用，单句覆盖、锁定和历史作品受到保护。
- [ ] 已采用事实写入原 timeline revision，H3 使用原 compiler / Worker / GPU 租约。
- [ ] 局部修改通过原 candidate verdict 生效，不误伤无关片段。
- [ ] 没有新增分析就绪门禁，没有分析失败导致手动制作不可用。
- [ ] 停止、取消、崩溃恢复、项目锁释放、迁移与删除均有真实证据。
- [ ] 模型效果、真实浏览器、真实 H3、人工审片和技术交付分别报告。
- [ ] 必要全量回归和真实 VLM 重校准完成，或明确列出未完成项。
- [ ] 证据留在 `<测试根>/acceptance/<轮次>/evidence/`，只将 MD 报告入库。
- [ ] 若需要发布，从已提交树构建并验证安装包；提交和 push 另按用户授权。

### 19.2 本次实际交付

| 项目 | 状态 |
| --- | --- |
| 附件技术方向评估 | 完成 |
| 当前源码、既有 adapter 与 MV 缺口核对 | 完成 |
| 上游公开源码与模型元数据核实 | 完成 |
| 完整建设方案 MD | 完成 |
| 新依赖安装 / 权重下载 | NOT RUN |
| 真实分离 / ForcedAligner / 声纹效果 | NOT RUN |
| 新 API / migration / UI / compiler 实现 | NOT RUN |
| 真实浏览器与 H3 / VLM 校准 / 全量回归 | NOT RUN |
| 日常作品数据操作、重拍、提交、push、发布 | 未执行 |

**推荐启动范围：先完成 P0，再建设“歌词自动对齐 + 可拒判的声纹候选 + 一次人工映射 + 原链路执行”。多人重叠的完整自动分离独立评估，不阻塞这条可落地的主线。**


