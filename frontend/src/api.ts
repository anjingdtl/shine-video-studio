import type { ImageStyleInput } from './shared/StyleLoraAssemblyPanel';

export const API = '/api/v1';

/** 中文标签：校验错误里常见的分镜/风格字段，定位到用户能看懂的名字。 */
const FIELD_LABELS: Record<string, string> = {
  duration_target_s: '时长（4–15 秒）',
  story_beat: '镜头意图',
  name: '名称',
  characters: '人物',
  dialogue: '对白',
  end_s: '对白结束时间',
  start_s: '对白开始时间',
  title: '项目名称',
};

/** One Chinese sentence per literary review check; the raw code stays for support. */
export const QA_CHECK_LABELS: Record<string, string> = {
  SCENE_TEXT_MISSING: '这一场没有正文',
  SCENE_SOURCE_RANGE_INVALID: '引用的原文范围无效',
  SCENE_CHARACTER_UNKNOWN: '出现了蓝图里没有的人物',
  SCENE_SECRET_LEAK_RISK: '可能提前说出了尚未揭晓的秘密',
  SCENE_CONTINUITY_OUT_MISSING: '没有写下收尾状态',
  STORYBOARD_BEAT_UNCOVERED: '有剧情节拍没有被镜头覆盖',
  STORYBOARD_BEAT_UNKNOWN: '有镜头引用了剧本里不存在的节拍',
  QA_PENDING: '终校未完成，已记录',
};

export const ERROR_CODE_LABELS: Record<string, string> = {
  INSTALL_TARGET_CONFLICT: '安装目录正被另一项安装使用，已自动排队等待前一项完成。',
  WAITING_FOR_TARGET: '正在等待前面的资源安装任务完成。',
  DELIVERY_FFMPEG_UNAVAILABLE: '成片合成需要 FFmpeg，但本机没有可用的 FFmpeg。请重新运行一键安装入口补齐工具链（FFmpeg）后重试。',
  TECHNICAL_QC_UNVERIFIED_REQUIRES_ACCEPTANCE: '这条视频的技术质检因本机缺少 FFmpeg/FFprobe 无法执行（其它检查正常）。请确认已完整观看、音画正常后，勾选「技术质检未执行，我确认观看通过」再提交；技术质检真实失败时该选项不会放行。',
  EXISTING_COMFY_VERSION_UNVERIFIED: '无法确认这台 ComfyUI 的软件身份（既没有本地版本声明，也没有正在运行的服务版本）。原安装没有被修改；可以先启动一次 ComfyUI 再检测。',
  HOST_NOT_QUALIFIED: '这台电脑没有通过这套 H3 方案的硬件准入。基础工具补装和独立图片、审片权重的下载不受影响，可以继续准备其它能力。',
  CAPABILITY_CATALOG_MISMATCH: '这次请求声明的能力和资源清单实际所属的能力不一致，已拒绝。',
  VARIANT_CATALOG_MISMATCH: '这套方案和这次要下载的资源清单不是同一套，已拒绝。',
  VARIANT_NOT_DOWNLOADABLE: '这个方案还没有进入自动安装路径，需要先显式确认候选权重。',
  RESOURCE_IMPORT_IN_PROGRESS: '同一批本机文件正在准备，请等待完成后再检查。',
  RESOURCE_INVENTORY_CHANGED: '本机文件或模型清单已经变化，请重新检测后再复用。',
  RESOURCE_SNAPSHOT_CHANGED_OR_INELIGIBLE: '资源清单已变化或尚未核实，请重新检测。',
  RESOURCE_INSTALLATION_BUSY: '制作引擎或任务仍在使用本机资源，请等待空闲后继续。',
  RESOURCE_INSTANCE_UNVERIFIED: '当前受管安装实例无法核实，请在基础配置检查。',
  RESOURCE_PLAN_REVALIDATION_FAILED: '资源计划或安装实例已变化，请重新检测后核对。',
  RESOURCE_DOWNLOAD_CHANGED: '已确认计划中的缓存文件发生变化，请重新检测并确认下载量。',
  INPAINT_TOTAL_INPUT_LIMIT: '局部修订还需要一个遮罩输入槽，请移除一张参考图后重试。',
  CHARACTER_NAME_ALREADY_IN_USE: '这个名字已经是另一张人物素材的名字。一个名字只能对应一张人物素材，请改一个不重复的名字，或先核对同名素材再确认。',
  EXISTING_H3_MODEL_FILES_INCOMPLETE: 'ComfyUI 已确认安装，但部分 H3 文件没有通过固定清单核验。本次没有复制或下载；请到专业设置查看文件差异，确认兼容性后再单独处理缺项。',
  EXISTING_COMFY_HANDOFF_ADAPTER_MISMATCH: '本机 ComfyUI 的连接组件与当前工作台不一致。原安装没有修改；请到专业设置查看兼容处理办法。',
  EXISTING_MODEL_HASH_REJECTIONS_PRESENT: '本机有模型文件未通过完整性校验。为保护原文件，本次没有复用或下载替代文件；请到专业设置查看失败项。',
  RUNTIME_CONFIGURATION_REQUIRES_IDLE_AND_RECONCILED_WORK: '本机仍有运行中的安装、生产任务或尚未释放的 GPU 使用权，请等待释放后再验证。仅待核对、没有占用本机资源的文本或镜头任务可留在原状态。',
  GENERATE_RUNTIME_CONFIGURATION_FIRST: '还没有为本机生成运行配置。请先在「制作环境」完成一次准备，再验证工作流。',
  STOP_OWNED_INSTANCE_BEFORE_VALIDATION: '本机渲染器仍在运行。请先停止受管实例，再验证工作流节点。',
  STORY_DURABLE_OUTLINE_REQUIRED: '这份剧本太长，一次性分析会丢掉细节。请改用「总体大纲与生产段落」：后台提取并归并全剧大纲，你确认后只为你勾选的段落准备正式分镜。',
  ACTIVE_RUNTIME_CONFIGURATION_CHANGED: '本机运行配置已经变化。请重新加载工作台后再验证。',
  FAILED_INSTALL_ATTEMPT_REQUIRED: '这条安装记录已经结束或不在可整理状态。请刷新安装列表后查看最新状态。',
  INSTALL_ATTEMPT_ACTIVE: '本机还有另一项安装正在执行。请等它结束或失败后再整理这一项。',
  INSTALL_OWNER_ACTIVE: '这次安装的进程仍在运行。请等它自行结束，或先停止服务再整理；系统不会强制覆盖正在写入的文件。',
  INSTALL_FILESYSTEM_RECOVERY_REQUIRED: '安装目录里留下了无法确认的临时文件，系统没有自动清理。请到专业设置查看安装详情后再处理。',
  INSTALL_JOURNAL_MISSING: '安装目录里有临时文件但缺少安装日志，系统无法确认它们属于哪一步，因此没有改动。',
  INSTALL_JOURNAL_UNVERIFIABLE: '安装日志无法解析，系统无法安全回滚，因此没有改动任何文件。',
  INSTALL_BACKUP_MISSING: '安装换入前缺少可恢复的原目录备份，系统没有改动文件。请到专业设置查看详情。',
  INSTALL_DESTINATION_CHANGED: '已安装目录的内容与固定清单不一致，系统没有改动它。请到专业设置查看差异。',
  APPROVAL_REQUIRED_OR_REPLAYED: '这次确认已过期或已经用过。请重新加载安装列表后再确认一次。',
  STOP_WORKER_BEFORE_SERVICE_VALIDATION: '本机后台制作服务正在运行，重新验证需要先停止它：在左侧「工作栈」监控里点「停止 Worker」，验证完成后再点「启动 Worker」恢复。首次安装验证不受影响。',
  LLM_NOT_CONFIGURED: '还没有给这个角色配置模型服务。请先到基础配置里配置文本模型。',
  TEXT_ROLE_NOT_READY: '这一步需要的文本工种还没有配置好。只需配置它自己，其它工种不影响。',
  REMOTE_AGENT_CONSENT_REQUIRED: '当前模型在远端，需要你明确同意才会把剧本文字发出去。',
  LLM_CONTEXT_BUDGET_EXCEEDED: '这一段内容超过了模型的上下文预算。请拆短剧本或减少这一场的描述后重试。',
  MATERIAL_SCENE_PREPARATION_INVALID: '这一场的拆解结果不符合约定格式，请让模型按约定重答这一场。',
  MATERIAL_SOURCE_SPAN_UNKNOWN: '这一场引用了剧本里不存在的片段编号，请让模型按给出的片段重新引用。',
  MATERIAL_SCENE_KEY_UNKNOWN: '这一场的编号不是服务端切分出来的场号，请让模型按给出的场号重答。',
  MATERIAL_IDENTITY_AMBIGUOUS: '同一名字在不同场里描述不一致，需要你先消歧才能确认清单。',
  MATERIAL_PLAN_STALE: '清单在你阅读之后又变了，请刷新后重新确认。',
  MATERIAL_DOCUMENT_STALE: '剧本文件已经换过了，请刷新后重新分析。',
  MATERIAL_CONFIRMATION_REQUIRED: '这一项还没有确认素材来源，先在清单里确认后再排队。',
  MATERIAL_BRIEF_MISSING: '还没有为这一项写外观描述，无法出图。请重新生成这一项。',
  MATERIAL_BRIEF_NEEDS_CLARIFICATION: '外观描述里还有需要确认的问题，先回答问题再出图。',
  MATERIAL_BATCH_CONFLICT: '这个批次键已经被别的请求占用，请刷新后重试。',
  LICENSE_NOT_APPROVED: '还没有已批准的生成授权（研究用途），请先登记并批准一次生成授权。',
  IMAGE_RUNTIME_NOT_READY: '本机的出图环境还没就绪，无法真正出图。到「设置 → 制作环境」会自动补齐缺的运行配置与节点核对。',
  IMAGE_FAMILY_NOT_RENDER_VERIFIED: '这一类素材还没有在本机真实出过验证样片，所以正式生成被拦住了。请到「设置 → 制作环境」点击「生成一次验证样片」（或到「素材中心 → 图片工坊」运行本机验证样例），通过后会自动放行。',
  IMAGE_GRAPH_NOT_VERIFIED: '本机渲染器没有通过节点与参数核对。请确认渲染器已启动，并让它在基础配置里完成一次核对。',
  IMAGE_MODEL_FILES_NOT_VERIFIED: '出图权重没有通过固定清单校验，请到基础配置核对缺失或损坏的那一份。',
  IMAGE_REAL_PROVIDER_REQUIRED: '出图入口只接受真实渲染，不接受模拟。',
  IMAGE_SUBMISSION_OUTCOME_UNKNOWN: '这次提交的结果未知，需要先对账，不能直接重试。',
  IMAGE_OUTCOME_RECONCILIATION_REQUIRED: '这次提交的结果未知，需要先对账，不能直接重试。',
  IMAGE_TECHNICAL_QC_FAILED: '这张图没有通过技术质检（尺寸、格式或完整性），请重新生成一版。',
  ASSET_OR_VOICE_MISSING: '这一项还没有绑定有效的主素材。',
  ASSET_IDENTITY_MISMATCH: '绑定的主素材与这一项的人物/场景/道具对不上。',
  ASSET_HASH_CHANGED: '主素材文件在登记之后被改过，需要重新确认。',
  ASSET_FILE_MISSING: '主素材文件找不到了，需要重新上传。',
  MOCK_ASSET_NOT_PRODUCTION: '这一项绑定的是模拟素材，真实制作不能使用它。',
  MATERIAL_PLAN_NOT_CONFIRMED: '清单还没有确认，先确认清单再判定素材是否齐备。',
  MATERIAL_REQUIREMENT_UNBOUND: '还有必需项没有绑定有效主素材。',
  IMAGE_RENDERER_RECIPE_MISSING: '已经找到出图资源，本机还缺一份可启动的运行配置。到「设置 → 制作环境」点一次「完善本机运行配置」，系统会自动补齐，不需要你找文件或改配置。',
  IMAGE_RENDERER_RECIPE_MISMATCH: '出图运行时绑定的实例与本机运行配置不是同一个实例；到「设置 → 制作环境」重新检查会自动对齐。',
  IMAGE_RENDERER_INSTANCE_NOT_MANAGED: '出图运行时只能使用本工作台管理的 ComfyUI。到「设置 → 制作环境」准备环境即可，不需要你选择技术方案。',
  IMAGE_RENDERER_MEMORY_INSUFFICIENT: '本机显存或内存不够运行出图渲染器，请先释放其它占显存的进程。',
  IMAGE_RENDERER_OWNERSHIP_UNVERIFIED: '记录里的渲染器进程身份无法证明属于本工作台，因此没有停止它。',
  IMAGE_RENDERER_UNAVAILABLE: '本机出图渲染器没有起来，无法出图。请先在基础配置里启动它。',
  IMAGE_RENDERER_GONE: '本机出图渲染器已经退出，端口不再监听。到「设置 → 制作环境」查看渲染器崩溃证据（启动参数、退出码与启动日志），核对渲染器的解释器与原生库后重新启动。',
  IMAGE_RENDERER_EXITED_DURING_STARTUP: '出图渲染器在启动过程中自己退出了，没有开始监听端口。到「设置 → 制作环境」查看渲染器启动日志与退出码，修复后重新启动。',
  CREATIVE_BRIEF_INVALID: '创意简报还缺内容或有字段超出范围，请按提示修改后再保存。',
  CREATIVE_BRIEF_NOT_CONFIRMED: '先确认这一版创意简报，才能据此生成剧本。',
  CREATIVE_BRIEF_CHANGED: '创意简报在你确认前又改过，请看最新一版后再确认。',
  CREATIVE_BRIEF_STALE: '这一版创意简报已失效，请保存新的一版。',
  CREATIVE_SCRIPT_ROLE_NOT_CONFIGURED: '还没有给「编剧」角色配置文本模型。请先到基础配置里配置文本模型。',
  SCRIPT_OUTLINE_NOT_CONFIRMED: '先确认剧本大纲，再按剧本分集。',
  STORYBOARD_STYLE_NOT_FROZEN: '风格还没有冻结。分镜必须基于一个已冻结的风格版本。',
  SCRIPT_OUTLINE_HAS_NO_SECTIONS: '已确认的大纲里没有可分的场次，请重新整理大纲。',
  EPISODE_SECTION_NOT_STORYBOARDED: '还有场次没有拆成镜头。请先为这些场次生成并应用分镜，再把分集落到镜头上。',
  STORYBOARD_UNKNOWN_REQUIRES_RECONCILIATION: '上一次分镜请求的结果不确定，不能直接重试。先在镜头拆解页「核对这次请求并重试」：确认后才会发起一次新的模型请求。',
  EPISODE_PLAN_NOT_MATERIALIZED: '分集方案里的场次还没有全部落到镜头上，先点「把分集落到镜头」。',
  EPISODE_PLAN_NOT_SCRIPT_FIRST: '这份分集方案是按镜头分组的，不需要再落到镜头。',
  EPISODE_PLAN_COVERAGE_INVALID: '分集方案没有恰好覆盖全部内容（有遗漏、重复或已变化），请重新生成分集。',
  DIRECTOR_PACKAGE_POLICY_INVALID: '执行政策里有无法执行的值（类型错误或超出范围），请修改后再生成导演包。',
  PACKAGE_MANIFEST_TAMPERED: '导演包的固定内容与哈希不一致，已拒绝执行。请重新生成并确认导演包。',
  WORKFLOW_PROFILE_CHANGED: '生成方案在导演包确认后被修改，已停止派发新批次。请重新生成并确认导演包。',
  EPISODE_POST_CONTRACT_INVALID: '剪辑/字幕合同不合法，请检查入出点和字幕版本。',
  EDIT_CUT_SHOT_NOT_IN_EPISODE: '剪辑合同里有不属于这一集的镜头。',
  EPISODE_SUBTITLE_NOT_APPROVED: '选择的字幕版本不存在或尚未批准。',
  EPISODE_ASSEMBLY_IN_PROGRESS: '这一集正在装配，等它结束后再修改剪辑合同。',
  STORAGE_MIGRATION_IN_PROGRESS: '正在迁移输出目录，暂时不能写入新文件，请稍后重试。',
  OUTPUT_DIRECTORY_ABSOLUTE_REQUIRED: '请输入完整的本机绝对路径，例如 D:\\ShineOutput。',
  OUTPUT_DIRECTORY_DRIVE_ROOT_REFUSED: '请选择盘符下的专用文件夹，不要直接选择盘符根目录。',
  OUTPUT_DIRECTORY_NOT_A_DIRECTORY: '该路径不是文件夹，请重新选择。',
  OUTPUT_DIRECTORY_NOT_WRITABLE: '该目录无法写入，请选择有写入权限的文件夹。',
  OUTPUT_DIRECTORY_SOURCE_INVALID: '有源文件与台账不一致，已停止迁移，输出目录未切换。',
  OUTPUT_DIRECTORY_TARGET_CONFLICT: '目标目录里有同名但内容不同的文件，已停止迁移。',
  OUTPUT_DIRECTORY_COPY_FAILED: '复制文件失败，已停止迁移，输出目录未切换。',
  VARIANT_LORA_UNSUPPORTED: '当前选择的模型量化变体暂不支持风格 LoRA（V1 仅 INT8 主线支持），请切回 INT8 或移除风格 LoRA。',
  STYLE_LORA_LIMIT_EXCEEDED: '单个生产策略最多只能串联 3 个风格 LoRA。',
  STYLE_LORA_DUPLICATE: '同一风格 LoRA 不能在同一生产策略中重复挂载。',
  STYLE_LORA_STRENGTH_OUT_OF_RANGE: '风格 LoRA 强度必须在 0.00 到 1.50 之间。',
  STYLE_LORA_INVALID_TRIGGER: '风格 LoRA 触发词仅允许 ASCII 字母、数字、空格与常用标点，且不超过 160 个字符，禁止 H3 保留标签。',
  LORA_FILE_MISSING: '已选择的风格 LoRA 文件不在磁盘上，请刷新台账或重新导入。',
  LORA_HASH_MISMATCH: '风格 LoRA 文件哈希与台账记录不一致，可能已被修改，已拒绝用于生产。',
  LORA_NOT_VISIBLE_IN_COMFYUI: 'ComfyUI 实时模型列表中尚未发现该风格 LoRA，请确认 ComfyUI 加载了额外的 LoRA 路径配置并点击检测。',
  LORA_CORRUPT_HEADER: '该风格 LoRA 不是有效的 safetensors 权重文件（文件头损坏或体积不足）。',
  LORA_INVALID_EXTENSION: '风格 LoRA 仅支持 .safetensors 格式权重文件。',
  LORA_IN_USE: '该风格 LoRA 正被排片/生产任务引用，不能直接删除。',
};

