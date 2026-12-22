import { afterEach, beforeEach, describe, expect, it, type MockInstance, vi } from 'vitest';
import { getDraftIssues, publishAgent } from '@/api/agents';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import {
  type FakeDraftEditor,
  fakeDraftEditor,
  provideFakeEditor,
  sampleDraftMeta,
} from '@/testing/draftEditor';
import { agentOf, EDITOR, issueOf, problemOf, versionOf } from './fixtures';
import PublishDialog from './PublishDialog.vue';

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  publishAgent: vi.fn(),
  getDraftIssues: vi.fn(),
}));

// 问题列表是 FA2a 的：换成每个问题一个按钮的替身
vi.mock('@/workflow/editor/IssueList.vue', async () => ({
  default: (await import('./IssueListStub')).default,
}));

const WARNING = issueOf('OUTLET_UNCONNECTED', 'warning');
const ERROR = issueOf('MODEL_NOT_USABLE');

async function open(editor: FakeDraftEditor = fakeDraftEditor(), actions = EDITOR) {
  const onPublished = vi.fn();
  const mounted = mount(
    PublishDialog,
    {
      modelValue: false,
      agent: agentOf(actions),
      onPublished,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    {},
    { provide: [provideFakeEditor(editor)] },
  );
  await flush();
  mounted.props.modelValue = true;
  await flush();
  return { ...mounted, editor, onPublished };
}

function dialog(): HTMLElement {
  return document.querySelector('.el-dialog') as HTMLElement;
}

function publishButton(): HTMLButtonElement {
  return findByText('发布', 'button', dialog()) as HTMLButtonElement;
}

function listed(): string[] {
  return [...dialog().querySelectorAll('.issue-stub')].map((button) => button.textContent ?? '');
}

function noteInput(): HTMLTextAreaElement {
  return dialog().querySelector('textarea[name="note"]') as HTMLTextAreaElement;
}

function toasts(): string {
  return [...document.querySelectorAll('.el-message')].map((el) => el.textContent).join('|');
}

describe('PublishDialog', () => {
  beforeEach(() => {
    vi.mocked(publishAgent)
      .mockReset()
      .mockResolvedValue(versionOf(4, { is_current: true }));
    vi.mocked(getDraftIssues).mockReset().mockResolvedValue({ revision: 1, issues: [] });
  });

  afterEach(unmountAll);

  it('saves the draft first, then lists what the publish check found and blocks on errors', async () => {
    const editor = fakeDraftEditor();
    const order: string[] = [];
    vi.spyOn(editor, 'flush').mockImplementation(async () => {
      order.push('flush');
      return true;
    });
    vi.mocked(getDraftIssues).mockImplementation(async () => {
      order.push('check');
      return { revision: 1, issues: [ERROR, WARNING] };
    });
    await open(editor);

    expect(order).toEqual(['flush', 'check']);
    expect(getDraftIssues).toHaveBeenCalledWith('a1', 'publish', expect.any(AbortSignal));
    expect(listed()).toEqual(['MODEL_NOT_USABLE', 'OUTLET_UNCONNECTED']);
    expect(dialog().querySelector('.issue-list-stub')?.getAttribute('data-graph')).toBe('chat');
    expect(publishButton().disabled).toBe(true);
    expect(dialog().textContent).toContain('发布后线上立即使用新版本');
  });

  it('lists warnings but still lets them publish', async () => {
    vi.mocked(getDraftIssues).mockResolvedValue({ revision: 1, issues: [WARNING] });
    await open();

    expect(listed()).toEqual(['OUTLET_UNCONNECTED']);
    expect(publishButton().disabled).toBe(false);
  });

  it('falls back to the issues of the last save when the check saw another revision or failed', async () => {
    vi.mocked(getDraftIssues).mockResolvedValueOnce({ revision: 2, issues: [ERROR] });
    const editor = fakeDraftEditor({ meta: sampleDraftMeta({ issues: [WARNING] }) });
    const { props } = await open(editor);

    expect(listed()).toEqual(['OUTLET_UNCONNECTED']);
    expect(publishButton().disabled).toBe(false);

    vi.mocked(getDraftIssues).mockRejectedValueOnce(problemOf(500, 'INTERNAL_SERVER_ERROR'));
    props.modelValue = false;
    await flush();
    props.modelValue = true;
    await flush();
    expect(listed()).toEqual(['OUTLET_UNCONNECTED']);
    expect(publishButton().disabled).toBe(false);
  });

  it('uses the issues of the last save, errors included, when it cannot run the check', async () => {
    const editor = fakeDraftEditor({ meta: sampleDraftMeta({ issues: [ERROR] }) });
    await open(editor, ['view', 'publish']);

    expect(getDraftIssues).not.toHaveBeenCalled();
    expect(listed()).toEqual(['MODEL_NOT_USABLE']);
    expect(publishButton().disabled).toBe(true);
  });

  it('publishes the trimmed note with the draft If-Match, then reports the new version', async () => {
    const editor = fakeDraftEditor({ meta: sampleDraftMeta({ etag: '"draft-7"' }) });
    const { props, onPublished } = await open(editor);

    expect(dialog().querySelector('.issue-list-stub')).toBeNull();
    typeInto(noteInput(), '  换成新的提示词\n修了引用  ');
    await flush();
    publishButton().click();
    await vi.waitFor(() => expect(onPublished).toHaveBeenCalledTimes(1));

    expect(publishAgent).toHaveBeenCalledWith(
      'a1',
      { note: '换成新的提示词\n修了引用' },
      '"draft-7"',
    );
    expect(onPublished.mock.calls[0]?.[0]).toMatchObject({ id: 'ver-4', version: 4 });
    expect(props.modelValue).toBe(false);
    expect(toasts()).toContain('已发布 v4');
  });

  it('caps the note at 200 characters and refuses invisible ones before calling the backend', async () => {
    await open();

    expect(noteInput().getAttribute('maxlength')).toBe('200');
    typeInto(noteInput(), '修了\u200b引用');
    await flush();
    publishButton().click();

    await vi.waitFor(() =>
      expect(dialog().querySelector('.el-form-item__error')?.textContent?.trim()).toBe(
        '不能包含不可见字符或控制字符',
      ),
    );
    expect(publishAgent).not.toHaveBeenCalled();
  });

  it('hands a 412 over to the conflict dialog and closes', async () => {
    vi.mocked(publishAgent).mockRejectedValue(problemOf(412, 'ETAG_MISMATCH'));
    const editor = fakeDraftEditor();
    const reportConflict = vi.spyOn(editor, 'reportConflict');
    const { props, onPublished } = await open(editor);

    publishButton().click();
    await vi.waitFor(() => expect(reportConflict).toHaveBeenCalledTimes(1));

    expect(props.modelValue).toBe(false);
    expect(onPublished).not.toHaveBeenCalled();
  });

  it('replaces the list with the issues of a GRAPH_INVALID rejection', async () => {
    vi.mocked(getDraftIssues).mockResolvedValue({ revision: 1, issues: [WARNING] });
    vi.mocked(publishAgent).mockRejectedValue(problemOf(400, 'GRAPH_INVALID', { issues: [ERROR] }));
    const editor = fakeDraftEditor();
    const showIssues = vi.spyOn(editor, 'showIssues');
    const { props, onPublished } = await open(editor);

    publishButton().click();
    await vi.waitFor(() => expect(listed()).toEqual(['MODEL_NOT_USABLE']));

    expect(showIssues).toHaveBeenCalledWith([ERROR]);
    expect(publishButton().disabled).toBe(true);
    expect(props.modelValue).toBe(true);
    expect(onPublished).not.toHaveBeenCalled();
  });

  it('closes and asks the editor to locate a clicked issue, showing the checked issues there', async () => {
    vi.mocked(getDraftIssues).mockResolvedValue({ revision: 1, issues: [ERROR] });
    const editor = fakeDraftEditor();
    const { props } = await open(editor);

    findByText('MODEL_NOT_USABLE', 'button', dialog())?.click();
    await flush();

    expect(props.modelValue).toBe(false);
    expect(editor.focusRequest.value).toEqual(ERROR);
    expect(editor.issues.value).toEqual([ERROR]);
  });

  it.each<[string, (save: MockInstance<FakeDraftEditor['flush']>) => void]>([
    ['reports false', (save) => save.mockResolvedValueOnce(false)],
    ['throws', (save) => save.mockRejectedValueOnce(new Error('保存出错'))],
  ])('will not publish when saving the draft %s, and saves again on retry', async (_how, fail) => {
    const editor = fakeDraftEditor();
    const save = vi.spyOn(editor, 'flush');
    fail(save);
    await open(editor);

    expect(dialog().textContent).toContain('草稿未保存，不能发布');
    expect(publishButton().disabled).toBe(true);
    expect(getDraftIssues).not.toHaveBeenCalled();

    findByText('重试', 'button', dialog())?.click();
    await flush();
    expect(save).toHaveBeenCalledTimes(2);
    expect(dialog().textContent).not.toContain('草稿未保存');
    expect(publishButton().disabled).toBe(false);
  });

  it('can publish without any change, but not before the draft has loaded', async () => {
    const loaded = fakeDraftEditor({ meta: sampleDraftMeta({ hasUnpublishedChanges: false }) });
    await open(loaded);
    expect(publishButton().disabled).toBe(false);
    unmountAll();

    await open(fakeDraftEditor({ graph: null, meta: null }));
    expect(publishButton().disabled).toBe(true);
  });

  it('shows other failures inside the dialog', async () => {
    vi.mocked(publishAgent).mockRejectedValue(problemOf(428, 'PRECONDITION_REQUIRED'));
    const { props } = await open();

    publishButton().click();
    await vi.waitFor(() => expect(dialog().textContent).toContain('缺少版本信息，请刷新'));
    expect(props.modelValue).toBe(true);
  });
});
