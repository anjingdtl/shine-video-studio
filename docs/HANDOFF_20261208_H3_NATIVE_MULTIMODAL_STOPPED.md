# 2026-12-08 H3 原生多模态工程中止交接

本文件记录用户于 2026-12-08 08:23（Asia/Shanghai）明确要求“终止任务，然后写清楚交接提示词给下一个 agent 接手后续工作”后的状态。当前 agent 已停止开发和排产。本文件只作交接，不是自动恢复任务的授权；后续 agent 以新一轮用户续作指令为准。

**工程：PARTIAL；艺术：PARTIAL / pending_review。未完成全部建设验收，不能交付成“全通过”。**

## 1. 先读什么、不能动什么

1. 完整读取 AGENTS.md、AGENTS.local.md、相关历史小节。
2. 原方案只读自 origin/docs/h3-native-multimodal-director-convergence-20261208 的 docs/plan_20261208_h3_native_multimodal_director_convergence_v1.md；已 fetch，未 checkout/merge 该分支。
3. 阅读本文件和 [验收草稿](ACCEPTANCE_20261208_H3_NATIVE_MULTIMODAL_DIRECTOR_CONVERGENCE.md)，然后核对代码、台账与证据，不能仅照抄旧结论。
4. 正式库为当前主仓 main；HEAD b3f1d103b5e6831ba8fd3fc1915625b73f261595。全部本轮修改仍未 commit，未 push。不要 pull/覆盖当前修改，不建 worktree/第二检出，不 merge 方案分支。
5. 开工已有未跟踪 .tmp-facts/、docs/HANDOFF_20261205_STORYBOARD_BLOCKED.md 是用户内容，不能删除或顺手提交。
6. 日常数据、配方、媒体和密钥保持原地。本轮未对日常作品写入测试资料。仓库 .env SHA 保持 931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8；私有原始备份是证据目录 daily-env-original.private，禁止打印/提交内容。
7. 坚持一套事实、一个裁决、一个执行者；不加生产小门禁、状态同步层、独立调度器、执行器或素材库。四阶人工原文不静默改写。用户未授权推送 main。

## 2. 本机状态与停止回执

实际根目录按 AGENTS.local.md 解析。以下记号用于本文件：

- R = <仓库根>
- T = <测试根>
- ROUND = T/acceptance/20261208-h3-native-multimodal
- D = ROUND/data
- E = ROUND/evidence
- 临时目录 = ROUND/temp

原隔离端口：API 8158、Web 5188、Supervisor 8798；四阶 ComfyUI 8198、七阶 ComfyUI 8298。停止后这些端口均无监听；日常 8000/5173 同样未监听。

已完成的停止步骤：

1. 核对命令行与进程创建时间后，停止本轮 post_matrix_pipeline / run_ab_matrix / graph observer 等自有驱动，避免再提交后续镜头。明细 E/stop-owned-drivers.json。
2. 通过原 scripts/stop_shine.py --data-dir D 停止两线 Worker、API/Web/Supervisor，exit 0。日志 E/user-stop-stack.log。
3. 物理停止后发现一条四阶 GPU 租约仍 ACTIVE，调用原 release_managed_processes_guarded(..., interrupt=True) 完成受管释放与原 reconcile_m4_renderer 对账；refused=[]，没有盲杀外部进程、没有直接改 SQL 状态。回执 E/user-stop-managed-release.json。
4. 最终 ACTIVE / RECONCILE_REQUIRED 租约均为 0。显卡剩余约 1.8 GB 为桌面等占用，不声称显存归零。
5. 没有重启隔离栈或日常栈。没有做竣工清理：隔离数据库、在途身份、媒体、日志和失败 fixture 全部保留供接手；不能在对账前删除 D。

最终停止证据：E/user-stop-final-state.json。停止前第一次读取的 E/user-stop-state.json 仍包含当时 ACTIVE 租约，不能误拿它当最终结论。

## 3. 最重要：已 ACK 的在途 B3，先对账，禁止盲重投

用户中止时正在生成 B3 运镜参考 seed77：

