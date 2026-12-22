import type {
  HttpCredentialCreateIn,
  HttpCredentialOut,
  HttpCredentialUpdateIn,
} from '@/api/toolBindings';
import { nameIssueText } from '@/components/iam/names';
import { i18n } from '@/plugins/i18n';
import { SECRET_MAX_LENGTH } from './bindingForm';

/**
 * 「管理凭据」里新建、编辑、更换密钥的规则（admin-agent-v1.md 第 4.4 节「HTTP 凭据」，toolhub-v1.md 第 6 节）：
 * - 类型 bearer 的密钥是令牌，basic 是用户名和密码，header 是值并且要填请求头名；类型、请求头名创建后不能改；
 * - 目标源只能是 scheme://host[:port]，后端规范化后和请求地址的源比；
 * - 密钥只写不读：编辑只在改了目标源时带密钥（后端要求，否则 400 CREDENTIAL_SECRET_REQUIRED：不知道密钥的人
 *   不能把它指到别处），更换密钥只带密钥。目标源按后端的写法规范化后再比。
 * 不依赖 Vue；就地错误的文案按当前语言取，名称的检查同后端 NAME_RULE。
 */

export type CredentialKind = HttpCredentialOut['kind'];
export type CredentialMode = 'create' | 'edit' | 'rotate';

export const CREDENTIAL_KINDS: readonly CredentialKind[] = ['bearer', 'basic', 'header'];
/** 同后端 HTTP_CREDENTIAL_NAME_MAX_LENGTH、ORIGIN_MAX_LENGTH、HEADER_NAME_MAX_LENGTH */
export const CREDENTIAL_NAME_MAX_LENGTH = 50;
export const ORIGIN_MAX_LENGTH = 255;
export const HEADER_NAME_MAX_LENGTH = 64;
/** 同 BasicSecretIn.username 的 maxLength */
export const USERNAME_MAX_LENGTH = 256;
export { SECRET_MAX_LENGTH };

/** http(s)://主机[:端口]，可以带结尾的 /；不能有路径、查询串、片段和用户信息 */
const ORIGIN = /^https?:\/\/[^/?#@\s]+\/?$/i;
/** 没写端口时补上，同后端 DEFAULT_PORTS */
const DEFAULT_PORTS: Readonly<Record<string, string>> = { 'http:': '80', 'https:': '443' };

export interface SecretDraft {
  token: string;
  username: string;
  password: string;
  value: string;
}

export interface CredentialForm {
  name: string;
  kind: CredentialKind;
  headerName: string;
  origin: string;
  secret: SecretDraft;
}

export interface CredentialErrors {
  name: string;
  origin: string;
}

export function emptySecret(): SecretDraft {
  return { token: '', username: '', password: '', value: '' };
}

export function emptyCredentialForm(): CredentialForm {
  return { name: '', kind: 'bearer', headerName: '', origin: '', secret: emptySecret() };
}

/** 编辑、更换密钥：名称、类型、目标源取现有的，密钥不回填 */
export function credentialFormOf(credential: HttpCredentialOut): CredentialForm {
  return {
    name: credential.name,
    kind: credential.kind,
    headerName: credential.header_name ?? '',
    origin: credential.allowed_origin,
    secret: emptySecret(),
  };
}

export function originValid(origin: string): boolean {
  return ORIGIN.test(origin.trim());
}

/** 同后端 normalize_origin：scheme://host:port，端口总是写出来；解析不了时原样（去掉首尾空白） */
export function normalizeOrigin(origin: string): string {
  const value = origin.trim();
  if (!URL.canParse(value)) {
    return value;
  }
  const url = new URL(value);
  const port = url.port || (DEFAULT_PORTS[url.protocol] ?? '');
  return `${url.protocol}//${url.hostname}:${port}`;
}

/** 编辑时目标源改了：这时要重填密钥 */
export function originChanged(form: CredentialForm, credential: HttpCredentialOut): boolean {
  return normalizeOrigin(form.origin) !== credential.allowed_origin;
}

export function secretFilled(kind: CredentialKind, secret: SecretDraft): boolean {
  if (kind === 'bearer') {
    return secret.token !== '';
  }
  return kind === 'basic' ? secret.username !== '' && secret.password !== '' : secret.value !== '';
}

/** 编辑时名称、目标源都没改 */
export function credentialUnchanged(form: CredentialForm, credential: HttpCredentialOut): boolean {
  return form.name.trim() === credential.name && !originChanged(form, credential);
}

/**
 * 该填的都填了（不查格式，格式在提交时查）。withSecret：这次要带密钥（新建、更换密钥，或编辑时改了目标源）
 */
export function credentialFormFilled(
  form: CredentialForm,
  mode: CredentialMode,
  withSecret: boolean,
): boolean {
  const secretOk = !withSecret || secretFilled(form.kind, form.secret);
  if (mode === 'rotate') {
    return secretOk;
  }
  const basics = form.name.trim() !== '' && form.origin.trim() !== '';
  const header = mode !== 'create' || form.kind !== 'header' || form.headerName.trim() !== '';
  return basics && header && secretOk;
}

/** 提交前就地查的：名称（不可见字符）、目标源（格式）；没问题时为空串 */
export function credentialErrors(form: CredentialForm, mode: CredentialMode): CredentialErrors {
  if (mode === 'rotate') {
    return { name: '', origin: '' };
  }
  return {
    name: nameIssueText(form.name),
    origin: originValid(form.origin) ? '' : i18n.global.t('agentTools.credentials.originInvalid'),
  };
}

type SecretIn = NonNullable<HttpCredentialUpdateIn['secret']>;

function secretOf(kind: CredentialKind, secret: SecretDraft): SecretIn {
  if (kind === 'bearer') {
    return { token: secret.token };
  }
  return kind === 'basic'
    ? { username: secret.username, password: secret.password }
    : { value: secret.value };
}

export function createCredentialPayload(form: CredentialForm): HttpCredentialCreateIn {
  const base = { name: form.name.trim(), allowed_origin: form.origin.trim() };
  if (form.kind === 'bearer') {
    return { ...base, kind: 'bearer', secret: { token: form.secret.token } };
  }
  if (form.kind === 'basic') {
    const { username, password } = form.secret;
    return { ...base, kind: 'basic', secret: { username, password } };
  }
  return {
    ...base,
    kind: 'header',
    header_name: form.headerName.trim(),
    secret: { value: form.secret.value },
  };
}

/** 编辑：只带改了的名称、目标源；withSecret 时带上密钥（改目标源时必须带） */
export function editCredentialPayload(
  form: CredentialForm,
  credential: HttpCredentialOut,
  withSecret: boolean,
): HttpCredentialUpdateIn {
  const name = form.name.trim();
  return {
    ...(name === credential.name ? {} : { name }),
    ...(originChanged(form, credential) ? { allowed_origin: form.origin.trim() } : {}),
    ...(withSecret ? { secret: secretOf(form.kind, form.secret) } : {}),
  };
}

export function rotateCredentialPayload(form: CredentialForm): HttpCredentialUpdateIn {
  return { secret: secretOf(form.kind, form.secret) };
}
