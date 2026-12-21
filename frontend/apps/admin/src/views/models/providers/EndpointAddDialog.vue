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
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { addEndpoint, type EndpointOut, type ProviderOut } from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import {
  CONCURRENCY_MAX,
  endpointCreateInput,
  type EndpointForm,
  endpointFormOf,
  NAME_MAX_LENGTH,
  URL_MAX_LENGTH,
  WEIGHT_MAX,
} from './providerForm';

defineOptions({ name: 'EndpointAddDialog' });

/** 给自建供应商追加一个推理节点，按权重分流 */
const props = defineProps<{
  provider: ProviderOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  added: [endpoint: EndpointOut];
}>();

const { t } = useI18n();
const form = reactive<EndpointForm>(endpointFormOf());
const saving = ref(false);

const body = computed(() => endpointCreateInput(form));

watch(
  visible,
  (open) => {
    if (open) {
      Object.assign(form, endpointFormOf());
    }
  },
  { immediate: true },
);

async function submit(): Promise<void> {
  const input = body.value;
  if (!input || saving.value) {
    return;
  }
  saving.value = true;
  try {
    const endpoint = await addEndpoint(props.provider.id, input);
    ElMessage.success(t('models.providers.endpoints.added'));
    visible.value = false;
    emit('added', endpoint);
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
    :title="t('models.providers.endpoints.form.title')"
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
      <ElButton type="primary" :disabled="!body" :loading="saving" @click="submit">
        {{ t('models.providers.endpoints.form.submit') }}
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
