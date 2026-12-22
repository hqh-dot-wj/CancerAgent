import { afterEach, describe, expect, it, vi } from 'vitest';
import { flush, mount, unmountAll } from '@/testing';
import { sampleGraph } from '@/testing/draftEditor';
import type { Graph, Issue } from '../dsl/types';
import IssueList from './IssueList.vue';

function issueOf(code: Issue['code'], nodeId: string | null, extra: Partial<Issue> = {}): Issue {
  return { code, level: 'error', node_id: nodeId, path: null, message: code, params: {}, ...extra };
}

/** 智能体节点有标题，回复节点没有 */
function titled(): Graph {
  const graph = sampleGraph('chat');
  const nodes = (graph.nodes ?? []).map((node) =>
    node.id === 'agent' ? { ...node, title: '客服助手' } : node,
  );
  return { ...graph, nodes };
}

const ISSUES: Issue[] = [
  issueOf('FIELD_REQUIRED', 'agent', { path: '/config/model/model_or_route' }),
  issueOf('OUTLET_UNCONNECTED', 'answer', { level: 'warning', params: { handle: 'out' } }),
  issueOf('START_MISSING', null),
  issueOf('REF_NOT_FOUND', 'ghost', { params: { ref: 'x.y' } }),
];

function rows(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.issue-list__row')];
}

function cells(row: HTMLElement): string[] {
  return [...row.querySelectorAll('.issue-list__node, .issue-list__message')].map(
    (cell) => cell.textContent ?? '',
  );
}

afterEach(unmountAll);

describe('IssueList', () => {
  it('lists each issue with its level, node name and message', async () => {
    const { root } = mount(IssueList, { issues: ISSUES, graph: titled(), onLocate: vi.fn() });
    await flush();
    expect(rows(root).map(cells)).toEqual([
      ['客服助手', '必填项未填写'],
      ['回复', '出口「下一步」没有连线'],
      ['整个流程', '缺少开始节点'],
      ['ghost', '引用的变量不存在：x.y'],
    ]);
    expect(rows(root).map((row) => row.dataset.level)).toEqual([
      'error',
      'warning',
      'error',
      'error',
    ]);
    expect(root.querySelector('.issue-list__icon--warning')?.getAttribute('aria-label')).toBe(
      '警告',
    );
  });

  it('emits locate when a row is clicked', async () => {
    const onLocate = vi.fn();
    const { root } = mount(IssueList, { issues: ISSUES, graph: titled(), onLocate });
    await flush();
    const [first] = rows(root);
    expect(first?.tagName).toBe('BUTTON');
    expect(first?.classList.contains('issue-list__row--locatable')).toBe(true);
    first?.click();
    expect(onLocate).toHaveBeenCalledWith(ISSUES[0]);
  });

  it('does not look clickable without a locate listener', async () => {
    const { root } = mount(IssueList, { issues: ISSUES, graph: null });
    await flush();
    const [first] = rows(root);
    expect(first?.tagName).toBe('DIV');
    expect(first?.classList.contains('issue-list__row--locatable')).toBe(false);
    expect(root.querySelector('button')).toBeNull();
    // 没有图时显示节点 id
    expect(first ? cells(first) : []).toEqual(['agent', '必填项未填写']);
  });

  it('says so when there are no issues', async () => {
    const { root } = mount(IssueList, { issues: [], graph: titled() });
    await flush();
    expect(root.textContent?.trim()).toBe('暂无问题');
  });
});
