import { useState } from 'react';

import { deriveM4VideoClip, type M4AssetVersion, type M4MaterialsState } from '../api/client';

export type M4VideoClipResult = {
  asset: M4AssetVersion;
  reused_source: boolean;
  reused_existing: boolean;
  state: M4MaterialsState;
};

type Props = {
  projectId: string;
  asset: M4AssetVersion;
  submitLabel?: string;
  onClose: () => void;
  onDone: (result: M4VideoClipResult) => void;
  onMessage?: (text: string, kind?: 'success' | 'error' | 'info') => void;
};

const MIN_SECONDS = 2;
const MAX_SECONDS = 15;

function formatTimecode(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return '—';
  const mins = Math.floor(seconds / 60);
  const secs = seconds - mins * 60;
  return `${String(mins).padStart(2, '0')}:${secs.toFixed(3).padStart(6, '0')}`;
}

export function VideoClipDialog({ projectId, asset, submitLabel = '生成片段', onClose, onDone, onMessage }: Props) {
  const duration = typeof asset.duration_s === 'number' ? asset.duration_s : null;
  const sourceHasAudio = asset.provenance?.has_audio === true;
  const [startText, setStartText] = useState('0');
  const [endText, setEndText] = useState(duration !== null ? String(Number(duration.toFixed(2))) : '');
  const [keepAudio, setKeepAudio] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  const parseSeconds = (raw: string): number | null => {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    const value = Number(trimmed);
    return Number.isFinite(value) ? value : null;
  };

  const startS = parseSeconds(startText);
  const endS = parseSeconds(endText);
  const windowLength = startS !== null && endS !== null ? endS - startS : null;
  const lengthProblem =
    windowLength === null
      ? '请填写起止秒数。'
      : windowLength < MIN_SECONDS
        ? `片段时长 ${windowLength.toFixed(2)} 秒低于 H3 单条下限 ${MIN_SECONDS} 秒。`
        : windowLength > MAX_SECONDS
          ? `片段时长 ${windowLength.toFixed(2)} 秒超过 H3 单条上限 ${MAX_SECONDS} 秒。`
          : '';
  const canSubmit = !submitting && duration !== null && !lengthProblem;

  const handleSubmit = async () => {
    setSubmitting(true);
    setError('');
    try {
      const result = await deriveM4VideoClip(projectId, asset.id, {
        start_s: startS,
        end_s: endS,
        keep_audio: keepAudio,
      });
      onDone(result);
    } catch (err) {
      const text = err instanceof Error ? err.message : String(err);
      setError(text);
      onMessage?.(`裁剪视频参考失败：${text}`, 'error');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="m4-modal-backdrop"
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget && !submitting) onClose();
      }}
    >
      <div className="m4-modal-dialog m4-modal-compact" role="dialog" aria-modal="true" aria-label="裁剪视频参考">
        <div className="m4-ep-head">
          <strong>裁剪视频参考 · {asset.entity_name}</strong>
          <button type="button" className="btn-secondary m4-btn-sm" disabled={submitting} onClick={onClose}>
            关闭
          </button>
        </div>
        <p className="m4-panel-desc">
          生成的是一个新的不可变版本，源视频不会被改动。默认整段、默认静音；只有勾选「保留原声」时，
          该视频的原声才会作为音频参考送入 H3。
        </p>

        {asset.media_url && (
          <video
            controls
            preload="metadata"
            src={asset.media_url}
            style={{ width: '100%', maxHeight: 260 }}
            aria-label={`${asset.entity_name} 源视频预览`}
          />
        )}

        <div className="m4-form-grid">
          <div className="m4-footer-note">
            源视频时长：{duration !== null ? `${duration.toFixed(2)} 秒` : '未探测到时长'}
            {' · '}
            原声：{sourceHasAudio ? '有' : '无'}
            {' · '}
            单条参考允许 {MIN_SECONDS}–{MAX_SECONDS} 秒
          </div>
          <label className="m4-source-field">
            起始秒（{formatTimecode(startS)}）
            <input
              className="m4-input"
              type="number"
              min={0}
              step={0.1}
              aria-label="片段起始秒"
              value={startText}
              disabled={submitting || duration === null}
              onChange={(e) => setStartText(e.target.value)}
            />
          </label>
          <label className="m4-source-field">
            结束秒（{formatTimecode(endS)}）
            <input
              className="m4-input"
              type="number"
              min={0}
              step={0.1}
              aria-label="片段结束秒"
              value={endText}
              disabled={submitting || duration === null}
              onChange={(e) => setEndText(e.target.value)}
            />
          </label>
          <label className="m4-req-check">
            <input
              type="checkbox"
              aria-label="保留原声"
              checked={keepAudio}
              disabled={submitting || !sourceHasAudio}
              onChange={(e) => setKeepAudio(e.target.checked)}
            />
            保留原声（作为音频参考送入 H3）
          </label>
          {!sourceHasAudio && (
            <div className="m4-footer-note">该源视频没有音轨，保留原声不可用。</div>
          )}
          {duration === null && (
            <div className="m4-error-box">源视频没有可探测的时长，无法裁剪；请重新上传可解码的视频文件。</div>
          )}
          {lengthProblem && duration !== null && <div className="m4-error-box">{lengthProblem}</div>}
          {error && <div className="m4-error-box">{error}</div>}
        </div>

        <div className="m4-toolbar">
          <button
            type="button"
            className="btn-secondary m4-btn-sm"
            disabled={submitting || duration === null}
            onClick={() => {
              setStartText('0');
              setEndText(duration !== null ? String(Number(duration.toFixed(2))) : '');
            }}
          >
            恢复整段
          </button>
          <button
            type="button"
            className="btn-primary"
            style={{ marginLeft: 'auto' }}
            disabled={!canSubmit}
            onClick={() => void handleSubmit()}
          >
            {submitting ? '正在处理…' : submitLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
