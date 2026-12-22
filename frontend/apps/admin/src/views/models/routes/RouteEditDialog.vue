<script setup lang="ts">
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  listRouteReferences,
  type ModelOut,
  type ModelRouteOut,
  type ReferenceOut,
  updateRoute,
} from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { hasChanges } from '../shared/patch';
import { useReferenceText } from '../shared/useReferenceText';
import RouteFields from './RouteFields.vue';
import { routeChanges, type RouteForm, routeFormFrom, routeFormReady } from './routeForm';

defineOptions({ name: 'RouteEditDialog' });

/**
 * 编辑路由：别名、类别只读，其余项同新建；只提交改过的字段。
 * 打开时拉一次引用：换了主模型、又有知识库在用时，在主模型下面写明「N 个知识库会改用新模型。」
 */
const props = defineProps<{
  route: ModelRouteOut;
  models: readonly ModelOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [route: ModelRouteOut];
}>();

const { t } = useI18n();
const { summary } = useReferenceText();
const references = useLatestLoad();
const items = shallowRef<ReferenceOut[]>([]);
const form = ref<RouteForm>(routeFormFrom(props.route));
const saving = ref(false);

const keep = computed(() => [
  props.route.primary_model_id,
  ...(props.route.economy_model_id ? [props.route.economy_model_id] : []),
  ...props.route.fallback_model_ids,
]);
const changes = computed(() => routeChanges(props.route, form.value));
const canSubmit = computed(() => routeFormReady(form.value) && hasChanges(changes.value));
const primaryHint = computed(() =>
  form.value.primaryModelId !== props.route.primary_model_id && items.value.length > 0
    ? t('models.confirm.primaryInUse', { refs: summary(items.value) })
    : '',
);

function loadReferences(): void {
  items.value = [];
  void references.run(
    (signal) => listRouteReferences(props.route.id, signal),
    (result) => {
      items.value = result.items;
    },
  );
}

watch(
  visible,
  (open) => {
    if (open) {
      form.value = routeFormFrom(props.route);
      loadReferences();
    }
  },
  { immediate: true },
);

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value) {
    return;
  }
  saving.value = true;
  try {
    const saved = await updateRoute(props.route.id, changes.value);
    ElMessage.success(t('models.toast.saved'));
    visible.value = false;
    emit('saved', saved);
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
    :title="t('models.routes.form.editTitle')"
    width="520px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="route-form" label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('models.routes.form.alias')">
        <ElInput :model-value="route.alias" name="alias" disabled />
      </ElFormItem>
      <RouteFields
        v-model="form"
        :models="models"
        :keep="keep"
        :primary-hint="primaryHint"
        editing
      />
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
.route-form {
  padding-top: 4px;
}
</style>
