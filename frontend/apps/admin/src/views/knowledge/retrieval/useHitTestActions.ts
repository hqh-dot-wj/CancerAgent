import { ElMessage } from 'element-plus';
import { computed, type Ref, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type KnowledgeBaseOut, updateKnowledgeBase } from '@/api/knowledge';
import type { ParagraphOut } from '@/api/knowledgeDocuments';
import { getParagraph } from '@/api/knowledgeParagraphs';
import {
  createEvalCase,
  type HitOut,
  type HitTestOut,
  recordMissedQuery,
} from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { mergeIntoDefaults, PARAM_SPECS, type RetrievalOverrides } from './retrievalOptions';

/** 一次命中测试的问题和结果 */
export interface HitOutcome {
  query: string;
  result: HitTestOut;
}

/** 命中测试页签交给动作的上下文 */
export interface HitTestContext {
  kb: () => KnowledgeBaseOut;
  outcome: Readonly<Ref<HitOutcome | undefined>>;
  /** 用当前参数重跑一次 */
  search: () => Promise<void>;
  /** 改了知识库（默认参数、段落）：页签 emit('changed')，详情页刷新读数 */
  changed: () => void;
}

/** 选命中段落加入评测集；换了一次结果就清空选择 */
function useEvalPick(ctx: HitTestContext) {
  const { t } = useI18n();
  const selected = ref<string[]>([]);
  const adding = ref(false);

  watch(ctx.outcome, () => {
    selected.value = [];
  });

  function toggle(hit: HitOut, checked: boolean): void {
    const rest = selected.value.filter((id) => id !== hit.paragraph_id);
    selected.value = checked ? [...rest, hit.paragraph_id] : rest;
  }

  async function addToEval(): Promise<void> {
    const current = ctx.outcome.value;
    if (!current || selected.value.length === 0) {
      return;
    }
    adding.value = true;
    try {
      await createEvalCase(ctx.kb().id, {
        question: current.query,
        expected_paragraph_ids: selected.value,
      });
      selected.value = [];
      ElMessage.success(t('kbRetrieval.hit.added'));
    } catch (error) {
      showProblem(error);
    } finally {
      adding.value = false;
    }
  }

  return { selected, adding, toggle, addToEval };
}

/** 原地调阈值重跑、把本次数值覆盖存为库默认参数 */
function useDefaultsTuning(ctx: HitTestContext, overrides: Ref<RetrievalOverrides>) {
  const { t } = useI18n();
  const savingDefaults = ref(false);
  const hasNumericOverride = computed(() =>
    PARAM_SPECS.some((spec) => overrides.value[spec.key] !== null),
  );

  function applyThreshold(threshold: number): void {
    overrides.value = { ...overrides.value, rerank: true, rerank_threshold: threshold };
    void ctx.search();
  }

  async function saveDefaults(): Promise<void> {
    if (savingDefaults.value) {
      return;
    }
    savingDefaults.value = true;
    try {
      const kb = ctx.kb();
      await updateKnowledgeBase(kb.id, {
        retrieval_defaults: mergeIntoDefaults(kb.retrieval_defaults, overrides.value),
      });
      ElMessage.success(t('kbRetrieval.reverse.savedKbDefault'));
      ctx.changed();
    } catch (error) {
      showProblem(error);
    } finally {
      savingDefaults.value = false;
    }
  }

  return { savingDefaults, hasNumericOverride, applyThreshold, saveDefaults };
}

/**
 * 绑定问法、在线纠偏：纠偏先按段落 id 取真实段落（文档重建后旧段落 404，提示后不打开）；
 * 保存后通知详情页刷新读数并重跑命中测试。
 */
function useParagraphFixes(ctx: HitTestContext) {
  const bindOpen = ref(false);
  const bindPreset = ref<{ documentId: string; paragraphId: string } | null>(null);
  const editOpen = ref(false);
  const editingDocId = ref('');
  const editingParagraph = ref<ParagraphOut | null>(null);
  const paragraphLoad = useLatestLoad({ onError: showProblem });

  function openBindFromPanel(): void {
    bindPreset.value = null;
    bindOpen.value = true;
  }

  function openBindFromCard(hit: HitOut): void {
    bindPreset.value = { documentId: hit.document_id, paragraphId: hit.paragraph_id };
    bindOpen.value = true;
  }

  function openEditFromCard(hit: HitOut): Promise<void> {
    const target = {
      kbId: ctx.kb().id,
      documentId: hit.document_id,
      paragraphId: hit.paragraph_id,
    };
    return paragraphLoad.run(
      (signal) => getParagraph(target, signal),
      (paragraph) => {
        editingDocId.value = hit.document_id;
        editingParagraph.value = paragraph;
        editOpen.value = true;
      },
    );
  }

  function onParagraphSaved(): void {
    ctx.changed();
    void ctx.search();
  }

  return {
    bindOpen,
    bindPreset,
    openBindFromPanel,
    openBindFromCard,
    editOpen,
    editingDocId,
    editingParagraph,
    openEditFromCard,
    onParagraphSaved,
  };
}

/** 把这次检索记进待优化池：带命中数和头条分数（有重排分用重排分） */
function useMissedRecorder(ctx: HitTestContext) {
  const { t } = useI18n();

  async function recordMissed(): Promise<void> {
    const current = ctx.outcome.value;
    if (!current) {
      return;
    }
    const topHit = current.result.results[0];
    const topScore = topHit ? (topHit.scores.rerank ?? topHit.scores.rrf) : null;
    try {
      await recordMissedQuery(ctx.kb().id, {
        query: current.query,
        hit_count: current.result.results.length,
        top_score: topScore,
        source: 'hit_test',
      });
      ElMessage.success(t('kbRetrieval.hit.recordedMissed'));
    } catch (error) {
      showProblem(error);
    }
  }

  return { recordMissed };
}

/**
 * 命中测试页签上的动作：加入评测、调阈值与存默认参数、绑问法、在线纠偏、记入待优化。
 * 只在 setup 里调用；返回的 ref 解构到顶层后在模板里自动解包。
 */
export function useHitTestActions(ctx: HitTestContext, overrides: Ref<RetrievalOverrides>) {
  return {
    ...useEvalPick(ctx),
    ...useDefaultsTuning(ctx, overrides),
    ...useParagraphFixes(ctx),
    ...useMissedRecorder(ctx),
  };
}
