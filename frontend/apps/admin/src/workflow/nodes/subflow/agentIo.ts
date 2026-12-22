import { ProblemDetailError } from '@agent-platform/api-client';
import { type MaybeRefOrGetter, shallowReactive, toValue, watch } from 'vue';
import {
  type AgentIoOut,
  type AgentKind,
  type AgentListItem,
  getAgentIo,
  listAgents,
} from '@/api/agents';

/**
 * 目标智能体（子流程、智能体工具，agent-v1.md 第 28.1、28.4 节）的输入输出和名字，全应用共用一份：
 * - io-schema（GET /agents/{id}/io-schema，要 use）：子流程面板按它写 inputs、output_fields，智能体工具的说明
 *   按它给占位，卡片、调试里的工具调用按它显示名字；
 * - 同一个 id 只查一次（requestAgentIo）；选目标、点「刷新」时重查（refreshAgentIo）。接口拒绝的
 *   （404 看不到或已删、403 不能用、409 没有当前版本）记下原因，以后不再查；网络失败、5xx 不记，下次再要时重查：
 *   refreshAgentIo 照样抛出（由调用方提示），requestAgentIo 不提示；
 * - 选目标的下拉搜到的智能体记下名字、说明和类型（rememberAgents），刚选上的不用等 io-schema 就有名字。
 */

/** 被拒的原因，按发布校验的问题码写（文案在 agentIssues） */
export type AgentIoProblem = 'SUBFLOW_NOT_FOUND' | 'SUBFLOW_NOT_USABLE' | 'SUBFLOW_NOT_PUBLISHED';

export interface AgentBrief {
  readonly name: string;
  readonly description: string;
  readonly kind: AgentKind;
}

type MaybeId = string | null | undefined;

/** 下拉一次搜多少个：不翻页，按名字搜 */
export const AGENT_SEARCH_LIMIT = 50;

const HTTP_FORBIDDEN = 403;
const HTTP_NOT_FOUND = 404;
const HTTP_CONFLICT = 409;
const PROBLEM_BY_STATUS: ReadonlyMap<number, AgentIoProblem> = new Map<number, AgentIoProblem>([
  [HTTP_FORBIDDEN, 'SUBFLOW_NOT_USABLE'],
  [HTTP_NOT_FOUND, 'SUBFLOW_NOT_FOUND'],
  [HTTP_CONFLICT, 'SUBFLOW_NOT_PUBLISHED'],
]);

const ios = shallowReactive(new Map<string, AgentIoOut>());
const problems = shallowReactive(new Map<string, AgentIoProblem>());
const briefs = shallowReactive(new Map<string, AgentBrief>());
const inFlight = new Map<string, Promise<AgentIoOut | null>>();

async function resolveIo(id: string): Promise<AgentIoOut | null> {
  try {
    const io = await getAgentIo(id);
    ios.set(id, io);
    problems.delete(id);
    briefs.set(id, { name: io.name, description: io.description, kind: io.kind });
    return io;
  } catch (error) {
    const problem =
      error instanceof ProblemDetailError ? PROBLEM_BY_STATUS.get(error.problem.status) : undefined;
    if (!problem) {
      throw error;
    }
    ios.delete(id);
    problems.set(id, problem);
    return null;
  }
}

/** 重查一个目标（选目标、点「刷新」）；正在查的复用那一次。被拒时为 null，网络失败、5xx 时抛出 */
export function refreshAgentIo(id: string): Promise<AgentIoOut | null> {
  const pending = inFlight.get(id);
  if (pending) {
    return pending;
  }
  const task = resolveIo(id).finally(() => inFlight.delete(id));
  inFlight.set(id, task);
  return task;
}

/** 登记要用的目标：查过的（含被拒的）、正在查的跳过 */
export function requestAgentIo(ids: Iterable<MaybeId>): void {
  for (const id of ids) {
    if (id && !ios.has(id) && !problems.has(id) && !inFlight.has(id)) {
      // 卡片、调试里顺带取的：取不到就显示 ID，不提示
      refreshAgentIo(id).catch(() => undefined);
    }
  }
}

/** 传入要用的目标（ref 或 getter），变化时自动登记 */
export function useAgentIo(ids: MaybeRefOrGetter<readonly MaybeId[]>): void {
  watch(() => toValue(ids), requestAgentIo, { immediate: true });
}

/** 目标当前版本的输入输出；还没取到、被拒时为 null */
export function agentIoOf(id: MaybeId): AgentIoOut | null {
  return id ? (ios.get(id) ?? null) : null;
}

/** 被拒的原因；没被拒、还没取到时为 null */
export function agentIoProblem(id: MaybeId): AgentIoProblem | null {
  return id ? (problems.get(id) ?? null) : null;
}

/** 名字、说明和类型：io-schema 或下拉搜到的；都没有时为 null */
export function agentBrief(id: MaybeId): AgentBrief | null {
  return id ? (briefs.get(id) ?? null) : null;
}

/** 下拉搜到的智能体记下名字、说明和类型 */
export function rememberAgents(
  items: Iterable<Pick<AgentListItem, 'id' | 'name' | 'description' | 'kind'>>,
): void {
  for (const item of items) {
    briefs.set(item.id, { name: item.name, description: item.description, kind: item.kind });
  }
}

/** 按名字搜自己能用、发布过的智能体（GET /agents?action=use&published=true）；q 为空时是最近更新的一页 */
export async function listUsableAgents(q: string, signal?: AbortSignal): Promise<AgentListItem[]> {
  const page = await listAgents(
    { q: q.trim() || undefined, action: 'use', published: true, limit: AGENT_SEARCH_LIMIT },
    signal,
  );
  return page.items;
}

/** 只给测试用：清空缓存 */
export function resetAgentIo(): void {
  ios.clear();
  problems.clear();
  briefs.clear();
  inFlight.clear();
}
