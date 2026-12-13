# 验收后独立高清化：本地建设和实测（2026-12-13）

基线及验收时 HEAD：`main` / `82451ae468970d63f5c4751875b881d25a26922d`，下述结果对应在该基线上开发的工作树。本文仅描述本轮隔离验证，不是日常项目交付，也不是对人像或歌词同步的艺术合格判定。

## 交付边界与唯一执行点

- **原始事实。** 七阶在 `media/assembly.py` 的原版产物记录实际各段帧数，读取该成片最新 watched acceptance；四阶独立库继续持有 `M4Delivery` 和验收，`manual4/delivery/{assembler,service}.py` 在原 EDL 记录实际输出帧数与字幕配置。MV 使用指定 `MVDelivery.selection_snapshot_json`、对应时间轴和原母带 SHA，不从今天的候选重建过去的成片。后期输入像素取实际标准成片；不重扣预卷、不再调用 H3 分镜或重排声部。
- **裁决。** `api_post_enhancement.py` 按平台项目只读解析三个来源；`freeze` 生成 [start,end) 帧界、几何、媒体和配方身份。七阶/四阶复用原验收；MV 在“验收并高清化”时明确选择版本。可用性复用 `relayvsr_machine_readiness`，没有新增机器测试、整备或批准链。主库 `PostEnhancementOrder` 唯一键绑定计划；进度从旧 Relay 表聚合，不建第二套状态。
- **执行。** `comfyops/relay_stage.py::run_pending_relay_items`、原 GPU 槽和受管 renderer，统一使用 `foundation/h3.py::run_relayvsr_x2_upscale`。原制片期条目仅在冻结策略显式请求时进入标准片，`order_id` 非空的后期记录不进选片。按段投递无声视频，先持久化意图再记 ACK；过期 claim 做所有权校验，有意图先对账，不明结果不盲投。已验 SHA 的分段缓存可复用。取消只取消后续工作，不打断共用 GPU。完成后 `media/post_media.py::finish` 顺序装配，MV 单次整曲封装，其他使用 `mux_source_audio` 复制原音轨、软字幕等。媒体合同完整通过，才在 fenced 事务中发布独立文件，绝不替代原片。
- **入口。** 共享 `PostEnhancementPanel` 挂在七阶逐集交付、成片库、四阶后期以及 MV 各导出版本。先导标准版，验收后再选“2K · QHD 内按原比例适配”或“原比例 2 倍”。旧 MV 伪开关移除，旧调用若要求在原版导出内放大，返回具名 422 而非伪成功。历史缺实际分段帧数、原件缺失或变更、旧发布封装等不能可靠核验时，需通过原入口产出有回执的标准版或新建作品，不迁改旧数据。仅接收可无裁切复用的方形像素、恒定帧率标准 MKV / MOV。已烧入画面的字幕随画面处理，不做 OCR。
- **迁移。** `f180f0010016 → f180f0010017`：原生产条目仍必须有真实 Job；后期条目以 order + ordinal 定位，不伪造 Job。临时旧库 16→17→16→17 实测保留原 hash、状态、prompt、唯一性；已有后期数据拒绝破坏性降级。临时项目 FK 级联测试通过。文件回收纳入原 `project_deletion`。新路由在原合同/知识清单只增加 7 条 DISCOVERED，不扩大 Copilot 权限。详见 [API 调用](V1.3_API_REFERENCE.md#post-acceptance-enhancement-seven-stage-manual4-mv)。

## M1 / M3：GPU 与交付验证

硬件：RTX 5080 16 GB / 32 GB RAM。沿用 RelayVSR INT8 X2、Flash VAE、核心合入 `2f8943324e1eae89a5ee6c7db93602299246b5f1`，权重版本 `202c35eb0a5bb64b7017d5a09ea9acea87b7a081`，24 fps 配方摘要 `fbb5f77421272af8ffdb78ced43006a435521acc77f8af301838f61b66961f33`。隔离栈复用本机既有模型，独立受管运行包，无日常权重替换、外部生成或云推理。

| 来源 | 帧数 / 片段 | 原片 → 模型真实输出 → 交付 | 约秒数¹ | 成片字节 | 采样显存 MiB |
|---|---|---|---:|---:|---:|
| 七阶 | 72 / 36+36 | 928×544 → 1856×1088 → 2456×1440（插值） | 189.5 | 80672394 | 8479 |
| 四阶 | 72 / 36+36 | 928×544 → 1856×1088（原比例 2 倍） | 132.2 | 39913150 | 7607 |
| 六镜 MV | 720 / 124+153+136+85+68+154 | 1344×768 → 2688×1536 → 2520×1440（缩小） | 402.1 | 811807807 | 11042 |
| 竖屏全长器乐 | 192 / 82+55+55 | 576×1024 → 1152×2048 → 1440×2560（插值） | 84.9 | 66033291 | 7697 |
| 同源竖屏取消恢复 | 192 / 82+55+55 | 576×1024 → 1152×2048（原比例 2 倍） | 约 88 | 42651710 | 7685 |

¹ 从建单至末段最终心跳，含排队、切换、装配，不是纯模型速度。前三单窗口有重叠；按全机约 2–3 秒间隔采样，最低可用 RAM 7333 MiB。竖屏两次仅部分时段采样，不能据此给出显存硬上限。

- 三条模式均从隔离浏览器正式页面操作进入后期、真实入队。七阶/四阶用隔离镜头台账夹具和原 FFmpeg 装配，四阶含调序和已烧字幕；不是新跑两条完整创作流程。六镜来源是已生成的隔离 H3 30 秒演唱片段，并非整首歌。另以本机原创完整 8 秒器乐短曲和竖屏波形，经原导入、拼接和一次母带封装建立测试交付，调用相同正式 API；它验证首尾完整与画幅，不验证演唱口型。没有使用日常作品作回归源。
- 共 5 个成品，16 个不同的实际 prompt，16 租约均释放。原片和高清均全帧解码验帧，总计交付 1248 帧；5 对视频均 24 fps，最高时间戳舍入误差 0.334 ms。音频包数、PTS/时长/大小与 PCM（s32le）摘要逐对相同，MV 各自与对应母带 PCM 一致。三横版保留原色彩标记；竖屏源仅有 TV range，输出沿用原交付格式的 BT.709 和 sRGB transfer 默认标记，未做 HDR 校验。四份样本在收紧音频逐包校验前生成，后用最终合同逐对回放再验；第五单为重启隔离栈加载收紧后合同的代码后实跑。其后仅恢复原制片期就绪失败的审计事件，未再改变后期渲染、装配或画质。
- 同一竖版重复创建只得一个 ID；另一档单独建单。在 X2 第 1 段完成时用 API 取消，后两段没有提交，半成品媒体返回 404。原单继续，首段 prompt 和 SHA 未变，只渲后两段。中断不是强杀 GPU；磁盘满、失败后只重装配、未知回执、过期租约与 GPU 忙另由专项测试覆盖。
- 五份下载响应 SHA 与成品一致，另逐一验证媒体接口开头、中部、末尾，共 15 个 HTTP 206 响应逐字节相符。三入口实际发单与下载/解码证据独立。断线后本机浏览器控制通道未恢复，**在这五单上未完成最后一次浏览器内 A/B 播放、打开文件夹按钮的实机复核**；不把组件测试、Range 和离线视听代替这两项。
- 离线 A/B：同尺寸 Lanczos 对照，检视演唱人脸、首中末口部和镜头边界，抽听 0–5、13–18、25–30 秒及竖版 8 秒全曲。抽帧未见人物换位或重切；眼睫、发丝和衣料更清楚，也有额外的嘴唇/牙齿纹理，已烧字幕笔画变硬，细线波形出现暗边和纹理。增强并非像素无损，不修复原片的表演、口型或镜内 CUT。未做多设备、逐音素或任意长曲的艺术验收。

### 校验索引（SHA-256 前 16 位，完整值在本机独立证据）

| 来源 | 原版 | 高清 | PCM |
|---|---|---|---|
| 七阶 | b8c0c7a00e0b90b4 | 05375871d931e15c | f28e8ba6d4ebcd55 |
| 四阶 | 2cf0fd75a49f61c3 | c18ddb58a6b9140d | dc28b59ab5a8ddd2 |
| 六镜 MV | 58e28cd696e878b9 | 8358adec6a444812 | 97943086ee158794 |
| 完整短曲 | ea7b441553ecb027 | b35a8fd1f0a9bcd9 / 33bd8a1bed4a05ad | 69c6add0e70060d5 |

### 补验：三条流程各新拍一镜

与上面的五单分开计数。隔离前台从各模式正式入口制作，分别在本机生成一个 H3 横版镜头。皆选 1×、PDD8（七阶从原生 20 步手动切换），关闭二采和制片期 X2。先装配原版，再明确选择「原比例 2 倍」，不是 QHD 或 H3 生成式重建。三对均为 1344×768 → 2688×1536、24 fps。浏览器原版与高清预览分别播至结尾，下载文件与对应成品 SHA-256 一致，打开文件夹均显示正确的订单目录。原版和高清版逐帧视频 PTS、音轨采样数与 PTS、整轨解码 PCM 摘要逐对一致，MV 另与导入母带逐样本核对。

| 流程 | 7 秒设置的实际结果 | 原版与高清版每声道采样数 |
|---|---|---|
| 七阶 | 初次装配 175 帧，原生修订剪辑设出点 7 秒，仅重装配，选第二版 168 帧 | 336000（48 kHz） |
| 四阶 | H3 网格对齐到 175 帧，原样保留约 7.292 秒，**未达到严格 7 秒** | 349184（48 kHz） |
| MV | 按母带时间轴采纳 168 帧，7 秒 | 308700（44.1 kHz） |

七阶在隔离环境使用本地文本模型及实际启动、释放进程的临时适配器，不代表裸推理服务原生支持资源交还。三条流程的实际提交图与输出内嵌图排除运行时标记后均吻合，PDD8 采样适配不等于风格 LoRA，未见额外风格或动作权重。同帧同区按 BT.709 限幅解码、等尺寸回缩取样，高清版相对原版肤色平均 ΔL* 约 +0.50 至 +0.69、Δb* 约 +0.39 至 +0.78，未观察到一致变暗。仅限这三镜，不能替代显示器校准或模型归因。MV 原生画面曾出现额外人物，非后期引入，不计为艺术通过。补验的 21 个租约全部释放，独立停栈，清理本轮临时库，保留本机证据及受保护的模型包。未改日常库，未验证安装包。

## M2：未通过，未开放生成式重建

- [kkget IC，Apache-2.0](https://github.com/kkget/ComfyUI-Open-H3-Regenerate-IC/tree/bbade65c1ca50ec58d0d4a07416856d4e6d2152d)：有 2K 与 768p API 图；需要保留 time_embedder 的未裁剪 Ref2VA，现有本机是 pruned 权重，不等价。上游按 24 fps 取 113–124 帧，2/4 秒不够，7/10 秒会超出；5 秒虽处帧窗但未在此机验证。不得以补帧、截短或中裁代替完整输出。
- [rdh9616，Apache-2.0](https://github.com/rdh9616/ComfyUI-Open-H3-Regenerate/tree/46ff77854417ed6d6f99d10ee4430faa7e9e72bf)：四个示例图，草稿默认重采样、覆盖式中心裁剪、时长上限和网格补帧。未获得本机保构图、精确时序和真实 QHD 对照。
- [1038lab，GPL-3.0](https://github.com/1038lab/ComfyUI-Open-H3-Regenerate-2K/tree/5552c70b2fe506e25b7654f73955c56722d30ede)：仅潜空间节点，不是本机可核验的完整视频 API 图；首次运行会自动下载，不能直接加入执行链。
- 上述许可是代码库声明，不等于权重和全部依赖许可已核清；未下载大型候选，未做 IC/r128 横竖屏、运动、群像、镜内 CUT 真机对照。保持关闭，不提供假可用按钮，不回退混用。


## M3：测试、故障定位与交还边界

### 改动索引

- 主库与接口：`backend/alembic/versions/f180f0010017_post_enhancement.py`、`shine/{models,main,api_post_enhancement,project_deletion}.py`。前缀 `shine/` 在本文指 `backend/shine/`。
- 原交付与工作队列：`shine/media/{assembly,post_media}.py`、`shine/production/episode_delivery.py`、`shine/manual4/delivery/{assembler,service}.py`、`shine/mv/service.py`、`shine/comfyops/{relay_stage,relayvsr}.py`、`shine/foundation/h3.py`。原调度循环、安装和资源槽没有分叉。
- 页面：`frontend/src/shared/PostEnhancementPanel.tsx`、`components/{DirectorProductionRunPanel,VideoLibraryPanel}.tsx`、`manual4/pages/DeliveryStagePage.tsx`、`mv/{MVStudioApp.tsx,api.ts}`（后四处相对 `frontend/src`）。
- 回归：`backend/tests/test_post_enhancement.py`、`test_relay_upscale_stage.py`、`test_v3_p2_optional_multimodal.py`、`test_alembic.py`、`test_global_workflow_name_migration.py`、`test_migrations_windows.py`、`conftest.py`，以及 `frontend/src/test/postEnhancement.test.tsx`。契约文件为 `shine/support/{generated/copilot_contracts,knowledge_manifest}.json`。同步原权威条目、调用说明及本文；无二进制、项目数据和模型入库。

### 验证方法

- 后期专项覆盖 15 个参数化实例，包括双提交、无声/双声轨/MOV、AAC 与软字幕、源和母带身份、过期所有权、GPU 被占、已回执重连、未知提交、磁盘满和仅重装配。Relay、装配、MV、四阶、迁移等 7 个原有模块专项 61 例通过。两处故障注入与原生 GPU 结果分别取证，绝不把测试替身当作模型。
- 前端：`tsc -b --noEmit`、`vite build --outDir <隔离目录>` 均退出 0（JS 主包超过 500 kB 的提示保留）；`vitest run --no-file-parallelism` 118 个文件 643 例通过，其中后期控件 6 例。Ruff 按 `backend/shine backend/alembic backend/tests scripts/run_tests.py` 检查，Copilot contracts / knowledge 两处 `--check` 均过：40 个动作、22 条知识、505 个已发现接口。隔离 Alembic 往返及外键验证另存 `migration-proof.log`。
- 首轮全量 `shards-20261213-013239-887` **不通过**，原日志保留。① 三个 Windows 测试进程的栈均在模拟安装环境里尝试执行文本占位的 python.exe，等待发生在 CreateProcess，尚未进入进程超时计时。只在 `fake_deployment_host` 中提前提供该夹具原已声明的 Torch 结果，不改实际硬件探测。其他分片结束后仅终止确认卡住的三个测试进程，三项复测过。② 旧摘要用例未声明制片 X2 却要求摘要变化，现拆为冻结开启时必须变化、未开启时必须不变。③ 接口清单生成前的旧知识摘要与新版本不同；统一生成后复测。④ 执行器合并时漏记了真实的原制片期不可用事件，已在原失败收口复用同一 blockers 恢复 `RELAY_STAGE_BACKEND_UNAVAILABLE`，没有增加第二个检查；模拟缺节点夹具与事件码合约 4 例过。未动前端事件码表消红。
- 最终全量使用仓库 `.\run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8 -KeepRuns 100`，仅当前测试启动进程清除外部 `SHINE_RUNTIME_ENV_PATH`，不改机器环境。本轮 `shards-20261213-015042-354` 用时 961.4 秒，**8/8 各自 exit 0**、`shards_with_failure_markers=0`。398 个模块共收集并运行 4960 项，4957 通过、3 跳过、0 失败、0 错误、0 排除。按 0–7 片依次为 571+1、570+1、686、752、552、613、554、659+1（“+1”指条件跳过）。汇总以原始 8 个退出码、收集数及逐项标记交叉校验，见 `shards-final.log` 和 `shards-final-summary.json`；包装脚本仅在失败时得到显式退出码，成功时其单独的 .exit 文件为空。
- 既有条件跳过另外用 `pytest -rs` 逐一核对：四阶段非连续集顺序夹具缺第三场；Windows 创建符号链接权限不足（1314）；独立真实受管启动探测未设置 `SHINE_REAL_COMFY_PROBE=1` 和专用安装参数。三者都不是通过项，未改动其条件。另一项实际 Relay 提交证据也不替代第三项。

### 交还

- 隔离栈从 `scripts/start_shine.ps1 -DataDir` 启动，Web/API 5198/8098，隔离运行设置只指向该轮目录。用 `scripts/stop_shine.py --data-dir` 按身份关闭；复核 5198、8098、8198、8898、8398、8399 无监听，受管 GPU 占用已释放。旧作与原配置核对采取本机只读方式：原日常库 `<日常数据目录>/shine.db` 19 项 ID 与开工快照逐项相同，原 MV 最新验收对象文件字节数及 SHA 与记录相同；仓库根 .env 和既有未提交修改保持原样。
- **日常入口实启复验：BLOCKED，非投产。** 日常栈开工时未运行，`启动 Shine 工作台.cmd` 经 `scripts/start_dev.ps1` 默认 API/Web 为 8000/5173，可自动换端口。直接拉起新版会触发日常库升级，超出本次隔离授权，故未运行。未宣称日常页面已上线、旧作全部可用或新机完成实装。
- 本轮本机证据仅在 `<测试根>/acceptance/20261213-post-2k/evidence/`，可比对 `review/` 中的五份高清、四份原版和两份母带。主要记录为 `proof-*.json`、`receipts-final.json`、`final-hashes.json`、`verify-5.log`、`interrupt.log`、`resume-check.log`、`shards*.log`、`shard-*-blocking.txt`、`skip-current.log`、`frontend.log`、`db-check.log`。分片明细位于 `<测试根>/shards-*/chunk-*.log`。
- 按仓库清理工具先演练再限定本轮执行，验收临时目录释放 2435.6 MiB，首轮失败分片定位后仅清理对应 bt-* 共 5455.1 MiB，均无错误，原日志保留。最终全量的 bt-* 由正式脚本成功收回。收尾按实际分配量核算，整座测试根约 21808 MiB，本轮验收目录约 1378 MiB，含原片、高清片、音频、轻量验证资料与日志。测试根整体超过 2 GiB：其中早前六镜验收约 10105 MiB、前次失败分片约 6599 MiB、其他旧验收和日志共约 3726 MiB；详见本机 `disk-allocated-archive.json`。均非本轮所有，未跨轮清理。
