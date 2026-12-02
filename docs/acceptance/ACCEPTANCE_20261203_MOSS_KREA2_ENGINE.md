# MOSS + Krea 2 素材工坊验收 · 2026-12-03

基线 `ea8c0435`，在 `main` 原检出实施。规格为 [MOSS + Krea 2 单租约设计](../plan_20261203_asset_center_moss_krea2_engine.md)。本机证据位于 `<测试根>\acceptance\20261203_moss_krea2\evidence\`。

## 阶段 1 · 离线研发与自动化

- 图像任务继续写入 `LibraryRenderTask` 及既有尝试台账。单图和混合表共用出图 Worker 与 `IMAGE` 租约。MOSS 起底图记录为 `intermediate_stage1`，Krea 通过同一租约精修后产出待审核版本。混合表在 Krea 释放模型后沿用现有 Qwen 编辑顺序和拼表逻辑。
- 素材中心能力接口按引擎与请求模式读取模型字节核验、原生节点合同和 `validation_only` 回执。MOSS 文生图需具备人物、场景、道具三类证据，Krea 单图精修和 2K 各有对应样例证据。工坊提供引擎切换、精修强度、快速起底、混合视图和服务端阶段进度。
- Qwen 基础图 SHA256 `83a2bafb67af29f3a8a5a4b4572f19f940ff5f2c31b64b0cef024eb726d42d85`。`qwen_workflow.py`、`qwen_image_standard.py`、`character_sheet.py`、`scene_sheet.py` 与基线逐字节一致。兼容测试覆盖既有请求幂等键、版本和运行时指纹。
- 新增后端 17 项专项测试通过。定向回归 218 项通过。审计码修复后复跑 45 项通过。Vitest 为 104 个文件、557 项通过，TypeScript、Vite、Ruff、Copilot 契约检查及空库 Alembic 升至 `f180f0010010` 均通过。
- 第一轮八分片暴露两项审计码匹配失败，已复用旧事件码并定向复验。第二轮 `shards-20261203-004404-434` 的 8 个分片全部退出 0，351 个文件中 4,304 项通过、3 项按原设定跳过。
- 离线隔离栈确认引擎切换、四个互斥模式置灰、参数控件、混合提示和待验证卡片。截图为 `offline-workshop-*.png`。隔离启动与停止已完成，API、Web 和 Supervisor 端口已释放。

## 上游合同

- ComfyUI 候选为稳定 tag `v0.42.1`，commit `63be2f9b82ad0dac88a7ceaa28a9cf3154125a18`。官方 commit 归档为 `13,499,302` 字节，SHA256 `e0b4b5ea7182b953787aaea5263af5365ec7616c0a56b14ab1dcc2f6e6b2e747`。 [官方发布记录](https://github.com/Comfy-Org/ComfyUI/releases/tag/v0.42.1)
- MOSS 使用 `CLIPLoader.type=moss_image` 与 `EmptyFlux2LatentImage`，按官方模板的 FLUX.2 潜空间选择节点。Krea 使用 `CLIPLoader.type=krea2`、`VAEEncode` 及 8 步蒸馏采样。使用公开节点 API，权重来源和许可钉在部署清单。 [MOSS 原生支持](https://github.com/Comfy-Org/ComfyUI/pull/17095) [MOSS 工作流](https://github.com/Comfy-Org/workflow_templates/blob/main/templates/image_moss_image_t2i.json) [Krea 工作流](https://github.com/Comfy-Org/workflow_templates/blob/main/templates/image_krea2_turbo_t2i_int8.json)

## 阶段 2 · 受管升级与真机

### ComfyUI 升级与既有基线

- 规范安装从 `v0.39.0` / `b0b743566f65daafc423b4fea8a2fbda94b3384a` 切换至 `v0.42.1`。八项配套 wheel 已按实际安装文件钉住，三个 Windows 清单与归档、wheel 源清单逐文件一致。安装磁盘预算沿用原实测值，加上八项替换 wheel 的实际安装占用作为保守上界。`comfy-pip-check-before.log` 与 `comfy-pip-check-after.log` 记录同两条既有约束冲突（Qwen TTS 的 Transformers 与 rembg 的 Pillow）。
- 回滚依据为 `comfy-source-before.txt`、`comfy-deps-before.json`、`comfy-rollback-packages.txt`、`comfy-rollback-wheels/` 和 `comfy-wheel-hashes.json`。回滚时先经工作台释放受管进程，切回旧 commit，使用留存 wheel 执行离线 `pip install --no-index --no-deps`，复核环境及 Qwen/H3 合同。
- `comfy-system-stats-v0421.json` 和 `comfy-object-info-baseline.json` 来自 `v0.42.1` 受管进程。Qwen T2I 和 I2I 节点、输入与输出均匹配。素材中心两次真实小样均为 `CANDIDATE_READY`，落盘 `qwen-t2i.png`、`qwen-i2i.png`。一键整备还通过了 INPAINT、MULTIREF、WARDROBE、RGBA 的真实小样。
- H3 `Ref2VA` 快速镜 `10dd7249-d1a5-4d48-81d5-4e88f6505944` 执行 INT8 ConvRot / PDD 8 步 / `672×384`，关闭二采与 2×。真实回执 `0a0cd77b-2d1a-400e-a129-9d7920a14054` 产出 4.458 秒 H.264/AAC 视频，`PASSED`，全量解码退出 0。视频 SHA256 为 `5055d6d54377fdc967cf1d79eab4ff08cc8c255b1f47822fe12efc9576c4fd26`，艺术验收为 `pending_review`。
- wheel 锁更新后，既有激活快照按原规则失效。原整备任务 `setup-51b0533e3d6e` 两次在相同节点配置的原子替换中遇到 `WinError 5`。修复后复用内容相同的配置文件，原任务续跑至 `DONE`，`/setup/verdict` 恢复为 `READY / ACTIVE`。隔离队列内的首个 MOSS 样例沿用原任务 ID，首次提交发生在运行合同重新激活后。

### 实机节点与权重

`comfy-object-info-with-models.json` 为权重就位后抓取的节点清单。`moss-native-node-contract.json` 记录两种运行模式的类名、输入键、枚举值和节点输出检查，三个图段检查均通过。

| 角色 | 字节数 | 实机 SHA256 |
|---|---:|---|
| MOSS SFT INT8 ConvRot | 5,413,698,958 | `b4d1475bc7eeffd7b809e82ea13a1fba1fb85c4e18365af3813722faa5c0fe4f` |
| MOSS Qwen3.5-9B W4A8 GPTQ | 7,343,591,088 | `4cc6a1543ad2061806da46f35f90cadb4801dcba246c44782cf42ec0feb6407c` |
| MOSS FLUX.2 small VAE | 249,521,340 | `d8d52ba036475f5fb07c8b435e176d3d97ebfa82f0d1a1c317f9cc1e25bd013b` |
| Krea Turbo INT8 ConvRot | 13,492,686,496 | `8e4eeda70dd5037ab1ba2bef6b417f9f901e26093117cf397f741fc1fdaaf3f1` |
| Krea Qwen3-VL-4B FP8 | 5,242,467,968 | `54bd5144df0bbc25dd6ccadfcb826b521445a1b06ae5a42570bdd2974ca87094` |
| Krea Qwen Image VAE | 253,806,246 | `a70580f0213e67967ee9c95f05bb400e8fb08307e017a924bf3441223e023d1f` |

六项默认权重全部匹配。MOSS Base 和 4 步快速 LoRA 有固定发布源的字节与 SHA256，本轮选用 SFT 50 步，两个选装文件的本机核验记 `NOT RUN`。Qwen 多视角 LoRA 复用包库原件，318,819,792 字节，SHA256 `548c57977c3f1c09c2c9e5f4e83e930cbc6f719c878a576ab8666ce29fef39b6`。隔离配置只保留链接。

### 素材中心真实任务

| 请求 | 真实任务 ID | 结果 |
|---|---|---|
| 人物 T2I | `48dfdbb2-e3f1-453e-84a1-793670f851c4` | `512×512`，两段提交成功 |
| 场景 T2I | `84b76936-c255-4bbb-8ec9-3368d8ac1eb8` | `512×512`，两段提交成功 |
| 道具 T2I | `43ebaa55-d1e7-453a-85a8-73af4ad1aeb6` | `512×512`，两段提交成功 |
| Qwen 底图 I2I，`denoise=0.35` | `be69f07b-c906-471a-879b-4651b93129a9` | `512×512`，一次 Krea 提交。杯口、摆位和外轮廓基本保持，釉色偏浓 |
| 混合角色五视图 | `2138d850-bc02-4dbd-b694-fc50885eb96e` | `3584×2016`。MOSS 起底、Krea 精修、Qwen 五次编辑，正面及 3/4 肩上照加前、侧、后三张全身照齐全 |
| 混合场景四视图 | `48b282b1-c32d-46fd-a835-fcd65eff8159` | `2752×1600`。MOSS 起底、Krea 精修、Qwen 三次编辑。保留车站钟墙、窗格、木椅和梁架，首个样例的反打角度偏小 |

人物、场景、道具三类真实验证样例共同把 `MOSS_KREA2_T2I` 推进到 `READY`。Krea 精修的单段样例把 `MOSS_KREA2_I2I_REFINE` 推进到 `READY`。前后两次隔离整备得到同一个 Qwen 运行时指纹 `3e357667fe84d0c4e592fb16ee4e48b2b56f6ef4a616e39954b87204a806f85e`。

首套人物任务 `d0e30664-ae34-4ae3-9118-62ca156c7a76` 的输入强调全身，正面肩上栏实际保留全身。随后改用肩上肖像作为独立样例的起底描述，复核通过五栏构图。五栏的发型、藏青外套与深色裤装一致。总表边缘实测 RGB `232,234,237`（`#E8EAED`），摄影棚图块内保留光影过渡。

