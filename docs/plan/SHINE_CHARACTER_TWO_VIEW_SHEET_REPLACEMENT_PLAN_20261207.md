# Shine 人物两视图定妆照替换建设方案

- 日期：2026-12-07
- 基线分支：main
- 基线提交：9e4f5e755bab23e8ec39e1b8133038984b62098c
- 建设分支：feat/character-two-view-sheet-20261207
- 文档性质：供本地 Agent 在本地 main 直接建设与测试的实施方案
- 核心目标：将人物五视图定妆照替换为两视图定妆照；不重构其他生产流程

---

## 1. 建设结论

本次只替换人物定妆照的视图定义、两次图片生成、16:9 合成及对应入口展示。

新定妆资产由两张**独立生成的图片**组成：

1. 左侧：人物肩上正面定妆照，锁定面容身份。
2. 右侧：无头全身人物形体照，锁定身材体态、身体比例及完整服装。

两张图片独立生成后，继续由现有确定性图片合成器装配为一张 16:9 横版两视图母版。合成器只做确定性缩放、定位和拼接，不负责生成或修复人物。

本次不改变 H3 下游的参考图使用契约：**H3 仍然只接收现有的 composite_sheet 合成母版作为该人物的定妆参考图**。两张独立原图用于生成、审核、资产版本留存，不增加 H3 图片参考槽位，不拆成两个 Subject。

### 1.1 不可突破的三原则

- 一套事实：沿用现有人物素材、LibraryAsset / LibraryVersion、任务记录、素材绑定和 provenance；不建立第二份人物事实。
- 一个裁决：沿用现有图片能力判断、任务状态、技术解码质检及人工审核；不建立第二套 readiness、质检或批准机制。
- 一个执行者：沿用现有 Asset Center 图片 Worker 和 Material Preparation Worker；不新增 Worker、队列、任务表或独立调度器。

### 1.2 本次明确禁止

- 不重构七阶段、四阶段整体流水线。
- 不重构 H3 提示词编译器、Ref2VA、Subject 定义、参考图预算和 H3 工作流。
- 不改变场景四视图、道具素材、声音素材、其他图片生成能力。
- 不新增小门禁、额外预检、额外人工确认、额外质量评分器或第二套失败裁决。
- 不改动 GPU 租约、任务重试、资源调度、ComfyUI 统一调度和基础配置。
- 不新增数据库表、人物表、资产类型、Worker 或服务进程。
- 不把两张图串行衍生：右图不得以左图为输入，左图也不得以右图为输入。
- 不把右图做成空衣服、服装平铺图、无躯干的服装展示图或单纯盔甲模型。
- 不将两张原图作为两个独立人物送入 H3。

---

## 2. 当前 main 的事实基线

本方案以 main 提交 9e4f5e755bab23e8ec39e1b8133038984b62098c 为核验基线。开工前必须重新确认本地 main 与该基线的差异；若远端 main 已前进，以当前本地 main 和最新远端事实为准，不得用本方案覆盖后续已有建设。

### 2.1 现有人物五视图核心

核心规则位于：

- backend/shine/asset_center/character_sheet.py

当前 STEP_SPECS 包含五个生成步骤：

- closeup_front：肩上正面照
- closeup_3_4：3/4 侧面肩上照
- fullbody_front：全身正面照
- fullbody_side：全身侧面照
- fullbody_back：全身背面照

当前合成器同时生成全身三视图中间产物和 16:9 五视图合成母版。Asset Center 执行器保存多张独立图片版本和 composite_sheet；项目素材准备链路也复用同一人物定妆规则。

### 2.2 两条既有执行路径

**A. 素材中心图片工坊**

- API：backend/shine/api_asset_center.py
- 执行器：backend/shine/asset_center/execution.py
- 入口：frontend/src/asset-center/AssetsWorkspace.tsx
- 现有模式：用户上传一张人物参考图，以 I2I 执行人物定妆照任务。
- 现有任务、单次 GPU 租约、attempt、候选资产、LibraryVersion、技术 QC 和人工审核流程必须保留。

