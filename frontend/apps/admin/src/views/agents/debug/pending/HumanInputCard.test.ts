import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type PendingItem, submitHumanInput } from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { field, problem } from '../testing/fixtures';
import { hostOver, humanInputItem, pausedOn } from '../testing/pending';
import type { PendingHost } from '../useRunStream';
import PendingList from './PendingList.vue';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  submitConfirmations: vi.fn(),
  submitHumanInput: vi.fn(),
}));

const t = i18n.global.t;
const UNUSED: PendingHost = {
  replacePending: () => undefined,
  dismissPending: () => undefined,
  syncPending: () => Promise.resolve(),
};

// 默认值由服务端算好，放在 default 里
const FIELDS = [
  field('summary', 'string', { label: '摘要', default: { value: '初稿' } }),
  field('level', 'string', { label: '级别', options: ['低', '高'], default: { value: '高' } }),
  field('score', 'number', { label: '评分', default: { value: 3 } }),
  field('urgent', 'boolean', { label: '加急', default: { value: true } }),
  field('tags', 'array[string]', { label: '标签', default: { value: ['a', 'b'] } }),
  field('comment', 'string', { label: '意见', required: true, max_length: 20 }),
];
const REVIEW = humanInputItem('h1', {
  title: '审核草稿',
  content: '**请审核**下面的草稿',
  fields: FIELDS,
  actions: [
    { id: 'reject', label: '退回', style: 'danger' },
    { id: 'later', label: '稍后', style: 'default' },
    { id: 'approve', label: '通过', style: 'primary' },
  ],
});

function setup(items: readonly PendingItem[] = [REVIEW]) {
  const syncPending = vi.fn(() => Promise.resolve());
  const view = mount(PendingList, {
    runId: 'r1',
    state: pausedOn(items),
    host: UNUSED,
    graph: null,
  });
  view.props.host = hostOver(view.props, syncPending);
  return { ...view, syncPending };
}

function control<T extends HTMLElement = HTMLInputElement>(name: string): T {
  const element = document.querySelector<T>(`.human-input-card [name="${name}"]`);
  if (!element) {
    throw new Error(`没有字段 ${name}`);
  }
  return element;
}

function itemOf(label: string): HTMLElement | null {
  const labels = [...document.querySelectorAll<HTMLElement>('.el-form-item__label')];
  return labels.find((node) => node.textContent === label)?.closest('.el-form-item') ?? null;
}

function actionButtons(): HTMLButtonElement[] {
  return [...document.querySelectorAll<HTMLButtonElement>('.pending-card__actions button')];
}

function press(label: string): void {
  const button = findByText(
    label,
    'button',
    document.querySelector('.human-input-card') ?? document,
  );
  button?.click();
}

