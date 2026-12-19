import { describe, expect, it } from 'vitest';
import { samplingOptionApplies } from './samplingScope';

describe('optional sampling choices', () => {
  const native = 'h3-ref2va-int8-convrot';
  const pika = { providers: ['comfyui'], variant_ids: [native] };

  it('shows the pinned Pika recipe only for native ComfyUI Ref2VA INT8', () => {
    expect(samplingOptionApplies(pika, 'comfyui', native)).toBe(true);
    expect(samplingOptionApplies(pika, 'tela', native)).toBe(false);
    expect(samplingOptionApplies(pika, 'comfyui', 'h3-fl2va-int8-convrot')).toBe(false);
    expect(samplingOptionApplies(pika, 'comfyui', 'h3-ref2va-w6a8')).toBe(false);
  });

  it('keeps historical unscoped choices unchanged', () => {
    expect(samplingOptionApplies({}, 'comfyui', native)).toBe(true);
    expect(samplingOptionApplies({}, 'tela', native)).toBe(true);
  });
});