/**
 * The unit the product measures these floors in.
 *
 * The raw number always stays in the text.  The unit only makes the number
 * readable: a person reads "约 15.0 GB", support reads "15360".
 */
const FLOOR_UNITS: Record<string, string> = {
  VRAM_INSUFFICIENT: 'MB', FREE_VRAM_BELOW_FLOOR: 'MB',
  RAM_BELOW_FLOOR: 'MB', RAM_INSUFFICIENT: 'MB', COMMIT_INSUFFICIENT: 'MB',
  DISK_INSUFFICIENT: 'GB',
};

/**
 * One structured diagnostic, written in the words a person can act on.
 *
 * A blocker is a fact, not a string: `{code, required, actual}`.  Joining the
 * array directly printed `[object Object]`, which hid both the reason and the
 * numbers.  The raw code and the measured numbers stay in the text so the
 * support line can read them.
 */
function describeDiagnostic(row: unknown): string {
  if (typeof row === 'string') return row;
  if (!row || typeof row !== 'object') return String(row);
  const fact = row as { code?: unknown; message?: unknown; required?: unknown; actual?: unknown };
  const code = typeof fact.code === 'string' ? fact.code : '';
  const message = typeof fact.message === 'string' ? fact.message : '';
  const hasNumbers = typeof fact.required === 'number' || typeof fact.actual === 'number';
  const unit = FLOOR_UNITS[code] ?? '';
  const numbers = hasNumbers
    ? `（要求 ${measure(fact.required, unit)}，本机 ${measure(fact.actual, unit)}）`
    : '';
  if (message) {
    // The server already writes a human sentence.  The measured numbers are
    // appended only when that sentence does not carry them yet.
    const carried = (typeof fact.required === 'number' && message.includes(String(fact.required)))
      || (typeof fact.actual === 'number' && message.includes(String(fact.actual)));
    return `${code ? `${code}：` : ''}${message}${carried ? '' : numbers}`;
  }
  if (code) return `${code}${numbers}`;
  return JSON.stringify(row);
}

/** A measured value, in its own unit and in the unit a person reads. */
function measure(value: unknown, unit: string): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return String(value ?? '—');
  if (unit === 'MB' && Math.abs(value) >= 1024) return `${value} MB（约 ${(value / 1024).toFixed(1)} GB）`;
  return unit ? `${value} ${unit}` : String(value);
}

/** A list of structured diagnostics, rendered one by one. */
function describeDiagnostics(rows: unknown): string {
  if (!Array.isArray(rows) || !rows.length) return '';
  return rows.map(describeDiagnostic).filter(Boolean).join('；');
}

/** Turn a FastAPI/pydantic error payload into one readable line; the raw
 *  technical JSON stays available for support but is no longer the only
 *  thing the user sees. */
export function describeDetail(detail: unknown): string {
  if (detail && typeof detail === 'object' && !Array.isArray(detail) && 'violations' in detail) {
    const violations = (detail as { violations?: Array<{ rule_id?: string; evidence?: string; remediation?: string }> }).violations;
    if (Array.isArray(violations) && violations.length) {
      return violations.map(v => `${v.rule_id ?? '校验'}：${v.evidence ?? '未通过'}${v.remediation ? `；${v.remediation}` : ''}`).join('；');
    }
  }
  if (typeof detail === 'string') {
    if (detail.startsWith('PIPELINE_SCENE_SCRIPT_QA_BLOCKED:')) {
      const codes = detail.split(':').slice(1).join(':').split(',').filter(Boolean);
      const reasons = codes.map((code) => QA_CHECK_LABELS[code] ?? '').filter(Boolean);
      return '这一场没有通过终校'
        + (reasons.length ? '：' + reasons.join('；') : '')
        + '。正文已保存，可以编辑修改后重新确认。';
    }
    if (detail.startsWith('CHARACTER_NAME_ALREADY_IN_USE:')) {
      const name = detail.slice('CHARACTER_NAME_ALREADY_IN_USE:'.length).trim();
      return `名字「${name || '该人物'}」已经是另一张人物素材的名字，人物对照因此被拒绝：`
        + '一个名字只能对应一张人物素材，否则镜头分不清谁是谁。'
        + '请给这一位改一个不重复的名字，或先核对已有同名素材是不是同一个人，再重新确认。'
        + '（CHARACTER_NAME_ALREADY_IN_USE）';
    }
    if (detail === 'STYLE_APPROVAL_CONTENT_CHANGED') return '风格草稿已在其他页面修改，请检查后重新确认（STYLE_APPROVAL_CONTENT_CHANGED）。';
    if (detail === 'STYLE_APPROVAL_CONTENT_REQUIRED') return '本次批准缺少确认的风格内容，请刷新工作台后重试（STYLE_APPROVAL_CONTENT_REQUIRED）。';
    if (ERROR_CODE_LABELS[detail]) return `${ERROR_CODE_LABELS[detail]}（${detail}）`;
    return detail;
  }
  if (Array.isArray(detail)) {
    const parts = detail.map((item) => {
      const loc: unknown[] = Array.isArray(item?.loc) ? item.loc : [];
      const field = String(loc.at(-1) ?? '');
      let msg = String(item.msg ?? '');
      if (item.type === 'value_error' && msg.startsWith('Value error, ')) msg = msg.slice('Value error, '.length);
      const prefix = FIELD_LABELS[field] ?? (field === 'spec' ? '' : loc.filter((part) => part !== 'body').join('.'));
      return prefix ? `${prefix}：${msg}` : msg;
    });
    return `服务器拒绝了这次提交（${parts.join('；')}）`;
  }
  if (detail && typeof detail === 'object' && 'blocked' in detail
      && Array.isArray((detail as { blocked?: unknown[] }).blocked)) {
    // A refused batch names every shot that cannot run and keeps the ones
    // that can: the person continues instead of losing the whole project.
    const payload = detail as {
      message?: string;
      blocked?: Array<{ shot_id?: string; shot_name?: string; message?: string; code?: string }>;
      runnable_shot_ids?: string[];
    };
    const parts = (payload.blocked ?? []).map((row) =>
      `「${row.shot_name ?? row.shot_id ?? '镜头'}」${row.message ?? row.code ?? '无法执行'}`);
    const runnable = payload.runnable_shot_ids ?? [];
    const tail = runnable.length ? `；其余 ${runnable.length} 个镜头仍可开拍` : '';
    const headline = typeof payload.message === 'string' ? payload.message
      : (payload.message ? describeDetail(payload.message) : '这一批里有镜头无法执行');
    return `${headline}${parts.length ? '：' + parts.join('；') : ''}${tail}`;
  }
  if (detail && typeof detail === 'object' && 'code' in detail
      && (detail as { code?: unknown }).code === 'STORYBOARD_BEAT_UNCOVERED') {
    // A hard gate before rendering: say how much is uncovered and what to do,
    // without handing the person a raw check code.
    const payload = detail as { message?: string;
      details?: { beats_total?: number; beats_covered?: number; beat_ids?: string[] } };
    const total = payload.details?.beats_total;
    const covered = payload.details?.beats_covered;
    const count = typeof total === 'number' && typeof covered === 'number'
      ? `（${total} 个节拍中还有 ${total - covered} 个没有镜头）` : '';
    const headline = typeof payload.message === 'string' ? payload.message
      : '有剧情节拍没有被任何镜头覆盖，不能落镜';
    return `${headline}${count}`
      + '请补镜头后重新生成分镜。';
  }
  if (detail && typeof detail === 'object' && 'code' in detail
      && typeof (detail as { code?: unknown }).code === 'string') {
    const coded = detail as { code: string; message?: unknown; blockers?: unknown[]; unknowns?: unknown[] };
    const base = typeof coded.message === 'string'
      ? coded.message
      : (coded.message ? describeDetail(coded.message)
        : (ERROR_CODE_LABELS[coded.code] || coded.code));
    // ``blockers`` and ``unknowns`` are lists of structured facts.  They are
    // rendered one by one; a plain join() printed "[object Object]" and threw
    // the diagnosis away.
    const diagnostics = [
      describeDiagnostics(coded.blockers),
      describeDiagnostics(coded.unknowns),
    ].filter(Boolean).join('；');
    return `${base}${diagnostics ? `：${diagnostics}` : ''}（${coded.code}）`;
  }
  if (detail && typeof detail === 'object' && 'message' in detail) {
    const raw = (detail as { message?: unknown }).message;
    const message = typeof raw === 'string' ? raw : describeDetail(raw);
    const code = 'code' in detail && detail.code ? `（${String(detail.code)}）` : '';
    return `${message}${code}`;
  }
  if (detail && typeof detail === 'object' && 'code' in detail && detail.code) {
    const code = String(detail.code);
    return ERROR_CODE_LABELS[code]
      ? `${ERROR_CODE_LABELS[code]}（${code}）`
      : `本机操作没有完成，请到专业设置查看专业日志。错误代码：${code}。`;
  }
  if (detail && typeof detail === 'object') return '本机操作没有完成，请到专业设置查看专业日志。错误代码：SETUP_OPERATION_FAILED。';
  return JSON.stringify(detail);
}

export class ApiError extends Error {
  constructor(message: string, public readonly status: number, public readonly code?: string,
              public readonly detail?: unknown) { super(message); }
}

/** 请求超时信号。``AbortSignal.timeout`` 在旧版 Edge WebView2 / Safari 16 之前
 *  不存在：直接调用会抛 TypeError，使每个带超时的请求都失败、界面误报「断线」。
 *  这里在缺失时回退到 AbortController + 定时器，超时行为完全一致。 */
export function timeoutSignal(ms: number): AbortSignal {
  if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function') {
    return AbortSignal.timeout(ms);
  }
  const controller = new AbortController();
  setTimeout(() => controller.abort(), ms);
  return controller.signal;
}

/** 常驻监督进程（独立环回端口）：后台死掉时页面无法经 API 重启它自己，
 *  由监督进程执行「空闲门禁 → 身份核验停止 → 幂等启动」。端口可经
 *  localStorage 覆盖，默认与启动器一致。 */
let discoveredSupervisorPort: number | null = null;
/** 服务栈自己的 supervisor 记录是唯一事实；localStorage 与 8790 只作旧栈回退。 */
export function noteSupervisorPort(port: number | null | undefined): void {
  if (typeof port === 'number' && Number.isFinite(port) && port > 0) discoveredSupervisorPort = port;
}
export function supervisorPort(): number {
  if (discoveredSupervisorPort) return discoveredSupervisorPort;
  const stored = Number(window.localStorage.getItem('shine-supervisor-port'));
  return Number.isFinite(stored) && stored > 0 ? stored : 8790;
}
export const supervisorBase = (): string => `http://127.0.0.1:${supervisorPort()}`;

export type RestartStatus = { phase: string; detail: string };

export async function restartStack(): Promise<{ status?: string; code?: string; detail?: string }> {
  const response = await fetch(`${supervisorBase()}/restart-stack`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Shine-Local-Action': '1' },
    signal: timeoutSignal(15000),
  });
  return response.json();
}

export async function restartStatus(): Promise<RestartStatus> {
  const response = await fetch(`${supervisorBase()}/restart-status`, { signal: timeoutSignal(5000) });
  return response.json();
}

export type LifecycleStatus = {
  idle_shutdown_minutes: number;
  ever_seen: boolean;
  last_seen_age_s: number | null;
  stack_running: boolean;
  worker: 'running' | 'stopped' | 'unknown' | 'absent';
  worker_m4?: 'running' | 'stopped' | 'unknown' | 'absent';
  phase?: string;
  last_stop: { at: number; kind: string; ok: boolean; detail: string } | null;
};

const supervisorHeaders = { 'Content-Type': 'application/json', 'X-Shine-Local-Action': '1' };

/** 页面在线心跳：关页即停报，监督进程据此在空闲宽限后自动退出整栈。 */
export async function presencePing(): Promise<void> {
  try {
    await fetch(`${supervisorBase()}/presence`, {
      method: 'POST', headers: supervisorHeaders, signal: timeoutSignal(5000),
    });
  } catch {
    /* 监督进程不在（未用启动器）时退化为现状，不刷错误 */
  }
}

export async function lifecycleStatus(): Promise<LifecycleStatus> {
  const response = await fetch(`${supervisorBase()}/lifecycle`, { signal: timeoutSignal(5000) });
  return response.json();
}

export async function stopStack(): Promise<{ status?: string; code?: string; detail?: string; blockers?: string[] }> {
  const response = await fetch(`${supervisorBase()}/stop-stack`, {
    method: 'POST', headers: supervisorHeaders, signal: timeoutSignal(15000),
  });
  return response.json();
}

export async function stopWorker(): Promise<{ status?: string; code?: string; detail?: string }> {
  const response = await fetch(`${supervisorBase()}/stop-worker`, {
    method: 'POST', headers: supervisorHeaders, signal: timeoutSignal(30000),
  });
  return response.json();
}

export async function startWorker(): Promise<{ status?: string; code?: string; detail?: string }> {
  const response = await fetch(`${supervisorBase()}/start-worker`, {
    method: 'POST', headers: supervisorHeaders, signal: timeoutSignal(30000),
  });
  return response.json();
}

/** 服务复核验前置：停 Worker 并等它真的下线，不伪造心跳。
 *
 *  后端按心跳判断 Worker 是否在线（心跳约 30 秒后过期），只等进程消失就
 *  重试，服务核验会以「Worker 还在」再拒一次 —— 人就卡在同一个按钮上。
 *  所以这里等后端自己也说「不在线」再返回。 */
export async function stopWorkerAndWaitOffline(): Promise<void> {
  const result = await stopWorker();
  if (result.code) throw new Error(result.detail || result.code);
  for (let tick = 0; tick < 30; tick += 1) {
    await new Promise((resolve) => setTimeout(resolve, 2000));
    const state = await lifecycleStatus();
    if (state.worker === 'running') continue;
    if (await workerStillOnline()) continue;
    return;
  }
  throw new Error('Worker 心跳尚未过期，请稍后重试。');
}

/** 后端自己的判断：Worker 是否还被算作在线。 */
async function workerStillOnline(): Promise<boolean> {
  try {
    const status = await api<SystemStatus>('/system/status', {
      signal: timeoutSignal(8000), cache: 'no-store',
    });
    return Boolean(status.worker_online ?? status.production_mode?.worker_online);
  } catch {
    return false;
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  headers.set('X-Shine-Local-Action', '1');
  const response = await fetch(`${API}${path}`, { ...init, headers });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    let code: string | undefined;
    let detail: unknown;
    try {
      const body = await response.json();
      detail = body.detail;
      message = body.detail === undefined ? JSON.stringify(body) : describeDetail(body.detail);
      if (typeof body.detail?.code === 'string') code = body.detail.code;
      else if (typeof body.detail === 'string' && /^[A-Z][A-Z0-9_]*$/.test(body.detail)) {
        // Many endpoints still answer with the bare code as the detail.  The
        // page has inline recovery entries keyed by that code (stop the
        // Worker, then validate again); without the code the button never
        // appears and the person is told to go and find the switch herself.
        code = body.detail;
      }
    } catch { /* keep HTTP status */ }
    if (response.status === 500 && message === 'Internal Server Error') {
      // 只有 FastAPI 的默认 500 文案没有诊断价值：把它换成说清结果的中文。
      // 其它状态码（503 等）带着真实诊断原文，必须原样保留。
      message = '服务端内部错误（HTTP 500）。这次请求没有完成，'
        + '请稍后重试；若反复出现，请到工作台日志里查看原因。';
    }
    throw new ApiError(message, response.status, code, detail);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});

/** 探测未知/失败时省略 disk_free（JSON.stringify 丢弃 undefined）：
 *  服务端对 None 走权威 disk_info 判定，不再因 0 假失败。 */
