import { useCallback, useEffect, useState } from 'react';
import { API, api, json } from '../api';

type Profile = 'qhd_fit' | 'x2';
type PostBackend = 'comfyui' | 'tela';
type BackendInfo = {
  backend: PostBackend;
  label: string;
  available: boolean;
  status: string;
  bound?: boolean;
  version?: string | null;
  blockers?: Array<{ code?: string; detail?: string }>;
};
type Order = {
  id: string;
  status: 'PENDING' | 'RUNNING' | 'FAILED' | 'NEEDS_REVIEW' | 'CANCELLED' | 'DELIVERED';
  backend?: PostBackend;
  completed: number; total: number; current: number | null;
  geometry: { profile: Profile; delivery_width: number; delivery_height: number;
    native_model_width: number; native_model_height: number; final_fit: 'none' | 'up' | 'down' };
  video: {width: number; height: number};
  error: string | null; error_code: string | null; can_cancel: boolean; can_retry: boolean;
  receipt: {sha256: string} | null;
};
type History = {
  available: boolean;
  default_backend?: PostBackend;
  backends?: Record<PostBackend, BackendInfo>;
  orders: Order[];
};
type Props = {
  projectId: string; deliveryId: string; sha256: string; originalUrl: string;
  mode: 'director7' | 'manual4' | 'mv'; accepted?: boolean;
};
const labels = { PENDING: '排队中', RUNNING: '正在高清化', FAILED: '未完成', NEEDS_REVIEW: '待核对',
  CANCELLED: '已取消', DELIVERED: '高清版已完成' };
const backendLabels: Record<PostBackend, string> = { comfyui: 'ComfyUI', tela: 'Tela' };

export function PostEnhancementPanel(props: Props) {
  return <Panel key={props.projectId + ':' + props.deliveryId + ':' + props.sha256} {...props} />;
}

