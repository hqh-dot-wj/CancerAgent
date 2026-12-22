/**
 * 调试面板测试用的事件流（只给 *.test.ts 用）：替换 chat-ui 的 openEventStream，记下每次打开的流，
 * 测试里按需推事件。
 * @example
 * vi.mock('@agent-platform/chat-ui', async (original) =>
 *   (await import('./testing/fakeRunStream')).withFakeStream(await original()));
 */
import type * as ChatUi from '@agent-platform/chat-ui';

type ChatUiModule = typeof ChatUi;

export interface FakeStream {
  readonly url: string;
  readonly options: ChatUi.EventStreamOptions;
  /** 结束方式；还连着时为 null */
  readonly ended: ChatUi.EventStreamEnd | null;
  /** 推一条事件（data 按 JSON 序列化）；推了终止事件后流结束 */
  push(type: string, data: unknown): void;
  /** 非 2xx 的响应：不重连，流以 failed 结束 */
  fail(response: Response): void;
}

const opened: FakeStream[] = [];
let eventSeq = 0;

/** 按打开的先后 */
export function openedStreams(): readonly FakeStream[] {
  return opened;
}

export function lastStream(): FakeStream {
  const stream = opened.at(-1);
  if (!stream) {
    throw new Error('还没有打开过事件流');
  }
  return stream;
}

/** beforeEach 里调用 */
export function resetFakeStreams(): void {
  opened.length = 0;
}

function openFakeStream(options: ChatUi.EventStreamOptions): ChatUi.EventStream {
  let settle: (end: ChatUi.EventStreamEnd) => void = () => undefined;
  const done = new Promise<ChatUi.EventStreamEnd>((resolve) => {
    settle = resolve;
  });
  const stream = {
    url: options.url,
    options,
    ended: null as ChatUi.EventStreamEnd | null,
    push(type: string, data: unknown): void {
      if (stream.ended === null) {
        eventSeq += 1;
        options.onEvent({ id: `${eventSeq}-0`, type, data: JSON.stringify(data) });
        finishIf(options.isTerminal(type), 'terminal');
      }
    },
    fail(response: Response): void {
      if (stream.ended === null) {
        options.onHttpError?.(response.status, response);
        finishIf(true, 'failed');
      }
    },
  };
  function finishIf(condition: boolean, end: ChatUi.EventStreamEnd): void {
    if (condition && stream.ended === null) {
      stream.ended = end;
      settle(end);
    }
  }
  opened.push(stream);
  return { close: () => finishIf(true, 'closed'), done };
}

/** vi.mock 的工厂里用：只换 openEventStream，事件归并、Markdown 渲染用 chat-ui 真的 */
export function withFakeStream(actual: ChatUiModule): ChatUiModule {
  return { ...actual, openEventStream: openFakeStream };
}
