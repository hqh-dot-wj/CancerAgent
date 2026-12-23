import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import { availableVariables, bodyVariables, type ScopeVariable, SYS_VARIABLES } from './scope';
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
      'agent.files',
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

describe('containers', () => {
  function inside(node: AnyNode, parentId: string): AnyNode {
    return { ...node, parent_id: parentId };
  }

  const LIST_INPUT = { name: 'list', type: 'array[string]', label: '', description: '' };

  /**
   * start → before → it（迭代 start.list，收集 a.output）→ after；
   * 迭代里 body → a → b（走失败分支），b 的 error → c；a 另有一条跨出容器连到 after 的线
   */
  function iterationGraph(): Graph {
    const failing = { ...nodeOf('b', 'llm'), error_policy: { on_error: 'fail_branch' } };
    return graphOf(
      [
        nodeOf('start', 'start', { inputs: [LIST_INPUT] }),
        nodeOf('before', 'template'),
        nodeOf('it', 'iteration', {
          items: { ref: ['start', 'list'] },
          parallelism: 1,
          output: { ref: ['a', 'output'] },
          on_item_error: 'terminate',
        }),
        inside(nodeOf('a', 'template'), 'it'),
        inside(failing as AnyNode, 'it'),
        inside(nodeOf('c', 'template'), 'it'),
        nodeOf('after', 'template'),
      ],
      [
        edge('start', 'before'),
        edge('before', 'it'),
        edge('it', 'a', 'body'),
        edge('a', 'b'),
        edge('b', 'c', 'error'),
        edge('it', 'after'),
        edge('a', 'after'),
      ],
      'task',
    );
  }

  function typed(variables: readonly ScopeVariable[]): string[] {
    return variables
      .slice(SYS.length)
      .map((item) => `${item.namespace}.${item.name}:${item.type}:${item.source}`);
  }

  it('gives inner nodes the container upstream and the container variables, not the container', () => {
    const graph = iterationGraph();
    expect(typed(availableVariables(graph, 'a'))).toEqual([
      'start.list:array[string]:start',
      'before.output:string:node',
      'it.item:string:container',
      'it.index:number:container',
    ]);
    // 按 id 排：容器内的上游、容器在主图里的上游、容器变量混在一起排
    expect(refs(availableVariables(graph, 'c')).slice(SYS.length)).toEqual([
      'start.list',
      'a.output',
      'b.text',
      'b.error_code',
      'b.error_message',
      'before.output',
      'it.item',
      'it.index',
    ]);
  });

  it('never shows inner nodes outside, only the derived container output', () => {
    const graph = iterationGraph();
    expect(typed(availableVariables(graph, 'after'))).toEqual([
      'start.list:array[string]:start',
      'before.output:string:node',
      'it.output:array[string]:node',
    ]);
  });

  it('scopes what the container reads after each round to every inner node', () => {
    // 选了失败分支的 b 不管走没走 error 都带上失败输出
    expect(refs(bodyVariables(iterationGraph(), 'it')).slice(SYS.length)).toEqual([
      'start.list',
      'a.output',
      'b.text',
      'b.error_code',
      'b.error_message',
      'before.output',
      'c.output',
      'it.item',
      'it.index',
    ]);
    expect(bodyVariables(iterationGraph(), 'ghost')).toEqual([]);
  });

  it('gives loops the index and the loop variables, and outputs the variables', () => {
    const graph = graphOf(
      [
        nodeOf('start', 'start', { inputs: [] }),
        nodeOf('lp', 'loop', {
          max_iterations: 10,
          variables: [
            { name: 'count', type: 'number', initial: 0 },
            { name: '', type: 'string', initial: null },
          ],
          break_condition: null,
          updates: [],
        }),
        inside(nodeOf('step', 'template'), 'lp'),
        nodeOf('answer', 'answer'),
      ],
      [edge('start', 'lp'), edge('lp', 'step', 'body'), edge('lp', 'answer')],
    );
    expect(typed(availableVariables(graph, 'step')).slice(2)).toEqual([
      'lp.index:number:container',
      'lp.count:number:container',
    ]);
    expect(typed(availableVariables(graph, 'answer')).slice(2)).toEqual([
      'lp.count:number:node',
      'lp.iterations:number:node',
    ]);
  });

  it('treats a parent that is not a container as the main graph', () => {
    const graph = iterationGraph();
    const stray = {
      ...graph,
      nodes: [...(graph.nodes ?? []), inside(nodeOf('x', 'template'), 'before')],
    };
    const withEdge = { ...stray, edges: [...(stray.edges ?? []), edge('before', 'x')] };
    expect(refs(availableVariables(withEdge, 'x'))).toContain('before.output');
  });

  it('derives types lazily: unresolved and cyclic references are null', () => {
    const aggregator = (id: string, other: string) =>
      nodeOf(id, 'aggregator', {
        groups: [{ name: 'output', mode: 'first', refs: [{ ref: [other, 'output'] }] }],
      });
    const graph = graphOf(
      [
        nodeOf('start', 'start', { inputs: [] }),
        aggregator('g1', 'g2'),
        aggregator('g2', 'g1'),
        nodeOf('it', 'iteration', { items: null, output: { ref: ['it', 'item'] } }),
        nodeOf('answer', 'answer'),
      ],
      [edge('start', 'g1'), edge('g1', 'g2'), edge('g2', 'it'), edge('it', 'answer')],
    );
    const types = Object.fromEntries(
      availableVariables(graph, 'answer').map((item) => [
        `${item.namespace}.${item.name}`,
        item.type,
      ]),
    );
    expect(types['g1.output']).toBeNull();
    expect(types['g2.output']).toBeNull();
    // 迭代的 output 引用自己的 item 不算环：item 推不出来，output 也推不出来
    expect(types['it.output']).toBeNull();
  });
});
