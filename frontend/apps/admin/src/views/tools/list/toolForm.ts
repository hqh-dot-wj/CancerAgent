import type {
  AuthKind,
  CredentialMode,
  OperationChoiceIn,
  OperationPreviewOut,
  ToolAuthIn,
  ToolAuthOut,
  ToolConnectionIn,
  ToolCreateIn,
} from '@/api/tools';
import { nameIssueText } from '@/components/iam/names';
import { i18n } from '@/plugins/i18n';
import { type HeaderRow, headersIssue } from '@/views/models/providers/headers';

/** 新建请求的 Idempotency-Key，和智能体的新建共用一个实现 */
export { newIdempotencyKey } from '@/views/agents/list/agentForm';

/**
 * 注册对话框和「更换连接」的表单（docs/design/toolhub-v1.md 3.2、3.3、9.2）：纯函数。
 * 地址、令牌、请求头的值只写不读：表单里是明文，提交后界面只显示后端给的脱敏提示。
 * 这里的检查只为把原因提前显示在字段下，后端照样校验（地址规则、请求头黑名单）。
 */

/** 长度、个数上限同后端 app/toolhub/tables.py、schemas/common.py */
export const TOOL_NAME_MAX_LENGTH = 50;
export const TOOL_DESCRIPTION_MAX_LENGTH = 500;
export const SERVER_URL_MAX_LENGTH = 2048;
export const SECRET_MAX_LENGTH = 4096;
export const AUTH_HEADERS_MAX = 5;
/** 认证请求头名的上限（共用的请求头编辑器按模型中心的 128 限长，这里另查） */
export const AUTH_HEADER_NAME_MAX_LENGTH = 64;
/** 列表搜索的关键词上限（后端 api/deps.py 的 QUERY_MAX_LENGTH） */
export const TOOL_SEARCH_MAX_LENGTH = 128;
/** 超时按秒填，后端存毫秒：1000–300000，默认 30000 */
export const TIMEOUT_SECONDS_MIN = 1;
export const TIMEOUT_SECONDS_MAX = 300;
export const TIMEOUT_SECONDS_DEFAULT = 30;
export const MS_PER_SECOND = 1000;

export const AUTH_KINDS: readonly AuthKind[] = ['none', 'bearer', 'headers'];
export const CREDENTIAL_MODES: readonly CredentialMode[] = ['shared', 'per_binding'];

/** MCP 认证请求头不能用的名字（3.2），同后端 MCP_FORBIDDEN_HEADERS */
const FORBIDDEN_HEADERS: ReadonlySet<string> = new Set([
  'host',
  'content-length',
  'transfer-encoding',
  'connection',
  'keep-alive',
  'upgrade',
  'te',
  'trailer',
  'mcp-protocol-version',
]);
const FORBIDDEN_HEADER_PREFIXES = ['proxy-', 'mcp-'];
const HTTP_PROTOCOLS: ReadonlySet<string> = new Set(['https:', 'http:']);

/** 地址和认证：注册、更换连接共用 */
export interface ConnectionForm {
  serverUrl: string;
  authKind: AuthKind;
  token: string;
  headers: HeaderRow[];
}

export interface RegisterForm extends ConnectionForm {
  name: string;
  description: string;
  credentialMode: CredentialMode;
  timeoutSeconds: number;
}

/** 字段下的错误；没有问题时为空串 */
export interface ConnectionErrors {
  serverUrl: string;
  token: string;
  headers: string;
}

export interface RegisterErrors extends ConnectionErrors {
  name: string;
  description: string;
}

export function emptyRegisterForm(): RegisterForm {
  return {
    name: '',
    description: '',
    serverUrl: '',
    authKind: 'none',
    token: '',
    headers: [],
    credentialMode: 'shared',
    timeoutSeconds: TIMEOUT_SECONDS_DEFAULT,
  };
}

export function noRegisterErrors(): RegisterErrors {
  return { name: '', description: '', serverUrl: '', token: '', headers: '' };
}

export function hasErrors(errors: object): boolean {
  return Object.values(errors).some((value) => value !== '');
}

function filled(row: HeaderRow): boolean {
  return row.name.trim() !== '' && row.value.trim() !== '';
}

function isHttpUrl(value: string): boolean {
  try {
    return HTTP_PROTOCOLS.has(new URL(value.trim()).protocol);
  } catch {
    return false;
  }
}

/** 认证方式选「无」时没有凭据，不能每个智能体自带 */
export function perBindingAllowed(kind: AuthKind): boolean {
  return kind !== 'none';
}

/** 「连接」按钮可点：填了名称、地址，所选认证方式的凭据填了 */
export function connectionReady(form: ConnectionForm): boolean {
  if (form.serverUrl.trim() === '') {
    return false;
  }
  if (form.authKind === 'bearer') {
    return form.token.trim() !== '';
  }
  return form.authKind === 'none' || form.headers.some(filled);
}

function forbiddenHeader(rows: readonly HeaderRow[]): string | undefined {
  return rows
    .map((row) => row.name.trim())
    .find((name) => {
      const lowered = name.toLowerCase();
      return (
        FORBIDDEN_HEADERS.has(lowered) ||
        FORBIDDEN_HEADER_PREFIXES.some((prefix) => lowered.startsWith(prefix))
      );
    });
}

