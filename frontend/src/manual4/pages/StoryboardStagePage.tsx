import { useCallback, useEffect, useRef, useState } from 'react';
import {
  confirmM4Storyboard,
  fetchM4LlmOptions,
  fetchM4StoryboardDraft,
  importM4Storyboard,
  saveM4StoryboardDraft,
  type M4DraftEpisode,
  type M4DraftShot,
  type M4LlmOption,
  type M4Overview,
  type M4RequestedAsset,
  type M4StageSummary,
  type M4StoryboardPayload,
  type M4StoryboardState,
} from '../api/client';

type Props = {
  overview: M4Overview;
  stage?: M4StageSummary;
  onRefresh: () => Promise<void>;
  onNextStage: () => void;
  onMessage?: (text: string, kind?: 'success' | 'error') => void;
};

type ImportSource = { text: string } | { file: File };

function formatAssetsText(items: M4RequestedAsset[]): string {
  return items
    .map((a) => `${a.family === 'character' ? '人物' : a.family === 'scene' ? '场景' : '道具'}:${a.name}${a.variant ? `(${a.variant})` : ''}`)
    .join(', ');
}

function splitAssetsTopLevel(raw: string): string[] {
  const openToClose: Record<string, string> = { '(': ')', '（': '）', '[': ']', '【': '】' };
  const closeSet = new Set(Object.values(openToClose));
  const sepSet = new Set([',', '，', '、', ';', '；']);
  const stack: string[] = [];
  const parts: string[] = [];
  let buf = '';
  for (const ch of raw) {
    if (openToClose[ch]) {
      stack.push(openToClose[ch]);
      buf += ch;
    } else if (closeSet.has(ch)) {
      if (stack.length > 0 && stack[stack.length - 1] === ch) stack.pop();
      buf += ch;
    } else if (stack.length === 0 && sepSet.has(ch)) {
      const t = buf.trim();
      if (t) parts.push(t);
      buf = '';
    } else {
      buf += ch;
    }
  }
  const tail = buf.trim();
  if (tail) parts.push(tail);
  return parts;
}

const CHARACTER_ROLE_TAGS = new Set([
  '女主',
  '男主',
  '主角',
  '女主角',
  '男主角',
  '配角',
  '男配',
  '女配',
  '男一',
  '女一',
  '男二',
  '女二',
  '主角一',
  '主角二',
  '反派',
  '群演',
  '龙套',
  '路人',
  'lead',
  'hero',
  'heroine',
  'male lead',
  'female lead',
  'protagonist',
]);

function parseAssetsText(raw: string): M4RequestedAsset[] {
  const out: M4RequestedAsset[] = [];
  for (const t of splitAssetsTopLevel(raw)) {
    if (!t) continue;
    let family: 'character' | 'scene' | 'prop' = 'character';
    let rest = t;
    const colon = t.match(/^(人物|场景|道具|character|scene|prop)\s*[:：]\s*(.+)$/i);
    if (colon) {
      const f = colon[1].toLowerCase();
      family = f === '场景' || f === 'scene' ? 'scene' : f === '道具' || f === 'prop' ? 'prop' : 'character';
      rest = colon[2].trim();
    }
    let name = rest;
    let variant = '';
    const vm = rest.match(/^(.+?)\s*[（(\[【]([^）)\]】]+)[）)\]】]$/);
    if (vm) {
      name = vm[1].trim();
      variant = vm[2].trim();
    } else {
      const unclosed = rest.match(/^(.+?)\s*[（(\[【]([^）)\]】]*)$/);
      if (unclosed) {
        name = unclosed[1].trim();
        variant = unclosed[2].replace(/[()（）\[\]【】]/g, '').trim();
      } else {
        name = rest.replace(/[)）\]】]+$/, '').trim();
      }
    }
    if (family === 'character' && variant) {
      const subTokens = variant.split(/[,，、;；/／|]+/).map((s) => s.trim()).filter(Boolean);
      if (subTokens.some((tok) => CHARACTER_ROLE_TAGS.has(tok.toLowerCase()))) {
        variant = subTokens.filter((tok) => !CHARACTER_ROLE_TAGS.has(tok.toLowerCase())).join('、');
      }
    }
    if (name) {
      out.push({ family, name, variant });
    }
  }
  return out;
}

type MaterialReviewItem = {
  key: string;
  family: 'character' | 'scene' | 'prop';
  name: string;
  variant: string;
  shotCodes: string[];
};

type DuplicateMaterialGroup = {
  id: string;
  family: 'character' | 'scene' | 'prop';
  items: MaterialReviewItem[];
  sameBase: boolean;
};

const M4_FAMILY_LABELS: Record<'character' | 'scene' | 'prop', string> = {
  character: '人物',
  scene: '场景',
  prop: '道具',
};

function canonicalAssetKey(name: string, variant = ''): string {
  const base = name.trim().replace(/\s+/g, ' ').toLowerCase();
  const v = variant.trim().replace(/\s+/g, ' ').toLowerCase();
  return v ? `${base}::${v}` : base;
}

