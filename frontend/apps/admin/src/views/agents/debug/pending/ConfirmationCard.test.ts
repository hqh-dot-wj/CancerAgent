import { formatDateTime } from '@agent-platform/shared';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { nextTick } from 'vue';
import { type PendingItem, submitConfirmations } from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, mount, unmountAll } from '@/testing';
import { problem } from '../testing/fixtures';
import { confirmationItem, hostOver, pausedOn } from '../testing/pending';
import type { PendingHost } from '../useRunStream';
import PendingList from './PendingList.vue';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  submitConfirmations: vi.fn(),
  submitHumanInput: vi.fn(),
}));

const t = i18n.global.t;
const NOW = new Date('2026-12-22T02:00:00Z');
const UNUSED: PendingHost = {
  replacePending: () => undefined,
  dismissPending: () => undefined,
  syncPending: () => Promise.resolve(),
};

const ORDER = confirmationItem('c1', {
  title: '创建订单',
  operation: 'create_order',
  arguments: { note: '长'.repeat(3000), sku: 'A-1' },
  side_effect: true,
});
const TRANSFER = confirmationItem('c3', {
  title: '发送邮件',
  operation: 'send_mail',
  arguments: { to: 'alice\u200b@example.test', file: 'report\u202efdp.sh' },
});
const SEARCH = confirmationItem('c2', {
  title: '查询订单',
  tool_name: '',
  operation: 'search_orders',
  arguments: { q: '年假' },
  side_effect: false,
});

