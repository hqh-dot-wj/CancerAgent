import { afterEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { sampleGraph } from '@/testing/draftEditor';
import type { Graph, NodeOf } from '@/workflow/dsl/types';
import { type NodeRegistry, nodeRegistry } from '@/workflow/nodes/registry';
import { FOLD_LENGTH } from './diffText';
import { configOf, editGraph, nodeIn } from './fixtures';
import VersionDiff from './VersionDiff.vue';

const BASE = sampleGraph('chat');

const TEMPLATE: NodeOf<'template'> = {
  id: 'tpl_1',
  type: 'template',
  title: '拼接',
  parent_id: null,
  error_policy: null,
  config: { template: '{{#agent.text#}}' },
};

async function render(before: Graph, after: Graph): Promise<HTMLElement> {
  const { root } = mount(VersionDiff, { before, after });
  await flush();
  return root;
}

function text(element: Element | null | undefined): string {
  return element?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
}

function groups(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.version-diff__group')];
}

/** 一项的头：标签、名字、节点 id 各自的文字，用空格连起来 */
function headText(head: Element | null | undefined): string {
  return [...(head?.children ?? [])].map(text).join(' ');
}

/** 每组的标题：节点组是「标签 名字 id」，其余是组名 */
function groupTitles(root: HTMLElement): string[] {
  return groups(root).map((group) => {
    const title = group.querySelector('.version-diff__title');
    return title ? text(title) : headText(group.querySelector('.diff-item__head'));
  });
}

/** 一组里各项的「标签 名字」 */
function itemHeads(group: Element | undefined): string[] {
  return [...(group?.querySelectorAll('.diff-item__head') ?? [])].map(headText);
}

/** 字段行：[路径, 旧值, 新值] */
function fieldRows(scope: Element | undefined): string[][] {
  return [...(scope?.querySelectorAll('.diff-fields__row') ?? [])].map((row) => [
    text(row.querySelector('.diff-fields__path')),
    text(row.querySelector('.diff-value--before .diff-value__text')),
    text(row.querySelector('.diff-value--after .diff-value__text')),
  ]);
}

function rowOf(root: HTMLElement, path: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>('.diff-fields__row')].find(
    (row) => text(row.querySelector('.diff-fields__path')) === path,
  );
}

/** agent 后面原本接 answer，改成 agent 接 answer 的另一个出口 */
function withAgentOutlet(handle: string): Graph {
  return editGraph(BASE, (graph) => {
    graph.edges = [
      { source: 'start', source_handle: 'out', target: 'agent' },
      { source: 'agent', source_handle: handle, target: 'answer' },
    ];
  });
}

