# Shine 素材中心独立图像引擎线路设计规格：MOSS-Image + Krea 2（方案 A：单租约两段执行）

- **文档编号**：`plan_20261203_asset_center_moss_krea2_engine`
- **日期**：2026-12-03
- **目标版本**：Shine Video Studio 素材中心多引擎扩展（保留 `Qwen-Image-2.1` 全链路零回归）
- **权威基准**：`AGENTS.md`（三原则：一套事实、一个裁决、一个执行者）、`backend/shine/materialprep/qwen_workflow.py`、`backend/shine/asset_center/`

---

## 1. 目标与全量落地范围

在完整保留现有 `qwen_image_2_1` 体系（模型、图哈希、就绪指纹、全部 6 种模式及多视图表**一字节不变**）的前提下，在素材中心新增独立引擎线路 `moss_krea2`，采用**方案 A（单 GPU 租约内两段顺序执行）**，一次性落地以下全部能力：

| 能力项 | 引擎线路 | 执行链路 | 说明 |
| :--- | :--- | :--- | :--- |
| **T2I 单图**（角色/服装/场景/道具） | `moss_krea2` | Stage 1 MOSS-Image T2I → `free_models()` → Stage 2 Krea 2 Turbo 低重绘精修 | 复刻 Midjourney 级构图与光影材质质感 |
| **T2I 角色定妆照（5 视图）** | `moss_krea2` + `qwen_image_2_1` 混合 | Step 0 走 MOSS+Krea2 起底（保留 `#E8EAED` 棚拍规范）→ Step 1~4 交回 Qwen 多视角 I2I | 复用 `_execute_t2i_character_sheet` 现有编排，零重写多视角逻辑 |
| **T2I 场景四视图（4 视图）** | `moss_krea2` + `qwen_image_2_1` 混合 | Step 0（`front_wide` 1344×768）走 MOSS+Krea2 起底 → Step 1~3 交回 Qwen 多视角 I2I | 复用 `_execute_t2i_scene_sheet` 现有编排 |
| **I2I 质感精修** | `moss_krea2`（Krea 2 单段） | 跳过 Stage 1，直接对用户选定的 1 张参考底图/已有素材执行 Krea 2 Turbo 低重绘精修 | 支持给 Qwen 产图或外部上传图一键叠加 MJ 级电影光影与皮肤/织物微纹理 |
| **MULTIREF / WARDROBE / RGBA / INPAINT** | `qwen_image_2_1` 专属 | 保持现有 Qwen 编辑图与本机遮罩抠图 | 选中 `moss_krea2` 时契约层返回 `422 ENGINE_MODE_UNSUPPORTED`，前端显式置灰提示 |

---

## 2. `AGENTS.md` 三原则架构审计

| 原则 | 唯一落点 / 入口 | 本次设计如何严格遵守（避免平行链路） |
| :--- | :--- | :--- |
| **一套事实** | `LibraryRenderTask`、`config/deployment/`、`ImageRuntimeConfig` | 1. **不新建任务表**：在 `LibraryRenderTask.payload` 内新增 `image_engine`（默认 `"qwen_image_2_1"`）与 `engine_params`，完全向后兼容历史记录与幂等哈希 `request_hash`。<br>2. **同构部署清单**：在 `config/deployment/` 下新增平级文件 `moss-krea2-windows-x64.json`，沿用 `qwen-image-2.1-windows-x64.json` 的精确字节数 + SHA256 + 许可字段。<br>3. **独立指纹互不污染**：`runtime_fingerprint` 按 `engine_id` 计算，MOSS+Krea2 的就绪态不影响 `qwen_image_2_1`。 |
| **一个裁决** | `backend/shine/api_asset_center.py::_capabilities` | 1. `_capabilities(db, settings)` 仍是唯一能力真相源，向 `POST /asset-center/image-jobs` 与前端 `AssetsWorkspace.tsx` 同步输出 `engines` 视图与 `MOSS_KREA2_*` 能力项。<br>2. 严格保留三关实证门禁：权重 SHA256 核验 → 实机 `object_info` 节点合同核验 → 真实本机验证小样（`validation_only=True`）成功后方可晋升 `READY`。 |
| **一个执行者** | `backend/shine/asset_center/execution.py` + `resource_slot("IMAGE")` | 1. 不新增 Worker 进程、不新增 GPU 锁。<br>2. 通过 `backend/shine/materialprep/engines/` 策略层路由图构建与提示词适配；`_execute_one`、`_execute_t2i_character_sheet`、`_execute_t2i_scene_sheet` 仍是唯一执行者。<br>3. Stage 1 产出的 MOSS 中间底图仅作为技术衍生品记录在 `provenance.intermediate_stage1` 与 `LibraryTaskAttempt` 中，**严禁自动晋升**为正式资产版本（遵守 `AGENTS.md` §3.1）。 |