function Panel({ projectId, deliveryId, originalUrl, sha256, mode, accepted }: Props) {
  const [open, setOpen] = useState(false);
  const [profile, setProfile] = useState<Profile>('qhd_fit');
  const [backend, setBackend] = useState<PostBackend>('comfyui');
  const [history, setHistory] = useState<History>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const path = '/platform/projects/' + encodeURIComponent(projectId) + '/post-enhancement-orders';
  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      const data = await api<History>(path + '?source_delivery_id=' + encodeURIComponent(deliveryId), { signal });
      if (!signal?.aborted) setHistory(data);
    } catch (e) {
      if (!signal?.aborted) setError(e instanceof Error ? e.message : String(e));
    }
  }, [path, deliveryId]);
  const pending = history?.orders.some(o => o.can_cancel || o.current != null);
  useEffect(() => {
    if (!open || busy) return;
    const controller = new AbortController();
    void refresh(controller.signal);
    const timer = pending ? window.setInterval(() => void refresh(controller.signal), 5000) : undefined;
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [open, refresh, pending, busy]);
  const selectedBackendInfo = history?.backends?.[backend];
  const canStartWithSelected = history
    ? (selectedBackendInfo ? selectedBackendInfo.available : history.available)
    : false;
  async function act(route = '') {
    setBusy(true);
    setError('');
    try {
      await api(path + route, json('POST', route ? {} : {
        source_delivery_id: deliveryId,
        expected_source_sha256: sha256,
        target_profile: profile,
        ...(backend === 'tela' ? { backend: 'tela' } : {}),
        accept_mv: mode === 'mv',
      }));
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }
  return <details className="post-enhancement" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary style={{cursor: 'pointer'}}>后期高清化 · 保留原版</summary>
    {open && <>
      <p>只增强这一版的画面（RelayVSR 2X 保真增强，非 H3 重建）。剪辑、原声和原版都不变，关闭页面后仍可继续。</p>
      <small>先按原比例放大 2 倍。选择 2K 时再等比适配横屏或竖屏，不裁画面；不足的部分采用插值放大。</small>
      {!accepted && mode !== 'mv' ? <p>请先在本页观看并验收原版。</p> :
        history && !history.available ?
          <p>保真高清尚未就绪。<a href="#setup">前往基础配置整备 RelayVSR</a></p> :
          <div className="row" style={{flexWrap: 'wrap', gap: 8}}>
            <label>输出尺寸 <select value={profile} onChange={e => setProfile(e.target.value as Profile)}>
              <option value="qhd_fit">2K · QHD 内按原比例适配</option>
              <option value="x2">原比例 2 倍</option>
            </select></label>
            {history?.backends && (
              <label>执行引擎 <select aria-label="超分执行引擎" value={backend} onChange={e => setBackend(e.target.value as PostBackend)}>
                <option value="comfyui">
                  ComfyUI（默认）{history.backends.comfyui?.available ? '' : ' · 未就绪'}
                </option>
                <option value="tela">
                  Tela 本地推理{history.backends.tela?.version ? ` v${history.backends.tela.version}` : ''}{history.backends.tela?.available ? '' : ' · 未就绪'}
                </option>
              </select></label>
            )}
            <button type="button" className="btn-primary" disabled={!history || busy || !sha256 || !canStartWithSelected}
              onClick={() => void act()}>{mode === 'mv' ? '验收并高清化' : '开始高清化'}</button>
          </div>}
      {selectedBackendInfo && !selectedBackendInfo.available && (
        <small role="note">
          当前所选 {backendLabels[backend]} 暂不可用：{selectedBackendInfo.blockers?.[0]?.detail ?? '请前往基础配置核对。'}
        </small>
      )}
      {error && <p role="alert">{error} <button type="button" onClick={() => {setError(''); void refresh();}}>刷新记录</button></p>}
      {history?.orders.map(o => {
        const g = o.geometry;
        const orderBackend: PostBackend = o.backend === 'tela' ? 'tela' : 'comfyui';
        const media = API + path + '/' + o.id + '/media';
        return <div key={o.id} style={{paddingBlock: '0.7rem'}}>
          <strong>{labels[o.status]} · {backendLabels[orderBackend]} · {g.profile === 'x2' ? '原比例 2 倍' : '2K 适配'} · {g.delivery_width} × {g.delivery_height}</strong>
          <p>原版 {o.video.width} × {o.video.height} → 保真增强 {g.native_model_width} × {g.native_model_height}
            {g.final_fit === 'up' ? '，再等比例插值放大' : g.final_fit === 'down' ? '，再等比例缩小' : ''}</p>
          {!o.receipt && <div role="status">已完成 {o.completed}/{o.total} 段
            {o.current != null && (o.status === 'CANCELLED' ? '，当前段安全收尾中' : '，正在处理第 ' + o.current + ' 段')}
            {o.error && <p>{o.error}（{o.error_code}）</p>}
          </div>}
          <div className="row">
            {o.can_cancel && <button type="button" disabled={busy} onClick={() => void act('/' + o.id + '/cancel')}>取消后续处理</button>}
            {o.can_retry && <button type="button" disabled={busy} onClick={() => void act('/' + o.id + '/retry')}>继续未完成的部分</button>}
            {o.receipt && <>
              <a href={media + '?download=true'}>下载高清版</a>
              <button type="button" disabled={busy} onClick={() => void act('/' + o.id + '/reveal')}>打开高清版文件夹</button>
            </>}
          </div>
          {o.receipt && <details><summary>对比播放 · 原版与高清版</summary>
            <div style={{display:'grid',gridTemplateColumns:'1fr 1fr',gap:8}}>
              <video aria-label="原版" src={originalUrl} controls preload="none" style={{width:'100%'}} />
              <video aria-label="高清版" src={media} controls preload="none" style={{width:'100%'}} />
            </div><small>若浏览器不支持母带格式，请下载后用本机播放器查看。</small>
          </details>}
        </div>;
      })}
    </>}
  </details>;
}
