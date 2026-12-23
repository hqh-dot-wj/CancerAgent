import { describe, expect, it } from 'vitest';
import {
  configDraftOf,
  configErrors,
  configIssueErrors,
  configItems,
  configPayload,
  itemEmpty,
  missingNames,
  rebasedDraft,
  withConfigEdit,
} from './configForm';
import { CONFIG_SCHEMA } from './functionFixtures';
import { argumentMarks, initialArguments, outputText } from './testRun';

describe('configItems', () => {
  it('reads the four kinds, secrets and required items', () => {
    const items = configItems(CONFIG_SCHEMA);
    expect(items.map((item) => [item.name, item.kind, item.secret, item.required])).toEqual([
      ['base_url', 'string', false, true],
      ['api_key', 'string', true, true],
      // 有默认值的不算必填
      ['retries', 'integer', false, false],
      ['verbose', 'boolean', false, false],
    ]);
    expect(items[0]?.label).toBe('服务地址');
    expect(items[2]?.defaultValue).toBe(2);
  });

  it('skips what it cannot render', () => {
    expect(configItems(null)).toEqual([]);
    expect(configItems({ type: 'object' })).toEqual([]);
    const items = configItems({
      properties: { a: { type: 'array' }, b: 'x', c: { type: 'number', 'x-secret': true } },
    });
    expect(items.map((item) => [item.name, item.label, item.secret])).toEqual([['c', 'c', false]]);
  });
});

describe('config draft', () => {
  const items = configItems(CONFIG_SCHEMA);

  it('starts from the current values; switches fall back to the default', () => {
    const draft = configDraftOf(items, { base_url: 'https://a.example.com', retries: 'x' });
    expect(draft).toEqual({
      values: { base_url: 'https://a.example.com', retries: null, verbose: false },
      secrets: { api_key: '' },
    });
    expect(itemEmpty(items[2]!, draft)).toBe(true);
    expect(itemEmpty(items[3]!, draft)).toBe(false);
  });

  it('sends the filled values and only the new secrets', () => {
    const draft = configDraftOf(items, { base_url: 'https://a.example.com' });
    draft.values.retries = 3;
    expect(configPayload(items, draft)).toEqual({
      config: { base_url: 'https://a.example.com', retries: 3, verbose: false },
      secrets: {},
    });
    draft.secrets.api_key = 'sk-12345678';
    draft.values.base_url = '  ';
    expect(configPayload(items, draft)).toEqual({
      config: { retries: 3, verbose: false },
      secrets: { api_key: 'sk-12345678' },
    });
  });

  it('applies edits one after another without losing earlier ones', () => {
    const draft = configDraftOf(items);
    const first = withConfigEdit(draft, { kind: 'value', name: 'base_url', value: 'https://b' });
    const second = withConfigEdit(first, { kind: 'secret', name: 'api_key', value: 'sk-1' });
    expect(second).toEqual({
      values: { base_url: 'https://b', retries: null, verbose: false },
      secrets: { api_key: 'sk-1' },
    });
    expect(draft.values.base_url).toBe('');
  });

  it('checks the secret length and the missing items', () => {
    const draft = configDraftOf(items);
    draft.secrets.api_key = 'short';
    expect(configErrors(items, draft)).toEqual({ api_key: '至少 8 个字符' });
    expect(missingNames(items, draft, ['base_url', 'api_key'])).toEqual(['base_url']);
  });

  it('counts a switch that was never saved as missing until it is turned on', () => {
    const switches = configItems({
      properties: { verify: { type: 'boolean' } },
      required: ['verify'],
    });
    const draft = configDraftOf(switches);
    expect(draft.values.verify).toBe(false);
    expect(missingNames(switches, draft, ['verify'])).toEqual(['verify']);
    expect(missingNames(switches, draft, [])).toEqual([]);
    const on = withConfigEdit(draft, { kind: 'value', name: 'verify', value: true });
    expect(missingNames(switches, on, ['verify'])).toEqual([]);
  });

  it('sorts issues onto the items', () => {
    const { byName, rest } = configIssueErrors([
      { path: '/config/base_url', message: '不是合法的地址' },
      { path: '/config/base_url', message: '太长' },
      { path: '/secrets/api_key', message: '太短' },
      { path: '/arguments/text', message: '要是字符串' },
    ]);
    expect(byName).toEqual({ base_url: '不是合法的地址；太长', api_key: '太短' });
    expect(rest).toEqual([{ path: '/arguments/text', message: '要是字符串' }]);
    const nested = configIssueErrors(
      [{ path: '/config_override/config/x', message: '？' }],
      '/config_override',
    );
    expect(nested.byName).toEqual({ x: '？' });
  });
});

