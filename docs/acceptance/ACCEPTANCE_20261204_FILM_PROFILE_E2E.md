# 影片类型（Film Profile）开关全链路验收 — 2026-12-04

- 轮次目录：`<测试根>\acceptance\20261204-film-profile\`
- 代码基线：`anjingdtl/shine-video-studio` `main`（`f079fdb2` + 本轮改动）
- 结论：**Phase 1 门禁全绿；Phase 2 真机 8 镜出片完成（非默认档 `documentary`）**
- 唯一事实：`StoryOutline.payload_json["pacing"]`；零数据库迁移、零平行字段、零平行流水线

## 1. Phase 1：离线改造与全量回归

| 项 | 命令 | 结果 |
|---|---|---|
| 后端全量（8 分片） | `.\run_backend_shards.ps1 -WorkRoot F:\ShineTest -Shards 8` | **8/8 clean（exit 0）**，354 个文件，`shards_with_failure_markers=0`，wall `1065.3s` |
| 新增定向 | `pytest backend/tests/test_film_profiles.py` | 12/12 通过（4 档解析、历史值兼容、4 档 L0 差异、分镜节奏、表演留白、请求边界与 Copilot 声明一致） |
| 受影响定向 | `test_film_crew.py` / `test_v4_drama_layer.py` / `test_story_preparation.py` | 39 / 13 / 11 全通过 |
| 前端全量 | `npx vitest run --no-file-parallelism` | 106 文件 / 575 用例通过（`167.78s`） |
| 前端类型与构建 | `npx tsc --noEmit`、`npm run build` | 均通过 |
| 静态检查 | `ruff check`（全部改动文件） | All checks passed |
| Copilot 契约 | `generate_shine_copilot_contracts.py --check`、`generate_copilot_knowledge.py --check` | 通过（因 API `pacing` 枚举变更，`story_outline_generate` 的 `contract_revision` 3→4 并重新生成产物） |

改动面：19 个已跟踪文件 `+572 / -226`，新增 `backend/tests/test_film_profiles.py`（252 行）。`manual4/` 与 `backend/shine/h3/compiler.py` 零改动。

## 2. Phase 2：隔离栈真机验收

### 2.1 环境与配置

- 隔离栈：`start_shine.ps1 -DataDir <测试根>\acceptance\20261204-film-profile\data -Provider comfyui`，端口 API `18860` / Web `15260` / Supervisor `18760`，`SHINE_RUNTIME_ENV_PATH` 指向隔离 `.env`；全程未触碰日常端口与 `<日常数据目录>`。
- 渲染器：沿用本机规范安装（端口 `8188`），未复制权重。
- 文本模型：按用户授权**只读**复用日常密钥库（SQLite `mode=ro` + DPAPI 内存解密），经隔离栈自身 API 重建 2 个 provider 与 15 条角色路由；密钥未打印、未写入仓库/报告。`/llm/readiness` = `READY`（14 个必需角色 `GENERATION_READY`）。
- 基础配置：一键整备 9/9 步 `DONE`，`/setup/verdict` = `READY`（`runtime_status=ACTIVE`、`services_verified=true`、无 blockers）。
- 影片类型：**`documentary`（纪录 / 纪实片，非默认档）**；源文档为本轮自写原创短文（`evidence\source_document.txt`）。

### 2.2 唯一事实的全链路核验

| 阶段 | 核验到的事实 |
|---|---|
| Stage 1 大纲 | `StoryOutline.payload_json["pacing"]="documentary"`、`pacing_label="纪录 / 纪实片"`；合并提示词注入该档 `outline_instruction` |
| Stage 2 文学 | 2 个 `DramaSceneScript`（3 拍 / 5 拍）；每个 `drama_scene` crew 任务落库的 `production_context.film_profile="documentary"`（架构任务不带该字段：它不读影片类型）；L0 门禁按该档阈值与开关裁决 |
| Stage 3 分镜 / 表演 | 2 个 `SceneShotBoard`（3 镜 + 5 镜 = **8 镜**），chunked Stage A/B1/B2/B3 + 表演；`scene_board` 任务的 `production_context.film_profile="documentary"`；`compute_pre_speech_budget` 读该档 `acting_pause_multiplier=0.9` |
| Stage 4 素材 | 7 项需求 → 7 张 Qwen-Image 真机候选（`is_mock=false`，技术 QC `pass`）→ 7 个主素材晋升并回绑镜头 |
| Stage 5 导演包 | `package_revision=1`；策略 `h3-ref2va-int8-convrot` + `pdd8` + `second_pass.enabled=false` + `upscale.enabled=false`；画幅 `672×384@24fps`（0.5x） |
| Stage 6 H3 编译 | 8 镜提示词全部编译；`non_diegetic_music: N/A`；Ref2VA `<Subject 1>`（人物主图）+ `<Picture 2>`（环境参考）锚定 |
| 出片 | 8/8 镜 `PASSED`（`provider=comfyui`、`mode=Ref2VA`）；2 个 production series（6+2 镜）`COMPLETED`；delivery order `DELIVERED` |

### 2.3 出片结果

- 8 个镜头 mp4（`1,026,010`–`2,272,963` bytes，各带独立 `prompt_graph_sha256`）。
- 成片 `..._视频_001-008镜_01集.mp4`：`12,214,164` bytes；ffprobe `h264 672×384 24fps 1604 帧 + aac`，时长 **66.854s**。
- 质量门：`technical passed ×8`；`audio / semantic / style` 均为 `not_run`（advisory 审片未运行，不阻塞生产）；`final needs_review ×8`——**未做人工艺术验收**，技术交付不等于艺术验收。

## 3. 不变量核验

- **Ref2VA-only**：8 镜全部 `mode=Ref2VA`，无文字直出镜头。
- **人物参考图至上**：有出场人物的镜头均锁定 `<Subject 1>` 人物主图。
- **BGM 禁用**：`non_diegetic_music: N/A`。
- **H3PromptCompiler 内核零分叉**：`git diff` 未触碰 `backend/shine/h3/compiler.py`。
- **manual4 严格隔离**：`git diff --name-only` 无 `manual4` 命中。
- **100% 向后兼容**：`compact`/`balanced` → `narrative_drama`、`relaxed` → `art_house`、空值与未知值 → 默认档；请求边界仍接受历史三值并映射。

## 4. 未验证与边界（如实记录）

1. 4 档中**只有 `documentary` 做了真机出片**；`art_house` / `commercial` 仅由单测覆盖阈值、节奏指令与留白倍率，未做真机渲染。
2. `final` 门禁为 `needs_review`，本轮未做人工艺术验收。
3. advisory 审片（VLM/ASR）未运行（`not_run`），符合「审片不阻塞生产」。
4. 四阶段线的 Stage 3（`director/pipeline.py` 的 draft 分镜链）不走 `drama` / `scene_director` / `acting_director`，本轮只把 `pacing` 透传到它的 Stage 2 文学 QA（`qa.check_scene_script`）；该线 Stage 3 没有影片类型的消费点，未额外造字段去喂它。
5. Copilot 声明的 `pacing` 枚举已同步为 4 档 + 历史三值（`contract_revision=4`），生成产物随之更新。

## 5. 证据位置（仅本机，不入库）

`<测试根>\acceptance\20261204-film-profile\evidence\`

- `delivered_ep01_8shots.mp4`（成片）、`shot01.mp4`（单镜）、`materials\*.png`（7 张主素材 + 1 张连续性尾帧）
- `shot01_h3_prompt.json`（Stage 6 编译产物）、`ledger_film_profile_chain.txt`（各阶段 `film_profile` 落库证据）、`ledger_render_facts.txt`（series / job / attempt / 质量门 / delivery 事实）、`delivered_ffprobe.json`
- `start_stack.log`、`start_stack_2.log`、`source_document.txt`、`api_routes.txt`、`repo_env_snapshot.bin`

## 6. 收尾

- 隔离栈按身份停机（`scripts/stop_shine.py --data-dir`，退出码 0），受管进程先经工作台唯一关闭动作 `POST /api/v1/setup/managed-processes/release` 释放；`18860 / 15260 / 18760 / 8188` 无监听。
- 仓库根 `.env` 与开工快照逐字节一致（SHA-256 `931b8bbaae2e803225acd56a00e512329509eb00f5f99025b9a98f355c25d5c8`）。
- 本轮清理（**只清本轮条目**，不触碰测试根其它轮次）：
  - `acceptance\20261204-film-profile\data` 整棵删除（574 MiB；删前核对：无 junction/符号链接、无真实 safetensors 权重副本、无日常栈引用）；
  - `manual\20261204-film-profile` 下的 pytest basetemp（`bt*`）与一次性数据目录删除，日志与诊断脚本保留；
  - `acceptance\20261204-film-profile\evidence`（23.6 MiB）保留。
- 未执行测试根全域 `clean_test_workspace.py --apply`：其演练清单包含 `backup-v2-p0-20261120`（`AGENTS.local.md` 明确「未获用户进一步裁定前不得删除」的日常库备份），全域清理需用户单独授权。
