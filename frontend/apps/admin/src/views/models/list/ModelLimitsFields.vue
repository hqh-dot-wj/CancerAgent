<script setup lang="ts">
import { ElFormItem, ElInputNumber } from 'element-plus';
import { useI18n } from 'vue-i18n';
import RateLimitFields from '../shared/RateLimitFields.vue';
import { useFieldModels } from '../shared/useFieldModels';
import {
  MAX_CONTEXT_MIN,
  MAX_OUTPUT_MIN,
  type ModelLimits,
  TOTAL_TIMEOUT_MAX,
  TOTAL_TIMEOUT_MIN,
  TTFT_TIMEOUT_MAX,
  TTFT_TIMEOUT_MIN,
} from './modelForm';

defineOptions({ name: 'ModelLimitsFields' });

/** 限制：最大上下文、最大输出、两种超时，以及模型级限流（留空不单独限流）。新建和编辑共用 */
const model = defineModel<ModelLimits>({ required: true });

const { t } = useI18n();
const { fields } = useFieldModels(model);
</script>

<template>
  <div class="model-limits">
    <ElFormItem :label="t('models.list.form.maxContext')">
      <ElInputNumber
        v-model="fields.maxContext"
        name="max_context_tokens"
        :aria-label="t('models.list.form.maxContext')"
        :min="MAX_CONTEXT_MIN"
        :precision="0"
        :value-on-clear="MAX_CONTEXT_MIN"
        controls-position="right"
      />
    </ElFormItem>
    <ElFormItem :label="t('models.list.form.maxOutput')">
      <ElInputNumber
        v-model="fields.maxOutput"
        name="max_output_tokens"
        :aria-label="t('models.list.form.maxOutput')"
        :min="MAX_OUTPUT_MIN"
        :precision="0"
        :value-on-clear="MAX_OUTPUT_MIN"
        controls-position="right"
      />
    </ElFormItem>
    <ElFormItem :label="t('models.list.form.ttftTimeout')">
      <ElInputNumber
        v-model="fields.ttftTimeout"
        name="ttft_timeout_seconds"
        :aria-label="t('models.list.form.ttftTimeout')"
        :min="TTFT_TIMEOUT_MIN"
        :max="TTFT_TIMEOUT_MAX"
        :value-on-clear="TTFT_TIMEOUT_MIN"
        controls-position="right"
      />
    </ElFormItem>
    <ElFormItem :label="t('models.list.form.totalTimeout')">
      <ElInputNumber
        v-model="fields.totalTimeout"
        name="total_timeout_seconds"
        :aria-label="t('models.list.form.totalTimeout')"
        :min="TOTAL_TIMEOUT_MIN"
        :max="TOTAL_TIMEOUT_MAX"
        :value-on-clear="TOTAL_TIMEOUT_MIN"
        controls-position="right"
      />
    </ElFormItem>
    <RateLimitFields v-model:rpm="fields.rpm" v-model:burst="fields.burst" />
  </div>
</template>

<style scoped lang="scss">
.model-limits {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 12px;
}
</style>
