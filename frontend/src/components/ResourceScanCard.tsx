import { useCallback, useEffect, useState } from 'react';
import { FolderSearch, Loader2, RefreshCw, Trash2 } from 'lucide-react';
import { api, json } from '../api';
import { Meter } from './Meter';

type Coverage = Record<string, { status: string; directories_visited: number; unreadable: string[] }>;

type ScanReport = {
  status: string;
  message: string | null;
  directories: Array<{ id: string; path: string }>;
  queue_remaining: number;
  coverage: Coverage;
  coverage_complete: boolean;
  resources: {
    comfy_roots: Array<{ root: string }>;
    node_dirs: Array<{ path: string; component_id: string }>;
    workflows: Array<{ path: string }>;
    model_candidate_count: number;
  };
  capabilities: Record<string, { found: unknown[]; missing: unknown[] }>;
};

/** 跨盘查找已有模型：只读扫描已有文件，整备时自动复用、不重复下载。 */
export function ResourceScanCard() {
  const [report, setReport] = useState<ScanReport | null>(null);
  const [busy, setBusy] = useState('');
  const [note, setNote] = useState('');
  const [pasted, setPasted] = useState('');

  const load = useCallback(async () => {
    try { setReport(await api<ScanReport>('/setup/resource-scan')); } catch { /* 保持上次结果 */ }
  }, []);

  useEffect(() => { void load(); }, [load]);
  const scanning = report?.status === 'QUEUED' || report?.status === 'RUNNING';
  useEffect(() => {
    if (!scanning) return;
    const timer = window.setInterval(() => { void load(); }, 5000);
    return () => window.clearInterval(timer);
  }, [scanning, load]);

  async function startScan() {
    setBusy('scan'); setNote('');
    try {
      await api('/setup/resource-scan/start', json('POST', {}));
      await load();
    } catch (error) { setNote(error instanceof Error ? error.message : String(error)); }
    finally { setBusy(''); }
  }

  async function addDirectory(path: string) {
    setBusy('add'); setNote('');
    try {
      await api('/setup/search-directories', json('POST', { path }));
      setPasted('');
      await load();
    } catch (error) { setNote(error instanceof Error ? error.message : String(error)); }
    finally { setBusy(''); }
  }

  async function pickDirectory() {
    setBusy('pick'); setNote('');
    try {
      const picked = await api<{ available: boolean; cancelled: boolean; path: string | null; message?: string }>(
        '/setup/search-directories/select', json('POST', {}));
      if (picked.cancelled) return;
      if (!picked.path) { setNote(picked.message ?? '没有选到目录，请直接粘贴文件夹路径。'); return; }
      await addDirectory(picked.path);
    } catch (error) { setNote(error instanceof Error ? error.message : String(error)); }
    finally { setBusy(''); }
  }

  async function removeDirectory(id: string) {
    setBusy(id); setNote('');
    try {
      await api(`/setup/search-directories/${id}`, { method: 'DELETE' });
      await load();
    } catch (error) { setNote(error instanceof Error ? error.message : String(error)); }
    finally { setBusy(''); }
  }

  const coverageRows = Object.values(report?.coverage ?? {});
  const doneRoots = coverageRows.filter((row) => row.status === 'DONE').length;

  return <section className="setup-section-card resource-scan-card" id="resource-scan">
    <div className="setup-section-head">
      <div>
        <h3><FolderSearch size={15} /> 查找已有模型文件</h3>
        <p className="setup-section-desc">扫描其他磁盘或指定目录里已有的 ComfyUI 与模型，找到后直接复用、无需重复下载。</p>
      </div>
      <button type="button" className="btn-secondary" disabled={!!busy || scanning} onClick={() => void startScan()}>
        {scanning ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />}
        {scanning ? '正在查找' : '重新查找'}
      </button>
    </div>

    {report && <p className="run-hint" role="status" data-testid="resource-scan-status">
      {report.message ?? '尚未开始查找'}
      {coverageRows.length > 0 && ` · 已检查 ${doneRoots}/${coverageRows.length} 个位置`}
      {report.resources.comfy_roots.length > 0 && ` · 找到 ${report.resources.comfy_roots.length} 套 ComfyUI`}
      {report.resources.model_candidate_count > 0 && ` · ${report.resources.model_candidate_count} 个模型文件`}
    </p>}
    {scanning && <Meter value={doneRoots} max={coverageRows.length || 1}
      label="查找已有模型" count={`${doneRoots}/${coverageRows.length || 0}`} tone="busy" />}

    <div className="search-directories">
      {(report?.directories ?? []).length > 0 && <ul>
        {(report?.directories ?? []).map((row) => <li key={row.id}>
          <span>{row.path}</span>
          <button type="button" className="icon-button" aria-label={`删除检索目录 ${row.path}`}
            disabled={busy === row.id} onClick={() => void removeDirectory(row.id)}>
            <Trash2 size={13} />
          </button>
        </li>)}
      </ul>}
      <div className="setup-dir-input-row">
        <input value={pasted} onChange={(event) => setPasted(event.target.value)}
          placeholder="粘贴包含模型的文件夹路径，例如 E:\Models"
          onKeyDown={(event) => event.key === 'Enter' && pasted.trim() && void addDirectory(pasted.trim())} />
        <button type="button" className="btn-secondary" disabled={!!busy || !pasted.trim()}
          onClick={() => void addDirectory(pasted.trim())}>添加目录</button>
        <button type="button" className="btn-secondary" disabled={!!busy} onClick={() => void pickDirectory()}>
          {busy === 'pick' ? <Loader2 size={13} className="spin" /> : <FolderSearch size={13} />} 选择文件夹
        </button>
      </div>
    </div>
    {note && <p className="form-error" role="alert">{note}</p>}
  </section>;
}
