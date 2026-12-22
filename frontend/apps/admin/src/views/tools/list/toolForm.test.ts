import { describe, expect, it } from 'vitest';
import { hash, preview } from '../fixtures';
import {
  authHeadersError,
  choicesOf,
  connectionPatch,
  connectionReady,
  emptyRegisterForm,
  registerErrors,
  registerPayload,
  replacementErrors,
  replacementForm,
  unconfirmedCount,
} from './toolForm';

const BEARER = { kind: 'bearer' as const, header_names: [], hint: 'Bearer sk-ab…xyz' };
const HEADERS = { kind: 'headers' as const, header_names: ['X-Api-Key'], hint: null };

function form(extra: Partial<ReturnType<typeof emptyRegisterForm>> = {}) {
  return {
    ...emptyRegisterForm(),
    name: '客户系统',
    serverUrl: 'https://a.example.com/mcp',
    ...extra,
  };
}

describe('toolForm', () => {
  it('is ready once the credentials of the chosen auth are filled', () => {
    expect(connectionReady(form())).toBe(true);
    expect(connectionReady(form({ serverUrl: ' ' }))).toBe(false);
    expect(connectionReady(form({ authKind: 'bearer' }))).toBe(false);
    expect(connectionReady(form({ authKind: 'bearer', token: 'sk' }))).toBe(true);
    expect(
      connectionReady(form({ authKind: 'headers', headers: [{ name: 'X', value: '' }] })),
    ).toBe(false);
  });

  it('rejects non-http addresses and forbidden or too many headers', () => {
    expect(registerErrors(form({ serverUrl: 'ftp://a.example.com' })).serverUrl).toBe('地址不合法');
    expect(registerErrors(form({ serverUrl: 'http://10.0.0.8:9000/mcp' })).serverUrl).toBe('');
    expect(authHeadersError([{ name: 'Mcp-Session-Id', value: 'x' }])).toBe(
      '不能使用的请求头：Mcp-Session-Id',
    );
    expect(authHeadersError([{ name: 'Host', value: 'x' }])).toBe('不能使用的请求头：Host');
    const many = ['A', 'B', 'C', 'D', 'E', 'F'].map((name) => ({ name: `X-${name}`, value: 'v' }));
    expect(authHeadersError(many)).toBe('最多 5 个请求头');
    expect(authHeadersError([])).toBe('至少添加一个请求头');
    expect(authHeadersError([{ name: `X-${'a'.repeat(63)}`, value: 'v' }])).toBe(
      '请求头名最多 64 个字符',
    );
  });

  it('keeps earlier choices for operations whose definition did not change', () => {
    const first = choicesOf([preview('a'), preview('b', { side_effect: false })]);
    expect(first).toEqual([
      { name: 'a', definition_hash: hash('a'), enabled: true, side_effect: true },
      { name: 'b', definition_hash: hash('a'), enabled: true, side_effect: false },
    ]);
    const edited = [
      { ...first[0]!, enabled: false },
      { ...first[1]!, side_effect: true },
    ];
    const next = choicesOf([preview('a'), preview('b', { definition_hash: hash('c') })], edited);
    expect(next).toEqual([
      { name: 'a', definition_hash: hash('a'), enabled: false, side_effect: true },
      { name: 'b', definition_hash: hash('c'), enabled: true, side_effect: true },
    ]);
    expect(unconfirmedCount(first)).toBe(1);
    expect(unconfirmedCount([{ ...first[1]!, enabled: false }])).toBe(0);
  });

  it('builds the payload in milliseconds, sharing credentials when there are none', () => {
    const payload = registerPayload(
      form({ description: '  ', credentialMode: 'per_binding', timeoutSeconds: 12 }),
      [],
    );
    expect(payload).toMatchObject({
      description: null,
      auth: { kind: 'none' },
      credential_mode: 'shared',
      timeout_ms: 12000,
    });
    const headers = registerPayload(
      form({
        authKind: 'headers',
        credentialMode: 'per_binding',
        headers: [
          { name: ' X-Api-Key ', value: ' k ' },
          { name: '', value: '' },
        ],
      }),
      [],
    );
    expect(headers.auth).toEqual({ kind: 'headers', headers: [{ name: 'X-Api-Key', value: 'k' }] });
    expect(headers.credential_mode).toBe('per_binding');
  });

  it('sends only what the replacement changes', () => {
    const blank = replacementForm(BEARER);
    expect(connectionPatch(blank, BEARER)).toBeUndefined();
    expect(connectionPatch({ ...blank, token: 'sk-new' }, BEARER)).toEqual({
      auth: { kind: 'bearer', token: 'sk-new' },
    });
    expect(connectionPatch({ ...blank, serverUrl: ' https://b.example.com/mcp ' }, BEARER)).toEqual(
      { server_url: 'https://b.example.com/mcp' },
    );
    expect(connectionPatch({ ...blank, authKind: 'none' }, BEARER)).toEqual({
      auth: { kind: 'none' },
    });
  });

  it('asks for every header value again once the headers change', () => {
    const blank = replacementForm(HEADERS);
    expect(blank.headers).toEqual([{ name: 'X-Api-Key', value: '' }]);
    expect(connectionPatch(blank, HEADERS)).toBeUndefined();
    const renamed = { ...blank, headers: [{ name: 'X-Key', value: '' }] };
    expect(replacementErrors(renamed, HEADERS).headers).toBe('名称和值都要填写');
    expect(replacementErrors({ ...blank, authKind: 'bearer' }, HEADERS).token).toBe('请填写令牌');
    expect(replacementErrors({ ...blank, serverUrl: 'not a url' }, HEADERS).serverUrl).toBe(
      '地址不合法',
    );
  });
});