export const knownFreeBytes = (value: number | undefined | null): number | undefined =>
  typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : undefined;

export type FilmTypeId = 'live_action' | 'animation';

export type StyleDimension =
  | 'photography_language' | 'shot_blocking' | 'color_palette' | 'lighting_tone'
  | 'lens_texture' | 'editing_rhythm' | 'sound_performance';

export type Style = Record<StyleDimension, string> & {
  film_type?: FilmTypeId | null;
  dialogue_ratio_percent?: number | null;
};
export type DialogueCoverage = {
  target_percent: number; dialogue_beats: number; total_beats: number; adapted_lines: number;
};

export type FilmTypeOption = {
  id: FilmTypeId; label: string; instruction_en: string;
};

export type DirectorStyleSummary = {
  profile_id: string; profile_version: string; profile_sha256: string;
  strength: 'subtle' | 'balanced' | 'strong'; resolution_sha256: string;
};

export type DirectorStyleProfile = {
  id: string; name_zh: string; version: string; summary_zh: string;
  categories: string[]; sha256: string; source: string;
  technique_count: number; availability: string;
};

export type DirectorStylePreview = {
  profile: DirectorStyleProfile;
  style_bible: Style;
  diff: Array<{ field: StyleDimension; current: string; suggested: string; changed: boolean }>;
  resolution: {
    selected_technique_ids: string[];
    constraints: Record<string, string[]>;
    warnings: string[];
    resolution_sha256: string;
  };
};

export type Project = {
  id: string; title: string; description: string; language: string;
  frozen_style_version_id: string | null; style_draft: Style | null;
  allow_remote_review: boolean; auto_repair_enabled: boolean; created_at: string;
};

export type Asset = {
  id: string; project_id: string; filename: string; kind: string; content_type: string;
  sha256: string; byte_size: number; role: string | null; entity_id: string | null;
  tags: string[]; duration_s: number | null; width: number | null; height: number | null;
  approved: boolean; locked: boolean; approved_at: string | null; locked_at: string | null;
};

export type StyleVersion = {
  id: string; project_id: string; version: number; sha256: string; snapshot: Style;
  director_style?: DirectorStyleSummary | null;
  approved_by: string; approval_note: string; frozen_at: string;
  impact?: { affected_shot_ids: string[]; invalidated_job_ids: string[] };
};

export type Binding = {
  id: string; asset_id: string; filename: string; kind: string; use_as: string;
  role: string | null; frame_role: string | null; ordinal: number; sha256: string;
  entity_id?: string | null;
};

export type Shot = {
  id: string; project_id: string; name: string; revision: number;
  spec: {
    story_beat?: string; duration_target_s?: number; style_version_id?: string;
    characters?: string[]; required_asset_ids?: string[]; dialogue?: Array<{
      speaker_id: string; text: string; start_s: number; end_s: number;
    }>; continuity?: Record<string, unknown>;
  };
  bindings: Binding[];
};

export type PromptRuleValidation = {
  rulepack_id: string; rulepack_hash: string; rulepack_locked: boolean; passed: boolean;
  violations: RuleViolationItem[]; warnings?: RuleViolationItem[]; next_step?: string | null;
};

export type ShotInspection = {
  spatial: {
    non_proportional: boolean;
    scale: string;
    landmarks: string[];
    regions: Array<{ id: string; description: string }>;
    formations: Array<{
      id: string; label: string; region_id: string; facing: string; extent: string;
      contact: string | null;
      gaps: Array<{ target: string; band: string; note: string }>;
    }>;
    actors: Array<{
      character: string; region_id: string; formation_id: string; position: string;
      posture: string; facing: string; prop_state: string | null;
      visible_in_opening: boolean; visible_in_shot: boolean;
      gaze_target: string; zone: string; screen_facing: string;
    }>;
    movements: Array<{
      subject: string; start_s: number; end_s: number;
      from_position: string; to_position: string;
      posture: string | null; facing: string; prop_state: string | null; movement: string;
    }>;
    camera_intent: Record<string, string>;
    sub_shots: Array<{
      index: number; start_s: number; visible_subjects: string[];
      explicit_empty: boolean; inherited_legacy: boolean;
    }>;
  };
  visibility: {
    visible_subjects: string[];
    offscreen_speakers: string[];
    narrator_present: boolean;
  };
  prompt_inspector: {
    compiler_version: string | null;
    prompt_sha256: string | null;
    manifest_sha256: string | null;
    char_count: number;
    estimated_tokens: number;
    sections: Record<string, string>;
    references: Array<{
      label: string; asset_id: string; use_as: string;
      role: string | null; asset_role: string | null;
      entity_id: string | null; sha256: string | null; purpose: string;
    }>;
    hard_facts: Array<{ source_field: string; label: string; value: string }>;
    soft_suggestions: Array<{ source_field: string; label: string; value: string }>;
    omitted_facts: Array<{ source_field: string; reason: string }>;
  };
};

export type PromptPreview = {
  shot_id: string; shot_revision: number; mode: string; compiled_prompt: string;
  sections: Record<string, string>; prompt_sha256: string; compiler_version: string;
  rule_version: string; labels: Record<string, string>; warnings: string[];
  rule_validation?: PromptRuleValidation | null;
  reference_manifest: Array<{ label: string; asset_id: string; sha256: string; use_as: string }>;
  style_version_id: string; style_hash: string;
  inspection?: ShotInspection | null;
};

export type JobAttempt = {
  id: string; attempt_no: number; status: string; provider_job_id: string | null;
  failure_code: string | null; submit_intent_at: string; submit_ack_at: string | null;
  progress: number; output_sha256: string | null; output_bytes: number | null;
  reconciliation_state: string | null; request_fingerprint: string;
  attempt_kind?: string; parent_attempt_id?: string | null; prompt_sha256?: string | null;
  parameter_sha256?: string | null; manifest_sha256?: string | null;
  prompt_graph_sha256?: string | null; repair_reason?: string | null;
};

export type QualityGate = {
  id: string; job_id: string; attempt_id: string | null; artifact_id: string | null;
  gate_name: string; status: string; required: boolean; is_mock: boolean;
  model: string | null; confidence: number | null; error_code: string | null;
  coverage: string; evidence: Record<string, unknown>; created_at: string;
};

export type RepairRecord = {
  id: string; action: string; root_cause: string; changes: string[]; outcome: string; created_at: string;
};

export type AdvisoryReview = {
  id: string; kind: string | null; status: string; error_code: string | null;
  model_id: string | null; artifact_id: string | null; artifact_sha256: string | null;
  job_id: string | null; started_at: string | null; finished_at: string | null;
  outcome: string | null; is_mock: boolean | null;
};

export type Job = {
  id: string; project_id: string; shot_id: string; shot_name: string; shot_revision: number;
  status: string; state_version: number; provider: string; simulated: boolean;
  video_created: boolean; paused: boolean; stale: boolean; failure_code: string | null;
  provider_job_id: string | null; semantic_retries: number; max_semantic_retries: number;
  style_version_id: string; generation_mode: string | null; workflow_profile_id: string | null;
  compiled_prompt_sha256: string | null; artifact_id: string | null; last_qc_result: string | null;
  last_repair_plan: Record<string, unknown> | null;
  request_revision?: number; quality_verification?: string | null;
  acceptance_status?: 'accepted' | 'pending_review' | 'rejected' | 'mock' | 'not_run';
  acceptance_note?: string | null; acceptance_final_gate?: string | null;
  advisory_reviews?: AdvisoryReview[];
  request: {
    reference_manifest: Array<{ label: string; asset_id: string; sha256: string; use_as: string }>;
    compiled_prompt_sha256?: string; compiler_version?: string; rule_version?: string;
    self_review_scope?: 'basic' | 'full'; basic_review_resolution?: { width: number; height: number } | null;
  };
  attempts: JobAttempt[]; repairs: RepairRecord[];
  compiled_prompt?: string | null; compiled_prompt_sections?: Record<string, string>;
  created_at: string; updated_at: string;
};

export type WorkerStatus = {
  worker_id: string; online: boolean; version: string; pid: number | null; status: string;
  current_job_id: string | null; current_phase: string | null;
  last_heartbeat_at: string; last_error: string | null; processed_count: number;
};

/** 后端权威的「演示 / 真实制作」状态。renderer_online 只是当前探活结果：
 * 受管渲染器空闲停机是正常状态，不代表制作模式失效。 */
export type ProductionModeStatus = {
  mode: 'DEMO' | 'SETUP_REQUIRED' | 'VALIDATION_REQUIRED' | 'READY' | 'RUNNING'
  | 'BLOCKED' | 'RECONCILE_REQUIRED' | string;
  label: string;
  detail: string;
  action: 'enable_real' | 'start_making' | 'view_progress' | 'check_fix' | null;
  code: string | null;
  render_provider: string;
  runtime_status: string;
  renderer_online: boolean;
  worker_online: boolean;
  running_jobs: number;
  series_active: number;
  /** 待核对租约所属的作品与运行：顶栏「去处理」直达卡住的生产页。 */
  focus?: { project_id: string; run_id: string | null } | null;
};

export type SystemStatus = {
  api_online: boolean; data_dir: string; supervisor_port: number | null;
  source_identity?: { kind?: string; display?: string; digest?: string; dirty?: boolean | null } | null;
  worker_online: boolean; mock_provider_available: boolean;
  h3_connected: boolean; render_mode: string; pending_jobs: number; running_jobs: number;
  failed_jobs: number; blocked_jobs: number; workers: WorkerStatus[]; last_error: string | null;
  production_mode: ProductionModeStatus;
};

/** The one verdict every configuration surface reads.
 *
 * The badge, the director's 基础配置 page and the expert's 设置 page all
 * describe the same machine.  When each derives its own conclusion they
 * disagree, and the person cannot tell which one to believe.  This is the
 * shared answer. */
export type SetupVerdict = {
  mode: string;
  label: string;
  detail: string;
  action: 'enable_real' | 'start_making' | 'view_progress' | 'check_fix' | null;
  code: string | null;
  runtime_status: string | null;
  runtime_error: string | null;
  services_verified: boolean;
  validation_blockers: string[];
  has_active_runtime: boolean;
  has_candidate_runtime: boolean;
};

export type SetupCapabilityState =
  | 'MISSING' | 'FOUND' | 'VERIFIED' | 'BOUND' | 'READY' | 'VERIFIED_RENDER' | 'UNKNOWN';

export const SETUP_CAPABILITY_LABEL: Record<SetupCapabilityState, string> = {
  MISSING: '待下载',
  FOUND: '待启用',
  VERIFIED: '待启用',
  BOUND: '待启用',
  READY: '已就绪',
  VERIFIED_RENDER: '已真实验证',
  UNKNOWN: '待检测',
};

/** 一张能力卡的状态角标。基础配置页与素材中心共用这一处实现，不会各写一套词：
 *  整备任务正在推进这张卡 →「整备中」；就绪/已验证统一为「已就绪」。 */
export function setupCapabilityBadge(
  _key: string,
  cap: { state: SetupCapabilityState; next_step?: { code?: string | null } | null;
    two_step?: { run?: { state?: string } } | null },
): string {
  if (cap.two_step?.run?.state === 'PREPARING') return '整备中';
  if (cap.state === 'VERIFIED_RENDER' || cap.state === 'READY') return '已就绪';
  return SETUP_CAPABILITY_LABEL[cap.state] ?? cap.state;
}

export type EnvironmentSnapshot = {
  schema: 'shine.environment.v1';
  comfyui_root: string | null;
  services_verified: boolean;
  capabilities: Record<string, { state: SetupCapabilityState; label: string }>;
};

export type QCReport = {
  id: string; result: string; is_mock: boolean; reviewer: string;
  report: {
    hard_failures?: Array<{ code: string; evidence: string; evidence_time_s?: number }>;
    soft_scores?: Record<string, number>; review_confidence?: number;
    technical?: { result: string; checks: Array<{ name: string; status: string; detail: string }> };
    semantic?: Array<{ reviewer: string; is_mock: boolean; findings: Array<{ code: string; severity: string; confidence: number; message: string }> }>;
    coverage?: Record<string, string>;
  };
  created_at: string;
};

export type ProviderProfile = {
  id: string; name: string; kind: string; base_url: string; model: string;
  has_api_key: boolean; capabilities: Record<string, unknown>; timeout_s: number;
  max_retries: number; temperature: number; enabled: boolean; created_at: string; updated_at: string;
  generation_options?: { max_completion_tokens?: number | null; reasoning_effort?: string | null };
  /** not_set | stored | missing | unreadable - never the key itself. */
  secret_status?: string;
  evidence?: {
    secret_status?: string; connection_status?: string; catalog_status?: string;
    generation_status?: string; last_connection_checked_at?: string | null;
    last_generation_checked_at?: string | null;
  };
};

/** The evidence of one provider check.
 *
 *  The connection fields and the generation fields are separate facts: a
 *  reachable provider with a listed model is not a generation acceptance. */
export type ProviderTestResult = {
  ok: boolean; level: string;
  reachable: boolean | null; auth_ok: boolean | null; catalog_ok: boolean | null;
  model_listed: boolean | null; generation_ok: boolean | null; structured_output_ok: boolean | null;
  model: string | null; latency_ms: number | null;
  error_code: string | null; message: string;
  capabilities: Record<string, unknown>;
  checked_config_sha256: string | null; checked_at: string | null;
};

export type AgentRoute = { role: string; provider_profile_id: string; profile_name: string };

export type LlmRole = {
  role: string; label_zh: string; group: string; business_entry: string; required: boolean;
  capability_type: string; dependency_stages: string[]; description: string;
  profile_id: string | null; profile_name: string | null; profile_kind: string | null;
  profile_enabled: boolean | null; profile_valid: boolean; code: string | null;
  generation_code: string | null; readiness_status: string; secret_status: string;
  connection_status: string; catalog_status: string; generation_status: string;
  last_connection_checked_at: string | null; last_generation_checked_at: string | null;
};

export type LlmReadiness = {
  status: string; workflow: string; role_count: number; roles: LlmRole[];
  required_role_count?: number; optional_missing?: string[];
  verification: string; generation_verification: string; generation_status: string;
  text_agent_ready: boolean;
};

export type LlmOverview = {
  contract: string; profiles: ProviderProfile[]; routes: AgentRoute[]; route_revision: string;
  roles: LlmRole[]; readiness: LlmReadiness;
  multimodal_capabilities: Array<Record<string, unknown>>; workflows: string[];
};

export type AgentRouteAssignment = { role: string; provider_profile_id: string | null };

export type AgentRoutePreview = {
  /** Route decision and impact use the backend's single pinned-snapshot verdict. */
  expected_revision: string; updates: AgentRouteAssignment[];
  changes: Array<{
    role: string; action: 'added' | 'reassigned' | 'removed' | 'unchanged';
    from_profile_id: string | null; to_profile_id: string | null;
    from_profile_name: string | null; to_profile_name: string | null;
  }>;
  changed_role_count: number;
  affected_tasks: Array<{
    task_id: string; role: string; status: string; model_profile_id: string; model_id: string;
    continuity: 'PINNED_MODEL' | 'BLOCKING_ROUTE'; consumes_role: string;
  }>;
  blocking_tasks: Array<{
    task_id: string; role: string; status: string; model_profile_id: string; model_id: string;
    continuity: 'BLOCKING_ROUTE'; consumes_role: string;
  }>;
  blockers: Array<{ role: string; code: string; message: string }>;
  can_apply: boolean;
};

export type WorkflowProfile = {
  id: string; project_id: string | null; name: string; mode: string; graph_sha256: string;
  parameter_map: Record<string, string>; required_nodes: string[]; checkpoint_id: string;
  validated_against: Record<string, unknown> | null; created_at: string;
  model_identity?: Record<string, unknown>;
};

export type AuditItem = {
  id: string; project_id: string | null; actor: string; event_type: string;
  entity_type: string; entity_id: string; entity_label?: string | null;
  payload: Record<string, unknown>; created_at: string;
};

export type AuditPage = { items: AuditItem[]; total: number; limit: number; offset: number };

export type RepairSuggestion = {
  job_id: string; plan: Record<string, unknown>; auto_apply: boolean; error_category: string;
};

export type SystemHealth = { ok: boolean; message: string; h3_nodes?: string[]; node_count?: number };

/** The frame and clip length of a real H3 run; H3 facts: 24 fps, multiples of 32, 4–15 s. */
export type OutputSpec = {
  width: number;
  height: number;
  fps?: 24;
  clip_seconds: number | null;
};

export type ProductionSeriesItem = {
  id: string; shot_id: string; position: number; status: string; job_id: string | null;
  continuity_mode: string; failure_code: string | null; job_status: string | null;
  job_artifact_id: string | null; job_failure_code: string | null;
};

export type ProductionSeries = {
  id: string; project_id: string; status: string; provider: string;
  workflow_profile_id: string | null; generation_mode: string | null;
  self_review_scope: string; output_spec: OutputSpec | null; shot_count: number; completed_count: number;
  worker_id: string | null; lease_id: string | null; current_job_id: string | null;
  state_version: number; failure_code: string | null;
  finalization_state: string; finalization_note: string | null;
  edit_intent_artifact_id: string | null;
  delivery_result: {
    order_id: string; version: number; artifact_id: string; sha256: string;
    byte_size: number; duration_s: number; width: number; height: number;
    fps: number; review_state: string; edl_source: string;
  } | null;
  created_at: string | null; started_at: string | null; finished_at: string | null;
  items: ProductionSeriesItem[];
};

