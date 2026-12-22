import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import { availableVariables, type ScopeVariable, SYS_VARIABLES } from './scope';
import type { AnyNode, Edge, Graph } from './types';

// 可用变量不经注册表：这里不导入 @/workflow/nodes 也能算（还没开放的节点类型也有输出）

function refs(variables: readonly ScopeVariable[]): string[] {
  return variables.map((item) => `${item.namespace}.${item.name}`);
}

function nodeOf(id: string, type: string, config: Record<string, unknown> = {}): AnyNode {
  return { id, type, title: '', parent_id: null, error_policy: null, config } as AnyNode;
}

function edge(source: string, target: string, handle = 'out'): Edge {
  return { source, source_handle: handle, target };
}

function graphOf(nodes: AnyNode[], edges: Edge[], kind: Graph['kind'] = 'chat'): Graph {
  return { ...sampleGraph(kind), nodes, edges };
}

const SYS = SYS_VARIABLES.map(([name]) => `sys.${name}`);

describe('availableVariables', () => {
  it('lists sys, start and the upstream nodes in the simple chat graph', () => {
    const graph = sampleGraph('chat');
    expect(refs(availableVariables(graph, 'answer'))).toEqual([
      ...SYS,
      'start.query',
      'start.files',
      'agent.text',
      'agent.citations',
    ]);
    // 开始节点自己不能用 start；只有 sys 可信
    expect(refs(availableVariables(graph, 'start'))).toEqual(SYS);
    const trusted = availableVariables(graph, 'agent').filter((item) => item.trusted);
    expect(trusted.every((item) => item.source === 'sys')).toBe(true);
  });

  it('returns nothing for a node that is not in the graph', () => {
    expect(availableVariables(sampleGraph('chat'), 'ghost')).toEqual([]);
  });

  it('adds conversation variables only for chat agents', () => {
    const variables = [
      { name: 'topic', type: 'string' as const, default: null, description: '' },
      { name: '', type: 'number' as const, default: null, description: '' },
    ];
    const chat = { ...sampleGraph('chat'), conversation_variables: variables };
    const task = { ...sampleGraph('task'), conversation_variables: variables };
    expect(refs(availableVariables(chat, 'agent'))).toContain('conv.topic');
    expect(refs(availableVariables(chat, 'agent'))).not.toContain('conv.');
    expect(refs(availableVariables(task, 'agent')).some((ref) => ref.startsWith('conv.'))).toBe(
      false,
    );
  });

  it('orders upstream nodes by id and follows edges backwards whatever the handle', () => {
    const graph = graphOf(
      [
        nodeOf('start', 'start', { inputs: [] }),
        nodeOf('tpl_2', 'template'),
        nodeOf('if_1', 'if_else', {
          cases: [{ id: 'yes', condition: { logic: 'and', items: [] } }],
        }),
        nodeOf('kb', 'knowledge_retrieval'),
        nodeOf('answer', 'answer'),
        nodeOf('orphan', 'template'),
      ],
      [
        edge('start', 'kb'),
        edge('kb', 'if_1'),
        edge('if_1', 'tpl_2', 'yes'),
        edge('tpl_2', 'answer'),
        // 悬空的线不算
        edge('ghost', 'answer'),
      ],
    );
    const names = refs(availableVariables(graph, 'answer')).slice(SYS.length);
    expect(names).toEqual(['start.query', 'start.files', 'kb.result', 'tpl_2.output']);
  });

  it('types end outputs after the referenced variables', () => {
    const graph = graphOf(
      [
        nodeOf('start', 'start', { inputs: [] }),
        nodeOf('agent', 'agent'),
        nodeOf('end', 'end', {
          outputs: [
            { name: 'text', value: { ref: ['agent', 'text'] } },
            { name: 'lost', value: { ref: ['agent', 'nothing'] } },
            { name: '', value: null },
          ],
        }),
        nodeOf('after', 'template'),
      ],
      [edge('start', 'agent'), edge('agent', 'end'), edge('end', 'after')],
      'task',
    );
    const ends = availableVariables(graph, 'after').filter((item) => item.namespace === 'end');
    expect(ends.map(({ name, type }) => [name, type])).toEqual([
      ['text', 'string'],
      ['lost', null],
    ]);
  });

  it('keeps nodes named like a namespace out of the scope', () => {
    const graph = graphOf(
      [
        nodeOf('start', 'start', { inputs: [] }),
        nodeOf('sys', 'template'),
        nodeOf('answer', 'answer'),
      ],
      [edge('start', 'sys'), edge('sys', 'answer')],
    );
    expect(refs(availableVariables(graph, 'answer'))).not.toContain('sys.output');
  });

  describe('failure outputs', () => {
    function failing(on_error: 'fail_branch' | 'stop'): AnyNode {
      return { ...nodeOf('x', 'llm'), error_policy: { on_error } } as AnyNode;
    }

    // X 的 out 走 a、error 走 b，两边最后汇到 m
    function branched(x: AnyNode): Graph {
      return graphOf(
        [
          nodeOf('start', 'start', { inputs: [] }),
          x,
          nodeOf('a', 'template'),
          nodeOf('b', 'template'),
          nodeOf('m', 'answer'),
        ],
        [
          edge('start', 'x'),
          edge('x', 'a'),
          edge('x', 'b', 'error'),
          edge('a', 'm'),
          edge('b', 'm'),
        ],
      );
    }

    it('are visible on the error side, including where both sides meet', () => {
      const graph = branched(failing('fail_branch'));
      expect(refs(availableVariables(graph, 'b'))).toContain('x.error_code');
      expect(refs(availableVariables(graph, 'm'))).toEqual(
        expect.arrayContaining(['x.error_code', 'x.error_message', 'a.output', 'b.output']),
      );
      expect(refs(availableVariables(graph, 'a'))).not.toContain('x.error_code');
    });

    it('need the fail branch policy', () => {
      const graph = branched(failing('stop'));
      expect(refs(availableVariables(graph, 'm'))).not.toContain('x.error_code');
    });
  });
});
