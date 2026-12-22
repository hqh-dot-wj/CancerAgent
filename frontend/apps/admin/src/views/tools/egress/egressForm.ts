import type {
  EgressRuleCreateIn,
  EgressRuleOut,
  EgressRuleUpdateIn,
  EgressScheme,
} from '@/api/tools';
import { nameIssueText } from '@/components/iam/names';
import { i18n } from '@/plugins/i18n';

/**
 * 出网白名单的表单（docs/design/toolhub-v1.md 2.5、5.3、9.2）：纯函数。
 * 端口留空表示按协议取默认端口（443、80）；路径前缀自动补上开头的「/」。
 * 主机这里只查通配符的位置和宽度，其余（小写、punycode、合法字符）由后端规范化和校验。
 */

/** 上限同后端 app/toolhub/tables.py */
export const HOST_MAX_LENGTH = 253;
export const PATH_PREFIX_MAX_LENGTH = 255;
export const NOTE_MAX_LENGTH = 200;
export const PORT_MIN = 1;
export const PORT_MAX = 65535;

export const EGRESS_SCHEMES: readonly EgressScheme[] = ['https', 'http'];
const HTTPS_PORT = 443;
const HTTP_PORT = 80;
export const DEFAULT_PORTS: Readonly<Record<EgressScheme, number>> = {
  https: HTTPS_PORT,
  http: HTTP_PORT,
};

const WILDCARD = '*';
const WILDCARD_PREFIX = '*.';
/** 通配符后面至少两级：*.example.com 可以，*.com 不行 */
const WILDCARD_MIN_LABELS = 2;
/** 示例里用的子域 */
const SAMPLE_LABELS = ['api', 'www'];

export interface EgressForm {
  scheme: EgressScheme;
  host: string;
  /** 留空（undefined；数字框清空时是 null）按协议取默认端口 */
  port: number | null | undefined;
  pathPrefix: string;
  note: string;
  enabled: boolean;
}

export interface EgressErrors {
  host: string;
  note: string;
}

export function emptyEgressForm(): EgressForm {
  return { scheme: 'https', host: '', port: undefined, pathPrefix: '/', note: '', enabled: true };
}

/** 编辑时的初始表单：端口是协议的默认端口时留空 */
export function egressFormOf(rule: EgressRuleOut): EgressForm {
  return {
    scheme: rule.scheme,
    host: rule.host,
    port: rule.port === DEFAULT_PORTS[rule.scheme] ? undefined : rule.port,
    pathPrefix: rule.path_prefix,
    note: rule.note ?? '',
    enabled: rule.enabled,
  };
}

function normalizedHost(host: string): string {
  return host.trim().toLowerCase();
}

/** 路径前缀：去掉首尾空白，空的写成「/」，没有「/」开头的补上 */
export function normalizePathPrefix(value: string): string {
  const trimmed = value.trim();
  return trimmed.startsWith('/') ? trimmed : `/${trimmed}`;
}

/** 通配符只能写成 *.<至少两级>；不合规时返回原因 */
export function hostIssue(host: string): string {
  const value = normalizedHost(host);
  if (!value.includes(WILDCARD)) {
    return '';
  }
  const rest = value.slice(WILDCARD_PREFIX.length);
  if (!value.startsWith(WILDCARD_PREFIX) || rest.includes(WILDCARD)) {
    return i18n.global.t('tools.egress.form.wildcardPosition');
  }
  const labels = rest.split('.').filter(Boolean);
  return labels.length < WILDCARD_MIN_LABELS
    ? i18n.global.t('tools.egress.form.wildcardTooWide')
    : '';
}

/** 通配符会匹配、不会匹配的主机示例；不是通配符或写法不合规时为 undefined */
export function wildcardExamples(
  host: string,
): { matches: string[]; misses: string[] } | undefined {
  const value = normalizedHost(host);
  if (!value.startsWith(WILDCARD_PREFIX) || hostIssue(value) !== '') {
    return undefined;
  }
  const base = value.slice(WILDCARD_PREFIX.length);
  return {
    matches: SAMPLE_LABELS.map((label) => `${label}.${base}`),
    misses: [base, `a.${SAMPLE_LABELS[0]}.${base}`],
  };
}

export function egressErrors(form: EgressForm): EgressErrors {
  return { host: hostIssue(form.host), note: nameIssueText(form.note) };
}

/** 填了主机才能保存 */
export function egressReady(form: EgressForm): boolean {
  return normalizedHost(form.host) !== '';
}

export function createPayload(form: EgressForm): EgressRuleCreateIn {
  const body: EgressRuleCreateIn = {
    scheme: form.scheme,
    host: normalizedHost(form.host),
    path_prefix: normalizePathPrefix(form.pathPrefix),
    note: form.note.trim() || null,
    enabled: form.enabled,
  };
  const port = form.port ?? undefined;
  return port === undefined ? body : { ...body, port };
}

/** 端口：比较实际生效的端口，留空且和原来的一样时不提交，留空但变了时传 null（改回默认） */
function portPatch(form: EgressForm, rule: EgressRuleOut): Pick<EgressRuleUpdateIn, 'port'> {
  const effective = form.port ?? DEFAULT_PORTS[form.scheme];
  if (effective === rule.port) {
    return {};
  }
  return { port: form.port ?? null };
}

/** 改了的字段 */
export function updatePatch(form: EgressForm, rule: EgressRuleOut): EgressRuleUpdateIn {
  const host = normalizedHost(form.host);
  const pathPrefix = normalizePathPrefix(form.pathPrefix);
  const note = form.note.trim() || null;
  return {
    ...(form.scheme === rule.scheme ? {} : { scheme: form.scheme }),
    ...(host === rule.host ? {} : { host }),
    ...portPatch(form, rule),
    ...(pathPrefix === rule.path_prefix ? {} : { path_prefix: pathPrefix }),
    ...(note === rule.note ? {} : { note }),
    ...(form.enabled === rule.enabled ? {} : { enabled: form.enabled }),
  };
}
