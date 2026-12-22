import { createSseParser } from './parser';

/**
 * SSE 客户端（admin-agent-v1.md 第 5.2 节）：用 fetch 读流，自己解析（parser.ts），支持 Last-Event-ID
 * 续传、空闲超时重连和主动关闭。不用 EventSource：它读不到非 200 的状态码和 problem+json，
 * 401、404 时只会无限重连，也不能中途换成带 last_event_id 的请求。
 */

/** 解析出的一条事件；data 是原文（多行用换行拼接），由调用方按事件类型解析 */
export interface SseEvent {
  readonly id: string;
  readonly type: string;
  readonly data: string;
}

export interface EventStreamOptions {
  readonly url: string;
  readonly fetchImpl?: typeof fetch;
  /** 后台传 X-Requested-With */
  readonly headers?: Readonly<Record<string, string>>;
  /** 从这个事件之后续传：同时带 Last-Event-ID 头和 last_event_id 查询参数 */
  readonly lastEventId?: string;
  onEvent(event: SseEvent): void;
  /** 收到终止事件（run.end、run.error）后关闭，不再重连 */
  isTerminal(type: string): boolean;
  /** 204、401、403、404 和其余 4xx：不重连，done 为 failed */
  onHttpError?(status: number, response: Response): void;
  onRetry?(attempt: number, delayMs: number): void;
  /** 这么久没收到任何字节（注释 : ping 也算）就中止重连，默认 45 秒 */
  readonly idleTimeoutMs?: number;
  readonly signal?: AbortSignal;
}

/** terminal：收到终止事件；closed：close() 或 signal 中止；failed：HTTP 错误或重连次数用完 */
export type EventStreamEnd = 'terminal' | 'closed' | 'failed';

export interface EventStream {
  close(): void;
  readonly done: Promise<EventStreamEnd>;
}

/** 服务端每 15 秒发一行 : ping，三次都没收到就当连接断了 */
const DEFAULT_IDLE_TIMEOUT_MS = 45_000;
/** 第一次重连的间隔，之后翻倍；服务端发了 retry 字段时从它开始 */
const RETRY_BASE_MS = 1000;
const RETRY_MAX_MS = 30_000;
/** 连续重连这么多次还不行就放弃；收到任何字节后清零 */
const RETRY_LIMIT = 10;
/** 抖动：间隔随机减去至多两成，同时断开的页面错开重连 */
const RETRY_JITTER = 0.2;
const HTTP_NO_CONTENT = 204;
const HTTP_CLIENT_ERROR = 400;
const HTTP_SERVER_ERROR = 500;
const EVENT_STREAM_TYPE = 'text/event-stream';
const LAST_EVENT_ID_PARAM = 'last_event_id';
/** 请求头按字节发：只有可见 ASCII 的 id 放进去（汉字这类字符会让 fetch 抛错），别的只走查询参数 */
const HEADER_SAFE_ID = /^[\x20-\x7e]+$/;

type Body = NonNullable<Response['body']>;

/** stream：读事件；retry：5xx 这类，按退避重连；fatal：204、4xx、不是事件流，不重连 */
type Verdict = 'stream' | 'retry' | 'fatal';

const ignore = (): undefined => undefined;

class Session {
  readonly done: Promise<EventStreamEnd>;
  private readonly options: EventStreamOptions;
  private settle: (end: EventStreamEnd) => void = ignore;
  private ended = false;
  private lastEventId: string;
  private retryBaseMs = RETRY_BASE_MS;
  /** 连续重连的次数 */
  private failures = 0;
  /** 当前这次连接：空闲超时、close() 都靠中止它 */
  private attempt: AbortController | null = null;
  private idleTimer: ReturnType<typeof setTimeout> | undefined;
  private retryTimer: ReturnType<typeof setTimeout> | undefined;
  /** 退避等待中被关闭时立即结束等待 */
  private wake: () => void = ignore;

  constructor(options: EventStreamOptions) {
    this.options = options;
    this.lastEventId = options.lastEventId ?? '';
    this.done = new Promise((resolve) => {
      this.settle = resolve;
    });
  }

  readonly close = (): void => {
    this.finish('closed');
  };

  start(): void {
    const { signal } = this.options;
    if (signal?.aborted) {
      this.finish('closed');
      return;
    }
    signal?.addEventListener('abort', this.close);
    // 回调里抛出的异常是调用方的 bug：结束这条流并照常抛出，不当成断线去重连
    void this.run().catch((error: unknown) => {
      this.finish('failed');
      throw error;
    });
  }

  private finish(end: EventStreamEnd): void {
    if (this.ended) return;
    this.ended = true;
    clearTimeout(this.idleTimer);
    clearTimeout(this.retryTimer);
    this.attempt?.abort();
    this.wake();
    this.options.signal?.removeEventListener('abort', this.close);
    this.settle(end);
  }

  private async run(): Promise<void> {
    while (!this.ended) {
      if (!(await this.connect())) return;
      await this.backoff();
    }
  }

  /** 连一次；返回 true 表示要按退避重连 */
  private async connect(): Promise<boolean> {
    const attempt = new AbortController();
    this.attempt = attempt;
    this.armIdle();
    try {
      const response = await this.request(attempt.signal);
      if (response === null) return !this.ended;
      // fetchImpl 不理中止、超时以后才返回：这个响应不要了
      if (this.ended || attempt.signal.aborted) {
        discard(response);
        return !this.ended;
      }
      return await this.handle(response, attempt.signal);
    } finally {
      clearTimeout(this.idleTimer);
      this.attempt = null;
    }
  }

