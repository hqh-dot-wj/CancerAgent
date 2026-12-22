import { describe, expect, it } from 'vitest';
import type { ScopeVariable } from '../dsl/scope';
import type { Graph } from '../dsl/types';
import {
  filterGroups,
  graphOrder,
  groupVariables,
  pickableVariables,
  placeholderText,
} from './variableOptions';

function variable(
  namespace: string,
  name: string,
  type: ScopeVariable['type'],
  source: ScopeVariable['source'] = 'node',
): ScopeVariable {
  return { namespace, name, type, trusted: source === 'sys', source };
}

const SYS = variable('sys', 'user_id', 'string', 'sys');
const CONV = variable('conv', 'topic', 'string', 'conv');
const QUERY = variable('start', 'query', 'string', 'start');
const FILES = variable('start', 'files', 'array[file]', 'start');
const COUNT = variable('start', 'count', 'number', 'start');
const TEXT = variable('llm', 'text', 'string');
const DOC = variable('llm', 'doc', 'file');
const ANY = variable('pick', 'value', null);

/** start → b → a：节点 id 的顺序和图上的先后相反 */
function chain(): Graph {
  return {
    kind: 'chat',
    nodes: [
      { id: 'a', type: 'llm' },
      { id: 'b', type: 'llm' },
      { id: 'start', type: 'start' },
    ],
    edges: [
      { source: 'start', source_handle: 'out', target: 'b' },
      { source: 'b', source_handle: 'out', target: 'a' },
      { source: 'ghost', source_handle: 'out', target: 'a' },
    ],
  } as unknown as Graph;
}

describe('pickableVariables', () => {
  const all = [SYS, CONV, QUERY, FILES, COUNT, TEXT, DOC, ANY];

  it('matches types exactly and hides start.files', () => {
    expect(pickableVariables(all, { types: ['string'] })).toEqual([SYS, CONV, QUERY, TEXT]);
    expect(pickableVariables(all, { types: ['array[file]'] })).toEqual([]);
    expect(pickableVariables(all)).not.toContain(FILES);
  });

  it('takes everything but files in templates, including untyped ones', () => {
    expect(pickableVariables(all, { template: true })).toEqual([
      SYS,
      CONV,
      QUERY,
      COUNT,
      TEXT,
      ANY,
    ]);
  });

  it('keeps only sys when trusted only', () => {
    expect(pickableVariables(all, { template: true, trustedOnly: true })).toEqual([SYS]);
  });
});

describe('groupVariables', () => {
  it('puts sys, conv and start first, then upstream nodes in graph order', () => {
    const groups = groupVariables(
      [SYS, QUERY, variable('a', 'x', 'string'), variable('b', 'y', 'string'), CONV],
      chain(),
    );
    expect(groups.map((group) => group.key)).toEqual([
      'sys',
      'conv',
      'start:start',
      'node:b',
      'node:a',
    ]);
    expect(groups.map((group) => group.nodeId)).toEqual([null, null, 'start', 'b', 'a']);
  });

  it('orders nodes topologically and puts nodes on a cycle last', () => {
    const graph = chain();
    graph.nodes?.push({ id: 'c', type: 'llm' } as never, { id: 'd', type: 'llm' } as never);
    graph.edges?.push(
      { source: 'c', source_handle: 'out', target: 'd' } as never,
      { source: 'd', source_handle: 'out', target: 'c' } as never,
    );
    expect([...graphOrder(graph).keys()]).toEqual(['start', 'b', 'a', 'c', 'd']);
  });
});

describe('filterGroups', () => {
  const groups = [
    { title: '系统', items: [SYS] },
    { title: '大模型', items: [TEXT, DOC] },
  ];

  it('keeps a whole group when its title matches, otherwise matching names', () => {
    expect(filterGroups(groups, '大模型')).toEqual([groups[1]]);
    expect(filterGroups(groups, ' TE ')).toEqual([{ title: '大模型', items: [TEXT] }]);
    expect(filterGroups(groups, '')).toEqual(groups);
    expect(filterGroups(groups, 'zzz')).toEqual([]);
  });
});

it('writes placeholders as in the DSL', () => {
  expect(placeholderText('start', 'query')).toBe('{{#start.query#}}');
});