export type TerminologyTerm = { canonical: string; aliases: string[] };

export type ProjectTerminology = {
  id: string; project_id: string; revision: number; terms: TerminologyTerm[];
  notes: string; sha256: string; source: string; created_by: string;
  created_at: string; updated_at: string;
};

export type SubtitleCue = { index: number; start_s: number; end_s: number; text: string };

export type SubtitleTrack = {
  id: string; project_id: string; revision: number; status: string; cues: SubtitleCue[];
  episode_id: string | null;
  sha256: string; source: string; source_artifact_sha256: string | null;
  created_by: string; created_at: string; updated_at: string;
};

/* ======================= 导演流程 / 整部作品 ======================= */

export type JourneyStage = {
  id: 'script' | 'plan' | 'storyboard' | 'assets' | 'package' | 'production' | 'post';
  label: string;
  done: boolean;
  summary: string;
  blockers: Array<{ code: string; message: string; shot_id?: string; asset_id?: string }>;
  facts: Record<string, unknown>;
};

export type Journey = {
  project_id: string;
  stages: JourneyStage[];
  next_stage: string | null;
  /** The exact package/run every production view must project. */
  scope?: { package_id: string | null; package_revision: number | null; run_id: string | null; shot_count: number };
  package: { id: string; revision: number; status: string; stale: boolean } | null;
  episode_plan: { id: string; version: number; episodes: number } | null;
  run: {
    id: string; status: string; required_episode_count: number;
    delivered_episode_count: number;
    accepted_episode_count?: number;
    blockers: Array<{ code: string; message: string }>;
    control_reason: string | null; last_progress_at: string | null;
  } | null;
};

export type PlannedEpisode = {
  episode_id: string; order: number; title: string; shot_ids: string[];
  section_ids?: string[];
  planned_seconds: number; boundary_note: string;
};

export type EpisodePlan = {
  id: string; project_id: string; version: number; status: string;
  target_seconds: number; tolerance_seconds: number; sha256: string; source: string;
  payload: {
    episodes: PlannedEpisode[]; target_seconds: number; tolerance_seconds: number;
    mode?: 'shots' | 'sections';
    source?: { outline_artifact_id?: string; outline_sha256?: string };
  };
  created_at: string; confirmed_at: string | null;
};

export type ExcludedFeatureItem = {
  feature: string;
  code: string;
  reason: string;
  recipe_id?: string | null;
};

export type ShotStrategyProjection = {
  mode: 'Ref2VA' | 'I2VA' | 'FL2VA' | string;
  variant_id: string;
  accelerator_id: string;
  effective_strategy?: ProductionStrategy | null;
  effective_strategy_sha256: string;
  excluded_features: ExcludedFeatureItem[];
  warnings: string[];
};

export type MotionLoraSpec = {
  lora_id: string; lora_name: string; sha256: string; strength_model: number; trigger_word: string; intent: string;
};
export type MotionLoraResolution = {
  preset: string; resolved_preset: string | null; motion_loras: MotionLoraSpec[]; fallback_reason: string | null;
};

export type ShotGenerationSnapshot = {
  motion_lora_resolution?: MotionLoraResolution | null;
  route_schema_version?: string;
  mode: 'Ref2VA' | 'I2VA' | 'FL2VA' | string;
  mode_resolution?: ShotModeResolution | null;
  effective_strategy?: ProductionStrategy | null;
  effective_strategy_sha256?: string | null;
  variant_id?: string | null;
  accelerator_id?: string | null;
  excluded_features?: ExcludedFeatureItem[];
  warnings?: string[];
  reference_manifest_sha256?: string | null;
};

export type DirectorPackage = {
  id: string; project_id: string; revision: number; status: string;
  stale: boolean; stale_reason: string | null; scope_digest: string; manifest_sha256: string;
  policy_hash: string; episode_count: number; shot_count: number;
  episode_plan: { plan_id: string; version: number; sha256: string; target_seconds: number } | null;
  script: Record<string, unknown> | null;
  style: { style_version_id: string; version: number; sha256: string } | null;
  binding: {
    workflow_profile_id: string; mode: string; graph_sha256: string; checkpoint_id: string;
    generation_mode: string | null; output: Record<string, unknown>;
    strategy?: ProductionStrategy | null;
    provider?: 'comfyui' | 'tela' | string;
  } | null;
  policy: Record<string, unknown> | null;
  episodes: Array<{
    episode_id: string; position: number; title: string; shot_count: number;
    planned_seconds: number; manifest_sha256: string;
    shots?: Array<{
      shot_id: string;
      name: string;
      revision: number;
      continuity_mode?: string;
      generation?: ShotGenerationSnapshot | null;
    }>;
  }>;
  created_at: string; confirmed_at: string | null;
};

export type PackageReadiness = {
  package_id: string; revision: number; status: string; stale: boolean;
  scope_digest: string; manifest_sha256: string; config_fingerprint: string;
  ready: boolean; startable: boolean;
  blockers: Array<{ code: string; message: string; shot_id?: string; asset_id?: string }>;
  episode_count: number; shot_count: number; checked_at: string;
};

export type DeliveryAcceptance = {
  id: string;
  decision: 'accepted' | 'rejected';
  watched: boolean;
  evidence: string;
  actor: string;
  artifact_sha256: string;
  created_at: string;
};

export type DeliveryOrderProgress = {
  order_id: string;
  status: string;
  subtitle_revision?: number | null;
  stage: string;
  percent: number;
  detail: string;
  failure_code?: string | null;
  updated_at?: string | null;
};

export type DeliveryFormat = 'lossless_mkv' | 'prores_mov';

export type RunEpisode = {
  id: string; episode_id: string; position: number; title: string; status: string;
  shot_count: number; passed_shot_count: number; planned_seconds: number;
  shot_ids?: string[];
  post_contract?: { cuts?: Array<{ shot_id: string; in_s: number; out_s: number }>;
    subtitle_revision?: number | null; subtitle_sha256?: string;
    delivery_format?: DeliveryFormat } | null;
  actual_seconds: number | null; delivery_order_id: string | null;
  delivered_artifact_id: string | null; delivered_sha256: string | null;
  acceptance?: DeliveryAcceptance | null;
  assembly?: DeliveryOrderProgress | null;
  blocker_code: string | null; delivered_at: string | null;
  batches: Array<{
    batch_key: string; status: string; series_id: string | null; shot_count: number;
    failure_code: string | null; dispatched_at: string | null;
  }>;
};

export type RuleViolationItem = {
  rule_id: string; affected_field: string; evidence: string; remediation?: string;
};

export type ProductionRunBlocker = {
  episode_id: string; location: string; code: string; message: string; next_step: string;
  shot_id?: string; shot_name?: string; shot_position: number | null; cut_and_resume?: boolean;
  violations?: RuleViolationItem[];
};

export type ProductionRun = {
  id: string; project_id: string; package_id: string; package_revision: number;
  manifest_sha256: string; scope_digest: string; status: string; state_version: number;
  control_reason: string | null; blocker_count: number;
  scope: { episode_ids: string[]; all_episodes: boolean; shot_count: number };
  counters: Record<string, number>;
  progress: {
    required_episode_count: number; delivered_episode_count: number;
    producing_episode_count: number; blocked_episode_count: number;
    batch_count: number; passed_batch_count: number; delivered_seconds: number;
    passed_shot_count: number;
  };
  created_at: string; started_at: string | null; finished_at: string | null;
  last_progress_at: string | null; heartbeat_at: string | null;
  episodes?: RunEpisode[];
  blockers?: ProductionRunBlocker[];
  created?: boolean;
};

export type RunEvent = {
  id: number; kind: string; message: string; payload: Record<string, unknown>; created_at: string;
};

export const getJourney = (projectId: string, scope?: { packageId?: string | null; runId?: string | null }) => {
  const query = new URLSearchParams();
  if (scope?.packageId) query.set('package_id', scope.packageId);
  if (scope?.runId) query.set('run_id', scope.runId);
  const suffix = query.toString() ? `?${query.toString()}` : '';
  return api<Journey>(`/projects/${projectId}/journey${suffix}`);
};

export const listEpisodePlans = (projectId: string) =>
  api<EpisodePlan[]>(`/projects/${projectId}/episode-plans`);

export const createEpisodePlan = (
  projectId: string, targetSeconds: number, toleranceSeconds: number, mode?: 'shots' | 'sections',
) =>
  api<EpisodePlan>(`/projects/${projectId}/episode-plans`,
    json('POST', { target_seconds: targetSeconds, tolerance_seconds: toleranceSeconds, ...(mode ? { mode } : {}) }));

export const materializeEpisodePlan = (projectId: string, version: number) =>
  api<EpisodePlan>(`/projects/${projectId}/episode-plans/${version}/materialize`, json('POST', {}));

export const confirmEpisodePlan = (projectId: string, version: number, sha256: string) =>
  api<EpisodePlan>(`/projects/${projectId}/episode-plans/${version}/confirm`,
    json('POST', { expected_sha256: sha256 }));

export const listDirectorPackages = (projectId: string) =>
  api<DirectorPackage[]>(`/projects/${projectId}/director-packages`);

export const createDirectorPackage = (
  projectId: string,
  body: { workflow_profile_id: string; generation_mode?: string | null; output?: Record<string, unknown> | null;
    policy?: Record<string, unknown> | null;
    episode_ids?: string[] | null },
) => api<DirectorPackage>(`/projects/${projectId}/director-packages`, json('POST', body));

export const getPackageReadiness = (packageId: string) =>
  api<PackageReadiness>(`/director-packages/${packageId}/readiness`);

export const confirmDirectorPackage = (packageId: string, expectedManifest: string) =>
  api<DirectorPackage>(`/director-packages/${packageId}/confirm`,
    json('POST', { expected_manifest_sha256: expectedManifest }));

export const listProductionRuns = (projectId: string) =>
  api<ProductionRun[]>(`/projects/${projectId}/production-runs`);

export const createProductionRun = (projectId: string, body: { package_id: string; episode_ids?: string[] | null }) =>
  api<ProductionRun>(`/projects/${projectId}/production-runs`, json('POST', body));

export const getProductionRun = (runId: string) =>
  api<ProductionRun>(`/production-runs/${runId}`);

export const getDeliveryAcceptance = (artifactId: string) =>
  api<{ artifact_id: string; artifact_sha256: string; acceptance: DeliveryAcceptance | null }>(
    `/deliveries/${artifactId}/acceptance`);

/** 「待你确认」的真实动作：人看过之后明确接受或拒绝这一版成片。 */
export const decideDeliveryAcceptance = (
  artifactId: string,
  body: { decision: 'accepted' | 'rejected'; watched: boolean; evidence: string; expected_sha256: string },
) =>
  api<{ acceptance: DeliveryAcceptance; artifact_id: string }>(
    `/deliveries/${artifactId}/acceptance`,
    json('POST', { ...body, request_id: crypto.randomUUID() }));

export const getRunEvents = (runId: string, afterId = 0) =>
  api<RunEvent[]>(`/production-runs/${runId}/events?after_id=${afterId}&limit=40`);

export const controlProductionRun = (runId: string, action: 'pause' | 'resume' | 'cancel' | 'reconcile',
  options?: { cut_shot_id: string; expected_state_version: number }) =>
  api<{ id: string; status: string; state_version?: number | null; message?: string; blockers?: ProductionRunBlocker[] }>(
    `/production-runs/${runId}/${action}`, json('POST', options ?? {}));

export type EpisodePostContract = {
  cuts?: Array<{ shot_id: string; in_s: number; out_s: number }>;
  subtitle_revision?: number | null;
  delivery_format?: DeliveryFormat;
};

export const setEpisodePostContract = (runId: string, episodeId: string, body: EpisodePostContract) =>
  api<{ episode_id: string; post_contract: Record<string, unknown> | null; delivery_order_id: string | null;
    status: string }>(`/production-runs/${runId}/episodes/${episodeId}/post-contract`, json('PUT', body));

/* ======================= 入口：想法 / 导入 ======================= */

export type CreativeBriefPayload = {
  idea: string;
  genre?: string; audience?: string; theme?: string; core_conflict?: string; ending_direction?: string;
  language?: string; aspect_ratio?: string; episode_count_hint?: number | null;
  target_seconds_per_episode?: number; tolerance_seconds?: number;
  locked_facts?: string[]; forbidden_changes?: string[]; visual_direction?: string;
};

export type CreativeBrief = {
  id: string; version: number; payload: CreativeBriefPayload & { version: number };
  sha256: string; confirmed: boolean; stale: boolean; created_at: string; confirmed_at: string | null;
  script_task: {
    id: string; status: string; stage?: string | null; error_code: string | null;
    document_id: string | null;
    document_sha256: string | null; external_outcome: string | null;
    reconciliation?: string | null; next_step?: string | null; created_at: string;
  } | null;
  task_id?: string;
};

export type ScriptDocument = {
  id: string; project_id: string; filename: string; content_type: string; sha256: string;
  source_format: string; created_at: string; text_preview?: string; text_length?: number;
};

export const listCreativeBriefs = (projectId: string) =>
  api<CreativeBrief[]>(`/projects/${projectId}/creative-briefs`);

export const saveCreativeBrief = (projectId: string, body: CreativeBriefPayload) =>
  api<CreativeBrief>(`/projects/${projectId}/creative-briefs`, json('POST', body));

export const confirmCreativeBrief = (projectId: string, briefId: string, sha256: string) =>
  api<CreativeBrief>(`/projects/${projectId}/creative-briefs/${briefId}/confirm`,
    json('POST', { expected_sha256: sha256 }));

export const generateScriptFromBrief = (projectId: string, briefId: string, remoteTextConsent: boolean) =>
  api<CreativeBrief>(`/projects/${projectId}/creative-briefs/${briefId}/generate-script`,
    json('POST', { remote_text_consent: remoteTextConsent }));

export const listScriptDocuments = (projectId: string) =>
  api<ScriptDocument[]>(`/projects/${projectId}/documents`);

export function uploadScriptDocument(projectId: string, file: File) {
  const form = new FormData();
  form.append('file', file);
  return api<ScriptDocument>(`/projects/${projectId}/documents`, { method: 'POST', body: form });
}

/* ======================= 新机部署组合推荐 ======================= */

export type ImageVramEvidenceLevel =
  | 'measured_on_this_machine'
  | 'measured_on_similar_hardware'
  | 'reported_by_users'
  | 'estimated';

export type ImageVramClassInfo = {
  id: string;
  label: string;
  min_mb: number;
  evidence?: ImageVramEvidenceLevel | string | null;
};

export type ImageVramClassRow = {
  id: string;
  label: string;
  min_mb: number;
  evidence: ImageVramEvidenceLevel | string | null;
  advice: string;
};

export type ImageVramAdvice = {
  blocks: boolean;
  gpu: { total_mb: number; free_mb: number | null } | null;
  status: 'fits' | 'unverified' | 'cannot_start' | 'unknown' | string;
  class: ImageVramClassInfo | null;
  evidence: { level: ImageVramEvidenceLevel | string | null; detail: string };
  usage_mb: number;
  peak_total_mb: number;
  measured_on: string;
  start_free_mb: number;
  supported_total_mb: number | null;
  headroom_mb: number | null;
  headline: string;
  notes: string[];
  classes: ImageVramClassRow[];
};

export type DeploymentOption = {
  purpose: 'h3_video' | 'image_prep' | string;
  label: string;
  skippable: boolean;
  catalog_id?: string;
  catalog_version?: string;
  status: 'SUPPORTED' | 'BLOCKED' | 'UNAVAILABLE' | string;
  requirements?: { os?: string; gpu_vendor?: string; min_vram_mb?: number; min_ram_mb?: number;
    min_disk_gb?: number; total_bytes?: number };
  total_bytes?: number; reuse_bytes?: number; download_bytes?: number;
  blockers: Array<{ code: string; required?: number; actual?: number; detail?: string }>;
  warnings?: Array<{ code: string; detail?: string }>;
  evidence?: { level: string; verified: boolean; detail?: string; measured_at?: string;
    peak_vram_mb?: number; peak_ram_mb?: number; duration_s?: number };
  verified?: boolean;
  vram_advice?: ImageVramAdvice;
};

export type DeploymentRecommendation = {
  recommended: DeploymentOption[];
  blocked: DeploymentOption[];
  options: DeploymentOption[];
  host: { gpu?: string | null; vram_mb?: number | null; ram_mb?: number | null; free_gb?: number | null };
  notes: string[];
};

export const getDeploymentRecommendation = (reuseInstalled = true) =>
  api<DeploymentRecommendation>('/setup/deployment-recommendations',
    json('POST', { reuse_installed: reuseInstalled }));

// ============ 四阶段流水线（AI 编导） ============
/** One review verdict, already reduced to what a person needs to decide. */
export interface SectionQa {
  state: 'INFO' | 'WARNING' | 'LOCAL_REVIEW' | 'HARD_BLOCK' | string;
  level: string | null;
  codes: string[];
  message: string | null;
  artifact_id: string;
  script_sha256: string | null;
}

