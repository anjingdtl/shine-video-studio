import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { SetupEnvironmentStatus } from '../components/SetupEnvironmentStatus';
import {
  DEFAULT_MOSS_ENGINE_PARAMS,
  ImageEngineSelector,
} from '../shared/ImageEngineSelector';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('MOSS + Krea 2 setup card and pipeline engine selector', () => {
  it('renders moss_krea2 capability card in SetupEnvironmentStatus and triggers onPrepare', async () => {
    const summary = {
      snapshot_version: 1,
      computed_at: '2026-12-03T12:00:00Z',
      project_id: null,
      installation: {
        selected: { root: 'F:/ComfyUI', instance_id: 'inst-1', port: 8188, source: 'adopted', reason: 'ok' },
        candidates: [],
        choice_required: false,
      },
      capabilities: {
        h3: {
          key: 'h3', label: 'H3 视频生成', state: 'READY', facts: { FILES_FOUND: true, FILES_VERIFIED: true },
          summary: '已就绪', next_step: null, missing_files: [],
          two_step: { files: { state: 'READY', label: '文件已就绪' }, run: { state: 'READY', label: '已验证可运行' } },
        },
        image: {
          key: 'image', label: '素材出图（Qwen-Image 2.1）', state: 'VERIFIED_RENDER',
          facts: { FILES_FOUND: true, FILES_VERIFIED: true, RENDER_VERIFIED: true },
          summary: '已验证', next_step: null, missing_files: [],
          two_step: { files: { state: 'READY', label: '文件已就绪' }, run: { state: 'READY', label: '已验证可运行' } },
        },
        moss_krea2: {
          key: 'moss_krea2', label: 'MOSS + Krea 2 电影质感出图', state: 'FOUND', optional: true,
          facts: { FILES_FOUND: true, FILES_VERIFIED: false },
          summary: '已找到资源，尚未核验并登记。',
          next_step: { code: 'FILES_NOT_VERIFIED', label: '核验已有文件', reason: '待核验', action: 'RECONCILE' },
          missing_files: [],
          two_step: {
            files: { state: 'UNVERIFIED', label: '文件已找到，待核验' },
            run: { state: 'BLOCKED', label: '跑不通', reason: '原生节点与验证小样未通过' },
          },
        },
      },
      progress: [],
      primary_capability: 'h3',
      action_required: null,
      blockers: [],
      preparation: { status: 'IDLE', task_id: null, current: null, steps: [] },
      manual_download_root: 'D:/Shine/data/comfyops/manual-downloads',
    };

    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify(summary), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    );
    const onPrepare = vi.fn();

    render(<SetupEnvironmentStatus projectId="" onPrepare={onPrepare} />);

    expect(await screen.findByText('MOSS + Krea 2 电影质感出图')).toBeInTheDocument();
    const btn = await screen.findByRole('button', { name: /一键整备 MOSS \+ Krea 2/ });
    fireEvent.click(btn);
    expect(onPrepare).toHaveBeenCalledWith('moss_krea2', expect.objectContaining({ snapshot_version: 1 }));
  });

  it('switches engines and displays MOSS blockers with setup shortcut in ImageEngineSelector', async () => {
    const capPayload = {
      image_capabilities: {
        QWEN_IMAGE_T2I: { state: 'READY', can_generate: true, can_validate: true, reason: 'ok' },
        MOSS_KREA2_T2I: {
          state: 'PENDING_LOCAL_VALIDATION',
          can_generate: false,
          can_validate: true,
          reason: 'MOSS + Krea 2 文生图需要本机权重、原生节点与验证小样通过。',
          blockers: [{ code: 'IMAGE_MODEL_FILE_MISSING', filename: 'moss_image_base_int8_convrot.safetensors' }],
        },
      },
      voice_capabilities: {},
    };
    vi.spyOn(globalThis, 'fetch').mockImplementation(() => Promise.resolve(
      new Response(JSON.stringify(capPayload), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    ));

    const onEngineChange = vi.fn();
    const onParamsChange = vi.fn();
    const onGoSetup = vi.fn();

    const { rerender } = render(
      <ImageEngineSelector
        engine="qwen_image_2_1"
        onEngineChange={onEngineChange}
        params={DEFAULT_MOSS_ENGINE_PARAMS}
        onParamsChange={onParamsChange}
        onGoSetup={onGoSetup}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'MOSS + Krea 2 电影质感' }));
    expect(onEngineChange).toHaveBeenCalledWith('moss_krea2');

    rerender(
      <ImageEngineSelector
        engine="moss_krea2"
        onEngineChange={onEngineChange}
        params={DEFAULT_MOSS_ENGINE_PARAMS}
        onParamsChange={onParamsChange}
        onGoSetup={onGoSetup}
      />,
    );

    expect(await screen.findByText(/moss_image_base_int8_convrot\.safetensors/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /前往「设置 → 制作环境」整备 MOSS \+ Krea 2/ }));
    expect(onGoSetup).toHaveBeenCalledTimes(1);
  });
});