| 字段 | 值 |
|---|---|
| project_id | bdaac503-59ae-4375-a71a-9ba36292b1b5 |
| run_id | 19ec69a7-25dc-491b-96fd-040689a6cd2c |
| job_id | 5bf61676-11ba-4d2a-9850-eb604db3a7ae |
| attempt_id | 215833d2-b603-4f10-ad6b-d605674080a0 |
| provider prompt_id | 78aa984f-81d8-4a86-ae1f-e4ca873b6833 |
| submit_ack_at（UTC） | 2026-12-08 00:21:32.037792 |
| 中止后台账 | Run / Job / Attempt 仍 RUNNING；未登记 output_storage_path / output_filename |
| 物理状态 | renderer 已停，端口空闲，租约已 RELEASED |

完整冻结身份与行快照见 E/user-stop-inflight-b3.json；准备输入 E/followup-plan.json；观察回执 E/followup-results.json。

物理停止不代表任务成功、不代表请求未送达、不代表安全重发。接手先检查已落盘媒体/原 history 或原 reconcile 入口，核验 lineage、SHA、实际图与原提交身份。UNKNOWN / 无法确认时保留待核对，不能换 key、删提交身份、改成 NOT_SENT_PROVEN 或自动重投。不要先启动 Worker 或直接运行 E/post_matrix_pipeline.py；该脚本会继续排产，必须先处理这个已 ACK 请求。

## 4. 已完成的代码范围

M0+M1 → M2 → M3 已按顺序合拢主体实现，阶段只跑对应专项：

- asset_identity.py 新增 shot_visible_characters 纯读投影，自动补角色、模式输入、素材采纳与 prompt inspector 复用结构化可见性；不读世界角色/prose 来猜入画。
- services.py 原装配口保护用户显式绑定；可选 explicit_reference_asset_ids 存原 ShotSpec JSON，空值省略，无表列迁移。初始绑定保持 revision1；旧客户端缺新字段时保留显式意图。
- H3 compiler 新增候选 2.24.0，减少重复全局合同、局部机位优先、局部 cast、近景保留世界尺度、视频用途软描述。**默认仍 2.23.0**；31 个历史版本完整重放不变。
- foundation/h3_references.py 收束既有视频/音频最终参考合同，每段2–15秒、同类累计15秒；不是新增检查链。不改音色源资产准备范围，不自动裁剪显式内容。
- 素材中心原上传/QC/晋升/分配链开放视频；用途复用绑定 role/role_label，资产默认复用 provenance；四阶共享库导入补齐默认用途，显式绑定优先。
- 旧四阶快照缺 duration 时只对已经 SHA 核验的字节 probe，保持旧快照和旧 graph sizing fallback，不改历史身份。
- 四阶 Worker 透传 duration，原人工正文保持；前端原资产库/ShotPanel/四阶排片页增加视频预览与用途选择。修复真实浏览器发现的 toolbar 标题挤压。
- crew 不再强迫画外说话者引用人物图；两个 Copilot 原生成器只刷新 API schema digest，无新增 action/执行者。
- 未改 mode_policy、策略引擎、两视图生产、统一调度和生产状态；未下载新权重/依赖。

真实渲染版本的 31 文件清单：E/source-inventory.json，集合摘要 8638e49346d73ba948a0bc98c1480345110e19a612601f64c6ba0b73b1c971db。
停止前另外新增了一条尚失败的 LoRA 并发反例，当前 32 文件摘要见 E/handoff-source-inventory.json：
a66b2de0758925d846c5b97d92ce097045a369d43177d02468564b7b6e325dd5。
新增的是测试，**生产 LoRA 修复还没有做**。

## 5. 必须先修复的已复现 BUG：LoRA 并发首次发现

实际四阶页面显示“暂时无法读取 Motion LoRA 预设”；隔离 API 日志证实两个并发 GET /api/v1/loras?base_model=h3 首次登记同一个 realism LoRA 时触发：
UNIQUE constraint failed: style_lora_assets.sha256

唯一原登记入口：
backend/shine/comfyops/loras.py::sync_discovered_loras（约839行；冲突位于旧 db.add / db.flush，约875行）。
当前逻辑先查 SHA、再查 builtin ID，然后普通 INSERT，存在 TOCTOU。

已新增确定性并发反例：
backend/tests/test_style_lora_assembly.py::test_simultaneous_first_discovery_reuses_one_content_identity（约287行）。
该测试用两个真实 SQLite session，并在两边读到“尚不存在”时同步；修复前稳定因 IntegrityError 失败。日志 E/lora-discovery-race-red.log。这是新增红测，不能把当前工作区称作全绿。