export interface PipelineVolumeScriptEntry {
  section_id: string;
  scene_key: string | null;
  /** What a person reads: the title, else "第 N 场" - never a bare uuid. */
  scene_label?: string | null;
  title: string | null;
  /** Planning estimate (chars/5); not an H3 duration. */
  estimated_duration_s?: number | null;
  confirmed: boolean;
  qa?: SectionQa | null;
}

export interface PipelineVolumeStoryboard {
  status: string | null;
  updated_at: string | null;
  units: StoryboardUnit[];
}

export interface PipelineEpisodeContract {
  artifact_id: string;
  sha256: string;
  title: string | null;
  sections: string[];
  confirmed: boolean;
  /** False once the outline or a scene script the contract pinned moved on. */
  current: boolean;
  reason: string | null;
}

export interface PipelineHandoffReceipt {
  handoff_id: string;
  package_id: string;
  package_revision: number;
  plan_version: number;
  episodes: number;
  shots: number;
  episode_basis: string | null;
  lineage_sha256: string | null;
  created_at: string | null;
  readiness: {
    startable: boolean;
    ready?: boolean;
    blockers: Array<{ code: string; message?: string }>;
  };
}

export interface PipelineVolume {
  volume_id: string;
  order: number;
  title: string;
  char_count: number | null;
  outline_confirmed: boolean;
  latest_outline: {
    artifact_id: string; sha256: string; questions: string[]; questions_sha256: string | null;
  } | null;
  scripts: PipelineVolumeScriptEntry[];
  scripts_confirmed: number;
  scripts_total: number;
  /** The authoritative per-unit state: a refresh restores it. */
  storyboard: PipelineVolumeStoryboard;
  episode_contracts: PipelineEpisodeContract[];
  handoff: PipelineHandoffReceipt | null;
}

export interface PipelineOverview {
  master: { document_id: string | null; sha256: string | null };
  volume_plan_confirmed: boolean;
  /** The confirmed plan revision the boundary editor changes. */
  volume_plan: {
    artifact_id: string; sha256: string;
    volumes: Array<{ title: string; start_offset: number; end_offset: number }>;
  } | null;
  /**
   * A plan that was generated but not confirmed yet. It lives on the server so
   * a refresh, a project switch or a restart still offers "confirm this plan"
   * instead of silently dropping the step and asking for a second generation.
   */
  pending_volume_plan: {
    artifact_id: string; sha256: string;
    volumes: Array<{ title: string; start_offset: number; end_offset: number }>;
  } | null;
  bible_confirmed: boolean;
  pending_bible: { artifact_id: string; sha256: string } | null;
  /** Why the confirmed blueprint no longer matches the current work. */
  bible_status: { artifact_id: string; sha256: string; blockers: string[] } | null;
  active_tasks: PipelineTaskSummary[];
  pending_scripts: Array<{
    volume_id: string; section_id: string; artifact_id: string; sha256: string;
    scene_key: string | null; scene_label?: string | null;
    title: string | null; text: string;
    qa?: SectionQa | null;
  }>;
  volumes: PipelineVolume[];
}

export const getPipelineOverview = (projectId: string) =>
  api<PipelineOverview>(`/projects/${projectId}/pipeline`);

export const importPipelineSource = (projectId: string, documentId: string, expectedHash: string) =>
  api<{ volume_plan_id: string; sha256: string; volumes: unknown[]; coverage: { complete: boolean } }>(
    `/projects/${projectId}/pipeline/sources`,
    json('POST', { document_id: documentId, expected_document_hash: expectedHash }));

export const confirmVolumePlan = (projectId: string, artifactId: string, sha256: string) =>
  api<{ confirmed: boolean; sha256: string; volume_documents: string[] }>(
    `/projects/${projectId}/pipeline/volume-plans/${artifactId}/confirm`,
    json('POST', { expected_sha256: sha256 }));

export const queueVolumeOutline = (projectId: string, volumeId: string) =>
  api<{ task_id: string }>(
    `/projects/${projectId}/pipeline/volumes/${volumeId}/outline`, json('POST', {}));

export const queueBible = (projectId: string) =>
  api<{ task_id: string }>(`/projects/${projectId}/pipeline/bible`, json('POST', {}));

export const confirmBible = (projectId: string, artifactId: string, sha256: string, scopeVolumeId?: string) =>
  api<{ confirmed: boolean; sha256: string }>(
    `/projects/${projectId}/pipeline/bibles/${artifactId}/confirm`,
    json('POST', scopeVolumeId ? { expected_sha256: sha256, scope_volume_id: scopeVolumeId }
      : { expected_sha256: sha256 }));

export const queueVolumeScripts = (projectId: string, volumeId: string) =>
  api<{ queued: number; task_ids: string[] }>(
    `/projects/${projectId}/pipeline/volumes/${volumeId}/scripts`, json('POST', {}));

export const confirmSceneScript = (projectId: string, artifactId: string, sha256: string) =>
  api<{ confirmed: boolean; sha256: string }>(
    `/projects/${projectId}/pipeline/scene-scripts/${artifactId}/confirm`,
    json('POST', { expected_sha256: sha256 }));

export const editSceneScript = (projectId: string, artifactId: string, text: string, note = '') =>
  api<{ artifact_id: string; sha256: string; confirmed: boolean }>(
    `/projects/${projectId}/pipeline/scene-scripts/${artifactId}/edit`,
    json('POST', { text, note }));

export interface StoryboardUnitRejection {
  code?: string;
  rejection_reason_code?: string;
  role?: string;
  external_outcome?: string;
  task_id?: string;
  state_version?: number;
}

export interface StoryboardUnit {
  unit_id: string;
  section_id: string;
  order: number | null;
  status: string | null;
  camera_artifact_id: string | null;
  continuity_artifact_id: string | null;
  arbitration_artifact_id: string | null;
  applied: boolean;
  /** The shots this scene really produced, once applied. */
  shot_ids?: string[];
  /** The chunk ordinal of a scene that had to be split. */
  chunk_index?: number;
  chunk_count?: number;
  title?: string | null;
  scene_key?: string | null;
  script_sha256?: string | null;
  updated_at?: string | null;
  /** What actually went wrong in this unit, with its reconciliation handle. */
  rejections?: StoryboardUnitRejection[];
  /** The characters this design names that have no approved master yet. */
  missing_characters?: string[];
  dialogue_coverage?: DialogueCoverage | null;
}

export interface StoryboardDraft {
  status: string;
  /** One bounded crew input per scene, in scene order. */
  units: StoryboardUnit[];
  steps: Record<string, unknown>;
  next?: unknown;
  rejections?: Array<{ role?: string; code?: string; task_id?: string;
                       state_version?: number; external_outcome?: string;
                       rejection_reason_code?: string }>;
}

export const generateStoryboardDraft = (projectId: string, volumeId: string) =>
  api<StoryboardDraft>(
    `/projects/${projectId}/pipeline/volumes/${volumeId}/storyboard-draft`, json('POST', {}));

/** Apply one scene's camera plan: this is what proves the scene->shots mapping. */
export const applyCameraPlan = (
    projectId: string, cameraArtifactId: string, continuityArtifactId: string | null,
    arbitrationArtifactId?: string | null) =>
  api<{ shot_ids: string[];
         material_notices?: Array<{ code: string; message: string;
                                  asset_id?: string; shot_id?: string }> }>(
    `/projects/${projectId}/film-artifacts/${cameraArtifactId}/apply-camera`,
    json('POST', { continuity_artifact_id: continuityArtifactId,
                   arbitration_artifact_id: arbitrationArtifactId ?? undefined }));

/**
 * Record that a refused crew call was provably never sent.  Only this lets the
 * same request be attempted again; the ledger, not the button, decides.
 */
export const reconcileFilmTask = (projectId: string, taskId: string, expectedStateVersion: number) =>
  api<{ outcome: string; resubmittable: boolean; state_version: number; note?: string }>(
    `/projects/${projectId}/film-runs/${taskId}/reconcile`,
    json('POST', { expected_state_version: expectedStateVersion }));

/**
 * Ask one unknown crew call again.  The old request may still own an answer
 * upstream, so this only happens because the person decided to.
 */
export const resendUnknownFilmTask = (projectId: string, taskId: string, expectedStateVersion: number) =>
  api<{ outcome: string; resubmittable: boolean; state_version: number; note?: string }>(
    `/projects/${projectId}/film-runs/${taskId}/resend-unknown`,
    json('POST', { expected_state_version: expectedStateVersion }));

export const confirmVolumeOutline = (
    projectId: string, volumeId: string, outlineArtifactId: string, sha256: string,
    questionsSha256: string | null) =>
  api<{ approved: boolean; invalidated_section_ids: string[] }>(
    `/projects/${projectId}/pipeline/volumes/${volumeId}/outline-confirm`,
    json('POST', { outline_artifact_id: outlineArtifactId, expected_sha256: sha256,
                   acknowledge_questions_sha256: questionsSha256 }));

export interface WorkflowProfileLite { id: string; name: string; mode: string }

export const requestVolumeHandoff = (
    projectId: string, volumeId: string, workflowProfileId: string,
    options: { acknowledgeSceneCoverage?: boolean } = {}) =>
  api<{ handoff_id: string; plan_version: number; package_revision: number;
        package_id: string; reused: boolean; episode_basis?: string;
        readiness: { ready: boolean; startable: boolean;
        blockers: Array<{ code: string; message?: string }> };
        episodes: number; shots: number }>(
    `/projects/${projectId}/pipeline/volumes/${volumeId}/handoff`,
    json('POST', { workflow_profile_id: workflowProfileId,
                   acknowledge_scene_coverage: options.acknowledgeSceneCoverage ?? false }));

/** The authoritative state of one volume: draft, units, failures, receipt. */
export const getVolumePipelineState = (projectId: string, volumeId: string) =>
  api<PipelineVolume & { storyboard: PipelineVolumeStoryboard;
                         episode_contracts: PipelineEpisodeContract[];
                         handoff: PipelineHandoffReceipt | null }>(
    `/projects/${projectId}/pipeline/volumes/${volumeId}`);

/** The delivery receipt of one volume, with the exact package id. */
export const getVolumeHandoffReceipt = (projectId: string, volumeId: string) =>
  api<PipelineHandoffReceipt>(`/projects/${projectId}/pipeline/volumes/${volumeId}/handoff`);

/** Redo only the scenes the person named; the other scenes keep their work. */
export const generateStoryboardDraftFor = (
    projectId: string, volumeId: string, sectionIds: string[]) =>
  api<StoryboardDraft>(
    `/projects/${projectId}/pipeline/volumes/${volumeId}/storyboard-draft`,
    json('POST', { section_ids: sectionIds }));

/**
 * Reconcile one four-stage task.  The server decides whether it may continue:
 * only a proven "not sent" may be resumed, an unknown outcome stays unknown.
 */
export const reconcilePipelineTask = (
    projectId: string, taskId: string, expectedStateVersion: number) =>
  api<{ outcome: string; resubmittable: boolean; state_version: number; note?: string }>(
    `/projects/${projectId}/pipeline/tasks/${taskId}/reconcile`,
    json('POST', { expected_state_version: expectedStateVersion }));

/** Draft one episode contract from the confirmed scenes of a volume. */
export const buildEpisodeScript = (
    projectId: string, volumeId: string, title: string, sectionIds: string[]) =>
  api<{ artifact_id: string; sha256: string; continuity_issues: unknown[] }>(
    `/projects/${projectId}/pipeline/volumes/${volumeId}/episode-scripts`,
    json('POST', { title, section_ids: sectionIds }));

export const confirmEpisodeScript = (projectId: string, artifactId: string, sha256: string) =>
  api<{ confirmed: boolean; sha256: string; continuity_status?: string }>(
    `/projects/${projectId}/pipeline/episode-scripts/${artifactId}/confirm`,
    json('POST', { expected_sha256: sha256 }));

/** Adjust the volume boundaries: a new plan revision the person confirms. */
export const adjustVolumeBoundaries = (
    projectId: string, planArtifactId: string,
    volumes: Array<{ title: string; start_offset: number; end_offset: number }>) =>
  api<{ volume_plan_id: string; sha256: string; volumes: unknown[] }>(
    `/projects/${projectId}/pipeline/volume-plans/${planArtifactId}/boundaries`,
    json('POST', { volumes }));

/** Open the director package page on one exact package. */
export const openDirectorPackage = (packageId: string) => {
  if (!packageId) return;
  window.location.hash = `#d/package?package=${encodeURIComponent(packageId)}`;
};

export interface PipelineTaskSummary {
  task_id: string;
  role: string;
  state_version: number;
  status: string;
  stage: string;
  stage_label: string;
  progress_done: number;
  progress_total: number;
  error_code: string | null;
  attempt: number;
  external_outcome: string | null;
  blocked_reason: string | null;
  /** The operations the server allows: never inferred from an error string. */
  available_actions: Array<'resume' | 'reconcile' | 'new_attempt'>;
  /** The server's own reconciliation conclusion, when one was reached. */
  reconciliation?: { outcome?: string; resubmittable?: boolean; checked_at?: string } | null;
  superseded_by_task_id?: string | null;
  updated_at: string | null;
  consent_document_id: string | null;
  consent_document_sha256: string | null;
  consent_role: string;
  /** The one sub-scene whose unknown outcome stopped a whole volume, if any. */
  blocked_scene?: {
    task_id: string; scene_key?: string | null; status?: string | null;
    error_code?: string | null; external_outcome?: string | null;
  } | null;
}

export const resumePipelineTask = (projectId: string, taskId: string, expectedStateVersion: number) =>
  api<{ task_id: string; status: string }>(
    `/projects/${projectId}/pipeline/tasks/${taskId}/resume`,
    json('POST', { expected_state_version: expectedStateVersion }));

/**
 * Authorise one more model call for a scene whose send outcome is unknown.
 *
 * Retiring that scene is a person's decision: the provider may already have
 * answered. The old row keeps its UNKNOWN as history and the volume re-runs.
 */
export const authorizeBlockedScene = (
  projectId: string, taskId: string, sceneTaskId: string, expectedStateVersion: number,
) => api<{ task_id: string; scene_task_id: string; status: string }>(
  `/projects/${projectId}/pipeline/tasks/${taskId}/scenes/${sceneTaskId}/new-attempt`,
  json('POST', { expected_state_version: expectedStateVersion }));

/**
 * Authorise a physically separate retry after an unknown send outcome.  The
 * first attempt keeps its UNKNOWN result as history; this accepts a second
 * provider call.
 */
export const startPipelineNewAttempt = (
    projectId: string, taskId: string, expectedStateVersion: number) =>
  api<{ task_id: string; attempt: number; status: string; supersedes: string }>(
    `/projects/${projectId}/pipeline/tasks/${taskId}/new-attempt`,
    json('POST', { expected_state_version: expectedStateVersion }));

export interface TextConsentScope {
  document_id: string;
  document_sha256: string;
  scope_hash: string;
  transmission: string;
  roles: Array<{ role: string; configured: boolean; provider?: string;
                 base_url?: string; model?: string; allowed: boolean }>;
}

export const getTextConsentScope = (projectId: string, documentId: string) =>
  api<TextConsentScope>(`/projects/${projectId}/material-preparation/text-consent/${documentId}`);

export const grantTextConsent = (
    projectId: string, documentId: string, documentSha256: string, scopeHash: string, granted: boolean) =>
  api<{ granted: boolean }>(
    `/projects/${projectId}/material-preparation/text-consent`,
    json('POST', { document_id: documentId, expected_document_hash: documentSha256,
                   expected_scope_hash: scopeHash, granted }));

// ============ 统一运行调度控制面（Runtime Orchestrator） ============

/** 运行配置核对结果：监听中的渲染器是否仍在跑本机登记的那套工作流。 */
export type RuntimeWorkflowHealth = 'NOT_RUNNING' | 'VERIFIED' | 'MISMATCH' | 'UNVERIFIED' | 'NOT_BOUND';

/** 本地制作引擎统一快照：唯一状态源，页面不得自行拼接多个「真相」。 */
export type RuntimeSnapshot = {
  schema_version: number;
  orchestrator_enabled: boolean;
  installation_id: string;
  state: 'NOT_BOUND' | 'STOPPED' | 'STARTING' | 'READY_IDLE' | 'BUSY' | 'DEGRADED'
    | 'RECONCILING' | 'BLOCKED_UNVERIFIED' | 'EXTERNAL_CONFLICT' | string;
  health: { worker?: string; comfy_http?: string; api?: string; workflow?: RuntimeWorkflowHealth | string };
  ownership: { managed: boolean; verified: boolean; port?: number | null; pid?: number | null };
  diagnostics?: { transport: string; ownership: string; capability: string;
    missing_nodes: string[]; production_ready: boolean; reason_code?: string | null };
  current: {
    owner_kind?: string | null;
    task?: string | null;
    operation_id?: string | null;
    /** 正在进行中的控制操作（如 ensure/stop/reconcile）；只读动作 probe 不占用。 */
    operation_action?: string | null;
    operation_status?: 'PENDING' | 'RUNNING' | null;
  };
  resource: { active_leases: number; waiting_leases: number; reconcile_leases: number };
  recovery: {
    required: boolean;
    reason_code: string | null;
    safe_action: 'ensure' | 'stop' | 'probe' | 'reconcile' | null;
    advice: string | null;
  };
  last_observed_at: string | null;
  /** 终态控制操作的累计计数；提交控制请求时作为 CAS 版本回传。 */
  state_version: number;
};