---

## 3. 核心技术设计

### 3.1 底层前提：受管 ComfyUI 升级至 `>= v0.42.0` 与节点合同审计
- **现状钉死位置（共 5 处，当前均为 `b0b743566f65daafc423b4fea8a2fbda94b3384a` / `v0.39.0` 基线）**：
  1. `config/deployment/_upstream-pins/archives.json`
  2. `config/deployment/h3-ref2va-windows-x64.json`
  3. `config/deployment/h3-ref2va-lowend-candidate-windows-x64.json`
  4. `config/deployment/h3-ref2va-nvfp4-lowend-windows-x64.json`
  5. `backend/shine/comfyops/connectivity.py`（L39）
- **升级目标**：升级至包含 MOSS-Image 原生节点（提交 `e087d8f6` 之后，即 `ComfyUI >= v0.42.0`）与 Krea 2 原生节点的已发布稳定 tag/commit，同步对齐配套依赖（`requirements.txt` / `comfyui-workflow-templates` 等）。
- **刚性规则**：
  1. **禁止引入非官方 HF Loader 自定义节点**，统一走 ComfyUI 原生节点并受 `validate_against_object_info` 约束。
  2. **升级前必须保留可回滚快照**：先记录当前受管 ComfyUI 目录与 commit，再升级本机受管 ComfyUI 实例并同步更新上述 5 处钉死哈希与 zip SHA256/大小。
  3. **实机 `/object_info` 合同回填**：启动升级后的 ComfyUI，抓取真实 `/object_info`，核对并锁定 `moss_krea2.py` 的节点类名/输入参数名与 `moss-krea2-windows-x64.json` 的精确字节数和 SHA256。
  4. **既有基线零回归**：升级后必须立即验证 **MiniMax-H3**（按快速实机配方：0.5x 分辨率、无二采、无 2X、PDD 8 步）与 **Qwen-Image-2.1**（`T2I` / `I2I`）完全正常，确认无破坏后才合入主线。

### 3.2 引擎策略层抽象（`backend/shine/materialprep/engines/`）

新增轻量策略包，彻底解耦「图像引擎实现」与「素材中心编排」：

```text
backend/shine/materialprep/engines/
├── __init__.py
├── base.py          # ImageEngineSpec / EngineReadiness / GraphStage 协议定义
├── registry.py      # ENGINE_QWEN_2_1 = "qwen_image_2_1", ENGINE_MOSS_KREA2 = "moss_krea2"
├── qwen21.py        # 零改动包装 qwen_workflow.py 与 qwen_image_standard.py
└── moss_krea2.py    # MOSS-Image Stage 1 + Krea 2 Turbo Stage 2 图构建、提示词适配与清单
```

**不变量保证**：`qwen21.py` 直接委托现有 `qwen_workflow.base_graph`、`qwen_workflow.runtime_fingerprint` 与 `qwen_workflow.declared_output_slot`，确保现有 `qwen_image_2_1` 的 `BASE_GRAPH_SHA256`、`fingerprint` 和所有单测 100% 不变。

### 3.3 方案 A：单租约两段执行状态机与 ComfyUI API 图合同

#### Stage 1：MOSS-Image T2I 起底图（`moss_stage1_graph`）
- **核心节点**（最终输入名以实机 `>= v0.42.0` `object_info` 为准）：
  - `UNETLoader`：`moss_image_sft`（或 `moss_image_base`）量化权重（INT8/FP8）
  - 可选 `LoraLoaderModelOnly`：当 `use_moss_fast_lora=True` 时挂载 4 步加速 LoRA
  - `ModelSamplingAuraFlow`：`shift=5.0`（multiplier=1，原生 MOSS 必需）
  - `CLIPLoader`：`type="moss_image"`，加载 `qwen3.5-9b` 量化权重
  - `VAELoader`：加载 `FLUX.2 VAE`
  - `CLIPTextEncode`（正向/负向）+ `EmptySD3LatentImage`（宽高对齐 32 倍数，满足 MOSS 16 倍数与 Shine 32 倍数双约束）
  - `KSampler`：标准默认 `steps=50, cfg=3.0, sampler_name="euler", scheduler="simple", denoise=1.0`（开启 4 步加速 LoRA 时 `steps=4, cfg=1.0`）
  - `VAEDecode` → 单一声明输出节点 `SaveImage`（`OUTPUT_NODE = "561"`）

