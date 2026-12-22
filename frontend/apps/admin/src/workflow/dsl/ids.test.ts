import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import { nextNodeId, nodeIdFor } from './ids';
import type { AnyNode, Graph } from './types';

function withNodes(ids: string[], extra: Partial<Graph> = {}): Graph {
  const nodes = ids.map(
    (id) => ({ id, type: 'llm', title: '', parent_id: null, error_policy: null }) as AnyNode,
  );
  return { ...sampleGraph('chat'), nodes, edges: [], layout: {}, ...extra };
}

describe('nextNodeId', () => {
  it('takes the largest number of the prefix plus one, without filling gaps', () => {
    expect(nextNodeId(withNodes([]), 'llm')).toBe('llm_1');
    expect(nextNodeId(withNodes(['llm_1', 'llm_3', 'llm', 'llm_x', 'kb_9']), 'llm')).toBe('llm_4');
  });

  it('counts ids still used by edges, layout and references', () => {
    const graph = withNodes(['answer'], {
      edges: [{ source: 'llm_2', source_handle: 'out', target: 'answer' }],
      layout: { llm_5: { x: 0, y: 0 } },
    });
    expect(nextNodeId(graph, 'llm')).toBe('llm_6');

    const referenced = withNodes([]);
    referenced.nodes = [
      {
        id: 'answer',
        type: 'answer',
        title: '',
        parent_id: null,
        error_policy: null,
        config: { text: '{{#llm_7.text#}}' },
      },
      {
        id: 'end',
        type: 'end',
        title: '',
        parent_id: null,
        error_policy: null,
        config: { outputs: [{ name: 'x', value: { ref: ['llm_8', 'text'] } }] },
      },
    ];
    expect(nextNodeId(referenced, 'llm')).toBe('llm_9');
  });

  it('escapes the prefix', () => {
    expect(nextNodeId(withNodes(['a.b_1', 'axb_5']), 'a.b')).toBe('a.b_2');
  });
});

describe('nodeIdFor', () => {
  it('uses the prefix itself for singleton nodes', () => {
    expect(nodeIdFor(withNodes([]), { idPrefix: 'start', singleton: true })).toBe('start');
    expect(nodeIdFor(withNodes(['tpl_1']), { idPrefix: 'tpl' })).toBe('tpl_2');
  });
});
