import {
  computed,
  type ComputedRef,
  getCurrentInstance,
  inject,
  type InjectionKey,
  onScopeDispose,
  provide,
  reactive,
  type Ref,
} from 'vue';
import { useI18n } from 'vue-i18n';
import type { Issue } from '../dsl/types';

/**
 * 问题和字段的对应（admin-agent-v1.md 第 4.6 节）。表单、配置面板的根组件 provideIssueSource，
 * 下面的字段用 useFieldIssue 按节点 id 和 JSON Pointer 取自己的问题；没有字段认领的问题用
 * useUnmatchedIssues 显示在顶部。版本查看的只读表单给空列表，就不会显示草稿的问题。
 */

/** 索引的键：节点 id（整张图的问题为 null）和 JSON Pointer（没有为 null） */
export function issueKey(nodeId: string | null, path: string | null): string {
  return `${nodeId ?? ''}:${path ?? ''}`;
}

/** 字段下显示的一条问题：message 已按 agentIssues.<CODE> 翻译；stale 为真时灰显（改过、还没保存） */
export interface FieldIssue {
  readonly level: Issue['level'];
  readonly message: string;
  readonly stale: boolean;
}

export interface IssueSource {
  readonly issues: Readonly<Ref<readonly Issue[]>>;
  /** 编辑器的 staleFields；只读表单不给 */
  readonly staleFields?: Readonly<Ref<ReadonlySet<string>>>;
}

interface IssueIndex {
  readonly source: IssueSource;
  /** 键 → 问题，按出现顺序 */
  readonly byKey: ComputedRef<ReadonlyMap<string, readonly Issue[]>>;
  /** 挂载着的字段认领的键 → 认领它的字段数 */
  readonly claims: Map<string, number>;
}

const ISSUE_INDEX_KEY: InjectionKey<IssueIndex> = Symbol('admin:agent-issue-index');
/**
 * inject 只往上找，同一个组件里 provide 的取不到；表单的根组件既 provide、又在顶部列没认领的问题，
 * 所以另按组件实例记一份。
 */
const OWN_INDEX = new WeakMap<object, IssueIndex>();

function useIndex(): IssueIndex | null {
  const instance = getCurrentInstance();
  return (instance && OWN_INDEX.get(instance)) ?? inject(ISSUE_INDEX_KEY, null);
}

/** 问题在索引里的键 */
export function keyOfIssue(issue: Issue): string {
  return issueKey(issue.node_id ?? null, issue.path || null);
}

function groupByKey(issues: readonly Issue[]): ReadonlyMap<string, readonly Issue[]> {
  const groups = new Map<string, Issue[]>();
  for (const issue of issues) {
    const key = keyOfIssue(issue);
    const group = groups.get(key);
    if (group) {
      group.push(issue);
    } else {
      groups.set(key, [issue]);
    }
  }
  return groups;
}

export function provideIssueSource(source: IssueSource): void {
  const index: IssueIndex = {
    source,
    byKey: computed(() => groupByKey(source.issues.value)),
    claims: reactive(new Map<string, number>()),
  };
  provide(ISSUE_INDEX_KEY, index);
  const instance = getCurrentInstance();
  if (instance) {
    OWN_INDEX.set(instance, index);
  }
}

/**
 * 字段改过以后它的问题先灰显：改的是这个字段、它里面的某一项，或者包着它的对象
 * （比如整个换掉了 knowledge，knowledge/kb_ids 的问题也不作数了）。
 * 结构操作记的是整个节点（issueKey(id, '')，即 `id:`），这个节点的问题都灰显。
 */
export function staleKey(staleFields: ReadonlySet<string> | undefined, key: string): boolean {
  for (const changed of staleFields ?? []) {
    if (changed === key || changed.startsWith(`${key}/`) || key.startsWith(`${changed}/`)) {
      return true;
    }
  }
  return false;
}

/** 认领一个键，所在的组件卸载（作用域销毁）时放掉 */
function claim(index: IssueIndex, key: string): void {
  index.claims.set(key, (index.claims.get(key) ?? 0) + 1);
  onScopeDispose(() => {
    const left = (index.claims.get(key) ?? 1) - 1;
    if (left > 0) {
      index.claims.set(key, left);
    } else {
      index.claims.delete(key);
    }
  });
}