#### 显存切换屏障（同一 GPU 租约内）
1. 在 `resource_slot(factory, "IMAGE", _IMAGE_BUDGET_MB, release_models=release_models)` 内完成 Stage 1 轮询与收图（字节流 + PNG 尺寸/哈希校验）。
2. 将 Stage 1 原图按 `purpose="intermediate_stage1"` 写入素材中心媒体存储（生成 `stage1_media_id`，**不创建公开 `LibraryVersion`**），记录进 `LibraryTaskAttempt`（`stage="moss_stage1"`）。
3. **显式调用 `client.free_models()`** 释放 MOSS-Image 5B DiT + Qwen3.5-9B 显存与缓存。
4. 将 Stage 1 PNG 通过 ComfyUI `/upload/image` 上传，获得 `uploaded_stage1_name`。

#### Stage 2：Krea 2 Turbo 质感精修图（`krea2_refine_graph`）
- **复用场景**：既作为 `T2I` 的第二段，也直接作为独立 **`I2I` 质感精修模式**的唯一执行段（此时输入图为用户指定的 1 张参考底图）。
- **核心节点**：
  - `UNETLoader`：`krea_2_turbo` 量化权重（INT8/FP8）
  - 可选 `LoraLoaderModelOnly`：兼容用户挂载的 Krea 2 风格 LoRA（与 Qwen LoRA 按 `engine_compatibility` 严格隔离，防止跨架构误挂）
  - `CLIPLoader`：加载 `qwen3vl_4b` 量化权重（Krea 2 原生文本编码器）
  - `VAELoader`：加载 `qwen_image_vae.safetensors`
  - `LoadImage`（加载 Stage 1 上传图或 I2I 底图）→ `VAEEncode`
  - `KSampler`：**严格锁定蒸馏参数** `steps=8, cfg=1.0, sampler_name="euler", scheduler="simple"`，`denoise` 读取 `engine_params.refiner_denoise`（默认 `0.35`，合法范围 `[0.15, 0.60]`）
  - `VAEDecode` → 单一声明输出节点 `SaveImage`（`OUTPUT_NODE = "661"`）
- 完成后记录第二条 `LibraryTaskAttempt`（`stage="krea2_refine"`），将最终成品落库为 `LibraryVersion`，并在 `provenance` 中写入：
  ```json
  {
    "image_engine": "moss_krea2",
    "execution_topology": "single_lease_two_stage",
    "stage1_moss_media_id": "<media_id>",
    "stage1_graph_sha256": "<sha256>",
    "stage2_graph_sha256": "<sha256>",
    "refiner_denoise": 0.35,
    "moss_variant": "sft",
    "use_moss_fast_lora": false
  }
  ```

### 3.4 角色定妆照 & 场景四视图融合规则
- 在 `_execute_t2i_character_sheet`（L1946）和 `_execute_t2i_scene_sheet`（L2186）中：
  - 当 `payload.get("image_engine") == "moss_krea2"` 时，**Step 0** 调用 `moss_krea2` 的两段执行产出高清底图（角色保留 `#E8EAED` 中性灰棚拍底与正面全身/半身规范；场景为 `1344×768` `front_wide`）。
  - **Step 0 完成后调用 `client.free_models()`**，随后 **Step 1~N** 无缝进入现有的 `Qwen-Image-2.1 I2I + Qwen 多视角镜头 LoRA` 生成其余视角并拼合 16:9 总表。
  - **前置就绪检查**：当 `image_engine == "moss_krea2"` 且开启 `character_sheet_mode` 或 `scene_sheet_mode` 时，裁决口要求 **`MOSS_KREA2_T2I == READY` 且 `QWEN_IMAGE_CHARACTER_SHEET`（或 `QWEN_IMAGE_I2I` + 多视角 LoRA）`== READY`**，缺一则明确具名阻塞原因，不静默降级。

