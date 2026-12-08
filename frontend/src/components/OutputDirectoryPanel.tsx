import { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, FolderTree, RefreshCw } from 'lucide-react';
import { api, json, startWorker } from '../api';

type Layout = { material: string; video: string; voice: string; material_center: string };

export type OutputDirectoryState = {
  root: string;
  default_root: string;
  custom: boolean;
  layout: Layout;
  projects: Array<{ project_id: string; title: string; folder: string }>;
  file_count: number;
  byte_size: number;
  free_gb: number;
  migration: { root?: string; started_at?: string; actor?: string } | null;
  blockers: string[];
  blocker_details?: {
    jobs: Array<{ id: string; status: string; project_title: string | null;
      project_id?: string; shot_name?: string | null; shot_id?: string | null }>;
    series: Array<{ id: string; status: string; project_title: string | null; project_id?: string }>;
    runs: Array<{ id: string; status: string; project_title: string | null; project_id?: string }>;
    library_tasks: Array<{ id: string; status: string }>;
  };
  worker_online?: boolean;
};

type MigrationResult = {
  root: string;
  custom: boolean;
  moved: number;
  copied: number;
  bytes_copied: number;
  deleted: number;
  kept: string[];
  missing?: Array<{ label: string; path: string; reason: string }>;
  missing_count?: number;
  duration_s: number;
};

function sizeText(bytes: number): string {
  if (!bytes) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
  return `${value.toFixed(value >= 10 || unit === 0 ? 0 : 1)} ${units[unit]}`;
}