function setup(items: readonly PendingItem[]) {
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

function cards(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.pending-card')];
}

function cardOf(title: string): HTMLElement {
  const card = cards().find((element) =>
    element.querySelector('.pending-card__title')?.textContent?.includes(title),
  );
  if (!card) {
    throw new Error(`没有「${title}」的卡片`);
  }
  return card;
}

function buttonIn(card: HTMLElement, text: string): HTMLButtonElement {
  const button = findByText(text, 'button', card);
  if (!(button instanceof HTMLButtonElement)) {
    throw new Error(`卡片里没有「${text}」`);
  }
  return button;
}

function footerOf(card: HTMLElement): string[] {
  return [...(card.querySelector('.pending-card__actions')?.children ?? [])].map(
    (element) => element.textContent?.trim() ?? '',
  );
}

describe('confirmation card', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
    vi.useRealTimers();
  });

  it('shows the operation and its arguments in full, with side effects next to the buttons', () => {
    setup([ORDER, SEARCH]);

    const order = cardOf('创建订单');
    expect(order.querySelector('.pending-card__title span')?.textContent).toBe(
      '订单系统 / 创建订单',
    );
    expect(order.querySelector('code')?.textContent?.trim()).toBe('create_order');
    expect(order.querySelector('pre')?.textContent).toBe(
      JSON.stringify(ORDER.tool.arguments, null, 2),
    );
    expect(footerOf(order)).toEqual([
      t('agentRuns.pending.sideEffect'),
      t('agentRuns.pending.reject'),
      t('agentRuns.pending.approve'),
    ]);
    expect(buttonIn(order, t('agentRuns.pending.approve')).className).toContain(
      'el-button--danger',
    );

    const search = cardOf('查询订单');
    expect(search.querySelector('.pending-card__title span')?.textContent).toBe('查询订单');
    expect(footerOf(search)).toEqual([
      t('agentRuns.pending.reject'),
      t('agentRuns.pending.approve'),
    ]);
    expect(buttonIn(search, t('agentRuns.pending.approve')).className).toContain(
      'el-button--primary',
    );
  });

  it('marks characters in the arguments that cannot be seen', () => {
    setup([TRANSFER]);
    const args = cardOf('发送邮件').querySelector('pre');
    expect([...(args?.querySelectorAll('mark') ?? [])].map((mark) => mark.textContent)).toEqual([
      '\\u200b',
      '\\u202e',
    ]);
    expect(args?.textContent).toContain('"to": "alice\\u200b@example.test"');
  });

  it('sends one decision per card and keeps what the response leaves', async () => {
    vi.mocked(submitConfirmations)
      .mockResolvedValueOnce({ pending: [SEARCH] })
      .mockResolvedValueOnce({ pending: [] });
    const { props } = setup([ORDER, SEARCH]);

    buttonIn(cardOf('创建订单'), t('agentRuns.pending.approve')).click();
    // 卡片本身就是确认：不弹二次确认框
    expect(document.querySelector('.el-message-box')).toBeNull();
    expect(submitConfirmations).toHaveBeenCalledWith('r1', [{ item_id: 'c1', approved: true }]);
    await vi.waitFor(() => expect(cards()).toHaveLength(1));
    expect(cardOf('查询订单')).toBeTruthy();
    expect(props.state.status).toBe('paused');

    buttonIn(cardOf('查询订单'), t('agentRuns.pending.reject')).click();
    expect(submitConfirmations).toHaveBeenLastCalledWith('r1', [
      { item_id: 'c2', approved: false },
    ]);
    await vi.waitFor(() => expect(cards()).toHaveLength(0));
    expect(props.state.status).toBe('running');
  });

  it('locks the other cards while one is being sent', async () => {
    let settle: (value: { pending: PendingItem[] }) => void = () => undefined;
    vi.mocked(submitConfirmations).mockReturnValue(
      new Promise((resolve) => {
        settle = resolve;
      }),
    );
    setup([ORDER, SEARCH]);

    buttonIn(cardOf('创建订单'), t('agentRuns.pending.approve')).click();
    await nextTick();
    expect(buttonIn(cardOf('查询订单'), t('agentRuns.pending.approve')).disabled).toBe(true);
    settle({ pending: [SEARCH] });
    await vi.waitFor(() =>
      expect(buttonIn(cardOf('查询订单'), t('agentRuns.pending.approve')).disabled).toBe(false),
    );
  });

  it.each(['PENDING_ITEM_NOT_FOUND', 'RUN_NOT_PAUSED'])(
    'marks the card handled after 409 %s and syncs the pending items',
    async (code) => {
      vi.mocked(submitConfirmations).mockRejectedValue(problem(409, code));
      const { props, syncPending } = setup([ORDER, SEARCH]);

      buttonIn(cardOf('创建订单'), t('agentRuns.pending.reject')).click();
      await vi.waitFor(() =>
        expect(cardOf('创建订单').textContent).toContain(t('agentRuns.pending.handled')),
      );
      expect(cardOf('创建订单').querySelector('button')).toBeNull();
      expect(syncPending).toHaveBeenCalledTimes(1);
      expect(props.state.pending.map((item) => item.item_id)).toEqual(['c2']);
      // 留在原位，排在前面
      expect(cards().map((card) => card.querySelector('code')?.textContent?.trim())).toEqual([
        'create_order',
        'search_orders',
      ]);
      expect(document.querySelector('.el-message')).toBeNull();
    },
  );

  it('explains other errors and keeps the card', async () => {
    vi.mocked(submitConfirmations).mockRejectedValue(problem(404, 'RUN_NOT_FOUND'));
    const { syncPending } = setup([SEARCH]);

    buttonIn(cardOf('查询订单'), t('agentRuns.pending.approve')).click();
    await vi.waitFor(() =>
      expect(document.querySelector('.el-message')?.textContent).toContain(
        t('errors.RUN_NOT_FOUND'),
      ),
    );
    expect(buttonIn(cardOf('查询订单'), t('agentRuns.pending.approve')).disabled).toBe(false);
    expect(syncPending).not.toHaveBeenCalled();
  });

  it('counts down to the deadline and disables the buttons once it passes', async () => {
    vi.useFakeTimers({ now: NOW });
    const at = (seconds: number) => new Date(NOW.getTime() + seconds * 1000).toISOString();
    setup([
      { ...SEARCH, deadline_at: at(65) },
      confirmationItem('c3', { title: '一小时' }, { deadline_at: at(3723) }),
      confirmationItem('c4', { title: '两天' }, { deadline_at: at(2 * 86_400 + 3 * 3600 + 5) }),
    ]);
    const countdownOf = (title: string) => cardOf(title).querySelector('.pending-card__countdown');

    expect(countdownOf('查询订单')?.textContent?.trim()).toBe(
      t('agentRuns.pending.remaining', { time: '1:05' }),
    );
    expect(countdownOf('查询订单')?.getAttribute('title')).toBe(formatDateTime(at(65)));
    expect(countdownOf('一小时')?.textContent?.trim()).toBe(
      t('agentRuns.pending.remaining', { time: '1:02:03' }),
    );
    expect(countdownOf('两天')?.textContent?.trim()).toBe(
      t('agentRuns.pending.remaining', { time: t('agentRuns.pending.days', { d: 2, h: 3 }) }),
    );

    await vi.advanceTimersByTimeAsync(1000);
    expect(countdownOf('查询订单')?.textContent?.trim()).toBe(
      t('agentRuns.pending.remaining', { time: '1:04' }),
    );

    await vi.advanceTimersByTimeAsync(64_000);
    const card = cardOf('查询订单');
    expect(card.querySelector('.pending-card__countdown')).toBeNull();
    expect(card.textContent).toContain(t('agentRuns.pending.expired'));
    expect(buttonIn(card, t('agentRuns.pending.approve')).disabled).toBe(true);
    expect(buttonIn(card, t('agentRuns.pending.reject')).disabled).toBe(true);
    // 别的卡片照常
    expect(buttonIn(cardOf('一小时'), t('agentRuns.pending.approve')).disabled).toBe(false);
  });
});
