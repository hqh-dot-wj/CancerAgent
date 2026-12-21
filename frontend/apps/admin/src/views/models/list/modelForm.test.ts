import { describe, expect, it } from 'vitest';
import { model, preset, provider, template } from '../shared/fixtures';
import {
  filterModels,
  modelCreateInput,
  modelFormOf,
  modelFormReady,
  parseApiOptions,
  presetOfProvider,
  providerChoices,
  templatesFor,
  withProvider,
  withTemplate,
} from './modelForm';

const chat = model('m1', { provider_id: 'prv_1' });
const embed = model('m2', { provider_id: 'prv_2', category: 'embedding' });
const rerank = model('m3', { provider_id: 'prv_1', category: 'rerank' });

const wanx = template('wanx2.1-t2i-turbo', {
  display_name: '通义万相',
  category: 'image_gen',
  tier: 'flagship',
  max_context_tokens: 4096,
  capabilities: [],
  protocol_override: 'dashscope_async',
});
const qwenPlus = template('qwen-plus', {
  display_name: '通义千问 Plus',
  capabilities: ['text', 'streaming'],
  max_context_tokens: 131072,
});
const qwen = preset('qwen', { recommended_models: [qwenPlus, wanx] });

describe('modelForm', () => {
  it('filters by category and provider on the client', () => {
    const all = [chat, embed, rerank];
    expect(filterModels(all, { category: '', providerId: '' })).toEqual(all);
    expect(filterModels(all, { category: 'rerank', providerId: '' })).toEqual([rerank]);
    expect(filterModels(all, { category: '', providerId: 'prv_1' })).toEqual([chat, rerank]);
    expect(filterModels(all, { category: 'embedding', providerId: 'prv_1' })).toEqual([]);
  });

  it('offers the providers in use, by name when the list is available', () => {
    const named = [provider('prv_1', { name: '百炼' })];
    expect(providerChoices([chat, embed, rerank], named)).toEqual([
      { value: 'prv_1', label: '百炼' },
      { value: 'prv_2', label: 'prv_2' },
    ]);
  });

  it('finds the recommended models through the provider preset', () => {
    const providers = [provider('prv_1', { preset_key: 'qwen' })];
    const found = presetOfProvider(providers, [qwen], 'prv_1');
    expect(found).toBe(qwen);
    expect(presetOfProvider(providers, [qwen], 'prv_x')).toBeUndefined();
    expect(templatesFor(found, '')).toEqual([qwenPlus, wanx]);
    expect(templatesFor(found, 'image_gen')).toEqual([wanx]);
    expect(templatesFor(undefined, 'llm')).toEqual([]);
  });

  it('carries name, display name, capabilities and context length from a template', () => {
    const form = withTemplate({ ...modelFormOf(), providerId: 'prv_1' }, qwenPlus);
    expect(form).toMatchObject({
      providerId: 'prv_1',
      templateName: 'qwen-plus',
      category: 'llm',
      modelName: 'qwen-plus',
      displayName: '通义千问 Plus',
      capabilities: ['text', 'streaming'],
      maxContext: 131072,
      protocolOverride: null,
    });
    const image = withTemplate(form, wanx);
    expect(image).toMatchObject({ category: 'image_gen', protocolOverride: 'dashscope_async' });
    expect(withProvider(image, 'prv_2')).toMatchObject({
      providerId: 'prv_2',
      templateName: '',
      protocolOverride: null,
      modelName: 'wanx2.1-t2i-turbo',
    });
  });

  it('accepts empty or object JSON for api_options and rejects the rest', () => {
    expect(parseApiOptions('')).toEqual({ ok: true, value: {} });
    expect(parseApiOptions('  ')).toEqual({ ok: true, value: {} });
    expect(parseApiOptions('{"api_version": "2024-10-21"}')).toEqual({
      ok: true,
      value: { api_version: '2024-10-21' },
    });
    expect(parseApiOptions('{api_version: 1}')).toEqual({ ok: false, issue: 'invalid' });
    expect(parseApiOptions('[1, 2]')).toEqual({ ok: false, issue: 'notObject' });
    expect(parseApiOptions('null')).toEqual({ ok: false, issue: 'notObject' });
    expect(parseApiOptions('"text"')).toEqual({ ok: false, issue: 'notObject' });
  });

  it('builds the request body with the backend defaults', () => {
    const empty = modelFormOf();
    expect(modelFormReady(empty)).toBe(false);
    const form = {
      ...withTemplate({ ...empty, providerId: 'prv_1' }, wanx),
      displayName: ' 万相 ',
    };
    expect(modelFormReady(form)).toBe(true);

    expect(modelCreateInput(form, { region: 'cn' })).toEqual({
      provider_id: 'prv_1',
      category: 'image_gen',
      model_name: 'wanx2.1-t2i-turbo',
      display_name: '万相',
      tier: 'flagship',
      capabilities: [],
      max_context_tokens: 4096,
      max_output_tokens: 4096,
      ttft_timeout_seconds: 15,
      total_timeout_seconds: 180,
      pricing: { input_per_1m_cny: 0, output_per_1m_cny: 0, unit_price_cny: 0, unit_scale: 1 },
      api_options: { region: 'cn' },
      protocol_override: 'dashscope_async',
    });
    expect(modelCreateInput({ ...form, protocolOverride: null }, {})).not.toHaveProperty(
      'protocol_override',
    );
  });
});