/**
 * 字段的问题：按 nodeId 和 path 精确对上，数组项按下标（/config/knowledge/kb_ids/0）；字段挂载期间认领这个键。
 * 整张图的字段（图上的 limits）nodeId 为 null。
 */
export function useFieldIssue(nodeId: string | null, path: string): ComputedRef<FieldIssue | null> {
  const index = useIndex();
  const message = useIssueMessage();
  const key = issueKey(nodeId, path);
  if (index) {
    claim(index, key);
  }
  return computed(() => {
    const issues = index?.byKey.value.get(key) ?? [];
    // 一个字段下只显示一条：先显示 error
    const issue = issues.find((item) => item.level === 'error') ?? issues[0];
    if (!index || !issue) {
      return null;
    }
    const stale = staleKey(index.source.staleFields?.value, key);
    return { level: issue.level, message: message(issue), stale };
  });
}

/** 没有字段认领的问题：path 为空，或表单、面板里没有这个字段 */
export function useUnmatchedIssues(): ComputedRef<readonly Issue[]> {
  const index = useIndex();
  return computed(() => {
    if (!index) {
      return [];
    }
    return index.source.issues.value.filter((issue) => !index.claims.has(keyOfIssue(issue)));
  });
}

// ---------------------------------------------------------------- 文案

/** vue-i18n 的 Composer 满足它 */
interface Translator {
  t(key: string, named: Record<string, unknown>): string;
  te(key: string): boolean;
}

type ParamValue = NonNullable<Issue['params']>[string];

/** 变量类型的文案键：array[string] 写成 array_string（同 controls/labels.ts 的 varTypeLabelKey） */
function varTypeKey(value: string): string {
  return `agentNodes.varTypes.${value.replace(/\[(\w+)\]$/, '_$1')}`;
}

/** 取值本身也要翻译的参数：参数名 → 取值的文案键；文案里没有这个取值时用原值 */
const TRANSLATED_PARAMS: Readonly<Record<string, (value: string) => string>> = {
  item: (value) => `agentIssues.graphItems.${value}`,
  feature: (value) => `agentIssues.features.${value}`,
  node_type: (value) => `agentNodes.types.${value}`,
  handle: (value) => `agentNodes.outlets.${value}`,
  op: (value) => `agentNodes.operators.${value}`,
  type: varTypeKey,
  expected: varTypeKey,
  actual: varTypeKey,
};

/**
 * 同一个问题码在不同的位置带的参数不同：参数齐了（不为 null、不是空串）时用 agentIssues.detailed.<CODE>。
 * - REF_TYPE_MISMATCH 在模板里引用文件、context 时只有 ref，在条件、变量赋值里另有 expected、actual；
 * - 工具操作类的问题报在智能体节点上时按绑定整体查，operation 是空串。
 */
const DETAILED_PARAMS: Readonly<Record<string, readonly string[]>> = {
  REF_TYPE_MISMATCH: ['expected', 'actual'],
  TOOL_OPERATION_NOT_FOUND: ['operation'],
  TOOL_OPERATION_PENDING_REVIEW: ['operation'],
  TOOL_OPERATION_REMOVED: ['operation'],
};

function paramText(name: string, value: ParamValue, i18n: Translator): string {
  if (value === null) {
    return '';
  }
  const key = TRANSLATED_PARAMS[name]?.(String(value));
  return key && i18n.te(key) ? i18n.t(key, {}) : String(value);
}

/** 参数给了：不是 null、undefined，也不是空串 */
function isGiven(value: ParamValue | undefined): boolean {
  return value !== null && value !== undefined && value !== '';
}

function messageKey(issue: Issue, i18n: Translator): string {
  const needs = DETAILED_PARAMS[issue.code];
  const detailed = `agentIssues.detailed.${issue.code}`;
  const complete = needs?.every((name) => isGiven(issue.params?.[name]));
  return complete && i18n.te(detailed) ? detailed : `agentIssues.${issue.code}`;
}

/** 问题文案的翻译函数：agentIssues.<CODE> 用 params 插值，没有这个键时用后端的 message */
export function useIssueMessage(): (issue: Issue) => string {
  const i18n: Translator = useI18n();
  return (issue) => {
    const key = messageKey(issue, i18n);
    if (!i18n.te(key)) {
      return issue.message;
    }
    const params = Object.entries(issue.params ?? {}).map(([name, value]) => [
      name,
      paramText(name, value, i18n),
    ]);
    return i18n.t(key, Object.fromEntries(params));
  };
}
