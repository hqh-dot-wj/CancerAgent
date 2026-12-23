import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiPath, bindStatusHandlers, request, StoreApiError } from './http';

/** 换掉 fetch，记下最后一次请求 */
function stubFetch(response: () => Response) {
  const fetchMock = vi.fn<(url: string, init: RequestInit) => Promise<Response>>();
  fetchMock.mockImplementation(async () => response());
  vi.stubGlobal('fetch', fetchMock);
  return {
    url: () => fetchMock.mock.lastCall?.[0],
    init: () => fetchMock.mock.lastCall?.[1],
    headers: () => new Headers(fetchMock.mock.lastCall?.[1].headers),
  };
}

function problem(status: number, body: object): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/problem+json' },
  });
}

async function failureOf(task: Promise<unknown>): Promise<StoreApiError> {
  const error = await task.then(
    () => undefined,
    (reason: unknown) => reason,
  );
  expect(error).toBeInstanceOf(StoreApiError);
  return error as StoreApiError;
}

afterEach(() => {
  bindStatusHandlers(undefined);
  vi.unstubAllGlobals();
});

describe('request', () => {
  it('每个请求都带 Cookie 和 X-Store-Client', async () => {
    const sent = stubFetch(() => Response.json({ ok: true }));
    expect(await request('/me')).toEqual({ ok: true });
    expect(sent.url()).toBe('/store/api/v1/me');
    expect(sent.init()?.credentials).toBe('include');
    expect(sent.headers().get('X-Store-Client')).toBe('store-web');
  });

  it('对象按 JSON 发；表单原样发，不自己写 Content-Type，不然缺了边界', async () => {
    const sent = stubFetch(() => Response.json({}));
    await request('/auth/login', { method: 'POST', body: { email: 'owner@example.test' } });
    expect(sent.headers().get('Content-Type')).toBe('application/json');
    expect(sent.init()?.body).toBe('{"email":"owner@example.test"}');

    const form = new FormData();
    await request('/packages/uploads', { method: 'POST', body: form });
    expect(sent.headers().has('Content-Type')).toBe(false);
    expect(sent.init()?.body).toBe(form);
  });

  it('查询参数做编码，没填的不发', async () => {
    const sent = stubFetch(() => Response.json({}));
    await request('/packages', { query: { q: '天气 a&b', type: undefined, status: '', limit: 0 } });
    const url = new URL(String(sent.url()), 'http://store.test');
    expect([...url.searchParams]).toEqual([
      ['q', '天气 a&b'],
      ['limit', '0'],
    ]);
  });

  it('204 没有响应体，返回 undefined', async () => {
    stubFetch(() => new Response(null, { status: 204 }));
    expect(await request('/auth/logout', { method: 'POST' })).toBeUndefined();
  });

  it('problem+json 转成带错误码、说明、逐条问题和请求编号的错误', async () => {
    const issues = [{ code: 'MANIFEST_INVALID', path: 'manifest.json#/id', message: '格式不对' }];
    const body = {
      title: '包不合规',
      code: 'PACKAGE_INVALID',
      detail: '有 1 处问题',
      request_id: 'req-1',
      issues,
    };
    stubFetch(() => problem(422, body));
    expect(await failureOf(request('/packages/uploads', { method: 'POST' }))).toMatchObject({
      status: 422,
      code: 'PACKAGE_INVALID',
      title: '包不合规',
      detail: '有 1 处问题',
      requestId: 'req-1',
      issues,
    });
  });

  it('网关给的网页、解析不了的 JSON 也转成错误，没有错误码', async () => {
    stubFetch(() => new Response('<html>', { status: 502, statusText: 'Bad Gateway' }));
    expect(await failureOf(request('/me'))).toMatchObject({
      status: 502,
      code: undefined,
      issues: [],
    });
    const headers = { 'Content-Type': 'application/json' };
    stubFetch(() => new Response('{', { status: 500, headers }));
    expect(await failureOf(request('/me'))).toMatchObject({ status: 500, code: undefined });
  });

  it('issues 的格式不对时不报错，缺的字段当空串', async () => {
    stubFetch(() => problem(422, { code: 'PACKAGE_INVALID', issues: [null, { path: 1 }] }));
    const empty = { code: '', path: '', message: '' };
    expect((await failureOf(request('/x'))).issues).toEqual([empty, empty]);
    stubFetch(() => problem(422, { code: 'PACKAGE_INVALID', issues: 'none' }));
    expect((await failureOf(request('/x'))).issues).toEqual([]);
  });

  it('401 和 403 通知绑定的处理，别的状态不通知', async () => {
    const onUnauthorized = vi.fn();
    const onForbidden = vi.fn();
    bindStatusHandlers({ onUnauthorized, onForbidden });
    for (const status of [401, 403, 404]) {
      stubFetch(() => problem(status, { code: `CODE_${status}` }));
      await failureOf(request('/x'));
    }
    expect(onUnauthorized.mock.calls).toEqual([[expect.objectContaining({ code: 'CODE_401' })]]);
    expect(onForbidden.mock.calls).toEqual([[expect.objectContaining({ code: 'CODE_403' })]]);
  });
});

describe('apiPath', () => {
  it('参数里的斜杠、问号、百分号都编码，不会多出一段路径或者查询参数', () => {
    expect(apiPath`/packages/${'com.example'}/${'a/b?c%2F#'}`).toBe(
      '/packages/com.example/a%2Fb%3Fc%252F%23',
    );
  });

  it('. 和 .. 直接拒绝：编码以后浏览器仍当成上一级目录', () => {
    expect(() => apiPath`/packages/${'..'}/tool`).toThrow(RangeError);
    expect(() => apiPath`/links/${'.'}`).toThrow(RangeError);
  });
});
