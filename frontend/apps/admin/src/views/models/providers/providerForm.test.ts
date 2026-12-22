import { describe, expect, it } from 'vitest';
import { preset } from '../shared/fixtures';
import { rateLimitsOf } from '../shared/rateLimits';
import {
  credentialCreateInput,
  credentialFormOf,
  endpointCreateInput,
  endpointFormOf,
  lockedHostingTypes,
  needsSecret,
  providerCreateInput,
  providerFormOf,
  providerFormReady,
  secretValue,
  withPreset,
} from './providerForm';

const baidu = preset('baidu-aip', {
  auth_type: 'baidu_aip',
  chat_protocol: 'baidu_doc_parse',
  default_base_url: 'https://aip.baidubce.com',
});

describe('providerForm', () => {
  it('carries the preset defaults and keeps what was typed', () => {
    const qwen = preset('qwen', {
      default_rerank_url: 'https://qwen.example.com/rerank',
      data_residency: 'domestic',
      embed_protocol: 'openai_compat',
      rerank_protocol: 'cohere_rerank',
      dialect: 'qwen',
      embed_batch_limit: 10,
    });
    const headers = [{ name: 'X-Team', value: 'kb' }];
    const typed = {
      ...providerFormOf(),
      name: '百炼',
      proxyUrl: 'http://proxy:3128',
      rpm: 60,
      headers,
    };

    const form = withPreset(typed, qwen);

    expect(form).toMatchObject({
      presetKey: 'qwen',
      name: '百炼',
      baseUrl: 'https://qwen.example.com/v1',
      authType: 'bearer',
      chatProtocol: 'openai_compat',
      embedProtocol: 'openai_compat',
      rerankProtocol: 'cohere_rerank',
      dialect: 'qwen',
      hostingType: 'domestic_cloud',
      dataResidency: 'domestic',
      rerankUrl: 'https://qwen.example.com/rerank',
      embedBatchLimit: 10,
      proxyUrl: 'http://proxy:3128',
      rpm: 60,
      headers,
    });
    expect(withPreset(form, baidu)).toMatchObject({
      presetKey: 'baidu-aip',
      baseUrl: 'https://aip.baidubce.com',
      authType: 'baidu_aip',
      chatProtocol: 'baidu_doc_parse',
      embedProtocol: '',
      rerankProtocol: '',
      dialect: 'standard',
      rerankUrl: '',
      embedBatchLimit: 32,
    });
  });

  it('locks self-hosted for cloud presets only', () => {
    expect(lockedHostingTypes('domestic_cloud')).toEqual(['self_hosted']);
    expect(lockedHostingTypes('self_hosted')).toEqual([]);
    expect(lockedHostingTypes(undefined)).toEqual([]);
  });

  it('joins the Baidu API Key and Secret Key into the JSON the backend parses', () => {
    expect(secretValue('baidu_aip', { apiKey: ' ak ', secretKey: ' sk ' })).toBe(
      '{"api_key":"ak","secret_key":"sk"}',
    );
    expect(JSON.parse(secretValue('baidu_aip', { apiKey: 'a', secretKey: 'b' }) ?? '')).toEqual({
      api_key: 'a',
      secret_key: 'b',
    });
    expect(secretValue('baidu_aip', { apiKey: '', secretKey: '' })).toBe('');
    expect(secretValue('baidu_aip', { apiKey: 'ak', secretKey: ' ' })).toBeUndefined();
    expect(secretValue('baidu_aip', { apiKey: '', secretKey: 'sk' })).toBeUndefined();
  });

  it('uses the API Key alone for other auth types and nothing for none or custom headers', () => {
    expect(secretValue('bearer', { apiKey: ' sk-1 ', secretKey: 'ignored' })).toBe('sk-1');
    expect(secretValue('none', { apiKey: 'sk-1', secretKey: '' })).toBe('');
    expect(secretValue('custom_headers', { apiKey: 'sk-1', secretKey: '' })).toBe('');
    expect(secretValue('', { apiKey: 'sk-1', secretKey: '' })).toBe('');
    expect(needsSecret('custom_headers')).toBe(false);
    expect(needsSecret('oauth2_client_credentials')).toBe(true);
  });

  it('needs a preset, a name and a base URL before submitting', () => {
    const empty = providerFormOf();
    expect(providerFormReady(empty)).toBe(false);
    const picked = withPreset(empty, preset('qwen'));
    expect(providerFormReady(picked)).toBe(false);
    expect(providerFormReady({ ...picked, name: '百炼' })).toBe(true);
    expect(providerFormReady({ ...picked, name: '百炼', baseUrl: ' ' })).toBe(false);
  });

  it('sends the preset defaults as shown and leaves empty optional fields out', () => {
    const form = { ...withPreset(providerFormOf(), preset('qwen')), name: ' 百炼 ' };
    expect(providerCreateInput(form)).toEqual({
      preset_key: 'qwen',
      name: '百炼',
      base_url: 'https://qwen.example.com/v1',
      auth_type: 'bearer',
      chat_protocol: 'openai_compat',
      data_residency: 'domestic',
      hosting_type: 'domestic_cloud',
      dialect: 'standard',
      embed_batch_limit: 32,
    });
  });

  it('sends the custom headers that are filled in', () => {
    const form = {
      ...withPreset(providerFormOf(), preset('gw', { auth_type: 'custom_headers' })),
      name: '网关',
      secret: { apiKey: 'ignored', secretKey: '' },
      headers: [
        { name: 'X-Gateway-Key', value: ' gk-1 ' },
        { name: '', value: '' },
      ],
    };
    const body = providerCreateInput(form);
    expect(body.custom_headers).toEqual({ 'X-Gateway-Key': 'gk-1' });
    expect(body).not.toHaveProperty('initial_api_key');
    expect(providerCreateInput({ ...form, headers: [] }).custom_headers).toBeUndefined();
  });

  it('sends the initial key, the advanced fields and only the rate limits that were set', () => {
    const form = {
      ...withPreset(providerFormOf(), baidu),
      name: '百度',
      secret: { apiKey: 'ak', secretKey: 'sk' },
      proxyUrl: ' http://proxy:3128 ',
      burst: 2,
    };
    expect(providerCreateInput(form)).toMatchObject({
      initial_api_key: '{"api_key":"ak","secret_key":"sk"}',
      proxy_url: 'http://proxy:3128',
      rate_limits: { burst: 2 },
    });
    expect(rateLimitsOf(null, null)).toEqual({});
    expect(rateLimitsOf(120, 2)).toEqual({ rpm: 120, burst: 2 });
  });

  it('builds credential and endpoint bodies with the backend defaults', () => {
    const credential = { ...credentialFormOf(), secret: { apiKey: 'sk-2', secretKey: '' } };
    expect(credentialCreateInput(credential, 'bearer')).toEqual({
      label: 'primary',
      api_key: 'sk-2',
      priority: 0,
      weight: 100,
    });
    expect(credentialCreateInput({ ...credential, label: ' 备用 ' }, 'bearer')?.label).toBe('备用');
    expect(credentialCreateInput(credential, 'baidu_aip')).toBeUndefined();
    expect(credentialCreateInput(credentialFormOf(), 'bearer')).toBeUndefined();

    expect(endpointCreateInput(endpointFormOf())).toBeUndefined();
    expect(
      endpointCreateInput({ ...endpointFormOf(), name: ' gpu-2 ', baseUrl: ' http://10.0.0.9 ' }),
    ).toEqual({ name: 'gpu-2', base_url: 'http://10.0.0.9', max_concurrency: 16, weight: 100 });
  });
});
