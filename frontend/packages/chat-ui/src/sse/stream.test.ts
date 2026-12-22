import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { openEventStream, type EventStreamOptions, type SseEvent } from './stream';

const URL_BASE = '/api/admin/v1/runs/r1/events';
const encoder = new TextEncoder();

/** 服务端对一次请求的回应：默认是一条开着的事件流；status 或 body 有值时是普通响应 */
interface Reply {
  readonly status?: number;
  readonly headers?: Record<string, string>;
  readonly body?: string;
  /** 像有的 fetchImpl 那样不理中止：不传到响应体上 */
  readonly ignoreAbort?: boolean;
  /** 过这么久（假时钟）才回应 */
  readonly delayMs?: number;
}
type Plan = Reply | 'offline' | 'hang';

/** 一条事件流连接：测试里扮演服务端往里写 */
interface Connection {
  readonly aborted: boolean;
  readonly canceled: boolean;
  send(text: string): void;
  end(): void;
  fail(): void;
}

/** 客户端已经断开时写不进去：和真的服务端一样，不报错 */
function safely(action: () => void): void {
  try {
    action();
  } catch {
    // 流已经关了
  }
}

function streaming(
  init: RequestInit,
  reply: Reply,
): { connection: Connection; response: Response } {
  let controller: ReadableStreamDefaultController<Uint8Array> | undefined;
  let canceled = false;
  const body = new ReadableStream<Uint8Array>({
    start: (opened) => {
      controller = opened;
    },
    cancel: () => {
      canceled = true;
    },
  });
  const { signal } = init;
  if (!reply.ignoreAbort) {
    signal?.addEventListener('abort', () =>
      controller?.error(new DOMException('aborted', 'AbortError')),
    );
  }
  const connection: Connection = {
    get aborted() {
      return signal?.aborted ?? false;
    },
    get canceled() {
      return canceled;
    },
    send: (text) => safely(() => controller?.enqueue(encoder.encode(text))),
    end: () => safely(() => controller?.close()),
    fail: () => controller?.error(new TypeError('network error')),
  };
  const headers = { 'content-type': 'text/event-stream; charset=utf-8' };
  return { connection, response: new Response(body, { status: 200, headers }) };
}

/** 按顺序回应各次请求，用完以后都是开着的事件流 */
function fakeServer(...plans: Plan[]) {
  const connections: Connection[] = [];
  const fetchImpl = vi.fn<typeof fetch>(async (_input, init = {}) => {
    const plan = plans.shift() ?? {};
    if (plan === 'offline') throw new TypeError('Failed to fetch');
    if (plan === 'hang') {
      return new Promise<Response>((_resolve, reject) => {
        init.signal?.addEventListener('abort', () =>
          reject(new DOMException('aborted', 'AbortError')),
        );
      });
    }
    if (plan.status !== undefined || plan.body !== undefined) {
      return new Response(plan.body ?? null, { status: plan.status ?? 200, headers: plan.headers });
    }
    if (plan.delayMs !== undefined)
      await new Promise((resolve) => setTimeout(resolve, plan.delayMs));
    const { connection, response } = streaming(init, plan);
    connections.push(connection);
    return response;
  });
  return { fetchImpl, connections };
}

type Server = ReturnType<typeof fakeServer>;

function open(server: Server, overrides: Partial<EventStreamOptions> = {}) {
  const events: SseEvent[] = [];
  const retries: [number, number][] = [];
  const stream = openEventStream({
    url: URL_BASE,
    fetchImpl: server.fetchImpl,
    headers: { 'X-Requested-With': 'fetch' },
    onEvent: (event) => events.push(event),
    isTerminal: (type) => type === 'run.end' || type === 'run.error',
    onRetry: (attempt, delayMs) => retries.push([attempt, delayMs]),
    ...overrides,
  });
  return { stream, events, retries };
}

/** 推进假时钟，再让排着的微任务都跑完 */
async function tick(ms = 0): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms);
  await vi.advanceTimersByTimeAsync(0);
}

function request(server: Server, index: number) {
  const [url, init] = server.fetchImpl.mock.calls[index] ?? [];
  return { url, init, headers: new Headers(init?.headers) };
}

const DELTA = (id: string) => `id: ${id}\nevent: delta\ndata: {}\n\n`;

