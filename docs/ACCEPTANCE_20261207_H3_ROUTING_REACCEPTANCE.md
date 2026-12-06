# H3 逐镜路由方案独立验收与收尾（2026-12-07）

**结论：本机工程回归 PASS；艺术验收 PARTIAL / pending_review。** 本轮修复三处路由/身份遗漏及一处跨平台测试污染，不把工程全绿写成艺术全通过。

## 范围与依据

- 实际开发基线：本机 `main @ 485f8ff0ca3abc8c4689b1be11d6f804dd15d103`。
- 方案原稿：`origin/docs/h3-shot-routing-director-convergence-20261206:docs/plan_20261206_h3_shot_routing_and_director_prompt_convergence_v1.md`，方案提交 `a9cf1ba81eff747d8d1f91c44d0fcc77cad4df23`。按原聊天交付约定通过 `git show` 阅读，没有 checkout 或 merge 方案分支。
- 本轮独立核查原方案 §11、§13 和 `docs/ACCEPTANCE_20261206_H3_SHOT_ROUTING_AND_DIRECTOR_CONVERGENCE.md`，不以旧报告的 PASS 代替本轮执行结果。
- 用户本轮授权包含：自主修复、全量回归、commit、普通 push main、核验本地远端一致后关机；原方案聊天中禁止 push 的旧交付边界已被本轮明确授权覆盖。
- 本轮证据：`<测试根>/acceptance/20261207-h3-routing-reacceptance/evidence/`。所有测试隔离；未向云端发送作品素材，没有新建源码检出或 worktree。

## 发现与修复

| 编号 | 触发与原行为 | 修复与验证 |
|---|---|---|
| R1 | 普通 ProductionSeries 使用开启 LMS 的 Ref2VA 策略模板；实际镜头是 I2VA/FL2VA。入口在逐镜投影前检查模板，因未使用的 LMS 缺失拒绝空镜。 | 删除普通 series 的模板执行门禁，交由既有 `make_render_request` 在实际模式投影后裁决。I2VA、FL2VA 放行且明确记录未应用原因；真实 Ref2VA 仍以 `LMS_BACKEND_UNAVAILABLE` 拒绝缺件。基础策略模板保持原值。 |
| R2 | 导演包选了本机尚不可用的 `fl2v-turbo-4step`，冻结为 Ref2VA；提示词预览使用默认 FL2VA 加速可用性，显示 I2VA，再用另一套模板拼策略摘要。 | 预览与人工提示词保存读取相同的已选模板，交给唯一请求入口路由；直接显示入口返回的 `strategy_projection`，删除重复摘要计算。额外反例保护：缺失 LMS 不能阻止文本预览与人工冻结；真实 H3 请求仍检查执行依赖。 |
| R3 | 四阶解析了用户风格 LoRA 并用于图编译，但 `effective_strategy_sha256` 在纳入 LoRA 前计算。不同 LoRA 强度共用一个有效策略哈希。 | 将解析后的 LoRA 纳入同一 `GenerationStrategy` 再计算哈希；两种强度分别与共享合同计算结果一致，哈希不同。不重写任何历史 snapshot。 |
| R4 | 基线 Linux CI 在约 68 项通过后 INTERNALERROR：两个“打开成片目录”测试修改共享 `os.name` 为 `nt`，影响 pathlib 与 pytest。 | 仅替换 `folder_reveal.os` 为模块局部 Windows 模拟对象，不改宿主全局 `os`，保留原 API、Explorer 参数与窗口显示断言。基线失败日志来自 GitHub Actions run `47673358539` / job `146157430358`。 |

主要修改：

- `backend/shine/comfyops/production_series.py`：移除未投影模板的冗余执行门禁。
- `backend/shine/director/prompt_revisions.py`：预览与保存共用所选模板、显示唯一入口的策略结果。
- `backend/shine/services.py`：实际 H3 准入保留依赖裁决，文本预览与保存不承担机器执行依赖检查。
- `backend/shine/manual4/production/service.py`：有效策略哈希包含已解析 LoRA。
- `backend/tests/test_h3_routing_closeout.py`：五项针对性反例，覆盖两种帧模式、预览一致性、编辑可用性、LoRA 身份。
- `backend/tests/test_delivery_assembly.py`、`backend/tests/manual4/test_p4_production.py`：隔离平台模拟的影响范围。

没有新增数据库表、列、迁移、权重、生产状态、页面、模式路由、编译器或执行者；本轮没有修改 `client_review_identity` 钉住的源文件，未改变编译器版本与图编译代码。

## 自动化验证

定向验证使用本机后端虚拟环境，在仓库根执行，带 `SHINE_TEST_ROOT`、环回 `NO_PROXY`、`CODEBUDDY_SAFE_DELETE_ENABLED=0`、隔离 `--basetemp` 与 `-p no:cacheprovider`。

| 检查 | 实际结果 | 证据 |
|---|---|---|
| 初始既有专项（M1/M2/M3、F1/F3） | 24/24 PASS | `baseline-targeted.log` |
| 初始三项反例 | 修复前 3/3 FAIL，修复后覆盖为五项反例 | `counterexamples-before.log`、`preview-boundary-before.log` |
| 最终扩展定向 | 11 个模块、84/84 PASS | `targeted-final.log` |
| 最终后端全量 | 370 文件、8/8 clean、4,596 PASS / 3 SKIP / 0 FAIL / 0 ERROR；800.6s | `backend-shards-final.log`、`backend-final-counts.json` |
| 前端 TypeScript | `npx --no-install tsc --noEmit`，exit 0 | `frontend-tsc.log` |
| 前端全量 Vitest | 109 文件、584/584 PASS，170.06s | `frontend-vitest.log` |
| 前端构建 | `npm run build`，exit 0；Vite 1.73s | `frontend-build.log` |
| Ruff | `check backend/shine backend/alembic backend/tests scripts/run_tests.py`，exit 0 | `ruff.log` |
| Copilot 合同与知识 | 两项 `--check` 均 exit 0，40 actions / 22 knowledge / 478 discovered | `copilot-contracts.log`、`copilot-knowledge.log` |
| 隔离 Alembic | 空库 upgrade head 成功，唯一 head `f180f0010010` | `alembic-upgrade.log`、`alembic-current.log` |

