<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElCollapse, ElCollapseItem, ElTable, ElTableColumn, ElTag } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { RetrievalTraceOut } from '@/api/knowledgeRetrieval';
import StatusTag from '@/components/common/StatusTag.vue';
import { useModelCatalog } from '@/components/model';
import { routeKind } from './hitFormat';

type TraceRoute = RetrievalTraceOut['routes'][number];

/** 执行详情（默认收起）：分词、同义词展开、改写子查询、各路召回、重排、总耗时 */
const props = defineProps<{
  trace: RetrievalTraceOut;
}>();

const { t, te } = useI18n();
const catalog = useModelCatalog();
const open = ref<string[]>([]);

const rerank = computed(() => props.trace.rerank ?? null);
const expandedTerms = computed(() => props.trace.expanded_terms ?? []);
const rewrittenQueries = computed(() => props.trace.rewritten_queries ?? []);

const rerankModel = computed(() => {
  const current = rerank.value;
  if (!current) {
    return '';
  }
  const label = catalog.targetLabel(current.model_or_route);
  const resolved = current.resolved_model;
  return resolved && resolved !== current.model_or_route
    ? `${label} → ${catalog.targetLabel(resolved)}`
    : label;
});

function ms(value: number | null | undefined): string {
  return value === null || value === undefined ? EMPTY_VALUE : t('kbRetrieval.ms', { n: value });
}

function routeLabel(route: string | undefined): string {
  if (!route) {
    return EMPTY_VALUE;
  }
  const kind = routeKind(route);
  return kind === 'other' ? route : t(`kbRetrieval.trace.${kind}`);
}

function spaceLabel(row: Partial<TraceRoute>): string {
  return row.space_id === null || row.space_id === undefined
    ? EMPTY_VALUE
    : catalog.spaceLabel(row.space_id);
}

function errorLabel(code: string | null | undefined): string {
  if (!code) {
    return '';
  }
  return te(`errors.${code}`) ? t(`errors.${code}`) : code;
}
</script>

<template>
  <ElCollapse v-model="open" class="trace-detail">
    <ElCollapseItem :title="t('kbRetrieval.trace.title')" name="trace">
      <dl class="trace-detail__facts">
        <div class="trace-detail__fact">
          <dt>{{ t('kbRetrieval.trace.terms') }}</dt>
          <dd class="trace-detail__terms">
            <ElTag v-for="term in trace.query_terms" :key="term" size="small" type="info">
              {{ term }}
            </ElTag>
            <template v-if="trace.query_terms.length === 0">{{ EMPTY_VALUE }}</template>
          </dd>
        </div>
        <div v-if="expandedTerms.length > 0" class="trace-detail__fact">
          <dt>{{ t('kbRetrieval.trace.expandedTerms') }}</dt>
          <dd class="trace-detail__terms">
            <ElTag v-for="term in expandedTerms" :key="term" size="small" type="success">
              {{ term }}
            </ElTag>
          </dd>
        </div>
        <div v-if="rewrittenQueries.length > 0" class="trace-detail__fact">
          <dt>{{ t('kbRetrieval.trace.rewrittenQueries') }}</dt>
          <dd class="trace-detail__terms">
            <ElTag v-for="q in rewrittenQueries" :key="q" size="small">
              {{ q }}
            </ElTag>
          </dd>
        </div>
        <div class="trace-detail__fact">
          <dt>{{ t('kbRetrieval.trace.total') }}</dt>
          <dd>{{ ms(trace.total_ms) }}</dd>
        </div>
      </dl>
      <h4 class="trace-detail__heading">{{ t('kbRetrieval.trace.routes') }}</h4>
      <ElTable :data="trace.routes" size="small" class="trace-detail__routes">
        <ElTableColumn :label="t('kbRetrieval.trace.route')" min-width="90">
          <template #default="{ row }">{{ routeLabel(row.route) }}</template>
        </ElTableColumn>
        <ElTableColumn :label="t('kbRetrieval.trace.space')" min-width="140">
          <template #default="{ row }">{{ spaceLabel(row) }}</template>
        </ElTableColumn>
        <ElTableColumn :label="t('kbRetrieval.trace.candidates')" min-width="80">
          <template #default="{ row }">{{ row.candidates ?? EMPTY_VALUE }}</template>
        </ElTableColumn>
        <ElTableColumn :label="t('kbRetrieval.trace.embedMs')" min-width="110">
          <template #default="{ row }">{{ ms(row.embed_ms) }}</template>
        </ElTableColumn>
        <ElTableColumn :label="t('kbRetrieval.trace.sqlMs')" min-width="100">
          <template #default="{ row }">{{ ms(row.sql_ms) }}</template>
        </ElTableColumn>
        <ElTableColumn :label="t('kbRetrieval.trace.error')" min-width="140">
          <template #default="{ row }">
            <span v-if="row.error" class="trace-detail__error">{{ errorLabel(row.error) }}</span>
            <template v-else>{{ EMPTY_VALUE }}</template>
          </template>
        </ElTableColumn>
      </ElTable>
      <h4 class="trace-detail__heading">
        {{ t('kbRetrieval.trace.rerank') }}
        <template v-if="rerank">
          <StatusTag
            v-if="rerank.degraded"
            tone="warning"
            :label="t('kbRetrieval.trace.degraded')"
          />
          <StatusTag v-else tone="success" :label="t('kbRetrieval.trace.normal')" />
        </template>
      </h4>
      <dl v-if="rerank" class="trace-detail__facts">
        <div class="trace-detail__fact">
          <dt>{{ t('kbRetrieval.trace.model') }}</dt>
          <dd>{{ rerankModel }}</dd>
        </div>
        <div class="trace-detail__fact">
          <dt>{{ t('kbRetrieval.trace.duration') }}</dt>
          <dd>{{ ms(rerank.ms) }}</dd>
        </div>
        <div v-if="rerank.error" class="trace-detail__fact">
          <dt>{{ t('kbRetrieval.trace.error') }}</dt>
          <dd class="trace-detail__error">{{ errorLabel(rerank.error) }}</dd>
        </div>
      </dl>
      <p v-else class="trace-detail__none">{{ t('kbRetrieval.trace.notReranked') }}</p>
    </ElCollapseItem>
  </ElCollapse>
</template>

<style scoped lang="scss">
.trace-detail {
  &__facts {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 32px;
    margin: 0 0 12px;
  }

  &__fact {
    display: flex;
    gap: 8px;
    align-items: center;

    dt {
      color: var(--ap-text-secondary);
    }

    dd {
      margin: 0;
      color: var(--ap-text-primary);
    }
  }

  &__terms {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    align-items: center;
  }

  &__heading {
    display: flex;
    gap: 8px;
    align-items: center;
    margin: 12px 0 8px;
    font-size: 13px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__error {
    color: var(--el-color-danger);
  }

  &__none {
    margin: 0;
    color: var(--ap-text-secondary);
  }
}
</style>
