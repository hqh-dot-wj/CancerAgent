import { describe, expect, it } from 'vitest';
import { model, preset, provider, template } from '../shared/fixtures';
import {
  filterModels,
  modelCreateInput,
  modelFormOf,
  modelFormReady,
  parseJsonObject,
  presetOfProvider,
  providerChoices,
  providerProtocolOf,
  templatesFor,
  upgradeChoices,
  withCategory,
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
const textEmbedding = template('text-embedding-v4', {
  category: 'embedding',
  default_dims: 1024,
});
const qwen = preset('qwen', { recommended_models: [qwenPlus, wanx, textEmbedding] });
const json = { defaultParams: {}, apiOptions: {} };

describe('modelForm', () => {
  it('filters by category and provider on the client', () => {
    const all = [chat, embed, rerank];
    expect(filterModels(all, { category: '', providerId: '' })).toEqual(all);
    expect(filterModels(all, { category: 'rerank', providerId: '' })).toEqual([rerank]);
    expect(filterModels(all, { category: '', providerId: 'prv_1' })).toEqual([chat, rerank]);
    expect(filterModels(all, { category: 'embedding', providerId: 'prv_1' })).toEqual([]);
  });

  it('offers the providers in use, by the listed name first, else the model provider_name', () => {
    const named = [provider('prv_1', { name: '百炼' })];
    expect(providerChoices([chat, embed, rerank], named)).toEqual([
      { value: 'prv_1', label: '百炼' },
      { value: 'prv_2', label: '供应商 prv_2' },
    ]);
  });

  it('finds the recommended models through the provider preset', () => {
    const providers = [provider('prv_1', { preset_key: 'qwen' })];
    const found = presetOfProvider(providers, [qwen], 'prv_1');
    expect(found).toBe(qwen);
    expect(presetOfProvider(providers, [qwen], 'prv_x')).toBeUndefined();
    expect(templatesFor(found, '')).toEqual([qwenPlus, wanx, textEmbedding]);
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
      limits: { maxContext: 131072, maxOutput: 4096 },
      protocolOverride: '',
      defaultParams: '',
    });
    const image = withTemplate(form, wanx);
    expect(image).toMatchObject({ category: 'image_gen', protocolOverride: 'dashscope_async' });
    expect(withProvider(image, 'prv_2')).toMatchObject({
      providerId: 'prv_2',
      templateName: '',
      protocolOverride: '',
      modelName: 'wanx2.1-t2i-turbo',
    });
  });

  it('fills dims into default_params from an embedding template and clears it otherwise', () => {
    const embedding = withTemplate(modelFormOf(), textEmbedding);
    expect(JSON.parse(embedding.defaultParams)).toEqual({ dims: 1024 });
    expect(withTemplate(embedding, qwenPlus).defaultParams).toBe('');
  });

  it('keeps the picked template only while the category still matches', () => {
    const picked = withTemplate(modelFormOf(), qwenPlus);
    const all = templatesFor(qwen, '');
    expect(withCategory(picked, 'llm', all).templateName).toBe('qwen-plus');
    expect(withCategory(picked, 'rerank', all)).toMatchObject({
      category: 'rerank',
      templateName: '',
    });
  });

  it('offers enabled chat models as upgrades, and only vision ones for the vision upgrade', () => {
    const long = model('l1', { capabilities: ['text'] });
    const vision = model('v1', { capabilities: ['text', 'vision'] });
    const off = model('v2', { capabilities: ['vision'], status: 'disabled' });
    const ocrVision = model('o1', { category: 'ocr_doc', capabilities: ['vision'] });
    const all = [long, vision, off, ocrVision];
    expect(upgradeChoices(all, 'longContext')).toEqual([long, vision]);
    expect(upgradeChoices(all, 'vision')).toEqual([vision]);
  });

  it('knows which provider protocol a model uses without an override', () => {
    const p = provider('prv_1', { embed_protocol: 'openai_compat', rerank_protocol: null });
    expect(providerProtocolOf(p, 'llm')).toBe('openai_compat');
    expect(providerProtocolOf(p, 'embedding')).toBe('openai_compat');
    expect(providerProtocolOf(p, 'rerank')).toBeUndefined();
    expect(providerProtocolOf(undefined, 'llm')).toBeUndefined();
  });

  it('accepts empty or object JSON and rejects the rest', () => {
    expect(parseJsonObject('')).toEqual({ ok: true, value: {} });
    expect(parseJsonObject('  ')).toEqual({ ok: true, value: {} });
    expect(parseJsonObject('{"api_version": "2024-10-21"}')).toEqual({
      ok: true,
      value: { api_version: '2024-10-21' },
    });
    expect(parseJsonObject('{api_version: 1}')).toEqual({ ok: false, issue: 'invalid' });
    expect(parseJsonObject('[1, 2]')).toEqual({ ok: false, issue: 'notObject' });
    expect(parseJsonObject('null')).toEqual({ ok: false, issue: 'notObject' });
    expect(parseJsonObject('"text"')).toEqual({ ok: false, issue: 'notObject' });
  });

  it('builds the request body with the backend defaults', () => {
    const empty = modelFormOf();
    expect(modelFormReady(empty)).toBe(false);
    const form = {
      ...withTemplate({ ...empty, providerId: 'prv_1' }, wanx),
      displayName: ' 万相 ',
    };
    expect(modelFormReady(form)).toBe(true);

    expect(
      modelCreateInput(form, { defaultParams: { n: 1 }, apiOptions: { region: 'cn' } }),
    ).toEqual({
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
      default_params: { n: 1 },
      pricing: { input_per_1m_cny: 0, output_per_1m_cny: 0, unit_price_cny: 0, unit_scale: 1 },
      api_options: { region: 'cn' },
      protocol_override: 'dashscope_async',
    });
    expect(modelCreateInput({ ...form, protocolOverride: '' }, json)).not.toHaveProperty(
      'protocol_override',
    );
  });

  it('sends the rate limits and the upgrades of chat models only', () => {
    const chatForm = {
      ...withTemplate({ ...modelFormOf(), providerId: 'prv_1' }, qwenPlus),
      limits: { ...modelFormOf().limits, rpm: 60, burst: null },
      longContextUpgradeId: 'm-long',
      visionUpgradeId: 'm-vl',
    };
    expect(modelCreateInput(chatForm, json)).toMatchObject({
      rate_limits: { rpm: 60 },
      long_context_upgrade_model_id: 'm-long',
      vision_upgrade_model_id: 'm-vl',
    });
    const rerankBody = modelCreateInput({ ...chatForm, category: 'rerank' }, json);
    expect(rerankBody).not.toHaveProperty('long_context_upgrade_model_id');
    expect(rerankBody).not.toHaveProperty('vision_upgrade_model_id');
    expect(modelCreateInput(withTemplate(modelFormOf(), qwenPlus), json)).not.toHaveProperty(
      'rate_limits',
    );
  });
});
