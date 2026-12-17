import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SetupTelaCard, type TelaReadiness } from '../components/SetupTelaCard';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const READY_TELA: TelaReadiness = {
  bound: true,
  status: 'READY',
  available: true,
  binary: {
    executable_path: 'F:/Tools/tela/bin/tela.exe',
    install_dir: 'F:/Tools/tela',
    version: '0.5.23',
    abi_version: 5,
    binary_sha256: 'a'.repeat(64),
    cuda_toolkit: '13.4',
    gpu_name: 'NVIDIA GeForce RTX 5080',
    gpu_cc: 120,
    gpu_ok: true,
  },
  capabilities: {
    post_upscale: { available: true, status: 'READY' },
    ref2va_independent: { available: true, status: 'READY' },
    continuity: {
      available: false,
      status: 'UNSUPPORTED',
      blockers: [{ code: 'TELA_CONTINUITY_UNSUPPORTED', detail: '暂不支持原始尾段潜变量交接' }],
    },
    mv: {
      available: false,
      status: 'UNSUPPORTED',
      blockers: [{ code: 'TELA_MV_UNSUPPORTED', detail: 'MV 拍摄仍由 ComfyUI 执行' }],
    },
  },
  reused_weights: {
    relayvsr: {
      relayvsr_model: { filename: 'relayvsr_x2_lightx2v_int8_convrot.safetensors', label: 'RelayVSR X2' },
      relayvsr_vae: { filename: 'relayvsr_flash_vae_x2_fp32.safetensors', label: 'Flash VAE' },
    },
    h3: {
      dit: { filename: 'minimax_h3_ref2va_pruned_int8_convrot.safetensors', label: 'H3 DiT' },
      text_encoder: { filename: 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors', label: 'Qwen3-VL' },
      video_vae: { filename: 'minimax_h3_video_vae_fp16.safetensors', label: 'Video VAE' },
      audio_vae: { filename: 'minimax_h3_audio_vae_fp32.safetensors', label: 'Audio VAE' },
    },
  },
};

describe('SetupTelaCard', () => {
  it('shows optional unbound state and submits bind request to /setup/tela/bind', async () => {
    const onChanged = vi.fn();
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify(READY_TELA), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    );

    render(<SetupTelaCard tela={{ bound: false, status: 'UNBOUND', available: false, binary: null }} onChanged={onChanged} />);
    expect(screen.getByText(/未绑定（可选，不影响默认 ComfyUI）/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText('Tela 安装目录或 tela.exe 路径'), {
      target: { value: 'F:/Tools/tela' },
    });
    fireEvent.click(screen.getByRole('button', { name: '核验并绑定' }));

    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/setup/tela/bind'),
      expect.objectContaining({ method: 'POST' }),
    );
    expect(screen.getByRole('status').textContent).toContain('0.5.23');
  });

  it('displays bound readiness capabilities and supports unbind', async () => {
    const onChanged = vi.fn();
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ bound: false, status: 'UNBOUND', available: false, binary: null }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(<SetupTelaCard tela={READY_TELA} onChanged={onChanged} />);
    expect(screen.getByText(/已绑定 v0\.5\.23/)).toBeTruthy();
    expect(screen.getByText(/RelayVSR 2\/2，H3 4\/4/)).toBeTruthy();
    expect(screen.getByText(/已就绪（native20）/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '解除绑定' }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/setup/tela/bind'),
      expect.objectContaining({ method: 'DELETE' }),
    );
  });
});
