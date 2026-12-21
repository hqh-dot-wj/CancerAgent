<script setup lang="ts">
import {
  ElButton,
  ElCollapse,
  ElCollapseItem,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElInputNumber,
  ElMessage,
  ElOption,
  ElSelect,
} from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  createModel,
  type ModelCategory,
  type ModelOut,
  type ProviderOut,
  type ProviderPresetOut,
} from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { MODEL_CAPABILITIES, MODEL_CATEGORIES, MODEL_TIERS } from '../shared/options';
import {
  DISPLAY_NAME_MAX_LENGTH,
  MAX_CONTEXT_MIN,
  MAX_OUTPUT_MIN,
  MODEL_NAME_MAX_LENGTH,
  modelCreateInput,
  type ModelForm,
  modelFormOf,
  modelFormReady,
  parseApiOptions,
  presetOfProvider,
  templatesFor,
  TOTAL_TIMEOUT_MAX,
  TOTAL_TIMEOUT_MIN,
  TTFT_TIMEOUT_MAX,
  TTFT_TIMEOUT_MIN,
  withProvider,
  withTemplate,
} from './modelForm';

defineOptions({ name: 'ModelCreateDialog' });

/**
 * 新建模型：选供应商后可以「从推荐中选」（该供应商预设的 recommended_models），
 * 带出模型名、显示名、能力、上下文长度。「高级」里是上下文、输出、超时、单价和 api_options。
 */
const props = defineProps<{
  providers: readonly ProviderOut[];
  presets: readonly ProviderPresetOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [model: ModelOut];
}>();

const ADVANCED = 'advanced';
const API_OPTIONS_ROWS = 4;
const PRICE_PRECISION = 4;
const PRICE_STEP = 0.1;

const { t } = useI18n();
const form = reactive<ModelForm>(modelFormOf());
const apiOptionsError = ref('');
const expanded = ref<string[]>([]);
const saving = ref(false);

const preset = computed(() => presetOfProvider(props.providers, props.presets, form.providerId));
const hasTemplates = computed(() => templatesFor(preset.value, '').length > 0);
const templates = computed(() => templatesFor(preset.value, form.category));
const canSubmit = computed(() => modelFormReady(form));

watch(
  visible,
  (open) => {
    if (open) {
      Object.assign(form, modelFormOf());
      apiOptionsError.value = '';
      expanded.value = [];
    }
  },
  { immediate: true },
);

watch(
  () => form.apiOptions,
  () => {
    apiOptionsError.value = '';
  },
);

function pickProvider(providerId: string): void {
  Object.assign(form, withProvider(form, providerId));
}

/** 改了类别、已选的推荐不属于这一类时清掉下拉回显 */
function pickCategory(category: ModelCategory): void {
  form.category = category;
  if (!templates.value.some((item) => item.model_name === form.templateName)) {
    form.templateName = '';
  }
}

