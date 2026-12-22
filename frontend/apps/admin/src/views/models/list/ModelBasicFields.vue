<script setup lang="ts">
import { ElFormItem, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ModelCategory, ProviderOut, ProviderPresetOut } from '@/api/modelHub';
import EnumSelect from '../shared/EnumSelect.vue';
import { MODEL_CAPABILITIES, MODEL_CATEGORIES } from '../shared/options';
import { useFieldModels } from '../shared/useFieldModels';
import {
  DISPLAY_NAME_MAX_LENGTH,
  MODEL_NAME_MAX_LENGTH,
  type ModelForm,
  presetOfProvider,
  templatesFor,
  withCategory,
  withProvider,
  withTemplate,
} from './modelForm';

defineOptions({ name: 'ModelBasicFields' });

/**
 * 模型的基本项：供应商、类别、「从推荐中选」（该供应商预设的 recommended_models，
 * 选中后带出模型名、显示名、能力、上下文长度等）、模型名、显示名、能力。新建和编辑共用。
 * 编辑时供应商、类别、模型名不能改（改了等于换了一个模型），只读展示，也不列推荐。
 */
const props = withDefaults(
  defineProps<{
    providers: readonly ProviderOut[];
    presets: readonly ProviderPresetOut[];
    /** 同一供应商下重名（MODEL_NAME_CONFLICT）时挂在模型名下 */
    nameError?: string;
    editing?: boolean;
  }>(),
  { nameError: '', editing: false },
);

const model = defineModel<ModelForm>({ required: true });

const { t } = useI18n();
const { fields, patch } = useFieldModels(model);

const preset = computed(() =>
  presetOfProvider(props.providers, props.presets, model.value.providerId),
);
const allTemplates = computed(() => (props.editing ? [] : templatesFor(preset.value, '')));
const templates = computed(() => templatesFor(preset.value, model.value.category));

function pickProvider(providerId: string): void {
  patch((current) => withProvider(current, providerId));
}

function pickCategory(category: ModelCategory | ''): void {
  if (category !== '') {
    patch((current) => withCategory(current, category, allTemplates.value));
  }
}

function pickTemplate(modelName: string): void {
  const template = templates.value.find((item) => item.model_name === modelName);
  if (template) {
    patch((current) => withTemplate(current, template));
  }
}
</script>

<template>
  <div class="model-basic__row">
    <ElFormItem :label="t('models.list.form.provider')" required>
      <ElSelect
        :model-value="fields.providerId"
        class="model-form__provider"
        placeholder=""
        :aria-label="t('models.list.form.provider')"
        :disabled="editing"
        filterable
        @update:model-value="pickProvider"
      >
        <ElOption v-for="p in providers" :key="p.id" :value="p.id" :label="p.name" />
      </ElSelect>
    </ElFormItem>
    <ElFormItem :label="t('models.list.form.category')" required>
      <EnumSelect
        :model-value="fields.category"
        class="model-form__category"
        :options="MODEL_CATEGORIES"
        label-prefix="models.category"
        :label="t('models.list.form.category')"
        :disabled="editing"
        @update:model-value="pickCategory"
      />
    </ElFormItem>
  </div>
  <ElFormItem v-if="allTemplates.length > 0" :label="t('models.list.form.template')">
    <ElSelect
      :model-value="fields.templateName"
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
  <ElFormItem :label="t('models.list.form.modelName')" :error="nameError" required>
    <ElInput
      v-model="fields.modelName"
      name="model_name"
      :maxlength="MODEL_NAME_MAX_LENGTH"
      :disabled="editing"
    />
  </ElFormItem>
  <ElFormItem :label="t('models.list.form.displayName')" required>
    <ElInput
      v-model="fields.displayName"
      name="display_name"
      :maxlength="DISPLAY_NAME_MAX_LENGTH"
    />
  </ElFormItem>
  <ElFormItem :label="t('models.list.form.capabilities')">
    <ElSelect
      v-model="fields.capabilities"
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
</template>

<style scoped lang="scss">
.model-basic {
  &__row {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0 12px;
  }
}

.model-form__template,
.model-form__capabilities {
  width: 100%;
}
</style>