**B. 项目素材准备**

- 服务：backend/shine/materialprep/service.py
- 执行器：backend/shine/materialprep/execution.py
- API / 偏好：沿用现有 Material Preparation API。
- 入口：frontend/src/components/MaterialPreparationPanel.tsx、frontend/src/components/StreamlinePanels.tsx 和 frontend/src/shared/CharacterSheetToggle.tsx。
- 现有流程先生成 T2I 基准人物肖像，再在同一 GPU 租约中执行五视图 I2I。
- Qwen Image 路径和 MOSS + Krea 2 基准图路径都必须沿用原有引擎路由；MOSS + Krea 2 仍由现有 T2I 起底，后续视图继续使用原有 Qwen I2I 生成执行器，不得另造一条流水线。

### 2.3 场景四视图共享依赖的注意事项

backend/shine/asset_center/scene_sheet.py 当前复用 character_sheet.py 中的多视角 LoRA 常量、查询和冻结辅助函数。场景四视图具有自己的步骤、合成器、provenance 和镜头角度路由。

因此：

- 不得删除或破坏 scene_sheet.py 正在使用的多视角 LoRA 公共辅助函数。
- 不得把人物两视图改造扩展成场景四视图重构。
- 场景四视图原有 LoRA 能力、设置、就绪判断、输出契约和角度路由保持不变。

---

## 3. 两视图资产规格

### 3.1 左图：肩上正面面容定妆照

目标是建立稳定、清晰、可辨识的人物面容身份基准。

必须包含：

- 人物完整头部、面部、发型及原设定中的头饰。
- 肩部和肩上构图，保留必要的领口、肩甲、上身局部服装信息。
- 正面朝向镜头，眼平视角，面部清晰，不遮挡五官。
- 真实自然的人脸结构、年龄感、肤质和原人物身份特征。
- 单人、单画面、浅灰无影墙背景、均匀柔和棚拍光。

主要约束：面容身份、五官、脸型、年龄、发型和头饰。

不得生成 3/4 侧脸、侧面照、全身照、多人拼图、文字、水印或分格画面。

### 3.2 右图：无头全身人物形体照

右图不是服装平铺，也不是空衣服或单纯盔甲展示体。它必须是一具完整的人体躯干与四肢形体，只有头部不出现。

必须包含：

- 从肩颈以下到鞋底的完整人体范围。
- 清晰的肩宽、肩线、胸廓、躯干、腰身、腰胯、臀腿比例。
- 完整双臂、双手、双腿及鞋靴；不得裁掉躯干、手臂或脚部。
- 人物身高观感、体型、肌肉/丰满程度、身体比例和自然站姿。
- 完整穿着人物设定中的服装、铠甲、护肩、胸甲、腰带、衣袍、裙甲、裤装和鞋靴等实际存在的部件。
- 正面、自然中性站姿，双臂与躯干略微分开，便于观察身体轮廓和服装结构。
- 单一人物形体、浅灰无影墙背景、均匀柔和棚拍光。

头部限制：

- 不生成头部、面部、眼睛、鼻子、嘴、耳朵、发型、头盔、帽子或头饰。
- 上端在肩颈/衣领处自然收束，领口和服装结构完整。
- 不得出现血腥断颈、伤口、残肢、人体损伤或恐怖视觉。
- 不得用空衣服、悬浮铠甲、无人体 mannequin、衣架或服装平铺替代真实身体形体。

主要约束：身体体型、体态、人体比例、躯干与四肢结构、服装完整性。

### 3.3 同一人物约束

两张图是同一人物的两种互补视图，而不是两个角色：

- 共用同一人物原始参考图或同一基准肖像。
- 共用同一人物设定、外观描述、时代设定和服装描述。
- 左图确定面容，右图确定头部以下的人体形体和服装。
- 右图不得自行设计与左图冲突的肩宽、体型、服装时代、主色、材质和护甲结构。
- 不要求右图生成头部，也不要求左图补出全身。
- 不要求额外生成侧面、背面或 3/4 角度。

---

