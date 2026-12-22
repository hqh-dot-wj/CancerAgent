import { afterEach, describe, expect, it } from 'vitest';
import { type Component, h, nextTick, ref, shallowRef } from 'vue';
import { mount, unmountAll } from '@/testing';
import type { Issue } from '../dsl/types';
import {
  type FieldIssue,
  issueKey,
  provideIssueSource,
  useFieldIssue,
  useIssueMessage,
  useUnmatchedIssues,
} from './issues';

function issueOf(
  code: Issue['code'],
  nodeId: string | null,
  path: string | null,
  extra: Partial<Issue> = {},
): Issue {
  return {
    code,
    level: 'error',
    node_id: nodeId,
    path,
    message: `后端:${code}`,
    params: {},
    ...extra,
  };
}

// 测试里的几个组件写成选项对象：一个文件里只能有一个 defineComponent（vue/one-component-per-file）

function fieldText(issue: FieldIssue | null): string {
  return issue ? `${issue.level}:${issue.message}` : '';
}

/** 一个字段：显示自己的问题 */
const Field: Component = {
  props: ['path'],
  setup(props: Record<string, unknown>) {
    const issue = useFieldIssue('agent', String(props.path));
    return () =>
      h('p', { class: 'field', 'data-stale': String(issue.value?.stale ?? false) }, [
        fieldText(issue.value),
      ]);
  },
};

const issues = shallowRef<readonly Issue[]>([]);
const staleFields = shallowRef<ReadonlySet<string>>(new Set());
const shown = ref(true);

/** 表单的根：provide 问题，挂一个字段，顶部列没认领的问题 */
const Form: Component = {
  props: ['paths'],
  setup(props: Record<string, unknown>) {
    const paths = props.paths as string[];
    provideIssueSource({ issues, staleFields });
    const unmatched = useUnmatchedIssues();
    return () =>
      h('div', [
        h(
          'ul',
          unmatched.value.map((issue) => h('li', { class: 'unmatched' }, issue.code)),
        ),
        shown.value ? paths.map((path) => h(Field, { path })) : null,
      ]);
  },
};

function texts(root: HTMLElement, selector: string): string[] {
  return [...root.querySelectorAll(selector)].map((element) => element.textContent ?? '');
}

afterEach(() => {
  unmountAll();
  issues.value = [];
  staleFields.value = new Set();
  shown.value = true;
});

describe('issue index', () => {
  it('shows a field its own issue and lists the rest on top', async () => {
    issues.value = [
      issueOf('FIELD_REQUIRED', 'agent', '/config/query'),
      issueOf('FIELD_REQUIRED', 'agent', '/config/unknown'),
      issueOf('START_MISSING', null, null),
    ];
    const { root } = mount(Form, { paths: ['/config/query'] });
    await nextTick();
    expect(texts(root, '.field')).toEqual(['error:必填项未填写']);
    expect(texts(root, '.unmatched')).toEqual(['FIELD_REQUIRED', 'START_MISSING']);

    // 字段卸载后放掉认领，它的问题回到顶部
    shown.value = false;
    await nextTick();
    expect(texts(root, '.unmatched')).toEqual([
      'FIELD_REQUIRED',
      'FIELD_REQUIRED',
      'START_MISSING',
    ]);
  });

  it('matches array items by index and prefers errors', async () => {
    issues.value = [
      issueOf('OUTLET_UNCONNECTED', 'agent', '/config/knowledge/kb_ids/1', { level: 'warning' }),
      issueOf('KB_NOT_FOUND', 'agent', '/config/knowledge/kb_ids/1', { params: { kb_id: 'kb-9' } }),
    ];
    const { root } = mount(Form, {
      paths: ['/config/knowledge/kb_ids/0', '/config/knowledge/kb_ids/1'],
    });
    await nextTick();
    expect(texts(root, '.field')).toEqual(['', 'error:知识库不存在：kb-9']);
    expect(texts(root, '.unmatched')).toEqual([]);
  });

  it('greys out issues of fields changed since the last save', async () => {
    issues.value = [issueOf('FIELD_REQUIRED', 'agent', '/config/knowledge/kb_ids')];
    staleFields.value = new Set([issueKey('agent', '/config/knowledge')]);
    const { root } = mount(Form, { paths: ['/config/knowledge/kb_ids'] });
    await nextTick();
    expect(root.querySelector('.field')?.getAttribute('data-stale')).toBe('true');

    staleFields.value = new Set([issueKey('agent', '/config/query')]);
    await nextTick();
    expect(root.querySelector('.field')?.getAttribute('data-stale')).toBe('false');
  });

  it('shows nothing without a source', async () => {
    const { root } = mount(Field, { path: '/config/query' });
    await nextTick();
    expect(root.textContent).toBe('');
  });
});

describe('useIssueMessage', () => {
  function messages(list: Issue[]): string[] {
    let result: string[] = [];
    const Probe: Component = {
      setup() {
        result = list.map(useIssueMessage());
        return () => null;
      },
    };
    mount(Probe, {});
    return result;
  }

  it('fills params and translates the values that have names', () => {
    expect(
      messages([
        issueOf('GRAPH_TOO_LARGE', null, null, { params: { item: 'nodes', max: 200 } }),
        issueOf('FEATURE_UNAVAILABLE', 'n', '/parent_id', { params: { feature: 'container' } }),
        issueOf('KIND_NODE_MISMATCH', 'end', null, { params: { node_type: 'end' } }),
        issueOf('OUTLET_UNCONNECTED', 'cls', null, { params: { handle: 'else' } }),
        issueOf('OP_TYPE_MISMATCH', 'if_1', '/x', { params: { op: 'gt', type: 'array[string]' } }),
        issueOf('HANDLE_RESERVED', 'start', '/x', { params: { name: 'query' } }),
      ]),
    ).toEqual([
      '节点数超过上限 200',
      '当前版本还不能用容器',
      '这种智能体不能用「结束」节点',
      '出口「否则」没有连线',
      '「大于」不适用于文本列表',
      '不能用保留名：query',
    ]);
  });

  it('uses the detailed message when the params are complete', () => {
    const ref = 'agent.text';
    expect(
      messages([
        issueOf('REF_TYPE_MISMATCH', 'llm', '/config/context', { params: { ref } }),
        issueOf('REF_TYPE_MISMATCH', 'if_1', '/x', {
          params: { ref, expected: 'number', actual: 'string' },
        }),
      ]),
    ).toEqual([
      '引用的变量类型不符：agent.text',
      '引用的变量类型不符：agent.text 是文本，这里要数字',
    ]);
  });

  it('leaves out an empty operation, as on an agent node checked by binding', () => {
    const params = (operation: string) => ({ params: { binding_id: 'bind_1', operation } });
    expect(
      messages([
        issueOf('TOOL_OPERATION_NOT_FOUND', 'agent', '/config/tool_binding_ids/0', params('')),
        issueOf('TOOL_OPERATION_NOT_FOUND', 'tool', '/config/operation', params('search')),
        issueOf('TOOL_FUNCTIONS_TOO_MANY', 'agent', '/config/tool_binding_ids', {
          params: { max: 64, count: 70 },
        }),
      ]),
    ).toEqual(['工具操作不存在', '工具操作不存在：search', '暴露给模型的函数有 70 个，最多 64 个']);
  });

  it('falls back to the backend message for unknown codes', () => {
    const code = 'NEW_CODE' as Issue['code'];
    const unknown = issueOf('FIELD_INVALID', null, null, { code, message: '新的问题' });
    expect(messages([unknown])).toEqual(['新的问题']);
  });
});