/** 请求头：至少一个、不重名、不超过 5 个、名字不超过 64 个字符且不在黑名单里 */
export function authHeadersError(rows: readonly HeaderRow[]): string {
  const issue = headersIssue(rows, true);
  if (issue) {
    return i18n.global.t(`tools.form.headerIssues.${issue}`);
  }
  const named = rows.filter(filled);
  if (named.length > AUTH_HEADERS_MAX) {
    return i18n.global.t('tools.form.headerIssues.tooMany', { max: AUTH_HEADERS_MAX });
  }
  if (named.some((row) => row.name.trim().length > AUTH_HEADER_NAME_MAX_LENGTH)) {
    return i18n.global.t('tools.form.headerIssues.tooLong', { max: AUTH_HEADER_NAME_MAX_LENGTH });
  }
  const forbidden = forbiddenHeader(named);
  return forbidden ? i18n.global.t('tools.form.headerIssues.forbidden', { name: forbidden }) : '';
}

function urlError(value: string): string {
  return isHttpUrl(value) ? '' : i18n.global.t('tools.form.urlInvalid');
}

function authErrors(form: ConnectionForm): Pick<ConnectionErrors, 'token' | 'headers'> {
  const tokenMissing = form.authKind === 'bearer' && form.token.trim() === '';
  return {
    token: tokenMissing ? i18n.global.t('tools.form.tokenRequired') : '',
    headers: form.authKind === 'headers' ? authHeadersError(form.headers) : '',
  };
}

export function registerErrors(form: RegisterForm): RegisterErrors {
  return {
    name: nameIssueText(form.name),
    description: nameIssueText(form.description, { multiline: true }),
    serverUrl: urlError(form.serverUrl),
    ...authErrors(form),
  };
}

/** 提交用的认证；请求头只带名称和值都填了的行 */
export function authOf(form: ConnectionForm): ToolAuthIn {
  if (form.authKind === 'bearer') {
    return { kind: 'bearer', token: form.token.trim() };
  }
  if (form.authKind === 'headers') {
    const headers = form.headers
      .filter(filled)
      .map((row) => ({ name: row.name.trim(), value: row.value.trim() }));
    return { kind: 'headers', headers };
  }
  return { kind: 'none' };
}

/**
 * 连接测试的结果 → 每个操作的选择：默认都启用，副作用取后端按 annotations 给的初始值。
 * 重新连接时，定义没变的操作（名字和哈希都一样）保留管理员上次的选择。
 */
export function choicesOf(
  operations: readonly OperationPreviewOut[],
  previous: readonly OperationChoiceIn[] = [],
): OperationChoiceIn[] {
  return operations.map((op) => {
    const kept = previous.find(
      (choice) => choice.name === op.name && choice.definition_hash === op.definition_hash,
    );
    return {
      name: op.name,
      definition_hash: op.definition_hash,
      enabled: kept?.enabled ?? true,
      side_effect: kept?.side_effect ?? op.side_effect,
    };
  });
}

/** 地址和认证的指纹：变了就要重新连接 */
export function connectionKey(form: ConnectionForm): string {
  return JSON.stringify([form.serverUrl, form.authKind, form.token, form.headers]);
}

/** 启用了、却标成没有副作用的操作数：调用这些操作前不再询问用户 */
export function unconfirmedCount(choices: readonly OperationChoiceIn[]): number {
  return choices.filter((choice) => choice.enabled && !choice.side_effect).length;
}

export function registerPayload(
  form: RegisterForm,
  choices: readonly OperationChoiceIn[],
): ToolCreateIn {
  return {
    name: form.name.trim(),
    description: form.description.trim() || null,
    server_url: form.serverUrl.trim(),
    auth: authOf(form),
    credential_mode: perBindingAllowed(form.authKind) ? form.credentialMode : 'shared',
    timeout_ms: form.timeoutSeconds * MS_PER_SECOND,
    operations: [...choices],
  };
}

// ---------------------------------------------------------------- 更换连接

/** 更换连接的初始表单：地址、令牌留空（不回显），请求头只带已保存的名字 */
export function replacementForm(auth: ToolAuthOut): ConnectionForm {
  return {
    serverUrl: '',
    authKind: auth.kind,
    token: '',
    headers: auth.header_names.map((name) => ({ name, value: '' })),
  };
}

function sameNames(rows: readonly HeaderRow[], stored: readonly string[]): boolean {
  const names = rows.map((row) => row.name.trim().toLowerCase()).filter(Boolean);
  return names.join('\n') === stored.map((name) => name.toLowerCase()).join('\n');
}

/** 认证要不要换：换了方式，或者填了新的令牌、请求头的值，或者改了请求头名 */
export function authChanged(form: ConnectionForm, auth: ToolAuthOut): boolean {
  if (form.authKind !== auth.kind) {
    return true;
  }
  if (form.authKind === 'bearer') {
    return form.token.trim() !== '';
  }
  if (form.authKind === 'headers') {
    return (
      form.headers.some((row) => row.value.trim() !== '') ||
      !sameNames(form.headers, auth.header_names)
    );
  }
  return false;
}

/** 只校验要提交的部分：地址填了才查，认证换了才查 */
export function replacementErrors(form: ConnectionForm, auth: ToolAuthOut): ConnectionErrors {
  const serverUrl = form.serverUrl.trim() === '' ? '' : urlError(form.serverUrl);
  const credentials = authChanged(form, auth) ? authErrors(form) : { token: '', headers: '' };
  return { serverUrl, ...credentials };
}

/** 要提交的改动；地址和认证都没动时为 undefined */
export function connectionPatch(
  form: ConnectionForm,
  auth: ToolAuthOut,
): ToolConnectionIn | undefined {
  const body: ToolConnectionIn = {};
  if (form.serverUrl.trim() !== '') {
    body.server_url = form.serverUrl.trim();
  }
  if (authChanged(form, auth)) {
    body.auth = authOf(form);
  }
  return Object.keys(body).length > 0 ? body : undefined;
}
