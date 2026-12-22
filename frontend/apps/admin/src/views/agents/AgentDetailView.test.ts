import { ProblemDetailError } from '@agent-platform/api-client';
import { formatDateTime } from '@agent-platform/shared';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';
import { type AgentOut, deleteAgent, getAgent } from '@/api/agents';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { type FakeDraftEditor, fakeDraftEditor, sampleDraftMeta } from '@/testing/draftEditor';
import type { Issue } from '@/workflow/dsl/types';
import { provideDraftEditor } from '@/workflow/editor/context';
import { type DraftEditorOptions, useDraftEditor } from '@/workflow/editor/useDraftEditor';
import AgentDetailView from './AgentDetailView.vue';

/** 页签、发布弹窗、冲突弹窗由别的组实现：换成只显示名字、能抛事件的桩 */
const { tabStub, publishStub, conflictStub } = vi.hoisted(() => ({
  tabStub: async (name: string) => {
    const { defineComponent, h } = await import('vue');
    return {
      default: defineComponent({
        name: `Stub-${name}`,
        emits: ['changed'],
        setup(_props, { emit }) {
          return () =>
            h('div', { class: 'tab-stub', 'data-tab': name }, [
              h('button', { onClick: () => emit('changed') }, `changed-${name}`),
            ]);
        },
      }),
    };
  },
  publishStub: async () => {
    const { h } = await import('vue');
    type Emit = (event: 'published' | 'update:modelValue', value: unknown) => void;
    return {
      default: {
        name: 'PublishDialogStub',
        props: { modelValue: Boolean, agent: { type: Object, required: true } },
        emits: ['update:modelValue', 'published'],
        setup(props: { modelValue: boolean }, { emit }: { emit: Emit }) {
          function published() {
            emit('published', { id: 'v4', version: 4 });
            emit('update:modelValue', false);
          }
          return () =>
            props.modelValue
              ? h('div', { class: 'publish-stub' }, [
                  h('button', { onClick: published }, 'published-stub'),
                ])
              : null;
        },
      },
    };
  },
  conflictStub: async () => {
    const { h } = await import('vue');
    return { default: { name: 'ConflictDialogStub', render: () => h('i', { class: 'conflict' }) } };
  },
}));

vi.mock('./build/BuildTab.vue', () => tabStub('build'));
vi.mock('./versions/VersionsTab.vue', () => tabStub('versions'));
vi.mock('./settings/SettingsTab.vue', () => tabStub('settings'));
vi.mock('@/components/grant/ResourceGrantPanel.vue', () => tabStub('grants'));
vi.mock('./versions/PublishDialog.vue', () => publishStub());
vi.mock('@/workflow/editor/ConflictDialog.vue', () => conflictStub());
vi.mock('@/workflow/nodes', () => ({}));
vi.mock('@/workflow/editor/useDraftEditor', () => ({ useDraftEditor: vi.fn() }));

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  getAgent: vi.fn(),
  deleteAgent: vi.fn(),
}));

const Blank = { render: () => null };
const OWNER = ['api_key', 'delete', 'edit', 'grant', 'logs', 'publish', 'transfer', 'use', 'view'];
const PUBLISHED_AT = '2026-12-22T02:00:00Z';
const V3 = { id: 'v3', version: 3, published_at: PUBLISHED_AT };
const ISSUE = { code: 'FIELD_REQUIRED', level: 'error', message: '要选模型', node_id: 'agent' };

interface CreatedEditor {
  agentId: string;
  options: DraftEditorOptions;
  editor: FakeDraftEditor;
}

const editors: CreatedEditor[] = [];

function agent(actions: string[] = OWNER, overrides: Partial<AgentOut> = {}): AgentOut {
  return {
    id: 'a1',
    name: '客服助手',
    description: '',
    kind: 'chat',
    owner_id: 'u-owner',
    current_version: null,
    has_unpublished_changes: true,
    draft_revision: 1,
    my_actions: actions,
    ...overrides,
  } as AgentOut;
}

async function open(path: string) {
  const router: Router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/agents', name: ROUTE_NAMES.agentList, component: Blank },
      { path: '/agents/:agentId', name: ROUTE_NAMES.agentDetail, component: Blank },
    ],
  });
  await router.push(path);
  const mounted = mount(AgentDetailView, {}, {}, { router });
  await flush();
  await flush();
  return { ...mounted, router };
}

function tabNames(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.el-tabs__item')].map((tab) => tab.textContent?.trim() ?? '');
}

function activeTab(root: HTMLElement): string {
  return root.querySelector('.el-tabs__item.is-active')?.textContent?.trim() ?? '';
}

