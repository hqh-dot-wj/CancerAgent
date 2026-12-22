import type { NodeConfigOf } from '../../dsl/types';

/**
 * HTTP 请求节点（agent-v1.md 第 3.3 节，后端 app/agent/dsl/nodes/http_request.py）的取值范围：
 * 查询参数、请求头、表单项各最多 20 行，名字最长 128；超时 1000–60000 毫秒，默认 10000。
 * 纯常量，不依赖 Vue。
 */

export type HttpRequestConfig = NodeConfigOf<'http_request'>;
export type HttpMethod = HttpRequestConfig['method'];
export type HttpBody = NonNullable<HttpRequestConfig['body']>;
export type HttpBodyKind = HttpBody['kind'];
export type HttpPair = NonNullable<HttpRequestConfig['query']>[number];
export type HttpAuth = NonNullable<HttpRequestConfig['auth']>;

export const HTTP_METHODS: readonly HttpMethod[] = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'];
export const HTTP_BODY_KINDS: readonly HttpBodyKind[] = ['none', 'json', 'form', 'text'];

/** 同后端 HTTP_PAIRS_MAX、HTTP_PAIR_NAME_MAX_LENGTH */
export const HTTP_PAIRS_MAX = 20;
export const HTTP_PAIR_NAME_MAX_LENGTH = 128;
/** 同后端 HTTP_TIMEOUT_DEFAULT_MS、HTTP_TIMEOUT_MIN_MS、HTTP_TIMEOUT_MAX_MS */
export const HTTP_TIMEOUT_DEFAULT_MS = 10000;
export const HTTP_TIMEOUT_MIN_MS = 1000;
export const HTTP_TIMEOUT_MAX_MS = 60000;
export const HTTP_TIMEOUT_STEP_MS = 1000;

/** 认证选「无」时的值；凭据 id 都不是空串 */
export const NO_CREDENTIAL = '';

export function credentialIdOf(auth: HttpAuth | null | undefined): string {
  return auth?.kind === 'credential' ? auth.credential_id : NO_CREDENTIAL;
}

/** 认证下拉选中的值 → 配置里的 auth（按 kind 区分的联合，整个替换） */
export function authOf(credentialId: string): HttpAuth {
  return credentialId === NO_CREDENTIAL
    ? { kind: 'none' }
    : { kind: 'credential', credential_id: credentialId };
}
