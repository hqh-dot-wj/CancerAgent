<script setup lang="ts">
import {
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElInputNumber,
  ElMessage,
} from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type EndpointOut, updateEndpoint } from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { hasChanges } from '../shared/patch';
import { endpointChanges, type EndpointEditForm, endpointFormFrom } from './providerEdit';
import { CONCURRENCY_MAX, NAME_MAX_LENGTH, URL_MAX_LENGTH, WEIGHT_MAX } from './providerForm';

defineOptions({ name: 'EndpointEditDialog' });

/** 编辑自建供应商的推理节点：名称、地址、并发上限、权重。只提交改过的字段 */
const props = defineProps<{
  endpoint: EndpointOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [endpoint: EndpointOut];
}>();

const { t } = useI18n();
const form = ref<EndpointEditForm>(endpointFormFrom(props.endpoint));
const saving = ref(false);

const changes = computed(() => endpointChanges(props.endpoint, form.value));
const canSubmit = computed(
  () =>
    form.value.name.trim() !== '' && form.value.baseUrl.trim() !== '' && hasChanges(changes.value),
);

watch(
  visible,
  (open) => {
    if (open) {
      form.value = endpointFormFrom(props.endpoint);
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
    const target = { providerId: props.endpoint.provider_id, endpointId: props.endpoint.id };
    const saved = await updateEndpoint(target, changes.value);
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
    :title="t('models.providers.endpoints.form.editTitle')"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="endpoint-form" label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('models.providers.endpoints.form.name')" required>
        <ElInput v-model="form.name" name="name" :maxlength="NAME_MAX_LENGTH" />
      </ElFormItem>
      <ElFormItem :label="t('models.providers.endpoints.form.baseUrl')" required>
        <ElInput v-model="form.baseUrl" name="base_url" :maxlength="URL_MAX_LENGTH" />
      </ElFormItem>
      <div class="endpoint-form__row">
        <ElFormItem :label="t('models.providers.endpoints.form.maxConcurrency')">
          <ElInputNumber
            v-model="form.maxConcurrency"
            name="max_concurrency"
            :min="1"
            :max="CONCURRENCY_MAX"
            :precision="0"
            :value-on-clear="1"
            controls-position="right"
          />
        </ElFormItem>
        <ElFormItem :label="t('models.providers.endpoints.form.weight')">
          <ElInputNumber
            v-model="form.weight"
            name="weight"
            :min="1"
            :max="WEIGHT_MAX"
            :precision="0"
            :value-on-clear="1"
            controls-position="right"
          />
        </ElFormItem>
      </div>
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
.endpoint-form {
  padding-top: 4px;

  &__row {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0 12px;
  }
}
</style>
