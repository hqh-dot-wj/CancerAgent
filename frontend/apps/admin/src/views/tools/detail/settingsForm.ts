import type { CredentialMode, ToolOut, ToolUpdateIn } from '@/api/tools';
import { nameIssueText } from '@/components/iam/names';
import { MS_PER_SECOND } from '../list/toolForm';

/**
 * 设置页签的表单（docs/design/toolhub-v1.md 9.2 PATCH /tools/{id}）：纯函数。
 * 超时按秒填、存毫秒；只提交改了的字段，说明清空时传 null。
 */

/** 上下限同后端 schemas/tools.py */
export const MAX_CONCURRENCY_MIN = 1;
export const MAX_CONCURRENCY_MAX = 100;
export const RATE_LIMIT_MIN = 1;
export const RATE_LIMIT_MAX = 6000;

export interface SettingsForm {
  name: string;
  description: string;
  credentialMode: CredentialMode;
  timeoutSeconds: number;
  maxConcurrency: number;
  rateLimit: number;
}

export interface SettingsErrors {
  name: string;
  description: string;
}

function seconds(ms: number): number {
  return Math.round(ms / MS_PER_SECOND);
}

export function settingsFormOf(tool: ToolOut): SettingsForm {
  return {
    name: tool.name,
    description: tool.description ?? '',
    credentialMode: tool.credential_mode,
    timeoutSeconds: seconds(tool.timeout_ms),
    maxConcurrency: tool.max_concurrency,
    rateLimit: tool.rate_limit_per_minute,
  };
}

export function settingsErrors(form: SettingsForm): SettingsErrors {
  return {
    name: nameIssueText(form.name),
    description: nameIssueText(form.description, { multiline: true }),
  };
}

/** 改了的字段；超时按秒比较（后端存的毫秒不是整秒时，不动它就不提交） */
export function settingsPatch(form: SettingsForm, tool: ToolOut): ToolUpdateIn {
  const patch: ToolUpdateIn = {};
  const name = form.name.trim();
  const description = form.description.trim();
  if (name !== tool.name) {
    patch.name = name;
  }
  if (description !== (tool.description ?? '')) {
    patch.description = description || null;
  }
  if (form.credentialMode !== tool.credential_mode) {
    patch.credential_mode = form.credentialMode;
  }
  if (form.timeoutSeconds !== seconds(tool.timeout_ms)) {
    patch.timeout_ms = form.timeoutSeconds * MS_PER_SECOND;
  }
  if (form.maxConcurrency !== tool.max_concurrency) {
    patch.max_concurrency = form.maxConcurrency;
  }
  if (form.rateLimit !== tool.rate_limit_per_minute) {
    patch.rate_limit_per_minute = form.rateLimit;
  }
  return patch;
}
