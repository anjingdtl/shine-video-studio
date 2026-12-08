# 验收报告：文本模型就绪判定收敛为一个裁决（2026-12-08）

## 1. 用户报告的现象

- 「LLM 配置怎么又配置不进去了？」——基础配置页「② 文本模型」长期显示「待配置」，
  下面列出「还有 14 个环节未配模型」，而 15 个文本工种实际**早已全部路由到某个模型**。
- 「我换成 minimax 一样是用不了，上面写着已启用，连接正常，生成测试通过，
  但是下面就是配置不进去，显示『待测试』。」

## 2. 根因：同一个模型配置有两个裁决口

本轮确认**没有一次保存失败**：D:\Shine\data\run\logs\api.out.log 全量扫描，
provider-profiles 相关请求只有两次 POST .../test（均为 200），整份日志零条 4xx/5xx。
密钥在 DPAPI 中 secret_status: stored，连接与鉴权均正常。

配置确实存进去了，卡住它的是**就绪门禁**，而门禁与模型卡片读的是两套判定：

| 读投影 | 判定函数 | 数据来源 |
| --- | --- | --- |
| 模型卡片（已启用 · 连接正常 · 生成测试通过） | profile_evidence() | provider_profiles.capabilities |
| 工种行（待测试）与「② 文本模型」卡 | llm_readiness() 的 code / readiness_status | 同上，但另有一套分支 |

两套判定在同一条 Deepseek 配置上给出相反结论：

- profile_evidence()：generation_status = PASSED（卡片因此显示「生成测试通过」）
- llm_readiness()：因为 (profile.capabilities or {}).get('model_listed') is False
  而在**看生成证据之前**就返回 LLM_CONNECTION_TEST_REQUIRED（工种行因此显示「待测试」）

触发条件是服务商目录不全，而不是配置有错：https://api.deepseek.com/v1/models
当前只返回 deepseek-flash 与 deepseek-v4-pro，不返回本机配置的 deepseek-v4-flash。
实测该 Model ID **可用**：结构化生成探测（POST /api/v1/provider-profiles/488fe69a…/test-generation）
返回 generation_ok=true、structured_output_ok=true、latency_ms=1558，
服务商回显的 response.model 与配置一致（provider_model_matches 逐字比对，不做别名放行）。
同文件 profile_evidence() 本就把「生成通过 + 目录未列出」判为 PASSED，与角色级判定自相矛盾。

引入时间：8367a451 feat(llm): add multi-model agent routing（2026-11-09）。
该 Deepseek 配置建于 2026-11-29，自第一次检查起 model_listed 即为 false，
**从未通过过门禁**；因此「又」不是反复坏掉，而是这条配置一次都没进去过。

## 3. 改动（一个裁决口，不加新门禁）

| 文件 | 改动 |
| --- | --- |
| backend/shine/comfyops/llm_readiness.py | 角色级判定改为读 profile_evidence() 的同一份结论：config_sha256 与当前配置身份一致、且 generation_ok 与 structured_output_ok 与 model_matches_config 成立的生成探测，压过「服务商目录未列出该 Model ID」；目录缺失降级为**可见提示**（catalog_status 仍如实报 NOT_LISTED）。真连不上、密钥不可用、Model ID 写错（生成探测跑不通）仍然挡住。 |
| frontend/src/components/AgentModelRouting.tsx | 工种行状态改读同一份 readiness_status；被挡时写出真实原因（待连接与生成测试 / 密钥不可用 / 模型已停用…），不再一律「待测试」。 |
| frontend/src/components/LLMSetupPanel.tsx | 就绪摘要区分「未分配模型」与「已分配但未通过就绪检查」；不再说「没有分配模型」。 |
| frontend/src/components/DirectorSetupPanel.tsx | 「② 文本模型」卡文案由「未配模型」改为「未通过就绪检查」。 |
| backend/shine/comfyops/llm_readiness.py（同文件第二处） | 响应里的 verification 字段原为硬编码 CONNECTION_ONLY_NOT_GENERATION，与同响应的 generation_status=GENERATION_READY 自相矛盾；改为随状态取值（GENERATION_TESTED / CONNECTION_ONLY_NOT_GENERATION）。经 grep 确认后端与前端均无读取方。 |

未改动：provider_profiles.capabilities.error_code 的写入路径（前端不读该字段，
后端仅 LLM_CATALOG_INVALID 一处判目录异常，改它会牵动服务商探测语义，本轮不动）。

## 4. 证据

### 4.1 真实服务商证据（日常库 D:\Shine\data\shine.db）

profile_evidence() 对五个配置的裁决（身份哈希与存储证据逐条比对）：

| 配置 | Model ID | 目录 | 生成证据 | 身份一致 | 裁决 |
| --- | --- | --- | --- | --- | --- |
| Minimax | MiniMax-M3.1-flash | LISTED | PASSED（2026-11-14） | 是 | CONNECTED / PASSED |
| Deepseek | deepseek-v4-flash | **NOT_LISTED** | PASSED（2026-12-08 22:21 实测） | 是 | CONNECTED / PASSED |
| Minimax-M4 | MiniMax-M4 | LISTED | 未测 | 是 | CONNECTED / NOT_CHECKED |
| local-asr / local-vlm | — | — | — | — | NOT_CHECKED（独立能力，不参与文本门禁） |

### 4.2 改动后（栈已按新代码重启，代码身份 git:755fb082+改动）