  private async request(signal: AbortSignal): Promise<Response | null> {
    const fetchImpl = this.options.fetchImpl ?? fetch;
    const url = this.url();
    const init: RequestInit = {
      method: 'GET',
      credentials: 'include',
      cache: 'no-store',
      headers: this.headers(),
      signal,
    };
    try {
      return await fetchImpl(url, init);
    } catch {
      // 网络错误，或者被空闲超时、close() 中止：由调用方按 ended 区分
      return null;
    }
  }

  private url(): string {
    const { url } = this.options;
    if (this.lastEventId === '') return url;
    const joiner = url.includes('?') ? '&' : '?';
    return `${url}${joiner}${LAST_EVENT_ID_PARAM}=${encodeURIComponent(this.lastEventId)}`;
  }

  private headers(): Headers {
    const headers = new Headers(this.options.headers);
    headers.set('Accept', EVENT_STREAM_TYPE);
    if (HEADER_SAFE_ID.test(this.lastEventId)) headers.set('Last-Event-ID', this.lastEventId);
    return headers;
  }

  private async handle(response: Response, signal: AbortSignal): Promise<boolean> {
    const verdict = classify(response);
    if (verdict === 'fatal') {
      // 响应体归 onHttpError（比如读 problem+json）：结束时不中止这次请求
      this.attempt = null;
      this.options.onHttpError?.(response.status, response);
      this.finish('failed');
      return false;
    }
    if (verdict === 'retry' || response.body === null) {
      discard(response);
      return true;
    }
    await this.consume(response.body, signal);
    return !this.ended;
  }

  private async consume(body: Body, signal: AbortSignal): Promise<void> {
    const reader = body.getReader();
    // fetchImpl 不一定把中止传到响应体上，这里自己取消，空闲超时才可靠
    const cancel = (): void => {
      reader.cancel().catch(ignore);
    };
    signal.addEventListener('abort', cancel);
    const parser = createSseParser(
      {
        onEvent: (event) => this.dispatch(event),
        onReconnectTime: (ms) => {
          this.retryBaseMs = ms;
        },
      },
      this.lastEventId,
    );
    try {
      for (;;) {
        const chunk = await readChunk(reader);
        if (chunk === null || this.ended) return;
        this.alive();
        parser.push(chunk);
        this.lastEventId = parser.lastEventId;
        if (this.ended) return;
      }
    } finally {
      signal.removeEventListener('abort', cancel);
    }
  }

  /** 收到字节：空闲计时重来；连接是通的，连续重连的次数清零（暂停时只有心跳，也不会把次数耗完） */
  private alive(): void {
    this.failures = 0;
    this.armIdle();
  }

  private armIdle(): void {
    clearTimeout(this.idleTimer);
    const { attempt } = this;
    const timeout = this.options.idleTimeoutMs ?? DEFAULT_IDLE_TIMEOUT_MS;
    this.idleTimer = setTimeout(() => attempt?.abort(), timeout);
  }

  private dispatch(event: SseEvent): void {
    if (this.ended) return;
    this.options.onEvent(event);
    if (this.options.isTerminal(event.type)) this.finish('terminal');
  }

  private async backoff(): Promise<void> {
    this.failures += 1;
    if (this.failures > RETRY_LIMIT) {
      this.finish('failed');
      return;
    }
    const delay = retryDelay(this.failures, this.retryBaseMs);
    this.options.onRetry?.(this.failures, delay);
    if (this.ended) return;
    await new Promise<void>((resolve) => {
      this.wake = resolve;
      this.retryTimer = setTimeout(resolve, delay);
    });
  }
}

function classify(response: Response): Verdict {
  const { status } = response;
  if (status === HTTP_NO_CONTENT) return 'fatal';
  if (status >= HTTP_CLIENT_ERROR && status < HTTP_SERVER_ERROR) return 'fatal';
  if (!response.ok) return 'retry';
  // 200 但不是事件流（比如被网关换成了 HTML 页面）：重连也一样，不如直接报错
  return isEventStream(response.headers.get('content-type')) ? 'stream' : 'fatal';
}

function isEventStream(contentType: string | null): boolean {
  const essence = (contentType ?? '').split(';')[0] ?? '';
  return essence.trim().toLowerCase() === EVENT_STREAM_TYPE;
}

/** 第 n 次重连：基数翻倍 n-1 次，封顶 30 秒，再随机减去至多两成 */
function retryDelay(attempt: number, baseMs: number): number {
  const capped = Math.min(RETRY_MAX_MS, baseMs * 2 ** (attempt - 1));
  return Math.round(capped * (1 - RETRY_JITTER * Math.random()));
}

/** 读一块；流结束、网络错误、被中止都是 null */
async function readChunk(
  reader: ReadableStreamDefaultReader<Uint8Array>,
): Promise<Uint8Array | null> {
  try {
    const { done, value } = await reader.read();
    return done ? null : value;
  } catch {
    return null;
  }
}

function discard(response: Response): void {
  response.body?.cancel().catch(ignore);
}

export function openEventStream(options: EventStreamOptions): EventStream {
  const session = new Session(options);
  session.start();
  return { close: session.close, done: session.done };
}
