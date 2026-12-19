import { useEffect, useRef, useState } from 'react';
import { api, json } from '../api';
import type { SetupCapability, SetupSummary } from '../components/SetupEnvironmentStatus';
import { mvApi, type MVDanceChoices, type MVDancePlan, type MVDancePreset, type MVDanceProposal, type MVOverview } from './api';

const PRESETS: Array<[MVDancePreset, string]> = [
  ['none', '仅编舞（不挂动作模型）'],
  ['mv_dance_v1_groove', '舞感 0.85'],
  ['mv_dance_v1_beat', '卡点 0.80'],
  ['mv_dance_v1_combo', '舞感 0.85 ＋ 卡点 0.80'],
  ['inherit', '保留原全片动作设置'],
];
const MOVES: Record<MVDancePlan['move'], string> = {
  groove: '屈膝律动', step_touch: '侧步回点', sweep: '移重摆臂',
  quarter_turn: '转身回正', side_travel: '侧向移动', resolve: '收势',
};
const SUPPORT = { left: '左脚', right: '右脚', neutral: '承接自然站姿' };
type DanceSetupSummary = Omit<SetupSummary, 'capabilities'> & {
  capabilities: Record<string, SetupCapability>;
};
const CAPABILITIES = [
  { key: 'mv_dance_groove', title: '舞感模型' },
  { key: 'mv_dance_beat', title: '卡点模型' },
] as const;

export function mvDanceLabel(selection?: string, plan?: MVDancePlan): string | null {
  if (!plan) return null;
  const name = PRESETS.find(([value]) => value === selection)?.[1];
  return [name || '仅编舞', plan.video_asset_id ? '跟舞·无参考声音' : null].filter(Boolean).join(' · ');
}

export function dancePresetLabel(key?: string | null): string | undefined {
  return key?.startsWith('mv_dance_v1_') ? PRESETS.find(([value]) => value === key)?.[1] : undefined;
}

function errorText(err: unknown) {
  return err instanceof Error ? err.message : String(err);
}

