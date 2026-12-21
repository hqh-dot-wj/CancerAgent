import { describe, expect, it } from 'vitest';
import { preset } from '../shared/fixtures';
import {
  credentialCreateInput,
  credentialFormOf,
  endpointCreateInput,
  endpointFormOf,
  providerCreateInput,
  providerFormOf,
  providerFormReady,
  rateLimitsOf,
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
    });
    const typed = { ...providerFormOf(), name: '百炼', proxyUrl: 'http://proxy:3128', rpm: 60 };

    const form = withPreset(typed, qwen);

    expect(form).toMatchObject({
      presetKey: 'qwen',
      name: '百炼',
      baseUrl: 'https://qwen.example.com/v1',
      authType: 'bearer',
      chatProtocol: 'openai_compat',
      dataResidency: 'domestic',
      rerankUrl: 'https://qwen.example.com/rerank',
      proxyUrl: 'http://proxy:3128',
      rpm: 60,
    });
    expect(withPreset(form, baidu)).toMatchObject({
      presetKey: 'baidu-aip',
      baseUrl: 'https://aip.baidubce.com',
      authType: 'baidu_aip',
      chatProtocol: 'baidu_doc_parse',
      rerankUrl: '',
    });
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

  it('uses the API Key alone for other auth types and nothing for none', () => {
    expect(secretValue('bearer', { apiKey: ' sk-1 ', secretKey: 'ignored' })).toBe('sk-1');
    expect(secretValue('none', { apiKey: 'sk-1', secretKey: '' })).toBe('');
    expect(secretValue('', { apiKey: 'sk-1', secretKey: '' })).toBe('');
  });

  it('needs a preset, a name and a base URL before submitting', () => {
    const empty = providerFormOf();
    expect(providerFormReady(empty)).toBe(false);
    const picked = withPreset(empty, preset('qwen'));
    expect(providerFormReady(picked)).toBe(false);
    expect(providerFormReady({ ...picked, name: '百炼' })).toBe(true);
    expect(providerFormReady({ ...picked, name: '百炼', baseUrl: ' ' })).toBe(false);
  });

  it('leaves empty optional fields out so the backend uses the preset values', () => {
    const form = { ...withPreset(providerFormOf(), preset('qwen')), name: ' 百炼 ' };
    expect(providerCreateInput(form)).toEqual({
      preset_key: 'qwen',
      name: '百炼',
      base_url: 'https://qwen.example.com/v1',
      auth_type: 'bearer',
      chat_protocol: 'openai_compat',
      data_residency: 'domestic',
    });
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