## 4. 生成链路：只把五次视图生成改为两次独立生成

### 4.1 素材中心 I2I

保留当前入口、请求、任务和 Worker：

1. 用户上传/选择一张人物参考图。
2. 生成左图：肩上正面面容定妆照，reference_source 固定为原始 input。
3. 生成右图：无头全身人物形体照，reference_source 同样固定为原始 input。
4. 两个生成步骤必须相互独立；不能将左图输出作为右图输入。
5. 两张原图完成后调用确定性 Pillow 合成器，形成 composite_sheet。
6. 沿用现有候选登记、版本记录、技术解码 QC、人工审核、晋升及素材库流程。

两次 I2I 必须在现有单次 GPU 租约及原任务生命周期内完成。不得新增租约、队列或 Worker。

### 4.2 项目素材准备 T2I + I2I

保留当前生产链路：

1. 先使用现有引擎生成一张 T2I 基准人物肖像。
2. 左图从这张基准肖像独立执行 I2I。
3. 右图也从同一张基准肖像独立执行 I2I。
4. 两个 I2I 步骤不能相互引用或串行衍生。
5. 两张原图完成后调用同一个确定性合成器。
6. 沿用原有候选资产、素材需求、项目确认、人工审核、素材晋升和绑定流程。

Qwen Image 与 MOSS + Krea 2 两种已有引擎路径都必须复用这套两视图执行逻辑。MOSS + Krea 2 只负责原有 T2I 基准图起底，后续两个视图仍使用现有 Qwen I2I 图编辑能力。不得创建第三套引擎链路。

### 4.3 人物描述信息的复用

复用现有 extract_character_sheet_note_from_material() 和项目素材 brief/requirement：

- 人物外观描述。
- 身高、体型、身材比例、体态等已存在的人物描述。
- 服装、铠甲、腰带、裤装、鞋靴等服装描述。
- 用户已有补充说明。

允许在现有描述汇总函数中调整字段取值和提示词拼装，让右图更明确地读取身材体态和完整服装信息。

不得为此新增必填字段、表单、确认步骤或阻断门禁。没有额外身材描述时，沿用原始参考图和现有 brief 继续生成，不得因为缺少某个新字段而拒绝任务。

### 4.4 进度定义

- 素材中心 I2I：总步骤数为 2。
- 项目素材准备：T2I 基准图 1 步 + 两视图 I2I 2 步，总步骤数为 3。
- 继续使用现有 progress 对象结构：current_step、current_step_label、completed_steps、total_steps。
- 任务状态、attempt、heartbeat、租约释放和未知结果对账逻辑不变。

---

## 5. 两视图确定性合成

### 5.1 输出契约

- 合成母版：3584 × 2016，16:9。
- 背景：沿用当前 CHARACTER_SHEET_BG_RGB / #E8EAED。
- 输出：PNG。
- 不叠加文字、标签、编号、水印、边框或 UI。
- 不调用模型进行二次合成。

建议使用如下确定性布局：

- 画布 3584 × 2016。
- 外边距 64 px。
- 内部可用高度 1888 px。
- 左右分区之间留 64 px 间距。
- 左侧面容区宽 1344 px。
- 右侧无头全身形体区宽 2048 px。
- 总宽度：64 + 1344 + 64 + 2048 + 64 = 3584 px。

左右图分别在各自区域内按原始比例等比缩放、居中放置。不得拉伸变形，不得裁切人物头肩、躯干、手脚或鞋靴。必要时留出背景空白，不允许通过裁切换取填满版面。

以上几何值属于确定性布局参数；如实现时发现源图尺寸导致边界不适配，可以在保持 16:9 母版、左右语义和无裁切原则下微调区域，但不得更改下游合成母版尺寸契约。

### 5.2 合成器接口

在现有 character_sheet.py 中将合成函数调整为两图输入，例如：

- closeup_front_bytes
- fullbody_headless_bytes

返回：

- composite_sheet_bytes
- composite_sheet_size
- layout
- composite_boxes.closeup_front
- composite_boxes.fullbody_headless

