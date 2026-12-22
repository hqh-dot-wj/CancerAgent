import { describe, expect, it } from 'vitest';
import { connectionIssue } from './connect';
import type { AnyNode, Edge, Graph } from './types';

function nodeOf(id: string, parent: string | null = null): AnyNode {
  return { id, type: 'template', title: '', parent_id: parent, error_policy: null } as AnyNode;
}

function graphOf(nodes: AnyNode[], edges: [string, string, string?][]): Graph {
  const links: Edge[] = edges.map(([source, target, handle = 'out']) => ({
    source,
    source_handle: handle,
    target,
  }));
  return { dsl_version: 1, kind: 'chat', nodes, edges: links, layout: {} } as Graph;
}

describe('connectionIssue', () => {
  const chain = graphOf(
    [nodeOf('a'), nodeOf('b'), nodeOf('c')],
    [
      ['a', 'b'],
      ['b', 'c'],
    ],
  );

  it('accepts a plain connection', () => {
    expect(connectionIssue(chain, { source: 'a', target: 'c', sourceHandle: 'out' })).toBeNull();
  });

  it('rejects connecting a node to itself or closing a cycle', () => {
    expect(connectionIssue(chain, { source: 'b', target: 'b' })).toBe('CYCLE');
    expect(connectionIssue(chain, { source: 'c', target: 'a' })).toBe('CYCLE');
  });

  it('rejects an edge that is already there; no handle means out', () => {
    expect(connectionIssue(chain, { source: 'a', target: 'b' })).toBe('EDGE_DUPLICATE');
    expect(connectionIssue(chain, { source: 'a', target: 'b', sourceHandle: 'else' })).toBeNull();
  });

  it('rejects crossing a container boundary except body into its own child', () => {
    const graph = graphOf(
      [nodeOf('loop'), nodeOf('inner', 'loop'), nodeOf('other', 'iter'), nodeOf('after')],
      [],
    );
    const crossing = 'CONTAINER_EDGE_CROSSING';
    expect(connectionIssue(graph, { source: 'loop', target: 'inner', sourceHandle: 'body' })).toBe(
      null,
    );
    expect(connectionIssue(graph, { source: 'loop', target: 'inner' })).toBe(crossing);
    expect(connectionIssue(graph, { source: 'inner', target: 'after' })).toBe(crossing);
    expect(connectionIssue(graph, { source: 'loop', target: 'other', sourceHandle: 'body' })).toBe(
      crossing,
    );
    expect(connectionIssue(graph, { source: 'loop', target: 'after' })).toBeNull();
  });
});