function buildMaterialReview(payload: M4StoryboardPayload): {
  items: MaterialReviewItem[];
  duplicateGroups: DuplicateMaterialGroup[];
} {
  const map = new Map<string, MaterialReviewItem>();
  for (const ep of payload.episodes) {
    for (const sh of ep.shots) {
      for (const raw of sh.requested_assets ?? []) {
        const fam = raw.family;
        const name = (raw.name ?? '').trim();
        const variant = (raw.variant ?? '').trim();
        if (!name) continue;
        const ckey = canonicalAssetKey(name, variant);
        const key = `${fam}::${ckey}`;
        let item = map.get(key);
        if (!item) {
          item = {
            key,
            family: fam,
            name,
            variant,
            shotCodes: [],
          };
          map.set(key, item);
        }
        if (sh.shot_code && !item.shotCodes.includes(sh.shot_code)) {
          item.shotCodes.push(sh.shot_code);
        }
      }
    }
  }
  const familyOrder: Record<string, number> = { character: 0, scene: 1, prop: 2 };
  const items = Array.from(map.values()).sort(
    (a, b) =>
      (familyOrder[a.family] ?? 9) - (familyOrder[b.family] ?? 9)
      || a.name.localeCompare(b.name, 'zh-CN')
      || a.variant.localeCompare(b.variant, 'zh-CN'),
  );

  const duplicateGroups = (payload.ambiguities ?? []).flatMap((ambiguity) => {
    const members = (ambiguity.materials ?? []).flatMap((asset) => {
      const item = map.get(`${asset.family}::${canonicalAssetKey(asset.name, asset.variant)}`);
      return item ? [item] : [];
    });
    if (members.length < 2) return [];
    return [{
      id: members.map((item) => item.key).join('|'),
      family: members[0].family,
      items: members,
      sameBase: Boolean(ambiguity.same_base),
    }];
  });
  return { items, duplicateGroups };
}