function pickTemplate(modelName: string): void {
  const template = templates.value.find((item) => item.model_name === modelName);
  if (template) {
    Object.assign(form, withTemplate(form, template));
  }
}

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value) {
    return;
  }
  const options = parseApiOptions(form.apiOptions);
  if (!options.ok) {
    const key = options.issue === 'invalid' ? 'apiOptionsInvalid' : 'apiOptionsNotObject';
    apiOptionsError.value = t(`models.list.form.${key}`);
    expanded.value = [ADVANCED];
    return;
  }
  saving.value = true;
  try {
    const model = await createModel(modelCreateInput(form, options.value));
    ElMessage.success(t('models.created'));
    visible.value = false;
    emit('created', model);
  } catch (error) {
    showProblem(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('models.list.form.title')"
    width="560px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="model-form" label-position="top" @submit.prevent="submit">
      <div class="model-form__row">
        <ElFormItem :label="t('models.list.form.provider')" required>
          <ElSelect
            :model-value="form.providerId"
            class="model-form__provider"
            placeholder=""
            :aria-label="t('models.list.form.provider')"
            filterable
            @update:model-value="pickProvider"
          >
            <ElOption v-for="p in providers" :key="p.id" :value="p.id" :label="p.name" />
          </ElSelect>
        </ElFormItem>
        <ElFormItem :label="t('models.list.form.category')" required>
          <ElSelect
            :model-value="form.category"
            class="model-form__category"
            placeholder=""
            :aria-label="t('models.list.form.category')"
            @update:model-value="pickCategory"
          >
            <ElOption
              v-for="value in MODEL_CATEGORIES"
              :key="value"
              :value="value"
              :label="t(`models.category.${value}`)"
            />
          </ElSelect>
        </ElFormItem>
      </div>
      <ElFormItem v-if="hasTemplates" :label="t('models.list.form.template')">
        <ElSelect
          :model-value="form.templateName"
          class="model-form__template"
          placeholder=""
          :aria-label="t('models.list.form.template')"
          filterable
          @update:model-value="pickTemplate"
        >
          <ElOption
            v-for="item in templates"
            :key="item.model_name"
            :value="item.model_name"
            :label="`${item.display_name} · ${item.model_name}`"
          />
        </ElSelect>
      </ElFormItem>
      <ElFormItem :label="t('models.list.form.modelName')" required>
        <ElInput v-model="form.modelName" name="model_name" :maxlength="MODEL_NAME_MAX_LENGTH" />
      </ElFormItem>
      <ElFormItem :label="t('models.list.form.displayName')" required>
        <ElInput
          v-model="form.displayName"
          name="display_name"
          :maxlength="DISPLAY_NAME_MAX_LENGTH"
        />
      </ElFormItem>
      <ElCollapse v-model="expanded">
        <ElCollapseItem :title="t('models.advanced')" :name="ADVANCED">
          <div class="model-form__row">
            <ElFormItem :label="t('models.list.form.tier')">
              <ElSelect
                v-model="form.tier"
                class="model-form__tier"
                placeholder=""
                :aria-label="t('models.list.form.tier')"
              >
                <ElOption
                  v-for="value in MODEL_TIERS"
                  :key="value"
                  :value="value"
                  :label="t(`models.tier.${value}`)"
                />
              </ElSelect>
            </ElFormItem>
            <ElFormItem :label="t('models.list.form.capabilities')">
              <ElSelect
                v-model="form.capabilities"
                class="model-form__capabilities"
                placeholder=""
                :aria-label="t('models.list.form.capabilities')"
                multiple
              >
                <ElOption
                  v-for="value in MODEL_CAPABILITIES"
                  :key="value"
                  :value="value"
                  :label="t(`models.capability.${value}`)"
                />
              </ElSelect>
            </ElFormItem>
            <ElFormItem :label="t('models.list.form.maxContext')">
              <ElInputNumber
                v-model="form.maxContext"
                name="max_context_tokens"
                :min="MAX_CONTEXT_MIN"
                :precision="0"
                :value-on-clear="MAX_CONTEXT_MIN"
                controls-position="right"
              />
            </ElFormItem>
            <ElFormItem :label="t('models.list.form.maxOutput')">
              <ElInputNumber
                v-model="form.maxOutput"
                name="max_output_tokens"
                :min="MAX_OUTPUT_MIN"
                :precision="0"
                :value-on-clear="MAX_OUTPUT_MIN"
                controls-position="right"
              />
            </ElFormItem>
            <ElFormItem :label="t('models.list.form.ttftTimeout')">
              <ElInputNumber
                v-model="form.ttftTimeout"
                name="ttft_timeout_seconds"
                :min="TTFT_TIMEOUT_MIN"
                :max="TTFT_TIMEOUT_MAX"
                :value-on-clear="TTFT_TIMEOUT_MIN"
                controls-position="right"
              />
            </ElFormItem>
            <ElFormItem :label="t('models.list.form.totalTimeout')">
              <ElInputNumber
                v-model="form.totalTimeout"
                name="total_timeout_seconds"
                :min="TOTAL_TIMEOUT_MIN"
                :max="TOTAL_TIMEOUT_MAX"
                :value-on-clear="TOTAL_TIMEOUT_MIN"
                controls-position="right"
              />
            </ElFormItem>
            <ElFormItem :label="t('models.list.form.inputPrice')">
              <ElInputNumber
                v-model="form.inputPrice"
                name="input_price"
                :min="0"
                :step="PRICE_STEP"
                :precision="PRICE_PRECISION"
                :value-on-clear="0"
                controls-position="right"
              />
            </ElFormItem>
            <ElFormItem :label="t('models.list.form.outputPrice')">
              <ElInputNumber
                v-model="form.outputPrice"
                name="output_price"
                :min="0"
                :step="PRICE_STEP"
                :precision="PRICE_PRECISION"
                :value-on-clear="0"
                controls-position="right"
              />
            </ElFormItem>
          </div>
          <ElFormItem :label="t('models.list.form.apiOptions')" :error="apiOptionsError">
            <ElInput
              v-model="form.apiOptions"
              name="api_options"
              type="textarea"
              :rows="API_OPTIONS_ROWS"
              placeholder="{}"
              resize="vertical"
              class="model-form__json"
            />
          </ElFormItem>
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

  &__row {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0 12px;
  }

  &__template {
    width: 100%;
  }

  &__json :deep(textarea) {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
}
</style>
