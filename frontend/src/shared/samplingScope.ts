export type SamplingScope = {
  providers?: string[];
  variant_ids?: string[];
  note?: string;
};

export function samplingOptionApplies(row: SamplingScope, provider: string, variantId: string) {
  // No guessing when the server does not restrict an existing choice.
  return (!row.providers || row.providers.includes(provider))
    && (!row.variant_ids || row.variant_ids.includes(variantId));
}