function mountedStubs(root: HTMLElement): string[] {
  return [...root.querySelectorAll<HTMLElement>('.tab-stub')].map((el) => el.dataset.tab ?? '');
}

function readoutTags(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.agent-readouts .el-tag')].map(
    (tag) => tag.textContent?.trim() ?? '',
  );
}

function lastEditor(): CreatedEditor {
  const created = editors.at(-1);
  if (!created) {
    throw new Error('还没有创建编辑器');
  }
  return created;
}

describe('AgentDetailView', () => {
  beforeEach(() => {
    editors.length = 0;
    vi.mocked(getAgent).mockResolvedValue(agent());
    vi.mocked(useDraftEditor).mockImplementation((agentId, options) => {
      const editor = fakeDraftEditor();
      provideDraftEditor(editor);
      editors.push({ agentId, options, editor });
      return editor;
    });
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('shows the not-found page on 404 without building an editor', async () => {
    vi.mocked(getAgent).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: '智能体不存在',
        status: 404,
        code: 'AGENT_NOT_FOUND',
      }),
    );
    const { root } = await open('/agents/a-x');
    expect(getAgent).toHaveBeenCalledWith('a-x', expect.any(AbortSignal));
    expect(root.querySelector('h1')?.textContent).toBe('智能体');
    expect(root.textContent).toContain('智能体不存在或无权访问');
    expect(root.querySelector('.el-tabs')).toBeNull();
    expect(useDraftEditor).not.toHaveBeenCalled();
  });

  // 第 1.4 节的权限表：每行一个动作；transfer 在授权面板里，页面上不多出东西
  it.each([
    { row: 'view', actions: ['view'], tabs: ['编排', '版本'], publish: false, remove: false },
    {
      row: 'edit',
      actions: ['edit', 'use', 'view'],
      tabs: ['编排', '版本', '设置'],
      publish: false,
      remove: false,
    },
    {
      row: 'publish',
      actions: ['edit', 'publish', 'use', 'view'],
      tabs: ['编排', '版本', '设置'],
      publish: true,
      remove: false,
    },
    {
      row: 'grant',
      actions: ['grant', 'view'],
      tabs: ['编排', '版本', '授权'],
      publish: false,
      remove: false,
    },
    {
      row: 'delete',
      actions: ['delete', 'view'],
      tabs: ['编排', '版本'],
      publish: false,
      remove: true,
    },
    {
      row: 'transfer',
      actions: ['transfer', 'view'],
      tabs: ['编排', '版本'],
      publish: false,
      remove: false,
    },
    { row: 'publish without view', actions: ['publish'], tabs: [], publish: false, remove: false },
  ])('$row: tabs, publish and delete follow my_actions', async ({ actions, tabs, ...shown }) => {
    vi.mocked(getAgent).mockResolvedValue(agent(actions));
    const { root } = await open('/agents/a1');
    expect(tabNames(root)).toEqual(tabs);
    expect(findByText('发布') !== undefined).toBe(shown.publish);
    expect(findByText('删除') !== undefined).toBe(shown.remove);
    const { agentId, options } = lastEditor();
    expect(agentId).toBe('a1');
    expect(options.canView.value).toBe(actions.includes('view'));
    expect(options.canEdit.value).toBe(actions.includes('edit'));
    expect(root.querySelector('.conflict') !== null).toBe(actions.includes('view'));
  });

  it('leaves manage_any admins only the access tab and delete, without the draft', async () => {
    vi.mocked(getAgent).mockResolvedValue(agent(['delete', 'grant', 'transfer']));
    const { root } = await open('/agents/a1?tab=build');
    expect(tabNames(root)).toEqual(['授权']);
    expect(mountedStubs(root)).toEqual(['grants']);
    const panel = root.querySelector('[data-tab="grants"]');
    expect(panel?.getAttribute('resource-type')).toBe('agent');
    expect(panel?.getAttribute('resource-id')).toBe('a1');
    expect(findByText('删除')).toBeDefined();
    expect(findByText('发布')).toBeUndefined();
    expect(lastEditor().options.canView.value).toBe(false);
    expect(root.querySelector('.conflict')).toBeNull();
  });

  it('reads 未发布 before the first publish, then the version, the time and the changes', async () => {
    const never = await open('/agents/a1');
    expect(never.root.querySelector('.agent-readouts')?.textContent).toContain('对话型');
    expect(readoutTags(never.root)).toEqual(['未发布']);
    unmountAll();

    vi.mocked(getAgent).mockResolvedValue(agent(OWNER, { kind: 'task', current_version: V3 }));
    const { root } = await open('/agents/a1');
    const text = root.querySelector('.agent-readouts')?.textContent ?? '';
    expect(text).toContain('任务型');
    expect(text).toContain('当前版本v3');
    expect(text).toContain(`发布于${formatDateTime(PUBLISHED_AT)}`);
    expect(readoutTags(root)).toEqual(['有未发布的修改']);
  });

  it('follows the editor each time it loads or saves the draft', async () => {
    const synced = agent(OWNER, { current_version: V3, has_unpublished_changes: false });
    vi.mocked(getAgent).mockResolvedValue(synced);
    const { root } = await open('/agents/a1');
    expect(readoutTags(root)).toEqual([]);

    const { editor } = lastEditor();
    editor.meta.value = sampleDraftMeta({ revision: 2, hasUnpublishedChanges: true });
    await flush();
    expect(readoutTags(root)).toEqual(['有未发布的修改']);

    // 和自动保存赛跑、拉回来的是保存前的智能体：不覆盖编辑器的结果
    findByText('changed-build')?.click();
    await vi.waitFor(() => expect(getAgent).toHaveBeenCalledTimes(2));
    await flush();
    expect(readoutTags(root)).toEqual(['有未发布的修改']);

    editor.meta.value = sampleDraftMeta({ revision: 3, hasUnpublishedChanges: false });
    await flush();
    expect(readoutTags(root)).toEqual([]);
  });

  it('publishes through the dialog and reloads the agent', async () => {
    vi.mocked(getAgent)
      .mockResolvedValueOnce(agent())
      .mockResolvedValueOnce(
        agent(OWNER, { current_version: { ...V3, version: 4 }, has_unpublished_changes: false }),
      );
    const { root } = await open('/agents/a1');
    expect(root.querySelector('.publish-stub')).toBeNull();
    findByText('发布')?.click();
    await flush();
    findByText('published-stub')?.click();

    await vi.waitFor(() => expect(root.textContent).toContain('当前版本v4'));
    expect(readoutTags(root)).toEqual([]);
    expect(root.querySelector('.publish-stub')).toBeNull();
    expect(getAgent).toHaveBeenCalledTimes(2);
    expect(useDraftEditor).toHaveBeenCalledTimes(1);
  });

  it('deletes after confirming and goes back to the list', async () => {
    vi.mocked(deleteAgent).mockResolvedValue();
    const { router } = await open('/agents/a1?tab=versions');
    findByText('删除')?.click();
    const box = await vi.waitFor(() => {
      const found = document.querySelector('.el-message-box');
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    expect(box.textContent).toContain('删除后前台不能再使用，草稿和版本一起删除，不能恢复。');
    [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();

    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.agentList));
    expect(deleteAgent).toHaveBeenCalledWith('a1');
    expect(router.currentRoute.value.query.tab).toBeUndefined();
  });

  it('switches to the build tab when the editor is asked to focus an issue', async () => {
    const { root, router } = await open('/agents/a1?tab=versions');
    expect(activeTab(root)).toBe('版本');
    expect(mountedStubs(root)).toEqual(['versions']);

    lastEditor().editor.requestFocus(ISSUE as Issue);
    await vi.waitFor(() => expect(router.currentRoute.value.query.tab).toBe('build'));
    await flush();
    expect(activeTab(root)).toBe('编排');
    expect(mountedStubs(root)).toEqual(['build', 'versions']);
  });

  it('reloads the agent when a tab changes it, and shows 404 if it is gone', async () => {
    vi.mocked(getAgent)
      .mockResolvedValueOnce(agent())
      .mockResolvedValueOnce(agent(OWNER, { name: '售后助手' }))
      .mockRejectedValueOnce(
        new ProblemDetailError({ type: 'about:blank', title: '智能体不存在', status: 404 }),
      );
    const { root } = await open('/agents/a1?tab=settings');
    findByText('changed-settings')?.click();
    await vi.waitFor(() => expect(root.querySelector('h1')?.textContent).toBe('售后助手'));
    expect(useDraftEditor).toHaveBeenCalledTimes(1);

    findByText('changed-settings')?.click();
    await vi.waitFor(() => expect(root.textContent).toContain('智能体不存在或无权访问'));
    expect(root.querySelector('.el-tabs')).toBeNull();
  });

  it('builds a new editor when another agent is opened', async () => {
    vi.mocked(getAgent).mockImplementation(async (id) => agent(OWNER, { id, name: id }));
    const { root, router } = await open('/agents/a1');
    await router.push('/agents/a2');
    await vi.waitFor(() => expect(root.querySelector('h1')?.textContent).toBe('a2'));
    expect(editors.map((item) => item.agentId)).toEqual(['a1', 'a2']);
  });
});
