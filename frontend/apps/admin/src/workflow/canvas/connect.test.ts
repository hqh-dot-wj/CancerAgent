import { describe, expect, it } from 'vitest';
import type { AnyNode, Graph } from '../dsl/types';
import { connectionValidator } from './connect';

function nodeOf(id: string, parent: string | null = null, type = 'template'): AnyNode {
  return { id, type, title: '', parent_id: parent, error_policy: null } as AnyNode;
}

/** a → b → c，另有容器 loop 和它里面的 inner */
const GRAPH: Graph = {
  dsl_version: 1,
  kind: 'chat',
  nodes: [
    nodeOf('a'),
    nodeOf('b'),
    nodeOf('c'),
    nodeOf('loop', null, 'loop'),
    nodeOf('inner', 'loop'),
  ],
  edges: [
    { source: 'a', source_handle: 'out', target: 'b' },
    { source: 'b', source_handle: 'out', target: 'c' },
  ],
  layout: {},
};

function connect(source: string, target: string, sourceHandle: string | null = null) {
  return { source, target, sourceHandle, targetHandle: 'in' };
}

describe('connectionValidator (admin-agent-v1.md 4.6)', () => {
  const valid = connectionValidator(() => GRAPH);

  it('accepts a plain connection', () => {
    expect(valid(connect('a', 'c'))).toBe(true);
  });

  it('rejects connecting a node to itself and closing a cycle', () => {
    expect(valid(connect('b', 'b'))).toBe(false);
    expect(valid(connect('c', 'a'))).toBe(false);
  });

  it('rejects an edge that is already there', () => {
    expect(valid(connect('a', 'b'))).toBe(false);
    expect(valid(connect('a', 'b', 'out'))).toBe(false);
  });

  it('rejects crossing a container boundary except body into its own child', () => {
    expect(valid(connect('a', 'inner'))).toBe(false);
    expect(valid(connect('inner', 'c'))).toBe(false);
    expect(valid(connect('loop', 'inner'))).toBe(false);
    expect(valid(connect('loop', 'inner', 'body'))).toBe(true);
    expect(valid(connect('loop', 'c', 'body'))).toBe(false);
  });

  it('lets existing edges through: Vue Flow checks them again on every update', () => {
    const existing = { id: 'a:out->b', ...connect('a', 'b', 'out') };
    expect(valid(existing)).toBe(true);
  });

  it('connects nothing without a graph', () => {
    expect(connectionValidator(() => null)(connect('a', 'c'))).toBe(false);
  });
});
