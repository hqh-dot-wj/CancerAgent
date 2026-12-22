import { can } from '@agent-platform/shared';
import { computed, type ComputedRef, inject, type InjectionKey, provide, type Ref } from 'vue';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import type { DocumentStatus } from '@/api/knowledgeDocuments';

/**
 * 知识库详情页的页签契约（docs/design/admin-knowledge-v1.md 第 4.2 节）。
 * - 每个页签组件的 props 是 KnowledgeTabProps；改了知识库本身（统计、空间、设置）时 emit('changed')，
 *   详情页据此重新拉知识库；
 * - 页签第一次打开时才挂载，切走不卸载：轮询用 useTabActive(名字) 判断自己是否正显示。
 */
export const KNOWLEDGE_TABS = [
  'documents',
  'hit-test',
  'eval',
  'terms',
  'settings',
  'spaces',
  'grants',
] as const;

export type KnowledgeTab = (typeof KNOWLEDGE_TABS)[number];

export const DEFAULT_TAB: KnowledgeTab = 'documents';

/** 资源动作：后端 KnowledgeBaseOut.my_actions 里的取值 */
export type KnowledgeAction = 'view' | 'use' | 'edit' | 'grant' | 'transfer' | 'delete';

/** 打开页签需要的动作 */
export const TAB_ACTION: Readonly<Record<KnowledgeTab, KnowledgeAction>> = {
  documents: 'view',
  'hit-test': 'view',
  eval: 'view',
  terms: 'view',
  settings: 'edit',
  spaces: 'view',
  grants: 'grant',
};

/** 页签名的文案键：knowledge.tabs.<键> */
export const TAB_I18N: Readonly<Record<KnowledgeTab, string>> = {
  documents: 'knowledge.tabs.documents',
  'hit-test': 'knowledge.tabs.hitTest',
  eval: 'knowledge.tabs.eval',
  terms: 'knowledge.tabs.terms',
  settings: 'knowledge.tabs.settings',
  spaces: 'knowledge.tabs.spaces',
  grants: 'knowledge.tabs.grants',
};

export interface KnowledgeTabProps {
  kb: KnowledgeBaseOut;
}

/** 知识库删除中时只能看，不能改 */
const READ_ACTIONS: ReadonlySet<KnowledgeAction> = new Set(['view', 'use']);

/**
 * 当前登录人能不能在这个库上做 action：按 my_actions 判断；库在删除中时只放行查看类动作。
 * @example const editable = computed(() => kbAllows(props.kb, 'edit'));
 */
export function kbAllows(kb: KnowledgeBaseOut, action: KnowledgeAction): boolean {
  if (kb.status === 'deleting' && !READ_ACTIONS.has(action)) {
    return false;
  }
  return can(kb.my_actions, action);
}

/** 能看到的页签，按固定顺序；只有 manage_any 的人只剩授权页签 */
export function visibleTabs(kb: KnowledgeBaseOut): KnowledgeTab[] {
  return KNOWLEDGE_TABS.filter((tab) => can(kb.my_actions, TAB_ACTION[tab]));
}

/** 查询参数 ?tab= 转成能显示的页签；不认识或看不到时用第一个能看到的 */
export function resolveTab(
  value: unknown,
  visible: readonly KnowledgeTab[],
): KnowledgeTab | undefined {
  const match = visible.find((tab) => tab === value);
  return match ?? (visible.includes(DEFAULT_TAB) ? DEFAULT_TAB : visible[0]);
}

const ACTIVE_TAB_KEY: InjectionKey<Readonly<Ref<KnowledgeTab | undefined>>> = Symbol(
  'admin:knowledge-active-tab',
);

/** 详情页调用：把当前页签提供给各页签组件 */
export function provideActiveTab(active: Readonly<Ref<KnowledgeTab | undefined>>): void {
  provide(ACTIVE_TAB_KEY, active);
}

/** 页签组件调用：自己是否正显示；没有提供者时（单独挂载、测试）恒为真 */
export function useTabActive(name: KnowledgeTab): ComputedRef<boolean> {
  const active = inject(ACTIVE_TAB_KEY, null);
  return computed(() => (active ? active.value === name : true));
}

export interface DiagnoseBridge {
  pendingQuery: Ref<string | null>;
  diagnose: (query: string) => void;
}

const DIAGNOSE_KEY: InjectionKey<DiagnoseBridge> = Symbol('admin:knowledge-diagnose-jump');

/** 详情页页签容器提供：从待优化问题池一键跳到命中测试并带入问题执行逆向诊断 */
export function provideDiagnoseBridge(bridge: DiagnoseBridge): void {
  provide(DIAGNOSE_KEY, bridge);
}

export function useDiagnoseBridge(): DiagnoseBridge | null {
  return inject(DIAGNOSE_KEY, null);
}

/** 页头的「失败 n」「处理中 n」跳到文档页签并按状态筛选 */
export interface DocumentsJump {
  /** 待应用的状态筛选；文档页签取走后置空 */
  pendingStatus: Ref<DocumentStatus | null>;
}

const DOCUMENTS_JUMP_KEY: InjectionKey<DocumentsJump> = Symbol('admin:knowledge-documents-jump');

/** 详情页提供（页头和页签都在它下面） */
export function provideDocumentsJump(jump: DocumentsJump): void {
  provide(DOCUMENTS_JUMP_KEY, jump);
}

export function useDocumentsJump(): DocumentsJump | null {
  return inject(DOCUMENTS_JUMP_KEY, null);
}