建议在同一个原登记写入口利用既有 SQLite 唯一约束实现幂等插入/冲突后读取同一行，保持原 SHA/ID 权威和 caller transaction，不增加锁服务、第二台账、前端门禁或重复预检查。不覆盖已有素材身份与用户元数据。仓内已有 SQLite on_conflict_do_nothing 用法可参考，但具体修复须接手者审查实现。

修复后先跑 LoRA / Motion LoRA / 原零 LoRA 基线相关专项及 Ruff；主体不变时不扩无关范围。然后重新执行最终后端8分片和前端全量，因为新增红测是在上一轮全量通过之后加入的。

## 6. 已完成的工程测试，注意时序

| 检查 | 实际结果 |
|---|---|
| M0+M1 | 后端13模块183 PASS；前端2模块3 PASS |
| M2 | 后端19模块154 PASS；前端4模块34 PASS；tsc PASS |
| M3 | 初88 PASS；显式参考70 PASS；收束189 PASS；媒体审片44 PASS；四阶用途42 PASS；初始revision修复10模块122 PASS |
| 上一轮最终后端 | 8/8 exit0；4653 PASS、3 SKIP；4656项、374模块，840.5秒 |
| 上一轮最终前端 | 112文件、595 PASS；tsc/build exit0 |
| 其他 | Ruff PASS；两个 Copilot --check PASS；隔离Alembic current f180f0010010；规则pin三SHA PASS |
| 此后新增 | LoRA并发反例1 FAIL，生产修复尚未实施；未再全量 |

专项日志位于 T/manual/20261208-h3-native-m1、-m2、-m3。
最终日志 E/backend-final-converged.log、backend-final-summary.json；T/shards-20261208-070441-484/chunk-*.log。
前端 E/frontend-final-vitest.log、frontend-final-tsc.log、frontend-final-build.log、frontend-exits.json。
三项SKIP原因 E/skip-reasons.log：未设SHINE_REAL_COMFY_PROBE=1、既有fixture不足3场、WinError1314缺symlink权限。

历史341份完整CompiledPrompt（31版本×11样例）逐字节重放通过；E/historical-compiled-baseline.json；集合摘要 a3ce83723a98c66ed4d2543c69a1bc7f68a701601e79ddc366370517e88668df。
中间真实失败与修复过程保留，详见验收草稿；不能删改失败预期制造PASS。

最终全量仍用原 run_backend_shards.ps1 -WorkRoot T -Shards 8 -KeepRuns 2；不要单进程全仓pytest，不 npm install / npm ci。TEMP/TMP 指向 ROUND/temp，SHINE_TEST_ROOT=T，CODEBUDDY_SAFE_DELETE_ENABLED=0；环回调用不走宿主代理。

## 7. 真实 H3 已完成范围

RTX5080 16GB，规范安装已有INT8 Ref2VA/FL2VA、Qwen3VL32B AWQ及原VAE；零下载、没有mock视频。主Ref2VA权重SHA：
9255f52b6677845ad238f20dfaafa94727053694127ab7f255c048f0f9365779。

此前外部 MiniMax Design PID20988 占用GPU，本轮未越权停止；用户已通过自己的入口释放，该外部进程不再是本轮阻碍。接手仍须重新核对显卡占用，不盲杀他人进程。

所有实验均走原API→原Worker→受管H3，不直投ComfyUI。参数：PDD8、672×384、24fps，MotionLoRA=none，基准二采/超分关闭。每个A/B版本单独单镜Run、ordinal0，真实seed匹配77/1234。

### 7.1 主矩阵24次：全部完成

A1着甲行走、A2单女尾部转身、A3最小参考集、B1骑兵、B4D中文对白、B4N无对白空镜；每组2 seed×A/B，共24真实片，全部PASSED、完整decode0、输出SHA匹配。
A1/A2/B4只改compiler2.23→2.24；A3两侧均2.23、只改参考集；B1两侧均2.24、只加固定视频及必要用途句。
输入 E/real-ab-plan.json，结果 E/real-ab-results.json，原片 E/videos，冻结回执 E/snapshots，实际图 E/graphs。
24/24实际graph SHA精确匹配提交前台账、24/24冻结正文SHA在实际图中出现。

### 7.2 C2标准二采2次：全部完成