场景补测 `be476d64-de44-43b4-a457-da3ef2e018e5` 用红砖、蓝门、钟面与侧边储罐区分方向，实机完成五次提交和四栏合成。左侧广角有可见变化，右侧偏正面，反打仍带正面钟和门，并表现为近似镜像。两套场景的技术交付通过，物理视角一致性目检为 `PARTIAL`，严格 180° 反打未通过。两套原图留档，候选等待用户评审。

2K 任务 `9b194392-cca3-4ea3-b28d-cb80094a6f36` 完成两段，像素为 `2048×1152`。`capabilities-final.json` 中 `T2I`、`I2I_REFINE`、`2K` 均为 `READY`。重新加载隔离工坊后，三个能力卡片均显示「本机已验证」。实机 API 与图片工坊截图分别保存在 `capabilities-final.json` 和 `real-workshop-all-ready.png`。

### 租约与显存

`real-moss-ledger-and-telemetry.json` 包含 9 个真实新引擎任务、33 次提交、逐次图摘要和输出校验。每个任务的图阶段匹配同一条独占租约。八张 MOSS 起底图均以 `intermediate_stage1` 存放，逐图摘要匹配，库中无对应正式版本。单图精修仅有一次 Krea 提交。

`renderer-allocator.jsonl` 记录阶段交界的渲染器 allocator 实测。首张人物样例在两段之间的队列为空、活跃 tensor 为 9.4 MiB。混合角色样例在 MOSS → Krea、Krea → Qwen 的两次交界也均观测到 9.4 MiB。所有任务正常结清，渲染器日志无 CUDA OOM，21 条 GPU 租约全部 `RELEASED`。受管关闭回执证明进程退出、Job Object 清空与端口释放，关停后整机 GPU 占用为 644 MiB。

