import type { AgentCreateIn, AgentKind, AgentOut, AgentUpdateIn } from '@/api/agents';
import { nameIssueText } from '@/components/iam/names';

/** 长度上限同后端 app/agent/schemas/agents.py */
export const AGENT_NAME_MAX_LENGTH = 50;
export const AGENT_DESCRIPTION_MAX_LENGTH = 500;
/** 列表搜索的关键词上限（后端 app/agent/api/deps.py 的 QUERY_MAX_LENGTH） */
export const AGENT_SEARCH_MAX_LENGTH = 128;

/** 类型，按界面上的顺序；新建时默认第一个 */
export const AGENT_KINDS: readonly AgentKind[] = ['chat', 'task'];

/** 类型名的文案键：agents.kinds.chat → 对话型 */
export function kindKey(kind: AgentKind): string {
  return `agents.kinds.${kind}`;
}

/** 名称、描述：新建弹窗和设置页签共用 */
export interface AgentTextForm {
  name: string;
  description: string;
}

/** 名称、描述的字段错误；没有问题时为空串 */
export type AgentTextErrors = AgentTextForm;

export function noTextErrors(): AgentTextErrors {
  return { name: '', description: '' };
}

/** 名称、描述按 nameIssue 检查（描述可以换行），口径同后端的 NAME_RULE、TEXT_RULE */
export function agentTextErrors(form: AgentTextForm): AgentTextErrors {
  return {
    name: nameIssueText(form.name),
    description: nameIssueText(form.description, { multiline: true }),
  };
}

export function hasTextErrors(errors: AgentTextErrors): boolean {
  return errors.name !== '' || errors.description !== '';
}

export interface AgentCreateForm extends AgentTextForm {
  kind: AgentKind;
}

export function emptyCreateForm(): AgentCreateForm {
  return { name: '', kind: AGENT_KINDS[0] ?? 'chat', description: '' };
}

export function createPayload(form: AgentCreateForm): AgentCreateIn {
  return { name: form.name.trim(), kind: form.kind, description: form.description.trim() };
}

/** 设置页签：只含改过的字段。描述清空时提交空串，后端把 null 当作「不改」 */
export function settingsPatch(
  form: AgentTextForm,
  agent: Pick<AgentOut, 'name' | 'description'>,
): AgentUpdateIn {
  const patch: AgentUpdateIn = {};
  const name = form.name.trim();
  if (name !== agent.name) {
    patch.name = name;
  }
  const description = form.description.trim();
  if (description !== agent.description) {
    patch.description = description;
  }
  return patch;
}

const KEY_BYTES = 16;
const HEX_RADIX = 16;

/**
 * 新建请求的 Idempotency-Key：弹窗打开时生成一次，重复点击用同一个，免得网络抖动时建出两个。
 * 不用 crypto.randomUUID：它只在安全上下文（HTTPS、localhost）里有，内网按 http 部署时取不到。
 */
export function newIdempotencyKey(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(KEY_BYTES));
  return Array.from(bytes, (byte) => byte.toString(HEX_RADIX).padStart(2, '0')).join('');
}
