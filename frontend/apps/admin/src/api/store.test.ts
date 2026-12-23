import { problemCode } from '@agent-platform/api-client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  getStorePackage,
  getStoreReadme,
  getStoreStatus,
  getStoreVersion,
  listStorePackages,
  requestStoreSync,
  storeIconUrl,
} from './store';

function json(status: number, body: unknown): Response {
  const type = status >= 400 ? 'application/problem+json' : 'application/json';
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': type } });
}

function stubFetch(...responses: Response[]) {
  const fetchMock = vi.fn<typeof fetch>();
  for (const response of responses) {
    fetchMock.mockResolvedValueOnce(response);
  }
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function urlsOf(fetchMock: ReturnType<typeof stubFetch>): string[] {
  return fetchMock.mock.calls.map(([url]) => String(url));
}

describe('store api', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('reads the status and requests a sync', async () => {
    const fetchMock = stubFetch(json(200, { health: 'ok' }), json(202, { syncing: true }));
    expect((await getStoreStatus()).health).toBe('ok');
    expect((await requestStoreSync()).syncing).toBe(true);
    expect(urlsOf(fetchMock)).toEqual(['/api/admin/v1/store/status', '/api/admin/v1/store/sync']);
    expect(fetchMock.mock.calls[1]?.[1]?.method).toBe('POST');
  });

  it('keeps the problem code when the store is not enabled', async () => {
    stubFetch(json(404, { title: 'x', status: 404, code: 'STORE_NOT_ENABLED' }));
    const error = await getStoreStatus().catch((cause: unknown) => cause);
    expect(problemCode(error)).toBe('STORE_NOT_ENABLED');
  });

  it('lists packages with the filters and fills in the total', async () => {
    const fetchMock = stubFetch(
      json(200, {
        items: [{ id: 'a/b' }],
        next_cursor: null,
        has_more: false,
        total_capped: false,
      }),
    );
    const page = await listStorePackages({ q: '订单', type: 'skill', risk: 'L2' });
    expect(page.total).toBe(1);
    expect(urlsOf(fetchMock)).toEqual([
      '/api/admin/v1/store/packages?q=%E8%AE%A2%E5%8D%95&type=skill&risk=L2',
    ]);
  });

  it('puts both parts of the package id in the path, encoded', async () => {
    const fetchMock = stubFetch(json(200, {}), json(200, {}), json(200, { text: '' }));
    await getStorePackage('com.example/orders');
    await getStoreVersion('com.example/orders', '1.0.0+build 1');
    await getStoreReadme('com.example/a?b', '1.0.0');
    expect(urlsOf(fetchMock)).toEqual([
      '/api/admin/v1/store/packages/com.example/orders',
      '/api/admin/v1/store/packages/com.example/orders/versions/1.0.0%2Bbuild%201',
      '/api/admin/v1/store/packages/com.example/a%3Fb/versions/1.0.0/readme',
    ]);
    expect(storeIconUrl('com.example/orders', '1.0.0')).toBe(
      '/api/admin/v1/store/packages/com.example/orders/versions/1.0.0/icon',
    );
  });
});