新任务不再生成 fullbody_triview，也不再生成 closeup_3_4、fullbody_side、fullbody_back。

不允许在新任务中为了兼容旧前端而继续隐式生成旧视图。历史旧版本只读兼容，不再作为新生成目标。

---

## 6. 资产、任务和 API 契约

### 6.1 保持既有外部契约

以下既有字段、路由和资产类型尽量保持不变：

- Asset Center image-jobs API。
- character_sheet / character_sheet_mode 既有模式字段。
- character_sheet_note。
- CHARACTER_SHEET_SOURCE_MODE。
- CHARACTER_SHEET_OPERATION 现有任务分发标识。
- LibraryAsset、LibraryVersion、LibraryRenderTask。
- task.result_version_id 仍指向 composite_sheet。
- character_sheet_outputs 仍为角色定妆照产物映射。
- provenance 中的 operation、artifact_role、artifact_label、layout_version、source_reference_sha256、steps、derived_versions 等既有信息。

特别注意：不要随意修改 CHARACTER_SHEET_OPERATION 的任务分发值。旧任务 payload 可能仍带有现有 operation 标识，保持它可以避免旧任务被新代码误判为普通 I2I。

### 6.2 新布局版本

将布局版本更新为明确的新标识，例如：

~~~text
character-sheet-16x9-face-body-v1
~~~

旧布局版本必须继续可识别，不能覆盖或伪装成新两视图版本。

### 6.3 新任务产物

新任务只保存以下三个图像版本：

| role_key | artifact_label | 说明 |
|---|---|---|
| closeup_front | 肩上正面面容照 | 左侧独立原图 |
| fullbody_headless | 无头全身形体照 | 右侧独立原图 |
| composite_sheet | 16:9 两视图人物定妆照 | 最终合成母版 |

三个产物沿用现有 LibraryAsset 下的 LibraryVersion 版本管理，不新建资产表。

新任务的 character_sheet_outputs 只需包含以上三个 role_key。composite_sheet 仍是任务最终结果和现有用户审核/后续使用入口。

### 6.4 历史兼容

- 历史五视图 LibraryVersion 不删除、不改写、不重新合成。
- 历史任务的 closeup_3_4、fullbody_triview 等输出仍可通过原有详情 API 查询和预览。
- 任务详情投影必须同时识别旧 role_key 和新 role_key。
- 新任务只生成新两视图产物。
- 不做全库迁移，不批量改写历史 provenance。
- 旧任务重试时必须按其原始 payload/layout 语义处理，不能把旧五视图进度错误解释为两视图进度。若存在尚未完成的旧布局任务，沿用现有任务对账/恢复机制妥善处理；不得静默将旧任务改写为新布局，也不得增加新的人工确认门禁。

---

## 7. LoRA 与能力依赖：只移除人物流程不再需要的多视角依赖

新人物两视图是正面面容图 + 正面无头全身形体图，不再生成 3/4、侧面或背面角度。因此人物两视图不应继续因“多视角镜头 LoRA”缺失而无法生成。

本次只做必要的依赖收束：

1. 人物两视图两个步骤 uses_lora 均为 false，使用现有 Qwen Image I2I 基础图编辑能力。
2. Asset Center 人物两视图不再调用 freeze_character_sheet_lora()，不再因 CHARACTER_SHEET_LORA_REQUIRED 阻断。
3. Material Preparation 人物两视图不再冻结或携带 character_sheet_lora，不再因人物多视角 LoRA 缺失阻断。
4. Qwen 人物定妆照能力投影使用现有基础 I2I 能力，不额外制造一套 readiness。
5. MOSS + Krea 2 人物两视图能力使用现有 MOSS T2I 基准图能力；不得额外叠加多视角 LoRA 门槛。
6. 不新增任何替代门禁或新下载项。

**场景四视图必须完全保留现状**：