复用A3_B的77/1234基准，唯一开启原标准二采；两条PASSED，实际图含RefineHandoff。输出仍672×384，抽样无明显细节收益，不开启默认。结果键 C2_A3_B_s77 / C2_A3_B_s1234。
LMS / RelayVSR / 本地1440p未验证，不为本实验下载额外模型。

### 7.3 双线混合路由与交付8镜：全部完成

四阶：
project 2ef4d06c-4279-44cf-b70d-c3bd486038bb；
run 75575ab5-5d07-4634-be88-e56c25543456；
Ref2VA / I2VA / FL2VA三镜，实际seed77/78/79；
delivery 8a29773e-0072-433d-aba0-d1cfcc2a3ced；
13.395996秒；SHA d26a36942df2b1926522128ae5b25d3560d50982a10936370b916a4f6b14579b。

七阶：
project 2dba816e-b6aa-440e-b447-6c4d09bdc141；
package 51a485e3-2d77-4a0c-8e6f-9c4c01354dc2；
ProductionRun 2cf19d36-b1c0-44d5-842b-8982f4d67c7e；
Series c49b92ad-f285-4470-afba-f6092b0636c7；
Ref2VA×3、I2VA×1、FL2VA×1，实际seed均77；
delivery artifact 58bcdbf1-5b77-44f3-b091-5e918920c36e；
28.688秒；SHA 39a07bd809cfb8f4a3dade48a977f635f275a83ee95c4fa389449b1deff0eda8。
Run/Series/交付均COMPLETED/DELIVERED，但艺术仍待审。真实LLM自动拆镜未跑，不称“七阶LLM全链验收”。

证据 E/integration-results.json、integration-audit.json、integration-audit/、deliveries/、seven-series-plan.json、mixed-route-plan.json。
8/8实际图、冻结正文、输出SHA匹配；逐镜及两个成片完整decode0。
浏览器已实际确认两线成片可播放，七阶成片库仍“待审”，没有点击艺术验收通过。UI证据 ui-m4-delivery*、ui-seven-delivery*、ui-seven-library-ax.txt。

### 7.4 匹配视频补充：2完成、1中止、3未发

E/followup-plan.json：B1R1骑兵匹配视频、B2动作参考、B3运镜参考，均计划77/1234；基准复用主矩阵相应成片，新增视频为本轮seed77自制基准输出，有依赖，非真人运动验证。

- B1R1_B_s77：完成，run631e6182-8802-4882-93d7-cad8e19f869f。
- B2_B_s77：完成，run45ea4348-0ad0-4a39-b530-a5c689a63ed9。
- B3_B_s77：用户中止时已ACK，见§3，不可重投。
- B1R1/B2/B3 的seed1234：均未发起。

两条完成片的graph/正文/输出SHA均已匹配、decode0。故本轮停止前共有 **36个已验证镜头产物 + 2个装配成片**；另1个中止中的提交不能计成功。

## 8. 艺术事实与不能冒称的结论

- B1初始动作片包含不同头盔骑手与第二前景人物，两个seed的加视频版均复制这些外观/人数：2/2明确退化，完整保留。软用途不是mask。
- B1R1 seed77换用匹配视频后，抽样维持裸头目标骑手及坐骑，未见原头盔/前景人物泄漏；但仅1 seed、来源依赖baseline，不能泛化，也不能宣称改善骑马自然度。
- B4N强制Ref2VA的seed77新旧两版都在本来无人的石厅生成人群；seed1234两版空场：确认空镜人物乱入2/4，原输入确实无人。
- 混合路由I2VA/FL2VA空镜抽样保持无人并完成首帧/首尾过渡；与上述Ref2VA的seed、模型、描述不同，属于技术验证，不是严格A/B改善。
- A1/A2/A3抽样身份基本稳定，未证明脚底滑行/两公里空间尺度问题已解决；A2多帧没有完整脚部，全身摄影要求未稳定满足；不能把montage边界误判成重复人物。
- C2二采没有足以采用默认的视觉增益。无马骑乘、瞬时身份变换、闪烁、完整运动自然度等，静帧不足以验收。
- 中文对白、旁白、外语、声音身份与口型未做听审/ASR验证，发生次数必须写未验证，不能填0。
- VLM/ASR依赖未就绪，且本轮改了client_identity钉住集合中的schemas.py，新revision真实正负校准NOT_RUN，旧校准不能复用。
- 当前没有人类盲评。E/blind-review.html可离线播放、随机左右、导出六维0–4分；未评项为空。E/contact-sheets只是索引，不代替完整动态审片。
- 使用合法自制替代fixture，未读取用户日常失败请求，不等于复现用户原问题。
- **证据不足升级默认，所以保持compiler2.23。** 不要为了“有改善”挑最佳样片或把2.24改成默认。

