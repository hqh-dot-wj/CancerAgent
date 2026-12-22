import { describe, expect, it } from 'vitest';
import { model } from '../shared/fixtures';
import { billingUnitOf, priceFieldsOf, priceOf, pricingFormOf, pricingInput } from './pricing';

const filled = {
  input: 2,
  output: 8,
  cachedInput: 0.5,
  reasoning: 16,
  unit: 0.05,
  unitScale: 10000,
};

describe('pricing', () => {
  it('lists the prices each category is billed by', () => {
    expect(priceFieldsOf('llm')).toEqual(['input', 'output', 'cachedInput', 'reasoning']);
    expect(priceFieldsOf('embedding')).toEqual(['input']);
    expect(priceFieldsOf('rerank')).toEqual(['input']);
    expect(priceFieldsOf('ocr_doc')).toEqual(['unit', 'input', 'output']);
    expect(priceFieldsOf('moderation')).toEqual(['unit']);
    expect(priceFieldsOf('speech_tts')).toEqual(['unit']);
    expect(priceFieldsOf('')).toEqual(['input', 'output']);
  });

  it('names the usage unit of non-token prices', () => {
    expect(billingUnitOf('ocr_doc')).toBe('page');
    expect(billingUnitOf('moderation')).toBe('request');
    expect(billingUnitOf('speech_stt')).toBe('second');
    expect(billingUnitOf('speech_tts')).toBe('character');
    expect(billingUnitOf('image_gen')).toBe('image');
    expect(billingUnitOf('llm')).toBeUndefined();
  });

  it('sends the unit price for page-billed OCR instead of a fixed 0', () => {
    expect(pricingInput('ocr_doc', { ...pricingFormOf(), unit: 0.05, input: 1 })).toEqual({
      input_per_1m_cny: 1,
      output_per_1m_cny: 0,
      unit_price_cny: 0.05,
      unit_scale: 1,
    });
    expect(pricingInput('speech_tts', filled)).toEqual({
      input_per_1m_cny: 0,
      output_per_1m_cny: 0,
      unit_price_cny: 0.05,
      unit_scale: 10000,
    });
  });

  it('sends cached and reasoning prices only for chat models and only when set', () => {
    expect(pricingInput('llm', filled)).toEqual({
      input_per_1m_cny: 2,
      output_per_1m_cny: 8,
      cached_input_per_1m_cny: 0.5,
      reasoning_per_1m_cny: 16,
      unit_price_cny: 0,
      unit_scale: 1,
    });
    expect(pricingInput('llm', { ...filled, cachedInput: null, reasoning: null })).toEqual({
      input_per_1m_cny: 2,
      output_per_1m_cny: 8,
      unit_price_cny: 0,
      unit_scale: 1,
    });
    expect(pricingInput('embedding', filled)).toEqual({
      input_per_1m_cny: 2,
      output_per_1m_cny: 0,
      unit_price_cny: 0,
      unit_scale: 1,
    });
  });

  it('reads a price back from a model, null when unset', () => {
    const { pricing } = model('m1', {
      pricing: { input_per_1m_cny: 2, output_per_1m_cny: 8, unit_price_cny: 0, unit_scale: 1 },
    });
    expect(priceOf(pricing, 'input')).toBe(2);
    expect(priceOf(pricing, 'cachedInput')).toBeNull();
    expect(priceOf(undefined, 'unit')).toBeNull();
  });
});
