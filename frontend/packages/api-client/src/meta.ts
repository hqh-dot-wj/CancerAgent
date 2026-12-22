/**
 * 要读响应头、要保留 problem 扩展成员的请求（docs/design/admin-agent-v1.md 第 0 节）。
 *
 * http.ts 的 request() 只返回响应体，解析错误时只留标准成员（GRAPH_INVALID 的 issues 会丢）；
 * 它的复杂度登记在 eslint-suppressions.json，不能改，所以另写一份：
 * - requestWithMeta() 返回响应体和响应头 ETag；请求头、查询参数、Cookie 的处理与 request() 相同；
 * - 失败时抛 ProblemExtensionsError（ProblemDetailError 的子类）：标准成员的解析与 request() 一致，
 *   其余成员放进 extensions；401 / 403 照样先交给 onUnauthorized / onForbidden；
 * - problemIssues(error) 取出 issues（只有 400 GRAPH_INVALID 带）。
 */

import type { components } from './generated/schema';
import {
  type ApiClientConfig,
  type ApiRequestOptions,
  type ProblemDetail,
  ProblemDetailError,
} from './http';
import { notifyProblem, readProblem } from './problem';
import { buildQuery } from './query';

type Issue = components['schemas']['Issue'];

// 与 http.ts 的 REQUESTED_WITH 相同（后端 CSRF 校验要求该头非空）；那边暂不能改动，先各写一份
const REQUESTED_WITH = 'fetch';
const ACCEPT = 'application/json, application/problem+json';
/** RFC 9457 的标准成员，加上平台固定带的 code、request_id；其余都算扩展成员 */
const STANDARD_MEMBERS: ReadonlySet<string> = new Set([
  'type',
  'title',
  'status',
  'detail',
  'instance',
  'code',
  'request_id',
]);

export interface MetaResponse<T> {
  /** 响应体；没有响应体（204、空的 202）时为 undefined */
  data: T;
  /** 响应头 ETag 的原值（含引号、W/ 前缀），写回时原样放进 If-Match；响应没带时为 undefined */
  etag: string | undefined;
}

/** problem+json 里标准成员以外的字段（RFC 9457 的扩展成员），如 GRAPH_INVALID 的 issues */
export type ProblemExtensions = Readonly<Record<string, unknown>>;

/** requestWithMeta() 失败时抛出：problem 同 ProblemDetailError，另带 extensions */
export class ProblemExtensionsError extends ProblemDetailError {
  readonly extensions: ProblemExtensions;

  constructor(problem: ProblemDetail, extensions: ProblemExtensions = {}) {
    super(problem);
    this.name = 'ProblemExtensionsError';
    this.extensions = extensions;
  }
}

type StatusHooks = Pick<ApiClientConfig, 'onUnauthorized' | 'onForbidden'>;

function buildHeaders(options: ApiRequestOptions): Record<string, string> {
  const headers: Record<string, string> = {
    Accept: ACCEPT,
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
  return headers;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** 扩展成员：响应体不是 JSON 对象（网关的 HTML 页、解析失败）时为空 */
async function readExtensions(response: Response): Promise<ProblemExtensions> {
  const contentType = response.headers.get('content-type') ?? '';
  if (!contentType.includes('json')) {
    return {};
  }
  try {
    const body: unknown = await response.json();
    if (!isRecord(body)) {
      return {};
    }
    return Object.fromEntries(Object.entries(body).filter(([key]) => !STANDARD_MEMBERS.has(key)));
  } catch {
    return {};
  }
}

/** 失败响应 → 解析标准成员与扩展成员、回调 401 / 403，返回要抛出的错误 */
async function failure(response: Response, hooks: StatusHooks): Promise<ProblemExtensionsError> {
  const [problem, extensions] = await Promise.all([
    readProblem(response.clone()),
    readExtensions(response),
  ]);
  notifyProblem(hooks, response.status, problem);
  return new ProblemExtensionsError(problem, extensions);
}

async function readBody<T>(response: Response): Promise<T> {
  const text = await response.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

/** 配置与 createApiClient 相同，两者可以共用一个 config 对象 */
export function createMetaClient(config: ApiClientConfig = {}) {
  const baseUrl = (config.baseUrl ?? '').replace(/\/$/, '');
  const fetchFn = config.fetchImpl ?? globalThis.fetch.bind(globalThis);

  /**
   * 同 request()，另返回响应头 ETag。
   * @example const { data: draft, etag } = await requestWithMeta<DraftOut>(path);
   */
  async function requestWithMeta<T>(
    path: string,
    options: ApiRequestOptions = {},
  ): Promise<MetaResponse<T>> {
    const query = options.query ? buildQuery(options.query) : '';
    const response = await fetchFn(`${baseUrl}${path}${query}`, {
      method: options.method ?? 'GET',
      headers: buildHeaders(options),
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      credentials: 'include',
      signal: options.signal,
    });
    if (!response.ok) {
      throw await failure(response, config);
    }
    const data = await readBody<T>(response);
    return { data, etag: response.headers.get('etag') ?? undefined };
  }

  return { requestWithMeta };
}

export type MetaClient = ReturnType<typeof createMetaClient>;

/** 接口错误的扩展成员；不是 requestWithMeta() 抛的错误（request() 的、网络错误）时为空 */
export function problemExtensions(error: unknown): ProblemExtensions {
  return error instanceof ProblemExtensionsError ? error.extensions : {};
}

/**
 * 400 GRAPH_INVALID 带的问题列表；issues 缺省、为 null，或不是 requestWithMeta() 抛的错误时为空数组。
 * @example if (problemCode(error) === 'GRAPH_INVALID') { issues.value = problemIssues(error); }
 */
export function problemIssues(error: unknown): Issue[] {
  const { issues } = problemExtensions(error);
  return Array.isArray(issues) ? (issues as Issue[]) : [];
}