export function MVDanceDirector({ projectId, overview, dirty, currentSegmentKey, onAdopted }: {
  projectId: string; overview: MVOverview; dirty: boolean;
  currentSegmentKey?: string;
  onAdopted: (overview: MVOverview, message: string) => void;
}) {
  const timeline = overview.timeline;
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);
  const [chosen, setChosen] = useState<string[] | null>(null);
  const [rangeStart, setRangeStart] = useState('');
  const [rangeEnd, setRangeEnd] = useState('');
  const [style, setStyle] = useState<MVDanceChoices['style']>('pop');
  const [intensity, setIntensity] = useState<MVDanceChoices['intensity']>('moderate');
  const [formation, setFormation] = useState<MVDanceChoices['formation']>('single');
  const [useLlm, setUseLlm] = useState(false);
  const [preset, setPreset] = useState<MVDancePreset>('none');
  const [video, setVideo] = useState('');
  const [videoOffset, setVideoOffset] = useState(0);
  const [videoLength, setVideoLength] = useState(4);
  const [preview, setPreview] = useState<MVDanceProposal | null>(null);
  const [skipped, setSkipped] = useState<string[]>([]);
  const [rowMoves, setRowMoves] = useState<Record<string, MVDancePlan['move']>>({});
  const [rowPresets, setRowPresets] = useState<Record<string, MVDancePreset>>({});
  const [resources, setResources] = useState<DanceSetupSummary | null>(null);
  const [checking, setChecking] = useState(false);
  const [install, setInstall] = useState(false);
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const [lastAdoption, setLastAdoption] = useState<string | undefined>(
    timeline?.source_kind === 'dance_adopted' ? timeline.id : undefined,
  );
  const available = timeline?.segments.filter(row => !row.locked_by_user && row.performance_mode !== 'plate') ?? [];
  const selected = available.filter(row => (chosen === null ? true : chosen.includes(row.segment_key)));
  const withDance = selected.filter(row => row.performance_plan?.dance_director);
  const adoptedCount = available.filter(row => row.performance_plan?.dance_director).length;
  const rate = overview.master?.sample_rate ?? 1;
  const samples = overview.master?.decoded_samples ?? 0;
  const start = rangeStart === '' ? 0 : Math.round(Number(rangeStart) * rate);
  const end = rangeEnd === '' ? samples : Math.round(Number(rangeEnd) * rate);
  const intersects = (row: typeof available[number], from: number, to: number) =>
    row.start_sample < to && row.end_sample > from;
  const selectTimeRange = start >= 0 && end > start && end <= samples
    ? available.filter(row => intersects(row, start, end)).map(row => row.segment_key) : [];
  const confirmedVocal = timeline?.music_performance?.master_sha256 === overview.master?.sha256
    ? timeline?.music_performance?.vocal_spans : undefined;
  const instrumental = available.filter(row => confirmedVocal?.some(span =>
    span.vocal_role === 'instrumental' && !span.uncertainty_reason && intersects(row, span.start_sample, span.end_sample),
  ));
  const videoChoice = overview.references.find(r => r.id === video && r.family === 'video');
  const needsModel = preset !== 'none' && preset !== 'inherit';
  const status = preview && (
    preview.expected_revision_no !== timeline?.revision_no || preview.expected_master_sha256 !== overview.master?.sha256
  );
  const mastersAgree = !!timeline && !!overview.master;
  const blocked = dirty || busy || !mastersAgree;
  const chooseScope = (scope: string[] | null) => {
    setChosen(scope);
    // A preview is for its original set. A scope change never silently adopts it.
    setPreview(null);
  };
  const choose = (member: string, checked: boolean) => {
    const keys = selected.map(s => s.segment_key).filter(key => key !== member);
    chooseScope(checked ? [...keys, member] : keys);
  };

  const refreshModels = async () => {
    setChecking(true);
    setProblem('');
    try {
      const next = await api<DanceSetupSummary>('/setup/summary?include_mv_dance=true');
      setResources(next);
      setInstall(next.preparation?.status === 'QUEUED' || next.preparation?.status === 'RUNNING');
    } catch (error) {
      setProblem(errorText(error));
    } finally {
      setChecking(false);
    }
  };

  const prepareModel = async (capability: typeof CAPABILITIES[number]['key']) => {
    setInstall(true);
    setProblem('');
    try {
      await api('/setup/prepare/execute', json('POST', {
        project_id: projectId, capabilities: [capability], verify_runtime: false, deep_scan: false,
      }));
      await refreshModels();
    } catch (error) {
      setInstall(false);
      setProblem(errorText(error));
    }
  };

  const propose = async () => {
    if (blocked || !selected.length) return;
    setProblem('');
    setBusy(true);
    try {
      const reply = await mvApi.proposeTimeline(projectId, {
        use_llm: useLlm, dance_segment_keys: selected.map(r => r.segment_key),
        dance_choices: {
          style, intensity, formation,
          ...(videoChoice ? { video_asset_id: videoChoice.id, video_start_ms: Math.round(videoOffset * 1000),
            video_length_ms: Math.round(videoLength * 1000) } : {}),
        },
      });
      if (!reply.dance_director) throw new Error('没有收到有效的编舞建议。');
      setPreview(reply.dance_director);
      setSkipped([]);
      setRowMoves({});
      setRowPresets({});
    } catch (error) {
      setProblem(errorText(error));
    } finally {
      setBusy(false);
    }
  };

  const change = async (action: 'adopt' | 'stop' | 'undo', inherit = false) => {
    if (blocked || !timeline || !overview.master) return;
    const rows = preview?.rows.filter(r => !skipped.includes(r.segment_key)) ?? [];
    if (action === 'adopt' && (!preview || status || !rows.length)) return;
    setBusy(true);
    setProblem('');
    try {
      const response = await mvApi.applyDance(projectId, {
        expected_revision_no: action === 'adopt' ? preview!.expected_revision_no : timeline.revision_no,
        expected_master_sha256: action === 'adopt' ? preview!.expected_master_sha256 : overview.master.sha256,
        source_analysis_id: action === 'adopt' ? preview?.source_analysis_id : undefined,
        ...(action === 'undo' ? { undo_revision_id: lastAdoption ?? overview.dance_undo_revision_id ?? undefined } : {
          changes: action === 'stop' ? withDance.map(r => ({
            segment_key: r.segment_key, plan: null, preset: inherit ? 'inherit' : 'none',
          })) : rows.map(r => ({
            segment_key: r.segment_key,
            plan: rowMoves[r.segment_key] ? { ...r.plan, move: rowMoves[r.segment_key], source: 'local' } : r.plan,
            preset: rowPresets[r.segment_key] ?? preset,
          })),
        }),
      });
      if (!live.current) return;
      if (action === 'adopt' && response.changed_segment_keys.length) setLastAdoption(response.timeline_revision_id);
      if (action === 'undo') setLastAdoption(undefined);
      setPreview(null);
      onAdopted(response.overview, response.changed_segment_keys.length
        ? `已更新 ${response.changed_segment_keys.length} 段，时间轴 v${response.revision_no}；母带与声部分工未改。${response.preserved_segment_keys.length ? '保留了已锁定或较新的编辑。' : ''}`
        : response.preserved_segment_keys.length ? '保留了已锁定或较新的编辑，没有覆盖。' : '选择没有变化，未重复创建时间轴。');
    } catch (error) {
      setProblem(errorText(error));
    } finally {
      setBusy(false);
    }
  };

  return <details className="mv-card mv-dance-director">
    <summary><strong>舞蹈导演</strong> · {adoptedCount ? `已采用 ${adoptedCount} 段` : '可选，默认关闭'}</summary>
    <p className="mv-subtitle">要做唱跳或跟舞再打开。先看建议，再采用需要的段落；不重排歌曲、不动母带，也不替换歌手或拍摄档。</p>
    {!mastersAgree ? <p>先导入歌曲并完成普通排片。</p> : <>
      {dirty && <p role="status">还有未保存的段落编辑，请先用本页原有「保存时间轴」。</p>}
      <fieldset disabled={busy}>
        <legend>给哪些片段编舞</legend>
        <div className="mv-row">
          <button type="button" className="btn-text" disabled={!available.length} onClick={() => chooseScope(null)}>全选可编舞段</button>
          {currentSegmentKey && available.some(row => row.segment_key === currentSegmentKey) &&
            <button type="button" className="btn-text" onClick={() => chooseScope([currentSegmentKey])}>只选正在编辑的段</button>}
          {instrumental.length > 0 && <button type="button" className="btn-text"
            onClick={() => chooseScope(instrumental.map(row => row.segment_key))}>选择已确认间奏所在段</button>}
          <small>已选 {selected.length} 段</small>
        </div>
        <div className="mv-row mv-dance-range">
          {available.map(r => <label key={r.segment_key}>
            <input type="checkbox" checked={selected.some(s => s.segment_key === r.segment_key)}
              onChange={event => choose(r.segment_key, event.target.checked)} />
            第 {r.ordinal} 段
          </label>)}
        </div>
        <details className="mv-dance-resources">
          <summary>按歌曲时间选段</summary>
          <div className="mv-form-grid">
            <label className="mv-field">选段起点（秒）<input type="number" min={0} step="any" placeholder="歌曲开头"
              value={rangeStart} onChange={event => setRangeStart(event.target.value)} /></label>
            <label className="mv-field">选段终点（秒）<input type="number" min={0} step="any" placeholder="歌曲末尾"
              value={rangeEnd} onChange={event => setRangeEnd(event.target.value)} /></label>
          </div>
          <small>选中与这段时间相交的完整镜头，不会自动切开时间轴。没有明确标记的副歌，可直接用时间选。</small>
          <button type="button" className="btn-text" disabled={!selectTimeRange.length}
            onClick={() => chooseScope(selectTimeRange)}>选中时间范围内的段落</button>
        </details>
        {timeline!.segments.length !== available.length && <small>已锁定及空镜不进入编舞。</small>}
      </fieldset>
      <div className="mv-form-grid">
        <label className="mv-field">编舞风格<select value={style} onChange={e => setStyle(e.target.value as MVDanceChoices['style'])}>
          <option value="pop">流行唱跳</option><option value="urban">街舞律动</option><option value="lyrical">抒情舞步</option>
        </select></label>
        <label className="mv-field">动作量<select value={intensity} onChange={e => setIntensity(e.target.value as MVDanceChoices['intensity'])}>
          <option value="gentle">轻柔</option><option value="moderate">适中</option><option value="strong">有力</option>
        </select></label>
        <label className="mv-field">演出动作<select value={formation} onChange={e => setFormation(e.target.value as MVDanceChoices['formation'])}>
          <option value="single">主角编舞</option><option value="together">现有演员同跳</option>
        </select></label>
        <label className="mv-field">舞蹈模型<select value={preset} onChange={e => setPreset(e.target.value as MVDancePreset)}>
          {PRESETS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select></label>
        <label className="mv-field">动作视频（可选）<select value={video} onChange={e => setVideo(e.target.value)}>
          <option value="">不用参考视频</option>
          {overview.references.filter(r => r.family === 'video').map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
        </select></label>
        {videoChoice && <>
          <label className="mv-field">从视频第几秒开始<input type="number" min={0} max={3600} step={0.1} value={videoOffset}
            onChange={e => setVideoOffset(Number(e.target.value))} /></label>
          <label className="mv-field">每段取几秒<input type="number" min={1} max={8} step={0.1} value={videoLength}
            onChange={e => setVideoLength(Number(e.target.value))} /></label>
          <video className="mv-dance-video" src={videoChoice.media_url} controls muted preload="metadata"
            aria-label="动作参考视频（仅看动作）" />
        </>}
      </div>
      <p>{needsModel || videoChoice
        ? '动作模型和跟舞优先使用 ComfyUI PDD8。Pika6 和 Tela 选仅编舞；工作台不会自动替你换档。'
        : '仅编舞不需要额外权重。PDD8、Pika6、Tela 可继续使用各自原有的锁音和接续。'}</p>
      {(preset === 'mv_dance_v1_groove' || preset === 'mv_dance_v1_combo') &&
        <p className="mv-advisory warn">舞感增强可能带入伴舞或改变服装。单人作品先试短段；怕变人时优先仅编舞。</p>}
      <label className="mv-row"><input type="checkbox" checked={useLlm}
        onChange={e => setUseLlm(e.target.checked)} /> 优先让本机文本模型出动作建议（不可用时按本机规则编排）</label>
      <div className="mv-row">
        <button type="button" className="btn-secondary" disabled={blocked || !selected.length} onClick={() => void propose()}>
          {busy && !preview ? '处理中…' : '预览选中段编舞'}
        </button>
      </div>
      {preview && <section aria-label="编舞预览">
        <p role="status">{status ? '排片已变，请重新预览。' :
          `${preview.rows.length} 段建议 · ${preview.rows.some(r => r.plan.source === 'llm') ? '本机文本模型' : '本机规则'} · 节拍是建议，不是精确卡点保证`}</p>
        {!preview.rows.length && <p>这次没有可编舞的段落。</p>}
        <small>接拍只承接已采用的上一段动作；未采用时按自然姿势衔接。</small>
        {preview.rows.map(row => <div className="mv-dance-preview" key={row.segment_key}>
          <label className="mv-row"><input type="checkbox" checked={!skipped.includes(row.segment_key)}
            onChange={e => setSkipped(e.target.checked ? skipped.filter(k => k !== row.segment_key) : [...skipped, row.segment_key])} />
            采用第 {row.ordinal} 段（{row.singing_preserved ? '演唱分工保持' : '保留原表演方式'}）</label>
          <div className="mv-form-grid">
            <label className="mv-field">第 {row.ordinal} 段动作<select value={rowMoves[row.segment_key] ?? row.plan.move}
              onChange={e => setRowMoves({ ...rowMoves, [row.segment_key]: e.target.value as MVDancePlan['move'] })}>
              {Object.entries(MOVES).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select></label>
            <label className="mv-field">第 {row.ordinal} 段模型<select value={rowPresets[row.segment_key] ?? preset}
              onChange={e => setRowPresets({ ...rowPresets, [row.segment_key]: e.target.value as MVDancePreset })}>
              {PRESETS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select></label>
            {row.plan.video_asset_id && <label className="mv-field">第 {row.ordinal} 段参考起点（秒）<input type="number"
              min={0} max={3600} step={0.1} value={(row.plan.video_start_ms ?? 0) / 1000}
              onChange={e => setPreview({ ...preview, rows: preview.rows.map(r => r.segment_key === row.segment_key
                ? { ...r, plan: { ...r.plan, video_start_ms: Math.round(Number(e.target.value) * 1000) } } : r) })} /></label>}
          </div>
          <small>入：{SUPPORT[row.plan.entry_support]}　出：{SUPPORT[row.plan.exit_support]}　
            {row.plan.accent_samples.length ? `${row.plan.accent_samples.length} 处候选重音` : '不强行指定拍点'}　
            {row.prior_motion ? `原动作：${row.prior_motion}。` : ''}
            {row.candidate_present ? '本段已拍，采用后原候选仍在，可能需重拍本段及接拍段。' : ''}</small>
          <details><summary>看原词与编舞建议{rowMoves[row.segment_key] ? '（动作已微调）' : ''}</summary>
            <p>{row.prompt_before || '原段未填表演词。'}</p>
            {rowMoves[row.segment_key] ? <p>已改选「{MOVES[rowMoves[row.segment_key]]}」。采用时会用所选动作和实际承接关系重写建议。</p>
              : <p>{row.prompt_after}</p>}
          </details>
        </div>)}
        <div className="mv-row">
          <button type="button" className="btn-primary" disabled={blocked || !!status || preview.rows.every(r => skipped.includes(r.segment_key))}
            onClick={() => void change('adopt')}>采用已勾选编舞</button>
          <button type="button" className="btn-text" onClick={() => setPreview(null)}>忽略建议</button>
        </div>
      </section>}
      {withDance.length > 0 && <div className="mv-row">
        <button type="button" className="btn-text" disabled={blocked} onClick={() => void change('stop')}>停止所选段增强</button>
        <button type="button" className="btn-text" disabled={blocked} onClick={() => void change('stop', true)}>移除编舞并恢复继承</button>
      </div>}
      {(lastAdoption || overview.dance_undo_revision_id) && <button type="button" className="btn-text" disabled={blocked}
        onClick={() => void change('undo')}>撤销最近一轮编舞</button>}
    </>}
    <details className="mv-dance-resources" onToggle={e => {
      if (e.currentTarget.open && !resources && !checking) void refreshModels();
    }}>
      <summary>舞蹈模型整备 · 按需下载</summary>
      <p>仅在需要模型时整备。已验证的同字节文件会复用；不开启舞蹈不会加载。</p>
      {CAPABILITIES.map(({ key, title }) => {
        const item = resources?.capabilities[key];
        const ready = item?.state === 'READY';
        return <div className="mv-row" key={key}>
          <span>{title} · {item?.two_step?.run?.label || item?.summary || '未读取'}</span>
          <button type="button" className="btn-secondary" disabled={checking || install || ready}
            onClick={() => void prepareModel(key)}>{ready ? '权重已就绪' : `整备${title}`}</button>
        </div>;
      })}
      <button type="button" className="btn-text" disabled={checking} onClick={() => void refreshModels()}>刷新模型整备</button>
      {install && <span role="status">原有整备任务正在运行，可以离开页面。</span>}
    </details>
    {problem && <p role="alert">{problem}</p>}
  </details>;
}