### 3.5 提示词适配与既有不变量保护
- **严禁改动**：`drama.py`、文学 V5.1、`H3PromptCompiler`（`2.13.0`）。
- **Director Style 规则沿用**：完全复用现有 `apply_director_style` 逻辑——`scene` 注入 `lighting + color + texture`，`character` / `prop` 仅注入 `color + texture`（不注入环境光污染 `#E8EAED` 棚拍底色）。
- **两段提示词策略**：
  - Stage 1（MOSS）：保留清晰主体、构图、服饰与环境锚点（复用 `strip_quality_slogans` 去口号）。
  - Stage 2（Krea 2）：默认复用同一确定性英文自然语言提示词，并可在 `scene` 模式下附加轻量材质/胶片质感强化短语（确定性拼接，不引入不可复现的随机 LLM 改写，保证 `prompt_sha256` 可审计）；`character`/`prop` 棚拍底图不加环境光污染词。

---

## 4. API 契约与前端交互设计

### 4.1 后端 API 变更（向后 100% 兼容）
1. **`ImageJobRequest`（`backend/shine/api_asset_center.py`）新增可选字段**：
   ```python
   image_engine: Literal["qwen_image_2_1", "moss_krea2"] = "qwen_image_2_1"
   engine_params: dict[str, Any] = Field(default_factory=dict)
   # 允许键白名单（contracts.py 校验）：
   # - refiner_denoise: float (0.15 ~ 0.60, default 0.35)
   # - moss_variant: Literal["sft", "base"] (default "sft")
   # - use_moss_fast_lora: bool (default False)
   ```
2. **`validate_image_request`（`backend/shine/asset_center/contracts.py`）新增校验**：
   - `image_engine == "moss_krea2"` 时：
     - `mode` 仅允许 `{"T2I", "I2I"}`，否则返回 `422 ENGINE_MODE_UNSUPPORTED`。
     - `mode == "I2I"` 且 `character_sheet == True` 时拒绝（已有图片转定妆照依赖 Qwen 多视角 LoRA，返回 `422 ENGINE_MODE_UNSUPPORTED`；但 `mode == "T2I"` 的定妆照/场景四视图允许混合执行）。
     - `mode == "I2I"` 时要求 `len(references) == 1`（单底图精修），超出返回 `422 MOSS_KREA2_I2I_SINGLE_SOURCE_REQUIRED`。
     - `engine_params` 严格白名单与数值范围校验（`refiner_denoise` 越界返回 `422 ENGINE_PARAM_OUT_OF_RANGE`）。
3. **`GET /asset-center/capabilities` 新增输出**：
   - `image_capabilities` 新增：`MOSS_KREA2_T2I`、`MOSS_KREA2_I2I_REFINE`、`MOSS_KREA2_2K`。
   - 新增顶层 `image_engines` 投影：
     ```json
     {
       "default_engine": "qwen_image_2_1",
       "engines": {
         "qwen_image_2_1": {
           "label": "Qwen-Image 2.1（全能标准）",
           "supported_modes": ["T2I", "I2I", "INPAINT", "MULTIREF", "WARDROBE", "RGBA"],
           "supports_character_sheet": true,
           "supports_scene_sheet": true,
           "runtime": { "...": "原 t2i_runtime 字段" }
         },
         "moss_krea2": {
           "label": "MOSS + Krea 2（电影质感）",
           "execution_topology": "single_lease_two_stage",
           "supported_modes": ["T2I", "I2I"],
           "supports_character_sheet": true,
           "supports_scene_sheet": true,
           "runtime": { "layer": "...", "fingerprint": "...", "blockers": [...] }
         }
       }
     }
     ```
   - 保留原有 `t2i_runtime` 顶层字段不变，防止旧前端或测试断言回归。

### 4.2 前端 UI 变更（`frontend/src/asset-center/`）
- **`AssetsWorkspace.tsx`**：
  1. 在图片创作工坊顶部新增**引擎切换器**（分段按钮：`Qwen-Image 2.1 标准` / `MOSS + Krea 2 电影质感`），默认 `qwen_image_2_1`。
  2. 切换至 `MOSS + Krea 2` 时：
     - 仅保留 `T2I` 与 `I2I（质感精修）` 可选；`INPAINT` / `MULTIREF` / `WARDROBE` / `RGBA` 自动置灰并附带工具提示「该模式由 Qwen-Image 2.1 专属提供」。
     - 展开简洁参数区：**精修强度（`refiner_denoise`）**三档快捷（轻度 `0.25` / 均衡 `0.35` / 强质感 `0.48`）+ 滑杆（`0.15~0.60`），以及 **MOSS 4 步快速起底**开关。
     - 当勾选「角色定妆照」或「场景四视图」时，显示一行轻量说明：「主图由 MOSS + Krea 2 起底，其余多视角由 Qwen 2.1 保持一致性」。
  3. 能力状态卡片（`CapabilityRows`）同步展示所选引擎的独立就绪状态、缺失权重/节点阻塞明细与「运行本机验证小样」按钮。
  4. 任务卡片进度条在两段执行期间清晰显示阶段标签：`阶段 1/2：MOSS 构图起底` → `显存切换` → `阶段 2/2：Krea 2 质感精修`。

