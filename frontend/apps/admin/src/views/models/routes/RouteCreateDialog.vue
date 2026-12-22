<script setup lang="ts">
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { createRoute, type ModelOut, type ModelRouteOut, ROUTE_ALIAS_PREFIX } from '@/api/modelHub';
import { fieldProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { updateModel } from '../shared/useFieldModels';
import RouteFields from './RouteFields.vue';
import {
  ALIAS_BODY_MAX_LENGTH,
  aliasIssue,
  routeCreateInput,
  type RouteForm,
  routeFormOf,
  routeFormReady,
  sanitizeAliasBody,
} from './routeForm';

defineOptions({ name: 'RouteCreateDialog' });

/**
 * 新建路由：别名前固定显示 @，只能填小写字母、数字和 ._/-；其余项见 RouteFields
 * （类别不含向量，向量模型不走路由；备用模型按顺序排列）。
 */
defineProps<{
  models: readonly ModelOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [route: ModelRouteOut];
}>();

const ALIAS_TAKEN = 'MODEL_ROUTE_ALIAS_CONFLICT';

const { t } = useI18n();
const form = ref<RouteForm>(routeFormOf());
const aliasTaken = ref('');
const saving = ref(false);

const aliasError = computed(() => {
  if (aliasIssue(form.value.aliasBody) === 'start') {
    return t('models.routes.form.aliasStart');
  }
  return aliasTaken.value;
});
const canSubmit = computed(() => routeFormReady(form.value));

watch(
  visible,
  (open) => {
    if (open) {
      form.value = routeFormOf();
      aliasTaken.value = '';
    }
  },
  { immediate: true },
);

/** 经 updateModel 改：同一轮里接着在 RouteFields 里选类别时不会把别名盖掉 */
function typeAlias(value: string): void {
  updateModel(form, (current) => ({ ...current, aliasBody: sanitizeAliasBody(value) }));
  aliasTaken.value = '';
}

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value) {
    return;
  }
  saving.value = true;
  try {
    const route = await createRoute(routeCreateInput(form.value));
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
      <RouteFields v-model="form" :models="models" />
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
}
</style>
