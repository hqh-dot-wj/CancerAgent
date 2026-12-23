/**
 * 仓库接口的请求封装（docs/design/store-v1.md 4.2、4.9）：带上 Cookie 和 X-Store-Client（改状态的请求
 * 没有这个头会被拒），失败时把 problem+json 转成 StoreApiError。
 */

const BASE_URL = (import.meta.env.VITE_API_BASE_URL || '/store/api/v1').replace(/\/$/, '');
const CLIENT_NAME = 'store-web';
const HTTP_UNAUTHORIZED = 401;
const HTTP_FORBIDDEN = 403;
const DOT_SEGMENTS: ReadonlySet<string> = new Set(['.', '..']);

/** 包的一处问题（docs/api/agentpkg/README.md），上传被拒绝时逐条列出 */
export interface PackageIssue {
  code: string;
  path: string;
  message: string;
}

interface Problem {
  title: string;
  code?: string;
  detail?: string;
  requestId?: string;
  issues: PackageIssue[];
}

export class StoreApiError extends Error {
  readonly status: number;
  /** 错误码，如 VERSION_EXISTS；不是后端给的响应（如网关的 502）没有 */
  readonly code: string | undefined;
  readonly title: string;
  readonly detail: string | undefined;
  readonly requestId: string | undefined;
  readonly issues: readonly PackageIssue[];

  constructor(status: number, problem: Problem) {
    super(problem.detail || problem.title);
    this.name = 'StoreApiError';
    this.status = status;
    this.code = problem.code;
    this.title = problem.title;
    this.detail = problem.detail;
    this.requestId = problem.requestId;
    this.issues = problem.issues;
  }
}

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE';
  /** 普通对象按 JSON 发，FormData 原样发 */
  body?: object;
  /** 查询参数，undefined、null、空串不发 */
  query?: Readonly<Record<string, string | number | null | undefined>>;
}

/** 401、403 的处理由 router/guard.ts 绑定，这里不依赖 store 和 router */
export interface StatusHandlers {
  onUnauthorized(error: StoreApiError): void;
  onForbidden(error: StoreApiError): void;
}

let handlers: StatusHandlers | undefined;

export function bindStatusHandlers(next: StatusHandlers | undefined): void {
  handlers = next;
}

/**
 * 接口路径的模板：每个参数都做 URL 编码。单独的 . 和 .. 编码以后仍会被当成上一级目录，直接拒绝。
 * @example apiPath`/packages/${namespace}/${name}`
 */
export function apiPath(strings: TemplateStringsArray, ...values: string[]): string {
  const encoded = values.map((value) => {
    if (DOT_SEGMENTS.has(value)) {
      throw new RangeError('路径参数不合法');
    }
    return encodeURIComponent(value);
  });
  return String.raw({ raw: strings }, ...encoded);
}

function queryString(query: RequestOptions['query']): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== undefined && value !== null && value !== '') {
      search.append(key, String(value));
    }
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

function optionalText(value: unknown): string | undefined {
  return typeof value === 'string' && value !== '' ? value : undefined;
}

function issuesOf(value: unknown): PackageIssue[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.map((item: Partial<Record<keyof PackageIssue, unknown>> | null) => ({
    code: optionalText(item?.code) ?? '',
    path: optionalText(item?.path) ?? '',
    message: optionalText(item?.message) ?? '',
  }));
}

async function readProblem(response: Response): Promise<Problem> {
  const fallback: Problem = { title: response.statusText, issues: [] };
  if (!(response.headers.get('content-type') ?? '').includes('json')) {
    return fallback;
  }
  try {
    const body = (await response.json()) as Record<string, unknown>;
    return {
      title: optionalText(body.title) ?? fallback.title,
      code: optionalText(body.code),
      detail: optionalText(body.detail),
      requestId: optionalText(body.request_id),
      issues: issuesOf(body.issues),
    };
  } catch {
    // 声明是 JSON 却解析不了：按没有说明处理
    return fallback;
  }
}

async function toError(response: Response): Promise<StoreApiError> {
  const error = new StoreApiError(response.status, await readProblem(response));
  if (error.status === HTTP_UNAUTHORIZED) {
    handlers?.onUnauthorized(error);
  } else if (error.status === HTTP_FORBIDDEN) {
    handlers?.onForbidden(error);
  }
  return error;
}

function encodeBody(body: object | undefined, headers: Record<string, string>): BodyInit | null {
  if (body === undefined) {
    return null;
  }
  if (body instanceof FormData) {
    // 边界由浏览器写进 Content-Type，不能自己设
    return body;
  }
  headers['Content-Type'] = 'application/json';
  return JSON.stringify(body);
}

/** 发一个请求，返回响应体；没有响应体（204）时是 undefined */
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = {
    Accept: 'application/json, application/problem+json',
    'X-Store-Client': CLIENT_NAME,
  };
  const body = encodeBody(options.body, headers);
  const response = await fetch(`${BASE_URL}${path}${queryString(options.query)}`, {
    method: options.method ?? 'GET',
    headers,
    body,
    credentials: 'include',
  });
  if (!response.ok) {
    throw await toError(response);
  }
  const text = await response.text();
  return (text ? JSON.parse(text) : undefined) as T;
}