| 实跑范围 | 整机显存峰值（MiB） | 整机 RAM 峰值（MiB） |
|---|---:|---:|
| Qwen T2I | 15,422 | 19,019 |
| Qwen I2I | 15,323 | 18,940 |
| H3 PDD 8 步 | 15,471 | 23,200 |
| MOSS + Krea 2 单图、混合与 2K | 15,491 | 21,253 |

峰值来自实跑窗口内 `nvidia-smi` 与 Windows 物理内存采样，各列独立取峰。渲染器 allocator 与整机占用分别记录在 `renderer-allocator.jsonl` 和 `host-telemetry.csv`。

### 启动器与日常配置交还

- 从仓库外调用根启动器。占用 `8000` 的监听 PID 前后一致，隔离 API 转至 `8001`，Web `5173`，两端 HTTP 200。隔离栈经 `stop_shine.py` 完整停止，`8001`、`5173`、`8791`、`8197` 均无监听。
- 原入口随后打开日常库。API `8000`、Web `5173`、Supervisor `8790`；登录态不参与验证。Web 与 API HTTP 200，Worker 在线，项目管理读到 7 个作品（四阶 4 个、七阶 3 个）。运行合同维护前后的作品 ID 一致。启动配置 `.env` 与开工备份逐字节一致。
- 日常 H3 配方通过原整备入口重新验证原实例、同一安装目录及 `8188`，任务 `setup-e1b9d13f7b03` 为 `DONE`，`/setup/verdict` 为 `READY / ACTIVE`。日常操作仅更新运行合同，使用已在本机的文件，下载 0 字节。整备将 handoff adapter 切到现有的受管运行目录，两个 Python 文件的 SHA256 与原副本相同，原副本仍在。MOSS 样例与其就绪回执均在隔离库产生，日常库通过自己的能力卡片取得对应样例证据。
- 截图复核后的隔离栈已停止，`18711`、`15171`、`18790`、`8197` 均无监听。清掉隔离 DataDir 的 361 个文件和临时检查目录的 2,608 个文件，分别释放 414.6 MiB 和 700.8 MiB。拆除一条 LoRA 目录链接后复核包库原件 SHA256。两轮失败分片的 basetemp 合计清理 9,515.0 MiB，保留分片日志。