- scene_sheet.py 原有 LoRA 选择、冻结、能力投影和合成规则不变。
- 场景四视图仍按原有多视角 LoRA 就绪情况执行。
- 继续保留 scene_sheet.py 从 character_sheet.py 复用的多视角 LoRA 公共辅助函数；不能因为人物不再使用它就删除。
- CharacterSheetToggle 若原先用同一 character_sheet LoRA projection 同时控制人物和场景，应调整为：人物两视图不再被多视角 LoRA 状态禁用；场景四视图仍使用原 scene_sheet projection。不得用前端本地自造状态替代服务端对场景 LoRA 的统一投影。

人物定妆照原有“不叠加其他风格配方/LoRA”的限制继续保持，不在本次开放额外风格组合能力。

---

## 8. H3 下游：保持单图母版契约，不重构

本次不修改：

- backend/shine/h3/compiler.py
- Subject 定义和人物别名解析。
- reference_manifest 结构。
- 参考图容量、优先级、镜头路由。
- H3 Prompt Rule / Skill。
- Ref2VA 工作流、ComfyUI 节点和视频生成参数。
- 镜间 CUT、镜内 CUT 或其他分镜规则。

新两视图合成母版继续沿用原 composite_sheet 资产角色和现有人物素材绑定方式，作为 H3 的单张人物定妆参考图。

语义由合成母版内部左右布局表达：

- 左侧面容：人物身份基准。
- 右侧无头全身形体：身材体态、身体比例及服装基准。
- H3 生成画面时必须生成正常完整的人物头部，右侧无头只是服装/形体参考，不是最终画面人物状态。

不向 H3 同时追加两张独立原图，不增加一个人物对应两张 H3 reference 的装配逻辑，不增加参考槽位占用，不改 Subject 数量。这样最大限度保持下游生产链路不变。

---

## 9. 前端替换范围

只替换现有人物五视图入口的名称、说明、进度和产物展示，不新增入口和流程。

重点文件：

- frontend/src/shared/CharacterSheetToggle.tsx
- frontend/src/asset-center/AssetsWorkspace.tsx
- frontend/src/components/MaterialPreparationPanel.tsx
- frontend/src/components/StreamlinePanels.tsx
- 对应 asset-center API 类型和任务详情组件

具体要求：

1. 所有面向用户的“人物五视图定妆照”改为“人物两视图定妆照”。
2. 说明文字准确表达：左侧肩上正面面容照，右侧无头全身形体照（包含身体躯干、体态、四肢和完整服装）。
3. 素材中心入口仍在原位置、原开关、原上传参考图和原提交按钮区域。
4. 项目素材准备仍在原有人物生成偏好位置，不新增确认步骤。
5. 进度显示改为两次视图生成；项目素材准备仍显示基准 T2I + 两次 I2I。
6. 任务结果展示三项产物：面容原图、无头全身形体原图、两视图合成母版。
7. 旧任务详情继续正确显示旧五视图的历史产物名称，不把旧记录错误标为新两视图。
8. MOSS + Krea 2 入口的“生成角色五视图”同步改为“生成角色两视图”；场景四视图文字和行为保持原样。
9. 不增加表单字段、必填项、质量确认按钮、前端额外校验或新阻断提示。
10. 人物两视图不再展示多视角 LoRA 缺失警告；场景四视图仍保留现有 LoRA 提示和入口。

---

## 10. 实施分阶段与测试要求

必须按 M1 → M2 → M3 逐阶段建设。每阶段只跑本阶段专项测试；全部合拢后再执行一次全量 8 分片回归。不得每个阶段都重复全量回归。

### M1：两视图核心规格、提示词和合成器

范围：

- character_sheet.py 中两视图 step specs。
- 左图和右图提示词。
- 人物描述汇总中对身材体态和服装信息的复用。
- 两视图 Pillow 合成布局。
- 新 layout_version。
- 保留 scene_sheet.py 仍需调用的多视角 LoRA 公共辅助函数。
- 不改执行器和前端。

专项测试至少覆盖：

