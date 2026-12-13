import { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, Check, ChevronDown, ChevronRight, Cpu, RefreshCw, ShieldCheck, Wand2 } from 'lucide-react';
import { api, type AgentRoute, type Project, type ProviderProfile, type SystemStatus, type WorkflowProfile, type WorkflowKind, type LlmReadiness } from '../api';
import { ProjectCreate } from './ProjectCreate';
import { SetupCenter } from './SetupCenter';
import { MachineProgressBanner } from './MachineProgressBanner';
import OutputDirectoryPanel from './OutputDirectoryPanel';
import StorageSettings from './StorageSettings';
import WorkflowProfileManager from './WorkflowProfileManager';
import { LLMSetupPanel } from './LLMSetupPanel';
import { textSetupSummary } from './llmReadiness';

type FocusTab = 'env' | 'models' | 'extra';
type ActiveTab = 'env' | 'models';

type Props = {
  focusTab?: FocusTab;
  project?: Project;
  isManual4?: boolean;
  projectId: string;
  projectTitle: string;
  setProjectTitle: (value: string) => void;
  createProject: () => void;
  newWorkflowKind?: WorkflowKind;
  onChangeNewWorkflowKind?: (kind: WorkflowKind) => void;
  system: SystemStatus | null;
  profiles: ProviderProfile[];
  routes: AgentRoute[];
  workflowProfiles: WorkflowProfile[];
  busy: boolean;
  refreshEpoch: number;
  onRefresh: () => Promise<void>;
  onProjectSettings: (patch: Record<string, unknown>) => void;
  onCreateProfile: (payload: Record<string, unknown>) => void;
  onTestProfile: (profileId: string) => void;
  onSetKey: (profileId: string, key: string) => void;
  onDeleteProfile: (profileId: string) => void;
  onRoute: (role: string, profileId: string) => void;
  onRegisterWorkflow: (payload: Record<string, unknown>) => void;
  onValidateWorkflow: (profileId: string) => void;
  onDeleteWorkflow: (profileId: string) => void;
  onBindStandardParameters: (profileId: string) => void;
};

/**
 * 基础配置（收束版）：
 *
 * 顶部状态总览与分页合一，只有两个真实配置域：
 * ① 本机生成环境（视频生成 / 图片生成 / 可选增强 / 目录设置）
 * ② 文本模型（模型连接与各环节分配）
 */
