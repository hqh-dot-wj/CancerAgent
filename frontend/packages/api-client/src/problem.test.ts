import { describe, expect, it, vi } from 'vitest';
import { type ProblemDetail, ProblemDetailError } from './http';
import { describeProblem, notifyProblem, problemCode, readProblem } from './problem';

function json(status: number, body: unknown, type = 'application/problem+json'): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': type } });
}

/** 只认识 messages 里的键，t 把命名参数拼进去，方便断言 */
function translator(messages: Record<string, string>) {
  return {
    te: (key: string) => key in messages,
    t: (key: string, named: Record<string, unknown>) =>
      (messages[key] ?? key).replace(/\{(\w+)\}/g, (_, name: string) => String(named[name])),
  };
}

const zh = translator({
  'errors.unknown': '请求失败',
  'errors.network': '网络连接失败',
  'errors.withRequestId': '{message}（请求编号 {id}）',
  'errors.INVALID_CREDENTIALS': '账号或密码错误',
});

const en = translator({
  'errors.unknown': 'Request failed',
  'errors.withRequestId': '{message} (request ID {id})',
});

function failure(problem: Partial<ProblemDetail>): ProblemDetailError {
  return new ProblemDetailError({ type: 'about:blank', title: '', status: 400, ...problem });
}

describe('readProblem', () => {
  it('reads problem+json fields and turns null into undefined', async () => {
    const problem = await readProblem(
      json(409, { title: '冲突', status: 409, detail: null, code: 'X', request_id: 'req-1' }),
    );
    expect(problem).toEqual({
      type: 'about:blank',
      title: '冲突',
      status: 409,
      detail: undefined,
      instance: undefined,
      code: 'X',
      request_id: 'req-1',
    });
  });

  it('falls back to the status for non-JSON or broken bodies', async () => {
    const text = new Response('oops', { status: 503, statusText: 'Service Unavailable' });
    const broken = new Response('{', {
      status: 500,
      headers: { 'content-type': 'application/json' },
    });
    await expect(readProblem(text)).resolves.toEqual({
      type: 'about:blank',
      title: 'Service Unavailable',
      status: 503,
    });
    await expect(readProblem(broken)).resolves.toMatchObject({ title: '请求失败', status: 500 });
  });
});

describe('notifyProblem', () => {
  it('only calls the hook matching the HTTP status', () => {
    const config = { onUnauthorized: vi.fn(), onForbidden: vi.fn() };
    const problem: ProblemDetail = { type: 'about:blank', title: 't', status: 400 };
    notifyProblem(config, 401, problem);
    notifyProblem(config, 403, problem);
    notifyProblem(config, 404, problem);
    expect(config.onUnauthorized).toHaveBeenCalledTimes(1);
    expect(config.onForbidden).toHaveBeenCalledTimes(1);
  });
});

describe('describeProblem', () => {
  it('prefers the errors.<CODE> message, then detail, then title', () => {
    expect(describeProblem(failure({ code: 'INVALID_CREDENTIALS', title: 'x' }), zh)).toBe(
      '账号或密码错误',
    );
    expect(describeProblem(failure({ code: 'POLICY', title: '不符合', detail: '太短' }), zh)).toBe(
      '太短',
    );
    expect(describeProblem(failure({ code: 'PERMISSION_DENIED', title: '不能修改' }), zh)).toBe(
      '不能修改',
    );
    expect(describeProblem(failure({}), zh)).toBe('请求失败');
  });

  it('adds the request id to server errors only', () => {
    const upstream = failure({
      status: 502,
      code: 'UPSTREAM',
      title: '上游出错',
      request_id: 'r9',
    });
    expect(describeProblem(upstream, zh)).toBe('上游出错（请求编号 r9）');
    const conflict = failure({ status: 409, code: 'CONFLICT', title: '冲突', request_id: 'r9' });
    expect(describeProblem(conflict, zh)).toBe('冲突');
  });

  it('uses errors.unknown for responses that did not come from the backend', async () => {
    const gateway = new Response('<html>Bad Gateway</html>', {
      status: 502,
      statusText: 'Bad Gateway',
      headers: { 'content-type': 'text/html' },
    });
    const broken = new Response('{', {
      status: 500,
      headers: { 'content-type': 'application/json' },
    });
    const noCode = json(503, {
      title: 'Service Unavailable',
      status: 503,
      detail: 'upstream down',
    });
    for (const response of [gateway, broken, noCode]) {
      const error = new ProblemDetailError(await readProblem(response));
      expect(describeProblem(error, en)).toBe('Request failed');
      expect(describeProblem(error, zh)).toBe('请求失败');
    }
    const traced = failure({ status: 504, title: 'Gateway Timeout', request_id: 'r1' });
    expect(describeProblem(traced, en)).toBe('Request failed (request ID r1)');
  });

  it('reports network failures and unknown errors', () => {
    expect(describeProblem(new TypeError('Failed to fetch'), zh)).toBe('网络连接失败');
    expect(describeProblem('weird', zh)).toBe('请求失败');
  });
});

describe('problemCode', () => {
  it('reads the code of API errors only', () => {
    expect(problemCode(failure({ code: 'USERNAME_TAKEN' }))).toBe('USERNAME_TAKEN');
    expect(problemCode(failure({}))).toBeUndefined();
    expect(problemCode(new Error('USERNAME_TAKEN'))).toBeUndefined();
    expect(problemCode({ problem: { code: 'USERNAME_TAKEN' } })).toBeUndefined();
    expect(problemCode(undefined)).toBeUndefined();
  });
});