---

## 5. 改动模块、净增代码量与分阶段排期

### 5.1 涉及文件与净增代码量估算
| 模块 | 文件 | 变更类型 | 预估净增行数 |
| :--- | :--- | :--- | :---: |
| ComfyUI 基线钉死 | `config/deployment/_upstream-pins/archives.json`、`h3-ref2va*-windows-x64.json`（3 份）、`backend/shine/comfyops/connectivity.py` | 修改（Phase B） | ~40 |
| 新引擎部署清单 | `config/deployment/moss-krea2-windows-x64.json` | 新增 | ~150 |
| 引擎策略层 | `backend/shine/materialprep/engines/{__init__,base,registry,qwen21,moss_krea2}.py` | 新增 | ~460 |
| 运行时与就绪 | `backend/shine/materialprep/runtime.py`、`backend/shine/materialprep/execution.py` | 修改 | ~140 |
| 契约与执行器 | `backend/shine/asset_center/contracts.py`、`backend/shine/asset_center/execution.py` | 修改 | ~260 |
| 素材中心 API | `backend/shine/api_asset_center.py` | 修改 | ~150 |
| 前端工坊 | `frontend/src/asset-center/api.ts`、`frontend/src/asset-center/AssetsWorkspace.tsx` | 修改 | ~210 |
| 离线测试 | `backend/tests/test_moss_krea2_engine.py`、`frontend/src/test/assetsWorkspace.test.tsx` | 新增/修改 | ~320 |
| **合计** | — | — | **~1,730 行**（生产代码 ~1,410 + 测试 ~320） |

### 5.2 分阶段实施与验收里程碑

#### Phase A：离线代码落地与全量自动化回归（无 GPU 依赖）
1. 实现 `engines/` 策略层、`moss-krea2-windows-x64.json` 骨架清单、多引擎 `runtime.py` 就绪计算。
2. 接入 `contracts.py` 校验、`api_asset_center.py` 能力裁决与入队、`asset_center/execution.py` 单租约两段执行（含 `free_models()` 屏障、T2I/I2I、角色/场景多视图 Step 0 融合）。
3. 完成前端引擎切换器、参数控件、分阶段进度条与阻塞具名提示。
4. 跑通后端新增单测（含 Mock ComfyUI 校验两段调用顺序、`free_models()` 必调、Stage 1 中间图落库但不晋升、Qwen 2.1 指纹零变化、非法模式/参数 422 拒绝）+ 既有 `test_asset_center.py` / `test_material_*.py` + 前端 Vitest 全绿。

#### Phase B：ComfyUI 升级（`>= v0.42.0`）+ 本机实机验收（硬件门禁）
1. **升级受管 ComfyUI**：先备份当前受管 ComfyUI 状态，将本机受管 ComfyUI 升级至已验证的 `>= v0.42.0` 稳定提交并更新 5 处仓库钉死配置（`archives.json`、3 份 `h3-ref2va*-windows-x64.json`、`comfyops/connectivity.py`）。
2. **既有基线零回归**：验证 **MiniMax-H3**（快速实机配方：0.5x 分辨率、无二采、无 2X、PDD 8 步）与 **Qwen-Image-2.1**（`T2I` / `I2I`）在新版 ComfyUI 上运行正常。
3. **锁定合同与权重**：拉取实机 `/object_info`，核对并回填 MOSS-Image 与 Krea 2 Turbo 精确节点签名到 `moss_krea2.py`，下载并校验模型权重精确字节数与 SHA256 回填至 `moss-krea2-windows-x64.json`。
4. **4 项实机验收**（证据留 `<测试根>\acceptance\<轮次>\evidence\`，仅 `.md` 报告入库）：
   - `MOSS_KREA2_T2I` 验证小样（character / scene / prop 各 1 张）→ 晋升 `READY`；
   - `MOSS_KREA2_I2I_REFINE` 验证小样（对已有 Qwen 产图做 `denoise=0.35` 质感精修）→ 晋升 `READY`；
   - 混合模式实测：1 套 `MOSS+Krea2` 起底的角色 5 视图定妆照 + 1 套场景 4 视图；
   - 显存/内存峰值监控：确认 `free_models()` 生效，两段切换无 OOM 泄漏。
