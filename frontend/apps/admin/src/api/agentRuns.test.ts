import { problemIssues } from '@agent-platform/api-client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  cancelRun,
  createDebugRun,
  getRun,
  getRunStep,
  listDebugRuns,
  listRunSteps,
  runEventsUrl,
} from './agentRuns';

const ISSUE = { code: 'FIELD_REQUIRED', level: 'error', message: '没有选模型', node_id: 'agent' };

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
    body: init?.body ? JSON.parse(String(init.body)) : undefined,
  };
}

describe('agent runs api', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('starts a debug run and keeps the issues of GRAPH_INVALID', async () => {
    const fetchMock = stubFetch(
      json(202, { run_id: 'r1', debug_session_id: 's1' }),
      json(400, { title: '图里有错误', status: 400, code: 'GRAPH_INVALID', issues: [ISSUE] }),
    );
    const body = { draft_revision: 12, inputs: { query: '退货怎么办理？' }, mode: 'full' as const };

    await expect(createDebugRun('a1', body)).resolves.toEqual({
      run_id: 'r1',
      debug_session_id: 's1',
    });
    expect(callOf(fetchMock)).toEqual({
      url: '/api/admin/v1/agents/a1/debug-runs',
      method: 'POST',
      body,
    });
    const error = await createDebugRun('a1', body).catch((e: unknown) => e);
    expect(problemIssues(error)).toEqual([ISSUE]);
  });

  it('lists my debug runs of a session', async () => {
    const fetchMock = stubFetch(
      json(200, { items: [{ id: 'r1' }], next_cursor: 'c2', has_more: true, total_capped: false }),
    );
    const page = await listDebugRuns('a1', { debug_session_id: 's1', cursor: 'c1' });
    expect(page).toMatchObject({ items: [{ id: 'r1' }], next_cursor: 'c2', total: 1 });
    expect(callOf(fetchMock).url).toBe(
      '/api/admin/v1/agents/a1/debug-runs?debug_session_id=s1&cursor=c1',
    );
  });

  it('reads, cancels and steps through a run', async () => {
    const fetchMock = stubFetch(
      json(200, { id: 'r 1', status: 'running' }),
      new Response(null, { status: 202 }),
      json(200, [{ id: 'st1' }]),
      json(200, { id: 'st 1', input: { query: '你好' } }),
    );

    await getRun('r 1');
    await expect(cancelRun('r 1')).resolves.toBeUndefined();
    await expect(listRunSteps('r 1')).resolves.toEqual([{ id: 'st1' }]);
    await getRunStep('r 1', 'st 1');

    expect(fetchMock.mock.calls.map(([url]) => String(url))).toEqual([
      '/api/admin/v1/runs/r%201',
      '/api/admin/v1/runs/r%201/cancel',
      '/api/admin/v1/runs/r%201/steps',
      '/api/admin/v1/runs/r%201/steps/st%201',
    ]);
    expect(callOf(fetchMock, 1).method).toBe('POST');
  });

  it('builds the event stream address under the API base', () => {
    expect(runEventsUrl('r 1')).toBe('/api/admin/v1/runs/r%201/events');
  });
});
