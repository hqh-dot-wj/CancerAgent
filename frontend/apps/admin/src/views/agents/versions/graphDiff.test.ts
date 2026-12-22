import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import type { ConversationVariable, Graph, NodeOf, VarType } from '@/workflow/dsl/types';
import { configOf, editGraph as edit, nodeIn } from './fixtures';
import { diffGraphs, edgeKey, type GraphDiff, isEmptyDiff } from './graphDiff';

const TEMPLATE: NodeOf<'template'> = {
  id: 'tpl_1',
  type: 'template',
  title: '拼接',
  parent_id: null,
  error_policy: null,
  config: { template: '{{#agent.text#}}' },
};

function variable(
  name: string,
  type: VarType = 'string',
  value: ConversationVariable['default'] = null,
): ConversationVariable {
  return { name, type, default: value };
}

/** 节点改动的摘要：kind:key */
function nodeKinds(diff: GraphDiff): string[] {
  return diff.nodes.map((change) => `${change.kind}:${change.key}`);
}

const BASE = sampleGraph('chat');

describe('diffGraphs', () => {
  it('finds nothing between a graph and its copy', () => {
    const diff = diffGraphs(
      BASE,
      edit(BASE, () => undefined),
    );

    expect(isEmptyDiff(diff)).toBe(true);
    expect(diff).toEqual({
      nodes: [],
      addedEdges: [],
      removedEdges: [],
      conversationVariables: [],
      limits: [],
    });
  });

  it('ignores the layout and the order of nodes, edges and conversation variables', () => {
    const before = edit(BASE, (graph) => {
      graph.conversation_variables = [variable('topic'), variable('lang')];
    });
    const after = edit(before, (graph) => {
      graph.layout = { start: { x: 0, y: 0 }, agent: { x: 280, y: 0, width: null, height: null } };
      graph.nodes = [...(graph.nodes ?? [])].reverse();
      graph.edges = [...(graph.edges ?? [])].reverse();
      graph.conversation_variables = [...(graph.conversation_variables ?? [])].reverse();
    });

    expect(isEmptyDiff(diffGraphs(before, after))).toBe(true);
  });

  it('treats a missing key and null as the same: neither has a value', () => {
    const after = edit(BASE, (graph) => {
      delete nodeIn(graph, 'agent').error_policy;
      delete (configOf(graph, 'agent').model as { params: Record<string, unknown> }).params
        .temperature;
      graph.limits = {};
    });

    expect(isEmptyDiff(diffGraphs(BASE, after))).toBe(true);
  });

  it('lists an added node with its new edges', () => {
    const after = edit(BASE, (graph) => {
      graph.nodes?.splice(2, 0, TEMPLATE);
      graph.edges = [
        { source: 'start', source_handle: 'out', target: 'agent' },
        { source: 'agent', source_handle: 'out', target: 'tpl_1' },
        { source: 'tpl_1', source_handle: 'out', target: 'answer' },
      ];
    });
    const diff = diffGraphs(BASE, after);

    expect(diff.nodes).toEqual([
      { key: 'tpl_1', kind: 'added', before: null, after: TEMPLATE, fields: [] },
    ]);
    expect(diff.addedEdges.map(edgeKey)).toEqual(['agent:out->tpl_1', 'tpl_1:out->answer']);
    expect(diff.removedEdges.map(edgeKey)).toEqual(['agent:out->answer']);
  });

  it('lists a removed node with the edges that went with it', () => {
    const after = edit(BASE, (graph) => {
      graph.nodes = graph.nodes?.filter((node) => node.id !== 'answer');
      graph.edges = graph.edges?.filter((edge) => edge.target !== 'answer');
    });
    const diff = diffGraphs(BASE, after);

    expect(diff.nodes).toEqual([
      { key: 'answer', kind: 'removed', before: nodeIn(BASE, 'answer'), after: null, fields: [] },
    ]);
    expect(diff.removedEdges.map(edgeKey)).toEqual(['agent:out->answer']);
    expect(diff.addedEdges).toEqual([]);
  });

  it('lists each changed leaf of a node with its JSON path and both values', () => {
    const after = edit(BASE, (graph) => {
      nodeIn(graph, 'agent').title = '客服';
      const config = configOf(graph, 'agent');
      config.system_prompt = '你是客服';
      (config.model as { params: Record<string, unknown> }).params.temperature = 0.7;
      config.fallback_models = ['gpt-4o'];
    });
    const [change, ...rest] = diffGraphs(BASE, after).nodes;

    expect(rest).toEqual([]);
    expect(change?.kind).toBe('changed');
    expect(change?.after).toBe(nodeIn(after, 'agent'));
    expect(change?.fields).toEqual([
      { path: '/title', before: '', after: '客服' },
      { path: '/config/model/params/temperature', before: null, after: 0.7 },
      { path: '/config/fallback_models/0', before: undefined, after: 'gpt-4o' },
      { path: '/config/system_prompt', before: '', after: '你是客服' },
    ]);
  });

  it('compares arrays by index and replaces whole values where the shape changes', () => {
    const before = edit(BASE, (graph) => {
      configOf(graph, 'agent').fallback_models = ['a', 'b', 'c'];
    });
    const knowledge = { kb_ids: ['kb-1'], no_hit_policy: { mode: 'allow_model' } };
    const after = edit(before, (graph) => {
      const config = configOf(graph, 'agent');
      config.fallback_models = ['b', 'c'];
      config.knowledge = knowledge;
    });
    const fields = diffGraphs(before, after).nodes[0]?.fields;

    expect(fields).toEqual([
      { path: '/config/fallback_models/0', before: 'a', after: 'b' },
      { path: '/config/fallback_models/1', before: 'b', after: 'c' },
      { path: '/config/fallback_models/2', before: 'c', after: undefined },
      { path: '/config/knowledge', before: null, after: knowledge },
    ]);
  });

  it('escapes ~ and / in the keys of the path', () => {
    const after = edit(BASE, (graph) => {
      configOf(graph, 'start').extra = { 'a/b~c': 1 };
    });

    expect(diffGraphs(BASE, after).nodes[0]?.fields).toEqual([
      { path: '/config/extra', before: undefined, after: { 'a/b~c': 1 } },
    ]);
    const nested = edit(after, (graph) => {
      configOf(graph, 'start').extra = { 'a/b~c': 2 };
    });
    expect(diffGraphs(after, nested).nodes[0]?.fields).toEqual([
      { path: '/config/extra/a~1b~0c', before: 1, after: 2 },
    ]);
  });

  it('orders added and changed nodes as in the new graph, then removed ones as in the old', () => {
    const before = edit(BASE, (graph) => {
      graph.nodes?.push({ ...TEMPLATE, id: 'tpl_9' });
    });
    const after = edit(BASE, (graph) => {
      graph.nodes?.unshift(TEMPLATE);
      nodeIn(graph, 'answer').title = '回答';
      nodeIn(graph, 'start').title = '入口';
    });

    expect(nodeKinds(diffGraphs(before, after))).toEqual([
      'added:tpl_1',
      'changed:start',
      'changed:answer',
      'removed:tpl_9',
    ]);
  });

  it('tells edges apart by their outlet and lists a duplicated edge once', () => {
    const after = edit(BASE, (graph) => {
      const extra = { source: 'agent', source_handle: 'error', target: 'answer' };
      graph.edges = [...(graph.edges ?? []), extra, { ...extra }];
    });
    const diff = diffGraphs(BASE, after);

    expect(diff.addedEdges).toEqual([
      { source: 'agent', source_handle: 'error', target: 'answer' },
    ]);
    expect(diff.removedEdges).toEqual([]);
    expect(diff.nodes).toEqual([]);
  });

  it('lines conversation variables up by name', () => {
    const before = edit(BASE, (graph) => {
      graph.conversation_variables = [
        variable('topic'),
        variable('lang'),
        variable('count', 'number', { value: 1 }),
      ];
    });
    const after = edit(BASE, (graph) => {
      graph.conversation_variables = [
        variable('lang', 'number'),
        variable('count', 'number', { value: 2 }),
        variable('mood'),
      ];
    });
    const changes = diffGraphs(before, after).conversationVariables;

    expect(changes.map((change) => `${change.kind}:${change.key}`)).toEqual([
      'changed:lang',
      'changed:count',
      'added:mood',
      'removed:topic',
    ]);
    expect(changes[0]?.fields).toEqual([{ path: '/type', before: 'string', after: 'number' }]);
    expect(changes[1]?.fields).toEqual([{ path: '/default/value', before: 1, after: 2 }]);
    expect(changes[2]?.after).toEqual(variable('mood'));
    expect(changes[3]?.before).toEqual(variable('topic'));
  });

  it('lists the run limits that changed, from the graph root', () => {
    const before = edit(BASE, (graph) => {
      graph.limits = { max_node_executions: 50, timeout_seconds: null, max_run_tokens: 1000 };
    });
    const after = edit(BASE, (graph) => {
      graph.limits = { max_node_executions: 80, timeout_seconds: 120 };
    });
    const diff = diffGraphs(before, after);

    expect(diff.limits).toEqual([
      { path: '/limits/max_node_executions', before: 50, after: 80 },
      { path: '/limits/timeout_seconds', before: null, after: 120 },
      { path: '/limits/max_run_tokens', before: 1000, after: undefined },
    ]);
    expect(isEmptyDiff(diff)).toBe(false);
  });

  it('compares graphs that leave out the optional lists', () => {
    const bare: Graph = { dsl_version: 1, kind: 'chat' };

    expect(isEmptyDiff(diffGraphs(bare, bare))).toBe(true);
    expect(nodeKinds(diffGraphs(bare, BASE))).toEqual([
      'added:start',
      'added:agent',
      'added:answer',
    ]);
    expect(diffGraphs(BASE, bare).removedEdges).toHaveLength(2);
  });
});