/** 唯一的作品输出根目录：存放所有作品的素材、视频与音色。 */
export default function OutputDirectoryPanel() {
  const [state, setState] = useState<OutputDirectoryState | null>(null);
  const [path, setPath] = useState('');
  const [busy, setBusy] = useState(false);
  const [picking, setPicking] = useState(false);
  const [message, setMessage] = useState('');
  const [result, setResult] = useState<MigrationResult | null>(null);

  const load = useCallback(async () => {
    try {
      const value = await api<OutputDirectoryState>('/settings/output-directory');
      setState(value);
      setPath(value.custom ? value.root : '');
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error));
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  async function save(target: string | null) {
    setBusy(true);
    setMessage('');
    setResult(null);
    try {
      const value = await api<MigrationResult>('/settings/output-directory', {
        ...json('PUT', { path: target }),
      });
      setResult(value);
      setMessage(value.moved
        ? `已迁移 ${value.moved} 个文件到：${value.root}`
        : `输出目录已保存：${value.root}`);
      await load();
      window.dispatchEvent(new Event('shine-output-directory-changed'));
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error));
      await load();
    } finally {
      setBusy(false);
    }
  }

  async function choose() {
    setPicking(true);
    setMessage('');
    try {
      const picked = await api<{ available: boolean; cancelled: boolean; path: string | null; message: string }>(
        '/settings/output-directory/select', json('POST', {}),
      );
      if (picked.cancelled) { setMessage('已取消选择。'); return; }
      if (!picked.path) { setMessage(picked.message || '没有选择目录。'); return; }
      setPath(picked.path);
      if (!window.confirm(`将作品输出目录切换到：\n${picked.path}\n\n系统会先复制并核验已有文件，全部通过后再切换。继续？`)) {
        setMessage(`已填入 ${picked.path}，需要时再点击保存即可。`);
        return;
      }
      await save(picked.path);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error));
    } finally {
      setPicking(false);
    }
  }

  if (!state) {
    return <section className="setup-section-card" id="output-directory">
      <div className="setup-section-head">
        <h3><FolderTree size={15} /> 作品输出目录</h3>
      </div>
      <p className="setup-section-desc">{message || '正在读取输出目录…'}</p>
    </section>;
  }

  const layout = state.layout ?? { material: '素材', video: '视频', voice: '音色', material_center: '素材中心' };
  const blockers = state.blockers ?? [];
  const projects = state.projects ?? [];
  const folders = [...projects.map((project) => project.folder), layout.material_center];

  return <section className="setup-section-card" id="output-directory">
    <div className="setup-section-head">
      <h3><FolderTree size={15} /> 作品输出目录</h3>
      <span className="setup-dir-meta">{state.file_count ?? 0} 个文件 · {sizeText(state.byte_size ?? 0)} · 可用 {state.free_gb ?? 0} GB</span>
    </div>
    <p className="setup-section-desc">素材、镜头视频、成片和音色都按项目自动归档在此目录。</p>

    <div className="setup-dir-current">
      <code>{state.root}</code>
      <span className="chip">{state.custom ? '自定义' : '默认'}</span>
    </div>

    {folders.length > 0 && <div className="output-folder-preview">
      {folders.slice(0, 8).map((folder) => <span className="chip" key={folder}>{folder}</span>)}
      {folders.length > 8 && <span className="chip">…共 {folders.length} 个</span>}
    </div>}

    {state.migration && <div className="blocked-callout">
      <RefreshCw size={13} />
      <span>正在迁移文件到：{state.migration.root ?? state.root}，完成后自动恢复写入。</span>
    </div>}

    {blockers.length > 0 && <div className="blocked-callout">
      <RefreshCw size={13} />
      <span>现在还不能迁移：{blockers.join('；')}。</span>
      {state.worker_online === false && (
        <button type="button" className="btn-secondary" onClick={() => void (async () => {
          setMessage('');
          try {
            const res = await startWorker();
            setMessage(res.code ? `Worker 没能启动：${res.detail || res.code}` : 'Worker 已启动，等任务完成后即可迁移。');
            await load();
          } catch (error) {
            setMessage(error instanceof Error ? error.message : String(error));
          }
        })()}>启动 Worker，让任务继续完成</button>
      )}
      <ul className="blocker-details">
        {(state.blocker_details?.jobs ?? []).map((row) => (
          <li key={row.id}>
            镜头任务 {row.id.slice(0, 8)} · {row.status}
            {row.shot_name ? ` · 镜头「${row.shot_name}」` : ''}
            {row.project_title ? ` · 作品「${row.project_title}」` : ''}
          </li>
        ))}
        {(state.blocker_details?.series ?? []).map((row) => (
          <li key={row.id}>连拍任务 {row.id.slice(0, 8)} · {row.status}{row.project_title ? ` · 作品「${row.project_title}」` : ''}</li>
        ))}
        {(state.blocker_details?.runs ?? []).map((row) => (
          <li key={row.id}>整集生成 {row.id.slice(0, 8)} · {row.status}{row.project_title ? ` · 作品「${row.project_title}」` : ''}</li>
        ))}
        {(state.blocker_details?.library_tasks ?? []).map((row) => (
          <li key={row.id}>素材生成 {row.id.slice(0, 8)} · {row.status}</li>
        ))}
      </ul>
    </div>}

    <div className="setup-dir-input-row">
      <input aria-label="作品输出目录" value={path} placeholder={state.default_root}
        onChange={(event) => setPath(event.target.value)} />
      <button type="button" className="btn-primary" disabled={busy || picking || blockers.length > 0} onClick={() => void choose()}>
        <FolderTree size={13} /> {picking ? '等待选择…' : '选择目录'}
      </button>
      <button type="button" className="btn-secondary" disabled={busy || !path.trim() || blockers.length > 0}
        onClick={() => void save(path.trim())}>保存并迁移</button>
      {state.custom && <button type="button" className="btn-secondary" disabled={busy || blockers.length > 0}
        onClick={() => void save(null)}>
        恢复默认目录
      </button>}
    </div>

    {result && <p className="run-hint">
      已复制 {result.copied} 个文件（{sizeText(result.bytes_copied)}），用时 {result.duration_s} 秒
      {result.kept.length ? `；${result.kept.length} 个旧文件已保留` : ''}。
    </p>}
    {result && (result.missing_count ?? 0) > 0 && <div className="blocked-callout">
      <AlertTriangle size={13} />
      <span>
        有 {result.missing_count} 个历史文件的原文件已缺失，已跳过迁移：
        {(result.missing ?? []).slice(0, 3).map((row) => row.label).join('；')}
        {(result.missing_count ?? 0) > 3 ? ' 等' : ''}。
      </span>
    </div>}
    {message && <p className="run-hint" role="status">{message}</p>}
  </section>;
}
