import { problemCode, problemExtensions } from '@agent-platform/api-client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  approveToolOperation,
  createEgressRule,
  createTool,
  deleteEgressRule,
  deleteTool,
  disableTool,
  getToolOperation,
  listEgressRules,
  listTools,
  syncTool,
  testToolConnection,
  updateEgressRule,
  updateTool,
  updateToolConnection,
  updateToolOperation,
} from './tools';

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

const TOOL = { id: 'tl 1', etag: 'W/"3"' };

describe('tools api', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists tools with the filters and fills in the page total', async () => {
    const fetchMock = stubFetch(
      json(200, { items: [{ id: 't1' }], next_cursor: null, has_more: false, total_capped: false }),
    );
    const page = await listTools({ q: '客户', status: 'enabled', cursor: 'c1' });

    expect(page.total).toBe(1);
    expect(callOf(fetchMock).url).toBe(
      '/api/admin/v1/tools?q=%E5%AE%A2%E6%88%B7&status=enabled&cursor=c1',
    );
  });

  it('tests a connection, then registers with an idempotency key', async () => {
    const fetchMock = stubFetch(json(200, { operations: [] }), json(201, { id: 'tl_1' }));
    const auth = { kind: 'bearer' as const, token: 'sk' };

    await testToolConnection({ server_url: 'https://crm.example.com/mcp', auth });
    await createTool(
      {
        name: '客户系统',
        server_url: 'https://crm.example.com/mcp',
        auth,
        credential_mode: 'shared',
        timeout_ms: 30000,
        operations: [],
      },
      'key-1',
    );

    expect(callOf(fetchMock, 0)).toMatchObject({
      url: '/api/admin/v1/tools/test-connection',
      method: 'POST',
      body: { server_url: 'https://crm.example.com/mcp', auth },
    });
    const create = callOf(fetchMock, 1);
    expect(create).toMatchObject({ url: '/api/admin/v1/tools', method: 'POST' });
    expect(create.headers['Idempotency-Key']).toBe('key-1');
  });

  it('updates settings and the connection with If-Match', async () => {
    const fetchMock = stubFetch(json(200, { id: 'tl 1' }), json(200, { id: 'tl 1' }));

    await updateTool(TOOL, { timeout_ms: 45000 });
    await updateToolConnection(TOOL, { server_url: 'https://crm2.example.com/mcp' });

    const patch = callOf(fetchMock, 0);
    expect(patch).toMatchObject({ url: '/api/admin/v1/tools/tl%201', method: 'PATCH' });
    expect(patch.headers['If-Match']).toBe('W/"3"');
    const put = callOf(fetchMock, 1);
    expect(put).toMatchObject({ url: '/api/admin/v1/tools/tl%201/connection', method: 'PUT' });
    expect(put.headers['If-Match']).toBe('W/"3"');
  });

  it('disables, syncs and deletes, keeping the references of TOOL_IN_USE', async () => {
    const references = [{ agent_id: 'a1', binding_id: 'b1', alias: 'crm', in_use: true }];
    const fetchMock = stubFetch(
      json(200, { id: 'tl 1', affected_agent_count: 2 }),
      json(200, { added: [], changed: ['a'], removed: [] }),
      json(409, { title: '在用', status: 409, code: 'TOOL_IN_USE', references }),
    );

    await expect(disableTool('tl 1')).resolves.toMatchObject({ affected_agent_count: 2 });
    await syncTool('tl 1');
    const error = await deleteTool('tl 1').catch((e: unknown) => e);

    expect(callOf(fetchMock, 0)).toMatchObject({
      url: '/api/admin/v1/tools/tl%201/disable',
      method: 'POST',
    });
    expect(callOf(fetchMock, 1).url).toBe('/api/admin/v1/tools/tl%201/sync');
    expect(callOf(fetchMock, 2).method).toBe('DELETE');
    expect(problemCode(error)).toBe('TOOL_IN_USE');
    expect(problemExtensions(error)).toEqual({ references });
  });

  it('addresses operations by their encoded name and approves with the hash', async () => {
    const fetchMock = stubFetch(
      json(200, { operation: 'orders.search' }),
      json(200, { operation: 'orders.search' }),
      json(200, { operation: 'orders.search' }),
    );

    await getToolOperation('tl 1', 'orders/search');
    await updateToolOperation('tl 1', 'orders.search', { enabled: false });
    await approveToolOperation('tl 1', 'orders.search', {
      definition_hash: 'h',
      side_effect: true,
      enabled: true,
    });

    expect(callOf(fetchMock, 0).url).toBe('/api/admin/v1/tools/tl%201/operations/orders%2Fsearch');
    expect(callOf(fetchMock, 1)).toMatchObject({
      url: '/api/admin/v1/tools/tl%201/operations/orders.search',
      method: 'PATCH',
      body: { enabled: false },
    });
    expect(callOf(fetchMock, 1).headers['If-Match']).toBeUndefined();
    expect(callOf(fetchMock, 2)).toMatchObject({
      url: '/api/admin/v1/tools/tl%201/operations/orders.search/approve',
      method: 'POST',
      body: { definition_hash: 'h', side_effect: true, enabled: true },
    });
  });

  it('manages egress rules: list, create with a key, update with If-Match, delete', async () => {
    const fetchMock = stubFetch(
      json(200, []),
      json(201, { id: 'r1' }),
      json(200, { id: 'r1' }),
      new Response(null, { status: 204 }),
    );

    await listEgressRules();
    await createEgressRule(
      { scheme: 'https', host: 'api.example.com', path_prefix: '/', enabled: true },
      'key-2',
    );
    await updateEgressRule({ id: 'r 1', etag: 'W/"1"' }, { port: null });
    await expect(deleteEgressRule('r 1')).resolves.toBeUndefined();

    expect(callOf(fetchMock, 0).url).toBe('/api/admin/v1/egress-rules');
    expect(callOf(fetchMock, 1).headers['Idempotency-Key']).toBe('key-2');
    const update = callOf(fetchMock, 2);
    expect(update).toMatchObject({
      url: '/api/admin/v1/egress-rules/r%201',
      method: 'PATCH',
      body: { port: null },
    });
    expect(update.headers['If-Match']).toBe('W/"1"');
    expect(callOf(fetchMock, 3)).toMatchObject({
      url: '/api/admin/v1/egress-rules/r%201',
      method: 'DELETE',
    });
  });
});