官方第四章1.1–1.5已在实际Chrome取得，证据 official-manual-chapter4*，不是“未取得”。开源规则pin保持；网页平台素材标记不替代开源token。浏览器文件选择上传因扩展缺file URL权限未完成，原API上传/QC/晋升/分配已真跑；未改浏览器权限。

## 9. 本机脚本与已知取证陷阱

这些脚本只在E，不是产品执行器，不入源码仓：

- prepare_native_fixtures.py / prepare_ab_plan.py：原共享素材与主矩阵准备。
- run_ab_matrix.py：原四阶API排产/观察/取证；支持 --audit-only、--plan-name、--results-name、--groups、--variants、--seeds、--second-pass、--tag。
- prepare_seven_mixed_package.py / prepare_mixed_route.py / run_integrations.py：原双线入口准备/观察。
- prepare_matching_followup.py：补充视频与冻结输入。
- audit_integrations.py：只读导出实际图/请求/模型/slot/seed。
- build_extended_review.py：生成完整审片索引、montage、ab-numeric-summary.json/csv；当前索引落后B2完成状态，后续安全对账后重建。
- post_matrix_pipeline.py：自动继续多个排产步骤，**不能不经检查直接恢复**。
- capture_runtime_graphs.py：原queue只读观察，本轮已停止。

ComfyUI正常释放后history端口不可达，不等于生成失败。MP4 format.tags.prompt保留实际图；运行时增加的顶层is_changed注解使原嵌入SHA不同。优先原queue捕获；仅在去掉这些注解后canonical SHA与提交前台账精确相同时才记录重建，不修改生产等价裁决。实际prompt在MiniMaxH3ReferenceToVideo.inputs.prompt，不是inputs.text。

四阶production/state只给最近一批Run，早期主矩阵Run可能不在列表；audit脚本已回退同ID的保存回执，不得因StopIteration重新渲染。
曾发生一次观察GET的RemoteProtocolError，原Worker仍完成混合批次，后按原ID续取证；失败观察日志已保留，非H3重试。原脚本没有自动重发UNKNOWN。

## 10. 获得新续作授权后的建议顺序

1. git状态/HEAD/源码SHA与E/user-stop-final-state.json对照；保留当前未提交内容。完整读AGENTS与原方案。
2. **先只读处理B3已ACK身份与可能落盘产物**，经原reconcile链收束；不要一启动Worker就盲恢复。
3. 修复§5的LoRA并发登记BUG，先验证现有红测变绿、原LoRA/MotionLoRA/零LoRA专项与Ruff；不加门禁。
4. 在隔离环境按原入口恢复所需API/Worker；不手工启动ComfyUI，不污染日常配置。重新核对RTX5080空闲与进程归属。
5. 对账后续取B3原结果；无法确认则如实待核对，继续不依赖它的尚未提交seed1234三条，不能自动重拍原UNKNOWN。
6. 更新图、slot、seed、输出、GPU、完整decode、逐对艺术观察与未验证清单。保留默认2.23和所有失败片。
7. 所有代码收束后重新后端8分片+前端全量，必要的两个生成器--check；不能复用红测加入前的全量作为最终结论。
8. 将验收草稿补为最终MD：工程/艺术分开、逐对实际数量、艺术失败、未听审/未校准、默认采用决定、最终SHA/源码摘要、真实双线范围。
9. 按原受管释放/stop收尾，再做原clean_test_workspace.py演练；只清本轮可弃产物，保护日常目录、备份、旧证据、其他正在运行目录和用户未跟踪文件。对账前不删D。清理量与测试根预算如实记录。
10. 日常.env字节始终保护，原日常入口实启尚未复验，后续按AGENTS的交还口径安全处理并如实记录。不自动push、merge或创建PR。

当前 agent 到此停止，不再运行开发、测试或渲染。