最终定向模块：`test_h3_routing_closeout.py`、`test_h3_m1_strategy_projection.py`、`test_h3_m2_director_package_routing.py`、`test_h3_m3_manual4_and_ui_alignment.py`、`test_dynamic_strategy_pipeline.py`、`test_shot_prompt_revision.py`、`manual4/test_p4_production.py`、`test_delivery_assembly.py`、`test_offline_e2e.py`、`test_fl2va_f1_mode_policy_and_compiler.py`、`test_fl2va_f3_pipelines.py`。

中途全量运行期间补充了预览边界与 CI 反例，因此中途运行不作为最终代码全绿依据；最终结果以修复合拢后重新执行的完整八分片为准。本机 Windows 的全量结果也不冒充新提交 Linux 托管 CI 的结果；后者需单独读取实际回执。

最终后端命令：`pwsh -NoProfile -File ./run_backend_shards.ps1 -WorkRoot <测试根> -Shards 8 -KeepRuns 2`。最终归档：`<测试根>/shards-20261207-005944-325/`；八分片退出码均为 0，`shards_with_failure_markers=0`。

| 分片 | PASS | SKIP | 秒数 |
|---|---:|---:|---:|
| chunk-0 | 520 | 0 | 779.1 |
| chunk-1 | 598 | 1 | 749.9 |
| chunk-2 | 620 | 0 | 746.6 |
| chunk-3 | 494 | 0 | 800.1 |
| chunk-4 | 613 | 0 | 793.5 |
| chunk-5 | 570 | 0 | 752.2 |
| chunk-6 | 755 | 1 | 761.1 |
| chunk-7 | 426 | 1 | 795.0 |

提交前逐文件核验 `final-source-hashes.json`：参与最终回归的七个修改/新增源文件哈希全部一致，最终回归后没有再修改代码。

## 真实媒体复核与艺术边界

本轮未发起新 GPU 渲染。上一轮保留的 2.23.0 真机产物仍在原证据目录，本轮独立执行以下复核：

- 读取 `ab_results_v223_3seed.json` 中七阶 seed 77、四阶 seeds 1024–1027 / 2048–2051 的 12 个视频。
- 12/12 视频重新计算 SHA-256，与已存记录全部一致。
- 12/12 使用本机 FFprobe 读取视频流，均为 672×384、124 帧；FFmpeg `-xerror` 全片解码均 exit 0。
- 实际查看四张 3-seed 接触表：战争群像、I2VA 空镜、FL2VA 首尾过渡、将领近景。
- 技术复核结果保存在本轮 `historical-media-reverification.json`；它明确记录 `fresh_gpu_render=false`，不冒充本轮新推理证据。

**艺术状态仍为 PARTIAL / pending_review**：四阶 `seed=1027` 将领近景出现空祭坛跳切白底人物，复核时仍可见，不能改成 PASS，也不能用另两个通过的 seeds 覆盖它。其他视频的目视接触表核查不等于最终人工艺术接受，未进行本轮完整听审。

上一轮 RTX 5080 显存、耗时、0 OOM 数据属于上一轮实测，不是本轮新测。RTX 4070 / RTX 5090 仍未验证；真实 LMS 精修仍未新增验证；VLM / ASR 仍未校准，本轮不发布虚假校准 revision。上述边界不因离线全绿而自动消失。

## 配置、清理与交付

- 原有 `.tmp-facts/` 与 `docs/HANDOFF_20261205_STORYBOARD_BLOCKED.md` 均保留，不纳入本轮 commit。
- 开工快照保存仓库 `.env` 原字节，基线 SHA-256 为 `931B8BBAAE2E803225ACD56A00E512329509EB00F5F99025B9A98F355C25D5C8`。
- 日常栈开工时未监听；不把日常入口或运行配置指向验收目录。按用户最终关机要求，收尾不重新启动日常生产栈。
- 最终 Git、远端 CI 查询与关机命令回执留在本轮证据目录，分别使用 `git-delivery.log`、`remote-ci.json`、`shutdown.json`；本报告所在 commit 是交付源码身份，不能用本地测试结果代替远端交付核验，也不能以计划关机冒充已观察到断电。
- 已先演练、再通过既有 `clean_test_workspace.py` 清理本轮已知临时 DataDir 与 basetemp，清理 233.8 MiB、628 文件、0 错误。使用 `--keep` 保留其余全部轮次，`evidence/` 按既有规则保留；清理参数、演练和执行结果分别留在本轮 `cleanup-args.json`、`cleanup-dry-run.log`、`cleanup-applied.log`。当时运行中的八分片目录亦显式保留，后续由分片脚本自身清理。
- 最终八分片成功后，其 basetemp 已由分片脚本清除，仅保留两轮分片日志。用同一 `WorkspaceCleaner` 只读测量整个测试根的真实分配字节：1,977,166,154 bytes（1,885.57 MiB），低于 2 GiB 预算；完整保留清单见 `test-root-allocation.json`。
- 收尾再次核对 `.env` SHA-256 与开工一致；日常及上一轮隔离端口均无监听。本轮未重启日常入口作在线复验，遵从用户完成交付后关机的授权；没有把测试结果写入日常作品库。
