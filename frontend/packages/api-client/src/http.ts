/**
 * 统一 HTTP 请求封装（对齐 docs/architecture.md 附录 B）：
 * - 错误统一解析为 RFC 9457 (application/problem+json) 的 ProblemDetailError
 * - 内置支持 Idempotency-Key、If-Match (ETag 并发控制) 与 Cookie 会话透传
 * - 所有请求都带 X-Requested-With: fetch（后端 CSRF 校验要求该头非空）
 * - 401 / 403 先交给 onUnauthorized / onForbidden，再照常抛出 ProblemDetailError
 */

import { buildQuery, type QueryParams } from './query';

export interface ProblemDetail {
  type: string;
  title: string;
  status: number;
  detail?: string;
  instance?: string;
  code?: string;
  /** 后端链路请求 ID，排障时提供给管理员 */
  request_id?: string;
}

export class ProblemDetailError extends Error {
  readonly problem: ProblemDetail;

  constructor(problem: ProblemDetail) {
    super(problem.detail ? `${problem.title}: ${problem.detail}` : problem.title);
    this.name = 'ProblemDetailError';
    this.problem = problem;
  }
}

export interface ApiRequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  body?: unknown;
  /** 查询参数，undefined / null / 空串会被跳过 */
  query?: QueryParams;
  headers?: Record<string, string>;
  idempotencyKey?: string;
  ifMatch?: string;
  signal?: AbortSignal;
}

export interface ApiClientConfig {
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  /** 收到 401 时调用，之后照常抛出 ProblemDetailError */
  onUnauthorized?(problem: ProblemDetail): void;
  /** 收到 403 时调用，之后照常抛出 ProblemDetailError */
  onForbidden?(problem: ProblemDetail): void;
}

const HTTP_UNAUTHORIZED = 401;
const HTTP_FORBIDDEN = 403;
const REQUESTED_WITH = 'fetch';

/** 后端可能把可选字段序列化为 null，统一收敛成 undefined */
function optionalString(value: unknown): string | undefined {
  return typeof value === 'string' ? value : undefined;
}

function notifyStatus(config: ApiClientConfig, status: number, problem: ProblemDetail): void {
  if (status === HTTP_UNAUTHORIZED) {
    config.onUnauthorized?.(problem);
  } else if (status === HTTP_FORBIDDEN) {
    config.onForbidden?.(problem);
  }
}

export function createApiClient(config: ApiClientConfig = {}) {
  const baseUrl = (config.baseUrl ?? '').replace(/\/$/, '');
  const fetchFn = config.fetchImpl ?? globalThis.fetch.bind(globalThis);

  async function request<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
    const headers: Record<string, string> = {
      Accept: 'application/json, application/problem+json',
      ...options.headers,
      // 放在自定义头之后，调用方无法覆盖成空值
      'X-Requested-With': REQUESTED_WITH,
    };

    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
    }
    if (options.idempotencyKey) {
      headers['Idempotency-Key'] = options.idempotencyKey;
    }
    if (options.ifMatch) {
      headers['If-Match'] = options.ifMatch;
    }

    const query = options.query ? buildQuery(options.query) : '';
    const response = await fetchFn(`${baseUrl}${path}${query}`, {
      method: options.method ?? 'GET',
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      credentials: 'include',
      signal: options.signal,
    });

    if (!response.ok) {
      let problem: ProblemDetail = {
        type: 'about:blank',
        title: response.statusText || '请求失败',
        status: response.status,
      };
      const contentType = response.headers.get('content-type') ?? '';
      if (contentType.includes('json')) {
        try {
          const parsed = (await response.json()) as Partial<Record<keyof ProblemDetail, unknown>>;
          problem = {
            type: optionalString(parsed.type) ?? 'about:blank',
            title: optionalString(parsed.title) ?? problem.title,
            status: typeof parsed.status === 'number' ? parsed.status : response.status,
            detail: optionalString(parsed.detail),
            instance: optionalString(parsed.instance),
            code: optionalString(parsed.code),
            request_id: optionalString(parsed.request_id),
          };
        } catch {
          // 响应体非合法 JSON 时保留默认状态信息
        }
      }
      notifyStatus(config, response.status, problem);
      throw new ProblemDetailError(problem);
    }

    if (response.status === 204) {
      return undefined as T;
    }

    // 异步受理的接口（如删除返回 202）可能没有响应体
    const text = await response.text();
    return (text ? JSON.parse(text) : undefined) as T;
  }

  return { request };
}

export type ApiClient = ReturnType<typeof createApiClient>;