export type ControlOperation = {
  operation_id: string;
  action: string;
  installation_id: string;
  status: 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED' | 'REFUSED' | string;
  state_version: number;
  failure_code: string | null;
  /** 具体动作的结果；`outcome` 是后端给出的唯一结论（如 RECONCILED/NEEDS_REVIEW）。 */
  result: Record<string, unknown>;
};

export const fetchRuntimeStatus = () => api<RuntimeSnapshot>('/runtime-orchestrator/status');
export const fetchRuntimeOperation = (id: string) =>
  api<ControlOperation>(`/runtime-orchestrator/operations/${encodeURIComponent(id)}`);

/** 提交一次控制意图。
 *
 *  `expectedStateVersion` 取自最近一次快照的 `state_version`：后端以此为
 *  compare-and-set，页面看到的世界已经过期时宁可拒绝，也不按旧世界去
 *  启动/停止本机引擎。省略它只保留给旧调用方，状态条永远会传。 */
export const submitRuntimeControl = (action: 'ensure' | 'stop' | 'probe' | 'reconcile',
                                     installationId: string,
                                     expectedStateVersion?: number | null) =>
  api<ControlOperation>(`/runtime-orchestrator/${action}`,
    json('POST', {
      installation_id: installationId,
      idempotency_key: typeof expectedStateVersion === 'number'
        ? `web-${action}-${installationId}-${expectedStateVersion}`
        : `${action}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`,
      reason: 'web-engine-status',
      ...(typeof expectedStateVersion === 'number'
        ? { expected_state_version: expectedStateVersion } : {}),
    }));

export const isStaleRuntimeState = (exc: unknown): boolean =>
  exc instanceof ApiError && exc.status === 409 && exc.code === 'RUNTIME_STATE_VERSION_STALE';

/* ======================= 导演模式收束（①–④ streamline） ======================= */

/** ① 可编辑大纲：Markdown 正文 + 提示性疑问 + 一次确认。 */
export type OutlineVersion = {
  artifact_id: string; sha256: string; created_at: string;
  approved: boolean; stale: boolean; user_edited: boolean;
  revision_of?: string | null; confirmed: boolean;
};
export type DirectorOutline = {
  artifact_id: string | null;
  sha256?: string;
  markdown: string;
  questions: string[];
  user_edited?: boolean;
  approved?: boolean;
  stale?: boolean;
  confirmed: boolean;
  confirmed_artifact_id?: string | null;
  payload?: Record<string, unknown>;
  versions?: OutlineVersion[];
};

export const fetchDirectorOutline = (projectId: string, artifactId?: string) =>
  api<DirectorOutline>(`/projects/${projectId}/director/outline${artifactId ? `?artifact_id=${artifactId}` : ''}`);

export const reviseDirectorOutline = (projectId: string, markdown: string, expectedSha256: string) =>
  api<{ artifact_id: string; sha256: string; markdown: string; questions: string[] }>(
    `/projects/${projectId}/director/outline/revision`,
    json('POST', { markdown, expected_sha256: expectedSha256 }));

export const confirmDirectorOutline = (projectId: string, artifactId: string, expectedSha256: string) =>
  api<Record<string, unknown>>(`/projects/${projectId}/director/outline/confirm`,
    json('POST', { artifact_id: artifactId, expected_sha256: expectedSha256 }));

/** ② 分镜书：四项设置 → 预览 → 一次确认（分集计划 + 风格冻结成对提交）。 */
export type StoryboardBookSection = {
  production_section_id: string;
  order: number | null;
  title: string;
  estimated_seconds: number;
  beats: Array<{ id?: string; description?: string; characters?: string[] }>;
  dialogue: Array<{ speaker: string | null; text: string | null }>;
  source: string;
};

export type StoryboardBookEpisode = {
  episode_id: string;
  order: number;
  title: string;
  planned_seconds: number;
  deviation_seconds: number;
  boundary_note: string | null;
  section_count: number;
  sections: StoryboardBookSection[];
};

export type StoryboardBook = {
  plan_version: number;
  plan_sha256: string;
  status?: string;
  preview: {
    mode: string;
    target_seconds: number;
    tolerance_seconds: number;
    max_shot_seconds?: number | null;
    episode_count: number;
    total_planned_seconds: number;
    confirmation_deviations?: Array<{
      episode_id: string; actual_seconds: number; target_seconds: number;
      tolerance_seconds: number; window_low_s: number; window_high_s: number;
    }>;
    episodes: StoryboardBookEpisode[];
    covered_scope?: {
      covered_section_count: number;
      total_section_count: number;
      from_order: number | null;
      to_order: number | null;
      from_title: string;
      to_title: string;
      covered_seconds: number;
      total_outline_seconds: number;
      coverage_percent: number;
      note: string;
    } | null;
    out_of_scope?: {
      count: number;
      from_order: number | null;
      to_order: number | null;
      from_title?: string | null;
      to_title?: string | null;
      remaining_seconds?: number;
      estimated_remaining_episodes?: number;
      estimated_total_episodes?: number;
      note: string;
    } | null;
    scope_warning?: string | null;
  };
};

export const fetchLatestStoryboardBook = (projectId: string) =>
  api<StoryboardBook | null>(`/projects/${projectId}/director/storyboard-book`);

export const generateStoryboardBook = (projectId: string, body: {
  episode_count: number; target_seconds: number; tolerance_seconds: number; max_shot_seconds?: number;
}) => api<StoryboardBook>(`/projects/${projectId}/director/storyboard-book`, json('POST', body));

export const confirmStoryboardBook = (projectId: string, body: {
  plan_version: number; expected_sha256: string;
  style: {
    profile_id: string;
    strength?: 'subtle' | 'balanced' | 'strong';
    film_type?: string;
    dialogue_ratio_percent?: number;
    narration_level?: 'none' | 'low' | 'high';
    max_shot_seconds?: number | null;
    dimensions?: Partial<Record<
      'photography_language' | 'shot_blocking' | 'color_palette' | 'lighting_tone'
      | 'lens_texture' | 'editing_rhythm' | 'sound_performance',
      string
    >>;
  } | null;
  acknowledge_deviation?: boolean;
}) => api<{ plan_version: number; style: { style_version_id: string } | null }>(
  `/projects/${projectId}/director/storyboard-book/confirm`, json('POST', body));

/** 让旧镜头执行当前冻结风格：既有唯一执行者（freeze/shots/style），
 *  导演包预检报 SHOT_STYLE_MISMATCH 时就地恢复，不另起链路。 */
export const applyCurrentStyleToShots = (projectId: string, reason = '') =>
  api<{ style_version_id: string; revised_shot_ids: string[] }>(
    `/projects/${projectId}/freeze/shots/style`, json('POST', { reason }));

/** ③ 按集镜头表与一次落镜。 */
export type EpisodeShotRow = {
  shot_id: string;
  position: number;
  name: string;
  revision: number;
  section_id: string | null;
  story_beat: string;
  characters: string[];
  dialogue: Array<{ speaker_id: string; text: string; start_s: number; end_s: number }>;
  duration_target_s: number;
  editorial_seconds: number;
  pre_roll_s?: number;
  h3_segment_count: number;
  h3_generation_seconds: number;
  internal_cuts: Array<{ start_s: number }>;
  continuity_mode: 'cut' | 'last_frame' | string;
  continuity_boundary_kind?: 'continuous' | 'internal_cut' | 'independent' | 'same_scene_cut' | string;
  continuity_note?: string;
  previous_shot_id: string | null;
  /** 分组事实由服务端从整集边界派生；这里只读，不在前端另算。 */
  continuity_group?: ContinuityGroupProjection | null;
  /** 每张绑定图在本镜的开场用途；图位与冲突由服务端按实际图序解析。 */
  opening_placements?: Record<string, 'reference' | 'guide_frame_0' | string>;
  opening_guide_slot?: number | null;
  opening_guide_blockers?: StoryboardOpeningGuideBlocker[];
  /** 本镜真实绑定的图片（按实际图位）：表格里每张图的开场用途从这里读、也写回同一处。 */
  bound_pictures?: StoryboardBoundPicture[];
  opening_workshop_facts?: string[];
  blocking_anchor?: string;
  anchor_shot_id?: string;
  carry_prev_tail?: boolean;
  required_asset_ids: string[];
  requested_assets?: Array<{ family: string; name: string; description?: string }>;
  prompt?: { status: 'compiled' | 'frozen' | 'inactive' | string; reason?: string | null;
    revision: number | null; mode: string | null; chars: number | null; frozen_at: string | null };
  subtitle?: { status: string; revision: number; line_count: number };
};

export type EpisodeStoryboardState = {
  task_id: string | null;
  status: string | null;
  state_version?: number;
  error_code?: string | null;
  cursor?: number;
  total_units?: number;
  /** The document this run reads; a consent block's scope is per document. */
  document_id?: string | null;
  stale_for_basis?: boolean;
  basis_changed_reason?: string | null;
  episodes: Array<{
    episode_id: string;
    order?: number;
    units: Array<{ index: number; production_section_id: string; state: string;
                   shot_count: number; material_notices: Array<{ code: string; entity?: string }>;
                   section_order?: number; section_title?: string }>;
    shot_ids: string[];
    status: 'PENDING' | 'IN_PROGRESS' | 'APPLIED' | 'BLOCKED' | string;
    sections?: Array<{ production_section_id: string; section_order?: number;
                       section_title?: string; shot_count: number; state: string;
                       unit_count: number; applied_count: number }>;
    landed_shot_count?: number;
    pending_section_count?: number;
    blocker?: {
      unit_index?: number; status: string; failed_role: string | null; failed_task_id: string | null;
      summary?: string; uncertain?: boolean;
      reconcile_task_id?: string | null; reconcile_state_version?: number;
      rejections: Array<{ role: string; code: string; rejection_reason_code?: string;
                          external_outcome?: string; task_id?: string | null; state_version?: number;
                          provider_finish_reason?: string | null; provider_text_chars?: number | null;
                          network_timeout_s?: number | null; phase?: string | null;
                          blocking_task?: { task_id: string; status: string;
                                            external_outcome?: string | null; phase?: string | null } }>;
    } | null;
  }>;
};

export const fetchDirectorStoryboardState = (projectId: string) =>
  api<EpisodeStoryboardState>(`/projects/${projectId}/director/storyboard/state`);

export const queueDirectorStoryboard = (projectId: string) =>
  api<{ task_id: string; status: string; replayed: boolean }>(
    `/projects/${projectId}/director/storyboard/generate`, json('POST', {}));

export const fetchEpisodeShots = (projectId: string, episodeId: string) =>
  api<{ episode_id: string; shots: EpisodeShotRow[]; total_editorial_seconds: number; shot_count: number;
        target_seconds?: number | null; tolerance_seconds?: number | null;
        duration_verdict?: { code: string; actual_seconds: number; target_seconds: number;
                             tolerance_seconds: number; window_low_s: number; window_high_s: number;
                             deviation_seconds: number } | null;
        confirmed_seconds?: number | null;
        confirmed_shot_ids?: string[]; confirmed_version?: number | null; confirmation_stale?: boolean;
        /** 分镜边界的乐观并发令牌：批量预览与应用必须带回同一个值。 */
        boundary_revision?: string | null }>(
    `/projects/${projectId}/director/storyboard/episodes/${encodeURIComponent(episodeId)}/shots`);

/** 一集确认的是它全部落下的镜头；时长偏差由 acknowledgeDurationDeviation 显式接受，不裁掉结尾。 */
export const confirmEpisodeShots = (projectId: string, episodeId: string,
  acknowledgeDurationDeviation = false) =>
  api<{ plan_version: number; episode_id: string; shot_ids: string[] }>(
    `/projects/${projectId}/director/storyboard/episodes/${encodeURIComponent(episodeId)}/confirm`,
    json('POST', { acknowledge_duration_deviation: acknowledgeDurationDeviation }));

export const retryEpisodeStoryboard = (projectId: string, episodeId: string, expectedStateVersion: number) =>
  api<{ task_id: string; status: string; episode_id: string }>(
    `/projects/${projectId}/director/storyboard/episodes/${encodeURIComponent(episodeId)}/retry`,
    json('POST', { expected_state_version: expectedStateVersion }));

export const editEpisodeShotRow = (projectId: string, shotId: string, body: {
  expected_revision: number;
  duration_target_s?: number;
  continuity_mode?: 'cut' | 'last_frame' | 'same_scene_cut';
  continuity_boundary_kind?: 'continuous' | 'internal_cut' | 'independent';
  pre_roll_s?: number;
  continuity_note?: string;
  anchor_shot_id?: string;
  carry_prev_tail?: boolean;
  opening_placements?: Record<string, 'reference' | 'guide_frame_0' | null>;
}) => api<{ shot_id: string; revision: number; changed: boolean; invalidated_job_ids?: string[];
              opening_guide_slot?: number | null; opening_guide_blockers?: StoryboardOpeningGuideBlocker[] }>(
  `/projects/${projectId}/director/storyboard/shots/${shotId}`, json('PATCH', body));

/* ------------------------------------------------------------------------- *
 * ③ 分组接续：组号由服务端从整集边界派生；建议 → 预览 → 应用走同一套转换。
 * ------------------------------------------------------------------------- */

export type ContinuityGroupProjection = {
  shot_key: string;
  shot_code: string;
  group_no: number;
  group_index: number;
  chain_length: number;
  is_group_start: boolean;
  reads_tail: boolean;
  saves_tail: boolean;
  clean_independent: boolean;
  source_kind: string;
  source_summary: string;
  input_summary: string;
  locked?: boolean;
};

export type StoryboardOpeningGuideBlocker = {
  code: string;
  message: string;
  options?: string[];
  slots?: number[];
};

export type StoryboardBoundPicture = {
  asset_id: string; scene_view_sha256?: string | null;
  reference_family?: string | null; library_version_id?: string | null;
  sha256?: string; width?: number | null; height?: number | null;
  /** 1 基真实图位（主体图与图片一起按清单顺序计），与渲染器上传顺序一致。 */
  slot: number;
  label: string;
  filename: string;
  role?: string | null;
  frame_role?: string | null;
  opening_placement: 'reference' | 'guide_frame_0' | string;
};

export type StoryboardBoundary = 'unchanged' | 'independent' | 'continue' | 'internal_cut' | 'same_scene_cut';

export type StoryboardBoundaryChangeItem = {
  shot_id: string;
  boundary: StoryboardBoundary;
  pre_roll_s?: number | null;
  anchor_shot_id?: string | null;
  carry_prev_tail?: boolean | null;
  reason?: string;
  opening?: { asset_id: string; placement: 'reference' | 'guide_frame_0' | 'remove' } | null;
};

export type StoryboardBoundaryConflict = {
  shot_id?: string | null;
  position?: number | null;
  code: string;
  message: string;
  options?: string[];
  slots?: number[];
  status_code?: number;
};

export type StoryboardBoundaryRowView = {
  continuity_mode: string;
  boundary_kind: string | null;
  pre_roll_s: number | null;
  previous_shot_id: string | null;
  duration_target_s: number;
  editorial_seconds: number;
  opening_placements: Record<string, string>;
  opening_guide_slot: number | null;
  opening_guide_blockers: StoryboardOpeningGuideBlocker[];
  group_no: number | null;
  chain_length: number | null;
  reads_tail: boolean | null;
  saves_tail: boolean | null;
  input_summary: string | null;
  source_kind: string | null;
};

export type StoryboardBoundaryItem = {
  shot_id: string;
  position: number;
  name: string;
  boundary: StoryboardBoundary;
  reason: string;
  changed: boolean;
  revision: number;
  invalidated_job_ids: string[];
  before: StoryboardBoundaryRowView;
  after?: StoryboardBoundaryRowView;
  prompt_frozen_before: boolean;
  prompt_status_after?: string | null;
  needs_refreeze?: boolean;
};

export type StoryboardBoundaryResult = {
  ok: boolean;
  episode_id: string;
  base_revision: string | null;
  current_base_revision: string | null;
  base_revision_stale?: boolean;
  applied?: boolean;
  already_applied?: boolean;
  idempotent_replay?: boolean;
  applied_count: number;
  unchanged_count: number;
  needs_refreeze: boolean;
  invalidated_job_ids: string[];
  conflicts: StoryboardBoundaryConflict[];
  items: StoryboardBoundaryItem[];
  groups_after?: Array<{ shot_id: string; position: number } & ContinuityGroupProjection>;
};

export type StoryboardBoundaryProposal = {
  shot_id: string;
  position: number;
  name: string;
  current_mode: string;
  current_boundary_kind: string;
  boundary: StoryboardBoundary;
  reason: string;
};

export type StoryboardBoundarySuggestion = {
  episode_id: string;
  base_revision: string | null;
  group_size: number;
  proposals: StoryboardBoundaryProposal[];
  groups_preview?: Array<{ shot_id: string; position: number } & ContinuityGroupProjection>;
};

const storyboardBoundaryBase = (projectId: string, episodeId: string) =>
  `/projects/${projectId}/director/storyboard/episodes/${encodeURIComponent(episodeId)}/boundaries`;

