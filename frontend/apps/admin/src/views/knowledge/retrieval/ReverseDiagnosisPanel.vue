<script setup lang="ts">
import { ElButton } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { HitTestOut } from '@/api/knowledgeRetrieval';
import CandidateInspector from './CandidateInspector.vue';
import ReverseDiagnosisBar from './ReverseDiagnosisBar.vue';
import { diagnoseCandidates, type ReverseStage, summarizeFunnel } from './reverseDiagnosis';

/**
 * 逆向诊断：标题行放库级动作（存为库默认参数、绑定问法、记入待优化，要 edit），
 * 下面是诊断漏斗 ReverseDiagnosisBar 和候选透视 CandidateInspector，两者共用选中的一级。
 */
defineOptions({ name: 'ReverseDiagnosisPanel' });

const props = defineProps<{
  kbId: string;
  outcome: HitTestOut;
  editable: boolean;
  canSaveDefaults: boolean;
  savingDefaults: boolean;
}>();

const emit = defineEmits<{
  applyThreshold: [threshold: number];
  saveDefaults: [];
  openBindQuestion: [];
  recordMissed: [];
  rerun: [];
}>();

const { t } = useI18n();
const stage = ref<ReverseStage>('rerank');
const metrics = computed(() => summarizeFunnel(props.outcome, diagnoseCandidates(props.outcome)));
</script>

<template>
  <section class="reverse-panel">
    <header class="reverse-panel__head">
      <h4 class="reverse-panel__title">{{ t('kbRetrieval.reverse.title') }}</h4>
      <div v-if="editable" class="reverse-panel__actions">
        <ElButton
          v-if="canSaveDefaults"
          size="small"
          type="primary"
          plain
          :loading="savingDefaults"
          @click="emit('saveDefaults')"
        >
          {{ t('kbRetrieval.reverse.saveAsKbDefault') }}
        </ElButton>
        <ElButton size="small" plain @click="emit('openBindQuestion')">
          {{ t('kbRetrieval.reverse.bindToTarget') }}
        </ElButton>
        <ElButton size="small" plain @click="emit('recordMissed')">
          {{ t('kbRetrieval.hit.recordMissed') }}
        </ElButton>
      </div>
    </header>
    <ReverseDiagnosisBar v-model="stage" :metrics="metrics" />
    <CandidateInspector
      :kb-id="kbId"
      :outcome="outcome"
      :stage="stage"
      :editable="editable"
      @apply-threshold="emit('applyThreshold', $event)"
      @rerun="emit('rerun')"
    />
  </section>
</template>

<style scoped lang="scss">
.reverse-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px 16px;
  background-color: var(--el-fill-color-blank);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;

  &__head {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
  }

  &__title {
    margin: 0;
    font-size: 14px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__actions {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
}
</style>
