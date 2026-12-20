/**
 * 错误响应（RFC 9457 problem+json）的解析与展示，供 request() 以外的请求方式复用（如下载）。
 *
 * http.ts 的 request() 里还有一份同样的解析与回调逻辑：那里的复杂度与字面量 204 登记在
 * eslint-suppressions.json，改动会让登记失配，所以暂时保留，清理登记后再合并到这里。
 */

import { type ApiClientConfig, type ProblemDetail, ProblemDetailError } from './http';

const HTTP_UNAUTHORIZED = 401;
const HTTP_FORBIDDEN = 403;
const HTTP_SERVER_ERROR = 500;
const DEFAULT_TITLE = '请求失败';

/** 后端可能把可选字段序列化为 null，统一收敛成 undefined */
function optionalString(value: unknown): string | undefined {
  return typeof value === 'string' ? value : undefined;
}

function fromBody(body: Partial<Record<keyof ProblemDetail, unknown>>, fallback: ProblemDetail) {
  return {
    type: optionalString(body.type) ?? fallback.type,
    title: optionalString(body.title) ?? fallback.title,
    status: typeof body.status === 'number' ? body.status : fallback.status,
    detail: optionalString(body.detail),
    instance: optionalString(body.instance),
    code: optionalString(body.code),
    request_id: optionalString(body.request_id),
  } satisfies ProblemDetail;
}

/**
 * 把失败的响应解析成 ProblemDetail：JSON 响应体取其中的字段，
 * 不是 JSON 或解析失败时用状态码和状态文字兜底。
 */
export async function readProblem(response: Response): Promise<ProblemDetail> {
  const fallback: ProblemDetail = {
    type: 'about:blank',
    title: response.statusText || DEFAULT_TITLE,
    status: response.status,
  };
  const contentType = response.headers.get('content-type') ?? '';
  if (!contentType.includes('json')) {
    return fallback;
  }
  try {
    return fromBody(
      (await response.json()) as Partial<Record<keyof ProblemDetail, unknown>>,
      fallback,
    );
  } catch {
    // 响应体不是合法 JSON 时保留默认状态信息
    return fallback;
  }
}

/** 401 / 403 先交给 onUnauthorized / onForbidden（按 HTTP 状态码，不看响应体里的 status） */
export function notifyProblem(
  config: Pick<ApiClientConfig, 'onUnauthorized' | 'onForbidden'>,
  status: number,
  problem: ProblemDetail,
): void {
  if (status === HTTP_UNAUTHORIZED) {
    config.onUnauthorized?.(problem);
  } else if (status === HTTP_FORBIDDEN) {
    config.onForbidden?.(problem);
  }
}

/** 失败响应 → 解析、回调，返回要抛出的 ProblemDetailError */
export async function problemError(
  response: Response,
  config: Pick<ApiClientConfig, 'onUnauthorized' | 'onForbidden'>,
): Promise<ProblemDetailError> {
  const problem = await readProblem(response);
  notifyProblem(config, response.status, problem);
  return new ProblemDetailError(problem);
}

/**
 * 接口错误的错误码（problem.code，如 GROUP_NAME_TAKEN）；不是接口错误或没有错误码时为 undefined。
 * @example if (problemCode(error) === 'USERNAME_TAKEN') { … }
 */
export function problemCode(error: unknown): string | undefined {
  return error instanceof ProblemDetailError ? error.problem.code : undefined;
}

/** 应用 i18n 里取文案要用到的两个函数（vue-i18n 的 i18n.global 满足它） */
export interface ProblemTranslator {
  t(key: string, named: Record<string, unknown>): string;
  te(key: string): boolean;
}

/**
 * 后端的错误响应都带 code。没有 code 的不是后端给的（如网关 502 的 HTML 页），
 * title 只是状态文字或写死的兜底标题，不拿来显示，用当前语言的 errors.unknown。
 */
function problemText(problem: ProblemDetail, i18n: ProblemTranslator): string {
  const { code, detail, title } = problem;
  const unknown = () => i18n.t('errors.unknown', {});
  if (!code) {
    return unknown();
  }
  const key = `errors.${code}`;
  return i18n.te(key) ? i18n.t(key, {}) : detail || title || unknown();
}

/**
 * 把接口错误转成一句可展示的话（各应用的 locales 约定以下键）：
 * 有 errors.<CODE> 时用它；否则用后端的 detail / title，再不行用 errors.unknown；
 * 没有 code 的响应（不是后端给的）一律用 errors.unknown；
 * 5xx 带请求编号时用 errors.withRequestId 拼上，便于排障；fetch 本身失败（TypeError）用 errors.network。
 */
export function describeProblem(error: unknown, i18n: ProblemTranslator): string {
  if (!(error instanceof ProblemDetailError)) {
    return i18n.t(error instanceof TypeError ? 'errors.network' : 'errors.unknown', {});
  }
  const message = problemText(error.problem, i18n);
  const { status, request_id: requestId } = error.problem;
  if (status >= HTTP_SERVER_ERROR && requestId) {
    return i18n.t('errors.withRequestId', { message, id: requestId });
  }
  return message;
}