export function StoryboardStagePage({ overview, stage, onRefresh, onNextStage, onMessage }: Props) {
  const [importMode, setImportMode] = useState<'storyboard' | 'prompts'>('storyboard');
  const [pasteText, setPasteText] = useState('');
  const [payload, setPayload] = useState<M4StoryboardPayload>({ episodes: [], ambiguities: [], extractor: 'manual' });
  const [revision, setRevision] = useState(0);
  const [draftStatus, setDraftStatus] = useState('EMPTY');
  const [sourceSha, setSourceSha] = useState('');
  const [ackDeviation, setAckDeviation] = useState(false);
  const [prefillPromptDrafts, setPrefillPromptDrafts] = useState(true);
  const [prefillFeedback, setPrefillFeedback] = useState('');
  const [expandedPrompts, setExpandedPrompts] = useState<Record<string, boolean>>({});
  const [selectedMaterialKeys, setSelectedMaterialKeys] = useState<string[]>([]);
  const [mergeTargetName, setMergeTargetName] = useState('');
  const [groupTargetById, setGroupTargetById] = useState<Record<string, string>>({});
  const [addMatFamily, setAddMatFamily] = useState<'character' | 'scene' | 'prop'>('scene');
  const [addMatName, setAddMatName] = useState('');
  const [addMatShotCodes, setAddMatShotCodes] = useState<string[]>([]);
  const [operation, setOperation] = useState<'paste' | 'file' | 'save' | 'confirm' | null>(null);
  const [errorText, setErrorText] = useState('');
  const [llmOptions, setLlmOptions] = useState<M4LlmOption[]>([]);
  const [useLlm, setUseLlm] = useState(false);
  const [llmProfileId, setLlmProfileId] = useState('');
  const [remoteConsent, setRemoteConsent] = useState(false);
  const userToggledLlm = useRef(false);
  const uploadInput = useRef<HTMLInputElement>(null);

  const busy = operation !== null;
  const importing = operation === 'paste' || operation === 'file';
  const hasSourcePrompts = payload.episodes.some((ep) =>
    ep.shots.some((sh) => Boolean(sh.source_prompt_text && sh.source_prompt_text.trim())),
  );
  const looksLikeH3PromptText =
    importMode === 'storyboard' &&
    /(?:subject_definitions\s*:|detailed_description\s*:|<Subject\s+\d+>)/i.test(pasteText);
  const allDraftShotCodes = payload.episodes.flatMap((ep) => ep.shots.map((sh) => sh.shot_code));

  const selectedLlm = llmOptions.find((o) => o.id === llmProfileId) ?? null;
  const needsRemoteConsent = Boolean(useLlm && selectedLlm && selectedLlm.is_local !== true);
  const missingRemoteConsent = needsRemoteConsent && !remoteConsent;

  const showDraft = useCallback((draft: M4StoryboardState['draft']) => {
    setPayload(draft.payload);
    setRevision(draft.revision);
    setDraftStatus(draft.status);
    setSourceSha(draft.source_sha256);
  }, []);

  const loadDraft = useCallback(async () => {
    try {
      const [state, options] = await Promise.all([
        fetchM4StoryboardDraft(overview.project.id),
        fetchM4LlmOptions(overview.project.id).catch(() => [] as M4LlmOption[]),
      ]);
      showDraft(state.draft);
      setLlmOptions(options);
      if (options.length > 0) {
        setLlmProfileId((prev) => prev || options[0].id);
      }
    } catch (error) {
      setErrorText(error instanceof Error ? error.message : '读取分镜草稿失败');
    }
  }, [overview.project.id, showDraft]);

  useEffect(() => {
    void loadDraft();
  }, [loadDraft]);

  useEffect(() => {
    if (importMode === 'prompts' && llmOptions.length > 0 && !userToggledLlm.current) {
      setUseLlm(true);
    }
  }, [importMode, llmOptions.length]);

  const handleSwitchImportMode = (mode: 'storyboard' | 'prompts') => {
    if (mode !== importMode) setRemoteConsent(false);
    setImportMode(mode);
    setErrorText('');
    if (mode === 'prompts' && llmOptions.length > 0 && !userToggledLlm.current) {
      setUseLlm(true);
    }
  };

  const handleImport = async (source: ImportSource) => {
    if (busy || missingRemoteConsent || ('text' in source && !source.text.trim())) return;
    setOperation('file' in source ? 'file' : 'paste');
    setErrorText('');
    setPrefillFeedback('');
    try {
      const res = await importM4Storyboard(overview.project.id, {
        ...('file' in source ? source : { text: source.text, filename: importMode === 'prompts' ? 'manual_prompts.txt' : 'manual_paste.txt' }),
        importMode,
        useLlm,
        llmProfileId: useLlm ? llmProfileId || undefined : undefined,
        remoteConsent: useLlm ? remoteConsent : false,
      });
      showDraft(res.draft);
      setExpandedPrompts({});
      const episodes = res.draft.payload.episodes.filter((episode) => episode.shots.length > 0);
      const shotCount = episodes.reduce((total, episode) => total + episode.shots.length, 0);
      const unverifiedCount = episodes.flatMap((episode) => episode.shots)
        .filter((shot) => shot.source_prompt_verbatim_verified === false).length;
      if (shotCount > 0) {
        onMessage?.(
          importMode === 'prompts'
            ? `已识别 ${episodes.length} 集、${shotCount} 镜。`
              + (unverifiedCount > 0
                ? `${unverifiedCount} 镜的分段原文待核对。请核对正文、时长与素材。`
                : '请核对时长与素材后冻结。')
            : `识别到 ${episodes.length} 集、${shotCount} 镜。请核对集镜表后冻结。`,
          'success',
        );
      } else {
        onMessage?.(
          importMode === 'prompts'
            ? '未从提示词中识别到带镜号的分段，请查看下方提示。'
            : '未识别到镜头，请查看分镜书中的提示。',
          'error',
        );
      }
    } catch (error) {
      const msg = error instanceof Error ? error.message : '分镜解析失败';
      setErrorText(msg);
      onMessage?.(msg, 'error');
    } finally {
      setOperation(null);
    }
  };

  const updateEpisode = (epIdx: number, patch: Partial<M4DraftEpisode>) => {
    setPayload((prev) => ({
      ...prev,
      episodes: prev.episodes.map((ep, idx) => (idx === epIdx ? { ...ep, ...patch } : ep)),
    }));
  };

  const updateShot = (epIdx: number, shIdx: number, patch: Partial<M4DraftShot>) => {
    setPayload((prev) => ({
      ...prev,
      episodes: prev.episodes.map((ep, i) =>
        i === epIdx
          ? { ...ep, shots: ep.shots.map((sh, j) => (j === shIdx ? { ...sh, ...patch } : sh)) }
          : ep,
      ),
    }));
  };

  const addEpisode = () => {
    const nextNo = payload.episodes.reduce((maxNo, episode) => Math.max(maxNo, episode.episode_no), 0) + 1;
    const epCode = `ep${String(nextNo).padStart(2, '0')}`;
    setPayload((prev) => ({
      ...prev,
      episodes: [
        ...prev.episodes,
        {
          episode_no: nextNo,
          episode_code: epCode,
          title: `第 ${nextNo} 集`,
          target_total_seconds: null,
          shots: [
            {
              episode_code: epCode,
              shot_no: 1,
              shot_code: `${epCode}-s01`,
              target_seconds: 5,
              summary: '',
              dialogue: [],
              requested_assets: [],
            },
          ],
        },
      ],
    }));
  };

  const addShot = (epIdx: number) => {
    const ep = payload.episodes[epIdx];
    const nextNo = ep.shots.reduce((maxNo, shot) => Math.max(maxNo, shot.shot_no), 0) + 1;
    updateEpisode(epIdx, {
      shots: [
        ...ep.shots,
        {
          episode_code: ep.episode_code,
          shot_no: nextNo,
          shot_code: `${ep.episode_code}-s${String(nextNo).padStart(2, '0')}`,
          target_seconds: 5,
          summary: '',
          dialogue: [],
          requested_assets: [],
        },
      ],
    });
  };

  const removeShot = (epIdx: number, shIdx: number) => {
    const targetShot = payload.episodes[epIdx]?.shots[shIdx];
    setPayload((prev) => {
      const nextEpisodes = prev.episodes.map((ep, idx) =>
        idx === epIdx ? { ...ep, shots: ep.shots.filter((_, j) => j !== shIdx) } : ep,
      );
      const remainingCodes = new Set(
        nextEpisodes.flatMap((ep) => ep.shots.map((s) => s.shot_code)),
      );
      return {
        ...prev,
        episodes: nextEpisodes,
        ambiguities: (prev.ambiguities ?? []).filter(
          (amb) => !amb.shot_code || remainingCodes.has(amb.shot_code),
        ),
      };
    });
    if (targetShot) {
      setExpandedPrompts((prev) => {
        if (!(targetShot.shot_code in prev)) return prev;
        const next = { ...prev };
        delete next[targetShot.shot_code];
        return next;
      });
      onMessage?.(`已删除镜头 ${targetShot.shot_code}（保存草稿或冻结后生效）。`, 'success');
    }
  };

  const removeEpisode = (epIdx: number) => {
    const targetEp = payload.episodes[epIdx];
    setPayload((prev) => {
      const nextEpisodes = prev.episodes.filter((_, idx) => idx !== epIdx);
      const remainingCodes = new Set(
        nextEpisodes.flatMap((ep) => ep.shots.map((s) => s.shot_code)),
      );
      return {
        ...prev,
        episodes: nextEpisodes,
        ambiguities: (prev.ambiguities ?? []).filter(
          (amb) => !amb.shot_code || remainingCodes.has(amb.shot_code),
        ),
      };
    });
    if (targetEp) {
      onMessage?.(`已删除分集 ${targetEp.title}（${targetEp.episode_code}）。`, 'success');
    }
  };

  const { items: materialReviewItems, duplicateGroups } = buildMaterialReview(payload);
  const visibleAmbiguities = (payload.ambiguities ?? []).filter(
    (ambiguity) => ambiguity.code !== 'M4_AMBIGUITY_DUPLICATE_MATERIAL_CANDIDATES',
  );
  const selectedMaterialItems = materialReviewItems.filter((it) => selectedMaterialKeys.includes(it.key));
  const selectedFamilies = new Set(selectedMaterialItems.map((it) => it.family));
  const canMergeSelected = selectedMaterialItems.length >= 2 && selectedFamilies.size === 1;

  const mergeMaterialKeys = (
    keysToMerge: string[],
    targetFamily: 'character' | 'scene' | 'prop',
    targetName: string,
    targetVariant = '',
  ) => {
    const cleanName = targetName.trim();
    const cleanVariant = targetVariant.trim();
    if (!cleanName || keysToMerge.length < 2) return;
    const keySet = new Set(keysToMerge);
    setPayload((prev) => ({
      ...prev,
      episodes: prev.episodes.map((ep) => ({
        ...ep,
        shots: ep.shots.map((sh) => {
          const rebuilt: M4RequestedAsset[] = [];
          const seen = new Set<string>();
          for (const asset of sh.requested_assets ?? []) {
            const k = `${asset.family}::${canonicalAssetKey(asset.name, asset.variant ?? '')}`;
            const nextAsset: M4RequestedAsset = keySet.has(k)
              ? { family: targetFamily, name: cleanName, variant: cleanVariant }
              : asset;
            const nk = `${nextAsset.family}::${canonicalAssetKey(nextAsset.name, nextAsset.variant ?? '')}`;
            if (seen.has(nk)) continue;
            seen.add(nk);
            rebuilt.push(nextAsset);
          }
          return { ...sh, requested_assets: rebuilt };
        }),
      })),
    }));
    setSelectedMaterialKeys((prev) => prev.filter((k) => !keySet.has(k)));
    onMessage?.(
      `已将 ${keysToMerge.length} 项${M4_FAMILY_LABELS[targetFamily]}定义合并为「${cleanName}${cleanVariant ? `（${cleanVariant}）` : ''}」（保存或冻结后生效）。`,
      'success',
    );
  };

  const removeMaterialKeyFromAllShots = (item: MaterialReviewItem) => {
    setPayload((prev) => ({
      ...prev,
      episodes: prev.episodes.map((ep) => ({
        ...ep,
        shots: ep.shots.map((sh) => ({
          ...sh,
          requested_assets: (sh.requested_assets ?? []).filter(
            (asset) => `${asset.family}::${canonicalAssetKey(asset.name, asset.variant ?? '')}` !== item.key,
          ),
        })),
      })),
    }));
    setSelectedMaterialKeys((prev) => prev.filter((k) => k !== item.key));
    onMessage?.(`已从全部分镜移除素材定义「${item.name}${item.variant ? `（${item.variant}）` : ''}」。`, 'success');
  };

  const handleMergeAllSameBase = () => {
    const sameBaseGroups = duplicateGroups.filter((g) => g.sameBase);
    if (sameBaseGroups.length === 0) return;
    const replaceByKey = new Map<string, M4RequestedAsset>();
    for (const group of sameBaseGroups) {
      const canonicalName = group.items[0].name;
      for (const it of group.items) {
        replaceByKey.set(it.key, { family: group.family, name: canonicalName, variant: '' });
      }
    }
    setPayload((prev) => ({
      ...prev,
      episodes: prev.episodes.map((ep) => ({
        ...ep,
        shots: ep.shots.map((sh) => {
          const rebuilt: M4RequestedAsset[] = [];
          const seen = new Set<string>();
          for (const asset of sh.requested_assets ?? []) {
            const k = `${asset.family}::${canonicalAssetKey(asset.name, asset.variant ?? '')}`;
            const eff = replaceByKey.get(k) ?? asset;
            const nk = `${eff.family}::${canonicalAssetKey(eff.name, eff.variant ?? '')}`;
            if (seen.has(nk)) continue;
            seen.add(nk);
            rebuilt.push(eff);
          }
          return { ...sh, requested_assets: rebuilt };
        }),
      })),
    }));
    setSelectedMaterialKeys([]);
    onMessage?.(`已一键合并 ${sameBaseGroups.length} 组同名变体素材定义（保存或冻结后生效）。`, 'success');
  };

  const handleAddMaterialToShots = () => {
    const cleanName = addMatName.trim();
    if (!cleanName || allDraftShotCodes.length === 0) return;
    const targets = new Set(
      addMatShotCodes.length > 0
        ? addMatShotCodes.filter((c) => allDraftShotCodes.includes(c))
        : allDraftShotCodes,
    );
    if (targets.size === 0) return;
    const newEntry: M4RequestedAsset = { family: addMatFamily, name: cleanName, variant: '' };
    const newKey = `${newEntry.family}::${canonicalAssetKey(newEntry.name, '')}`;
    setPayload((prev) => ({
      ...prev,
      episodes: prev.episodes.map((ep) => ({
        ...ep,
        shots: ep.shots.map((sh) => {
          if (!targets.has(sh.shot_code)) return sh;
          const existing = sh.requested_assets ?? [];
          if (existing.some((a) => `${a.family}::${canonicalAssetKey(a.name, a.variant ?? '')}` === newKey)) {
            return sh;
          }
          return { ...sh, requested_assets: [...existing, newEntry] };
        }),
      })),
      ambiguities: (prev.ambiguities ?? []).filter((amb) => amb.code !== 'M4_HINT_MISSING_SCENE_OR_PROP'),
    }));
    setAddMatName('');
    setAddMatShotCodes([]);
    onMessage?.(
      `已补充${M4_FAMILY_LABELS[addMatFamily]}「${cleanName}」到 ${targets.size} 个镜头（保存或冻结后生效）。`,
      'success',
    );
  };

  const handleSaveDraft = async () => {
    setOperation('save');
    setErrorText('');
    try {
      const saved = await saveM4StoryboardDraft(overview.project.id, payload, revision || undefined);
      showDraft(saved.draft);
      onMessage?.(`草稿已保存（第 ${saved.draft.revision} 版）。`, 'success');
      return saved.draft.revision;
    } catch (error) {
      const msg = error instanceof Error ? error.message : '保存草稿失败';
      setErrorText(msg);
      onMessage?.(msg, 'error');
      return null;
    } finally {
      setOperation(null);
    }
  };

  const handleConfirm = async () => {
    setOperation('confirm');
    setErrorText('');
    setPrefillFeedback('');
    try {
      const saved = await saveM4StoryboardDraft(overview.project.id, payload, revision || undefined);
      showDraft(saved.draft);
      const res = await confirmM4Storyboard(overview.project.id, {
        expectedRevision: saved.draft.revision,
        expectedSummarySha256: saved.draft.summary_sha256,
        acknowledgeDurationMismatch: ackDeviation,
        prefillPromptDrafts: hasSourcePrompts ? prefillPromptDrafts : true,
      });
      showDraft(res.confirmed);
      await onRefresh();
      const prefilledCount = res.prefilled_prompts?.length ?? 0;
      const skippedExisting = (res.prefill_skipped ?? []).filter((item) => item.reason === 'existing_prompt_preserved');
      const skippedUnverified = (res.prefill_skipped ?? []).filter((item) => item.reason === 'verbatim_unverified');
      if (prefilledCount > 0 || skippedExisting.length > 0 || skippedUnverified.length > 0) {
        const summary = `已自动预填 ${prefilledCount} 镜提示词草稿（跳过 ${skippedExisting.length} 镜已有内容）。`
          + (skippedUnverified.length > 0
            ? ` ${skippedUnverified.map((item) => item.shot_code).join('、')} 的原文待核对，请在③填写。`
            : '');
        setPrefillFeedback(summary);
        onMessage?.(`分镜计划第 ${res.confirmed.revision} 版已确认并冻结；${summary}`, 'success');
      } else {
        onMessage?.(`分镜计划第 ${res.confirmed.revision} 版已确认并冻结。`, 'success');
      }
    } catch (error) {
      const msg = error instanceof Error ? error.message : '确认冻结失败';
      setErrorText(msg);
      onMessage?.(msg, 'error');
    } finally {
      setOperation(null);
    }
  };

  return (
    <section className="m4-panel" aria-label="人工分镜书">
      <div className="m4-panel-head">
        <div>
          <h2>① 人工分镜书</h2>
          <p className="m4-panel-desc">
            粘贴或导入你的人工分镜文本，或在集镜表中直接编辑分集、镜序、目标秒数（4–{overview.project.max_shot_seconds}s）与素材需求后冻结。
          </p>
        </div>
        <span className={`m4-badge ${stage?.done ? 'ok' : 'warn'}`}>
          {draftStatus === 'CONFIRMED' ? `已冻结第 ${revision} 版` : revision > 0 ? `草稿第 ${revision} 版` : '待建立'}
        </span>
      </div>

      {sourceSha && (
        <div className="m4-footer-note">原文 SHA-256：{sourceSha.slice(0, 16)}…</div>
      )}

      {importing && (
        <div className="m4-import-progress">
          <div role="status">{operation === 'file' ? '正在导入文件并识别分镜…' : '正在识别粘贴文本中的分镜…'}</div>
          <progress aria-label="分镜解析进度" />
        </div>
      )}

      {(errorText || visibleAmbiguities.length > 0) && (
        <div className="m4-blocker-box" role="status">
          {errorText && <div>• {errorText}</div>}
          {visibleAmbiguities.map((amb, idx) => (
            <div key={`${amb.code}-${idx}`}>• [{amb.shot_code ?? amb.code}] {amb.message}</div>
          ))}
        </div>
      )}

      {prefillFeedback && (
        <div className="m4-badge ok" role="status">
          {prefillFeedback}
        </div>
      )}

      <div className="m4-mode-tabs" role="group" aria-label="导入模式">
        <button
          type="button"
          className={`m4-mode-tab ${importMode === 'storyboard' ? 'active' : ''}`}
          aria-pressed={importMode === 'storyboard'}
          disabled={busy}
          onClick={() => handleSwitchImportMode('storyboard')}
        >
          分镜书导入
        </button>
        <button
          type="button"
          className={`m4-mode-tab ${importMode === 'prompts' ? 'active' : ''}`}
          aria-pressed={importMode === 'prompts'}
          disabled={busy}
          onClick={() => handleSwitchImportMode('prompts')}
        >
          提示词直导（逆向建分镜）
        </button>
      </div>

      {importMode === 'prompts' && (
        <div className="m4-footer-note">
          系统切分提示词并完整提取人物 / 场景 / 道具需求。确认分镜后，可将通过原文核对的分段预填至 ③ 阶段草稿。
        </div>
      )}

      {looksLikeH3PromptText && (
        <div className="m4-blocker-box" role="status">
          <div className="m4-toolbar" style={{ justifyContent: 'space-between' }}>
            <span>
              检测到粘贴内容包含 H3 提示词结构（如 <code>subject_definitions</code> / <code>&lt;Subject 1&gt;</code>），
              建议切换为「提示词直导（逆向建分镜）」以完整提取人物、场景与道具。
            </span>
            <button
              type="button"
              className="btn-secondary"
              disabled={busy}
              onClick={() => handleSwitchImportMode('prompts')}
            >
              一键切换至提示词直导
            </button>
          </div>
        </div>
      )}

      <div className="m4-import-grid">
        <textarea
          className="m4-textarea"
          aria-label={importMode === 'prompts' ? '粘贴整份提示词文本' : '粘贴分镜文本'}
          value={pasteText}
          disabled={importing}
          onChange={(e) => setPasteText(e.target.value)}
          placeholder={
            importMode === 'prompts'
              ? '例：\n第1镜（6s）\nsubject_definitions:\n<Subject 1>: 林晚（雨衣版）\ndetailed_description:\n[0-3s] 雨夜窄巷中 <Subject 1> 撑伞回头，低声说：<d>你怎么才来？</d>\n[3-6s] 镜头缓慢推近特写。'
              : '例：\n第1集：雨夜重逢\n第1镜（6s）：雨夜窄巷中林晚撑伞回头。\n人物：林晚（雨衣版）\n场景：雨夜窄巷'
          }
        />
        <div className="m4-toolbar" style={{ flexDirection: 'column', alignItems: 'stretch' }}>
          <label className="m4-footer-note" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <input
              type="checkbox"
              checked={useLlm}
              disabled={busy}
              onChange={(e) => {
                userToggledLlm.current = true;
                setUseLlm(e.target.checked);
              }}
            />
            {importMode === 'prompts' ? '启用辅助模型抽取角色/场景/道具' : '使用辅助模型解析非结构化文本'}
          </label>
          {useLlm && (
            <>
              <select
                className="m4-input"
                aria-label="辅助模型配置"
                value={llmProfileId}
                disabled={busy || llmOptions.length === 0}
                onChange={(e) => {
                  setLlmProfileId(e.target.value);
                  setRemoteConsent(false);
                }}
              >
                {llmOptions.length === 0 ? (
                  <option value="">暂无可用 LLM 配置</option>
                ) : (
                  llmOptions.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {opt.name} ({opt.model})
                    </option>
                  ))
                )}
              </select>
              {needsRemoteConsent && (
                <>
                  <label className="m4-footer-note" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    <input
                      type="checkbox"
                      checked={remoteConsent}
                      disabled={busy}
                      onChange={(e) => setRemoteConsent(e.target.checked)}
                    />
                    {importMode === 'prompts'
                      ? '确认允许将提示词文本发送至远程 LLM 接口'
                      : '确认允许将分镜文本发送至远程 LLM 接口'}
                  </label>
                  {missingRemoteConsent && (
                    <div className="m4-blocker-box" role="status">
                      需先勾选上方远程授权确认，才能使用「{selectedLlm?.name ?? '远程模型'}」进行解析或导入。
                    </div>
                  )}
                </>
              )}
            </>
          )}
          <button
            type="button"
            className="btn-secondary"
            disabled={busy || !pasteText.trim() || missingRemoteConsent}
            title={missingRemoteConsent ? '请先勾选远程 LLM 授权确认' : undefined}
            onClick={() => void handleImport({ text: pasteText })}
          >
            解析粘贴文本
          </button>
          <button
            type="button"
            className="btn-secondary"
            disabled={busy || missingRemoteConsent}
            title={missingRemoteConsent ? '请先勾选远程 LLM 授权确认' : undefined}
            onClick={() => uploadInput.current?.click()}
          >
            导入文件 (.txt/.md/.docx/.pdf)
          </button>
          <input
            ref={uploadInput}
            type="file"
            aria-label="分镜文件"
            accept=".txt,.md,.markdown,.json,.docx,.pdf"
            disabled={busy || missingRemoteConsent}
            hidden
            onChange={(e) => {
              const file = e.currentTarget.files?.[0];
              e.currentTarget.value = '';
              if (file) void handleImport({ file });
            }}
          />
          <button type="button" className="btn-secondary" disabled={busy} onClick={addEpisode}>
            + 手工新增一集
          </button>
        </div>
      </div>

      {payload.episodes.map((ep, epIdx) => {
        const plannedSum = ep.shots.reduce((s, sh) => s + (Number(sh.target_seconds) || 0), 0);
        return (
          <div key={ep.episode_code} className="m4-ep-card">
            <div className="m4-ep-head">
              <strong>{ep.title}（{ep.episode_code}）· 合计 {plannedSum.toFixed(1)}s</strong>
              <div className="m4-toolbar">
                <button type="button" className="btn-secondary" disabled={busy} onClick={() => addShot(epIdx)}>
                  + 新增镜头
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={busy}
                  aria-label={`删除分集 ${ep.episode_code}`}
                  onClick={() => removeEpisode(epIdx)}
                >
                  删除本集
                </button>
              </div>
            </div>
            <div className="m4-table-wrap">
              <table className="m4-table">
                <thead>
                  <tr>
                    <th>镜号</th>
                    <th>秒数</th>
                    <th>画面摘要（人工原文）</th>
                    <th>素材需求（人物/场景/道具）</th>
                    <th style={{ width: 76 }}>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {ep.shots.length === 0 && (
                    <tr>
                      <td colSpan={5} className="m4-footer-note">
                        当前分集暂无镜头，请点击「+ 新增镜头」补充或点击「删除本集」。
                      </td>
                    </tr>
                  )}
                  {ep.shots.map((sh, shIdx) => {
                    const hasDurationDrift =
                      Boolean(sh.source_prompt_text) &&
                      sh.source_prompt_parsed_seconds != null &&
                      sh.target_seconds != null &&
                      Math.abs(Number(sh.target_seconds) - Number(sh.source_prompt_parsed_seconds)) > 2.0 + 1e-6;
                    const promptExpanded = Boolean(expandedPrompts[sh.shot_code]);
                    return (
                    <tr key={shIdx}>
                        <td style={{ width: 110 }}>
                          <input
                            className="m4-input"
                            aria-label={`镜号 ${sh.shot_code}`}
                            value={sh.shot_code}
                            disabled={busy}
                            onChange={(e) => updateShot(epIdx, shIdx, { shot_code: e.target.value })}
                          />
                        </td>
                        <td style={{ width: 150 }}>
                          <input
                            className="m4-input"
                            type="number"
                            min={4}
                            max={overview.project.max_shot_seconds}
                            step={0.5}
                            aria-label={`时长 ${sh.shot_code}`}
                            value={sh.target_seconds ?? ''}
                            disabled={busy}
                            onChange={(e) => updateShot(epIdx, shIdx, {
                              target_seconds: e.target.value === '' ? null : Number(e.target.value),
                            })}
                          />
                          {sh.source_prompt_duration_source === 'timeline' && (
                            <div className="m4-badge warn m4-inline-hint">时间轴尾秒推导，请核对</div>
                          )}
                          {hasDurationDrift && (
                            <div className="m4-badge warn m4-inline-hint">
                              与原提示词秒数（{sh.source_prompt_parsed_seconds}s）偏差超 ±2s
                            </div>
                          )}
                        </td>
                        <td>
                          <input
                            className="m4-input"
                            aria-label={`摘要 ${sh.shot_code}`}
                            value={sh.summary}
                            disabled={busy}
                            onChange={(e) => updateShot(epIdx, shIdx, { summary: e.target.value })}
                          />
                          {sh.source_prompt_text && (
                            <div className="m4-source-prompt-box">
                              <div className="m4-source-prompt-head">
                                <button
                                  type="button"
                                  className="m4-link-btn"
                                  aria-expanded={promptExpanded}
                                  onClick={() =>
                                    setExpandedPrompts((prev) => ({
                                      ...prev,
                                      [sh.shot_code]: !prev[sh.shot_code],
                                    }))
                                  }
                                >
                                  {promptExpanded ? '收起原文提示词（只读）' : '查看原文提示词（只读）'}
                                </button>
                                <span
                                  className={`m4-badge ${sh.source_prompt_verbatim_verified === false ? 'warn' : 'ok'}`}
                                >
                                  {sh.source_prompt_verbatim_verified === false ? '原文待核对' : '原文逐字保真'}
                                </span>
                              </div>
                              {promptExpanded && (
                                <pre className="m4-source-prompt-pre" aria-label={`原文提示词 ${sh.shot_code}`}>
                                  {sh.source_prompt_text}
                                </pre>
                              )}
                            </div>
                          )}
                        </td>
                        <td style={{ width: 240 }}>
                          <input
                            className="m4-input"
                            aria-label={`素材 ${sh.shot_code}`}
                            value={formatAssetsText(sh.requested_assets)}
                            disabled={busy}
                            onChange={(e) => updateShot(epIdx, shIdx, { requested_assets: parseAssetsText(e.target.value) })}
                          />
                        </td>
                        <td style={{ width: 76 }}>
                          <button
                            type="button"
                            className="btn-secondary"
                            disabled={busy}
                            aria-label={`删除镜头 ${sh.shot_code}`}
                            onClick={() => removeShot(epIdx, shIdx)}
                          >
                            删除
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        );
      })}

      {(materialReviewItems.length > 0 || allDraftShotCodes.length > 0) && (
        <div className="m4-ep-card" role="region" aria-label="素材定义复核与去重">
          <div className="m4-ep-head">
            <div>
              <strong>
                素材定义复核、去重与增补（共 {materialReviewItems.length} 项：人物{' '}
                {materialReviewItems.filter((i) => i.family === 'character').length} · 场景{' '}
                {materialReviewItems.filter((i) => i.family === 'scene').length} · 道具{' '}
                {materialReviewItems.filter((i) => i.family === 'prop').length}）
              </strong>
              <div className="m4-footer-note">
                冻结前在此核对人物/场景/道具三类清单；缺失的场景或道具可直接一键增补，重复项可合并。
              </div>
            </div>
            <div className="m4-toolbar">
              {duplicateGroups.length > 0 ? (
                <span className="m4-badge warn">检测到 {duplicateGroups.length} 组疑似重复定义</span>
              ) : (
                <span className="m4-badge ok">未检测到明显重复</span>
              )}
              {duplicateGroups.some((g) => g.sameBase) && (
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={busy}
                  onClick={handleMergeAllSameBase}
                >
                  一键合并同名变体
                </button>
              )}
            </div>
          </div>

          {duplicateGroups.length > 0 && (
            <div className="m4-blocker-box" role="status" aria-label="疑似重复素材分组">
              {duplicateGroups.map((group) => {
                const defaultTarget = group.items[0].name;
                const chosenName = groupTargetById[group.id] ?? defaultTarget;
                const uniqueNames = Array.from(new Set(group.items.map((it) => it.name)));
                return (
                  <div key={group.id} className="m4-toolbar" style={{ justifyContent: 'space-between' }}>
                    <span>
                      • 疑似重复{M4_FAMILY_LABELS[group.family]}：
                      {group.items
                        .map((it) => `${it.name}${it.variant ? `（${it.variant}）` : ''} [${it.shotCodes.join(',')}]`)
                        .join(' / ')}
                    </span>
                    <div className="m4-toolbar">
                      {uniqueNames.length > 1 && (
                        <select
                          className="m4-input"
                          style={{ width: 'auto' }}
                          aria-label={`选择合并保留名称 ${group.id}`}
                          value={chosenName}
                          disabled={busy}
                          onChange={(e) => setGroupTargetById((prev) => ({ ...prev, [group.id]: e.target.value }))}
                        >
                          {uniqueNames.map((nm) => (
                            <option key={nm} value={nm}>
                              保留：{nm}
                            </option>
                          ))}
                        </select>
                      )}
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={busy}
                        onClick={() =>
                          mergeMaterialKeys(
                            group.items.map((it) => it.key),
                            group.family,
                            chosenName,
                            '',
                          )
                        }
                      >
                        合并为「{chosenName}」
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {allDraftShotCodes.length > 0 && (
            <div className="m4-batch-bar" aria-label="快速补充素材定义">
              <select
                className="m4-input"
                style={{ width: 'auto' }}
                aria-label="补充素材分类"
                value={addMatFamily}
                disabled={busy}
                onChange={(e) => setAddMatFamily(e.target.value as 'character' | 'scene' | 'prop')}
              >
                <option value="scene">场景</option>
                <option value="prop">道具</option>
                <option value="character">人物</option>
              </select>
              <input
                className="m4-input"
                style={{ maxWidth: 220 }}
                aria-label="补充素材名称"
                placeholder={`输入要补充的${M4_FAMILY_LABELS[addMatFamily]}名称（如：江南石桥 / 油纸伞）`}
                value={addMatName}
                disabled={busy}
                onChange={(e) => setAddMatName(e.target.value)}
              />
              <span className="m4-footer-note">
                {addMatShotCodes.length === 0 ? `默认应用至全部 ${allDraftShotCodes.length} 镜` : `已选 ${addMatShotCodes.length} 镜`}
              </span>
              <button
                type="button"
                className="btn-secondary"
                disabled={busy || !addMatName.trim()}
                onClick={handleAddMaterialToShots}
              >
                + 补充素材到分镜
              </button>
            </div>
          )}

          <div className="m4-batch-bar">
            <span className="m4-footer-note">
              手动合并：勾选 2 项及以上同类素材后合并为同一实体（已选 {selectedMaterialItems.length} 项）
            </span>
            <input
              className="m4-input"
              style={{ maxWidth: 220 }}
              aria-label="合并后的统一素材名称"
              placeholder={selectedMaterialItems[0]?.name ? `默认保留：${selectedMaterialItems[0].name}` : '输入合并后的统一名称'}
              value={mergeTargetName}
              disabled={busy || !canMergeSelected}
              onChange={(e) => setMergeTargetName(e.target.value)}
            />
            <button
              type="button"
              className="btn-secondary"
              disabled={busy || !canMergeSelected}
              onClick={() => {
                if (!canMergeSelected) return;
                const fam = selectedMaterialItems[0].family;
                const target = mergeTargetName.trim() || selectedMaterialItems[0].name;
                mergeMaterialKeys(
                  selectedMaterialItems.map((it) => it.key),
                  fam,
                  target,
                  '',
                );
                setMergeTargetName('');
              }}
            >
              合并所选为同一素材
            </button>
            {selectedMaterialItems.length >= 2 && selectedFamilies.size > 1 && (
              <span className="m4-badge warn">仅支持合并同一分类（人物/场景/道具）的素材</span>
            )}
          </div>

          <div className="m4-toolbar">
            {materialReviewItems.map((item) => {
              const checked = selectedMaterialKeys.includes(item.key);
              const isInDup = duplicateGroups.some((g) => g.items.some((gi) => gi.key === item.key));
              return (
                <span key={item.key} className={`m4-badge ${isInDup ? 'warn' : ''}`}>
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={busy}
                    aria-label={`选择复核素材 ${item.name}${item.variant ? `（${item.variant}）` : ''}`}
                    onChange={(e) => {
                      const nextChecked = e.target.checked;
                      setSelectedMaterialKeys((prev) =>
                        nextChecked ? [...prev, item.key] : prev.filter((k) => k !== item.key),
                      );
                    }}
                  />
                  <span>
                    [{M4_FAMILY_LABELS[item.family]}] {item.name}
                    {item.variant ? `（${item.variant}）` : ''} · {item.shotCodes.length} 镜
                  </span>
                  <button
                    type="button"
                    className="m4-chip-x"
                    disabled={busy}
                    aria-label={`从全部分镜移除 ${item.name}${item.variant ? `（${item.variant}）` : ''}`}
                    onClick={() => removeMaterialKeyFromAllShots(item)}
                  >
                    ×
                  </button>
                </span>
              );
            })}
          </div>
        </div>
      )}

      <div className="m4-footer-bar">
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <label className="m4-footer-note">
            <input type="checkbox" checked={ackDeviation} onChange={(e) => setAckDeviation(e.target.checked)} /> 如有分集总时长偏差，按各镜实际时长之和冻结
          </label>
          {hasSourcePrompts && (
            <label className="m4-footer-note">
              <input
                type="checkbox"
                checked={prefillPromptDrafts}
                disabled={busy}
                onChange={(e) => setPrefillPromptDrafts(e.target.checked)}
              />{' '}
              确认后自动将原文提示词预填至 ③ 阶段草稿（不覆盖已有内容）
            </label>
          )}
        </div>
        <div className="m4-toolbar">
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => void handleSaveDraft()}>
            保存草稿
          </button>
          <button
            type="button"
            className={stage?.done ? 'btn-secondary' : 'btn-primary'}
            disabled={busy || payload.episodes.length === 0}
            onClick={() => void handleConfirm()}
          >
            {stage?.done ? '重新冻结分镜计划' : '确认并冻结分镜计划'}
          </button>
          {stage?.done && (
            <button type="button" className="btn-primary" onClick={onNextStage}>
              下一步：素材生成
            </button>
          )}
        </div>
      </div>
    </section>
  );
}
