<script setup lang="ts">
import { ElFormItem, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ModelCategory, ModelOut } from '@/api/modelHub';
import { DATA_RESIDENCIES, ROUTE_CATEGORIES } from '../shared/options';
import { useFieldModels } from '../shared/useFieldModels';
import FallbackList from './FallbackList.vue';
import {
  DESCRIPTION_MAX_LENGTH,
  type RouteForm,
  routeModelChoices,
  withCategory,
  withPrimary,
} from './routeForm';

defineOptions({ name: 'RouteFields' });

/**
 * 路由除别名以外的项：类别（不含向量）、驻留上限、主模型、经济模型、备用模型、描述。新建和编辑共用。
 * 主模型、经济模型、备用模型都只列所选类别里启用的模型，经济模型与备用模型不含主模型。
 * 编辑时类别不能改，只读展示；primaryHint 是换主模型的影响面，挂在主模型下面。
 */
const props = withDefaults(
  defineProps<{
    models: readonly ModelOut[];
    editing?: boolean;
    /** 编辑时路由现在用着的模型：停用了也要能显示名称 */
    keep?: readonly string[];
    primaryHint?: string;
  }>(),
  { editing: false, keep: () => [], primaryHint: '' },
);

const model = defineModel<RouteForm>({ required: true });

const DESCRIPTION_ROWS = 2;

const { t } = useI18n();
const { fields, patch } = useFieldModels(model);

const choices = computed(() => routeModelChoices(props.models, model.value.category, props.keep));
// 经济模型、备用模型的候选：去掉主模型
const otherChoices = computed(() =>
  choices.value.filter((item) => item.id !== model.value.primaryModelId),
);
const noCategory = computed(() => model.value.category === '');

function pickCategory(category: ModelCategory): void {
  patch((current) => withCategory(current, category));
}

function pickPrimary(modelId: string): void {
  patch((current) => withPrimary(current, modelId));
}

function optionLabel(item: ModelOut): string {
  return `${item.display_name} · ${item.model_name}`;
}
</script>

<template>
  <div class="route-fields__row">
    <ElFormItem :label="t('models.routes.form.category')" required>
      <ElSelect
        :model-value="fields.category"
        class="route-form__category"
        placeholder=""
        :aria-label="t('models.routes.form.category')"
        :disabled="editing"
        @update:model-value="pickCategory"
      >
        <ElOption
          v-for="value in ROUTE_CATEGORIES"
          :key="value"
          :value="value"
          :label="t(`models.category.${value}`)"
        />
      </ElSelect>
    </ElFormItem>
    <ElFormItem :label="t('models.routes.form.residency')">
      <ElSelect
        v-model="fields.residency"
        class="route-form__residency"
        placeholder=""
        :aria-label="t('models.routes.form.residency')"
      >
        <ElOption
          v-for="value in DATA_RESIDENCIES"
          :key="value"
          :value="value"
          :label="t(`models.residency.${value}`)"
        />
      </ElSelect>
    </ElFormItem>
  </div>
  <ElFormItem :label="t('models.routes.form.primary')" required>
    <ElSelect
      :model-value="fields.primaryModelId"
      class="route-form__primary"
      placeholder=""
      :aria-label="t('models.routes.form.primary')"
      :disabled="noCategory"
      filterable
      @update:model-value="pickPrimary"
    >
      <ElOption
        v-for="item in choices"
        :key="item.id"
        :value="item.id"
        :label="optionLabel(item)"
      />
    </ElSelect>
    <p v-if="primaryHint" class="route-fields__hint">{{ primaryHint }}</p>
  </ElFormItem>
  <ElFormItem :label="t('models.routes.form.economy')">
    <ElSelect
      v-model="fields.economyModelId"
      class="route-form__economy"
      placeholder=""
      :aria-label="t('models.routes.form.economy')"
      :disabled="noCategory"
      value-on-clear=""
      clearable
      filterable
    >
      <ElOption
        v-for="item in otherChoices"
        :key="item.id"
        :value="item.id"
        :label="optionLabel(item)"
      />
    </ElSelect>
  </ElFormItem>
  <ElFormItem :label="t('models.routes.form.fallbacks')">
    <FallbackList v-model="fields.fallbackIds" :choices="otherChoices" :disabled="noCategory" />
  </ElFormItem>
  <ElFormItem :label="t('models.routes.form.description')">
    <ElInput
      v-model="fields.description"
      name="description"
      type="textarea"
      :rows="DESCRIPTION_ROWS"
      :maxlength="DESCRIPTION_MAX_LENGTH"
      resize="vertical"
    />
  </ElFormItem>
</template>

<style scoped lang="scss">
.route-fields {
  &__row {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0 12px;
  }

  &__hint {
    width: 100%;
    margin: 4px 0 0;
    font-size: 12px;
    line-height: 1.5;
    color: var(--el-color-warning);
  }
}

.route-form__primary,
.route-form__economy {
  width: 100%;
}
</style>