- STEP_SPECS 恰好两个生成步骤。
- 两个步骤 reference_source 都指向同一个原始输入。
- 两个步骤都不依赖多视角 LoRA。
- 左图提示词明确为肩上正面、完整面容身份。
- 右图提示词明确包含躯干、肩宽、胸廓、腰胯、四肢、体态和完整服装，同时不出现头部、面容、发型、头盔。
- 右图提示词不生成空衣服、衣架、服装平铺或无躯干 mannequin。
- 右图不包含断颈、血腥或人体损伤表达。
- 两张图均不从另一张输出派生。
- 合成结果尺寸为 3584×2016，16:9。
- 左右区域位置正确、背景正确。
- 图片等比缩放、不拉伸、不裁切、不截掉人物躯干和脚部。
- 合成器只输出 composite_sheet，不再输出 fullbody_triview。
- 场景四视图原有 helper 仍可导入和调用。

### M2：两条后端执行链路、API 与兼容

范围：

- Asset Center 两次 I2I 执行。
- Material Preparation 基准 T2I + 两次 I2I 执行。
- Qwen 和 MOSS + Krea 2 既有引擎路由。
- 同一租约、现有 Worker、attempt、progress、候选登记和 QC。
- 三项产物保存和 API 投影。
- 只移除人物流程不再需要的多视角 LoRA 依赖；场景 LoRA 逻辑不变。
- 旧任务和历史产物兼容。

专项测试至少覆盖：

- Asset Center 两次 I2I 都使用同一个原始上传 reference SHA。
- Material Preparation 两次 I2I 都使用同一个 T2I seed portrait SHA。
- 两个 I2I 不互相引用。
- Asset Center 总进度 2；项目素材准备总进度 3。
- 两条链路均在原有单次 GPU 租约中完成。
- 输出仅有 closeup_front、fullbody_headless、composite_sheet 三个角色。
- composite_sheet 是 task.result_version_id。
- 三项 LibraryVersion 共用原人物 LibraryAsset，沿用既有版本、rights、provenance、QC 和人工审核。
- 人物两视图在没有多视角 LoRA 时可以使用现有基础 I2I 能力执行。
- 场景四视图在缺少其必需 LoRA 时仍按原有行为处理。
- MOSS + Krea 2 人物两视图保留原 T2I 起底与后续 Qwen I2I 路径。
- 任务状态、attempt、未知结果对账、租约释放行为没有退化。
- 历史五视图任务详情仍能读取旧输出键和旧布局版本。
- 不新增表、不新增 Worker、不新增任务队列。

建议覆盖的既有测试文件：

- backend/tests/test_character_sheet.py
- backend/tests/test_asset_center.py
- backend/tests/test_material_preparation.py
- backend/tests/test_material_render_e2e.py
- backend/tests/test_material_render_ownership.py
- backend/tests/test_material_director_flow.py
- backend/tests/test_scene_sheet_and_angle_routing.py
- backend/tests/manual4/test_p2_public_asset_center.py
- 仓库中与 MOSS + Krea 2 图片引擎及 sheet capability 相关的现有测试。

### M3：前端入口、任务展示和历史兼容

范围：

- CharacterSheetToggle。
- AssetsWorkspace 图片工坊入口、进度、任务产物。
- MaterialPreparationPanel / StreamlinePanels 项目素材入口。
- API 类型和任务详情投影。
- 场景四视图 UI 保持原状。

专项测试至少覆盖：

- 所有新入口显示“两视图”，不再显示“人物五视图”。
- 左右两图说明准确，尤其明确右图包含人体躯干、身材体态和完整服装。
- 素材中心仍只需要一张原始人物参考图。
- 任务进度显示正确。
- 三个新产物名称、预览和链接正确。
- 旧五视图历史任务仍显示原有历史名称与产物。
- 人物两视图不再被多视角 LoRA 状态禁用。
- 场景四视图仍使用原有 scene_sheet LoRA 状态。
- 普通 T2I、I2I、场景、道具、MOSS 普通出图入口不受影响。

建议覆盖：

- frontend/src/test/characterSheet.test.tsx
- frontend/src/test/characterSheetToggle.test.tsx
- frontend/src/test/materialPreparation.test.tsx
- frontend/src/test/assetsWorkspace.test.tsx
- frontend/src/test/setupOptionalCapabilities.test.tsx