export default function DirectorSetupPanel({
  focusTab = 'env', projectId, project, isManual4 = false, projectTitle, setProjectTitle, createProject,
  newWorkflowKind, onChangeNewWorkflowKind,
  system, refreshEpoch, onRefresh, workflowProfiles, busy, onProjectSettings,
  onRegisterWorkflow, onValidateWorkflow, onDeleteWorkflow, onBindStandardParameters,
}: Props) {
  const [tab, setTab] = useState<ActiveTab>(focusTab === 'models' ? 'models' : 'env');
  const [prepTick, setPrepTick] = useState(0);
  const [storageTick, setStorageTick] = useState(0);
  const [llm, setLlm] = useState<LlmReadiness | null>(null);
  const [advancedOpen, setAdvancedOpen] = useState(false);

  useEffect(() => {
    setTab(focusTab === 'models' ? 'models' : 'env');
    if (focusTab === 'extra') {
      window.setTimeout(() => {
        document.getElementById('setup-group-optional')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }, 60);
    }
  }, [focusTab]);

  const load = useCallback(async () => {
    try {
      setLlm(await api<LlmReadiness>('/setup/llm-readiness'));
    } catch { /* 保持上次结果 */ }
  }, []);

  // The visible model panel already gets the same readiness in /llm/overview.
  useEffect(() => { if (tab !== 'models') void load(); }, [load, refreshEpoch, tab]);

  useEffect(() => {
    const bump = () => setStorageTick((n) => n + 1);
    window.addEventListener('shine-storage-changed', bump);
    return () => window.removeEventListener('shine-storage-changed', bump);
  }, []);

  const mode = system?.production_mode?.mode ?? null;
  const ready = mode === 'READY' || mode === 'RUNNING';
  const { ready: llmReady, summary: llmSummary } = textSetupSummary(llm);
  const verdictPending = system?.production_mode == null;
  const envSummary = ready
    ? '视频制作环境已就绪，图片能力按需整备'
    : verdictPending
      ? '正在检查本机环境…'
      : (system?.production_mode?.detail || '还需要完成本机环境整备');
  const envTone = ready ? 'ok' : verdictPending ? 'checking' : 'pending';

  return <div className="director-page director-setup" id="director-setup">
    <section className="welcome-row">
      <div>
        <div className="eyebrow"><span className="eyebrow-line" /> 基础配置</div>
        <h1>先把机器调好，<em>再让 AI 开工。</em></h1>
        <p>在这里统一管理本机生成环境与文本模型，准备就绪后即可开始创作。</p>
      </div>
      <button type="button" className="btn-secondary" onClick={() => void onRefresh()}>
        <RefreshCw size={13} /> 刷新全部状态
      </button>
    </section>

    <MachineProgressBanner refreshEpoch={refreshEpoch + prepTick} />

    <nav className="setup-nav-cards" role="tablist" aria-label="基础配置分区">
      <button
        type="button"
        role="tab"
        aria-selected={tab === 'env'}
        className={`setup-nav-card ${envTone}${tab === 'env' ? ' active' : ''}`}
        onClick={() => setTab('env')}
      >
        <div className="setup-nav-icon"><Cpu size={17} /></div>
        <div className="setup-nav-body">
          <div className="setup-nav-title">
            <b>① 本机生成环境</b>
            <span className={`setup-nav-pill ${envTone}`}>
              {ready ? '已就绪' : verdictPending ? '检查中' : '待整备'}
            </span>
          </div>
          <span>{envSummary}</span>
        </div>
        <div className="setup-nav-mark">
          {ready ? <Check size={15} /> : verdictPending ? null : <AlertTriangle size={15} />}
        </div>
      </button>

      <button
        type="button"
        role="tab"
        aria-selected={tab === 'models'}
        className={`setup-nav-card ${llmReady ? 'ok' : 'pending'}${tab === 'models' ? ' active' : ''}`}
        onClick={() => setTab('models')}
      >
        <div className="setup-nav-icon"><Wand2 size={17} /></div>
        <div className="setup-nav-body">
          <div className="setup-nav-title">
            <b>② 文本模型</b>
            <span className={`setup-nav-pill ${llmReady ? 'ok' : 'pending'}`}>
              {llmReady ? '已就绪' : '待配置'}
            </span>
          </div>
          <span>{llmSummary}</span>
        </div>
        <div className="setup-nav-mark">
          {llmReady ? <Check size={15} /> : <AlertTriangle size={15} />}
        </div>
      </button>
    </nav>

    {!projectId && <section className="setup-needs-project setup-section-card">
      <div>
        <b>没有作品也可以先整备机器</b>
        <p>模型下载与环境配置都是全机通用的，建好作品后，已准备的能力会自动绑定到它。</p>
      </div>
      <ProjectCreate projectTitle={projectTitle} setProjectTitle={setProjectTitle} busy={busy}
        newWorkflowKind={newWorkflowKind} onChangeNewWorkflowKind={onChangeNewWorkflowKind}
        onCreate={createProject} />
    </section>}

    {tab === 'env' && <div className="setup-tab-body">
      <SetupCenter
        projectId={isManual4 ? '' : projectId}
        refreshEpoch={refreshEpoch + storageTick}
        onPrepSubmitted={() => setPrepTick((n) => n + 1)}
      />

      <div className="setup-dirs-grid">
        <OutputDirectoryPanel />
        <StorageSettings />
      </div>

      {!isManual4 && <section className="setup-section-card setup-advanced-card">
        <button
          type="button"
          className="setup-section-toggle"
          aria-expanded={advancedOpen}
          onClick={() => setAdvancedOpen((open) => !open)}
        >
          <span className="setup-section-toggle-label">
            <ShieldCheck size={14} /> 专业细调：工作流映射 · 项目策略
          </span>
          {advancedOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </button>
        {advancedOpen && <div className="setup-detail-body">
          <WorkflowProfileManager
            project={project}
            workflowProfiles={workflowProfiles}
            busy={busy}
            onRegisterWorkflow={onRegisterWorkflow}
            onValidateWorkflow={onValidateWorkflow}
            onDeleteWorkflow={onDeleteWorkflow}
            onBindStandardParameters={onBindStandardParameters}
          />
          <div className="setup-policy-box">
            <h4>项目策略</h4>
            {project ? <>
              <label className="switch-row">
                <span><b>允许云端画面审片</b><small>开启后才允许将样帧发送给您配置的远端审片模型。</small></span>
                <input type="checkbox" checked={project.allow_remote_review} onChange={(event) => onProjectSettings({ allow_remote_review: event.target.checked })} />
              </label>
              <label className="switch-row">
                <span><b>允许自动重试修复</b><small>临时网络或提示词类问题会自动重试，硬件或文件错误仍由您确认。</small></span>
                <input type="checkbox" checked={project.auto_repair_enabled} onChange={(event) => onProjectSettings({ auto_repair_enabled: event.target.checked })} />
              </label>
            </> : <div className="empty-inline">创建作品后可调整项目策略。</div>}
          </div>
        </div>}
      </section>}
    </div>}

    {tab === 'models' && <div className="setup-tab-body">
      <LLMSetupPanel onReadiness={setLlm} onChanged={async () => {
        window.dispatchEvent(new CustomEvent('shine:copilot-llm-updated'));
        await onRefresh();
      }} />
    </div>}

    <footer className="page-footer"><span>基础配置</span><span>所有配置保存在本机</span></footer>
  </div>;
}