describe('VersionDiff', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    unmountAll();
  });

  it('says so in one line when only the layout differs', async () => {
    const after = editGraph(BASE, (graph) => {
      graph.layout = { start: { x: 16, y: 32 } };
    });
    const root = await render(BASE, after);

    expect(text(root.querySelector('.empty-state'))).toBe('暂无改动');
    expect(groups(root)).toEqual([]);
  });

  it('groups the changes by node, named after the new side, and lists the edges after them', async () => {
    const after = editGraph(BASE, (graph) => {
      nodeIn(graph, 'agent').title = '客服';
      configOf(graph, 'agent').system_prompt = '你是客服';
      graph.nodes = [...(graph.nodes ?? []).filter((node) => node.id !== 'answer'), TEMPLATE];
      graph.edges = [
        { source: 'start', source_handle: 'out', target: 'agent' },
        { source: 'agent', source_handle: 'out', target: 'tpl_1' },
      ];
    });
    const root = await render(BASE, after);
    const [agent, added, removed, edges] = groups(root);

    expect(groupTitles(root)).toEqual([
      '修改 客服 agent',
      '新增 拼接 tpl_1',
      '删除 回复 answer',
      '连线',
    ]);
    expect(fieldRows(agent)).toEqual([
      ['/title', '""', '客服'],
      ['/config/system_prompt', '""', '你是客服'],
    ]);
    expect(agent?.querySelector('.el-tag--warning')).not.toBeNull();
    expect(added?.querySelector('.el-tag--success')).not.toBeNull();
    expect(removed?.querySelector('.el-tag--danger')).not.toBeNull();
    expect(fieldRows(added)).toEqual([]);
    expect(fieldRows(removed)).toEqual([]);
    expect(itemHeads(edges)).toEqual(['新增 客服 → 拼接', '删除 客服 → 回复']);
  });

  it('falls back to the type name for a node without a title', async () => {
    const after = editGraph(BASE, (graph) => {
      configOf(graph, 'agent').history_turns = 2;
    });
    const root = await render(BASE, after);

    expect(groupTitles(root)).toEqual(['修改 智能体 agent']);
    expect(fieldRows(groups(root)[0])).toEqual([['/config/history_turns', '6', '2']]);
  });

  it.each<[string, string, string]>([
    ['a reserved outlet by its name', 'error', '新增 智能体（失败）→ 回复'],
    ['any other outlet by its id', 'case_9', '新增 智能体（case_9）→ 回复'],
  ])('names %s', async (_what, handle, edge) => {
    const root = await render(BASE, withAgentOutlet(handle));

    expect(itemHeads(groups(root)[0])).toEqual([edge, '删除 智能体 → 回复']);
  });

  it('takes the outlet name from the node spec when the config names it', async () => {
    // 只用到 outlets：问题分类这类按配置给出口名的节点，这里借智能体节点模拟
    const spec = { outlets: () => [{ id: 'after_sale', label: '售后' }] };
    vi.spyOn(nodeRegistry, 'get').mockReturnValue(
      spec as unknown as ReturnType<NodeRegistry['get']>,
    );
    const root = await render(BASE, withAgentOutlet('after_sale'));

    expect(itemHeads(groups(root)[0])).toEqual(['新增 智能体（售后）→ 回复', '删除 智能体 → 回复']);
  });

  it('adds a group each for the conversation variables and the run limits', async () => {
    const before = editGraph(BASE, (graph) => {
      graph.conversation_variables = [
        { name: 'topic', type: 'string', default: null },
        { name: 'lang', type: 'string', default: { value: 'zh' } },
      ];
    });
    const after = editGraph(BASE, (graph) => {
      graph.conversation_variables = [
        { name: 'lang', type: 'string', default: { value: 'en' } },
        { name: 'count', type: 'number', default: { value: 0 } },
      ];
      graph.limits = { max_node_executions: 200, timeout_seconds: null, max_run_tokens: null };
    });
    const root = await render(before, after);
    const [variables, limits] = groups(root);

    expect(groupTitles(root)).toEqual(['会话变量', '运行上限']);
    expect(itemHeads(variables)).toEqual(['修改 lang', '新增 count', '删除 topic']);
    expect(fieldRows(variables)).toEqual([['/default/value', 'zh', 'en']]);
    expect(fieldRows(limits)).toEqual([['/limits/max_node_executions', '—', '200']]);
  });

  it(`folds a value longer than ${FOLD_LENGTH} characters until it is expanded`, async () => {
    const long = '长'.repeat(FOLD_LENGTH + 1);
    const after = editGraph(BASE, (graph) => {
      nodeIn(graph, 'agent').title = '客服';
      configOf(graph, 'agent').system_prompt = long;
    });
    const root = await render(BASE, after);
    const row = rowOf(root, '/config/system_prompt');
    const shown = () => text(row?.querySelector('.diff-value--after .diff-value__text'));

    expect(shown()).toBe(`${'长'.repeat(FOLD_LENGTH)}…`);
    expect(rowOf(root, '/title')?.querySelector('button')).toBeNull();

    findByText('展开', 'button', row)?.click();
    await flush();
    expect(shown()).toBe(long);

    findByText('收起', 'button', row)?.click();
    await flush();
    expect(shown()).toBe(`${'长'.repeat(FOLD_LENGTH)}…`);
  });
});