### 全部合拢后

- 运行仓库既有全量 8 分片回归一次。
- 运行前端完整测试与构建。
- 检查迁移、类型、lint 和格式化状态。
- 不得把未执行的测试报告为通过。
- 不得用开发机 5080 的成功推断其他 GPU 设备真实运行成功；只报告本机实际测试事实。

---

## 11. 验收标准

### 功能验收

- 两条生产路径都完成从输入到两视图合成母版的完整任务。
- 左侧图确实是肩上正面面容照。
- 右侧图确实是无头全身人体形体，包含躯干、身材比例、体态、四肢及完整服装。
- 两张图独立生成，使用同一源参考。
- 合成母版为 16:9，且没有裁切、拉伸或文字覆盖。
- 人物两视图新任务只产出两张原图和一张合成母版。
- 原有素材库、项目素材绑定、人工审核和 H3 单图使用方式不变。

### 架构验收

- 一套事实：无第二套人物资产记录、无重复素材登记。
- 一个裁决：没有新增 readiness、质量门禁或额外审批链路。
- 一个执行者：复用原 Worker、队列、GPU 租约和任务生命周期。
- H3 继续只接收 composite_sheet。
- 场景四视图和其 LoRA 依赖无回归。
- 旧五视图历史资产和任务无破坏。

### 禁止以以下方式宣称验收通过

- 仅凭单元测试通过就宣称真实图片效果已通过。
- 仅凭合成图片尺寸正确就宣称人物一致性通过。
- 只验证 Asset Center 而不验证项目素材准备。
- 只验证 Qwen 而忽略已有 MOSS + Krea 2 路径。
- 通过新增阻断条件来掩盖生成失败或素材缺失。
- 删除旧资产或旧历史任务以规避兼容性问题。

---

## 12. 交付要求

本地 Agent 完成后必须提供：

1. 实际修改文件清单及每个文件修改原因。
2. M1、M2、M3 各自专项测试命令、退出码和结果。
3. 全量 8 分片回归的真实执行记录。
4. 前端测试及构建结果。
5. 两视图合成母版样例和左右原图样例（如本机环境可真实生成）。
6. Asset Center 和项目素材准备两条真实任务的执行记录；如当前环境无法真实调用渲染器，必须明确标记未完成，不得伪造。
7. 场景四视图无回归证据。
8. 旧五视图历史任务兼容性证据。
9. 三原则核对结果。
10. 未解决问题和后续建议，严格区分本次范围与新增需求。

## 13. 本地建设执行边界

- 方案分支只用于获取本方案，不要将方案分支合并到本地 main。
- 在本地当前 main 工作区直接建设，先确认工作区状态，保护用户未提交改动。
- 不得 reset --hard、清理用户文件、覆盖本地配置或擅自切换/覆盖用户已有工作。
- 开工前重新检查远端 main 与本地 main 的差异；如果本地 main 已有更新，以本地 main 最新实现为准，重新核对方案中的文件位置和接口。
- 不得将本方案中的文件清单机械当作必须全部修改的清单；只有实际需要改动的文件才改。
- 不得擅自扩展到本方案未列明的系统。
- 不得 push、创建 PR 或合并远端分支；远端写入和 PR 由用户本人执行。
- 所有阶段完成后在本地 main 留下清晰的修改记录和测试报告。

---

## 14. 本次方案的最终边界总结

本次工程本质上只做一件事：

**把人物定妆照的五视图生成目标，替换为“左侧肩上正面面容照 + 右侧无头全身人物形体照”，两图独立生成后仍合成为一张 16:9 母版。**

其中右侧必须是完整的人体形体，包含躯干、身材、体态、四肢和完整服装，而不是只有衣服。

两条现有生产路径复用同一两视图规则和合成器；现有 Worker、GPU 租约、资产中心、项目素材准备、审核和 H3 单图母版契约保持不变。

除此之外，不重构，不扩建，不增加小门禁。
