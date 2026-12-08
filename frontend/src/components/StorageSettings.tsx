import { useEffect, useState } from 'react';
import { HardDrive } from 'lucide-react';
import { api } from '../api';

export type DeploymentStorage = {
  root: string; configured: boolean; system_drive: boolean; requires_selection: boolean;
  free_bytes: number; free_gb: number; paths: Record<string, string>;
  drives: Array<{ path: string; system_drive: boolean; free_gb: number }>;
};

function storageError(error: unknown): string {
  const text = (error as Error).message || String(error);
  const messages: Record<string, string> = {
    EXISTING_DEPLOYMENT_REQUIRES_RECONCILIATION_NO_FILES_MOVED: '当前目录已有已下载文件，请先完成当前任务后再更换目录。现有文件已保留。',
    CHOOSE_EMPTY_DEDICATED_DEPLOYMENT_DIRECTORY: '请选择专用空文件夹，避免覆盖已有文件。',
    ABSOLUTE_LOCAL_DEPLOYMENT_DIRECTORY_REQUIRED: '请输入完整的本机目录，例如 D:\\ShineVideoStudio\\Runtime。',
    DEDICATED_DEPLOYMENT_DIRECTORY_REQUIRED: '请选择专用子文件夹，不要直接选择盘符根目录或作品数据目录。',
    SYSTEM_DRIVE_REQUIRES_EXPLICIT_SELECTION: '所选目录位于系统盘，建议改选其他磁盘，或勾选确认使用系统盘。',
    DEPLOYMENT_DIRECTORY_NOT_WRITABLE: '该目录无法写入，请选择有写入权限的文件夹。',
  };
  return Object.entries(messages).find(([code]) => text.includes(code))?.[1] ?? text;
}

export default function StorageSettings() {
  const [storage, setStorage] = useState<DeploymentStorage | null>(null);
  const [path, setPath] = useState('');
  const [allowSystem, setAllowSystem] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');

  useEffect(() => {
    void api<DeploymentStorage>('/setup/storage').then((value) => {
      setStorage(value);
      setPath(value.requires_selection ? '' : value.root);
    }).catch((error) => setMessage(String(error)));
  }, []);

  const drives = storage?.drives ?? [];
  const selectedDrive = drives.find((drive) => path.toUpperCase().startsWith(drive.path.toUpperCase()));
  const needsSystemConfirm = Boolean(selectedDrive?.system_drive || storage?.system_drive);

  async function save() {
    setBusy(true); setMessage('');
    try {
      const value = await api<DeploymentStorage & { cancelled_plans: string[] }>('/setup/storage', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, allow_system_drive: allowSystem }),
      });
      setStorage(value); setPath(value.root);
      setMessage(`目录已保存，可用空间 ${value.free_gb} GB。`);
      window.dispatchEvent(new Event('shine-storage-changed'));
    } catch (error) { setMessage(storageError(error)); }
    finally { setBusy(false); }
  }

  return <section className="setup-section-card" id="deployment-storage">
    <div className="setup-section-head">
      <h3><HardDrive size={15} /> 下载与安装目录</h3>
      {storage && <span className="setup-dir-meta">可用 {storage.free_gb} GB</span>}
    </div>
    <p className="setup-section-desc">模型文件与运行环境统一保存在此目录，建议放在空间充足的非系统盘。</p>

    {storage && (
      <div className="setup-dir-current">
        <code>{storage.root}</code>
        {storage.requires_selection && <span className="setup-warn-inline">请先选择非系统盘</span>}
      </div>
    )}

    {drives.length > 0 && <div className="setup-disk-chips" role="group" aria-label="快捷选择磁盘">
      {drives.map((drive) => {
        const target = `${drive.path}ShineVideoStudio\\Runtime`;
        const active = path.toUpperCase().startsWith(drive.path.toUpperCase());
        return <button
          key={drive.path}
          type="button"
          className={`setup-disk-chip${active ? ' active' : ''}`}
          onClick={() => { setPath(target); setAllowSystem(false); }}
        >
          <b>{drive.path}</b>
          <span>{drive.free_gb} GB 可用{drive.system_drive ? ' · 系统盘' : ' · 推荐'}</span>
        </button>;
      })}
    </div>}

    <div className="setup-dir-input-row">
      <input
        aria-label="下载安装目录"
        value={path}
        placeholder="例如 D:\ShineVideoStudio\Runtime"
        onChange={(event) => setPath(event.target.value)}
      />
      <button type="button" className="btn-secondary" disabled={busy || !path.trim()} onClick={() => void save()}>
        保存目录
      </button>
    </div>

    {needsSystemConfirm && <label className="setup-inline-check">
      <input type="checkbox" checked={allowSystem} onChange={(event) => setAllowSystem(event.target.checked)} />
      <span>确认使用系统盘保存模型与环境</span>
    </label>}

    {message && <p className="run-hint" role="status">{message}</p>}
  </section>;
}
