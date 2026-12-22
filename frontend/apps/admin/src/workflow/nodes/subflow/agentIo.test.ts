import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AgentIoOut } from '@/api/agents';
import { flush } from '@/testing';
import { problem } from '@/views/agents/debug/testing/fixtures';
import {
  agentBrief,
  agentIoOf,
  agentIoProblem,
  listUsableAgents,
  refreshAgentIo,
  rememberAgents,
  requestAgentIo,
  resetAgentIo,
} from './agentIo';

const listAgents = vi.fn();
const getAgentIo = vi.fn();

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  listAgents: (...args: unknown[]) => listAgents(...args),
  getAgentIo: (...args: unknown[]) => getAgentIo(...args),
}));

const IO: AgentIoOut = {
  agent_id: 'a1',
  version_id: 'v1',
  name: '摘要',
  description: '把长文压成三句话',
  kind: 'task',
  inputs: [],
  outputs: [{ name: 'summary', type: 'string' }],
};

describe('agent io cache', () => {
  afterEach(() => {
    resetAgentIo();
    vi.clearAllMocks();
  });

  it('asks once per target and keeps the name, description and kind', async () => {
    getAgentIo.mockResolvedValue(IO);
    requestAgentIo(['a1', 'a1', null, '']);
    requestAgentIo(['a1']);
    await vi.waitFor(() => expect(agentIoOf('a1')).toEqual(IO));
    expect(getAgentIo).toHaveBeenCalledTimes(1);
    expect(agentBrief('a1')).toEqual({
      name: '摘要',
      description: '把长文压成三句话',
      kind: 'task',
    });
    requestAgentIo(['a1']);
    expect(getAgentIo).toHaveBeenCalledTimes(1);
    // 选目标、刷新时重查
    await refreshAgentIo('a1');
    expect(getAgentIo).toHaveBeenCalledTimes(2);
  });

  it('remembers refusals by status and does not ask again', async () => {
    getAgentIo.mockImplementation((id: string) => {
      const status = { gone: 404, denied: 403, draft: 409 }[id] ?? 500;
      return Promise.reject(problem(status, 'X'));
    });
    await expect(refreshAgentIo('gone')).resolves.toBeNull();
    await expect(refreshAgentIo('denied')).resolves.toBeNull();
    await expect(refreshAgentIo('draft')).resolves.toBeNull();
    expect([agentIoProblem('gone'), agentIoProblem('denied'), agentIoProblem('draft')]).toEqual([
      'SUBFLOW_NOT_FOUND',
      'SUBFLOW_NOT_USABLE',
      'SUBFLOW_NOT_PUBLISHED',
    ]);
    requestAgentIo(['gone', 'denied', 'draft']);
    expect(getAgentIo).toHaveBeenCalledTimes(3);
  });

  it('does not keep network or server failures: refresh throws, background asks stay quiet', async () => {
    getAgentIo.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await expect(refreshAgentIo('a1')).rejects.toThrow('Failed to fetch');
    expect(agentIoProblem('a1')).toBeNull();

    getAgentIo.mockRejectedValueOnce(problem(500, 'INTERNAL_ERROR'));
    requestAgentIo(['a1']);
    await vi.waitFor(() => expect(getAgentIo).toHaveBeenCalledTimes(2));
    // 等这次失败收尾（正在查的不会再发一次）
    await flush();
    expect(agentIoProblem('a1')).toBeNull();

    getAgentIo.mockResolvedValue(IO);
    requestAgentIo(['a1']);
    await vi.waitFor(() => expect(agentIoOf('a1')).toEqual(IO));
  });

  it('a later success clears an old refusal', async () => {
    getAgentIo.mockRejectedValueOnce(problem(409, 'AGENT_NOT_PUBLISHED'));
    await refreshAgentIo('a1');
    expect(agentIoProblem('a1')).toBe('SUBFLOW_NOT_PUBLISHED');
    getAgentIo.mockResolvedValue(IO);
    await refreshAgentIo('a1');
    expect(agentIoProblem('a1')).toBeNull();
    expect(agentIoOf('a1')).toEqual(IO);
  });

  it('searches usable published agents by name and remembers what it finds', async () => {
    const item = { id: 'a2', name: '客服', description: '', kind: 'chat' as const };
    listAgents.mockResolvedValue({ items: [item] });
    const signal = new AbortController().signal;
    await expect(listUsableAgents('  客  ', signal)).resolves.toEqual([item]);
    expect(listAgents).toHaveBeenCalledWith(
      { q: '客', action: 'use', published: true, limit: 50 },
      signal,
    );
    await listUsableAgents('');
    expect(listAgents).toHaveBeenLastCalledWith(
      { q: undefined, action: 'use', published: true, limit: 50 },
      undefined,
    );
    rememberAgents([item]);
    expect(agentBrief('a2')).toEqual({ name: '客服', description: '', kind: 'chat' });
  });
});