- GET /api/v1/setup/llm-readiness：status=READY、generation_status=GENERATION_READY、
  text_agent_ready=True，15 个工种 code=None、readiness_status=GENERATION_READY。
- **真机模拟**（在库内把 15 个工种指向 Deepseek 后即刻回滚，**未写入任何路由变更**）：
  status=READY、generation_status=GENERATION_READY、每行
  code=None | readiness=GENERATION_READY | catalog=NOT_LISTED | generation=PASSED
  ——目录依然如实报「未列出」，但不再挡路。
- 内置浏览器 http://127.0.0.1:5173/#d/setup：
  「② 文本模型」= **已就绪**；就绪摘要 = 「全部创作环节已配好并通过测试 · 共 5 个模型 · 生成测试通过」；
  15 个工种行状态唯一值 = **已就绪**，当前模型 = Minimax；模型卡片 = 「已启用 · 连接正常 · 生成测试通过」。
  **卡片与工种行不再互相矛盾。**

### 4.3 回归

- 后端：backend/.venv/Scripts/python.exe -m pytest backend/tests/test_setup_llm_readiness.py
  backend/tests/test_llm_setup_contract.py backend/tests/test_offline_e2e.py -q -p no:cacheprovider
  → 退出码 0，49 个用例通过（合同 38 / 离线 e2e 2 / 就绪门禁 9，含新增 2 条）。
  新增用例：
  - test_a_generation_probe_accepts_a_model_the_provider_does_not_list：目录未列出 + 生成探测通过 ⇒ READY / GENERATION_READY，且 catalog_status 仍为 NOT_LISTED。
  - test_a_failed_generation_probe_still_blocks_an_unlisted_model：生成探测失败 ⇒ 仍 BLOCKED。
- 前端：npx vitest run --no-file-parallelism → 退出码 0，**115 个测试文件 / 609 个用例全部通过**
  （含新增 frontend/src/test/llmRoleVerdict.test.tsx 4 条：工种行与卡片同一份判定）。
- **一键启动入口复验**（§5.6 A 链）：pwsh -File scripts/start_dev.ps1 -Update
  → 「[update] DIRTY 检测到 5 个已跟踪文件有未提交改动，已跳过自动更新（你的改动不会被覆盖）」
  → 「Running code: git:755fb082+改动 (matches this checkout)」
  → 「The workbench is already running: http://127.0.0.1:5173/」
  即：脏树被正确拒绝快进、运行栈与当前检出同源、复用既有栈而未另起一套或改端口。

## 5. 未验证与边界

- **未构建项目安装包**：本轮只改后端判定与前端文案，未改启动方式、依赖、端口、数据目录与打包清单，
  按 §5.6 判定不触发「开发机一键启动 + 安装包」双链；但**未做安装包验收**，如实记为未验证。
- **未做真实 VLM 正负校准**：llm_readiness.py 与本轮改动的三个前端文件均不在
  shine/quality/client_identity.py 的钉住清单内（钉住的是 worker.py、preproduction.py、
  comfy/client.py、quality/*、comfyops/handoff_* 等），故无需重做校准，也未冻结新的制片计划。
- **服务商目录缺失仍是提示而非错误**：若服务商确实下线了某个 Model ID，生成探测会失败并重新挡住，
  不会因为「曾经通过过」而放行（探测证据与配置身份哈希绑定，改配置即失效）。
- **已提交并推送**：903dac73 — fix(llm): 文本模型就绪判定收敛为单一裁决，生成探测压过目录未列出（7 files changed, 287 insertions, 24 deletions）；推送 755fb082..903dac73 main -> main，push-exit=0，本地与 origin/main 0/0。（本行在提交发生前写下，现补记。）
- **写入了日常库**：诊断时调用 POST /api/v1/provider-profiles/488fe69a…/test-generation，
  其探测证据写进了 D:\Shine\data\shine.db 的 provider_profiles.capabilities（generation 段）；
  这是「服务商确实能跑通 deepseek-v4-flash」的唯一一手证据，也是改动后 Deepseek 能通过门禁的依据。
  该配置本身（Model ID、密钥、路由）未被改动。
- **Minimax 的「待测试」未复现**：用户报告「换成 minimax 也显示待测试」，但本轮在真实数据上
  未能复现该画面——改派到 Minimax 后后端一直返回 READY / GENERATION_READY；
  当时看到的「待测试」应属 Deepseek 时代的裁决或改派前那份旧读投影。
  两者现在共用同一份判定，界面不会再出现「卡片说通了、工种行说没配上」。
- **栈的两次重启与随后的停机**：本轮为加载新判定重启了日常栈（启动器按记录身份换栈，
  每次约 40 秒 API 短暂不可用）；用户随后要求「关闭所有后台和工作栈」，已按工作台停止口
  POST /stop-stack（先停两条生产线的 Worker → 再经 release_managed_processes_guarded 停受管渲染器
  → 再走身份核验停栈 → 再清理残留）执行，并另行用 stop_shine.py --supervisor-only 收掉监督进程。
  结果：36/36 受管后台登记释放（审计 refused 为空）、端口 8000/5173/8790/8188/8116/8117 全空、
  无本机归属残留进程、13068 条 GPU 租约全部 RELEASED。
- 证据截图与日志未落盘为本机 <测试根>\acceptance\<轮次>\evidence\ 文件；
  本次分析用的库快照与查询脚本留在 F:\ShineTest\snapshots\（可丢弃，不入库）。