beforeEach(() => {
  vi.useFakeTimers();
  // 抖动固定为减去一成：第 n 次重连等 0.9 × 2^(n-1) 秒
  vi.spyOn(Math, 'random').mockReturnValue(0.5);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('openEventStream', () => {
  it('sends a GET for an event stream with credentials and the caller headers', async () => {
    const server = fakeServer();
    open(server);
    await tick();
    const { url, init, headers } = request(server, 0);
    expect(url).toBe(URL_BASE);
    expect(init).toMatchObject({ method: 'GET', credentials: 'include' });
    expect(headers.get('accept')).toBe('text/event-stream');
    expect(headers.get('x-requested-with')).toBe('fetch');
    expect(headers.has('last-event-id')).toBe(false);
  });

  it('starts after lastEventId with both the header and the query parameter', async () => {
    const server = fakeServer();
    open(server, { lastEventId: '7-1' });
    await tick();
    const { url, headers } = request(server, 0);
    expect(url).toBe(`${URL_BASE}?last_event_id=7-1`);
    expect(headers.get('last-event-id')).toBe('7-1');
  });

  it.each(['run.end', 'run.error'])('closes after %s and never reconnects', async (terminal) => {
    const server = fakeServer();
    const { stream, events } = open(server);
    await tick();
    const connection = server.connections[0];
    connection?.send(`${DELTA('1-0')}: ping\n\n`);
    // 终止事件之后同一块里的事件不再交出去
    connection?.send(`id: 2-0\nevent: ${terminal}\ndata: {}\n\n${DELTA('3-0')}`);
    await expect(stream.done).resolves.toBe('terminal');
    expect(events.map((event) => [event.id, event.type])).toEqual([
      ['1-0', 'delta'],
      ['2-0', terminal],
    ]);
    expect(connection?.aborted).toBe(true);
    await tick(120_000);
    expect(server.fetchImpl).toHaveBeenCalledTimes(1);
  });

  it('reconnects after a network error, carrying the last id in the header and the query', async () => {
    const server = fakeServer();
    const { events, retries } = open(server, { url: `${URL_BASE}?debug=1` });
    await tick();
    server.connections[0]?.send(DELTA('1-0') + DELTA('2-0'));
    await tick();
    server.connections[0]?.fail();
    await tick();
    expect(retries).toEqual([[1, 900]]);
    await tick(900);
    const { url, headers } = request(server, 1);
    expect(url).toBe(`${URL_BASE}?debug=1&last_event_id=2-0`);
    expect(headers.get('last-event-id')).toBe('2-0');
    server.connections[1]?.send(DELTA('3-0'));
    await tick();
    expect(events.map((event) => event.id)).toEqual(['1-0', '2-0', '3-0']);
  });

  it('reconnects when the server closes before a terminal event', async () => {
    const server = fakeServer();
    const { retries } = open(server);
    await tick();
    server.connections[0]?.send(DELTA('1-0'));
    server.connections[0]?.end();
    await tick();
    expect(retries).toEqual([[1, 900]]);
    await tick(900);
    expect(server.fetchImpl).toHaveBeenCalledTimes(2);
    expect(request(server, 1).headers.get('last-event-id')).toBe('1-0');
  });

  it('backs off from 1s, doubling up to 30s, and gives up after 10 retries in a row', async () => {
    const server = fakeServer(...Array.from({ length: 11 }, (): Plan => 'offline'));
    const { stream, retries } = open(server);
    await tick(5 * 60_000);
    expect(retries).toEqual(
      [900, 1800, 3600, 7200, 14_400, 27_000, 27_000, 27_000, 27_000, 27_000].map(
        (delay, index) => [index + 1, delay],
      ),
    );
    await expect(stream.done).resolves.toBe('failed');
    expect(server.fetchImpl).toHaveBeenCalledTimes(11);
  });

  it('takes at most a fifth off each delay as jitter', async () => {
    vi.mocked(Math.random).mockReturnValueOnce(0).mockReturnValueOnce(0.999);
    const server = fakeServer('offline', 'offline');
    const { retries } = open(server);
    await tick(1000);
    expect(retries).toEqual([
      [1, 1000],
      [2, 1600],
    ]);
  });

  it('starts the backoff over once any bytes arrive, a ping included', async () => {
    const server = fakeServer('offline', 'offline');
    const { retries } = open(server);
    await tick(900 + 1800);
    server.connections[0]?.send(': ping\n\n');
    server.connections[0]?.end();
    await tick();
    expect(retries.map(([attempt]) => attempt)).toEqual([1, 2, 1]);
  });

  it('takes the retry field as the first delay', async () => {
    const server = fakeServer();
    const { retries } = open(server);
    await tick();
    server.connections[0]?.send('retry: 5000\n\n');
    server.connections[0]?.end();
    await tick();
    expect(retries).toEqual([[1, 4500]]);
  });

  it('reconnects after 45s without a byte, while pings keep the connection', async () => {
    const server = fakeServer();
    const { retries } = open(server);
    await tick();
    for (let ping = 0; ping < 4; ping += 1) {
      await tick(15_000);
      server.connections[0]?.send(': ping\n\n');
    }
    await tick(44_999);
    expect(retries).toEqual([]);
    await tick(1);
    expect(server.connections[0]?.aborted).toBe(true);
    expect(retries).toEqual([[1, 900]]);
    await tick(900);
    expect(server.fetchImpl).toHaveBeenCalledTimes(2);
  });

  it('times out a request that gets no response, after idleTimeoutMs', async () => {
    const server = fakeServer('hang');
    const { retries } = open(server, { idleTimeoutMs: 5000 });
    await tick(4999);
    expect(retries).toEqual([]);
    await tick(1);
    expect(retries).toEqual([[1, 900]]);
  });

  it('drops a response that a fetchImpl ignoring the abort returns after the timeout', async () => {
    const server = fakeServer({ ignoreAbort: true, delayMs: 6000 });
    const { retries } = open(server, { idleTimeoutMs: 5000 });
    await tick(5000);
    expect(retries).toEqual([]);
    await tick(1000);
    expect(server.connections[0]?.canceled).toBe(true);
    expect(retries).toEqual([[1, 900]]);
  });

  it('cancels the body itself when fetchImpl does not pass the abort on', async () => {
    const server = fakeServer({ ignoreAbort: true });
    const { retries } = open(server, { idleTimeoutMs: 5000 });
    await tick(5000);
    expect(server.connections[0]?.canceled).toBe(true);
    expect(retries).toEqual([[1, 900]]);
  });

  it.each([204, 400, 401, 403, 404, 422, 429])('does not reconnect on %i', async (status) => {
    const body = status === 204 ? undefined : '{"code":"X"}';
    const server = fakeServer({ status, body });
    const onHttpError = vi.fn<NonNullable<EventStreamOptions['onHttpError']>>();
    const { stream, retries } = open(server, { onHttpError });
    await expect(stream.done).resolves.toBe('failed');
    expect(onHttpError).toHaveBeenCalledWith(status, expect.any(Response));
    await tick(120_000);
    expect(retries).toEqual([]);
    expect(server.fetchImpl).toHaveBeenCalledTimes(1);
  });

  it('leaves the error response readable for onHttpError', async () => {
    const server = fakeServer({ status: 401, body: '{"code":"UNAUTHENTICATED"}' });
    let response: Response | undefined;
    const { stream } = open(server, { onHttpError: (_status, failed) => (response = failed) });
    await stream.done;
    await expect(response?.json()).resolves.toEqual({ code: 'UNAUTHENTICATED' });
  });

  it('retries a 5xx response', async () => {
    const server = fakeServer({ status: 503, body: 'busy' });
    const onHttpError = vi.fn();
    const { retries } = open(server, { onHttpError });
    await tick();
    expect(retries).toEqual([[1, 900]]);
    await tick(900);
    expect(server.connections).toHaveLength(1);
    expect(onHttpError).not.toHaveBeenCalled();
  });

  it('fails at once on a 200 that is not an event stream', async () => {
    const server = fakeServer({
      status: 200,
      headers: { 'content-type': 'text/html' },
      body: '<p>',
    });
    const onHttpError = vi.fn();
    const { stream } = open(server, { onHttpError });
    await expect(stream.done).resolves.toBe('failed');
    expect(onHttpError).toHaveBeenCalledWith(200, expect.any(Response));
  });

  it('close() ends at once and nothing is delivered after it', async () => {
    const server = fakeServer({ ignoreAbort: true });
    const { stream, events } = open(server);
    await tick();
    stream.close();
    await expect(stream.done).resolves.toBe('closed');
    expect(server.connections[0]?.aborted).toBe(true);
    expect(server.connections[0]?.canceled).toBe(true);
    server.connections[0]?.send(DELTA('1-0'));
    await tick(120_000);
    expect(events).toEqual([]);
    expect(server.fetchImpl).toHaveBeenCalledTimes(1);
  });

  it('close() while waiting to reconnect stops the reconnect', async () => {
    const server = fakeServer('offline');
    const { stream, retries } = open(server);
    await tick();
    expect(retries).toHaveLength(1);
    stream.close();
    await expect(stream.done).resolves.toBe('closed');
    await tick(120_000);
    expect(server.fetchImpl).toHaveBeenCalledTimes(1);
  });

  it('stops delivering events once onEvent closes the stream', async () => {
    const server = fakeServer();
    const ids: string[] = [];
    const stream = openEventStream({
      url: URL_BASE,
      fetchImpl: server.fetchImpl,
      onEvent: (event) => {
        ids.push(event.id);
        stream.close();
      },
      isTerminal: () => false,
    });
    await tick();
    server.connections[0]?.send(DELTA('1-0') + DELTA('2-0'));
    await expect(stream.done).resolves.toBe('closed');
    expect(ids).toEqual(['1-0']);
  });

  it('ends like close() when the signal aborts, and never connects if it already has', async () => {
    const controller = new AbortController();
    const server = fakeServer();
    const { stream } = open(server, { signal: controller.signal });
    await tick();
    controller.abort();
    await expect(stream.done).resolves.toBe('closed');
    expect(server.connections[0]?.aborted).toBe(true);

    const idle = fakeServer();
    const early = open(idle, { signal: AbortSignal.abort() });
    await expect(early.stream.done).resolves.toBe('closed');
    expect(idle.fetchImpl).not.toHaveBeenCalled();
  });
});
