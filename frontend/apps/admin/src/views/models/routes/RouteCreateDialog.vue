<script setup lang="ts">
import {
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElMessage,
  ElOption,
  ElSelect,
} from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  createRoute,
  type ModelCategory,
  type ModelOut,
  type ModelRouteOut,
  ROUTE_ALIAS_PREFIX,
} from '@/api/modelHub';
import { fieldProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { DATA_RESIDENCIES, MODEL_CATEGORIES } from '../shared/options';
import FallbackList from './FallbackList.vue';
import {
  ALIAS_BODY_MAX_LENGTH,
  aliasIssue,
  routeCreateInput,
  type RouteForm,
  routeFormOf,
  routeFormReady,
  routeModelChoices,
  sanitizeAliasBody,
  withCategory,
  withPrimary,
} from './routeForm';

defineOptions({ name: 'RouteCreateDialog' });

/**
 * 新建路由：别名前固定显示 @，只能填小写字母、数字和 ._/-；
 * 主模型、备用模型都只列所选类别里启用的模型，备用模型按顺序排列。
 */
const props = defineProps<{
  models: readonly ModelOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [route: ModelRouteOut];
}>();

const ALIAS_TAKEN = 'MODEL_ROUTE_ALIAS_CONFLICT';

const { t } = useI18n();
const form = reactive<RouteForm>(routeFormOf());
const aliasTaken = ref('');
const saving = ref(false);

const choices = computed(() => routeModelChoices(props.models, form.category));
const fallbackChoices = computed(() =>
  choices.value.filter((model) => model.id !== form.primaryModelId),
);
const aliasError = computed(() => {
  if (aliasIssue(form.aliasBody) === 'start') {
    return t('models.routes.form.aliasStart');
  }
  return aliasTaken.value;
});
const canSubmit = computed(() => routeFormReady(form));

watch(
  visible,
  (open) => {
    if (open) {
      Object.assign(form, routeFormOf());
      aliasTaken.value = '';
    }
  },
  { immediate: true },
);

function typeAlias(value: string): void {
  form.aliasBody = sanitizeAliasBody(value);
  aliasTaken.value = '';
}

function pickCategory(category: ModelCategory): void {
  Object.assign(form, withCategory(form, category));
}

function pickPrimary(modelId: string): void {
  Object.assign(form, withPrimary(form, modelId));
}

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value) {
    return;
  }
  saving.value = true;
  try {
    const route = await createRoute(routeCreateInput(form));
    ElMessage.success(t('models.created'));
    visible.value = false;
    emit('created', route);
  } catch (error) {
    aliasTaken.value = fieldProblem(error, ALIAS_TAKEN);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('models.routes.form.title')"
    width="520px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="route-form" label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('models.routes.form.alias')" :error="aliasError" required>
        <ElInput
          :model-value="form.aliasBody"
          name="alias"
          :maxlength="ALIAS_BODY_MAX_LENGTH"
          @update:model-value="typeAlias"
        >
          <template #prepend>{{ ROUTE_ALIAS_PREFIX }}</template>
        </ElInput>
      </ElFormItem>
      <div class="route-form__row">
        <ElFormItem :label="t('models.routes.form.category')" required>
          <ElSelect
            :model-value="form.category"
            class="route-form__category"
            placeholder=""
            :aria-label="t('models.routes.form.category')"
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
        <ElFormItem :label="t('models.routes.form.residency')">
          <ElSelect
            v-model="form.residency"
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
          :model-value="form.primaryModelId"
          class="route-form__primary"
          placeholder=""
          :aria-label="t('models.routes.form.primary')"
          :disabled="form.category === ''"
          filterable
          @update:model-value="pickPrimary"
        >
          <ElOption
            v-for="model in choices"
            :key="model.id"
            :value="model.id"
            :label="`${model.display_name} · ${model.model_name}`"
          />
        </ElSelect>
      </ElFormItem>
      <ElFormItem :label="t('models.routes.form.fallbacks')">
        <FallbackList
          v-model="form.fallbackIds"
          :choices="fallbackChoices"
          :disabled="form.category === ''"
        />
      </ElFormItem>
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :disabled="!canSubmit" :loading="saving" @click="submit">
        {{ t('models.routes.form.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.route-form {
  padding-top: 4px;

  &__row {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0 12px;
  }

  &__primary {
    width: 100%;
  }
}
</style>