### 阶段 2 自动化与安装包

第一遍复跑有两项旧部署体积断言失败，断言同时重复保存了旧清单的合计值。修复后从实际发布清单计算总量，并逐文件核对归档及 wheel 源清单。前端首次并行复跑遇到分镜栏事件晚于提示刷新的竞态，测试等待同一个「按新设定重新生成分镜」按钮实际出现，点击及请求断言均保留。修复后复验了 19 项素材引擎和包清单测试、31 项整备复用测试以及 19 项工坊和分镜投影测试。

最终八分片 `shards-20261203-070412-355` 全部退出 0，4,304 项通过、3 项按既有条件跳过。前端 104 个文件、557 项通过，TypeScript、Vite、Ruff、后端锁文件 dry run 通过。分片临时目录清理后，测试根真实占盘约 1.13 GiB，低于 2 GiB 预算。证据为 `backend-shards-stage2-final.log`、`frontend-vitest-stage2-final.log` 与 `final-regression-and-test-root.json`。

Windows 包从本机已提交树构建，构建记录为 `package-build-verify.log`，包 SHA256 与逐文件清单校验以该回执为准。全新 Windows 的完整下载和首装未运行。

### 交付关停

2026-12-03 按用户指示结束工作。关停前排队任务、运行任务和工作中的受管后台均为 0。通过 `stop_shine.py` 停止日常 API、Web、Worker 和 Supervisor，确认日常端口 `8000`、`5173`、`8790`、`8188` 及本轮隔离端口均无监听。活动及待对账 GPU 租约为 0，三条历史 `NEEDS_REVIEW` 记录保留。`.env` 的 SHA256 与开工记录一致。

清理演练确认本轮隔离 DataDir、临时文档目录、分片 basetemp 和安装包解压目录均已清理。正式规格、验收报告、安装包及本机证据已保留。关停与清理复核见 `delivery-shutdown-after.json` 和 `delivery-cleanup-dry.log`。

## 改动文件

- 引擎策略和运行时：`backend/shine/materialprep/engines/{__init__,base,registry,qwen21,moss_krea2}.py`、`backend/shine/materialprep/{runtime,execution}.py`。
- 素材中心及授权：`backend/shine/{api_asset_center,api_loras}.py`、`backend/shine/asset_center/{contracts,evidence,execution,service}.py`、`backend/shine/comfyops/loras.py`、`backend/shine/copilot/declarations.py`、`backend/shine/support/generated/copilot_contracts.json`、`backend/shine/support/knowledge_manifest.json`。
- ComfyUI、清单和安装包：`backend/shine/comfyops/{connectivity,deployment}.py`、`config/deployment/_upstream-pins/{archives,runtime-disk,wheels}.json`、`config/deployment/{moss-krea2,h3-ref2va,h3-ref2va-lowend-candidate,h3-ref2va-nvfp4-lowend}-windows-x64.json`、`scripts/{build_test_package.ps1,generate_deployment_catalog.py}`、`packaging/windows/{START_HERE,TESTER_CHECKLIST}.md`。
- 工坊：`frontend/src/asset-center/{AssetsWorkspace.tsx,api.ts,assets.css}`。
- 回归：`backend/tests/{test_moss_krea2_engine,test_new_machine_setup,test_package_entrypoints,test_setup_machine_reuse}.py`、`backend/tests/manual4/{test_p5_delivery,test_p6_ux_fixes_round}.py`、`frontend/src/test/{assetsWorkspace,storyboardProjection}.test.tsx`。两处四阶测试修改仅整理 Ruff 导入顺序。
- 规格和验收：`docs/plan_20261203_asset_center_moss_krea2_engine.md`、`docs/acceptance/ACCEPTANCE_20261203_MOSS_KREA2_ENGINE.md`。逐文件行数见本机证据 `git-change-stat.txt`。
