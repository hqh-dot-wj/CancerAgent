import { problemError } from '@agent-platform/api-client';
import {
  applyRunEvent,
  type EventStream,
  type EventStreamEnd,
  initialRunState,
  isTerminalRunEvent,
  openEventStream,
  type RunState,
  type SseEvent,
} from '@agent-platform/chat-ui';
import { computed, getCurrentScope, onScopeDispose, proxyRefs, ref, shallowRef } from 'vue';
import { runEventsUrl } from '@/api/agentRuns';
import { apiConfig } from '@/api/client';
import { problemMessage } from '@/api/problem';
import { i18n } from '@/plugins/i18n';

// 和 api-client 发的请求一样：后端的 CSRF 校验要求这个头非空
const REQUESTED_WITH = 'fetch';

/** 一次运行的事件流（不要解构，直接用 stream.state、stream.failure） */
export interface RunStream {
  /** 事件归并出的运行状态；还没订阅过时为 null */
  readonly state: RunState | null;
  /** 连着（含断线后的自动重连） */
  readonly connected: boolean;
  /** 订阅失败（HTTP 错误、重连次数用完）时的说明，否则为空串 */
  readonly failure: string;
  /** 订阅一次运行，从头重放：先关掉上一个，状态从 initialRunState() 重新归并 */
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
    state.value = initialRunState();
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

  // 流以 failed 结束：有接口错误时按错误码文案，否则是连接断开
  const failure = computed(() => {
    if (ended.value !== 'failed') {
      return '';
    }
    return httpError.value
      ? problemMessage(httpError.value)
      : i18n.global.t('agentRuns.debug.streamLost');
  });

  if (getCurrentScope()) {
    onScopeDispose(close);
  }
  return proxyRefs({ state, connected, failure, open, close });
}