describe('human input card', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('fills the defaults from the server and marks the required fields', async () => {
    setup();
    await flush();

    expect(document.querySelector('.pending-card__title')?.textContent?.trim()).toBe('审核草稿');
    expect(document.querySelector('.answer-markdown strong')?.textContent).toBe('请审核');
    expect(control<HTMLTextAreaElement>('summary').value).toBe('初稿');
    expect(itemOf('级别')?.querySelector('.el-select')?.textContent).toContain('高');
    expect(control('score').value).toBe('3');
    expect(itemOf('加急')?.querySelector('[role="switch"]')?.getAttribute('aria-checked')).toBe(
      'true',
    );
    const tags = [...(itemOf('标签')?.querySelectorAll('.el-tag') ?? [])];
    expect(tags.map((node) => node.textContent?.trim())).toEqual(['a', 'b']);
    expect(control<HTMLTextAreaElement>('comment').value).toBe('');
    expect(control('comment').getAttribute('maxlength')).toBe('20');
    const required = FIELDS.map((decl) => itemOf(decl.label)?.classList.contains('is-required'));
    expect(required).toEqual([false, false, false, false, false, true]);
  });

  it('lays the actions out in order and style', () => {
    setup();

    const buttons = actionButtons();
    expect(buttons.map((button) => button.textContent?.trim())).toEqual(['退回', '稍后', '通过']);
    expect(buttons[0]?.className).toContain('el-button--danger');
    expect(buttons[1]?.className).not.toMatch(/el-button--(primary|danger)/);
    expect(buttons[2]?.className).toContain('el-button--primary');
  });

  it('submits the values of every field with the action pressed', async () => {
    vi.mocked(submitHumanInput).mockResolvedValue({ pending: [] });
    const { props } = setup();
    await flush();

    typeInto(control<HTMLTextAreaElement>('summary'), '改过的初稿');
    const score = control('score');
    typeInto(score, '4');
    score.dispatchEvent(new Event('change'));
    itemOf('加急')?.querySelector<HTMLElement>('.el-switch')?.click();
    typeInto(control<HTMLTextAreaElement>('comment'), '可以发');
    await flush();
    press('稍后');

    expect(submitHumanInput).toHaveBeenCalledWith('r1', {
      item_id: 'h1',
      action_id: 'later',
      values: {
        summary: '改过的初稿',
        level: '高',
        score: 4,
        urgent: false,
        tags: ['a', 'b'],
        comment: '可以发',
      },
    });
    await vi.waitFor(() => expect(document.querySelector('.human-input-card')).toBeNull());
    expect(props.state).toMatchObject({ status: 'running', pending: [] });
  });

  it('shows HUMAN_INPUT_INVALID under the field it names', async () => {
    vi.mocked(submitHumanInput).mockRejectedValue(
      problem(400, 'HUMAN_INPUT_INVALID', '意见 超过 20 个字符', { field: 'comment' }),
    );
    setup();

    press('通过');
    await vi.waitFor(() =>
      expect(itemOf('意见')?.querySelector('.el-form-item__error')?.textContent?.trim()).toBe(
        '意见 超过 20 个字符',
      ),
    );
    expect(document.querySelector('.human-input-card__problem')).toBeNull();
    expect(document.querySelector('.el-message')).toBeNull();

    // 改了值，标红去掉
    typeInto(control<HTMLTextAreaElement>('comment'), '短一点');
    await vi.waitFor(() =>
      expect(itemOf('意见')?.querySelector('.el-form-item__error')).toBeNull(),
    );
  });

  it('puts HUMAN_INPUT_INVALID at the top of the form when no field is named', async () => {
    const detail = '缺少必填输入：意见';
    vi.mocked(submitHumanInput).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: '填写的内容不符合表单',
        status: 400,
        code: 'HUMAN_INPUT_INVALID',
        detail,
      }),
    );
    setup();

    press('通过');
    await vi.waitFor(() =>
      expect(document.querySelector('.human-input-card__problem')?.textContent).toBe(
        t('agentRuns.steps.errorWithMessage', {
          text: t('errors.HUMAN_INPUT_INVALID'),
          message: detail,
        }),
      ),
    );
    expect(document.querySelector('.el-form-item__error')).toBeNull();
    expect(actionButtons().every((button) => !button.disabled)).toBe(true);
  });

  it('renders the content as Markdown without running scripts', async () => {
    const flag = window as { pendingXss?: number };
    setup([
      humanInputItem('h2', {
        content:
          '<script>window.pendingXss = 1</script>\n\n<img src=x onerror="window.pendingXss = 2">',
      }),
    ]);
    await flush();

    const content = document.querySelector('.human-input-card .answer-markdown');
    expect(content?.querySelector('script, img')).toBeNull();
    expect(content?.textContent).toContain('<script>window.pendingXss = 1</script>');
    expect(flag.pendingXss).toBeUndefined();
  });

  it('disables the actions once the deadline has passed', async () => {
    setup([
      humanInputItem(
        'h3',
        { title: '', fields: [field('note', 'string')] },
        {
          deadline_at: '2020-01-01T00:00:00Z',
        },
      ),
    ]);
    await flush();

    // 表单没有标题时用节点名，节点不在草稿里时用类型名
    expect(document.querySelector('.pending-card__title')?.textContent?.trim()).toBe(
      t('agentNodes.types.human_input'),
    );
    expect(document.querySelector('.human-input-card')?.textContent).toContain(
      t('agentRuns.pending.expired'),
    );
    expect(actionButtons().every((button) => button.disabled)).toBe(true);
    expect(control<HTMLTextAreaElement>('note').disabled).toBe(true);
  });
});
