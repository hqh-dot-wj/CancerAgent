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
  touchedFields,
} from './graph';
import type { AnyNode, Graph, NodeOf } from './types';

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

describe('node.config that also changes other fields', () => {
  const pick: GraphOp = {
    type: 'node.config',
    nodeId: 'agent',
    path: ['skill_binding_ids'],
    value: ['sk-1'],
    also: [{ path: ['harness'], value: 'agent-loop/3' }],
  };

  it('changes all of them in one operation', () => {
    const graph = sampleGraph('chat');
    const next = applyOp(graph, pick);
    expect(agentConfig(next)).toEqual({
      ...agentConfig(graph),
      skill_binding_ids: ['sk-1'],
      harness: 'agent-loop/3',
    });
    expect(applyOp(next, pick)).toBe(next);
  });

  it('merges on the main field, greys out every field it changed', () => {
    expect(opField(pick)).toEqual({ nodeId: 'agent', path: '/config/skill_binding_ids' });
    expect(touchedFields(sampleGraph('chat'), pick)).toEqual([
      { nodeId: 'agent', path: '/config/skill_binding_ids' },
      { nodeId: 'agent', path: '/config/harness' },
    ]);
  });
});

describe('structural operations', () => {
  const remove: GraphOp = { type: 'nodes.remove', nodeIds: ['agent'] };
  const move: GraphOp = { type: 'nodes.move', positions: { agent: { x: 16, y: 16 } } };

  it('runs through applyOp', () => {
    const graph = sampleGraph('chat');
    expect(findNode(applyOp(graph, remove), 'agent')).toBeUndefined();
    expect(applyOp(graph, move).layout?.agent).toEqual({ x: 16, y: 16 });
    const edge = { source: 'start', source_handle: 'out', target: 'answer' };
    expect(applyOp(graph, { type: 'edge.add', edge }).edges).toHaveLength(3);
    expect(applyOp(graph, { type: 'edges.remove', edges: [edge] })).toBe(graph);
    const layout = { start: { x: 0, y: 0 } };
    expect(applyOp(graph, { type: 'graph.layout', layout }).layout).toEqual(layout);
  });

  it('has no field to merge history on', () => {
    expect(opField(remove)).toBeNull();
    expect(opField(move)).toBeNull();
  });

  it('marks the touched nodes as changed, whole', () => {
    const graph = sampleGraph('chat');
    expect(touchedFields(graph, remove)).toEqual([
      { nodeId: 'agent', path: '' },
      { nodeId: 'start', path: '' },
      { nodeId: 'answer', path: '' },
    ]);
    const edge = { source: 'start', source_handle: 'out', target: 'answer' };
    expect(touchedFields(graph, { type: 'edge.add', edge })).toEqual([
      { nodeId: 'start', path: '' },
      { nodeId: 'answer', path: '' },
    ]);
    expect(touchedFields(graph, move)).toEqual([]);
    expect(touchedFields(graph, { type: 'node.title', nodeId: 'agent', title: 'x' })).toEqual([
      { nodeId: 'agent', path: '/title' },
    ]);
  });
});

describe('outlets that go away take their edges along', () => {
  /** 条件分支 if_1：两个条件 c1、c2 和「否则」，各连一个回复 */
  function branching(): Graph {
    const branch: NodeOf<'if_else'> = {
      id: 'if_1',
      type: 'if_else',
      title: '',
      parent_id: null,
      error_policy: null,
      config: {
        cases: [
          { id: 'c1', condition: { logic: 'and', items: [] } },
          { id: 'c2', condition: { logic: 'and', items: [] } },
        ],
      },
    };
    const base = sampleGraph('chat');
    return {
      ...base,
      nodes: [...(base.nodes ?? []), branch],
      edges: [
        ...(base.edges ?? []),
        { source: 'if_1', source_handle: 'c1', target: 'answer' },
        { source: 'if_1', source_handle: 'c2', target: 'agent' },
        { source: 'if_1', source_handle: 'else', target: 'answer' },
      ],
    };
  }

  const handles = (graph: Graph) =>
    (graph.edges ?? []).filter((edge) => edge.source === 'if_1').map((edge) => edge.source_handle);

  it('removes the edges of a deleted condition in the same operation', () => {
    const graph = branching();
    const next = applyOp(graph, {
      type: 'node.config',
      nodeId: 'if_1',
      path: ['cases'],
      value: [{ id: 'c2', condition: { logic: 'and', items: [] } }],
    });
    expect(handles(next)).toEqual(['c2', 'else']);
    expect(next.edges?.slice(0, 2)).toEqual(graph.edges?.slice(0, 2));
  });

  it('leaves the edges alone when the outlets stay', () => {
    const graph = branching();
    const next = applyOp(graph, {
      type: 'node.config',
      nodeId: 'if_1',
      path: ['cases', 0, 'condition', 'logic'],
      value: 'or',
    });
    expect(next).not.toBe(graph);
    expect(next.edges).toBe(graph.edges);
  });

  /** 出错走 error 出口 */
  function failing<T extends AnyNode>(node: T): T {
    return { ...node, error_policy: { on_error: 'fail_branch' } };
  }

  it('keeps the error edge while the node goes down the fail branch', () => {
    const base = sampleGraph('chat');
    const graph: Graph = {
      ...base,
      nodes: (base.nodes ?? []).map((node) => (node.id === 'agent' ? failing(node) : node)),
      edges: [...(base.edges ?? []), { source: 'agent', source_handle: 'error', target: 'answer' }],
    };
    const next = applyOp(graph, {
      type: 'node.config',
      nodeId: 'agent',
      path: ['history_turns'],
      value: 2,
    });
    expect(next.edges).toBe(graph.edges);
  });
});