/** 纯读的分组意向；不写任何状态。 */
export const suggestStoryboardBoundaries = (projectId: string, episodeId: string, groupSize: number) =>
  api<StoryboardBoundarySuggestion>(`${storyboardBoundaryBase(projectId, episodeId)}/suggest`,
    json('POST', { group_size: groupSize }));

export const previewStoryboardBoundaries = (projectId: string, episodeId: string,
  body: { base_revision?: string | null; changes: StoryboardBoundaryChangeItem[] }) =>
  api<StoryboardBoundaryResult>(`${storyboardBoundaryBase(projectId, episodeId)}/preview`, json('POST', body));

export const applyStoryboardBoundaries = (projectId: string, episodeId: string,
  body: { base_revision?: string | null; changes: StoryboardBoundaryChangeItem[];
          idempotency_key?: string | null }) =>
  api<StoryboardBoundaryResult>(`${storyboardBoundaryBase(projectId, episodeId)}/apply`, json('POST', body));

/** ④ 按镜头素材清单：匹配主素材 + 用户决策 + 送素材中心。 */
export type ShotMaterialRequirement = {
  requirement_id: string;
  family: 'character' | string;
  entity_id: string | null;
  name: string | null;
  description: string;
  critical: boolean;
  optional: boolean;
  /** 镜头已按 id 承诺的引用：这类需求是硬性的，不是建议。 */
  cited_by_shot?: boolean;
  user_specified?: boolean;
  manual_prompt?: { sha256: string | null; chars: number; frozen_at: string | null } | null;
  /** 同一角色在本范围的造型/别名变体，只作展示，不另建主素材。 */
  variants?: string[];
  used_shot_ids: string[];
  used_shot_count: number;
  used_episodes: string[];
  matched_master: { asset_id: string; sha256: string | null; entity_id?: string } | null;
  status: 'matched' | 'missing' | string;
  strategy?: string | null;
};

export type DerivedShotMaterials = {
  plan_revision_id: string;
  replayed: boolean;
  expected_snapshot: string;
  requirements: ShotMaterialRequirement[];
  shot_count: number;
  capacity?: DirectorMaterialsView['capacity'];
  profile?: DirectorMaterialsView['profile'];
  catalog_present?: boolean;
};

export const deriveShotMaterials = (projectId: string, episodeIds: string[] | null) =>
  api<DerivedShotMaterials>(`/projects/${projectId}/director/materials/derive`,
    json('POST', { episode_ids: episodeIds }));

/** ③ 后台分镜任务的暂停/继续（复用故事任务控制入口，带状态版本 fencing）。 */
export const controlDirectorStoryboardTask = (projectId: string, taskId: string,
  action: 'pause' | 'resume' | 'cancel', expectedStateVersion: number) =>
  api<Record<string, unknown>>(`/projects/${projectId}/story-preparation/tasks/${taskId}/${action}`,
    json('POST', { expected_state_version: expectedStateVersion }));

/* ------------------------------------------------------------------------- *
 * ③ 每镜人工内容：H3 提示词、用户指定素材、外挂字幕
 * ------------------------------------------------------------------------- */

export type SpecWarning = { code: string; severity: string; message: string; field?: string };

export type ShotPromptFrozen = {
  id: string; revision: number; shot_revision: number; mode: string;
  prompt: string; sections: Record<string, string>; prompt_sha256: string;
  spec_report: SpecWarning[]; frozen_at: string | null;
};

export type ShotModeResolution = {
  mode: 'Ref2VA' | 'I2VA' | 'FL2VA' | string;
  source: 'explicit' | 'auto' | string;
  reason_code: string;
  reason: string;
  ignores_audio_references?: boolean;
  ignores_subject_references?: boolean;
  warning?: string | null;
  first_frame_asset_id?: string | null;
  last_frame_asset_id?: string | null;
  uses_continuity_first_frame?: boolean;
  uses_continuity_last_frame?: boolean;
  blocked_code?: string | null;
  blocked_message?: string | null;
};

export type ShotNextFirstFrameSource = {
  has_next_shot: boolean;
  available: boolean;
  shot_id?: string | null;
  shot_code?: string | null;
  job_id?: string | null;
  reason_code?: string | null;
  message?: string | null;
};

export type ShotPromptView = {
  motion_lora_preset?: string;
  motion_lora_resolution?: MotionLoraResolution | null;
  shot_id: string;
  shot_revision: number;
  duration_target_s: number;
  characters: string[];
  dialogue: Array<{ speaker_id: string; text: string; start_s: number; end_s: number }>;
  has_bindings: boolean;
  mode: string | null;
  generation_mode_override?: 'auto' | 'Ref2VA' | 'I2VA' | 'L2VA' | 'FL2VA' | string;
  tail_continuity_mode?: 'auto' | 'next_first_frame' | 'off' | string;
  next_first_frame_source?: ShotNextFirstFrameSource | null;
  mode_resolution?: ShotModeResolution | null;
  strategy_projection?: ShotStrategyProjection | null;
  prompt: string;
  sections: Record<string, string>;
  prompt_sha256: string | null;
  labels: Record<string, string>;
  warnings: string[];
  compiler_version: string | null;
  source?: 'compiler' | 'manual' | string;
  manual_status?: string | null;
  blocked?: { code?: string; message?: string; mode_resolution?: ShotModeResolution | null };
  frozen: ShotPromptFrozen | null;
  inspection?: ShotInspection | null;
};

export const fetchShotPrompt = (projectId: string, shotId: string, compiler = false) =>
  api<ShotPromptView>(
    `/projects/${projectId}/director/storyboard/shots/${shotId}/prompt${compiler ? '?compiler=1' : ''}`);

export const updateShotGenerationMode = (
  projectId: string,
  shotId: string,
  generation_mode_override?: 'auto' | 'Ref2VA' | 'I2VA' | 'L2VA' | 'FL2VA',
  tail_continuity_mode?: 'auto' | 'next_first_frame' | 'off',
  motion_lora_preset?: string,
) => {
  const payload: Record<string, string> = {};
  if (generation_mode_override !== undefined) payload.generation_mode_override = generation_mode_override;
  if (tail_continuity_mode !== undefined) payload.tail_continuity_mode = tail_continuity_mode;
  if (motion_lora_preset !== undefined) payload.motion_lora_preset = motion_lora_preset;
  return api<ShotPromptView>(
    `/projects/${projectId}/director/storyboard/shots/${shotId}/generation-mode`,
    json('PUT', payload),
  );
};

export const saveShotPrompt = (projectId: string, shotId: string, body: {
  prompt: string; mode: string; freeze: boolean; expected_revision?: number;
}) => api<{ shot_id: string; revision: number; shot_revision: number; status: string;
  prompt_sha256: string; sections: Record<string, string>; warnings: SpecWarning[] }>(
  `/projects/${projectId}/director/storyboard/shots/${shotId}/prompt`, json('POST', body));

export const unfreezeShotPrompt = (projectId: string, shotId: string) =>
  api<{ shot_id: string; unfrozen: boolean }>(
    `/projects/${projectId}/director/storyboard/shots/${shotId}/prompt/unfreeze`, json('POST', {}));

export type RequestedAssetInput = {
  family: 'character' | 'scene' | 'prop';
  name: string;
  description?: string;
  carrier?: 'object' | 'paper' | 'screen' | null;
};

export const addShotRequestedAsset = (projectId: string, shotId: string, body: RequestedAssetInput) =>
  api<{ shot_id: string; shot_revision: number; task_id: string; task_status: string;
    task_created: boolean; requested_assets: RequestedAssetInput[] }>(
  `/projects/${projectId}/director/storyboard/shots/${shotId}/requested-assets`, json('POST', body));

export type ShotSubtitleLine = { start_s: number; end_s: number; text: string };

export type EpisodeSubtitleRow = {
  shot_id: string; position: number; name: string; duration_target_s: number;
  lines: ShotSubtitleLine[]; revision: number; status: string;
  sha256: string | null; frozen_at: string | null;
};

export type EpisodeSubtitlesView = {
  episode_id: string; shots: EpisodeSubtitleRow[];
  configured_count: number; frozen_count: number;
};

export const fetchEpisodeSubtitles = (projectId: string, episodeId: string) =>
  api<EpisodeSubtitlesView>(
    `/projects/${projectId}/director/storyboard/episodes/${encodeURIComponent(episodeId)}/subtitles`);

export const saveShotSubtitle = (projectId: string, shotId: string,
  body: { lines: ShotSubtitleLine[]; freeze: boolean }) =>
  api<{ shot_id: string; episode_id: string; revision: number; status: string;
    lines: ShotSubtitleLine[]; sha256: string; frozen_at: string | null }>(
  `/projects/${projectId}/director/storyboard/shots/${shotId}/subtitles`, json('PUT', body));

export const listSubtitleTracks = (projectId: string) =>
  api<SubtitleTrack[]>(`/projects/${projectId}/subtitles`);

export const getSubtitleStyle = (projectId: string) =>
  api<{ font_size: number }>(`/projects/${projectId}/subtitle-style`);

export const putSubtitleStyle = (projectId: string, fontSize: number) =>
  api<{ font_size: number }>(`/projects/${projectId}/subtitle-style`, json('PUT', { font_size: fontSize }));

export const approveSubtitleRevision = (projectId: string, revision: number) =>
  api<SubtitleTrack>(`/projects/${projectId}/subtitles/${revision}/approve`, json('POST', {}));

export const compileEpisodeSubtitles = (projectId: string, episodeId: string) =>
  api<{ revision: number; episode_id: string; status: string; cue_count: number;
    basis: 'planned' | 'actual'; warnings: string[]; sha256: string;
    manual_shots: number; dialogue_shots: number }>(
  `/projects/${projectId}/director/storyboard/episodes/${encodeURIComponent(episodeId)}/subtitles/compile`,
  json('POST', {}));

/* ------------------------------------------------------------------------- *
 * ④ 素材提示词人工修订（Qwen-Image-2.1 规范为软检查）
 * ------------------------------------------------------------------------- */

export type MaterialReparserMeta = {
  version: string;
  subject_mode: 'single' | 'group';
  gender_and_age_lock?: string;
  era_and_costume_lock?: string;
  prop_structure_lock?: string;
  evidence_citations?: Array<{ id: string; label: string; excerpt?: string }>;
  is_mock?: boolean;
};

export type MaterialPromptCompileResult = {
  items: Array<{
    requirement_id: string;
    status: 'compiled' | 'reused' | 'manual_locked' | 'failed';
    code?: string;
    task_id?: string;
  }>;
  total: number;
};

export const compileMaterialPrompts = (projectId: string, requirementIds?: string[], forceOverwriteManual = false) =>
  api<MaterialPromptCompileResult>(`/projects/${projectId}/material-preparation/compile-prompts`,
    json('POST', { requirement_ids: requirementIds, force_overwrite_manual: forceOverwriteManual }));

export type MaterialPromptView = {
  requirement_id: string; family: string; entity_id: string | null; description: string;
  prompt: string; negative_prompt: string;
  source: 'frozen' | 'composed' | 'empty';
  editor_prompt?: string; editor_negative_prompt?: string;
  preview_uses_saved_brief?: boolean;
  reparser_meta?: MaterialReparserMeta | null;
  style_loras?: Array<{ lora_id: string; sha256: string }>;
  blocked: string | null;
  frozen: { sha256: string; frozen_at: string; frozen_by: string; chars: number } | null;
  warnings: string[];
  standard: { standard_id: string; standard_version: string; layer_order: string[];
    quality_slogans: string[] };
};

export function fetchMaterialPrompt(projectId: string, requirementId: string, imageStyle?: ImageStyleInput) {
  const path = `/projects/${projectId}/director/materials/requirements/${requirementId}/prompt`;
  if (!imageStyle?.style_loras?.length && !imageStyle?.style_preset) return api<MaterialPromptView>(path);
  const query = new URLSearchParams({ style_loras: JSON.stringify(imageStyle.style_loras ?? []) });
  if (imageStyle.style_preset) query.set('style_preset', imageStyle.style_preset);
  return api<MaterialPromptView>(`${path}?${query}`);
}

export const saveMaterialPrompt = (projectId: string, requirementId: string,
  body: { prompt: string; negative_prompt: string }) =>
  api<{ requirement_id: string; prompt: string; negative_prompt: string;
    frozen: { sha256: string }; warnings: string[] }>(
  `/projects/${projectId}/director/materials/requirements/${requirementId}/prompt`,
  json('PUT', body));

export const unfreezeMaterialPrompt = (projectId: string, requirementId: string) =>
  api<{ requirement_id: string; unfrozen: boolean }>(
    `/projects/${projectId}/director/materials/requirements/${requirementId}/prompt`,
    { method: 'DELETE' });

/* ------------------------------------------------------------------------- *
 * V2 导演总览：一份只读投影，项目与按集两个粒度
 * ------------------------------------------------------------------------- */

export type DirectorEpisodeState =
  | 'WAITING_STORYBOARD' | 'STORYBOARD_RUNNING' | 'STORYBOARD_BLOCKED'
  | 'SHOTS_TO_CONFIRM' | 'MATERIAL_MISSING' | 'READY_TO_PACKAGE'
  | 'READY_TO_SHOOT' | 'SHOOTING' | 'REVIEW_READY' | 'DELIVERED';

export type DirectorNextAction = {
  kind: string;
  label: string;
  episode_id?: string;
};

export type DirectorEpisodeOverview = {
  episode_id: string;
  order: number | null;
  title: string;
  planned_seconds: number;
  state: DirectorEpisodeState | string;
  state_label: string;
  storyboard: {
    section_count: number;
    landed_section_count: number;
    pending_sections: Array<{ section_id: string; missing: Array<{ reason?: string }> }>;
    ledger_task_id: string | null;
    ledger_task_status: string | null;
    state_version: number | null;
    blocker: Record<string, unknown> | null;
  };
  shots: {
    landed_count: number;
    confirmed_count: number;
    confirmed: boolean;
    problems: Array<{ shot_id: string; code: string }>;
  };
  materials: {
    missing_count: number;
    missing: Array<{ code: string; family: string; entity_id: string | null;
                     shot_count: number; shot_ids: string[] }>;
  };
  package: {
    package_id: string; revision: number; startable: boolean;
    blockers: Array<{ code: string; message: string }>;
  } | null;
  production: {
    run_id: string; status: string; shot_count: number; passed_shot_count: number;
    /** 这一集是否在当前查看的这次运行里；不在就用它自己最近那次运行。 */
    in_current_run: boolean;
  } | null;
  delivery: {
    artifact_id: string | null; sha256: string | null; delivered_at: string | null;
    actual_seconds: number | null; status: string;
    post_contract: Record<string, unknown> | null;
    run_id: string | null;
    acceptance?: DeliveryAcceptance | null;
    assembly?: DeliveryOrderProgress | null;
  } | null;
  next_action: DirectorNextAction | null;
};

export type DirectorOverview = {
  project_id: string;
  title: string;
  plan: { version: number; sha256: string; status: string; episode_count: number } | null;
  style: { version: number; sha256: string } | null;
  counts: {
    episode_count: number;
    confirmed_episode_count: number;
    shootable_episode_count: number;
    delivered_episode_count: number;
    shot_count: number;
    passed_shot_count: number;
  };
  episodes: DirectorEpisodeOverview[];
  next_action: DirectorNextAction | null;
  package: { package_id: string; revision: number; episode_count: number;
             shot_count: number; startable: boolean } | null;
  run: { run_id: string; status: string; active: boolean; scope_episode_ids: string[] } | null;
  storyboard_task: { task_id: string | null; status: string | null; state_version: number | null };
};

export const getDirectorOverview = (projectId: string, opts?: { packageId?: string; runId?: string }) => {
  const query = new URLSearchParams();
  if (opts?.packageId) query.set('package_id', opts.packageId);
  if (opts?.runId) query.set('run_id', opts.runId);
  const suffix = query.toString() ? `?${query.toString()}` : '';
  return api<DirectorOverview>(`/projects/${projectId}/director/overview${suffix}`);
};

/* ------------------------------------------------------------------------- *
 * ⑤⑥ 唯一起拍动作：冻结所选集的导演包并启动既有 Run
 * ------------------------------------------------------------------------- */

export type DirectorShootResult = {
  package_id: string;
  package_revision: number;
  package_built: boolean;
  run_id: string | null;
  run_status: string | null;
  created: boolean;
  episode_ids: string[];
  episodes: Array<{ episode_id: string; position: number; shot_count: number }>;
};

export type StyleLoraConfig = {
  lora_id: string;
  lora_name: string;
  sha256: string;
  strength_model: number;
  trigger_word: string;
};

export type SecondPassConfig = {
  enabled: boolean;
  recipe_id?: string;
  denoise?: number;
  latent_scale?: number;
  nfe?: string;
  lms_strength?: number;
};

export type SecondPassOptions = {
  supported: boolean;
  recipes?: string[];
  blockers?: Array<{ code?: string; detail?: string; message?: string }>;
  recipe_options?: Record<string, {
    supported: boolean;
    variant_ids: string[];
    blockers?: Array<{ code?: string; detail?: string; message?: string }>;
    lms_strength?: { min_exclusive: number; max: number; default: number };
  }>;
};

