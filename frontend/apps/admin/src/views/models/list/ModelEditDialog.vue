<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { ElButton, ElCollapse, ElCollapseItem, ElDialog, ElForm, ElMessage } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type ModelOut,
  type ProviderOut,
  type ProviderPresetOut,
  updateModel,
} from '@/api/modelHub';
import { problemMessage, showProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { hasChanges, sameValue } from '../shared/patch';
import ModelBasicFields from './ModelBasicFields.vue';
import { modelChanges, modelFormFrom } from './modelEdit';
import {
  type JsonObjectResult,
  type ModelForm,
  modelFormReady,
  type ModelJson,
  parseJsonObject,
} from './modelForm';
import ModelLimitsFields from './ModelLimitsFields.vue';
import ModelOptionsFields from './ModelOptionsFields.vue';
import ModelPricingFields from './ModelPricingFields.vue';

defineOptions({ name: 'ModelEditDialog' });

/**
 * 编辑模型：复用新建的字段组件，供应商、类别、模型名只读；只提交改过的字段。
 * 单价旁就近写明「只影响之后的调用」。被向量空间引用的模型改维度时（409
 * MODEL_HUB_FIELD_LOCKED）提示挂在默认参数下并展开「高级」。
 */
const props = defineProps<{
  model: ModelOut;
  providers: readonly ProviderOut[];
  presets: readonly ProviderPresetOut[];
  /** 升级模型的候选来源（会去掉它自己） */
  models: readonly ModelOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [model: ModelOut];
}>();

const ADVANCED = 'advanced';
const FIELD_LOCKED = 'MODEL_HUB_FIELD_LOCKED';

const { t } = useI18n();
const form = ref<ModelForm>(modelFormFrom(props.model));
const jsonErrors = ref({ defaultParams: '', apiOptions: '' });
const expanded = ref<string[]>([]);
const saving = ref(false);

const others = computed(() => props.models.filter((item) => item.id !== props.model.id));
const edited = computed(() => !sameValue(form.value, modelFormFrom(props.model)));
const canSubmit = computed(() => modelFormReady(form.value) && edited.value);

watch(
  visible,
  (open) => {
    if (open) {
      form.value = modelFormFrom(props.model);
      jsonErrors.value = { defaultParams: '', apiOptions: '' };
      expanded.value = [];
    }
  },
  { immediate: true },
);

watch([() => form.value.defaultParams, () => form.value.apiOptions], () => {
  jsonErrors.value = { defaultParams: '', apiOptions: '' };
});

function jsonError(result: JsonObjectResult): string {
  if (result.ok) {
    return '';
  }
  return t(`models.list.form.${result.issue === 'invalid' ? 'jsonInvalid' : 'jsonNotObject'}`);
}

function showAdvanced(errors: { defaultParams: string; apiOptions: string }): void {
  jsonErrors.value = errors;
  expanded.value = [...new Set([...expanded.value, ADVANCED])];
}

function onError(error: unknown): void {
  if (problemCode(error) === FIELD_LOCKED) {
    showAdvanced({ defaultParams: problemMessage(error), apiOptions: '' });
  } else {
    showProblem(error);
  }
}

async function save(json: ModelJson): Promise<void> {
  const changes = modelChanges(props.model, form.value, json);
  if (!hasChanges(changes)) {
    visible.value = false;
    return;
  }
  saving.value = true;
  try {
    const saved = await updateModel(props.model.id, changes);
    ElMessage.success(t('models.toast.saved'));
    visible.value = false;
    emit('saved', saved);
  } catch (error) {
    onError(error);
  } finally {
    saving.value = false;
  }
}

function submit(): Promise<void> | undefined {
  if (!canSubmit.value || saving.value) {
    return undefined;
  }
  const defaultParams = parseJsonObject(form.value.defaultParams);
  const apiOptions = parseJsonObject(form.value.apiOptions);
  if (!defaultParams.ok || !apiOptions.ok) {
    showAdvanced({ defaultParams: jsonError(defaultParams), apiOptions: jsonError(apiOptions) });
    return undefined;
  }
  return save({ defaultParams: defaultParams.value, apiOptions: apiOptions.value });
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('models.list.form.editTitle')"
    width="600px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="model-form" label-position="top" @submit.prevent="submit">
      <ModelBasicFields v-model="form" :providers="providers" :presets="presets" editing />
      <ElCollapse v-model="expanded">
        <ElCollapseItem :title="t('models.list.form.pricing')" name="pricing">
          <p class="model-form__hint">{{ t('models.list.form.pricingHint') }}</p>
          <ModelPricingFields v-model="form.pricing" :category="form.category" />
        </ElCollapseItem>
        <ElCollapseItem :title="t('models.list.form.limits')" name="limits">
          <ModelLimitsFields v-model="form.limits" />
        </ElCollapseItem>
        <ElCollapseItem :title="t('models.advanced')" :name="ADVANCED">
          <ModelOptionsFields
            v-model="form"
            :models="others"
            :providers="providers"
            :errors="jsonErrors"
          />
        </ElCollapseItem>
      </ElCollapse>
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :disabled="!canSubmit" :loading="saving" @click="submit">
        {{ t('models.actions.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.model-form {
  padding-top: 4px;

  &__hint {
    margin: 0 0 8px;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
