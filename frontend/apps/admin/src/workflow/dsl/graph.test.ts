import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import {
  applyOp,
  configPointer,
  findNode,
  type GraphOp,
  jsonPointer,
  opField,
  setIn,
} from './graph';
import type { Graph } from './types';

function agentConfig(graph: Graph): Record<string, unknown> {
  return findNode(graph, 'agent')?.config as Record<string, unknown>;
}

describe('setIn', () => {
  it('copies only the objects on the path', () => {
    const target = { a: { b: 1 }, c: { d: 2 } };
    const next = setIn(target, ['a', 'b'], 3) as typeof target;
    expect(next).toEqual({ a: { b: 3 }, c: { d: 2 } });
    expect(next).not.toBe(target);
    expect(next.c).toBe(target.c);
    expect(target.a.b).toBe(1);
  });

  it('returns the same object when the value does not change', () => {
    const target = { a: { b: 1 } };
    expect(setIn(target, ['a', 'b'], 1)).toBe(target);
    expect(setIn(target, ['a', 'missing'], undefined)).toBe(target);
  });

  it('creates missing containers, arrays when the next segment is a number', () => {
    expect(setIn({ knowledge: null }, ['knowledge', 'kb_ids', 0], 'kb')).toEqual({
      knowledge: { kb_ids: ['kb'] },
    });
    expect(setIn(undefined, ['a'], 1)).toEqual({ a: 1 });
  });

  it('deletes the key or array item when the value is undefined', () => {
    expect(setIn({ a: 1, b: 2 }, ['a'], undefined)).toEqual({ b: 2 });
    expect(setIn({ list: ['x', 'y', 'z'] }, ['list', 1], undefined)).toEqual({ list: ['x', 'z'] });
  });
});

describe('applyOp', () => {
  it('changes one config field and keeps the untouched nodes', () => {
    const graph = sampleGraph('chat');
    const next = applyOp(graph, {
      type: 'node.config',
      nodeId: 'agent',
      path: ['model', 'params', 'temperature'],
      value: 0.5,
    });
    expect(next).not.toBe(graph);
    expect(findNode(next, 'start')).toBe(findNode(graph, 'start'));
    expect(findNode(next, 'answer')).toBe(findNode(graph, 'answer'));
    expect(next.edges).toBe(graph.edges);
    expect(agentConfig(next).model).toMatchObject({ params: { temperature: 0.5 } });
    expect(agentConfig(graph).model).toMatchObject({ params: { temperature: null } });
  });

  it('returns the same graph when nothing changes or the node is missing', () => {
    const graph = sampleGraph('chat');
    const ops: GraphOp[] = [
      { type: 'node.config', nodeId: 'agent', path: ['system_prompt'], value: '' },
      { type: 'node.config', nodeId: 'ghost', path: ['query'], value: 'x' },
      { type: 'node.title', nodeId: 'agent', title: '' },
      { type: 'graph.limits', name: 'timeout_seconds', value: null },
      { type: 'graph.conversationVariables', value: [] },
    ];
    for (const op of ops) {
      expect(applyOp(graph, op), op.type).toBe(graph);
    }
  });

  it('sets titles, limits and conversation variables', () => {
    const graph = sampleGraph('chat');
    const titled = applyOp(graph, { type: 'node.title', nodeId: 'agent', title: '客服' });
    expect(findNode(titled, 'agent')?.title).toBe('客服');

    const limited = applyOp(graph, { type: 'graph.limits', name: 'timeout_seconds', value: 60 });
    expect(limited.limits).toMatchObject({ timeout_seconds: 60, max_run_tokens: null });

    const variable = { name: 'topic', type: 'string' as const, default: null, description: '' };
    const declared = applyOp(graph, { type: 'graph.conversationVariables', value: [variable] });
    expect(declared.conversation_variables).toEqual([variable]);
  });
});

describe('opField', () => {
  it('maps each operation to the node id and pointer used by issues', () => {
    expect(
      opField({ type: 'node.config', nodeId: 'agent', path: ['knowledge', 'kb_ids', 0], value: 1 }),
    ).toEqual({ nodeId: 'agent', path: '/config/knowledge/kb_ids/0' });
    expect(opField({ type: 'node.title', nodeId: 'agent', title: 'x' })).toEqual({
      nodeId: 'agent',
      path: '/title',
    });
    expect(opField({ type: 'graph.limits', name: 'max_run_tokens', value: 1 })).toEqual({
      nodeId: null,
      path: '/limits/max_run_tokens',
    });
    expect(opField({ type: 'graph.conversationVariables', value: [] })).toEqual({
      nodeId: null,
      path: '/conversation_variables',
    });
  });

  it('escapes pointer segments', () => {
    expect(jsonPointer(['a/b', 'c~d', 0])).toBe('/a~1b/c~0d/0');
    expect(configPointer(['model', 'model_or_route'])).toBe('/config/model/model_or_route');
  });
});
