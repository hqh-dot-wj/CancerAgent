import { problemError } from '@agent-platform/api-client';
import {
  applyRunEvent,
  dismissPending,
  type EventStream,
  type EventStreamEnd,
  initialRunState,
  isTerminalRunEvent,
  openEventStream,
  type PendingItem,
  replacePending,
  type RunState,
  type SseEvent,
} from '@agent-platform/chat-ui';
import {
  computed,
  getCurrentScope,
  onScopeDispose,
  proxyRefs,
  ref,
  type ShallowRef,
  shallowRef,
} from 'vue';
import { getRun, runEventsUrl } from '@/api/agentRuns';
import { apiConfig } from '@/api/client';
import { problemMessage } from '@/api/problem';
import { i18n } from '@/plugins/i18n';

// 和 api-client 发的请求一样：后端的 CSRF 校验要求这个头非空
const REQUESTED_WITH = 'fetch';

/**
 * 待处理项的本地状态（admin-agent-v1.md 第 5.7 节）：确认卡片、人工输入表单提交以后调。
 * 事件流里没有「处理掉了其中一项」这种事件，要靠接口的结果更新。
 */
export interface PendingHost {
  /** 接口给的、还没处理的待处理项（提交后的响应、GET /runs/{id}），规则见 chat-ui 的 replacePending */
  replacePending(items: readonly PendingItem[]): void;
  /** 这一项处理掉了（自己提交成功，或接口说它已经不在了） */
  dismissPending(itemId: string): void;
  /** 按 GET /runs/{id} 的 pending 同步；拉不到时什么也不做 */
  syncPending(): Promise<void>;
}

/** 一次运行的事件流（不要解构，直接用 stream.state、stream.failure） */
export interface RunStream extends PendingHost {
  /** 事件归并出的运行状态；还没订阅过时为 null */
  readonly state: RunState | null;
  /** 连着（含断线后的自动重连） */
  readonly connected: boolean;
  /** 订阅失败（HTTP 错误、重连次数用完）时的说明，否则为空串 */
  readonly failure: string;
  /**
   * 订阅一次运行，从头重放：先关掉上一个，状态从 initialRunState() 重新归并。
   * 重放会把已经处理过的待处理项再带回来，重新订阅暂停的运行时接着调 syncPending
   */
  open(runId: string): void;
  close(): void;
}

interface StreamHandlers {
  onEvent(event: SseEvent): void;
  onHttpError(response: Response): void;
}

function connect(runId: string, handlers: StreamHandlers): EventStream {
  return openEventStream({
    url: runEventsUrl(runId),
    fetchImpl: apiConfig.fetchImpl,
    headers: { 'X-Requested-With': REQUESTED_WITH },
    isTerminal: isTerminalRunEvent,
    onEvent: handlers.onEvent,
    onHttpError: (_status, response) => handlers.onHttpError(response),
  });
}

/** 待处理项的本地更新；target() 是正订阅的运行和这次订阅的序号，接口的结果回来时换过订阅就丢掉 */
function pendingHost(
  state: ShallowRef<RunState | null>,
  target: () => { readonly runId: string | null; readonly ticket: number },
): PendingHost {
  const update = (change: (from: RunState) => RunState): void => {
    if (state.value) {
      state.value = change(state.value);
    }
  };
  return {
    replacePending: (items) => update((from) => replacePending(from, items)),
    dismissPending: (itemId) => update((from) => dismissPending(from, itemId)),
    async syncPending() {
      const { runId, ticket } = target();
      if (runId === null) {
        return;
      }
      try {
        const run = await getRun(runId);
        if (target().ticket === ticket) {
          update((from) => replacePending(from, run.pending));
        }
      } catch {
        // 拉不到时以事件流为准
      }
    },
  };
}

/** 从头重放用的初始状态：重新订阅同一次运行时，在这里处理掉的待处理项不再带回来 */
function replayState(previous: RunState | null, sameRun: boolean): RunState {
  const fresh = initialRunState();
  return sameRun && previous ? { ...fresh, handledItems: previous.handledItems } : fresh;
}

/** 流以 failed 结束时的说明：有接口错误时按错误码文案，否则是连接断开 */
function failureOf(ended: EventStreamEnd | null, httpError: unknown): string {
  if (ended !== 'failed') {
    return '';
  }
  return httpError ? problemMessage(httpError) : i18n.global.t('agentRuns.debug.streamLost');
}

/**
 * 后台接入运行的事件流（admin-agent-v1.md 第 5.2 节）：chat-ui 的 openEventStream 读流，
 * 事件交给 applyRunEvent 归并。fetch 取 api/client.ts 的 apiConfig；非 2xx 用 problemError 解析，
 * 401、403 由它转给同一套会话处理。所在组件卸载时关闭。
 */
export function useRunStream(): RunStream {
  const state = shallowRef<RunState | null>(null);
  const connected = ref(false);
  const ended = ref<EventStreamEnd | null>(null);
  const httpError = shallowRef<unknown>(null);
  let current: EventStream | null = null;
  let currentRunId: string | null = null;
  // 每次 open、close 递增：上一个流晚到的事件、结束和错误一律丢掉
  let seq = 0;

  function close(): void {
    seq += 1;
    current?.close();
    current = null;
    connected.value = false;
  }

  function open(runId: string): void {
    close();
    const ticket = seq;
    const live = () => ticket === seq;
    state.value = replayState(state.value, currentRunId === runId);
    currentRunId = runId;
    ended.value = null;
    httpError.value = null;
    connected.value = true;
    current = connect(runId, {
      onEvent: (event) => {
        if (live() && state.value) {
          state.value = applyRunEvent(state.value, event);
        }
      },
      onHttpError: (response) => {
        void problemError(response, apiConfig).then((error) => {
          httpError.value = live() ? error : httpError.value;
        });
      },
    });
    void current.done.then((end) => {
      if (live()) {
        ended.value = end;
        connected.value = false;
        current = null;
      }
    });
  }

  if (getCurrentScope()) {
    onScopeDispose(close);
  }
  return proxyRefs({
    state,
    connected,
    failure: computed(() => failureOf(ended.value, httpError.value)),
    open,
    close,
    ...pendingHost(state, () => ({ runId: currentRunId, ticket: seq })),
  });
}
