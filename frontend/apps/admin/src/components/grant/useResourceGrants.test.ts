import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { effectScope, nextTick, reactive } from 'vue';
import type { GrantListOut, ResourceKey } from '@/api/grants';
import { showProblem } from '@/api/problem';
import { useResourceGrants } from './useResourceGrants';

vi.mock('@/api/problem', () => ({ showProblem: vi.fn() }));

function listOf(name: string): GrantListOut {
  return {
    resource: { resource_type: 'knowledge_base', resource_id: name, name },
    owner: null,
    my_actions: ['grant'],
    grantable_levels: [1, 2, 3],
    can_grant_everyone: false,
    items: [],
  };
}

function json(body: unknown, status = 200): Response {
  const type = status < 400 ? 'application/json' : 'application/problem+json';
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': type } });
}

function problem(status: number, code: string): Response {
  return json({ type: 'about:blank', title: code, status, code }, status);
}

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>;
let stop: (() => void) | undefined;

function start(resource: ResourceKey) {
  const scope = effectScope();
  const panel = scope.run(() => useResourceGrants(() => resource));
  stop = () => scope.stop();
  if (!panel) {
    throw new Error('scope did not run');
  }
  return panel;
}

describe('useResourceGrants', () => {
  beforeEach(() => {
    fetchMock = vi.fn<typeof fetch>(async () => json(listOf('kb1')));
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    stop?.();
    stop = undefined;
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it('loads the grants of the resource', async () => {
    const panel = start({ resourceType: 'knowledge_base', resourceId: 'kb 1' });
    expect(panel.status).toBe('loading');
    await vi.waitFor(() => expect(panel.status).toBe('ready'));

    expect(String(fetchMock.mock.calls[0]?.[0])).toBe(
      '/api/admin/v1/iam/resources/knowledge_base/kb%201/grants',
    );
    expect(panel.data?.grantable_levels).toEqual([1, 2, 3]);
    expect(panel.loading).toBe(false);
  });

  it.each([403, 404])('shows the denied state on %i without an error message', async (status) => {
    fetchMock.mockResolvedValue(problem(status, 'PERMISSION_DENIED'));
    const panel = start({ resourceType: 'agent', resourceId: 'a1' });
    await vi.waitFor(() => expect(panel.status).toBe('denied'));

    expect(showProblem).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('reports other failures as failed and can retry', async () => {
    fetchMock.mockResolvedValueOnce(problem(500, 'INTERNAL'));
    const panel = start({ resourceType: 'tool', resourceId: 't1' });
    await vi.waitFor(() => expect(panel.status).toBe('failed'));

    await panel.reload();
    expect(panel.status).toBe('ready');
  });

  it('reloads after a successful change', async () => {
    const panel = start({ resourceType: 'model', resourceId: 'm1' });
    await vi.waitFor(() => expect(panel.status).toBe('ready'));
    const task = vi.fn(async () => undefined);

    await expect(panel.mutate(task)).resolves.toBe(true);
    expect(task).toHaveBeenCalledWith({ resourceType: 'model', resourceId: 'm1' });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(showProblem).not.toHaveBeenCalled();
  });

  it('shows the error and still reloads after a failed change', async () => {
    const panel = start({ resourceType: 'model', resourceId: 'm1' });
    await vi.waitFor(() => expect(panel.status).toBe('ready'));
    const error = new Error('boom');

    await expect(panel.mutate(() => Promise.reject(error))).resolves.toBe(false);
    expect(showProblem).toHaveBeenCalledWith(error);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('switches to denied when a change takes away my access', async () => {
    const panel = start({ resourceType: 'knowledge_base', resourceId: 'kb1' });
    await vi.waitFor(() => expect(panel.status).toBe('ready'));
    fetchMock.mockResolvedValue(problem(403, 'PERMISSION_DENIED'));

    await expect(panel.mutate(async () => undefined)).resolves.toBe(true);
    expect(panel.status).toBe('denied');
    expect(showProblem).not.toHaveBeenCalled();
  });

  it('keeps only the latest response when the resource changes', async () => {
    let resolveSlow: (response: Response) => void = () => {};
    const slow = new Promise<Response>((resolve) => {
      resolveSlow = resolve;
    });
    fetchMock.mockImplementationOnce(() => slow);
    fetchMock.mockImplementationOnce(async () => json(listOf('kb2')));
    const resource = reactive<ResourceKey>({ resourceType: 'knowledge_base', resourceId: 'kb1' });
    const panel = start(resource);

    resource.resourceId = 'kb2';
    await nextTick();
    await vi.waitFor(() => expect(panel.data?.resource.resource_id).toBe('kb2'));
    const firstSignal = fetchMock.mock.calls[0]?.[1]?.signal;
    expect(firstSignal?.aborted).toBe(true);

    resolveSlow(json(listOf('kb1')));
    await Promise.resolve();
    expect(panel.data?.resource.resource_id).toBe('kb2');
    expect(panel.status).toBe('ready');
  });
});
