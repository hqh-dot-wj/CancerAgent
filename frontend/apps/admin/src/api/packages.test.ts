import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  activatePackageVersion,
  getSkillFile,
  getToolPackage,
  getToolSkill,
  installPackage,
  packageIssues,
  updatePackageConfig,
  upgradePackage,
} from './packages';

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

function callOf(fetchMock: ReturnType<typeof stubFetch>, index = 0) {
  const [url, init] = fetchMock.mock.calls[index] ?? [];
  return {
    url: String(url),
    method: init?.method,
    headers: (init?.headers ?? {}) as Record<string, string>,
    body: init?.body ? JSON.parse(String(init.body)) : undefined,
  };
}

const TARGET = { version: '1.1.0', permissions_sha256: 'e'.repeat(64) };

describe('packages api', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('installs with the confirmed permissions and an idempotency key', async () => {
    const fetchMock = stubFetch(json(201, { id: 'tl_1' }));
    const body = { package_id: 'com.example/orders', name: '订单', ...TARGET };
    expect((await installPackage(body, 'key-1')).id).toBe('tl_1');
    const call = callOf(fetchMock);
    expect(call).toMatchObject({ url: '/api/admin/v1/tools/install', method: 'POST', body });
    expect(call.headers['Idempotency-Key']).toBe('key-1');
  });

  it('keeps the issues of an invalid package', async () => {
    const issues = [{ code: 'x', path: 'manifest.json', message: '缺字段' }, { broken: true }];
    stubFetch(json(409, { title: 'x', status: 409, code: 'PACKAGE_INVALID', issues }));
    const error = await installPackage({ package_id: 'a/b', ...TARGET }, 'k').catch(
      (cause: unknown) => cause,
    );
    expect(packageIssues(error)).toEqual([issues[0]]);
    expect(packageIssues(new Error('x'))).toEqual([]);
  });

  it('upgrades, switches and saves config on the package of a tool', async () => {
    const fetchMock = stubFetch(json(200, {}), json(200, {}), json(200, {}), json(200, {}));
    await getToolPackage('tl 1');
    await upgradePackage('tl 1', TARGET);
    await activatePackageVersion('tl 1', TARGET);
    await updatePackageConfig({ id: 'tl 1', etag: 'W/"3"' }, { config: { a: 1 }, secrets: {} });

    const calls = [0, 1, 2, 3].map((index) => callOf(fetchMock, index));
    expect(calls.map((call) => call.url)).toEqual([
      '/api/admin/v1/tools/tl%201/package',
      '/api/admin/v1/tools/tl%201/package/upgrade',
      '/api/admin/v1/tools/tl%201/package/activate',
      '/api/admin/v1/tools/tl%201/package/config',
    ]);
    expect(calls[1]?.body).toEqual(TARGET);
    expect(calls[2]?.body).toEqual(TARGET);
    expect(calls[3]).toMatchObject({ method: 'PUT', body: { config: { a: 1 }, secrets: {} } });
    expect(calls[3]?.headers['If-Match']).toBe('W/"3"');
  });

  it('reads the skill and one of its files by path', async () => {
    const fetchMock = stubFetch(json(200, {}), json(200, {}));
    await getToolSkill('t1');
    await getSkillFile('t1', 'scripts/a b.py');
    expect(callOf(fetchMock, 0).url).toBe('/api/admin/v1/tools/t1/skill');
    expect(callOf(fetchMock, 1).url).toBe(
      '/api/admin/v1/tools/t1/skill/file?path=scripts%2Fa+b.py',
    );
  });
});
