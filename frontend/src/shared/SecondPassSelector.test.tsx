import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import {
  buildSecondPass, LMS_FALLBACK_STRENGTH, lmsDefaultStrength, readSecondPassMode, SecondPassSelector,
} from './SecondPassSelector';

it('preserves the selected LMS recipe when it needs setup and maps zero strength to off', () => {
  const onMode = vi.fn();
  const onGoSetup = vi.fn();
  const recipe = 'h3-lms-sharpness-v1';
  const variantId = 'h3-ref2va-int8-convrot';
  render(<SecondPassSelector mode={recipe} strength={0.8} standardScale={1.5} variantId={variantId}
    options={{ supported: true, recipes: [recipe], blockers: [], recipe_options: {
      [recipe]: { supported: false, variant_ids: [variantId], blockers: [{ message: '缺少已核验的 LMS 权重。' }] },
    } }} onMode={onMode} onStrength={vi.fn()} onGoSetup={onGoSetup} />);

  expect((screen.getByRole('combobox', { name: '二次精修' }) as HTMLSelectElement).value).toBe(recipe);
  screen.getByText('缺少已核验的 LMS 权重。');
  fireEvent.click(screen.getByRole('button', { name: '前往基础配置' }));
  expect(onGoSetup).toHaveBeenCalledOnce();
  expect(onMode).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole('slider', { name: 'LMS 强度' }), { target: { value: '0' } });
  expect(onMode).toHaveBeenCalledWith('off');
  expect(buildSecondPass(recipe, 0.8, 1.5)).toEqual({ enabled: true, recipe_id: recipe, lms_strength: 0.8, latent_scale: 1 });
  expect(readSecondPassMode(undefined, true)).toBe('h3-tail-refine-v1');
});

it('takes the default strength from the server option matrix and only falls back before it arrives', () => {
  const recipe = 'h3-lms-sharpness-v1';
  const variantId = 'h3-ref2va-int8-convrot';
  const options = { supported: true, recipes: [recipe], blockers: [], recipe_options: {
    [recipe]: { supported: true, variant_ids: [variantId], lms_strength: { min_exclusive: 0, max: 1, default: 0.8 } },
  } };

  // A caller that chose nothing hands the server's default to the slider and the request.
  expect(lmsDefaultStrength(options)).toBe(0.8);
  expect(buildSecondPass(recipe, lmsDefaultStrength(options)).lms_strength).toBe(0.8);
  render(<SecondPassSelector mode={recipe} strength={lmsDefaultStrength(options)} variantId={variantId}
    options={options} onMode={vi.fn()} onStrength={vi.fn()} />);
  screen.getByText('LMS 强度 0.80');

  // Without the matrix (still loading) the fallback is the same number, never the old 1.0.
  expect(lmsDefaultStrength(undefined)).toBe(LMS_FALLBACK_STRENGTH);
  expect(lmsDefaultStrength({ supported: false })).toBe(0.8);
  expect(lmsDefaultStrength(null)).toBe(0.8);
});