/** 用户可选的生产策略：量化模型 + 加速 + 二次精修 + 高清视频 + 可选风格 LoRA。 */
export type ProductionStrategy = {
  schema_version: '1';
  generation_mode: 'Ref2VA';
  model_variant_id: string;
  accelerator_id: string;
  second_pass: SecondPassConfig;
  upscale: { enabled: boolean; engine?: string; variant?: string; quality_preset?: string };
  style_loras?: StyleLoraConfig[];
};

export type StrategyOptions = {
  model_variants: Array<{
    variant_id: string;
    label: string;
    acceptance_status: string;
    verified: boolean;
    lora_supported?: boolean;
    tier?: string | null;
    default_recommended?: boolean;
  }>;
  accelerators: Array<{
    accelerator_id: string;
    steps: number;
    label?: string;
    providers?: string[];
    variant_ids?: string[];
    note?: string;
    verified: boolean;
    unverified_reason?: string | null;
    blockers?: Array<{ code: string; detail?: string }>;
  }>;
  second_pass: SecondPassOptions;
  upscale: Array<{
    engine: string;
    variant: string;
    enabled: boolean;
    status: string;
    blockers: Array<{ code: string; detail?: string }>;
  }>;
  fl2va?: {
    available: boolean;
    variant_id: string;
    default_accelerator_id: string;
    second_pass_supported: boolean;
    upscale_supported: boolean;
    accelerators: Array<{
      accelerator_id: string;
      steps: number;
      available: boolean;
    }>;
  };
  render_backends?: import('./shared/RenderEnginePicker').RenderEngineOption[];
};

export const getStrategyOptions = (projectId: string) =>
  api<StrategyOptions>(`/projects/${projectId}/director/strategy-options`);

/** 本机实际准备好的模型方案：导演包的版本按钮只读这一份。
 *  七个事实彼此解耦：可选择准备 / 已安装 / 已核验 / 已绑定受管实例 /
 *  方案登记 / 节点核验 / 试镜就绪 / 正式生产资格。``available`` 仍是开拍闸门。 */
export type VariantAvailability = {
  variant_id: string;
  label: string;
  title: string | null;
  acceptance_status: string;
  downloadable: boolean;
  installed: boolean;
  verified: boolean;
  bound: boolean;
  profiles_registered: boolean;
  runtime_validated: boolean;
  selectable_for_preparation: boolean;
  trial_ready: boolean;
  production_ready: boolean;
  available: boolean;
  reason: string;
  /** 七个解耦事实：文件已找到 / 已核验 / 已登记 / 已绑定 / 工作流已核对 / 试镜就绪 / 正式生产。 */
  facts?: {
    FILES_FOUND: boolean;
    FILES_VERIFIED: boolean;
    RESOURCE_REGISTERED: boolean;
    INSTANCE_BOUND: boolean;
    WORKFLOW_VALIDATED: boolean;
    TRIAL_READY: boolean;
    PRODUCTION_READY: boolean;
  };
  binding?: {
    instance_id: string | null;
    mode: string;
    source: string | null;
    root: string | null;
    evidence: string[];
  };
  blocking_reasons?: Array<{ code: string; message: string }>;
  next_step?: { code: string; label: string; reason: string; action: string | null; blocked: boolean } | null;
};

export const getVariantAvailability = (projectId: string) =>
  api<{ project_id: string; variants: VariantAvailability[] }>(
    `/setup/variant-availability?project_id=${encodeURIComponent(projectId)}`,
  ).then((row) => row.variants);

export const startDirectorProduction = (
  projectId: string,
  body: { episode_ids: string[]; workflow_profile_id?: string | null; strategy?: ProductionStrategy | null;
    output?: { width: number; height: number; fps: 24; clip_seconds?: number | null } | null;
    confirm_only?: boolean; provider?: 'comfyui' | 'tela' },
) => api<DirectorShootResult>(`/projects/${projectId}/director/production/start`, json('POST', body));

/* ------------------------------------------------------------------------- *
 * ④ 素材一次交接：确定性请求身份，断连重放不重复出图
 * ------------------------------------------------------------------------- */

export type ShotBindingOtherShot = {
  shot_id: string;
  shot_name: string;
  shot_number: number | null;
  revision: number;
  asset_id: string;
  asset_filename: string;
  protected_reason: string | null;
};

export type RequirementShotBinding = {
  status: 'BOUND_ALL' | 'BOUND_PARTIAL' | 'LIBRARY_ONLY' | 'UNBOUND' | 'NO_SHOTS';
  current_asset_id: string | null;
  target_shot_count: number;
  bound_to_current_count: number;
  bound_to_current_shot_ids: string[];
  other_asset_shots: ShotBindingOtherShot[];
  unbound_shot_ids: string[];
};

export type MaterialPreferences = {
  character_sheet_mode: boolean;
  effective_character_sheet_mode: boolean;
  character_sheet_lora_ready: boolean;
  scene_sheet_mode?: boolean;
  effective_scene_sheet_mode?: boolean;
  scene_sheet_lora_ready?: boolean;
  image_engine?: 'qwen_image_2_1' | 'moss_krea2';
  engine_params?: {
    refiner_denoise?: number;
    moss_variant?: 'sft' | 'base';
    use_moss_fast_lora?: boolean;
  };
};

export type AdoptionReport = {
  rebound_count: number;
  total_plan_rebound_count?: number;
  rebound_shot_ids: string[];
  already_bound_shot_ids: string[];
  protected_shots: Array<{ shot_id: string; shot_name: string; reason: string }>;
  target_shot_ids: string[];
  library_only: boolean;
  shot_binding?: RequirementShotBinding | null;
};

export type DirectorMaterialRequirement = {
  requirement_id: string;
  family: string;
  entity_id: string | null;
  name: string | null;
  description: string;
  critical: boolean;
  optional: boolean;
  cited_by_shot?: boolean;
  /** 用户在镜头页明确指定要用的素材：不是建议，不能静默跳过。 */
  user_specified?: boolean;
  /** 已冻结的人工提示词；下一次出图原样使用。 */
  manual_prompt?: { sha256: string | null; chars: number; frozen_at: string | null } | null;
  variants: string[];
  used_shot_ids: string[];
  used_shot_count: number;
  used_episodes: string[];
  matched_master: { asset_id: string; sha256: string | null } | null;
  shot_binding?: RequirementShotBinding | null;
  status: string;
  strategy?: string | null;
};

export type DirectorMaterialsView = {
  plan_revision_id: string | null;
  expected_snapshot: string | null;
  requirements: DirectorMaterialRequirement[];
  preferences?: MaterialPreferences | null;
  capacity?: {
    profile_id: string | null; profile_name: string | null; mode: string | null;
    subjects: number; pictures: number; videos: number; audios: number;
    image_transfer: boolean; audio_transfer: boolean;
  };
  profile?: { id: string; name: string; mode: string } | null;
  catalog_present?: boolean;
  shot_count?: number;
};

export const fetchDirectorRequirements = (projectId: string, episodeIds?: string[] | null) => {
  const query = episodeIds && episodeIds.length ? `?episode_ids=${encodeURIComponent(episodeIds.join(','))}` : '';
  return api<DirectorMaterialsView>(`/projects/${projectId}/director/materials/requirements${query}`);
};

export const updateMaterialPreferences = (
  projectId: string,
  input: boolean | {
    character_sheet_mode?: boolean;
    scene_sheet_mode?: boolean;
    image_engine?: 'qwen_image_2_1' | 'moss_krea2';
    engine_params?: Record<string, unknown>;
  },
) => {
  const payload = typeof input === 'boolean' ? { character_sheet_mode: input } : input;
  return api<MaterialPreferences>(
    `/projects/${projectId}/material-preparation/preferences`,
    json('PUT', payload),
  );
};

export type DirectorMaterialCommitResult = {
  confirmation: {
    plan_revision_id: string; confirmation_id: string; confirmation_hash: string;
    status: string; decisions: Array<Record<string, unknown>>;
  };
  generate_count: number;
  batch: { run_id?: string; item_count?: number; status?: string } | null;
  batch_error: { code: string; message: string; detail: unknown } | null;
  request_key: string;
  replayed: boolean;
};

export const commitDirectorMaterials = (
  projectId: string,
  body: ImageStyleInput & {
    plan_revision_id: string;
    expected_snapshot: string;
    decisions: Array<{ requirement_id: string; strategy: string; entity_id?: string | null;
                       asset_id?: string | null }>;
    queue_generation?: boolean;
    character_sheet_mode?: boolean;
    scene_sheet_mode?: boolean;
    image_engine?: 'qwen_image_2_1' | 'moss_krea2';
    engine_params?: Record<string, unknown>;
    notes?: string;
  },
) => api<DirectorMaterialCommitResult>(`/projects/${projectId}/director/materials/commit`, json('POST', body));

/* ------------------------------------------------------------------------- *
 * 单个素材：上传、确认、锁定（导演素材页的逐项操作）
 * ------------------------------------------------------------------------- */

export const uploadProjectAsset = (
  projectId: string,
  file: File,
  opts: { role: string; entityId?: string | null },
) => {
  const form = new FormData();
  const kind = file.type.startsWith('video') ? 'video' : file.type.startsWith('audio') ? 'audio' : 'image';
  form.append('asset_kind', kind);
  form.append('file', file);
  form.append('role', opts.role);
  if (opts.entityId) form.append('entity_id', opts.entityId);
  return api<Asset>(`/projects/${projectId}/assets`, { method: 'POST', body: form });
};

export const requestAssetGrant = (action: 'asset_approve' | 'asset_lock', targetId: string) =>
  api<{ grant_id: string; snapshot: string }>('/preparation/approval-grants',
    json('POST', { action, target_id: targetId }));

const ASSET_GRANT_EVIDENCE = '用户在本机确认使用，并确认素材内容及使用权。';

export const approveProjectAsset = async (assetId: string) => {
  const grant = await requestAssetGrant('asset_approve', assetId);
  return api<Asset>(`/assets/${assetId}/approve`, json('POST', {
    grant_id: grant.grant_id, snapshot: grant.snapshot, offline: false, evidence: ASSET_GRANT_EVIDENCE,
  }));
};

export const lockProjectAsset = async (assetId: string) => {
  const grant = await requestAssetGrant('asset_lock', assetId);
  return api<Asset>(`/assets/${assetId}/lock`, json('POST', {
    grant_id: grant.grant_id, snapshot: grant.snapshot, offline: false, evidence: ASSET_GRANT_EVIDENCE,
  }));
};

/** 素材准备页内选用并晋升一个生成候选：与素材中心/专业面板共用同一个晋升执行者
 *  （/candidate-assets/{id}/promote → 主素材 + 回绑需求与镜头），不另起一套。 */
export const promoteMaterialCandidate = async (candidateId: string, isMock: boolean) => {
  const grant = await api<{ grant_id: string; snapshot: string }>('/preparation/approval-grants',
    json('POST', { action: 'promote', target_id: candidateId }));
  return api<{ formal_asset_id?: string; asset_id?: string; payload?: { adoption?: AdoptionReport } }>(
    `/candidate-assets/${candidateId}/promote`,
    json('POST', {
      grant_id: grant.grant_id, snapshot: grant.snapshot, offline: isMock,
      evidence: '导演模式素材准备页人工选用并晋升素材候选。',
    }));
};

export type AdoptionPreviewResponse = {
  project_id: string;
  project_asset_id: string;
  library_version_id?: string | null;
  asset_sha256: string;
  shot_count: number;
  shots: Array<{
    shot_id: string;
    shot_name: string;
    revision: number;
    already_bound: boolean;
    current_binding_count: number;
    use_as: string;
    will_bump_revision: boolean;
    confirmed_package_id: string | null;
    requires_shot_revision?: boolean;
    replaces_asset_id?: string | null;
    replaces_asset_filename?: string | null;
    conflict: string | null;
    action: string | null;
  }>;
  blocked: Array<Record<string, unknown>>;
};

export const previewShotAdoption = (body: {
  project_id: string;
  project_asset_id: string;
  shot_ids?: string[];
  role?: string;
  entity_id?: string;
  allow_revise_frozen?: boolean;
}) => api<AdoptionPreviewResponse>('/asset-center/adoptions/preview', json('POST', body));

export const applyShotAdoption = (body: {
  project_id: string;
  project_asset_id: string;
  shot_ids: string[];
  role?: string;
  entity_id?: string;
  allow_revise_frozen?: boolean;
  expected_shot_revisions: Record<string, number>;
  idempotency_key: string;
  confirmed: boolean;
}) => api<{
  adoption_id: string;
  adopted_count: number;
  reused_count: number;
  shots: Array<{ shot_id: string; status: string; from_revision?: number; to_revision?: number }>;
}>('/asset-center/adoptions', json('POST', body));

export type WorkflowKind = 'director7' | 'manual4' | 'mv';

export type PlatformProject = {
  id: string;
  title: string;
  description: string;
  language: string;
  workflow_kind: WorkflowKind;
  selection_revision: number;
  created_at: string;
};

export const getPlatformProjects = () =>
  api<PlatformProject[]>('/platform/projects', { cache: 'no-store' });

export const createManual4Project = (payload: {
  title: string;
  description?: string;
  language?: string;
  max_shot_seconds?: number;
}) =>
  api<PlatformProject>('/platform/manual4-projects', json('POST', payload));

export const createMVProject = (payload: {
  title: string;
  description?: string;
  song_language?: string;
  max_segment_s?: number;
}) =>
  api<PlatformProject>('/platform/mv-projects', json('POST', payload));

export type DeletionBlocker = { code: string; message: string; where: string };

/** 服务端对「这部作品现在能不能删」的裁决。预览与删除读的是同一个裁决，浏览器不自己判断。 */
export type ProjectDeletionPreviewItem = {
  project_id: string;
  title: string | null;
  workflow_kind?: WorkflowKind;
  deletable: boolean;
  blockers: DeletionBlocker[];
  /** 删除前将自动释放的项目级进行中/待核对锁定。 */
  locks_to_release?: DeletionBlocker[];
  /** 删除前会先关闭的后台进程（这部作品拉起的渲染器或审片服务）。 */
  stacks_to_close?: Array<{ target_id: string; label: string }>;
  file_count?: number;
  byte_size?: number;
  /** 被其他作品或素材中心共用、因此会保留的文件。 */
  shared_file_count?: number;
  shared_byte_size?: number;
  library_versions_sourced?: number;
};

export type ProjectDeletionPreview = {
  items: ProjectDeletionPreviewItem[];
  deletable_count: number;
  refused_count: number;
  totals: {
    file_count: number;
    byte_size: number;
    shared_file_count: number;
    stacks_to_close: number;
    locks_to_release?: number;
  };
};

export type ProjectDeletionResultItem = {
  project_id: string;
  title: string | null;
  deleted: boolean;
  deletable: boolean;
  blockers: DeletionBlocker[];
  stacks_closed?: string[];
  files_deleted?: number;
  bytes_freed?: number;
  files_kept_shared?: number;
  /** 台账已删、但文件被占用而没能删掉的本机路径。 */
  leftover?: string[];
  /** 四阶镜像库没能一并提交；作品已从主库删除。 */
  mirror_leftover?: boolean;
};

export type ProjectDeletionResult = {
  deleted: ProjectDeletionResultItem[];
  refused: ProjectDeletionResultItem[];
};

export type ProjectLockReleaseCounts = {
  text_tasks?: number;
  llm_calls?: number;
  jobs?: number;
  job_attempts?: number;
  series?: number;
  runs?: number;
  materials?: number;
  deliveries?: number;
  relays?: number;
  delegations?: number;
  m4_items?: number;
  leases?: number;
};

export type ProjectLockReleaseItem = {
  project_id: string;
  title: string | null;
  released: boolean;
  already_idle: boolean;
  released_count: number;
  counts: ProjectLockReleaseCounts;
  stacks_closed: string[];
  blockers: DeletionBlocker[];
};

export type ProjectLockReleaseResult = {
  released: ProjectLockReleaseItem[];
  refused: ProjectLockReleaseItem[];
};

export const previewProjectDeletion = (projectIds: string[]) =>
  api<ProjectDeletionPreview>('/platform/projects/deletion-preview', json('POST', { project_ids: projectIds }));

export const deleteProjects = (projectIds: string[]) =>
  api<ProjectDeletionResult>('/platform/projects/delete', json('POST', { project_ids: projectIds }));

export const releaseProjectLocks = (projectIds: string[]) =>
  api<ProjectLockReleaseResult>('/platform/projects/release-locks', json('POST', { project_ids: projectIds }));

export type GpuTelemetry = {
  index: number;
  name: string;
  utilization_pct: number | null;
  memory_used_mb: number | null;
  memory_total_mb: number | null;
  memory_pct: number | null;
  temperature_c: number | null;
  power_w: number | null;
  power_limit_w: number | null;
};

export type HardwareTelemetry = {
  checked_at: string;
  cpu: {
    utilization_pct: number | null;
    temperature_c: number | null;
    power_w: number | null;
  };
  memory: {
    utilization_pct: number | null;
    used_mb: number | null;
    total_mb: number | null;
  };
  gpus: GpuTelemetry[];
  gpu_error: string | null;
};

export const fetchHardwareTelemetry = () =>
  api<HardwareTelemetry>('/setup/hardware-telemetry', { cache: 'no-store' });