describe('rebasedDraft', () => {
  const before = configItems({
    properties: {
      base_url: { type: 'string' },
      region: { type: 'string' },
      retries: { type: 'integer' },
      api_key: { type: 'string', 'x-secret': true },
      token: { type: 'string', 'x-secret': true },
    },
  });
  const saved = { base_url: 'https://a.example.com', region: 'cn', retries: 3 };
  const base = configDraftOf(before, saved);

  it('keeps what was edited and takes the rest from the new config', () => {
    const edited = withConfigEdit(
      withConfigEdit(base, { kind: 'value', name: 'base_url', value: 'https://b.example.com' }),
      { kind: 'secret', name: 'api_key', value: 'sk-12345678' },
    );
    expect(rebasedDraft(before, { ...saved, region: 'us' }, edited, base)).toEqual({
      values: { base_url: 'https://b.example.com', region: 'us', retries: 3 },
      secrets: { api_key: 'sk-12345678', token: '' },
    });
    const cleared = withConfigEdit(base, { kind: 'value', name: 'retries', value: null });
    expect(rebasedDraft(before, saved, cleared, base).values.retries).toBeNull();
  });

  it('starts new items, and edited ones of another type, from the new schema', () => {
    const after = configItems({
      properties: {
        base_url: { type: 'string' },
        verify: { type: 'boolean', default: true },
        retries: { type: 'string' },
        token: { type: 'string' },
      },
    });
    const edited = withConfigEdit(
      withConfigEdit(base, { kind: 'value', name: 'retries', value: 5 }),
      { kind: 'secret', name: 'token', value: 'tk-12345678' },
    );
    // 密钥改成了普通的配置项：填过的密钥不能跟着变成明文
    expect(rebasedDraft(after, { base_url: saved.base_url }, edited, base)).toEqual({
      values: { base_url: saved.base_url, verify: true, retries: '', token: '' },
      secrets: {},
    });
  });
});

describe('test run', () => {
  it('fills the required arguments and the defaults', () => {
    const schema = {
      type: 'object',
      properties: {
        text: { type: 'string' },
        mode: { type: 'string', enum: ['upper', 'lower'] },
        count: { type: 'integer', default: 3 },
        tags: { type: 'array', items: { type: 'string' } },
        flag: { type: 'boolean' },
        filter: {
          type: 'object',
          properties: { field: { type: 'string' }, exact: { type: 'boolean' } },
          required: ['field'],
        },
      },
      required: ['text', 'mode', 'tags', 'filter'],
    };
    expect(JSON.parse(initialArguments(schema))).toEqual({
      text: '',
      mode: 'upper',
      count: 3,
      tags: [],
      filter: { field: '' },
    });
    expect(initialArguments(null)).toBe('{}');
  });

  it('marks argument issues and prints the output', () => {
    expect(
      argumentMarks([
        { path: '/arguments/text', message: '要是字符串' },
        { path: '/config/x', message: '？' },
      ]),
    ).toEqual([{ pointer: '/text', message: '要是字符串' }]);
    expect(outputText({ result: 'HI' })).toBe('{\n  "result": "HI"\n}');
    expect(outputText(null)).toBe('');
  });
});
