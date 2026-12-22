import { ProblemDetailError, problemIssues } from '@agent-platform/api-client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  createAgent,
  deleteAgent,
  type DraftOut,
  getAgent,
  getAgentVersion,
  getDraft,
  getDraftIssues,
  listAgents,
  listAgentVersions,
  publishAgent,
  restoreDraft,
  rollbackAgent,
  saveDraft,
  updateAgent,
} from './agents';

const GRAPH = { dsl_version: 1, kind: 'chat', nodes: [], edges: [] } as DraftOut['graph'];
const DRAFT = {
  graph: GRAPH,
  revision: 4,
  shape: 'simple',
  issues: [],
  has_unpublished_changes: true,
} as unknown as DraftOut;
const ISSUE = { code: 'MODEL_NOT_USABLE', level: 'error', message: '没有模型的使用权' };

function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  const type = status >= 400 ? 'application/problem+json' : 'application/json';
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': type, ...headers },
  });
}

function graphInvalid(): Response {
  return json(400, { title: '图里有错误', status: 400, code: 'GRAPH_INVALID', issues: [ISSUE] });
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

describe('agents api', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists agents with the filters and fills in the page total', async () => {
    const item = { id: 'a1', name: '客服' };
    const fetchMock = stubFetch(
      json(200, { items: [item], next_cursor: null, has_more: false, total_capped: false }),
    );

    const page = await listAgents({ q: '客服', kind: 'chat', action: 'use', cursor: 'c1' });
    expect(page).toEqual({
      items: [item],
      next_cursor: null,
      has_more: false,
      total: 1,
      total_capped: false,
    });
    expect(callOf(fetchMock).url).toBe(
      '/api/admin/v1/agents?q=%E5%AE%A2%E6%9C%8D&kind=chat&action=use&cursor=c1',
    );
  });

  it('creates with an idempotency key, then reads, updates and deletes by id', async () => {
    const fetchMock = stubFetch(
      json(201, { id: 'a 1' }),
      json(200, { id: 'a 1' }),
      json(200, { id: 'a 1' }),
      new Response(null, { status: 204 }),
    );

    await createAgent({ name: '客服', kind: 'chat', description: '' }, 'key-1');
    await getAgent('a 1');
    await updateAgent('a 1', { name: '售后' });
    await expect(deleteAgent('a 1')).resolves.toBeUndefined();

    const create = callOf(fetchMock, 0);
    expect(create).toMatchObject({ url: '/api/admin/v1/agents', method: 'POST' });
    expect(create.headers['Idempotency-Key']).toBe('key-1');
    expect(create.body).toEqual({ name: '客服', kind: 'chat', description: '' });
    expect(callOf(fetchMock, 1)).toMatchObject({ url: '/api/admin/v1/agents/a%201' });
    expect(callOf(fetchMock, 2)).toMatchObject({ method: 'PATCH', body: { name: '售后' } });
    expect(callOf(fetchMock, 3)).toMatchObject({ url: '/api/admin/v1/agents/a%201' });
    expect(callOf(fetchMock, 3).method).toBe('DELETE');
  });

  it('reads the draft with its ETag and saves it with If-Match', async () => {
    const fetchMock = stubFetch(
      json(200, DRAFT, { etag: '"r4"' }),
      json(200, { ...DRAFT, revision: 5 }, { etag: '"r5"' }),
    );

    await expect(getDraft('a1')).resolves.toEqual({ data: DRAFT, etag: '"r4"' });
    const saved = await saveDraft('a1', GRAPH, '"r4"');
    expect(saved).toMatchObject({ data: { revision: 5 }, etag: '"r5"' });

    expect(callOf(fetchMock, 0)).toMatchObject({ url: '/api/admin/v1/agents/a1/draft' });
    const put = callOf(fetchMock, 1);
    expect(put).toMatchObject({ method: 'PUT', body: { graph: GRAPH } });
    expect(put.headers['If-Match']).toBe('"r4"');
  });

  it('checks the draft by the publish standard', async () => {
    const fetchMock = stubFetch(json(200, { revision: 4, issues: [ISSUE] }));
    await expect(getDraftIssues('a1')).resolves.toEqual({ revision: 4, issues: [ISSUE] });
    expect(callOf(fetchMock).url).toBe('/api/admin/v1/agents/a1/draft/issues?scope=publish');
  });

  it('publishes with the draft ETag and keeps the issues of GRAPH_INVALID', async () => {
    const fetchMock = stubFetch(json(201, { id: 'v4', version: 4 }), graphInvalid());

    await expect(publishAgent('a1', { note: '上线' }, '"r4"')).resolves.toEqual({
      id: 'v4',
      version: 4,
    });
    const publish = callOf(fetchMock, 0);
    expect(publish).toMatchObject({
      url: '/api/admin/v1/agents/a1/publish',
      method: 'POST',
      body: { note: '上线' },
    });
    expect(publish.headers['If-Match']).toBe('"r4"');

    const error = await publishAgent('a1', { note: '' }, '"r4"').catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ProblemDetailError);
    expect(problemIssues(error)).toEqual([ISSUE]);
  });

  it('rolls back to a version, keeping the issues when the target is invalid', async () => {
    const fetchMock = stubFetch(json(200, { id: 'a1' }), graphInvalid());

    await expect(rollbackAgent('a1', 'v3')).resolves.toEqual({ id: 'a1' });
    expect(callOf(fetchMock, 0)).toMatchObject({
      url: '/api/admin/v1/agents/a1/rollback',
      method: 'POST',
      body: { version_id: 'v3' },
    });
    const error = await rollbackAgent('a1', 'v2').catch((e: unknown) => e);
    expect(problemIssues(error)).toEqual([ISSUE]);
  });

  it('lists and reads versions, and restores the draft from one', async () => {
    const fetchMock = stubFetch(
      json(200, { items: [], next_cursor: null, has_more: false, total: 0, total_capped: false }),
      json(200, { id: 'v 3', graph: GRAPH, shape: 'simple' }),
      json(200, { ...DRAFT, revision: 6 }, { etag: '"r6"' }),
    );

    await listAgentVersions('a1', 'c2');
    await getAgentVersion('a1', 'v 3');
    const restored = await restoreDraft('a1', 'v 3', '"r5"');

    expect(callOf(fetchMock, 0).url).toBe('/api/admin/v1/agents/a1/versions?cursor=c2');
    expect(callOf(fetchMock, 1).url).toBe('/api/admin/v1/agents/a1/versions/v%203');
    const restore = callOf(fetchMock, 2);
    expect(restore).toMatchObject({
      url: '/api/admin/v1/agents/a1/versions/v%203/restore-draft',
      method: 'POST',
      body: undefined,
    });
    expect(restore.headers['If-Match']).toBe('"r5"');
    expect(restored).toMatchObject({ data: { revision: 6 }, etag: '"r6"' });
  });
});
