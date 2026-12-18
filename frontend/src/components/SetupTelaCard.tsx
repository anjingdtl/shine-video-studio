import { useState } from 'react';
import { api, json } from '../api';

export type TelaCapabilityItem = {
  available: boolean;
  status: string;
  blockers?: Array<{ code?: string; detail?: string; missing_weights?: string[] }>;
  missing_bytes?: number;
};

export type TelaReadiness = {
  bound: boolean;
  status: string;
  available: boolean;
  binary: {
    executable_path: string;
    install_dir?: string | null;
    version?: string | null;
    abi_version?: number | null;
    binary_sha256?: string | null;
    cuda_toolkit?: string | null;
    gpu_name?: string | null;
    gpu_cc?: number | null;
    gpu_ok?: boolean;
    text_quant?: string | null;
    checked_at?: string | null;
    bound_at?: string | null;
  } | null;
  comfy_models_root?: string | null;
  capabilities?: {
    post_upscale?: TelaCapabilityItem;
    ref2va_independent?: TelaCapabilityItem;
    continuity?: TelaCapabilityItem;
    mv?: TelaCapabilityItem;
  };
  reused_weights?: {
    relayvsr?: Record<string, { filename: string; label: string; size_matches?: boolean }>;
    h3?: Record<string, { filename: string; label: string; size_matches?: boolean }>;
  };
  missing_weights?: {
    relayvsr?: Array<{ filename: string; label: string }>;
    h3?: Array<{ filename: string; label: string }>;
  };
  blockers?: Array<{ code?: string; detail?: string }>;
};

type Props = {
  tela: TelaReadiness | null | undefined;
  onChanged: () => void;
};

export function SetupTelaCard({ tela, onChanged }: Props) {
  const [pathInput, setPathInput] = useState(tela?.binary?.install_dir || tela?.binary?.executable_path || '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function bind(targetPath?: string) {
    const raw = (targetPath ?? pathInput).trim();
    if (!raw) {
      setError('请输入本机 Tela 安装目录或 tela.exe 路径。');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await api<TelaReadiness>('/setup/tela/bind', json('POST', { path: raw }));
      setPathInput(res.binary?.install_dir || res.binary?.executable_path || raw);
      setNotice(`已绑定 Tela v${res.binary?.version ?? '未知'}，只读复用现有模型权重。`);
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function unbind() {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await api<TelaReadiness>('/setup/tela/bind', { method: 'DELETE' });
      setNotice('已解除 Tela 绑定，所有生产与超分保持默认 ComfyUI。');
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function prepareContinuity() {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await api<TelaReadiness>('/setup/tela/prepare-continuity', { method: 'POST' });
      setNotice(res.capabilities?.continuity?.available
        ? '已整备 Mie-Tela 原始尾段接续与 MV 母带驱动，不改变默认引擎。'
        : res.capabilities?.continuity?.blockers?.[0]?.detail || '已安装，尚需检查 H3 图宿主。');
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const bound = Boolean(tela?.bound);
  const caps = tela?.capabilities;
  const reusedRelay = Object.values(tela?.reused_weights?.relayvsr ?? {});
  const reusedH3 = Object.values(tela?.reused_weights?.h3 ?? {});

  return (
    <div className="setup-card setup-tela-card" style={{ marginTop: 14, padding: 14, borderRadius: 10, border: '1px solid var(--border, #333)' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <div>
          <strong>可选本地推理后端 · Tela</strong>
          <span style={{ marginLeft: 8, fontSize: '0.85em', opacity: 0.8 }}>
            {bound
              ? `已绑定 v${tela?.binary?.version ?? '—'}${tela?.binary?.cuda_toolkit ? ` (CUDA ${tela.binary.cuda_toolkit})` : ''}`
              : '未绑定（可选，不影响默认 ComfyUI）'}
          </span>
        </div>
        {bound && (
          <div style={{ display: 'flex', gap: 6 }}>
            <button type="button" disabled={busy} onClick={() => void bind(tela?.binary?.executable_path)}>
              重新核验
            </button>
            <button type="button" disabled={busy} onClick={() => void unbind()}>
              解除绑定
            </button>
          </div>
        )}
      </div>

      <p style={{ margin: '6px 0 8px', fontSize: '0.9em', opacity: 0.85 }}>
        ComfyUI 是默认出镜引擎。绑定已解压的 Tela 后可复用本机权重；需要接拍或 MV，再整备可选的 Mie-Tela。
      </p>

      <div className="row" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <input
          type="text"
          aria-label="Tela 安装目录或 tela.exe 路径"
          placeholder="输入本机 Tela 解压目录或 bin/tela.exe 路径"
          value={pathInput}
          onChange={(e) => setPathInput(e.target.value)}
          style={{ flex: '1 1 320px' }}
          disabled={busy}
        />
        <button type="button" className="btn-primary" disabled={busy} onClick={() => void bind()}>
          {busy ? '核验中…' : bound ? '更新绑定' : '核验并绑定'}
        </button>
      </div>

      {notice && <p role="status" style={{ marginTop: 8 }}>{notice}</p>}
      {error && <p role="alert" style={{ marginTop: 8 }}>{error}</p>}

      {bound && (
        <div style={{ marginTop: 10, fontSize: '0.88em', display: 'grid', gap: 6 }}>
          <div>
            GPU 诊断：{tela?.binary?.gpu_name || '未知'}
            {tela?.binary?.gpu_cc ? ` (sm_${tela.binary.gpu_cc})` : ''} · {tela?.binary?.gpu_ok ? '通过' : '未通过'}
            {' · '}只读复用权重：RelayVSR {reusedRelay.length}/2，H3 {reusedH3.length}/4
          </div>
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            <li>
              <b>验收后 RelayVSR X2 超分</b>：{caps?.post_upscale?.available ? '已就绪' : '未就绪'}
              {!caps?.post_upscale?.available && caps?.post_upscale?.blockers?.[0]?.detail
                ? `（${caps.post_upscale.blockers[0].detail}）` : ''}
            </li>
            <li>
              <b>四阶 / 七阶独立 Ref2VA 镜头</b>：{caps?.ref2va_independent?.available ? '已就绪（native20）' : '未就绪'}
              {!caps?.ref2va_independent?.available && caps?.ref2va_independent?.blockers?.[0]?.detail
                ? `（${caps.ref2va_independent.blockers[0].detail}）` : ''}
            </li>
            <li>
              <b>钉住续写与 MV</b>：{caps?.continuity?.available ? '已就绪 · Mie-Tela' : '待整备'}
              {!caps?.continuity?.available && caps?.continuity?.blockers?.[0]?.detail && (
                <span> · {caps.continuity.blockers[0].detail}</span>
              )}
              {caps?.continuity?.blockers?.[0]?.code === 'TELA_MIE_PACKAGE_REQUIRED' && (
                <button type="button" className="btn-secondary" disabled={busy} style={{ marginLeft: 8 }}
                  onClick={() => void prepareContinuity()}>
                  整备 Tela 接续
                </button>
              )}
            </li>
          </ul>
        </div>
      )}
    </div>
  );
}
