import type { PermissionChange, RiskLevel } from '@/api/types';

/**
 * 权限摘要和两个版本之间的权限变化（docs/design/store-v1.md 3.6、docs/api/agentpkg/README.md）。
 * 契约里它们是没有结构的 JSON，这里认出要显示的部分。
 */

export interface PermissionAction {
  name: string;
  sideEffect: boolean;
}

export interface Permissions {
  risk: RiskLevel | null;
  network: string[];
  subprocess: boolean;
  timeoutSeconds: number | null;
  memoryMb: number | null;
  actions: PermissionAction[];
  secrets: string[];
  runtime: string[];
}

const RISKS: readonly RiskLevel[] = ['L0', 'L1', 'L2', 'L3'];

type Json = Readonly<Record<string, unknown>>;

function asObject(value: unknown): Json {
  return typeof value === 'object' && value !== null ? (value as Json) : {};
}

function asStrings(value: unknown): string[] {
  return Array.isArray(value) ? value.map(String) : [];
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' ? value : null;
}

function asAction(value: unknown): PermissionAction {
  const { name, sideEffect } = asObject(value);
  // 没写明的按有副作用算，宁可多提醒
  return { name: String(name ?? ''), sideEffect: sideEffect !== false };
}

export function readPermissions(raw: Json): Permissions {
  const limits = asObject(raw.limits);
  return {
    risk: RISKS.find((level) => level === raw.risk) ?? null,
    network: asStrings(raw.network),
    subprocess: raw.subprocess !== false,
    timeoutSeconds: asNumber(limits.timeoutSeconds),
    memoryMb: asNumber(limits.memoryMb),
    actions: Array.isArray(raw.actions) ? raw.actions.map(asAction) : [],
    secrets: asStrings(raw.secrets),
    runtime: asStrings(raw.runtime),
  };
}

type Translate = (key: string, named?: Record<string, unknown>) => string;

/** before、after 怎么写成字：等级原样，时限和内存带单位，子进程和副作用写成短词 */
function valueText(kind: string, value: unknown, t: Translate): string {
  switch (kind) {
    case 'timeout':
      return t('permissions.seconds', { n: value });
    case 'memory':
      return t('permissions.megabytes', { n: value });
    case 'subprocess':
      return t(value === true ? 'permissions.allowed' : 'permissions.denied');
    case 'action':
      return t(value === true ? 'permissions.sideEffect' : 'permissions.noSideEffect');
    default:
      return String(value);
  }
}

export interface ChangeText {
  before: string;
  after: string;
}

/** 一项变化的前后两个值；新增、移除的，没有值的那一边是空串 */
export function changeText(change: PermissionChange, t: Translate): ChangeText {
  const { kind, before, after } = change;
  return {
    before: before === null ? '' : valueText(kind, before, t),
    after: after === null ? '' : valueText(kind, after, t),
  };
}
