<script setup lang="ts">
import { ElButton, ElCollapse, ElCollapseItem, ElDialog, ElForm, ElMessage } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  createModel,
  type ModelOut,
  type ProviderOut,
  type ProviderPresetOut,
} from '@/api/modelHub';
import { fieldProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import ModelBasicFields from './ModelBasicFields.vue';
import {
  type JsonObjectResult,
  modelCreateInput,
  type ModelForm,
  modelFormOf,
  modelFormReady,
  parseJsonObject,
} from './modelForm';
import ModelLimitsFields from './ModelLimitsFields.vue';
import ModelOptionsFields from './ModelOptionsFields.vue';
import ModelPricingFields from './ModelPricingFields.vue';

defineOptions({ name: 'ModelCreateDialog' });

/**
 * 新建模型：基本项常显；单价、限制、高级三组折叠。
 * 两个 JSON 文本框不能解析时，提示挂在字段下并展开「高级」；重名时提示挂在模型名下。
 */
defineProps<{
  providers: readonly ProviderOut[];
  presets: readonly ProviderPresetOut[];
  /** 升级模型的候选来源 */
  models: readonly ModelOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [model: ModelOut];
}>();

const ADVANCED = 'advanced';
const NAME_TAKEN = 'MODEL_NAME_CONFLICT';

const { t } = useI18n();
const form = ref<ModelForm>(modelFormOf());
const jsonErrors = ref({ defaultParams: '', apiOptions: '' });
const nameError = ref('');
const expanded = ref<string[]>([]);
const saving = ref(false);

const canSubmit = computed(() => modelFormReady(form.value));

watch(
  visible,
  (open) => {
    if (open) {
      form.value = modelFormOf();
      jsonErrors.value = { defaultParams: '', apiOptions: '' };
      nameError.value = '';
      expanded.value = [];
    }
  },
  { immediate: true },
);

watch([() => form.value.defaultParams, () => form.value.apiOptions], () => {
  jsonErrors.value = { defaultParams: '', apiOptions: '' };
});

watch([() => form.value.providerId, () => form.value.modelName], () => {
  nameError.value = '';
});

function jsonError(result: JsonObjectResult): string {
  if (result.ok) {
    return '';
  }
  return t(`models.list.form.${result.issue === 'invalid' ? 'jsonInvalid' : 'jsonNotObject'}`);
}

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value) {
    return;
  }
  const defaultParams = parseJsonObject(form.value.defaultParams);
  const apiOptions = parseJsonObject(form.value.apiOptions);
  if (!defaultParams.ok || !apiOptions.ok) {
    jsonErrors.value = {
      defaultParams: jsonError(defaultParams),
      apiOptions: jsonError(apiOptions),
    };
    expanded.value = [...new Set([...expanded.value, ADVANCED])];
    return;
  }
  saving.value = true;
  try {
    const json = { defaultParams: defaultParams.value, apiOptions: apiOptions.value };
    const created = await createModel(modelCreateInput(form.value, json));
    ElMessage.success(t('models.created'));
    visible.value = false;
    emit('created', created);
  } catch (error) {
    nameError.value = fieldProblem(error, NAME_TAKEN);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('models.list.form.title')"
    width="600px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="model-form" label-position="top" @submit.prevent="submit">
      <ModelBasicFields
        v-model="form"
        :providers="providers"
        :presets="presets"
        :name-error="nameError"
      />
      <ElCollapse v-model="expanded">
        <ElCollapseItem :title="t('models.list.form.pricing')" name="pricing">
          <ModelPricingFields v-model="form.pricing" :category="form.category" />
        </ElCollapseItem>
        <ElCollapseItem :title="t('models.list.form.limits')" name="limits">
          <ModelLimitsFields v-model="form.limits" />
        </ElCollapseItem>
        <ElCollapseItem :title="t('models.advanced')" :name="ADVANCED">
          <ModelOptionsFields
            v-model="form"
            :models="models"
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
        {{ t('models.list.form.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.model-form {
  padding-top: 4px;
}
</style>
